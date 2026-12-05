"""Recovery changes rejected batches while protecting source checkpoints."""
import pytest

from src.runtime.artifacts import read, save
from src.scripts import recover_saved_plain
from src.modular.tests.helpers import TASK, META, write_cohort


def make_source(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    tasks = [TASK, {**TASK, 'task_id': 'HumanEval/8'}]
    cohort = write_cohort(tmp_path / 'cohort.json', tasks)
    save(source / 'config_snapshot.json', {
        'dataset': 'he-py', 'source_cohort': str(cohort), 'inputs_per_task': 20,
        'completion_tokens': 4096, 'context_tokens': 12288, 'temperature': .7,
        'seed': 314159, 'reference_seed': 271828, 'timeout_seconds': 8,
        'scorer': 'confirm_first_failures', 'model_name': 'saved-fixture',
    })
    save(source / 'status.json', {'state': 'complete'})
    for task in tasks:
        directory = source / 'tasks' / task['task_id'].split('/')[-1]
        failed = task['task_id'] == 'HumanEval/7'
        batch = {'inputs': [], 'rejected': [{'reason': 'invalid_response'}]} if failed else {
            'inputs': [{'args': '([3, 4],)', 'kwargs': '{}'}], 'rejected': []}
        save(directory / 'inputs.json', {'task_id': task['task_id'], 'arms': {'plain': batch}})
        save(directory / 'result.json', {
            'task_id': task['task_id'], 'base_pass': 1,
            'arms': {'plain': {'valid_inputs': int(not failed), 'detected_put_ids': []}},
        })
        save(directory / 'oracle_valid.json', {'tests': []})
        save(directory / 'calls/plain/attempt.json', {'state': 'received'})
        save(directory / 'calls/plain/response.json', {
            'text': '{"inputs":[{"arguments":{"xs":[1,2]}}]}\nExplanation.',
            'usage': {'total_tokens': 42}, 'finish_reason': 'stop',
        })

    class Dataset:
        def __init__(self, dataset):
            pass

        def load_pipeline_inputs(self):
            return tasks, {task['task_id']: META for task in tasks}

    monkeypatch.setattr(recover_saved_plain, 'DatasetLoader', Dataset)
    return source


def test_prepare_keeps_accepted_batches_and_invalidates_only_recovered_results(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)
    before = recover_saved_plain.source_hashes(source)
    output = tmp_path / 'recovered'
    recover_saved_plain.prepare(source, output)
    assert recover_saved_plain.source_hashes(source) == before
    restored = read(output / 'tasks/7/inputs.json')['arms']['plain']
    assert restored['inputs'] == [{'args': '([1, 2],)', 'kwargs': '{}'}]
    assert not (output / 'tasks/7/result.json').exists()
    assert not (output / 'tasks/7/oracle_valid.json').exists()
    for name in ('inputs.json', 'result.json', 'oracle_valid.json', 'calls/plain/response.json'):
        assert (output / 'tasks/8' / name).read_bytes() == (source / 'tasks/8' / name).read_bytes()
    receipt = read(output / 'recovery_audit.json')
    assert len(receipt['changed_tasks']) == 1
    assert receipt['new_model_calls'] == 0
    recover_saved_plain.check(output)
    save(source / 'tasks/7/result.json', {'changed': True})
    with pytest.raises(ValueError, match='source checkpoints changed'):
        recover_saved_plain.check(output)


def test_prepare_refuses_source_and_nested_output(tmp_path, monkeypatch):
    source = make_source(tmp_path, monkeypatch)
    for output in (source, source / 'recovered', source.parent):
        with pytest.raises(ValueError, match='separate new output'):
            recover_saved_plain.prepare(source, output)
