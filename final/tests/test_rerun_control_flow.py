import pytest

from src.scripts import rerun_control_flow as rerun
from src.runtime.artifacts import save, read


def test_prepare_filters_prior_and_preserves_source(tmp_path, monkeypatch):
    source, output = tmp_path / 'source', tmp_path / 'output'
    task = {'task_id': 'HumanEval/0'}
    monkeypatch.setattr(rerun.DatasetLoader, 'load_tasks', lambda _: [task])
    monkeypatch.setattr(rerun, 'create_model', lambda **_: pytest.fail('model during prepare'))
    cohort = tmp_path / 'cohort.json'
    save(cohort, {'tasks': [{'task_id': task['task_id'], 'generated': 1, 'base_pass': 1,
                           'programs': [{'id': 0, 'code': 'def f(): pass', 'base': {'status': 'pass'}}]}]})
    save(source / 'config_snapshot.json', {
        'dataset': 'he-py', 'source_cohort': str(cohort), 'inputs_per_task': 20,
        'completion_tokens': 65536, 'context_tokens': 95664, 'temperature': .7,
        'seed': 314159, 'reference_seed': 271828, 'timeout_seconds': 8,
        'scorer': 'confirm_first_failures', 'model_name': 'z-ai/glm-5.3-flash',
        'model_backend': 'openrouter', 'generation_workers': 6,
    })
    save(source / 'vf3/tasks/0/inputs.json', {'task_id': task['task_id'], 'arms': {
        'ep_bva_vf3_hybrid': {'inputs': [{'args': '(1,)', 'kwargs': '{}'}], 'old_diagnostic': True},
        'decision_table_vf3_hybrid': {'inputs': [{'args': '(2,)', 'kwargs': '{}'}]},
    }})
    before = {p: p.read_bytes() for p in source.rglob('*') if p.is_file()}
    config = rerun.prepare(source, output, ['ep_bva_vf3_hybrid'])
    assert config['prior_input_records'] == 1 and config['logical_call_cap'] == 3
    assert read(output / 'prior/tasks/0/inputs.json')['arms'] == {
        'ep_bva_vf3_hybrid': {'inputs': [{'args': '(1,)', 'kwargs': '{}'}]},
    }
    assert not (output / 'runtime').exists()
    assert before == {p: p.read_bytes() for p in source.rglob('*') if p.is_file()}
    with pytest.raises(FileExistsError):
        rerun.prepare(source, output, ['ep_bva_vf3_hybrid'])


def test_merged_evaluation_keeps_each_arm_and_rejects_mismatches():
    prior = {'task_id': 'HumanEval/0', 'arms': {'ep': {'inputs': [{'args': '(1,)', 'kwargs': '{}'}]}}}
    current = {'task_id': 'HumanEval/0', 'arms': {'cf': {'inputs': [{'args': '(2,)', 'kwargs': '{}'}]}}}
    assert rerun.merge_inputs(prior, current) == {
        'task_id': 'HumanEval/0', 'arms': {**prior['arms'], **current['arms']}}
    with pytest.raises(ValueError, match='task IDs differ'):
        rerun.merge_inputs(prior, {**current, 'task_id': 'HumanEval/1'})
    with pytest.raises(ValueError, match='overlap'):
        rerun.merge_inputs(prior, prior)
    skipped = {'task_id': 'HumanEval/0', 'skip': 'no_base_pass'}
    assert rerun.merge_inputs(prior, skipped) == skipped
    with pytest.raises(ValueError, match='skipped prior'):
        rerun.merge_inputs(skipped, current)


def test_ast_dedup_preserves_representative_ids_and_base_inventory():
    source = {'tasks': [{'task_id': 'HumanEval/0', 'generated': 3, 'base_pass': 3,
        'base_input_keys': ['keep'], 'programs': [
            {'id': 7, 'code': 'def f(x):\n    return x\n', 'base': {'status': 'pass'}},
            {'id': 9, 'code': '# comment\ndef f(x):\n\n    return x\n', 'base': {'status': 'pass'}},
            {'id': 11, 'code': 'def f(x):\n    return x+1\n', 'base': {'status': 'pass'}},
        ]}]}
    cleaned, mapping = rerun.deduplicate_cohort(source)
    task = cleaned['tasks'][0]
    assert task['generated'] == task['base_pass'] == 2
    assert [p['id'] for p in task['programs']] == [7, 11]
    assert task['base_input_keys'] == ['keep']
    assert mapping == {'HumanEval/0': {'7': '7', '9': '7', '11': '11'}}
    assert len(source['tasks'][0]['programs']) == 3
    source['tasks'][0]['programs'][1]['base']['status'] = 'fail'
    with pytest.raises(ValueError, match='inconsistent base verdicts'):
        rerun.deduplicate_cohort(source)
