"""The live Plain path recovers saved JSON records without changing their arguments."""
import json

import pytest

from final.src.models.core_model import ModelResponse
from final.src.modular.generators import MethodInputGenerator
from final.src.modular.pipeline import generate_task_inputs
from final.src.modular.plain import PlainArm
from final.src.modular.tests.helpers import make_context


@pytest.mark.parametrize('suffix', ['\nExplanation follows.', '\n```\nExplanation follows.'])
def test_plain_keeps_complete_inputs_before_trailing_prose(tmp_path, suffix):
    response = ModelResponse('{"inputs":[{"arguments":{"xs":[1,2]}}]}' + suffix, {}, 'stop')
    result = PlainArm().decode_response(response, make_context(tmp_path, None))
    assert len(result['inputs']) == 1
    assert result['inputs'][0]['args'] == '([1, 2],)'
    assert result['response_repairs'] == ['complete_input_records_recovered']
    assert result['finish_reason'] == 'stop'


def test_live_pipeline_recovers_complete_records_with_budget_and_type_validation(tmp_path):
    text = ('{"inputs":[{"arguments":{"xs":[1,2]}},{"arguments":{"xs":"wrong type"}},'
            '{"arguments":{"xs":[3,4]}},{"arguments":{"xs":[5,6]}},{"arguments":{"xs":[')

    class Calls:
        def token_count(self, messages):
            return 1

        def complete(self, *args, **kwargs):
            return ModelResponse(text, {}, 'length')

    context = make_context(tmp_path, Calls(), budget=3)
    generator = MethodInputGenerator((PlainArm(),))
    generator.prepare_context(context)
    batch = generate_task_inputs(context, generator)
    result = batch['arms']['plain']
    assert [row['args'] for row in result['inputs']] == ['([1, 2],)', '([3, 4],)']
    assert len(result['rejected']) == 1 and result['rejected'][0]['index'] == 1
    assert result['finish_reason'] == 'length'
    assert result['response_repairs'] == ['complete_input_records_recovered']
    assert context.artifacts.read(context.task_directory + '/inputs.json') == batch


@pytest.mark.parametrize('text', [
    '{"inputs":[{"arguments":{"xs":[1,',
    'not a response',
    '{"inputs":{"arguments":{"xs":[1,2]}}}',
])
def test_plain_does_not_invent_missing_records_or_accept_invalid_envelopes(tmp_path, text):
    result = PlainArm().decode_response(ModelResponse(text, {}, 'length'), make_context(tmp_path, None))
    assert result['inputs'] == []
    assert result['rejected'] == [{'reason': 'invalid_response'}]


def test_plain_retains_python_literal_fallback(tmp_path):
    response = ModelResponse("{'inputs':[{'arguments':{'xs':[1,2]}},],}", {}, 'stop')
    result = PlainArm().decode_response(response, make_context(tmp_path, None))
    assert result['inputs'][0]['args'] == '([1, 2],)'
    assert result['response_repairs'] == ['python_literal_fallback']


def test_complete_large_json_does_not_acquire_the_recovery_size_limit(tmp_path):
    text = json.dumps({'inputs': [{'arguments': {'xs': [1, 2]}}], 'note': 'a' * 160001})
    result = PlainArm().decode_response(ModelResponse(text, {}, 'stop'), make_context(tmp_path, None))
    assert result['inputs'][0]['args'] == '([1, 2],)'
    assert 'response_repairs' not in result


def test_malformed_large_response_keeps_the_bounded_recovery_limit(tmp_path):
    text = '{"inputs":[{"arguments":{"xs":[1,2]}}],"note":"' + 'a' * 160001
    result = PlainArm().decode_response(ModelResponse(text, {}, 'length'), make_context(tmp_path, None))
    assert result['inputs'] == []
    assert result['rejected'] == [{'reason': 'invalid_response'}]
