"""Bundle existing result ZIPs and the saved artifacts needed by thesis tables."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

from src.scripts.package_results import sanitized
from src.scripts.reproduce_thesis import ROOT, SOURCE_MAP


def sha256(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def prepare(output, root=ROOT):
    output = Path(output).resolve()
    archives = root / 'src/results/archives'
    manifest = json.loads((archives / 'manifest.json').read_text())
    sources = json.loads((root / SOURCE_MAP.relative_to(ROOT)).read_text())
    for row in manifest['archives']:
        path = archives / row['path']
        if path.name != row['path'] or path.stat().st_size != row['zip_bytes'] or sha256(path) != row['sha256']:
            raise ValueError(f'Invalid result archive: {row["path"]}')
    files = {root / cohort['path'] for cohort in sources['cohorts'].values()}
    files.add(root / SOURCE_MAP.relative_to(ROOT))
    files.update(root / name for name in sources.get('support_files', []))
    for suite in sources['suites'].values():
        for run in suite['runs']:
            directory = root / run['directory']
            for name in ('config_snapshot.json', 'modular_manifest.json', 'modular_summary.json',
                         'result_digest.json', 'REPORT.md'):
                if (directory / name).is_file():
                    files.add(directory / name)
            for task in (directory / 'tasks').iterdir():
                if not task.is_dir():
                    continue
                files.add(task / 'result.json')
                for name in ('inputs.json', 'oracle_valid.json'):
                    if (task / name).is_file():
                        files.add(task / name)
                files.update((task / 'evaluation').glob('*.json'))
            if run.get('input_membership'):
                for task in (root / run['input_membership']['directory'] / 'tasks').iterdir():
                    if not task.is_dir():
                        continue
                    files.add(task / 'result.json')
                    if (task / 'oracle_valid.json').is_file():
                        files.add(task / 'oracle_valid.json')
    if any(not path.is_file() or not path.resolve().is_relative_to(root.resolve()) for path in files):
        raise ValueError('A thesis artifact is missing or is outside the workspace')
    output.mkdir(parents=True, exist_ok=False)
    date = sources.get('snapshot_date', '2026-12-05').replace('-', '')
    bundle = output / f'concepttesting-results-{date}.zip'
    redacted = []
    with zipfile.ZipFile(bundle, 'x', compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for row in manifest['archives']:
            archive.write(archives / row['path'], 'archives/' + row['path'])
        archive.write(archives / 'manifest.json', 'archives/manifest.json')
        for path in sorted(files):
            relative = path.relative_to(root).as_posix()
            raw = path.read_bytes()
            data = sanitized(raw)
            if data != raw:
                redacted.append(relative)
            archive.writestr('thesis/' + relative, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    index = {'filename': bundle.name, 'bytes': bundle.stat().st_size, 'sha256': sha256(bundle),
             'archives': len(manifest['archives']), 'thesis_artifact_files': len(files),
             'redacted_files': redacted, 'snapshot_date': sources.get('snapshot_date'),
             'source_map_sha256': sha256(root / SOURCE_MAP.relative_to(ROOT))}
    (output / 'results_download.json').write_text(json.dumps(index, ensure_ascii=False, indent=2) + '\n')
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New directory for the bundle and checksum index')
    args = parser.parse_args()
    print(json.dumps(prepare(args.output), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
