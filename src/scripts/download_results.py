"""Download a verified results bundle from Drive or HTTPS and restore its artifacts."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tempfile
from urllib.parse import urlparse
from urllib.request import urlopen
import zipfile

INDEX = Path(__file__).with_name('results_download.json')


def sha256(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def extract(archive, target):
    for item in archive.infolist():
        path = PurePosixPath(item.filename)
        if path.is_absolute() or '..' in path.parts or '\\' in item.filename or stat.S_ISLNK(item.external_attr >> 16):
            raise ValueError(f'Unsafe archive member: {item.filename}')
        if not (target / item.filename).resolve().is_relative_to(target.resolve()):
            raise ValueError(f'Archive member escapes destination: {item.filename}')
    archive.extractall(target)


def download(url, index, cache):
    parsed = urlparse(url)
    if parsed.scheme not in ('https', 'http'):
        raise ValueError('Use a Google Drive file link or an HTTP(S) download URL')
    if Path(index['filename']).name != index['filename']:
        raise ValueError('Invalid bundle filename')
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / index['filename']
    if target.is_file() and target.stat().st_size == index['bytes'] and sha256(target) == index['sha256']:
        return target
    temporary = target.with_suffix('.zip.part')
    if parsed.hostname in ('drive.google.com', 'docs.google.com'):
        if '/folders/' in parsed.path:
            raise ValueError('Pass the share link of the bundle file')
        if not shutil.which('uvx'):
            raise ValueError('Google Drive downloads require uv. Install uv, then rerun this command')
        subprocess.run(['uvx', '--from', 'gdown==5.2.0', 'gdown', '--fuzzy', '--continue',
                        '--output', str(temporary), url], check=True)
    else:
        with urlopen(url, timeout=120) as response, temporary.open('wb') as handle:
            shutil.copyfileobj(response, handle)
    if temporary.stat().st_size != index['bytes'] or sha256(temporary) != index['sha256']:
        temporary.unlink()
        raise ValueError('Bundle size or SHA-256 differs from results_download.json')
    temporary.replace(target)
    return target


def restore(bundle, index, destination):
    if destination.exists():
        receipt = destination / '.concepttesting-results.json'
        if receipt.is_file() and json.loads(receipt.read_text())['sha256'] == index['sha256']:
            return
        raise FileExistsError('Choose a new restore directory or one previously restored by this downloader')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='concepttesting-restore-', dir=destination.parent) as temporary:
        working = Path(temporary)
        package, data = working / 'package', working / 'data'
        package.mkdir()
        data.mkdir()
        with zipfile.ZipFile(bundle) as archive:
            extract(archive, package)
        manifest = json.loads((package / 'archives/manifest.json').read_text())
        for row in manifest['archives']:
            path = package / 'archives' / row['path']
            if path.name != row['path'] or sha256(path) != row['sha256']:
                raise ValueError(f'Inner ZIP checksum mismatch: {row["path"]}')
            with zipfile.ZipFile(path) as archive:
                extract(archive, data)
        shutil.copytree(package / 'thesis', data, dirs_exist_ok=True)
        (data / '.concepttesting-results.json').write_text(json.dumps(index, ensure_ascii=False, indent=2) + '\n')
        os.rename(data, destination)


def collect_cohorts(data_root, output):
    """Expose byte-identical cohorts without changing the verified archive layout."""
    data_root, output = Path(data_root).resolve(), Path(output).resolve()
    source_map = data_root / 'src/scripts/thesis_sources.json'
    receipt = json.loads((data_root / '.concepttesting-results.json').read_text())
    if sha256(source_map) != receipt['source_map_sha256']:
        raise ValueError('Restored source map checksum mismatch')
    sources = json.loads(source_map.read_text())
    files = []
    for name, definition in sources['cohorts'].items():
        if not name.replace('_', '').isalnum():
            raise ValueError(f'Invalid cohort name: {name}')
        source = (data_root / definition['path']).resolve()
        if not source.is_relative_to(data_root):
            raise ValueError('Cohort path escapes the restored bundle')
        digest = sha256(source)
        target = output / f'{name}.json'
        if target.is_symlink() or (target.exists() and sha256(target) != digest):
            raise FileExistsError(f'Cohort đã có và khác nguồn; không ghi đè: {target}')
        files.append((source, target, digest))
    output.mkdir(parents=True, exist_ok=True)
    for source, target, digest in files:
        if not target.exists():
            with tempfile.TemporaryDirectory(prefix='.cohort-', dir=output) as temporary:
                copied = Path(temporary) / target.name
                shutil.copyfile(source, copied)
                if sha256(copied) != digest:
                    raise ValueError(f'Cohort changed during copy: {source}')
                os.link(copied, target)
    return {target.name: digest for _, target, digest in files}


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    location = parser.add_mutually_exclusive_group()
    location.add_argument('--url', help='Bundle file share link. Defaults to the URL in the checksum index')
    location.add_argument('--bundle', type=Path, help='Already downloaded bundle; verify it without network access')
    parser.add_argument('--index', type=Path, default=INDEX)
    parser.add_argument('--cache', type=Path, default=Path('src/results/download_cache'))
    parser.add_argument('--output', type=Path, default=Path('restored'))
    parser.add_argument('--cohorts-output', type=Path, help='Also copy thesis cohorts to an accessible directory')
    args = parser.parse_args(arguments)
    index = json.loads(args.index.read_text())
    url = args.url or index.get('url')
    if not url and args.bundle is None:
        parser.error('Pass --bundle with the local ZIP or --url with the share link of the bundle matching this index')
    try:
        if args.bundle is not None:
            bundle = args.bundle.resolve()
            if bundle.stat().st_size != index['bytes'] or sha256(bundle) != index['sha256']:
                raise ValueError('Bundle size or SHA-256 differs from results_download.json')
        else:
            bundle = download(url, index, args.cache.resolve())
        restore(bundle, index, args.output.resolve())
        if args.cohorts_output is not None:
            collect_cohorts(args.output, args.cohorts_output)
    except (OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        parser.exit(1, f'Không tải/khôi phục được kết quả: {error}\n')
    print(f'Đã kiểm SHA-256 và khôi phục kết quả tại {args.output.resolve()}')
    if args.cohorts_output is not None:
        print(f'Cohort dùng trong khóa luận: {args.cohorts_output.resolve()}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
