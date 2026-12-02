"""Model factory kept separate from the transport implementations."""
from __future__ import annotations


OPENROUTER_DEFAULT_MODEL = 'recursive/flint-v1.0:free'
OPENROUTER_PROFILES = {
    'deepseek/deepseek-v4-flash': {
        'provider': 'baidu',
        'reasoning_effort': 'high',
        'price_per_million': {'prompt': .02646, 'completion': .05292},
        'max_price': {'prompt': .04, 'completion': .08},
        'supports_seed': False,
    },
    'z-ai/glm-5.3-flash': {
        'provider': 'relace',
        'reasoning_effort': 'high',
        'price_per_million': {'prompt': .0356, 'completion': .0815},
        'max_price': {'prompt': .05, 'completion': .10},
        'supports_seed': True,
    },
}


def create_model(*, backend=None, model_name=None, context=12288):
    if backend == 'qwen':
        from .model import QwenModel
        return QwenModel(context=context, timeout=300, expected_model=model_name)
    if backend == 'vertex':
        from .vertex import VertexAIModel
        return VertexAIModel(model=model_name, context=context, timeout=300)
    if backend == 'openrouter':
        from .openrouter import OpenRouterModel
        return OpenRouterModel(model=model_name, context=context)
    from .model import TransportError
    raise TransportError('configuration', 'UnknownModelBackend')
