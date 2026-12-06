from pathlib import Path
import shutil

from final.src.benchmarks.cf_model_predicate import CF, pin_no_sampling, project_saved_result
from final.src.benchmarks.cf_predicate_ablation import unmeasured_scenario
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.common.membership import membership_row
from final.src.modular.context import PipelineSettings, TaskContext
from final.src.modular.spec_obligation.arm import select_candidates
from final.src.modular.spec_obligation.evidence import Evidence


TASK = {'task_id': 'HumanEval/0', 'entry_point': 'f', 'prompt': 'def f(x: int):\n    pass\n', 'test': ''}


def call(value):
    return {'args': repr((value,)), 'kwargs': '{}'}


def test_measurement_switch_changes_membership_and_selection_without_changing_trace(tmp_path):
    context = TaskContext(TASK, {}, ArtifactStore(tmp_path), PipelineSettings())
    evidence = object.__new__(Evidence)
    evidence.builder = context.call_builder
    evidence.predicate_results = {}
    evidence.predicate_checks = evidence.predicate_seconds = 0
    obligation = {'id': 'O1', 'predicate_status': 'supported', 'predicate': 'x == 2', 'line': 3}
    observation = {'domain': 'valid', 'status': 'executed', 'coverage': {'lines': [3]}}
    on = [evidence.scenario(obligation, call(n), observation) for n in (1, 2)]
    off = [unmeasured_scenario(evidence, obligation, call(n), observation) for n in (1, 2)]
    assert membership_row('O1', on, [0, 1])['status'] == 'hit'
    assert membership_row('O1', off, [0, 1])['status'] == 'unknown'
    for outcomes, expected in [(on, 2), (off, 1)]:
        candidates = [{'input': n, 'target_hits': [], 'obligation_hits': ['O1'] if outcome[0] is True else []}
                      for n, outcome in zip((1, 2), outcomes)]
        assert select_candidates(candidates, 1)[0][0]['input'] == expected
    assert observation['coverage']['lines'] == [3]


def test_sampling_pin_changes_only_sampler_loop(tmp_path):
    source = Path(__file__).resolve().parents[2] / 'modular/spec_obligation/arm.py'
    target = tmp_path / 'final/src/modular/spec_obligation/arm.py'
    target.parent.mkdir(parents=True)
    shutil.copyfile(source, target)
    pin_no_sampling(tmp_path)
    assert target.read_text().replace(
        '        for obligation in ():  # Sampling off in both predicate variants.\n',
        '        for obligation in selected_obligations:\n') == source.read_text()


def test_saved_evaluation_projection_respects_input_subset_and_rejects_novel_input(tmp_path):
    source = ArtifactStore(tmp_path / 'source')
    source.write('tasks/0/inputs.json', {'arms': {CF: {'inputs': [call(1), call(2), call(3)]}}})
    source.write('tasks/0/oracle_valid.json', {'tests': [call(1), call(2)], 'arm_indices': {CF: [0, 1]}})
    source.write('tasks/0/result.json', {'base_pass': 3,
        'outcomes': {'0': {'failing': [0]}, '1': {'failing': [1]}, '2': {'failing': []}}})
    context = TaskContext(TASK, {}, ArtifactStore(tmp_path / 'output'), PipelineSettings())
    context.inputs = {'arms': {CF: {'inputs': [call(3), call(2)]}}}
    result = project_saved_result(context, source)
    assert result['arms'][CF] == {'detected_put_ids': ['1'], 'valid_inputs': 1}
    assert result['source_oracle_indices'] == [1]
    context.inputs['arms'][CF]['inputs'].append(call(4))
    assert project_saved_result(context, source) is None
