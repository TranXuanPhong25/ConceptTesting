import json
from types import SimpleNamespace

import pytest

from final.src.benchmarks import vf3_control_flow as sequence
from final.src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME, VF3_HYBRID_ARM_NAMES
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.context import PipelineSettings
from final.src.modular.input_prompts import input_prompt_blocks
from final.src.modular.references import TaskReferencePrograms
from final.src.modular.spec_obligation.evidence import Evidence
from final.src.modular.spec_obligation.prompts import messages


@pytest.mark.parametrize('dataset', ['he-py', 'mbpp-py'])
def test_only_vf3_calls_admitted_by_oracle_reach_control_flow(dataset, tmp_path, monkeypatch):
    task = {'task_id': 'HumanEval/1', 'entry_point': 'f', 'prompt': 'def f(x: int):\n    pass\n',
            'canonical_solution': '    return x\n', 'test': ''}
    contract = '\n    assert x >= 0\n' if dataset == 'he-py' else ''
    if dataset == 'mbpp-py':
        task.update(task_id='MBPP/1', language='python', prompt='Return a nonnegative x.',
                    canonical_solution='def f(x: int):\n    if x < 0:\n        raise ValueError()\n    return x\n')
    tasks, metadata = sequence.make_tasks(SimpleNamespace(config=dataset, load_tasks=lambda: [task],
        load_metadata=lambda: {task['task_id']: {'contract': contract, 'atol': 0}}))
    task = tasks[0]
    task_id = task['task_id']
    cohort = {task_id: {'programs': [{'id': 0, 'code': 'def f(x):\n    if x > 0:\n        return 0\n    return x\n',
                                    'base': {'status': 'pass', 'calls': [], 'coverage': {'lines': [], 'arcs': []}}}],
                        'base_input_keys': []}}
    arms = {name: {'inputs': [{'args': '(1,)', 'kwargs': '{}'}, {'args': '(-1,)', 'kwargs': '{}'}]}
            for name in VF3_HYBRID_ARM_NAMES}
    ArtifactStore(tmp_path / 'vf3').write('tasks/1/inputs.json', {'task_id': task_id, 'arms': arms})
    config = {'dataset': dataset, 'generation_workers': 1}
    task_context = input_prompt_blocks(task, cohort[task_id]['programs'], contract, 20)['task_context']
    assert ('\nCONTRACT:\n' in task_context) == bool(contract)
    stage_args = (tasks, metadata, cohort, config, PipelineSettings(), None,
                  TaskReferencePrograms(), tmp_path / 'native.lock')
    prior, vf3_results = sequence.run_stage(tmp_path, 'vf3', *stage_args)
    assert sum(row['valid_inputs'] for row in vf3_results[0]['arms'].values()) == 2
    assert prior.exists('tasks/1/oracle_0.json')
    assert not prior.exists('tasks/1/reference_0.json')
    assert vf3_results[0]['outcomes']['0']['retested'] == [0]

    class FixtureControlFlow:
        name = REPAIRED_OBLIGATION_ARM_NAME

        def run(self, context):
            assert [row['args'] for row in context.extensions['prior_stage_inputs']] == ['(1,)']
            evidence = Evidence(context, self.name)
            assert evidence.key({'args': '(1,)', 'kwargs': '{}'}) in evidence.base_keys
            assert 3 in evidence.programs[0]['base']['coverage']['lines']
            context.calls = SimpleNamespace(token_count=lambda _: 1)
            payload = json.loads(messages(context, evidence, phase='propose')[-1]['content'])
            assert ('contract' in payload) == bool(contract)
            assert 'trusted_contract' not in payload
            return {'inputs': [{'args': '(2,)', 'kwargs': '{}'}]}

    monkeypatch.setattr(sequence, 'selected_arms', lambda _: (FixtureControlFlow(),))
    _, flow_results = sequence.run_stage(tmp_path, 'control_flow', *stage_args, prior=prior)
    assert flow_results[0]['arms'][REPAIRED_OBLIGATION_ARM_NAME]['detected_put_ids'] == ['0']
