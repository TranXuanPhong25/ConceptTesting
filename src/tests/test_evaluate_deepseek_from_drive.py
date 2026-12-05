"""Portable download/freeze/resume uses synthetic PUTs; never calls a model."""
import io
import json
from pathlib import Path
import subprocess
import zipfile

import pytest

from src.runtime.artifacts import read, save
from src.scripts import download_results
from src.scripts import evaluate_deepseek_from_drive as entry
from src.scripts.download_results import sha256


def bundle_fixture(tmp_path):
    data = tmp_path / 'data'
    tasks = []
    for number in range(164):
        task_id = f'HumanEval/{number}'
        programs = [{'id': i, 'code': 'invalid python!', 'base': {'status': 'error'}} for i in range(10)]
        if number == 0:
            programs[0].update(code='def has_close_elements(numbers, threshold): return False', base={'status': 'pass'})
            programs[1].update(code='def has_close_elements(numbers, threshold): return True', base={'status': 'pass'})
        tasks.append({'task_id': task_id, 'programs': programs, 'generated': 10,
                      'base_pass': 2 if number == 0 else 0, 'base_input_keys': []})
        for stage, arm in [('vf3', 'ep'), ('cf', 'cf')]:
            folder = data / 'source' / stage / 'tasks' / str(number)
            if number:
                save(folder / 'result.json', {'task_id': task_id, 'skip': 'no_base_pass'})
            else:
                save(folder / 'result.json', {'task_id': task_id, 'arms': {arm: {
                    'valid_inputs': 1, 'detected_put_ids': ['1']}}, 'arm_indices': {arm: [0]},
                    'outcomes': {'1': {'failing': [0], 'retested': [0]}}})
                save(folder / 'oracle_valid.json', {'tests': [
                    {'args': '([], 0.5)', 'kwargs': '{}', 'expected': 'False',
                     'input_key': "('dict', ((('str', \"'numbers'\"), ('list', ())), (('str', \"'threshold'\"), ('float', '0.5'))))"}],
                    'arm_indices': {arm: [0]}})
    save(data / 'cohort.json', {'tasks': tasks})
    sources = {'cohorts': {name: {'path': 'cohort.json', 'tasks': 164} for name in ('he_qwen', 'he_deepseek')},
               'suites': {'he_qwen_ct': {'cohort': 'he_qwen', 'runs': [
                   {'directory': 'source/vf3', 'arms': ['ep']}, {'directory': 'source/cf', 'arms': ['cf']}]}}}
    inner = tmp_path / 'empty.zip'
    with zipfile.ZipFile(inner, 'w'):
        pass
    bundle = tmp_path / 'bundle.zip'
    with zipfile.ZipFile(bundle, 'w') as archive:
        archive.write(inner, 'archives/empty.zip')
        archive.writestr('archives/manifest.json', json.dumps({'archives': [{'path': 'empty.zip', 'sha256': sha256(inner)}]}))
        for path in data.rglob('*.json'):
            archive.write(path, 'thesis/' + path.relative_to(data).as_posix())
    index = tmp_path / 'index.json'
    save(index, {'filename': 'bundle.zip', 'bytes': bundle.stat().st_size, 'sha256': sha256(bundle),
                 'url': 'https://fixture.invalid/bundle.zip'})
    source_map = tmp_path / 'sources.json'
    save(source_map, sources)
    return bundle, index, source_map


def arguments(tmp_path, index, sources):
    return ['--url', 'https://fixture.invalid/bundle.zip', '--dataset', 'he-py', '--suites', 'he_qwen_ct', '--index', str(index),
            '--source-map', str(sources), '--data-root', str(tmp_path / 'restored'),
            '--cache', str(tmp_path / 'cache'), '--output', str(tmp_path / 'out'), '--workers', '1']


def test_download_freeze_execute_and_resume_without_reusing_target_verdicts(tmp_path, monkeypatch):
    bundle, index, sources = bundle_fixture(tmp_path)
    monkeypatch.setattr(download_results, 'urlopen', lambda *a, **k: io.BytesIO(bundle.read_bytes()))
    args = arguments(tmp_path, index, sources)
    assert entry.main(args + ['--prepare-only']) == 0
    out = tmp_path / 'out'
    assert read(out / 'status.json')['state'] == 'prepared'
    assert not list((out / 'evaluation').glob('tasks/*/oracle_valid.json'))
    assert not list((out / 'evaluation').glob('tasks/*/result.json'))
    frozen = read(out / 'evaluation/tasks/0/inputs.json')
    # Same input in two source stages appears once in the combined ConceptTesting suite.
    assert len(frozen['arms']['he_qwen_ct']['inputs']) == 1
    assert len(read(out / 'evaluation/cohort.json')['tasks']) == 164
    original = {str(p): p.read_bytes() for p in (tmp_path / 'restored').rglob('*.json')}
    monkeypatch.setattr(download_results, 'download', lambda *a: pytest.fail('resume downloaded again'))
    assert entry.main(args) == 0
    result = read(out / 'result_digest.json')
    assert result['summary']['scored_tasks'] == 164
    assert result['summary']['arms']['he_qwen_ct']['detected'] == 1
    assert result['ast_base_pass'] == 2 and result['detected_ast_by_arm'] == {'he_qwen_ct': 1}
    assert result['new_model_calls'] == result['new_tool_generation_calls'] == 0
    assert set(result['pass_at_k']['he_qwen_ct']) == {'pass@1', 'pass@5', 'pass@10'}
    checkpoint = out / 'evaluation/tasks/0/result.json'
    before = checkpoint.stat().st_mtime_ns
    assert entry.main(args) == 0
    assert checkpoint.stat().st_mtime_ns == before
    assert original == {str(p): p.read_bytes() for p in (tmp_path / 'restored').rglob('*.json')}
    assert read(out / 'status.json')['state'] == 'complete'
    protected = {str(p): p.read_bytes() for root in ('runtime', 'evaluation/tasks')
                 for p in (out / root).rglob('*') if p.is_file()}
    monkeypatch.setattr(entry.subprocess, 'run', lambda *a, **k: pytest.fail('finalizer launched worker'))
    assert entry.main(args + ['--finalize-saved']) == 0
    assert read(out / 'saved_finalization.json')['new_native_calls'] == 0
    assert protected == {str(p): p.read_bytes() for root in ('runtime', 'evaluation/tasks')
                         for p in (out / root).rglob('*') if p.is_file()}


def test_resume_rejects_changed_config_and_runtime_before_execution(tmp_path, monkeypatch):
    bundle, index, sources = bundle_fixture(tmp_path)
    monkeypatch.setattr(download_results, 'urlopen', lambda *a, **k: io.BytesIO(bundle.read_bytes()))
    args = arguments(tmp_path, index, sources)
    entry.main(args + ['--prepare-only'])
    different_workers = args[:-1] + ['2', '--prepare-only']
    with pytest.raises(ValueError, match='Resume arguments differ'):
        entry.main(different_workers)
    module = tmp_path / 'out/runtime/src/runtime/worker.py'
    module.chmod(0o644)
    module.write_text(module.read_text() + '\n# changed\n')
    with pytest.raises(ValueError, match='Frozen runtime changed'):
        entry.main(args + ['--prepare-only'])
    with pytest.raises(ValueError, match='Frozen runtime changed'):
        entry.main(args + ['--finalize-saved'])


def test_client_can_paste_drive_link_at_prompt(tmp_path, monkeypatch):
    bundle, index, sources = bundle_fixture(tmp_path)
    urls = []
    def fetch(url, **kwargs):
        urls.append(url)
        return io.BytesIO(bundle.read_bytes())
    monkeypatch.setattr(download_results, 'urlopen', fetch)
    monkeypatch.setattr('builtins.input', lambda prompt: 'https://client.invalid/selected-bundle.zip')
    args = arguments(tmp_path, index, sources)[2:]
    assert entry.main(args + ['--prepare-only']) == 0
    assert urls == ['https://client.invalid/selected-bundle.zip']


def test_resume_refuses_changed_expected_or_target_cohort(tmp_path, monkeypatch):
    bundle, index, sources = bundle_fixture(tmp_path)
    monkeypatch.setattr(download_results, 'urlopen', lambda *a, **k: io.BytesIO(bundle.read_bytes()))
    args = arguments(tmp_path, index, sources)
    entry.main(args + ['--prepare-only'])
    path = tmp_path / 'out/evaluation/tasks/0/source_expected.json'
    path.write_text('{}')
    with pytest.raises(ValueError, match='Frozen cohort, config or inputs changed'):
        entry.main(args + ['--prepare-only'])
    with pytest.raises(ValueError, match='Frozen cohort, config or inputs changed'):
        entry.main(args + ['--finalize-saved'])


def test_finalize_saved_refuses_missing_plan_without_download(tmp_path, monkeypatch):
    bundle, index, sources = bundle_fixture(tmp_path)
    monkeypatch.setattr(download_results, 'download', lambda *a: pytest.fail('finalizer downloaded bundle'))
    with pytest.raises(ValueError, match='existing frozen plan'):
        entry.main(arguments(tmp_path, index, sources) + ['--finalize-saved'])


def test_local_bundle_is_verified_and_prepared_without_network(tmp_path, monkeypatch):
    bundle, index, sources = bundle_fixture(tmp_path)
    monkeypatch.setattr(entry, 'download', lambda *a: pytest.fail('local bundle downloaded'))
    args = ['--bundle', str(bundle)] + arguments(tmp_path, index, sources)[2:] + ['--prepare-only']
    assert entry.main(args) == 0
    assert read(tmp_path / 'out/status.json')['state'] == 'prepared'
    assert not list((tmp_path / 'out/evaluation').glob('tasks/*/result.json'))


def test_local_bundle_checksum_mismatch_does_not_restore_or_prepare(tmp_path):
    bundle, index, sources = bundle_fixture(tmp_path)
    bundle.write_bytes(bundle.read_bytes() + b'corrupt')
    args = ['--bundle', str(bundle)] + arguments(tmp_path, index, sources)[2:] + ['--prepare-only']
    with pytest.raises(ValueError, match='Local bundle size or SHA-256'):
        entry.main(args)
    assert not (tmp_path / 'restored').exists()
    assert not (tmp_path / 'out').exists()


def test_worker_failure_prints_underlying_log_and_preserves_plan(tmp_path, monkeypatch, capsys):
    bundle, index, sources = bundle_fixture(tmp_path)
    monkeypatch.setattr(download_results, 'urlopen', lambda *a, **k: io.BytesIO(bundle.read_bytes()))
    args = arguments(tmp_path, index, sources)
    entry.main(args + ['--prepare-only'])
    out = tmp_path / 'out'
    plan = (out / 'plan.json').read_bytes()
    def failed(command, **kwargs):
        kwargs['stderr'].write(b'ModuleNotFoundError: diagnostic_fixture_dependency\n')
        raise subprocess.CalledProcessError(1, command)
    monkeypatch.setattr(entry.subprocess, 'run', failed)
    with pytest.raises(subprocess.CalledProcessError):
        entry.main(args)
    assert 'diagnostic_fixture_dependency' in capsys.readouterr().err
    assert read(out / 'status.json')['state'] == 'interrupted'
    assert (out / 'plan.json').read_bytes() == plan


@pytest.mark.parametrize('relative', ['../escape', '/tmp/outside'])
def test_source_map_cannot_escape_restored_bundle(tmp_path, relative):
    with pytest.raises(ValueError, match='inside the restored'):
        entry.inside(tmp_path, relative)
