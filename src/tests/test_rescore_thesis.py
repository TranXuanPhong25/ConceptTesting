"""Preparation copies saved inputs while leaving evaluation to the explicit run command."""
import json
from pathlib import Path

import pytest

from src.runtime.artifacts import save
from src.scripts import rescore_thesis


def source_map(tmp_path):
    save(tmp_path / 'cohort.json', {'tasks': [{
        'task_id': 'HumanEval/0', 'generated': 1, 'base_pass': 1,
        'programs': [{'id': 0, 'code': 'def f(x): return x', 'base': {'status': 'pass'}}],
    }]})
    directory = tmp_path / 'old/tasks/0'
    save(directory / 'result.json', {'task_id': 'HumanEval/0', 'arms': {'plain': {}},
                                      'arm_indices': {'plain': [0]}})
    save(directory / 'inputs.json', {'task_id': 'HumanEval/0', 'arms': {'plain': {'inputs': [
        {'args': '(1,)', 'kwargs': '{}'}, {'args': '(2,)', 'kwargs': '{}'}]}}})
    save(directory / 'oracle_valid.json', {'tests': [{'args': '(1,)', 'kwargs': '{}', 'expected': '1'}],
                                          'arm_indices': {'plain': [0]}})
    return {
        'cohorts': {'test': {'path': 'cohort.json', 'tasks': 1, 'benchmark': 'HumanEval', 'model': 'fixture'}},
        'suites': {'test': {'cohort': 'test', 'runs': [{'directory': 'old', 'arms': ['plain']}]}},
        'evaluation': {'timeout_seconds': 8, 'reference_seed': 271828, 'scorer': 'confirm_first_failures'},
    }


def test_prepare_preserves_pre_oracle_inputs_without_native_or_model_calls(tmp_path, monkeypatch):
    sources = source_map(tmp_path)
    import src.models
    import src.runtime.execution
    def forbidden(*args, **kwargs):
        pytest.fail('Preparation tried to run a model or program')
    monkeypatch.setattr(src.models, 'create_model', forbidden)
    monkeypatch.setattr(src.runtime.execution, 'execute', forbidden)
    before = {p: p.read_bytes() for p in tmp_path.rglob('*.json')}
    output = tmp_path / 'prepared'
    receipt = rescore_thesis.prepare('test', output, tmp_path, sources)
    batch = json.loads((output / 'saved_inputs/tasks/0/inputs.json').read_text())
    assert len(batch['arms']['plain']['inputs']) == 2
    assert receipt['new_model_calls'] == receipt['new_native_calls'] == 0
    assert not (output / 'evaluation').exists()
    assert all(p.read_bytes() == content for p, content in before.items())
    with pytest.raises(FileExistsError):
        rescore_thesis.prepare('test', output, tmp_path, sources)
    with pytest.raises(ValueError, match='outside the original'):
        rescore_thesis.prepare('test', tmp_path / 'old/inside', tmp_path, sources)


def test_prepare_uses_only_accepted_calls_when_original_input_is_absent(tmp_path):
    sources = source_map(tmp_path)
    (tmp_path / 'old/tasks/0/inputs.json').unlink()
    output = tmp_path / 'prepared'
    receipt = rescore_thesis.prepare('test', output, tmp_path, sources)
    batch = json.loads((output / 'saved_inputs/tasks/0/inputs.json').read_text())
    assert batch['arms']['plain']['inputs'] == [{'args': '(1,)', 'kwargs': '{}'}]
    assert receipt['source_runs'][0]['input_sources'] == ['saved_oracle_accepted_inputs']
    assert 'expected' not in batch['arms']['plain']['inputs'][0]


def test_missing_task_fails_before_creating_output(tmp_path):
    sources = source_map(tmp_path)
    (tmp_path / 'old/tasks/0/result.json').unlink()
    output = tmp_path / 'prepared'
    with pytest.raises(FileNotFoundError):
        rescore_thesis.prepare('test', output, tmp_path, sources)
    assert not output.exists()


def test_execution_delegates_to_the_existing_rescorer(tmp_path, monkeypatch):
    sources = source_map(tmp_path)
    output = tmp_path / 'prepared'
    rescore_thesis.prepare('test', output, tmp_path, sources)
    from src.modular import rescore
    called = []
    monkeypatch.setattr(rescore, 'main', lambda args: called.append(args) or 0)
    assert rescore_thesis.main([str(output)]) == 0
    assert called == [['--source-run', str(output / 'saved_inputs'), '--cohort', str(output / 'cohort.json'),
                       '--artifacts', str(output / 'evaluation')]]


def test_prepared_saved_suite_can_build_existing_rescore_pipeline(tmp_path):
    sources = source_map(tmp_path)
    output = tmp_path / 'prepared'
    rescore_thesis.prepare('test', output, tmp_path, sources)
    from src.modular.rescore import build_rescore_pipeline
    pipeline, tasks, metadata = build_rescore_pipeline(output / 'saved_inputs', output / 'cohort.json',
                                                      output / 'evaluation')
    assert pipeline.calls is None
    assert tasks[0]['task_id'] == 'HumanEval/0'
    assert 'HumanEval/0' in metadata
    assert pipeline.settings.timeout_seconds == 8
    assert not (output / 'evaluation').exists()


def test_projected_tool_preparation_keeps_only_matching_accepted_inputs(tmp_path):
    sources = source_map(tmp_path)
    run = sources['suites']['test']['runs'][0]
    run['input_membership'] = {'directory': 'tool', 'arm': 'crosshair'}
    oracle = json.loads((tmp_path / 'old/tasks/0/oracle_valid.json').read_text())
    oracle['tests'][0]['input_key'] = 'one'
    save(tmp_path / 'old/tasks/0/oracle_valid.json', oracle)
    save(tmp_path / 'tool/tasks/0/result.json', {'task_id': 'HumanEval/0'})
    save(tmp_path / 'tool/tasks/0/oracle_valid.json',
         {'tests': [{'input_key': 'one'}], 'arm_indices': {'crosshair': [0]}})
    output = tmp_path / 'prepared'
    receipt = rescore_thesis.prepare('test', output, tmp_path, sources)
    batch = json.loads((output / 'saved_inputs/tasks/0/inputs.json').read_text())
    assert batch['arms']['plain']['inputs'] == [{'args': '(1,)', 'kwargs': '{}'}]
    assert receipt['source_runs'][0]['input_sources'] == ['saved_oracle_accepted_inputs_projected']
