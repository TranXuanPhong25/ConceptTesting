"""Freeze oracle-approved source suites and cross-evaluate without model/tool generation."""
import argparse
import ast
from collections import Counter
import fcntl
import hashlib
import math
from pathlib import Path
import shutil

from src.benchmarks.adapt_humaneval import pass_at_k
from src.benchmarks.datasets import DatasetLoader
from src.benchmarks.vf3_control_flow import evaluate_stage, progress
from src.modular.artifacts import ArtifactStore
from src.modular.context import PipelineSettings, TaskContext
from src.modular.detection_kinds import classify_arm, kind_counts, evaluation_observations
from src.modular.input_contract import validate_generated_inputs
from src.modular.reporting import Reporter
from src.runtime.artifacts import read, save, digest

ROOT = Path(__file__).resolve().parents[2]


def inspect_expected(output):
    """Diagnose saved oracle drift without running a reference, PUT or model."""
    output = Path(output)
    mismatches, checked, tasks = [], 0, 0
    for path in sorted(output.glob('tasks/*/oracle_valid.json')):
        expected = read(path.parent / 'source_expected.json')
        tasks += 1
        for index, test in enumerate(read(path)['tests']):
            checked += 1
            key = test['input_key']
            if key in expected and expected[key] == test['expected']:
                continue
            row = {'task_id': read(path.parent / 'inputs.json')['task_id'], 'input_index': index,
                   'reason': 'input_key_missing' if key not in expected else 'expected_text_differs',
                   'args': test['args'], 'kwargs': test['kwargs'], 'input_key': key,
                   'source_expected': expected.get(key), 'recomputed_expected': test['expected']}
            if key in expected:
                try:
                    old, new = ast.literal_eval(expected[key]), ast.literal_eval(test['expected'])
                    row['same_literal_value'] = type(old) is type(new) and old == new
                except (ValueError, SyntaxError, TypeError, RecursionError, MemoryError):
                    row['same_literal_value'] = None
            mismatches.append(row)
    result = {'oracle_tasks': tasks, 'evaluated_tasks': len(list(output.glob('tasks/*/result.json'))),
              'inputs_checked': checked, 'mismatch_count': len(mismatches), 'mismatches': mismatches,
              'new_model_calls': 0, 'new_native_calls': 0}
    save(output / 'expected_diagnostics.json', result)
    return result


def prepare(output, *, sources, cohort_path, dataset):
    output, cohort_path = Path(output).resolve(), Path(cohort_path).resolve()
    cohort = read(cohort_path)
    source_paths = {name: Path(value['directory']).resolve() for name, value in sources.items()}
    if any(output == path or path in output.parents for path in source_paths.values()):
        raise ValueError('Cross-evaluation needs a new output outside source runs')
    for path in source_paths.values():
        if read(path / 'status.json')['state'] != 'complete':
            raise ValueError('Source suite is not complete')
    tasks = DatasetLoader(dataset).load_tasks()
    if {t['task_id'] for t in tasks} != {t['task_id'] for t in cohort['tasks']}:
        raise ValueError('Target cohort task split differs from dataset')
    batches, counts = {}, Counter()
    for task in cohort['tasks']:
        number = task['task_id'].split('/')[-1]
        arms, expected = {}, {}
        for label, source in sources.items():
            directory = source_paths[label] / 'tasks' / number
            result = read(directory / 'result.json')
            if result['task_id'] != task['task_id']:
                raise ValueError('Source task identity mismatch')
            records = []
            if not result.get('skip'):
                oracle = read(directory / 'oracle_valid.json')
                for index in oracle['arm_indices'][source['arm']]:
                    test = oracle['tests'][index]
                    key = test['input_key']
                    if key in expected and expected[key] != test['expected']:
                        raise ValueError('Source suites disagree on reference expected output')
                    expected[key] = test['expected']
                    records.append({k: test[k] for k in ('args', 'kwargs')})
            arms[label] = {'inputs': records}
            counts[label] += len(records)
        batch = {'task_id': task['task_id'], 'arms': arms}
        validate_generated_inputs(batch, task_id=task['task_id'])
        batches[number] = batch, expected
    output.mkdir(parents=True, exist_ok=False)
    shutil.copy2(cohort_path, output / 'cohort.json')
    hashes = {}
    for number, (batch, expected) in batches.items():
        path = f'tasks/{number}/inputs.json'
        save(output / path, batch)
        save(output / f'tasks/{number}/source_expected.json', expected)
        hashes[path] = digest(batch)
    config = {
        'dataset': dataset, 'sources': {name: {**value, 'directory': str(source_paths[name])}
                                       for name, value in sources.items()},
        'target_cohort': str(cohort_path), 'target_cohort_sha256': hashlib.sha256(cohort_path.read_bytes()).hexdigest(),
        'task_count': len(tasks), 'target_put_count': sum(t['generated'] for t in cohort['tasks']),
        'base_pass_put_count': sum(t['base_pass'] for t in cohort['tasks']), 'keep_all_target_samples': True,
        'arms': list(sources), 'source_valid_inputs': dict(counts), 'input_digests': hashes,
        'timeout_seconds': 8, 'reference_seed': 271828, 'scorer': 'confirm_first_failures',
        'reference_repeats': 1, 'evaluation_workers': 4, 'new_model_calls': 0, 'new_tool_generation_calls': 0,
        'authorization': 'User: xem còn run nào chưa run thì cho nốt đi',
    }
    save(output / 'config_snapshot.json', config)
    progress(output, 'prepared', 'evaluation', tasks_done=0, total_tasks=len(tasks))
    report(output, config)
    return config


def check(output, config):
    cohort = read(output / 'cohort.json')
    assert len(cohort['tasks']) == config['task_count']
    assert sum(t['base_pass'] for t in cohort['tasks']) == config['base_pass_put_count']
    assert all(t['generated'] == len(t['programs']) == 10 for t in cohort['tasks'])
    counts = Counter()
    for task in cohort['tasks']:
        path = f"tasks/{task['task_id'].split('/')[-1]}/inputs.json"
        batch = read(output / path)
        assert digest(batch) == config['input_digests'][path]
        validate_generated_inputs(batch, task_id=task['task_id'])
        assert set(batch['arms']) == set(config['arms'])
        counts.update({arm: len(row['inputs']) for arm, row in batch['arms'].items()})
    assert dict(counts) == config['source_valid_inputs']
    return cohort


def report(output, config, result=None):
    status = read(output / 'status.json')
    lines = [f"Kết quả PUT pending; trạng thái {status['state']}." if result is None else
             f"Đã chấm đủ {config['task_count']} task/{config['base_pass_put_count']} PUT base-pass đích.",
             f"Freeze bộ test đã qua oracle từ nguồn: {config['sources']}. Input nguồn: {config['source_valid_inputs']}.",
             f"PUT đích: {config['target_cohort']}; giữ nguyên mọi mẫu, không lọc AST.",
             'Không gọi model hoặc sinh tool/test mới; oracle1lượt/8s/input/confirm_first_failures/seed271828. '
             'Bộ test không tiếp cận mã đích khi sinh. Báo riêng từng arm; không báo union.',
             'Chỉ kiểm khả năng áp dụng sang implementation khác của cùng bài toán, không phải bài toán mới.']
    if result:
        lines += ['| Bộ test | Input qua oracle | PUT phát hiện / base-pass | Tỷ lệ (%) | Task phát hiện | pass@1 | pass@5 | pass@10 |',
                  '|---|---:|---:|---:|---:|---:|---:|---:|']
        for arm, row in result['summary']['arms'].items():
            values = result['pass_at_k'][arm]
            lines.append(f"| {arm} | {row['valid_inputs']} | {row['detected']}/{config['base_pass_put_count']} | "
                         f"{100*row['detected']/config['base_pass_put_count']:.2f} | {row['tasks_detected']}/{config['task_count']} | " +
                         ' | '.join(f'{100*values[k]:.2f}%' for k in ('pass@1','pass@5','pass@10')) + ' |')
        lines += [f"Loại sai khác: {result['detection_kinds']}.",
                  f"Oracle rejection: {result['oracle_rejections']}; expected mismatch nguồn:{result['expected_mismatches']}; "
                  f"chấp nhận roundoff float:{result['accepted_float_roundoff']}."]
    lines.append(f'Artifact: {output}')
    (output / 'REPORT.md').write_text('\n\n'.join(lines) + '\n')


def adjacent_float_expected(row):
    if row['reason'] != 'expected_text_differs':
        return False
    try:
        old, new = ast.literal_eval(row['source_expected']), ast.literal_eval(row['recomputed_expected'])
    except (ValueError, SyntaxError, TypeError, RecursionError, MemoryError):
        return False
    # Python 3.12 changed sum(float); accept only one representable step, not scorer tolerance.
    return (type(old) is float and type(new) is float and math.isfinite(old) and math.isfinite(new)
            and old != new and math.nextafter(old, new) == new)


def finish(output, config, cohort, rows, *, allow_float_roundoff=False):
    summary = Reporter.result_counts(rows)
    assert summary['scored_tasks'] == config['task_count'] and summary['evaluated_base_pass'] == config['base_pass_put_count']
    diagnostic = inspect_expected(output)
    rejected = [row for row in diagnostic['mismatches']
                if not (allow_float_roundoff and adjacent_float_expected(row))]
    if rejected:
        first = rejected[0]
        raise ValueError(f"Source expected mismatch: {diagnostic['mismatch_count']} inputs; "
                         f"first {first['task_id']} input {first['input_index']} "
                         f"({first['reason']}). See {output / 'expected_diagnostics.json'}")
    rejections = Counter()
    for task in cohort['tasks']:
        oracle = read(output / 'tasks' / task['task_id'].split('/')[-1] / 'oracle_valid.json')
        rejections.update(r['reason'] for r in oracle['rejected'])
    sizes = [t['generated'] for t in cohort['tasks']]
    base = [t['base_pass'] for t in cohort['tasks']]
    scores = {'base': {f'pass@{k}': pass_at_k(sizes, base, k) for k in (1,5,10)}}
    kinds = {}
    for arm in config['arms']:
        detected = classify_arm(output, arm)
        assert len(detected) == summary['arms'][arm]['detected']
        kinds[arm] = kind_counts(detected)
        by_task_count = Counter(t for t, _ in detected)
        remaining = [t['base_pass'] - by_task_count[t['task_id']] for t in cohort['tasks']]
        scores[arm] = {f'pass@{k}': pass_at_k(sizes, remaining, k) for k in (1,5,10)}
    result = {'summary': summary, 'pass_at_k': scores, 'detection_kinds': kinds,
              'oracle_rejections': dict(rejections), 'expected_mismatches': diagnostic['mismatch_count'],
              'accepted_float_roundoff': diagnostic['mismatch_count'] if allow_float_roundoff else 0,
              'expected_consistency_policy': 'exact text or adjacent finite scalar floats'
                                             if allow_float_roundoff else 'exact text',
              'new_model_calls': 0, 'new_tool_generation_calls': 0}
    save(output / 'modular_summary.json', summary)
    save(output / 'result_digest.json', result)
    progress(output, 'complete', 'evaluation', tasks_done=len(rows), new_model_calls=0, new_tool_generation_calls=0)
    report(output, config, result)


def finalize_saved(output):
    """Aggregate complete checkpoints; permit recorded one-ULP scalar reference drift only."""
    output = Path(output).resolve()
    with (output / '.run.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = read(output / 'config_snapshot.json')
        cohort = check(output, config)
        rows = []
        for task in cohort['tasks']:
            folder = output / 'tasks' / task['task_id'].split('/')[-1]
            row = read(folder / 'result.json')
            oracle = read(folder / 'oracle_valid.json')
            if row['task_id'] != task['task_id'] or row.get('base_pass', 0) != task['base_pass']:
                raise ValueError('Saved result identity or base-pass count mismatch')
            if not row.get('skip'):
                if (set(row['arms']) != set(config['arms']) or row['arm_indices'] != oracle['arm_indices']
                        or row['valid_union'] != len(oracle['tests'])
                        or any(v['valid_inputs'] != len(oracle['arm_indices'][a]) for a, v in row['arms'].items())):
                    raise ValueError('Saved result does not match oracle inputs')
                passing = {str(p['id']) for p in task['programs'] if p['base']['status'] == 'pass'}
                if set(row['outcomes']) != passing:
                    raise ValueError('Missing saved PUT outcomes')
                for pid, outcome in row['outcomes'].items():
                    observations = evaluation_observations(folder, pid, outcome)
                    failing = [i for i, repeats in enumerate(observations) if len(repeats) == 2
                               and all(r['status'] in ('fail', 'error', 'timeout') for r in repeats)]
                    if len(observations) != len(oracle['tests']) or failing != outcome['failing']:
                        raise ValueError('Saved PUT verdict differs from execution checkpoints')
                for arm, values in row['arms'].items():
                    detected = {pid for pid, outcome in row['outcomes'].items()
                                if set(oracle['arm_indices'][arm]).intersection(outcome['failing'])}
                    if set(values['detected_put_ids']) != detected:
                        raise ValueError('Saved arm detections differ from PUT outcomes')
            rows.append(row)
        finish(output, config, cohort, rows, allow_float_roundoff=True)


def run(output, native_lock=None):
    output = Path(output).resolve()
    with (output / '.run.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if read(output / 'status.json')['state'] == 'complete':
            return
        config = read(output / 'config_snapshot.json')
        try:
            cohort = check(output, config)
            dataset = DatasetLoader(config['dataset'])
            tasks, metadata = dataset.load_pipeline_inputs()
            by_task = {t['task_id']: t for t in cohort['tasks']}
            store = ArtifactStore(output)
            settings = PipelineSettings(timeout_seconds=config['timeout_seconds'], scorer=config['scorer'],
                                        reference_seed=config['reference_seed'])
            contexts = [TaskContext(t, metadata[t['task_id']], store, settings, cohort_task=by_task[t['task_id']],
                                    inputs=store.read(f"tasks/{t['task_id'].split('/')[-1]}/inputs.json")) for t in tasks]
            _, rows = evaluate_stage(output, 'frozen_suites', store, contexts, dataset.load_reference_programs(),
                                     Path(native_lock) if native_lock else ROOT / 'src/results/runs/.boundary_native.lock',
                                     workers=config['evaluation_workers'])
            finish(output, config, cohort, rows)
        except BaseException as error:
            prior = read(output / 'status.json')
            progress(output, 'interrupted', 'evaluation', tasks_done=prior.get('tasks_done', 0),
                     error_type=type(error).__name__, new_model_calls=0)
            report(output, config)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--check-expected', action='store_true', help='Read saved oracle mismatch details; never execute programs')
    parser.add_argument('--native-lock', type=Path, help='Optional lock path for isolated parallel evaluations')
    args = parser.parse_args()
    if args.check_expected:
        import json
        result = inspect_expected(args.output)
        print(json.dumps({**{k:v for k,v in result.items() if k != 'mismatches'},
                          'first_mismatches': result['mismatches'][:5],
                          'report': str(args.output / 'expected_diagnostics.json')}, ensure_ascii=False, indent=2))
    elif args.check:
        check(args.output, read(args.output / 'config_snapshot.json'))
        print('Frozen-suite self-check PASS; no model/tool/native execution.')
    else:
        run(args.output, native_lock=args.native_lock)


if __name__ == '__main__':
    main()
