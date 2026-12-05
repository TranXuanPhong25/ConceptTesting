"""Download verified saved suites, then cross-evaluate frozen inputs on DeepSeek PUTs."""
from __future__ import annotations

import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from src.runtime.artifacts import read, save
from src.runtime.snapshot import copy_runtime
from src.scripts import cross_evaluate_saved as cross
from src.scripts.download_results import INDEX, download, restore, sha256
from src.scripts.reproduce_thesis import ROOT, SOURCE_MAP, SavedResults


def inside(root, relative):
    path = Path(relative)
    resolved = (root / path).resolve()
    if path.is_absolute() or '..' in path.parts or not resolved.is_relative_to(root):
        raise ValueError('Source map paths must stay inside the restored bundle')
    return resolved


def freeze_suite(data_root, sources, suite_name, destination, verified):
    definition = sources['suites'][suite_name]
    # Validate source task IDs, verdicts, arm indices and complete source inventory.
    verified.suite(suite_name)
    cohort = verified.cohort(definition['cohort'])
    provenance = {}
    for task_id in cohort['tasks']:
        number = task_id.split('/')[-1]
        tests = {}
        for run in definition['runs']:
            directory = inside(data_root, run['directory']) / 'tasks' / number
            row = read(directory / 'result.json')
            provenance[str((directory / 'result.json').relative_to(data_root))] = sha256(directory / 'result.json')
            if row.get('skip'):
                continue
            oracle_path = directory / 'oracle_valid.json'
            oracle = read(oracle_path)
            provenance[str(oracle_path.relative_to(data_root))] = sha256(oracle_path)
            for arm in run['arms']:
                for index in oracle['arm_indices'][arm]:
                    test = oracle['tests'][index]
                    previous = tests.get(test['input_key'])
                    if previous is not None and previous['expected'] != test['expected']:
                        raise ValueError('Source stages disagree on expected output')
                    tests.setdefault(test['input_key'], test)
        folder = destination / 'tasks' / number
        save(folder / 'result.json', {'task_id': task_id, 'arms': {suite_name: {'valid_inputs': len(tests)}}})
        save(folder / 'oracle_valid.json', {'tests': list(tests.values()),
                                          'arm_indices': {suite_name: list(range(len(tests)))}})
    save(destination / 'source_provenance.json', {'suite': suite_name, 'definition': definition,
                                                'files_sha256': provenance})
    save(destination / 'status.json', {'state': 'complete', 'scope': 'verified_saved_inputs_only',
                                      'new_model_calls': 0, 'new_native_calls': 0})


def prepare(output, *, data_root, sources, dataset, suites, workers, bundle_sha256):
    if output.exists():
        raise FileExistsError('Use a new output directory; resume an existing plan with the same command')
    prefix = 'he' if dataset == 'he-py' else 'mbpp'
    target = prefix + '_deepseek'
    if len(suites) != len(set(suites)):
        raise ValueError('Select each suite only once')
    for definition in sources['cohorts'].values():
        inside(data_root, definition['path'])
    for suite in suites:
        if not suite or not suite.replace('_', '').isalnum():
            raise ValueError('Suite names must contain only letters, digits and underscores')
        definition = sources['suites'][suite]
        if definition['cohort'].split('_')[0] != prefix:
            raise ValueError(f'Suite {suite} belongs to another benchmark')
        for run in definition['runs']:
            inside(data_root, run['directory'])
    cohort_path = inside(data_root, sources['cohorts'][target]['path'])
    verified = SavedResults(data_root, sources)
    cohort = verified.cohort(target)
    if any(row['generated'] != 10 for row in cohort['tasks'].values()):
        raise ValueError('DeepSeek requires all original 10 samples per task')
    output.mkdir(parents=True)
    selected = {}
    for suite in suites:
        directory = output / 'source_suites' / suite
        freeze_suite(data_root, sources, suite, directory, verified)
        selected[suite] = {'directory': str(directory), 'arm': suite}
    config = cross.prepare(output / 'evaluation', sources=selected, cohort_path=cohort_path, dataset=dataset)
    config['evaluation_workers'] = workers
    config['authorization'] = 'CLI: evaluate selected saved suites on DeepSeek; no input or PUT generation'
    save(output / 'evaluation/config_snapshot.json', config)
    cross.check(output / 'evaluation', config)
    copy_runtime(ROOT, output / 'runtime', read_only=True)
    hashes = {str(p.relative_to(output)): sha256(p) for p in (output / 'runtime').rglob('*') if p.is_file()}
    save(output / 'runtime_sources.json', hashes)
    save(output / 'sources.json', sources)
    plan = {'dataset': dataset, 'suites': suites, 'evaluation_workers': workers,
            'bundle_sha256': bundle_sha256, 'data_root': str(data_root),
            'target_cohort_sha256': config['target_cohort_sha256'],
            'metadata_sha256': sha256(output / 'runtime/src/data/benchmarks/mbppplus_v0.2.0_contracts.json')
                               if dataset == 'mbpp-py' else sha256(output / 'runtime/src/data/contracts.json'),
            'policy': 'Frozen project runtime; 8s/input, reference seed271828+task, confirm_first_failures. '
                      'MBPP contracts loaded; current atol/special comparator policy, not official EvalPlus parity.',
            'new_model_calls': 0, 'new_tool_generation_calls': 0}
    plan['evaluation_files_sha256'] = {
        str(p.relative_to(output)): sha256(p) for p in (output / 'evaluation').rglob('*.json')
        if p.name in ('cohort.json', 'config_snapshot.json', 'inputs.json', 'source_expected.json')
    }
    save(output / 'plan.json', plan)
    save(output / 'status.json', {'state': 'prepared', 'phase': 'evaluation', 'metrics': 'pending'})
    (output / 'REPORT.md').write_text('Đã tải/kiểm checksum và freeze các bộ input; kết quả PUT pending.\n'
                                    'Chưa chạy oracle/PUT. Chạy lại cùng lệnh và bỏ --prepare-only để evaluation.\n')
    return plan


def summarize(output):
    directory = output / 'evaluation'
    config = read(directory / 'config_snapshot.json')
    result = read(directory / 'result_digest.json')
    sources = read(output / 'sources.json')
    prefix = 'he' if config['dataset'] == 'he-py' else 'mbpp'
    # Reuse the thesis rule: first AST representative per task, filter by saved base status.
    sources['cohorts'][prefix + '_deepseek']['path'] = 'evaluation/cohort.json'
    cohort = SavedResults(output, sources).cohort(prefix + '_deepseek')
    ast_counts = Counter()
    for path in directory.glob('tasks/*/result.json'):
        row = read(path)
        for arm, values in row.get('arms', {}).items():
            ast_counts[arm] += sum((row['task_id'], str(pid)) in cohort['passing']
                                   for pid in values['detected_put_ids'])
    result['ast_base_pass'] = len(cohort['passing'])
    result['detected_ast_by_arm'] = {name: ast_counts[name] for name in config['arms']}
    result['evaluation_policy'] = read(output / 'plan.json')['policy']
    result['new_model_tokens'] = 0
    save(output / 'result_digest.json', result)
    lines = [f"Đã chấm {config['task_count']} task DeepSeek; giữ đủ10mẫu/bài cho pass@k. "
             'Đây là đánh giá lại input đã lưu bằng runtime đóng băng của lần chuẩn bị, không phải sinh lại input.',
             f"Mẫu số raw là {config['base_pass_put_count']} PUT vượt base; AST là {result['ast_base_pass']} PUT phân biệt.",
             f"Các suite: {config['arms']}. Timeout8s/input,seed271828+task,confirmfailure2lượt. "
             '0modelcalls/0tokenmới/0toolgeneration. Contract hiện tại áp dụng lại khi oracle; input vi phạm bị loại.',
             result['evaluation_policy'], '',
             '| Suite | Input qua oracle | PUT raw/base | PUT AST/base | pass@1 (%) | pass@5 (%) | pass@10 (%) |',
             '|---|---:|---:|---:|---:|---:|---:|']
    for arm, values in result['summary']['arms'].items():
        scores = result['pass_at_k'][arm]
        lines.append(f"| {arm} | {values['valid_inputs']} | {values['detected']}/{config['base_pass_put_count']} | "
                     f"{ast_counts[arm]}/{result['ast_base_pass']} | " +
                     ' | '.join(f'{100*scores[k]:.2f}' for k in ('pass@1','pass@5','pass@10')) + ' |')
    lines += ['', f"Input bị loại: {result['oracle_rejections']}. Expected mismatch nguồn: {result['expected_mismatches']}.",
              f"Chấp nhận roundoff float: {result.get('accepted_float_roundoff', 0)}; "
              f"quy tắc: {result.get('expected_consistency_policy', 'exact text')}. "
              'Verdict dùng expected tính lại trên máy evaluation; giữ nguyên scorer và checkpoint.',
              f'Artifact: {output}. Không sửa hoặc lấy lại verdict đích từ bundle; evaluation dùng checkpoint mới ở evaluation/.']
    (output / 'REPORT.md').write_text('\n\n'.join(lines) + '\n')
    save(output / 'status.json', {'state': 'complete', 'phase': 'evaluation',
                                 'tasks_done': config['task_count'], 'new_model_calls': 0})


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--url', help='Google Drive FILE share link; prompts for it when omitted')
    source.add_argument('--bundle', type=Path, help='Use a local ZIP, verified against --index; no download')
    parser.add_argument('--index', type=Path, default=INDEX)
    parser.add_argument('--source-map', type=Path, default=SOURCE_MAP)
    parser.add_argument('--dataset', required=True, choices=('he-py', 'mbpp-py'))
    parser.add_argument('--suites', nargs='+', required=True, help='Suite names in the source map, e.g. mbpp_glm_naive mbpp_glm_ct')
    parser.add_argument('--cache', type=Path, default=Path('src/results/download_cache'))
    parser.add_argument('--data-root', type=Path, default=Path('restored'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--native-lock', type=Path,
                        help='Use a separate native-execution lock when evaluation targets are isolated')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare-only', action='store_true', help='Download and freeze; do not execute any oracle or PUT')
    mode.add_argument('--finalize-saved', action='store_true',
                      help='Aggregate complete checkpoints only; allow one-ULP finite scalar expected drift, no execution')
    args = parser.parse_args(arguments)
    if not 1 <= args.workers <= 32:
        parser.error('--workers must be between1and32')
    output, data_root = args.output.resolve(), args.data_root.resolve()
    if output == data_root or output in data_root.parents or data_root in output.parents:
        parser.error('--output and --data-root must be separate directory trees')
    index = read(args.index)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.with_name(output.name + '.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (output / 'plan.json').exists():
            plan = read(output / 'plan.json')
            if (plan['dataset'], plan['suites'], plan['evaluation_workers'], plan['bundle_sha256']) != (
                    args.dataset, args.suites, args.workers, index['sha256']):
                raise ValueError('Resume arguments differ from the frozen plan; use a new output')
        else:
            if args.finalize_saved:
                raise ValueError('--finalize-saved requires an existing frozen plan and complete checkpoints')
            if args.bundle:
                bundle = args.bundle.resolve()
                if bundle.stat().st_size != index['bytes'] or sha256(bundle) != index['sha256']:
                    raise ValueError('Local bundle size or SHA-256 differs from results_download.json')
            else:
                url = args.url
                if not url:
                    try:
                        url = input('Dán link Google Drive của bundle: ').strip()
                    except EOFError:
                        parser.error('Pass --url or --bundle when running without interactive input')
                if not url:
                    parser.error('Google Drive bundle link must not be empty')
                bundle = download(url, index, args.cache.resolve())
            restore(bundle, index, data_root)
            plan = prepare(output, data_root=data_root, sources=read(args.source_map), dataset=args.dataset,
                           suites=args.suites, workers=args.workers, bundle_sha256=index['sha256'])
        cross.check(output / 'evaluation', read(output / 'evaluation/config_snapshot.json'))
        for name, expected in plan['evaluation_files_sha256'].items():
            if sha256(output / name) != expected:
                raise ValueError('Frozen cohort, config or inputs changed; use a new output')
        for name, expected in read(output / 'runtime_sources.json').items():
            if sha256(output / name) != expected:
                raise ValueError('Frozen runtime changed; refusing checkpoint reuse')
        if args.prepare_only:
            print(f'Đã chuẩn bị {output}; chưa chạy oracle/PUT, metric pending.')
            return 0
        if args.finalize_saved:
            cross.finalize_saved(output / 'evaluation')
            save(output / 'saved_finalization.json', {
                'mode': 'aggregate_saved_checkpoints', 'new_native_calls': 0, 'new_model_calls': 0,
                'aggregation_sources_sha256': {str(p.relative_to(ROOT)): sha256(p) for p in
                                              (Path(__file__).resolve(), Path(cross.__file__).resolve())},
                'frozen_runtime_changed': False,
            })
            summarize(output)
            print(f'Đã tổng hợp checkpoint; không chạy lại oracle/PUT. Report: {output / "REPORT.md"}')
            return 0
        if sys.platform != 'linux':
            raise RuntimeError('Native evaluation requires Linux with working bubblewrap namespaces')
        if not shutil.which('bwrap'):
            raise RuntimeError('Install bubblewrap before evaluation; PUTs never run outside the sandbox')
        # Only repository snapshot code executes, never Python scripts restored from the bundle.
        runtime = output / 'runtime'
        save(output / 'status.json', {'state': 'running', 'phase': 'evaluation', 'metrics': 'pending'})
        try:
            with (output / 'worker.log').open('ab') as log:
                command = [sys.executable, '-P', '-B', '-m', 'src.scripts.cross_evaluate_saved',
                           str(output / 'evaluation')]
                if args.native_lock:
                    command += ['--native-lock', str(args.native_lock.resolve())]
                subprocess.run(command, cwd=runtime,
                               env={**os.environ, 'PYTHONPATH': str(runtime)}, stdout=log, stderr=log, check=True)
            summarize(output)
        except BaseException as error:
            save(output / 'status.json', {'state': 'interrupted', 'phase': 'evaluation',
                                         'metrics': 'pending', 'error_type': type(error).__name__})
            with (output / 'REPORT.md').open('a') as report:
                report.write('\nEvaluation bị ngắt; metric cuối pending. Giữ checkpoint; '
                             'xem evaluation/status.json và worker.log, resume bằng cùng lệnh.\n')
            if isinstance(error, subprocess.CalledProcessError):
                log_path = output / 'worker.log'
                print(f'Worker evaluation thoát mã {error.returncode}. Cuối log {log_path}:', file=sys.stderr)
                with log_path.open('rb') as log:
                    log.seek(max(0, log_path.stat().st_size - 8192))
                    print(log.read().decode('utf-8', errors='replace'), file=sys.stderr)
            raise
    print(f'Đã chấm xong; report: {output / "REPORT.md"}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
