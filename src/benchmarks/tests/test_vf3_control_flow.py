import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from src.benchmarks import vf3_control_flow as sequence
from src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME, VF3_HYBRID_ARM_NAMES
from src.modular.artifacts import ArtifactStore
from src.modular.context import PipelineSettings
from src.modular.input_prompts import input_prompt_blocks
from src.modular.references import TaskReferencePrograms
from src.modular.spec_obligation.evidence import Evidence
from src.modular.spec_obligation.prompts import messages


def test_cli_prepare_and_reopen_without_model_or_prefect(tmp_path, monkeypatch):
    monkeypatch.setattr(sequence.DatasetLoader, 'load_tasks', lambda self: [{'task_id': 'HumanEval/0'}])
    monkeypatch.setattr(sequence, 'private_endpoint', lambda *args: pytest.fail('credentials during prepare'))
    monkeypatch.setattr(sequence, 'create_model', lambda **kwargs: pytest.fail('model during prepare'))
    cohort = tmp_path / 'fixture.json'
    cohort.write_text(json.dumps({'tasks': [
        {'task_id': 'HumanEval/0', 'generated': 0, 'base_pass': 0, 'programs': []}]}))
    output = tmp_path / 'new'
    arguments = [str(output), '--prepare', '--dataset', 'he-py', '--cohort', str(cohort)]
    sequence.main(arguments)
    assert sequence.read(output / 'config_snapshot.json')['task_count'] == 1
    assert sequence.read(output / 'status.json')['state'] == 'prepared'
    assert (output / 'runtime/cohort.json').read_bytes() == cohort.read_bytes()
    assert not (output / 'runtime/src/orchestration').exists()
    with pytest.raises(FileExistsError):
        sequence.main(arguments)

    sequence.save(output / 'status.json', {'state': 'complete'})
    subprocess.run([sys.executable, '-m', 'src.benchmarks.vf3_control_flow', str(output)], check=True)
    assert sequence.read(output / 'status.json') == {'state': 'complete'}


def test_generation_failure_keeps_progress_for_other_tasks(tmp_path, monkeypatch):
    tasks = [{'task_id': f'HumanEval/{n}', 'entry_point': 'f', 'prompt': 'def f(x):\n    pass\n'}
             for n in (0, 1)]
    cohort = {t['task_id']: {'programs': [{'id': 0, 'code': 'def f(x): return x',
                                         'base': {'status': 'pass'}}]} for t in tasks}

    class Method:
        name = 'fixture'

        def run(self, context):
            if context.task_number == 0:
                raise ValueError('fixture generation failed')
            return {'inputs': []}

    monkeypatch.setattr(sequence, 'selected_arms', lambda _: (Method(),))
    with pytest.raises(ValueError, match='fixture generation failed'):
        sequence.generate_stage(tmp_path, 'control_flow', tasks,
                                {t['task_id']: {} for t in tasks}, cohort,
                                {'generation_workers': 1}, PipelineSettings(), object())
    status = sequence.read(tmp_path / 'status.json')
    assert status['tasks_done'] == 2 and status['failed_tasks'] == 1
    assert (tmp_path / 'control_flow/tasks/1/inputs.json').exists()
    assert not (tmp_path / 'control_flow/tasks/0/inputs.json').exists()


def test_parallel_evaluation_reuses_checkpoints_and_keeps_contexts_separate(tmp_path, monkeypatch):
    from threading import Barrier

    store = ArtifactStore(tmp_path / 'evaluation')
    saved = {'task_id': 'HumanEval/0', 'arms': {}, 'base_pass': 1}
    store.write('tasks/0/result.json', saved)
    contexts = [SimpleNamespace(task_directory=f'tasks/{n}', number=n) for n in range(3)]
    barrier = Barrier(2)
    observed = []

    def oracle(context, **kwargs):
        observed.append(context.number)
        barrier.wait(timeout=5)
        context.oracle = context.number

    def puts(context):
        assert context.oracle == context.number
        result = {'task_id': f'HumanEval/{context.number}', 'arms': {}, 'base_pass': 1}
        store.write(context.task_directory + '/result.json', result)
        return result

    monkeypatch.setattr(sequence, 'run_reference_oracle', oracle)
    monkeypatch.setattr(sequence, 'evaluate_puts', puts)
    _, rows = sequence.evaluate_stage(tmp_path, 'evaluation', store, contexts, object(),
                                     tmp_path / 'new-lock-directory/native.lock', workers=2)
    assert sorted(observed) == [1, 2]
    assert {r['task_id'] for r in rows} == {'HumanEval/0', 'HumanEval/1', 'HumanEval/2'}
    assert store.read('tasks/0/result.json') == saved
    assert sequence.read(tmp_path / 'status.json')['tasks_done'] == 3


@pytest.mark.parametrize('dataset', ['he-py', 'mbpp-py'])
def test_vf3_inputs_reach_control_flow_before_oracle(dataset, tmp_path, monkeypatch):
    task = {'task_id': 'HumanEval/1', 'entry_point': 'f', 'prompt': 'def f(x: int):\n    pass\n',
            'canonical_solution': '    return x\n', 'test': ''}
    contract = '\n    assert x >= 0\n' if dataset == 'he-py' else ''
    if dataset == 'mbpp-py':
        task.update(task_id='MBPP/1', language='python', prompt='Return a nonnegative x.',
                    canonical_solution='def f(x: int):\n    if x < 0:\n        raise ValueError()\n    return x\n')
    task_id = task['task_id']
    cohort = {task_id: {'programs': [{'id': 0, 'code': 'def f(x):\n    if x > 0:\n        return 0\n    return x\n',
                                    'base': {'status': 'pass', 'calls': [], 'coverage': {'lines': [], 'arcs': []}}}],
                        'base_input_keys': []}}
    arms = {name: {'inputs': [{'args': '(1,)', 'kwargs': '{}'}, {'args': '(-1,)', 'kwargs': '{}'}]}
            for name in VF3_HYBRID_ARM_NAMES}
    arms[VF3_HYBRID_ARM_NAMES[0]]['inputs'].append({'args': '(1, 2)', 'kwargs': '{}'})
    prior = ArtifactStore(tmp_path / 'vf3')
    prior.write('tasks/1/inputs.json', {'task_id': task_id, 'arms': arms})
    task_context = input_prompt_blocks(task, cohort[task_id]['programs'], contract, 20)['task_context']
    assert ('\nCONTRACT:\n' in task_context) == bool(contract)
    class FixtureControlFlow:
        name = REPAIRED_OBLIGATION_ARM_NAME

        def run(self, context):
            assert not prior.exists('tasks/1/oracle_valid.json')
            assert not prior.exists('tasks/1/result.json')
            assert [row['args'] for row in context.extensions['prior_stage_inputs']] == [
                '(1,)', '(-1,)', '(1,)', '(-1,)',
            ]
            evidence = Evidence(context, self.name)
            assert evidence.key({'args': '(1,)', 'kwargs': '{}'}) in evidence.base_keys
            assert 3 in evidence.programs[0]['base']['coverage']['lines']
            context.calls = SimpleNamespace(token_count=lambda _: 1)
            payload = json.loads(messages(context, evidence, phase='propose')[-1]['content'])
            assert ('contract' in payload) == bool(contract)
            assert 'trusted_contract' not in payload
            return {'inputs': [{'args': '(2,)', 'kwargs': '{}'}]}

    monkeypatch.setattr(sequence, 'selected_arms', lambda _: (FixtureControlFlow(),))
    monkeypatch.setattr(sequence.DatasetLoader, 'load_tasks', lambda _: [task])
    monkeypatch.setattr(sequence.DatasetLoader, 'load_metadata', lambda _: {task_id: {'contract': contract, 'atol': 0}})
    monkeypatch.setattr(sequence.DatasetLoader, 'load_reference_programs', lambda _: TaskReferencePrograms())
    monkeypatch.setattr(sequence, 'load_model_environment', lambda *_: None)
    monkeypatch.setattr(sequence, 'create_model', lambda **_: SimpleNamespace(check_endpoint=lambda: {}))
    monkeypatch.setenv('CONCEPTTESTER_WORKSPACE', str(tmp_path))
    settings = PipelineSettings()
    config = {
        'dataset': dataset, 'generation_workers': 1, 'model_name': 'fixture',
        'inputs_per_task': settings.input_budget, 'completion_tokens': settings.input_tokens,
        'context_tokens': settings.context_tokens, 'temperature': settings.input_temperature,
        'seed': settings.input_seed, 'reference_seed': settings.reference_seed,
        'timeout_seconds': settings.timeout_seconds, 'scorer': settings.scorer,
        'stages': {'vf3': VF3_HYBRID_ARM_NAMES, 'control_flow': (REPAIRED_OBLIGATION_ARM_NAME,)},
        'base_pass_put_count': 1,
    }
    sequence.save(tmp_path / 'cohort.json', {'tasks': [{'task_id': task_id, **cohort[task_id]}]})
    sequence.run(tmp_path, config, {
        'workspace': str(tmp_path), 'runtime': str(tmp_path), 'native_lock': str(tmp_path / 'native.lock'),
    })
    vf3_result = prior.read('tasks/1/result.json')
    cf_result = ArtifactStore(tmp_path / 'control_flow').read('tasks/1/result.json')
    assert prior.exists('tasks/1/oracle_0.json')
    assert not prior.exists('tasks/1/reference_0.json')
    assert sum(row['valid_inputs'] for row in vf3_result['arms'].values()) == 2
    assert vf3_result['outcomes']['0']['retested'] == [0]
    assert cf_result['arms'][REPAIRED_OBLIGATION_ARM_NAME]['detected_put_ids'] == ['0']


def test_control_flow_usage_counts_split_rounds_and_archived_attempts(tmp_path):
    from src.modular.catalogue_reporting import usage_by_arm
    from src.runtime.artifacts import save

    for name in ('control_flow_round_5', 'control_flow_round_5_unknown_attempt_0000'):
        save(tmp_path / 'tasks' / '0' / 'calls' / name / 'attempt.json', {})
    usage = usage_by_arm(tmp_path, ['control_flow'])
    assert usage['control_flow']['calls'] == 2
