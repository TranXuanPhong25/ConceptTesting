"""Result transfers verify bytes and restore into an isolated artifact tree."""
import hashlib
import io
import json
from pathlib import Path
import zipfile

import pytest

from src.scripts import download_results, prepare_results_upload
from src.scripts.package_results import package_results


def bundle_fixture(tmp_path):
    root = tmp_path / 'repo'
    task = root / 'src/results/run/tasks/0'
    task.mkdir(parents=True)
    (task / 'result.json').write_text('{"version": 1}')
    package_results(root / 'src/results', root / 'src/results/archives')
    (task / 'result.json').write_text('{"version": 2}')
    cohort = root / 'final/out/cohort.json'
    cohort.parent.mkdir(parents=True)
    cohort.write_text('{"tasks": []}')
    config = root / 'src/scripts/thesis_sources.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({'cohorts': {'test': {'path': 'final/out/cohort.json'}},
                                 'suites': {'test': {'runs': [{'directory': 'src/results/run'}]}}}))
    output = tmp_path / 'upload'
    index = prepare_results_upload.prepare(output, root)
    return output / index['filename'], index


def test_verified_download_restore_and_cached_retry(tmp_path, monkeypatch):
    bundle, index = bundle_fixture(tmp_path)
    before = bundle.read_bytes()
    monkeypatch.setattr(download_results, 'urlopen', lambda *args, **kwargs: io.BytesIO(before))
    cached = download_results.download('http://fixture.invalid/bundle.zip', index, tmp_path / 'cache')
    assert cached.read_bytes() == before
    def forbidden(*args, **kwargs):
        pytest.fail('Cached bundle downloaded again')
    monkeypatch.setattr(download_results, 'urlopen', forbidden)
    assert download_results.download('http://fixture.invalid/bundle.zip', index, tmp_path / 'cache') == cached
    restored = tmp_path / 'restored'
    download_results.restore(cached, index, restored)
    assert json.loads((restored / 'src/results/run/tasks/0/result.json').read_text()) == {'version': 2}
    assert (restored / 'final/out/cohort.json').read_text() == '{"tasks": []}'
    assert (restored / 'src/scripts/thesis_sources.json').read_bytes() == (tmp_path / 'repo/src/scripts/thesis_sources.json').read_bytes()
    receipt = json.loads((restored / '.concepttesting-results.json').read_text())
    assert receipt['source_map_sha256'] == download_results.sha256(restored / 'src/scripts/thesis_sources.json')
    download_results.restore(cached, index, restored)
    assert bundle.read_bytes() == before
    other = tmp_path / 'existing'
    other.mkdir()
    with pytest.raises(FileExistsError):
        download_results.restore(cached, index, other)
    assert not list(other.iterdir())


def test_collect_cohorts_preserves_sources_and_rejects_conflicting_destination(tmp_path):
    bundle, index = bundle_fixture(tmp_path)
    restored = tmp_path / 'restored'
    download_results.restore(bundle, index, restored)
    source = restored / 'final/out/cohort.json'
    original = source.read_bytes()
    output = tmp_path / 'cohorts'
    hashes = download_results.collect_cohorts(restored, output)
    target = output / 'test.json'
    assert hashes == {'test.json': download_results.sha256(source)}
    assert target.read_bytes() == original
    modified = target.stat().st_mtime_ns
    download_results.collect_cohorts(restored, output)
    assert target.stat().st_mtime_ns == modified
    target.write_text('different cohort')
    with pytest.raises(FileExistsError, match='không ghi đè'):
        download_results.collect_cohorts(restored, output)
    assert target.read_text() == 'different cohort'
    assert source.read_bytes() == original


def test_collect_cohorts_checks_source_map_and_path_before_copy(tmp_path):
    bundle, index = bundle_fixture(tmp_path)
    restored = tmp_path / 'restored'
    download_results.restore(bundle, index, restored)
    source_map = restored / 'src/scripts/thesis_sources.json'
    mapping = json.loads(source_map.read_text())
    mapping['cohorts']['test']['path'] = '../outside.json'
    source_map.write_text(json.dumps(mapping))
    output = tmp_path / 'cohorts'
    with pytest.raises(ValueError, match='checksum'):
        download_results.collect_cohorts(restored, output)
    receipt = restored / '.concepttesting-results.json'
    index['source_map_sha256'] = download_results.sha256(source_map)
    receipt.write_text(json.dumps(index))
    with pytest.raises(ValueError, match='escapes'):
        download_results.collect_cohorts(restored, output)
    assert not output.exists()


def test_bad_transfer_is_rejected_before_restoring(tmp_path, monkeypatch):
    bundle, index = bundle_fixture(tmp_path)
    monkeypatch.setattr(download_results, 'urlopen', lambda *args, **kwargs: io.BytesIO(b'broken'))
    cache = tmp_path / 'cache'
    with pytest.raises(ValueError, match='SHA-256'):
        download_results.download('https://fixture.invalid/bundle.zip', index, cache)
    assert not list(cache.glob('*.zip'))
    assert not list(cache.glob('*.part'))


@pytest.mark.parametrize('name', ['../escape.txt', '/absolute.txt', 'safe\\..\\escape.txt'])
def test_extract_rejects_unsafe_members(tmp_path, name):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, 'w') as archive:
        archive.writestr(name, 'fixture')
    payload.seek(0)
    with zipfile.ZipFile(payload) as archive, pytest.raises(ValueError, match='Unsafe'):
        download_results.extract(archive, tmp_path)
    assert not list(tmp_path.iterdir())


def test_drive_uses_the_pinned_downloader(tmp_path, monkeypatch):
    bundle, index = bundle_fixture(tmp_path)
    monkeypatch.setattr(download_results.shutil, 'which', lambda name: '/fixture/uvx')
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        output = Path(args[args.index('--output') + 1])
        output.write_bytes(bundle.read_bytes())
    monkeypatch.setattr(download_results.subprocess, 'run', run)
    result = download_results.download('https://drive.google.com/file/d/fixture/view', index, tmp_path / 'cache')
    assert download_results.sha256(result) == index['sha256']
    assert calls[0][:4] == ['uvx', '--from', 'gdown==5.2.0', 'gdown']
    assert '--continue' in calls[0] and '--fuzzy' in calls[0]


def test_pack_rejects_changed_original_archive(tmp_path):
    bundle, index = bundle_fixture(tmp_path)
    root = tmp_path / 'repo'
    original = next((root / 'src/results/archives').glob('*.zip'))
    original.write_bytes(original.read_bytes() + b'changed')
    with pytest.raises(ValueError, match='Invalid result archive'):
        prepare_results_upload.prepare(tmp_path / 'second', root)
    assert not (tmp_path / 'second').exists()


def test_local_bundle_cli_needs_no_share_link_or_network(tmp_path, monkeypatch):
    bundle, index = bundle_fixture(tmp_path)
    checksum = tmp_path / 'index.json'
    checksum.write_text(json.dumps(index))
    monkeypatch.setattr(download_results, 'download', lambda *args: pytest.fail('Local bundle tried network download'))
    output = tmp_path / 'restored'
    cohorts = tmp_path / 'cohorts'
    assert download_results.main(['--bundle', str(bundle), '--index', str(checksum), '--output', str(output),
                                  '--cohorts-output', str(cohorts)]) == 0
    assert (output / 'final/out/cohort.json').is_file()
    assert (cohorts / 'test.json').read_bytes() == (output / 'final/out/cohort.json').read_bytes()
    index['sha256'] = 'bad-checksum'
    checksum.write_text(json.dumps(index))
    with pytest.raises(SystemExit):
        download_results.main(['--bundle', str(bundle), '--index', str(checksum), '--output', str(tmp_path / 'bad')])
    assert not (tmp_path / 'bad').exists()
