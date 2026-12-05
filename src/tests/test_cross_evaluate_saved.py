import pytest

from src.runtime.artifacts import read, save
from src.scripts import cross_evaluate_saved as cross


def prepare_fixture(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    save(source / 'status.json', {'state': 'complete'})
    save(source / 'tasks/0/result.json', {'task_id': 'HumanEval/0', 'arms': {'plain': {}}})
    save(source / 'tasks/0/oracle_valid.json', {
        'tests': [{'args': '(1,)', 'kwargs': '{}', 'input_key': 'one', 'expected': '1'}],
        'arm_indices': {'plain': [0]},
    })
    save(source / 'tasks/1/result.json', {'task_id': 'HumanEval/1', 'skip': 'no_base_pass'})
    tasks = [{'task_id': f'HumanEval/{n}'} for n in range(2)]
    cohort = {'tasks': [{**t, 'generated': 10, 'base_pass': 10,
                         'programs': [{'id': n, 'code': 'def f(x): return x', 'base': {'status': 'pass'}}
                                      for n in range(10)]} for t in tasks]}
    cohort_path = tmp_path / 'target.json'
    save(cohort_path, cohort)
    monkeypatch.setattr(cross.DatasetLoader, 'load_tasks', lambda _: tasks)
    return source, cohort_path, {'qwen_naive': {'directory': str(source), 'arm': 'plain'}}


def test_freeze_approved_inputs_preserves_empty_source_tasks_and_all_target_samples(tmp_path, monkeypatch):
    source, cohort, sources = prepare_fixture(tmp_path, monkeypatch)
    before = {str(p): p.read_bytes() for p in source.rglob('*') if p.is_file()}
    output = tmp_path / 'evaluation'
    config = cross.prepare(output, sources=sources, cohort_path=cohort, dataset='he-py')
    cross.check(output, config)
    assert config['source_valid_inputs'] == {'qwen_naive': 1}
    assert config['base_pass_put_count'] == 20
    assert read(output / 'tasks/1/inputs.json') == {
        'task_id': 'HumanEval/1', 'arms': {'qwen_naive': {'inputs': []}}}
    assert read(output / 'tasks/0/source_expected.json') == {'one': '1'}
    assert not list(output.glob('tasks/*/oracle_valid.json'))
    assert not list(output.glob('tasks/*/result.json'))
    assert not list(output.glob('tasks/*/calls/*'))
    assert before == {str(p): p.read_bytes() for p in source.rglob('*') if p.is_file()}


def test_freeze_rejects_unfinished_source_and_changed_frozen_input(tmp_path, monkeypatch):
    source, cohort, sources = prepare_fixture(tmp_path, monkeypatch)
    save(source / 'status.json', {'state': 'running'})
    with pytest.raises(ValueError, match='not complete'):
        cross.prepare(tmp_path / 'not_created', sources=sources, cohort_path=cohort, dataset='he-py')
    assert not (tmp_path / 'not_created').exists()
    save(source / 'status.json', {'state': 'complete'})
    output = tmp_path / 'evaluation'
    config = cross.prepare(output, sources=sources, cohort_path=cohort, dataset='he-py')
    batch = read(output / 'tasks/0/inputs.json')
    batch['arms']['qwen_naive']['inputs'][0]['args'] = '(999,)'
    save(output / 'tasks/0/inputs.json', batch)
    with pytest.raises(AssertionError):
        cross.check(output, config)


def test_freeze_cannot_overwrite_source(tmp_path, monkeypatch):
    source, cohort, sources = prepare_fixture(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='outside source'):
        cross.prepare(source / 'nested', sources=sources, cohort_path=cohort, dataset='he-py')


def test_expected_diagnostics_distinguishes_text_value_and_missing_key_without_execution(tmp_path, monkeypatch):
    directory = tmp_path / 'tasks/0'
    save(directory / 'inputs.json', {'task_id': 'MBPP/2'})
    save(directory / 'source_expected.json', {'same': '1', 'order': "{'a': 1, 'b': 2}", 'wrong': '3'})
    tests = [{'args': '(1,)', 'kwargs': '{}', 'input_key': key, 'expected': value}
             for key, value in [('same', '1'), ('order', "{'b': 2, 'a': 1}"), ('wrong', '4'), ('missing', '0')]]
    save(directory / 'oracle_valid.json', {'tests': tests})
    before = (directory / 'oracle_valid.json').read_bytes()
    monkeypatch.setattr(cross, 'evaluate_stage', lambda *a, **k: pytest.fail('diagnostic executed programs'))
    result = cross.inspect_expected(tmp_path)
    assert result['inputs_checked'] == 4 and result['mismatch_count'] == 3
    assert result['mismatches'][0]['same_literal_value'] is True
    assert result['mismatches'][1]['same_literal_value'] is False
    assert result['mismatches'][2]['reason'] == 'input_key_missing'
    assert result['new_native_calls'] == result['new_model_calls'] == 0
    assert (directory / 'oracle_valid.json').read_bytes() == before
