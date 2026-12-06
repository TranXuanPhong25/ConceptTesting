from pathlib import Path
import pickle
import shutil
import sys
import subprocess

from src.runtime.artifacts import read
from src.modular.pynguin.runner import sandbox
from src.scripts.evaluate_evalplus import aggregate, WORKER
from src.scripts import evalplus_worker as worker
import pytest


def test_prepare_requires_explicit_cohorts_without_creating_output(tmp_path):
    output = tmp_path / 'evaluation'
    result = subprocess.run([sys.executable, '-m', 'src.scripts.evaluate_evalplus', str(output), '--prepare'],
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert '--prepare requires --cohort-he and --cohort-mbpp' in result.stderr
    assert not output.exists()


@pytest.mark.parametrize('dataset,official_id,target_id', [
    ('humaneval', 'HumanEval/9999', 'HumanEval/9999'), ('mbpp', 'Mbpp/9999', 'MBPP/9999')])
def test_official_evalplus_worker_pass_fail_and_checkpoint_resume(tmp_path, dataset, official_id, target_id):
    task = {'task_id': 'HumanEval/9999', 'entry_point': 'identity', 'prompt': 'def identity(x):\n    pass\n',
            'base_input': [[1]], 'plus_input': [[2], [3]], 'atol': 0.0}
    task['task_id'] = official_id
    job = {'dataset': dataset, 'task_id': target_id, 'problem': task,
           'expected': {'base': [1], 'plus': [2, 3], 'base_time': [.001], 'plus_time': [.001, .001]},
           'programs': [{'id': 0, 'code': 'def identity(x):\n    return x\n'},
                        {'id': 1, 'code': 'def identity(x):\n    return 1\n'}]}
    with (tmp_path / 'job.pkl').open('wb') as handle:
        pickle.dump(job, handle)
    shutil.copy2(WORKER, tmp_path / 'evalplus_worker.py')
    status = sandbox(sys.executable, tmp_path, 'evalplus_worker.py', 30)
    assert status['status'] == 'complete', (status, (tmp_path / 'stderr.log').read_text())
    assert read(tmp_path / 'put_0.json')['base_status'] == read(tmp_path / 'put_0.json')['plus_status'] == 'pass'
    assert read(tmp_path / 'put_1.json')['base_status'] == 'pass'
    assert read(tmp_path / 'put_1.json')['plus_status'] == 'fail'
    assert read(tmp_path / 'put_1.json')['task_id'] == target_id
    before = (tmp_path / 'put_1.json').stat().st_mtime_ns
    status = sandbox(sys.executable, tmp_path, 'evalplus_worker.py', 30)
    assert status['status'] == 'complete'
    assert (tmp_path / 'put_1.json').stat().st_mtime_ns == before


def test_aggregate_keeps_iid_samples_but_reports_first_ast_representatives():
    cohort = {'tasks': [{'task_id': 'HumanEval/0', 'generated': 3, 'base_pass': 3, 'programs': [
        {'id': 0, 'code': 'def f(x):\n    return x\n', 'base': {'status': 'pass'}},
        {'id': 1, 'code': '# duplicate\ndef f(x):\n    return x\n', 'base': {'status': 'pass'}},
        {'id': 2, 'code': 'def f(x):\n    return 0\n', 'base': {'status': 'pass'}},
    ]}]}
    rows = [{'task_id': 'HumanEval/0', 'programs': [
        {'put_id': '0', 'base_status': 'pass', 'plus_status': 'fail'},
        {'put_id': '1', 'base_status': 'pass', 'plus_status': 'fail'},
        {'put_id': '2', 'base_status': 'fail', 'plus_status': 'fail'},
    ]}]
    result = aggregate(cohort, rows)
    assert result['detected_raw'] == 3 and result['detected_ast'] == 2 and result['ast_base_pass'] == 2
    assert result['source_base_pass_but_evalplus_base_fail'] == [['HumanEval/0', '2']]
    assert result['plus_only_detected_raw'] == 2
    assert result['pass_at_k']['official_base']['pass@1'] == 2/3
    assert result['pass_at_k']['official_base_plus']['pass@1'] == 0
    matched = aggregate(cohort, rows, matched_settings=True)
    assert matched['pass_at_k']['source_base']['pass@1'] == 1
    assert matched['pass_at_k']['source_base_plus_evalplus']['pass@1'] == 0


@pytest.mark.parametrize('statuses,expected_status,expected_calls', [
    (['fail', 'timeout'], 'fail', 2),
    (['fail', 'pass', 'pass'], 'pass', 3),
])
def test_matched_checks_exact_8s_each_input_and_confirms_only_failures(monkeypatch, statuses, expected_status, expected_calls):
    responses = iter(statuses)
    calls = []

    def official_check(*args, **kwargs):
        calls.append((args, kwargs))
        return next(responses), []

    monkeypatch.setattr(worker, 'untrusted_check', official_check)
    job = {'dataset': 'humaneval', 'problem': {'task_id': 'HumanEval/0', 'prompt': 'def f(x): pass',
            'entry_point': 'f', 'atol': 0, 'plus_input': [[1], [2]]}, 'expected': {'plus': [1, 2]}}
    result = worker.matched_suite(job, {'code': 'def f(x): return x'}, 'plus')
    assert result['status'] == expected_status and len(calls) == expected_calls
    for args, kwargs in calls:
        assert len(args[2]) == len(args[4]) == len(args[6]) == 1
        assert kwargs == {'fast_check': True, 'min_time_limit': 8.0, 'gt_time_limit_factor': 0.0}
        assert '_evalplus_random.seed(271828)' in args[1]
    assert calls[0] == calls[1]


def test_matched_worker_uses_recorded_base_and_confirmed_plus_failure(tmp_path):
    job = {'dataset': 'humaneval', 'task_id': 'HumanEval/0',
           'evaluation_policy': 'matched_8s_confirm_first_failures',
           'problem': {'task_id': 'HumanEval/0', 'entry_point': 'f', 'prompt': 'def f(x): pass\n',
                       'base_input': [[1]], 'plus_input': [[2]], 'atol': 0},
           'expected': {'base': [1], 'plus': [2]},
           'programs': [{'id': 0, 'code': 'def f(x): return 1', 'base': {'status': 'pass'}},
                        {'id': 1, 'code': 'invalid python source', 'base': {'status': 'error'}}]}
    with (tmp_path / 'job.pkl').open('wb') as handle:
        pickle.dump(job, handle)
    shutil.copy2(WORKER, tmp_path / 'evalplus_worker.py')
    status = sandbox(sys.executable, tmp_path, 'evalplus_worker.py', 30)
    assert status['status'] == 'complete', (tmp_path / 'stderr.log').read_text()
    result = read(tmp_path / 'put_0.json')
    assert result['base_status'] == 'pass' and result['plus_status'] == 'fail'
    assert result['plus']['confirmation_statuses'] == ['fail', 'fail']
    assert read(tmp_path / 'put_1.json')['source_base_failed'] is True
