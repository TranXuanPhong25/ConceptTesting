import hashlib
import json
from pathlib import Path
import zipfile

import pytest

from final.src.scripts.package_results import package_results


def test_zip_roundtrip_chunks_redaction_and_internal_symlink(tmp_path, monkeypatch):
    import final.src.scripts.package_results as module

    monkeypatch.setattr(module, 'PART_BYTES', 512)
    source = tmp_path / 'results'
    run = source / '4x4Strat/run'
    run.mkdir(parents=True)
    data = bytes(range(256)) * 2
    (run / 'data.bin').write_bytes(data)
    (source / 'cohort.json').write_text('{"tasks": []}')
    (source / '4x4Strat/cohort.json').symlink_to('../cohort.json')
    (run / 'config.json').write_text(json.dumps({
        'api_key': 'fixture-only', 'endpoint': 'https://fixture.ngrok-free.app/v1', 'metric': None,
        'authorization': 'user approved this run',
    }))
    (run / 'worker.log').write_text('local log')
    (run / '.worker.lock').touch()
    (run / '__pycache__').mkdir()
    (run / '__pycache__/x.pyc').write_bytes(b'cache')
    output = source / 'archives'
    manifest = package_results(source, output)
    restored = tmp_path / 'restored'
    for row in manifest['archives']:
        archive = output / row['path']
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == row['sha256']
        with zipfile.ZipFile(archive) as handle:
            assert all(not Path(name).is_absolute() and '..' not in Path(name).parts
                       for name in handle.namelist())
            handle.extractall(restored)
    base = restored / 'src/results'
    assert (base / '4x4Strat/run/data.bin').read_bytes() == data
    assert (base / '4x4Strat/cohort.json').read_bytes() == (source / 'cohort.json').read_bytes()
    assert json.loads((base / '4x4Strat/run/config.json').read_text()) == {
        'api_key': '<redacted>', 'endpoint': '<redacted-url>', 'metric': None,
        'authorization': 'user approved this run',
    }
    assert manifest['skipped'] == {'.lock': 1, '.pyc': 1, '.log': 1}
    assert manifest['redacted_files'] == ['4x4Strat/run/config.json']
    assert len(list(output.glob('4x4Strat__run.*.zip'))) == 2
    assert not (base / '4x4Strat/run/worker.log').exists()
    second = package_results(source, tmp_path / 'second')
    assert second['files'] == manifest['files']
    with pytest.raises(FileExistsError):
        package_results(source, output)


def test_external_symlink_is_rejected(tmp_path):
    source = tmp_path / 'results'
    source.mkdir()
    private = tmp_path / 'outside.txt'
    private.write_text('fixture')
    (source / 'external.txt').symlink_to(private)
    with pytest.raises(ValueError, match='outside results'):
        package_results(source, source / 'archives')
