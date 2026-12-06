import fcntl

import pytest

from src.runtime.artifacts import read, save
from src.scripts.change_deepseek_workers import change
from src.scripts.download_results import sha256


def fixture(tmp_path):
    out = tmp_path / 'evaluation-run'
    config = out / 'evaluation/config_snapshot.json'
    save(config, {'evaluation_workers': 1, 'timeout_seconds': 8, 'scorer': 'confirm_first_failures'})
    save(out / 'evaluation/tasks/2/result.json', {'checkpoint': True})
    save(out / 'runtime_sources.json', {})
    save(out / 'plan.json', {'evaluation_workers': 1, 'evaluation_files_sha256': {
        'evaluation/config_snapshot.json': sha256(config)}})
    return out


def test_worker_change_preserves_results_and_updates_hash_with_backup(tmp_path):
    out = fixture(tmp_path)
    checkpoint = (out / 'evaluation/tasks/2/result.json').read_bytes()
    change(out, 4)
    assert read(out / 'plan.json')['evaluation_workers'] == 4
    assert read(out / 'evaluation/config_snapshot.json')['evaluation_workers'] == 4
    assert read(out / 'plan.json')['evaluation_files_sha256']['evaluation/config_snapshot.json'] == sha256(out / 'evaluation/config_snapshot.json')
    assert checkpoint == (out / 'evaluation/tasks/2/result.json').read_bytes()
    backup, = out.glob('worker_change_*')
    assert read(backup / 'config_snapshot.json')['evaluation_workers'] == 1
    assert read(backup / 'receipt.json')['checkpoint_results_kept'] == 1


def test_worker_change_refuses_running_or_tampered_evaluation(tmp_path):
    out = fixture(tmp_path)
    with (out / 'evaluation/.run.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            change(out, 4)
    save(out / 'evaluation/config_snapshot.json', {'tampered': True})
    with pytest.raises(ValueError, match='Frozen file changed'):
        change(out, 4)
