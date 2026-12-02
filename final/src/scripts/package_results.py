"""Package src/results into independent ZIP files readable by Python's zipfile."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import zipfile


PART_BYTES = 32 * 1024 * 1024
NGROK = re.compile(rb'https?://[^\s"\x27<>\\]*ngrok[^\s"\x27<>\\]*', re.I)
CREDENTIAL = re.compile(
    rb'("(?:api[_-]?key|access[_-]?token|secret[_-]?key)"\s*:\s*)"(?:\\.|[^"\\])*"',
    re.I,
)
AUTH_HEADER = re.compile(rb'("authorization"\s*:\s*)"(?:Bearer|Basic) [^"\r\n]+"', re.I)
API_KEY = re.compile(rb'\bsk-[A-Za-z0-9_-]{20,}\b')


def sanitized(data):
    data = NGROK.sub(b'<redacted-url>', data)
    data = CREDENTIAL.sub(rb'\1"<redacted>"', data)
    data = AUTH_HEADER.sub(rb'\1"<redacted>"', data)
    return API_KEY.sub(b'<redacted-key>', data)


def package_results(source: Path, output: Path):
    source = source.resolve()
    output = output.resolve()
    if source == output or output in source.parents:
        raise ValueError('Output must not contain the source directory')
    groups = {}
    for path in sorted(source.iterdir()):
        if path == output or path.name == 'archives':
            continue
        if path.name == '4x4Strat' and path.is_dir():
            for child in sorted(path.iterdir()):
                name = f'4x4Strat__{child.name}' if child.is_dir() else '4x4Strat__cohorts'
                groups.setdefault(name, []).append(child)
        else:
            groups.setdefault(path.name if path.is_dir() else 'root', []).append(path)
    output.mkdir(parents=True, exist_ok=False)
    manifest = {'source': str(source), 'archives': [], 'skipped': {}, 'redacted_files': []}
    skipped = Counter()
    for group, paths in groups.items():
        archive = None
        part = 0
        raw_bytes = 0
        file_count = 0

        def finish():
            if archive is None:
                return
            archive.close()
            archive_path = Path(archive.filename)
            with zipfile.ZipFile(archive_path) as check:
                bad = check.testzip()
                if bad is not None:
                    raise ValueError(f'ZIP CRC failed: {archive_path.name}, {bad}')
            size = archive_path.stat().st_size
            if size >= 95 * 1024 * 1024:
                raise ValueError(f'Archive too large for ordinary Git: {archive_path.name}')
            manifest['archives'].append({
                'path': archive_path.name, 'files': file_count, 'source_bytes': raw_bytes,
                'zip_bytes': size, 'sha256': hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            })
            print(f'{archive_path.name}: {file_count} files, {size} bytes; CRC OK', flush=True)

        for path in paths:
            files = sorted(path.rglob('*')) if path.is_dir() else [path]
            for file in files:
                if not file.is_file() or file.is_relative_to(output):
                    continue
                relative = file.relative_to(source)
                if '__pycache__' in relative.parts or file.suffix in ('.pyc', '.log', '.pid', '.lock'):
                    skipped[file.suffix or file.name] += 1
                    continue
                if not file.resolve().is_relative_to(source):
                    raise ValueError(f'Symlink points outside results: {relative}')
                data = file.read_bytes()
                if file.suffix in ('.json', '.jsonl', '.md', '.py', '.txt') or not file.suffix:
                    clean = sanitized(data)
                    if clean != data:
                        manifest['redacted_files'].append(relative.as_posix())
                    data = clean
                if archive is not None and raw_bytes + len(data) > PART_BYTES:
                    finish()
                    archive = None
                if archive is None:
                    part += 1
                    archive = zipfile.ZipFile(output / f'{group}.part{part:03d}.zip', 'x',
                                              compression=zipfile.ZIP_DEFLATED, compresslevel=6)
                    raw_bytes = 0
                    file_count = 0
                info = zipfile.ZipInfo('src/results/' + relative.as_posix())
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data, compresslevel=6)
                raw_bytes += len(data)
                file_count += 1
        finish()
    manifest['skipped'] = dict(skipped)
    manifest['files'] = sum(row['files'] for row in manifest['archives'])
    manifest['source_bytes'] = sum(row['source_bytes'] for row in manifest['archives'])
    manifest['zip_bytes'] = sum(row['zip_bytes'] for row in manifest['archives'])
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path('src/results'))
    parser.add_argument('--output', type=Path, default=Path('src/results/archives'))
    options = parser.parse_args()
    manifest = package_results(options.source, options.output)
    print(f"Done: {len(manifest['archives'])} ZIP files, {manifest['zip_bytes']} bytes", flush=True)


if __name__ == '__main__':
    main()
