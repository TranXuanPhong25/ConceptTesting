import json
from pathlib import Path
import shutil

import pytest

from final.src.benchmarks.normal_ablation import InputsOnlyArm, cf_payload, pin_cf, first_round_result, reuse_full
from final.src.models.core_model import ModelResponse
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.black_box import EpBvaArm, DecisionTableArm
from final.src.modular.context import PipelineSettings, TaskContext
from final.src.modular.input_prompts import input_prompt_blocks
from final.src.modular.plain import PlainArm


TASK = {'task_id': 'HumanEval/0', 'entry_point': 'f', 'prompt': 'def f(x: int):\n    pass\n', 'test': ''}


@pytest.mark.parametrize('base', [EpBvaArm(), DecisionTableArm(), PlainArm()])
def test_inputs_only_two_rounds_keep_technique_without_concept_metadata(tmp_path, base):
    arm = InputsOnlyArm(base)
    schema = arm.response_type(TASK).model_json_schema()
    assert set(schema['properties']) == {'inputs'}
    assert schema['properties']['inputs']['maxItems'] == 20
    text = json.dumps(schema)
    for name in ('catalogue', 'predicate', 'covers', 'condition_predicates'):
        assert name not in text

    class Calls:
        def __init__(self):
            self.requests = []

        def token_count(self, messages):
            return 100

        def complete(self, task_number, name, messages, **kwargs):
            start = 1 if name.endswith('_initial') else 21
            self.requests.append((name, messages, kwargs))
            return ModelResponse(json.dumps({'inputs': [{'arguments': {'x': n}} for n in range(start, start + 20)]}), {}, 'stop')

    calls = Calls()
    context = TaskContext(TASK, {}, ArtifactStore(tmp_path), PipelineSettings(), calls=calls,
                          cohort_task={'base_input_keys': [], 'programs': []})
    context.packet = {'prompt_blocks': input_prompt_blocks(TASK, [], '', 20)}
    result = arm.run(context)
    assert len(result['inputs']) == 40
    assert len(calls.requests) == 2
    assert result['catalogue_status'] == 'off'
    assert 'catalogue and inputs' not in calls.requests[0][1][-1]['content']
    payload = json.loads(calls.requests[1][1][-1]['content'])
    assert set(payload) == {'instruction', 'retained_inputs'}
    assert len(payload['retained_inputs']) == 20
    if not isinstance(base, PlainArm):
        assert base.soft_example in calls.requests[0][1][-1]['content']
        assert calls.requests[0][2]['response_format']['type'] == 'json_schema'
    else:
        assert calls.requests[0][2]['response_format'] is None
        assert arm.build_prompt(context.packet) == base.build_prompt(context.packet)
        assert 'normally <=30' not in arm.build_prompt(context.packet)
    assert calls.requests[1][2]['response_format'] is None


def test_cf_without_concept_keeps_prior_and_structural_feedback():
    context = type('Context', (), {'extensions': {'ablation_concept': False}})()
    payload = {'phase': 'construct', 'response_contract': 'old', 'coverage_targets': [{'id': 'T1'}],
               'seed_feedback': [{'target_id': 'T1', 'status': 'miss'}], 'prior_stage_summary': {'total_prior_inputs': 40},
               'obligations': [{'id': 'O1'}], 'soft_examples': ['example'], 'programs': [{'program_id': 0}]}
    pure = cf_payload(context, payload)
    assert 'obligations' not in pure and 'soft_examples' not in pure
    for key in ('coverage_targets', 'seed_feedback', 'prior_stage_summary', 'programs'):
        assert pure[key] == payload[key]
    assert 'Even with no uncovered structural targets' in pure['response_contract']
    context.extensions['ablation_concept'] = True
    full = cf_payload(context, payload)
    assert full['obligations'] == payload['obligations']
    assert 'Use the supplied obligations' in full['response_contract']
    assert payload['response_contract'] == 'old'

    proposal = cf_payload(context, {**payload, 'phase': 'propose'})
    assert 'strategies must be an object, use {} when unsupported' in proposal['response_contract']
    assert 'strategies may be null' not in proposal['response_contract']


def test_cf_concept_keeps_drafts_and_requests_model_predicate_feedback():
    context = type('Context', (), {'extensions': {'ablation_concept': True}})()
    payload = {
        'phase': 'construct', 'response_contract': 'inputs and predicate_review',
        'obligations': [{'id': 'O1', 'predicate': 'x > 0'}],
        'draft_inputs': [{'args': '(1,)', 'kwargs': '{}'}],
        'seed_feedback': [{'target_id': 'T1', 'status': 'miss'}],
    }
    full = cf_payload(context, payload)
    assert 'predicate_review' in full['response_contract']
    assert 'correction reflected in the returned inputs' in full['response_contract']
    assert full['draft_inputs'] == payload['draft_inputs']
    assert full['seed_feedback'] == payload['seed_feedback']
    context.extensions['ablation_concept'] = False
    pure = cf_payload(context, payload)
    assert 'predicate_review' not in pure['response_contract']
    assert 'obligations' not in pure
    assert pure['draft_inputs'] == payload['draft_inputs']


def test_cf_pin_preserves_old_files_and_removes_early_construct_skip(tmp_path):
    source = Path(__file__).resolve().parents[2] / 'modular/spec_obligation'
    target = tmp_path / 'final/src/modular/spec_obligation'
    shutil.copytree(source, target)
    pin_cf(tmp_path)
    arm = (target / 'arm.py').read_text()
    assert "phase == 'construct' and not (targets or selected_obligations or failed_proposal)" not in arm
    assert "context.extensions['ablation_sampling']" in arm
    assert "context.extensions['ablation_concept']" in arm
    assert 'cf_payload(context, payload)' in (target / 'prompts.py').read_text()
    compile(arm, str(target / 'arm.py'), 'exec')
    compile((target / 'prompts.py').read_text(), str(target / 'prompts.py'), 'exec')


def test_first_round_detection_only_counts_first_round_witnesses(tmp_path):
    store = ArtifactStore(tmp_path)
    context = TaskContext(TASK, {}, store, PipelineSettings())
    context.inputs = {'arms': {'plain': {'inputs': []}}}
    first = {'args': '(1,)', 'kwargs': '{}'}
    second = {'args': '(2,)', 'kwargs': '{}'}
    store.write('tasks/0/plain/first_round_inputs.json', [first])
    store.write('tasks/0/oracle_valid.json', {'tests': [first, second], 'arm_indices': {'plain': [0, 1]}})
    result = {'outcomes': {'0': {'failing': [1]}, '1': {'failing': [0, 1]}}}
    assert first_round_result(context, 'plain', result) == {'valid_inputs': 1, 'detected_put_ids': ['1']}


def test_reused_skipped_task_does_not_require_a_packet_or_calls(tmp_path):
    source = tmp_path / 'source'
    store = ArtifactStore(source)
    store.write('tasks/0/inputs.json', {'task_id': 'HumanEval/0', 'skip': 'no_base_pass'})
    output = tmp_path / 'output'
    reuse_full(output, {'full_sources': {EpBvaArm.name: str(source)}, 'source': str(source)}, [TASK])
    assert json.loads((output / 'vf3_full/tasks/0/packet.json').read_text())['skip'] == 'no_base_pass'
