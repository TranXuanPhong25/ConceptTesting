"""Package saved HumanEval and MBPP+ tests from the verified Drive bundle."""
import json
from pathlib import Path
import tempfile
import zipfile

from src.benchmarks.datasets import DatasetLoader
from src.modular.input_contract import validate_input_literal
from src.runtime.artifacts import read, save
from src.scripts.download_results import INDEX, main as restore_bundle, sha256
from src.scripts.evaluate_deepseek_from_drive import freeze_suite
from src.scripts.reproduce_thesis import ROOT, SavedResults


SUITES = ('he_qwen_ct', 'he_glm_ct', 'he_qwen_naive', 'he_glm_naive',
          'mbpp_qwen_ct', 'mbpp_glm_ct', 'mbpp_qwen_naive', 'mbpp_glm_naive')
OUTPUT = ROOT / 'src/results/test-suites.zip'


def package(data_root, source_map, output, suites=SUITES):
    data_root, output = Path(data_root).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError(f'Không ghi đè gói đã có: {output}')
    sources = read(source_map)
    receipt = read(data_root / '.concepttesting-results.json')
    if (receipt['source_map_sha256'] != sha256(source_map)
            or receipt['snapshot_date'] != sources['snapshot_date']):
        raise ValueError('Bundle và source map không cùng snapshot')
    if not suites or len(set(suites)) != len(suites):
        raise ValueError('Chọn ít nhất một suite, không lặp lại')
    for name in suites:
        if name not in SUITES:
            raise ValueError(f'Không hỗ trợ suite: {name}')
    verified = SavedResults(data_root, sources)
    datasets = {name: 'he-py' if name.startswith('he_') else 'mbpp-py' for name in suites}
    metadata = {dataset: DatasetLoader(dataset).load_metadata() for dataset in set(datasets.values())}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='concepttesting-tests-') as temporary:
        root = Path(temporary)
        counts = {}
        for name in suites:
            destination = root / 'source_suites' / name
            freeze_suite(data_root, sources, name, destination, verified)
            tasks = []
            with (destination / 'tests.jsonl').open('w', encoding='utf-8') as handle:
                for task_id in verified.cohort(sources['suites'][name]['cohort'])['tasks']:
                    oracle = read(destination / 'tasks' / task_id.split('/')[-1] / 'oracle_valid.json')
                    for record in oracle['tests']:
                        validate_input_literal(record)
                    tasks.append(len(oracle['tests']))
                    handle.write(json.dumps({'task_id': task_id, 'tests': oracle['tests'],
                                             'metadata': metadata[datasets[name]][task_id]}, ensure_ascii=False) + '\n')
            counts[name] = {'dataset': datasets[name], 'tasks': len(tasks),
                            'tasks_with_inputs': sum(n > 0 for n in tasks),
                            'inputs': sum(tasks)}
        manifest = {
            'datasets': sorted(set(datasets.values())), 'snapshot_date': sources['snapshot_date'],
            'source_bundle_sha256': receipt['sha256'], 'source_map_sha256': sha256(source_map),
            'suites': counts, 'new_model_calls': 0, 'new_native_calls': 0,
            'evaluation': 'not_run',
            'format': 'source_suites/<suite>/tests.jsonl: task_id, tests, metadata. '
                      'args/kwargs/expected là Python literal, không phải JSON value. '
                      'Mỗi suite gộp input trùng giữa các arm theo input_key; không gộp giữa các suite. '
                      'Task không có input được giữ với tests=[].',
            'policy': 'Giữ expected của oracle nguồn; không tính lại. Khi chấm, dùng runtime '
                      'của repository với contract, atol và special comparator; không chỉ so ==. '
                      'Bộ input phụ thuộc các task có PUT vượt base của cohort nguồn.',
        }
        save(root / 'manifest.json', manifest)
        save(root / 'thesis_sources.json', sources)
        save(root / 'checksums.json', {p.relative_to(root).as_posix(): sha256(p)
                                      for p in sorted(root.rglob('*')) if p.is_file()})
        # Publish only after all validation succeeds; an existing ZIP is never replaced.
        with output.open('xb') as handle, zipfile.ZipFile(handle, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob('*')):
                if path.is_file():
                    archive.write(path, path.relative_to(root).as_posix())
    return {**manifest, 'output': str(output), 'sha256': sha256(output)}


def main():
    from src.scripts.readme import BUNDLE, BUNDLE_URL, DATA_ROOT, SOURCE_MAP

    if OUTPUT.exists():
        raise FileExistsError(f'Không ghi đè gói đã có: {OUTPUT}')
    index = read(INDEX)
    if index['source_map_sha256'] != sha256(SOURCE_MAP):
        raise ValueError('Source map không khớp index bundle')
    args = ['--output', str(DATA_ROOT)]
    args += ['--bundle', str(BUNDLE)] if BUNDLE.is_file() else ['--url', BUNDLE_URL or index['url']]
    restore_bundle(args)
    print(json.dumps(package(DATA_ROOT, SOURCE_MAP, OUTPUT), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
