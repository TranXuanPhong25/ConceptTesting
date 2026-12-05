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


@pytest.mark.parametrize('old,new,accepted', [
    ('-0.6000000000000001', '-0.6', True), ('0.6000000000000001', '0.6', True),
    ('0.6000001', '0.6', False), ('1', '1.0000000000000002', False),
    ('[0.6000000000000001]', '[0.6]', False), ('1e309', '1.7976931348623157e308', False),
])
def test_roundoff_is_limited_to_adjacent_finite_scalar_floats(old, new, accepted):
    assert cross.adjacent_float_expected({'reason': 'expected_text_differs',
                                         'source_expected': old, 'recomputed_expected': new}) is accepted


def test_finalize_saved_preserves_checkpoints_and_rejects_real_drift_or_missing_evidence(tmp_path, monkeypatch):
    source, cohort_path, sources = prepare_fixture(tmp_path, monkeypatch)
    source_oracle = read(source / 'tasks/0/oracle_valid.json')
    source_oracle['tests'][0]['expected'] = '0.6000000000000001'
    save(source / 'tasks/0/oracle_valid.json', source_oracle)
    output = tmp_path / 'evaluation'
    config = cross.prepare(output, sources=sources, cohort_path=cohort_path, dataset='he-py')
    cohort = read(cohort_path)
    rows = []
    for task in cohort['tasks']:
        folder = output / 'tasks' / task['task_id'].split('/')[-1]
        tests = [{**source_oracle['tests'][0], 'expected': '0.6'}] if task['task_id'].endswith('/0') else []
        indices = list(range(len(tests)))
        save(folder / 'oracle_valid.json', {'tests': tests, 'arm_indices': {'qwen_naive': indices}, 'rejected': []})
        row = {'task_id': task['task_id'], 'base_pass': 10, 'valid_union': len(tests),
               'arm_indices': {'qwen_naive': indices},
               'arms': {'qwen_naive': {'valid_inputs': len(tests), 'detected_put_ids': []}},
               'outcomes': {str(i): {'failing': [], 'retested': []} for i in range(10)}}
        save(folder / 'result.json', row)
        rows.append(row)
        for i in range(10):
            save(folder / f'evaluation/{i}_0.json', {'tests': [{'status': 'pass'} for t in tests]})
    monkeypatch.setattr(cross, 'evaluate_stage', lambda *a, **k: pytest.fail('finalizer executed programs'))
    with pytest.raises(ValueError, match='Source expected mismatch'):
        cross.finish(output, config, cohort, rows)
    before = {str(p): p.read_bytes() for p in output.glob('tasks/**/*.json')}
    cross.finalize_saved(output)
    result = read(output / 'result_digest.json')
    assert result['expected_mismatches'] == result['accepted_float_roundoff'] == 1
    assert read(output / 'status.json')['state'] == 'complete'
    assert before == {str(p): p.read_bytes() for p in output.glob('tasks/**/*.json')}
    oracle_path = output / 'tasks/0/oracle_valid.json'
    oracle = read(oracle_path)
    oracle['tests'][0]['expected'] = '0.7'
    save(oracle_path, oracle)
    with pytest.raises(ValueError, match='Source expected mismatch'):
        cross.finalize_saved(output)
    (output / 'tasks/0/evaluation/0_0.json').unlink()
    with pytest.raises(FileNotFoundError):
        cross.finalize_saved(output)
