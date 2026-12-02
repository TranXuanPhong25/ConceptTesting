"""OpenRouter JSON completions with the shared context and HTTP limits."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
import os
import time

import httpx
import openai

from . import OPENROUTER_DEFAULT_MODEL, OPENROUTER_PROFILES
from .core_model import ModelResponse
from .model import QwenModel, TransportError


class OpenRouterModel(QwenModel):
    backend_name = 'openrouter'
    _model_context_field = 'context_length'
    _request_headers = {}

    def __init__(self, model=None, *, context=8192, timeout=None):
        self.profile = OPENROUTER_PROFILES.get(model)
        if timeout is None:
            try:
                timeout = float(os.environ.get('OPENROUTER_HTTP_TIMEOUT', '300'))
            except ValueError:
                raise TransportError('configuration', 'InvalidOpenRouterTimeout') from None
        if not math.isfinite(timeout) or timeout <= 0:
            raise TransportError('configuration', 'InvalidOpenRouterTimeout')
        super().__init__(context=context, timeout=timeout, expected_model=model or OPENROUTER_DEFAULT_MODEL)
        self.last_tokenizer_source = 'local_safe_estimate'

    def refresh_configuration(self):
        self.base_url = 'https://openrouter.ai/api/v1'
        self.api_key = os.environ.get('OPENROUTER_API_KEY', '').strip()
        if not self.api_key:
            raise TransportError('configuration', 'MissingOpenRouterAPIKey')

    def tokens(self, messages):
        return self._estimate_tokens(messages)

    def check_endpoint(self):
        if self.profile is None:
            return super().check_endpoint()
        self.refresh_configuration()
        operation = 'openrouter_provider_preflight'
        try:
            response = httpx.get(
                f'{self.base_url}/models/{self.model_id}/endpoints',
                headers={'Authorization': f'Bearer {self.api_key}'},
                timeout=self.timeout,
            )
            response.raise_for_status()
            endpoints = response.json()['data']['endpoints']
            if not isinstance(endpoints, list):
                raise ValueError('Expected endpoint list')
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise TransportError(operation, 'NoEligibleProvider' if status == 404 else 'HTTPError',
                                 http_status=status, retryable=status in (408, 429, 500, 502, 503, 504)) from None
        except (httpx.RequestError, ValueError, KeyError, TypeError) as error:
            raise TransportError(operation, type(error).__name__, retryable=True) from None

        provider = self.profile['provider']
        required = {'reasoning_effort', 'temperature', 'max_tokens'}
        if self.profile['supports_seed']:
            required.add('seed')
        if os.environ.get('OPENROUTER_TOP_P'):
            required.add('top_p')
        for endpoint in endpoints:
            try:
                if endpoint['tag'].split('/')[0] != provider or not required.issubset(endpoint['supported_parameters']):
                    continue
                if endpoint['context_length'] < self.context:
                    continue
                prices = {key: Decimal(endpoint['pricing'][key]) * 1_000_000 for key in self.profile['max_price']}
                if all(0 <= prices[key] <= Decimal(str(cap)) for key, cap in self.profile['max_price'].items()):
                    return {'model': self.model_id, 'provider': endpoint['tag'], 'context': endpoint['context_length'],
                            'price_per_million': {key: float(price) for key, price in prices.items()}}
            except (KeyError, TypeError, AttributeError, InvalidOperation, ValueError):
                continue
        raise TransportError(operation, 'NoEligibleProvider')

    def generate_prepared(self, prepared, *, temperature, seed, response_format=None):
        self.refresh_configuration()
        options = {} if response_format is None else {'response_format': response_format}
        if os.environ.get('OPENROUTER_TOP_P'):
            top_p = float(os.environ['OPENROUTER_TOP_P'])
            if not 0 < top_p <= 1:
                raise TransportError('configuration', 'InvalidTopP')
            options['top_p'] = top_p
        if self.profile is not None:
            effort = os.environ.get('OPENROUTER_REASONING_EFFORT', self.profile['reasoning_effort'])
            if effort not in ('max', 'xhigh', 'high', 'medium', 'low', 'minimal', 'none'):
                raise TransportError('configuration', 'InvalidOpenRouterReasoningEffort')
            options['extra_body'] = {
                'reasoning': {'effort': effort},
                'provider': {
                    'only': [self.profile['provider']],
                    'allow_fallbacks': False,
                    'require_parameters': True,
                    'max_price': self.profile['max_price'],
                },
            }
        elif self.model_id == OPENROUTER_DEFAULT_MODEL:
            options['extra_body'] = {
                'reasoning': {'enabled': True},
                'provider': {'only': ['recursive/bf16'], 'allow_fallbacks': False},
            }
        elif os.environ.get('OPENROUTER_REASONING_EFFORT'):
            options['extra_body'] = {
                'reasoning': {'effort': os.environ['OPENROUTER_REASONING_EFFORT']},
            }
        if self.profile is None or self.profile['supports_seed']:
            options['seed'] = seed
        started_at = time.monotonic()
        try:
            with self._completion_http_client(started_at) as http_client:
                client = openai.OpenAI(api_key=self.api_key, base_url=self.base_url,
                                       http_client=http_client, timeout=self.timeout, max_retries=0)
                response = client.chat.completions.create(
                    model=self.model_id, messages=prepared.messages, temperature=temperature,
                    max_tokens=prepared.output_tokens, stream=False, **options,
                )
            choice = next((item for item in response.choices if item.index == 0), None)
            if choice is None or not choice.finish_reason or choice.finish_reason == 'error':
                raise TransportError('completion', 'IncompleteResponse', retryable=True, completion_started=True)
            message = choice.message
            message_metadata = message.model_extra or {}
            reasoning_details = message_metadata.get('reasoning_details')
            if reasoning_details is not None and (
                not isinstance(reasoning_details, list) or any(not isinstance(item, dict) for item in reasoning_details)
            ):
                raise TransportError('completion', 'InvalidReasoningDetails', retryable=True, completion_started=True)
            text = '' if message.content is None else message.content
            if not isinstance(text, str) or not (
                text.strip() or reasoning_details or message_metadata.get('reasoning') or
                message_metadata.get('reasoning_content')
            ):
                raise TransportError('completion', 'MissingContent', retryable=True, completion_started=True)
            usage = response.usage.model_dump(exclude_none=True) if response.usage is not None else {}
        except (openai.APIError, httpx.HTTPError, OSError, ValueError, TypeError, AttributeError) as error:
            status = getattr(error, 'status_code', None)
            detail = str(getattr(error, 'body', '')).lower()
            no_route = self.profile is not None and (
                status == 404 or status == 400 and ('no endpoints' in detail or 'no providers' in detail)
            )
            reason = 'NoEligibleProvider' if no_route else ('HTTPError' if status else type(error).__name__)
            raise TransportError('completion', reason,
                http_status=status, retryable=status in (408, 429, 500, 502, 503, 504) if status else True,
                completion_started=True) from None

        reasoning_tokens = (usage.get('completion_tokens_details') or {}).get('reasoning_tokens')
        if reasoning_tokens is not None:
            usage['reasoning_tokens'] = reasoning_tokens
        provider = (response.model_extra or {}).get('provider')
        if provider is not None:
            usage['provider'] = provider
        usage.update(model=response.model,
                     latency_seconds=time.monotonic() - started_at,
                     tokenizer_prompt_tokens=prepared.prompt_tokens,
                     tokenizer_prompt_tokens_source=prepared.prompt_token_source,
                     requested_output_budget=prepared.output_tokens,
                     usage_footer_complete=response.usage is not None)
        return ModelResponse(text, usage, choice.finish_reason, reasoning_details)
