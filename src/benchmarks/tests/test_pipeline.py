import json
from threading import Barrier

import pytest

from src.benchmarks.datasets import DatasetLoader
from src.benchmarks.pipeline import adapter_task, load_candidates, preview, run_benchmark
from src.models.core_model import ModelResponse
from src.modular.artifacts import ArtifactStore
from src.modular.input_prompts import input_prompt_blocks


@pytest.fixture(autouse=True)
def synthetic_mbpp_metadata(monkeypatch):
    # These tests use synthetic functions under real task IDs, not benchmark tasks.
    monkeypatch.setattr(DatasetLoader, 'load_metadata', lambda _: {
        f'MBPP/{number}': {'contract': '', 'atol': 0} for number in (2, 11, 12, 13)
    })


def fixture_task():
    return adapter_task({
        'task_id': 'MBPP/11',
        'language': 'python',
        'prompt': 'Add one.',
        'entry_point': 'f',
        'canonical_solution': 'def f(x):\n    return x+1\n',
        'test': 'assert f(1)==2',
        'tests': ['assert f(1)==2'],
        'test_setup_code': '',
    })


def test_mbpp_pipeline_inputs_are_idempotent_and_pass_contract_without_reference(monkeypatch):
    task = fixture_task()
    task['reference_source'] += '# reference-only-marker\n'
    contract = '\n    assert x >= 0\n'
    monkeypatch.setattr(DatasetLoader, 'load_metadata', lambda _: {
        'MBPP/11': {'contract': contract, 'atol': 0}
    })
    loader = DatasetLoader('mbpp-py')
    first, meta = loader.load_pipeline_inputs([task])
    second, _ = loader.load_pipeline_inputs(first)
    assert first == second
    assert first[0]['prompt'] == 'def f(x):\n    """Add one."""\n'
    assert meta['MBPP/11'] == {'contract': contract, 'atol': 0}

    blocks = input_prompt_blocks(first[0], [{'id': 'p', 'code': 'def f(x): return 2'}], contract, 20)
    assert 'reference-only-marker' not in blocks['task_context']
    assert 'Add one.' in blocks['task_context']
    assert '\nCONTRACT:\n' in blocks['task_context']
    assert 'assert x >= 0' in blocks['task_context']


def test_candidate_import_rejects_unknown_and_duplicate_ids(tmp_path):
    path = tmp_path / 'puts.jsonl'
    row = {'task_id': 'MBPP/11', 'id': 'p', 'code': 'def f(x): return x'}
    path.write_text(json.dumps(row) + '\n' + json.dumps(row) + '\n')
    with pytest.raises(ValueError, match='duplicate'):
        load_candidates(path, [fixture_task()])


def test_preview_missing_cohort_does_no_execution():
    description = preview({'dataset': 'mbpp', 'task_numbers': [11]})
    assert description['requested_task_count'] == 1
    assert description['cohort_status'] == 'pending'
    assert description['base_pass_put_count'] is None
    assert description['config']['arms'] == ['plain', 'ep_bva_vf3_hybrid', 'decision_table_vf3_hybrid']
    assert description['logical_calls_by_arm'] == {
        'plain': 1,
        'ep_bva_vf3_hybrid': 2,
        'decision_table_vf3_hybrid': 2,
    }
    assert description['logical_call_cap'] == 5


def test_vf3_arms_require_qwen_or_openrouter_backend():
    with pytest.raises(ValueError, match='qwen or openrouter'):
        preview({'dataset': 'mbpp', 'task_numbers': [11], 'backend': 'vertex'})


def test_mbpp_plain_and_vf3_use_shared_pipeline_oracle_and_replay(tmp_path, monkeypatch):
    from src.modular import reference_oracle

    task = fixture_task()
    cohort = {'MBPP/11': [{'id': 'p', 'code': 'def f(x):\n    return 2\n'}]}
    store = ArtifactStore(tmp_path / 'run')

    class Calls:
        model_id = 'fixture'

        def __init__(self):
            self.call_names = []
            self.response_formats = {}

        def token_count(self, messages):
            return 50

        def complete(self, number, call_name, messages, **kwargs):
            assert not store.exists('tasks/11/inputs.json')
            self.call_names.append(call_name)
            self.response_formats[call_name] = kwargs.get('response_format')
            if call_name == 'plain':
                return ModelResponse(json.dumps({'inputs': [{'arguments': {'x': 1}}, {'arguments': {'x': 3}}, {'x': 4}]}))
            if call_name == 'ep_bva_vf3_hybrid_initial':
                return ModelResponse(json.dumps({
                    'catalogue': {
                        'status': 'applicable',
                        'nominal': {'x': 0},
                        'classes': [{'id': 'E1', 'predicate': 'x >= 0'}],
                        'boundaries': [{
                            'id': 'B1', 'parameter': 'x', 'transform': 'identity',
                            'numeric_kind': 'integer', 'lower': 0, 'upper': None, 'step': 1, 'context': {},
                        }],
                    },
                    'inputs': [{'arguments': {'x': 0}, 'covers': ['E1', 'B1']}],
                }))
            return ModelResponse(json.dumps({
                'catalogue': {'gap_classes_or_rules': ['negative']},
                'inputs': [{'arguments': {'x': -2}, 'covers': []}],
            }))

    real_execute = reference_oracle.execute

    def guarded_execute(job):
        assert store.exists('tasks/11/inputs.json')
        return real_execute(job)

    monkeypatch.setattr(reference_oracle, 'execute', guarded_execute)
    calls = Calls()
    config = {'dataset': 'mbpp', 'task_numbers': [11], 'arms': ['plain', 'ep_bva_vf3_hybrid']}
    result = run_benchmark([task], cohort, store, config, calls=calls)

    assert calls.call_names == ['plain', 'ep_bva_vf3_hybrid_initial', 'ep_bva_vf3_hybrid_feedback']
    assert calls.response_formats['ep_bva_vf3_hybrid_initial'] is not None
    assert calls.response_formats['ep_bva_vf3_hybrid_feedback'] is None
    assert result['arms']['plain']['valid_inputs'] == 1
    assert result['arms']['plain']['detected'] == 1
    assert store.read('tasks/11/inputs.json')['arms']['plain']['rejected'] == [
        {'index': 2, 'reason': 'invalid_literal'},
    ]
    assert result['arms']['ep_bva_vf3_hybrid']['valid_inputs'] == 2
    assert result['arms']['ep_bva_vf3_hybrid']['detected'] == 1
    assert result['evaluated_base_pass'] == 1
    assert store.exists('tasks/11/oracle_0.json')
    assert not store.exists('tasks/11/reference_0.json')
    assert store.read('tasks/11/oracle_valid.json')['rejected'][0]['reason'] == 'base_duplicate'
    assert store.exists('tasks/11/evaluation/p_retry_1.json')

    monkeypatch.setattr(reference_oracle, 'execute', lambda *a, **k: pytest.fail('execution during replay'))
    replay = run_benchmark([task], cohort, ArtifactStore(store.directory, read_only=True), config)
    assert replay == result


def test_parallel_generation_uses_frozen_base_verdicts(tmp_path):
    tasks = [dict(fixture_task(), task_id=f'MBPP/{number}') for number in (11, 12, 13)]
    cohort = {
        task['task_id']: [
            {
                'id': 'ok',
                'code': 'def f(x): return x+1',
                'base': {
                    'status': 'pass' if index < 2 else 'fail',
                    'calls': [{'args': '(1,)', 'kwargs': '{}'}],
                    'input_keys': [],
                },
            },
            {'id': 'rejected', 'code': 'def f(x): return 0', 'base': {'status': 'fail'}},
        ]
        for index, task in enumerate(tasks)
    }
    store = ArtifactStore(tmp_path / 'run')
    barrier = Barrier(2)

    class Calls:
        model_id = 'fixture'

        def token_count(self, messages):
            assert 'rejected' not in str(messages)
            return 50

        def complete(self, *args, **kwargs):
            barrier.wait(timeout=5)
            return ModelResponse('{"inputs":[{"arguments":{"x":3}}]}')

    result = run_benchmark(
        tasks,
        cohort,
        store,
        {'arms': ['plain']},
        calls=Calls(),
        use_saved_base=True,
        generation_workers=2,
    )
    assert result['evaluated_base_pass'] == 2
    assert result['arms']['plain']['valid_inputs'] == 2
    assert result['skips'] == [{'task_id': 'MBPP/13', 'reason': 'no_base_pass'}]


def test_replay_reads_saved_results_without_generation_provenance(tmp_path):
    store = ArtifactStore(tmp_path / 'run')

    class Calls:
        model_id = 'fixture'

        def token_count(self, messages):
            return 50

        def complete(self, number, arm, messages, **options):
            store.write(f'tasks/{number}/calls/{arm}/request.json', {'messages': messages})
            store.write(f'tasks/{number}/calls/{arm}/response.json', {'text': 'fixture', 'usage': {}})
            return ModelResponse(json.dumps({'inputs': [{'arguments': {'x': 3}}]}))

    cohort = {'MBPP/11': [{'id': 'p', 'code': 'def f(x): return 2'}]}
    values = {'arms': ['plain']}
    expected = run_benchmark([fixture_task()], cohort, store, values, calls=Calls())
    store.path('tasks/11/calls/plain/request.json').unlink()
    assert not store.exists('generation_frozen.json')
    assert not store.exists('execution_frozen.json')
    replay = ArtifactStore(store.directory, read_only=True)
    assert run_benchmark([], {}, replay, {}) == expected


def test_mbpp_preview_control_flow_4tool_leaves_caps_pending_and_validates_tool_dir():
    description = preview({
        'dataset': 'mbpp',
        'task_numbers': [11],
        'arms': ['control_flow_4tool'],
        'context_tokens': 40960,
        'completion_tokens': 8192,
    })
    assert description['logical_call_cap'] == 'pending'
    assert description['transport_attempt_cap'] == 'pending'
    assert description['completion_token_cap'] == 'pending'

    with pytest.raises(ValueError, match='control_flow_4tool'):
        preview({'dataset': 'mbpp', 'task_numbers': [11], 'arms': ['plain'], 'tool_runs_dir': 'final/out/x'})


def test_mbpp_control_flow_4tool_end_to_end_with_tuple_args_mixed_arms_and_replay(tmp_path):
    from src.modular.control_flow import ControlFlowFourToolArm, ControlFlowSettings

    task = adapter_task({
        'task_id': 'MBPP/2',
        'language': 'python',
        'prompt': 'Return shared elements of two tuples; if empty return empty tuple.',
        'entry_point': 'similar_elements',
        'canonical_solution': (
            'def similar_elements(a, b):\n'
            '    if not a:\n'
            '        return ()\n'
            '    shared = sorted(set(a) & set(b))\n'
            '    if len(shared) > 1:\n'
            '        return tuple(shared)\n'
            '    return tuple(shared)\n'
        ),
        'test': 'assert similar_elements((1, 2), (2, 3)) == (2,)',
        'tests': ['assert similar_elements((1, 2), (2, 3)) == (2,)'],
        'test_setup_code': '',
    })
    buggy_code = (
        'def similar_elements(a, b):\n'
        '    if not a:\n'
        '        return ()\n'
        '    shared = sorted(set(a) & set(b))\n'
        '    if len(shared) > 1:\n'
        '        return ()\n'
        '    return tuple(shared)\n'
    )
    cohort = {'MBPP/2': [{'id': 'p0', 'code': buggy_code}]}

    tools_dir = tmp_path / 'mbpp_tools'
    receipt_path = tools_dir / 'tasks' / '2' / '0' / 'crosshair' / 'receipt.json'
    receipt_path.parent.mkdir(parents=True)
    receipt_path.write_text(json.dumps({
        'task_id': 'MBPP/2',
        'put': 0,
        'tool': 'crosshair',
        'base': 'pass',
        'calls': [{'args': '((), (1,))', 'kwargs': '{}'}],
    }))

    class FixtureCalls:
        model_id = 'fixture'

        def __init__(self):
            self.cf_payloads = []

        def token_count(self, messages):
            return 100

        def complete(self, number, arm_name, messages, **kwargs):
            if arm_name == 'plain':
                return ModelResponse(json.dumps({
                    'inputs': [{'arguments': {
                        'a': {'__python_type__': 'tuple', 'items': [1]},
                        'b': {'__python_type__': 'tuple', 'items': [1]},
                    }}]
                }), finish_reason='stop')
            payload = json.loads(messages[-1]['content'])
            assert 'contract' not in payload
            self.cf_payloads.append(payload)
            target = next(t for t in payload['targets'] if t['line'] == 6)
            return ModelResponse(json.dumps({
                'concepts': [{
                    'id': 'multi_shared',
                    'target_id': target['id'],
                    'name': 'Multiple shared elements',
                    'input_relation': 'a and b share at least 2 values',
                    'instruction': 'Provide two tuples sharing 2 elements.',
                    'evidence_lines': [2, 4, 5, 6],
                    'predicate': '',
                    'strategies': {},
                }],
                'inputs': [{
                    'arguments': {
                        'a': {'__python_type__': 'tuple', 'items': [1, 2, 3]},
                        'b': {'__python_type__': 'tuple', 'items': [2, 3, 4]},
                    },
                    'concept_id': 'multi_shared',
                }],
            }), finish_reason='stop')

    def make_cf_4tool():
        arm = ControlFlowFourToolArm(ControlFlowSettings(rounds=1), tool_runs_dir=tools_dir)

        def fake_trace(ctx, program, records):
            out = []
            for rec in records:
                if rec['args'] == '((), (1,))':
                    out.append({'domain': 'valid', 'status': 'executed', 'coverage': {
                        'lines': [1, 2, 3], 'arcs': [[-1, 2], [2, 3], [3, -1]],
                    }})
                else:
                    out.append({'domain': 'valid', 'status': 'executed', 'coverage': {
                        'lines': [1, 2, 4, 5, 6], 'arcs': [[-1, 2], [2, 4], [4, 5], [5, 6], [6, -1]],
                    }})
            return out

        arm.trace = fake_trace
        return arm

    store = ArtifactStore(tmp_path / 'mbpp_run')
    calls = FixtureCalls()
    config = {
        'dataset': 'mbpp',
        'task_numbers': [2],
        'arms': ['plain', 'control_flow_4tool'],
        'context_tokens': 40960,
        'completion_tokens': 8192,
        'tool_runs_dir': str(tools_dir),
    }
    result = run_benchmark(
        [task],
        cohort,
        store,
        config,
        calls=calls,
        arm_factories={'control_flow_4tool': make_cf_4tool},
    )
    assert len(calls.cf_payloads) == 1
    assert {t['id'] for t in calls.cf_payloads[0]['targets']} == {'p0:C1:6', 'p0:C2:5:6'}
    assert result['arms']['plain']['detected'] == 0
    assert result['arms']['control_flow_4tool']['detected'] == 1
    assert result['control_flow_4tool']['base_targets_before_4tool'] == 4
    assert result['control_flow_4tool']['residual_targets_after_4tool'] == 2
    assert result['control_flow_4tool']['targets_eliminated_by_4tool'] == 2
    assert store.exists('tasks/2/oracle_0.json')
    assert store.exists('tasks/2/evaluation/p0_retry_1.json')

    replay = run_benchmark(
        [task],
        cohort,
        ArtifactStore(store.directory, read_only=True),
        config,
        base_runner=lambda *a, **k: pytest.fail('base_runner called during replay'),
    )
    assert replay == result


def test_mbpp_control_flow_obligation_arm_runs_on_shared_pipeline(tmp_path):
    task = fixture_task()
    cohort = {'MBPP/11': [{'id': 'p0', 'code': 'def f(x):\n    if x == 1:\n        return 2\n    return 0\n'}]}
    store = ArtifactStore(tmp_path / 'obligation_run')

    class Calls:
        model_id = 'fixture'

        def token_count(self, messages):
            return 100

        def complete(self, number, call_name, messages, **kwargs):
            payload = json.loads(messages[-1]['content'])
            assert 'contract' not in payload
            assert 'trusted_contract' not in payload
            if call_name.endswith('_propose'):
                return ModelResponse(json.dumps({
                    'inputs': [{'arguments': {'x': 5}, 'target_id': payload['coverage_targets'][0]['id']}],
                    'obligations': [{
                        'program_id': 'p0', 'line': 4, 'requirement': 'Add one.',
                        'pattern': 'hardcoded constant', 'scenario': 'x != 1 returns wrong constant',
                        'instruction': 'pick x = 5', 'counterexample': 'spec requires 0 for x != 1',
                        'predicate': 'x != 1', 'strategies': {},
                    }],
                }))
            return ModelResponse(json.dumps({
                'inputs': [{'arguments': {'x': 7}, 'target_id': None, 'obligation_id': None}],
            }))

    result = run_benchmark(
        [task],
        cohort,
        store,
        {'dataset': 'mbpp', 'task_numbers': [11], 'arms': ['control_flow_obligation_v1_repair']},
        calls=Calls(),
    )
    assert result['arms']['control_flow_obligation_v1_repair']['detected'] == 1
    assert store.exists('tasks/11/oracle_0.json')
    assert store.exists('tasks/11/evaluation/p0_retry_1.json')
