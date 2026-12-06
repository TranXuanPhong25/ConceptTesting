import json
import zipfile

import pytest

from src.runtime.artifacts import read, save
from src.scripts.download_results import sha256
from src.scripts.package_tests import package


def fixture(tmp_path):
    root = tmp_path / 'data'
    source_map = tmp_path / 'sources.json'
    save(source_map, {'snapshot_date': '2026-12-06',
                     'cohorts': {'mbpp_qwen': {'path': 'cohort.json', 'tasks': 2}},
                     'suites': {'mbpp_qwen_ct': {'cohort': 'mbpp_qwen', 'runs': [
                         {'directory': 'ep', 'arms': ['ep']},
                         {'directory': 'cf', 'arms': ['cf']}]}}})
    save(root / '.concepttesting-results.json', {'snapshot_date': '2026-12-06',
         'source_map_sha256': sha256(source_map), 'sha256': 'bundle-hash'})
    save(root / 'cohort.json', {'tasks': [
        {'task_id': 'MBPP/2', 'generated': 1, 'base_pass': 1,
         'programs': [{'id': 0, 'code': 'def f(): return 0', 'base': {'status': 'pass'}}]},
        {'task_id': 'MBPP/3', 'generated': 0, 'base_pass': 0, 'programs': []}]})
    for arm in ('ep', 'cf'):
        save(root / arm / 'tasks/2/result.json', {'task_id': 'MBPP/2',
             'arms': {arm: {'valid_inputs': 1, 'detected_put_ids': []}},
             'arm_indices': {arm: [0]}, 'outcomes': {}})
        save(root / arm / 'tasks/2/oracle_valid.json', {'tests': [
             {'args': '(1,)', 'kwargs': '{}', 'expected': '2', 'input_key': 'same-input'}],
             'arm_indices': {arm: [0]}})
        save(root / arm / 'tasks/3/result.json', {'task_id': 'MBPP/3', 'skip': 'no_base_pass'})
    return root, source_map


def test_package_preserves_expected_deduplicates_and_checksums_without_execution(tmp_path):
    root, sources = fixture(tmp_path)
    before = {p: p.read_bytes() for p in root.rglob('*.json')}
    output = tmp_path / 'tests.zip'
    result = package(root, sources, output, ('mbpp_qwen_ct',))
    assert result['suites']['mbpp_qwen_ct'] == {'dataset': 'mbpp-py', 'tasks': 2,
                                             'tasks_with_inputs': 1, 'inputs': 1}
    assert result['new_native_calls'] == result['new_model_calls'] == 0
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        rows = [json.loads(line) for line in archive.read('source_suites/mbpp_qwen_ct/tests.jsonl').splitlines()]
        assert rows[0]['tests'][0]['expected'] == '2'
        assert rows[0]['metadata']
        assert rows[1]['tests'] == []
        assert not any('cohort' in name for name in archive.namelist())
        import hashlib
        for name, digest in json.loads(archive.read('checksums.json')).items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest
    assert before == {p: p.read_bytes() for p in root.rglob('*.json')}
    with pytest.raises(FileExistsError):
        package(root, sources, output, ('mbpp_qwen_ct',))


def test_package_rejects_wrong_snapshot_and_conflicting_expected(tmp_path):
    root, sources = fixture(tmp_path)
    receipt = root / '.concepttesting-results.json'
    original = read(receipt)
    save(receipt, {**original, 'source_map_sha256': 'wrong'})
    output = tmp_path / 'tests.zip'
    with pytest.raises(ValueError, match='snapshot'):
        package(root, sources, output, ('mbpp_qwen_ct',))
    save(receipt, original)
    oracle = root / 'cf/tasks/2/oracle_valid.json'
    value = read(oracle)
    value['tests'][0]['expected'] = '3'
    save(oracle, value)
    with pytest.raises(ValueError, match='disagree'):
        package(root, sources, output, ('mbpp_qwen_ct',))
    assert not output.exists()


def test_package_keeps_humaneval_and_mbpp_separate(tmp_path):
    root, sources = fixture(tmp_path)
    cohort = read(root / 'cohort.json')
    for task in cohort['tasks']:
        task['task_id'] = task['task_id'].replace('MBPP/', 'HumanEval/')
    save(root / 'he/cohort.json', cohort)
    for path in list(root.glob('*/tasks/*/*.json')):
        row = read(path)
        if 'task_id' in row:
            row['task_id'] = row['task_id'].replace('MBPP/', 'HumanEval/')
        save(root / 'he' / path.relative_to(root), row)
    mapping = read(sources)
    mapping['cohorts']['he_qwen'] = {'path': 'he/cohort.json', 'tasks': 2}
    mapping['suites']['he_qwen_ct'] = {'cohort': 'he_qwen', 'runs': [
        {'directory': 'he/ep', 'arms': ['ep']}, {'directory': 'he/cf', 'arms': ['cf']}]}
    save(sources, mapping)
    receipt = root / '.concepttesting-results.json'
    save(receipt, {**read(receipt), 'source_map_sha256': sha256(sources)})
    output = tmp_path / 'both.zip'
    result = package(root, sources, output, ('he_qwen_ct', 'mbpp_qwen_ct'))
    assert result['datasets'] == ['he-py', 'mbpp-py']
    with zipfile.ZipFile(output) as archive:
        for suite, prefix in [('he_qwen_ct', 'HumanEval/'), ('mbpp_qwen_ct', 'MBPP/')]:
            rows = [json.loads(line) for line in archive.read(f'source_suites/{suite}/tests.jsonl').splitlines()]
            assert len(rows) == 2
            assert all(row['task_id'].startswith(prefix) for row in rows)
            assert rows[0]['metadata']
            assert rows[0]['tests'][0]['expected'] == '2'
            assert rows[1]['tests'] == []
