"""Run official EvalPlus checks over saved DeepSeek cohorts, without model calls."""
import argparse
import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import gc
from importlib.metadata import version
from pathlib import Path
import pickle
import shutil
import sys

from evalplus.data import get_human_eval_plus, get_human_eval_plus_hash, get_mbpp_plus, get_mbpp_plus_hash
from evalplus.data.utils import CACHE_DIR

from src.benchmarks.adapt_humaneval import pass_at_k
from src.benchmarks.vf3_control_flow import progress
from src.modular.pynguin.runner import sandbox
from src.runtime.artifacts import read, save

ROOT = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).with_name('evalplus_worker.py')
DATASETS = {
    'humaneval': ('he', get_human_eval_plus, get_human_eval_plus_hash),
    'mbpp': ('mbpp', get_mbpp_plus, get_mbpp_plus_hash),
}


def ast_representatives(task):
    seen, ids = set(), set()
    for program in task['programs']:
        try:
            key = ast.dump(ast.parse(program['code']), include_attributes=False)
        except SyntaxError:
            key = ('syntax_error', program['code'])
        if key not in seen:
            seen.add(key)
            ids.add(str(program['id']))
    return ids


def prepare(output, *, cohort_paths, matched_settings=False):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    cohorts = {}
    for dataset, (_, loader, hash_loader) in DATASETS.items():
        problems, data_hash = loader(), hash_loader()
        cache = Path(CACHE_DIR) / (data_hash + '.pkl')
        if not cache.is_file():
            raise FileNotFoundError('EvalPlus ground truth cache is required')
        with cache.open('rb') as handle:
            expected = pickle.load(handle)
        cohort_path = Path(cohort_paths[dataset]).resolve()
        cohort = read(cohort_path)
        official_ids = {t['task_id']: ('Mbpp/' + t['task_id'].split('/')[-1] if dataset == 'mbpp' else t['task_id'])
                        for t in cohort['tasks']}
        assert set(problems) == set(official_ids.values())
        directory = output / dataset
        save(directory / 'cohort.json', cohort)
        for task in cohort['tasks']:
            assert task['generated'] == len(task['programs']) == 10
            folder = directory / 'tasks' / task['task_id'].split('/')[-1]
            folder.mkdir(parents=True)
            official_id = official_ids[task['task_id']]
            with (folder / 'job.pkl').open('wb') as handle:
                pickle.dump({'dataset': dataset, 'task_id': task['task_id'], 'problem': problems[official_id],
                             'evaluation_policy': 'matched_8s_confirm_first_failures' if matched_settings else 'official_defaults',
                             'expected': expected[official_id], 'programs': task['programs']}, handle)
            shutil.copy2(WORKER, folder / 'evalplus_worker.py')
        cohorts[dataset] = {
            'source_cohort': str(cohort_path), 'dataset_hash': data_hash, 'dataset_version': 'v0.1.10' if dataset == 'humaneval' else 'v0.2.0',
            'task_count': len(cohort['tasks']), 'put_count': sum(t['generated'] for t in cohort['tasks']),
            'base_pass_source': sum(t['base_pass'] for t in cohort['tasks']),
            'base_input_count': sum(len(t['base_input']) for t in problems.values()),
            'plus_input_count': sum(len(t['plus_input']) for t in problems.values()),
        }
        del problems, expected
        gc.collect()
    config = {'evalplus_version': version('evalplus'), 'cohorts': cohorts, 'workers': 2,
              'evaluator': 'evalplus.evaluate.check_correctness, unchanged upstream',
              'min_time_limit': 1.0, 'gt_time_limit_factor': 4.0, 'fast_check': True,
              'sandbox': 'bwrap, no network/home/credentials, official 4GiB maximum per EvalPlus child',
              'task_wall_guard_seconds': 1320, 'keep_all_samples': True, 'new_model_calls': 0,
              'authorization': 'User: cho chạy thử bộ test EvalPlus trên DeepSeek'}
    if matched_settings:
        config.update(evaluation_policy='matched_8s_confirm_first_failures', input_timeout_seconds=8.0,
                      evaluator='evalplus.eval.untrusted_check per input, unchanged upstream comparator; matched timeout/retest orchestration',
                      reference_seed=271828, maximum_memory_bytes=2 * 1024**3,
                      min_time_limit=8.0, gt_time_limit_factor=0.0, task_wall_guard_seconds=21600,
                      sandbox='bwrap, no network/home/credentials; 2GiB per input process',
                      evaluated_scope='Only source-base-passing PUTs, all samples retained for pass@k',
                      authorization='User: phải chạy trên cùng setting timeout với ConceptTesting')
    save(output / 'config_snapshot.json', config)
    progress(output, 'prepared', 'evalplus', tasks_done=0)
    report(output, config)
    return config


def aggregate(cohort, rows, *, matched_settings=False):
    by_task = {row['task_id']: row for row in rows}
    assert len(by_task) == len(cohort['tasks'])
    found, ast_found, base_mismatch, plus_only = [], [], [], []
    base_counts, plus_counts, sizes = [], [], []
    ast_total = 0
    statuses = Counter()
    for task in cohort['tasks']:
        results = by_task[task['task_id']]['programs']
        assert {r['put_id'] for r in results} == {str(p['id']) for p in task['programs']}
        programs = {str(p['id']): p for p in task['programs']}
        representatives = ast_representatives(task)
        ast_total += sum(str(p['id']) in representatives and p['base']['status'] == 'pass' for p in task['programs'])
        sizes.append(task['generated'])
        base_counts.append(task['base_pass'] if matched_settings else sum(r['base_status'] == 'pass' for r in results))
        plus_counts.append(sum(r['base_status'] == r['plus_status'] == 'pass' for r in results))
        for result in results:
            statuses['base_' + result['base_status']] += 1
            statuses['plus_' + result['plus_status']] += 1
            if programs[result['put_id']]['base']['status'] != 'pass':
                continue
            if result['base_status'] != 'pass':
                base_mismatch.append([task['task_id'], result['put_id']])
            elif result['plus_status'] != 'pass':
                plus_only.append([task['task_id'], result['put_id']])
            if result['base_status'] != 'pass' or result['plus_status'] != 'pass':
                key = [task['task_id'], result['put_id']]
                found.append(key)
                if result['put_id'] in representatives:
                    ast_found.append(key)
    return {'scored_tasks': len(rows), 'samples': sum(sizes), 'source_base_pass': sum(t['base_pass'] for t in cohort['tasks']),
            'detected_raw': len(found), 'detected_ast': len(ast_found), 'ast_base_pass': ast_total,
            'detected_pairs': found, 'detected_ast_pairs': ast_found, 'source_base_pass_but_evalplus_base_fail': base_mismatch,
            'plus_only_detected_raw': len(plus_only), 'plus_only_detected_pairs': plus_only,
            'statuses': dict(statuses), 'pass_at_k': {
                ('source_base' if matched_settings else 'official_base'): {f'pass@{k}': pass_at_k(sizes, base_counts, k) for k in (1,5,10)},
                ('source_base_plus_evalplus' if matched_settings else 'official_base_plus'): {f'pass@{k}': pass_at_k(sizes, plus_counts, k) for k in (1,5,10)}},
            'new_model_calls': 0}


def report(output, config):
    status = read(output / 'status.json')
    lines = [f"EvalPlus trên DeepSeek: {status['state']}, pha {status['phase']}; kết quả chưa đủ là pending.",
             'Dùng evaluator chính thức không sửa: HumanEval+v0.1.10 và MBPP+v0.2.0. '
             'Chấm toàn bộ mẫu DeepSeek, giữ trùng; đếm thêm kết quả trên representative AST.',
             'Timeout chính thức: max(1giây,4×thời gian reference)/input, giới hạn tổng upstream khoảng60giây/suite; '
             'fast_check dừng suite khi có failure đầu tiên. Không dùng quy tắc8giây và xác nhận2lượt của ConceptTesting.',
             'Cấu hình:2worker,bwrapkhôngnetwork/credentials,4GiB/child như mặc định upstream;0LLMcall/tokenmới. '
             'Expected và special oracle do EvalPlus cung cấp, ground truth cache local.']
    if config.get('evaluation_policy') == 'matched_8s_confirm_first_failures':
        lines = lines[:1] + [
            'Giữ bộ input/expected và special comparator chính thức của HumanEval+v0.1.10/MBPP+v0.2.0; '
            'giữ mọi mẫu DeepSeek để thống kê raw/AST/pass@k.',
            'Policy chấm lại: đúng8giây/input,2GiB/inputprocess,seed271828+task; '
            'mỗi input chạy trong process mới; chỉ input fail/timeout mới được chấm lại với cùng seed. '
            'Dừng PUT sau failure đầu tiên đã xác nhận, không cần chạy phần còn lại để đếm PUT lỗi.',
            'Chỉ thực thi PUT vượt base nguồn; các mẫu fail base vẫn giữ khi tính pass@k. '
            'Không gọi LLM. EvalPlus chỉ cung cấp input/expected/special comparator nguyên bản; '
            'timeout mặc định1giây và giới hạn60giây/suite của run cũ không áp lên toàn bộ suite ở run này.',
            f"Cấu hình:{config['workers']}worker,bwrapkhôngnetwork/key;config_snapshot.json ghi đủsetting.",
        ]
    for dataset in config['cohorts']:
        path = output / dataset / 'result_digest.json'
        if not path.exists():
            lines.append(f'{dataset}: pending.')
            continue
        result = read(path)
        lines += [f"{dataset}: đã chấm {result['scored_tasks']} task/{result['samples']} mẫu; "
                  f"phát hiện thêm {result['detected_raw']}/{result['source_base_pass']} PUT raw vượt base nguồn, "
                  f"{result['detected_ast']}/{result['ast_base_pass']} PUT sau lọc AST.",
                  f"PUT passbase nguồn nhưng failbase EvalPlus: {len(result['source_base_pass_but_evalplus_base_fail'])}; "
                  f"chỉ fail phần plus khi base EvalPlus pass: {result['plus_only_detected_raw']}. "
                  f"phân loại trạng thái {result['statuses']}.", f"pass@k: {result['pass_at_k']}."]
    lines += [f'Config: {config}', f'Artifact: {output}',
              'Không gộp các bất đồng base suite vào gain riêng plus_input; danh sách base mismatch được báo riêng.']
    (output / 'REPORT.md').write_text('\n\n'.join(lines) + '\n')


def run(output):
    output = Path(output).resolve()
    config = read(output / 'config_snapshot.json')
    with (output / '.run.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if read(output / 'status.json')['state'] == 'complete':
            return
        try:
            native_path = ROOT / 'src/results/runs/.boundary_native.lock'
            native_path.parent.mkdir(parents=True, exist_ok=True)
            with native_path.open('a+') as native:
                fcntl.flock(native, fcntl.LOCK_EX)
                for dataset, definition in config['cohorts'].items():
                    directory = output / dataset
                    cohort = read(directory / 'cohort.json')
                    done = 0
                    progress(output, 'running', dataset, tasks_done=0, total_tasks=definition['task_count'])

                    def evaluate(task):
                        folder = directory / 'tasks' / task['task_id'].split('/')[-1]
                        result_path = folder / 'result.json'
                        if result_path.exists():
                            return read(result_path)
                        outcome = sandbox(sys.executable, folder, 'evalplus_worker.py', config['task_wall_guard_seconds'])
                        save(folder / 'sandbox_receipt.json', outcome)
                        if outcome['status'] != 'complete':
                            raise RuntimeError(f"EvalPlus sandbox task {task['task_id']}: {outcome['status']}")
                        results = [read(folder / f"put_{p['id']}.json") for p in task['programs']]
                        assert all(r['task_id'] == task['task_id'] for r in results)
                        row = {'task_id': task['task_id'], 'programs': results}
                        save(result_path, row)
                        return row

                    with ThreadPoolExecutor(max_workers=config['workers']) as pool:
                        futures = [pool.submit(evaluate, task) for task in cohort['tasks']]
                        for future in as_completed(futures):
                            future.result()
                            done += 1
                            progress(output, 'running', dataset, tasks_done=done, total_tasks=definition['task_count'],
                                     samples_done=sum(len(read(f)['programs']) for f in directory.glob('tasks/*/result.json')))
                    rows = [read(directory / 'tasks' / t['task_id'].split('/')[-1] / 'result.json') for t in cohort['tasks']]
                    save(directory / 'result_digest.json', aggregate(
                        cohort, rows, matched_settings=config.get('evaluation_policy') == 'matched_8s_confirm_first_failures'))
                    report(output, config)
            save(output / 'result_digest.json', {dataset: read(output / dataset / 'result_digest.json') for dataset in config['cohorts']})
            progress(output, 'complete', 'complete', tasks_done=sum(c['task_count'] for c in config['cohorts'].values()), new_model_calls=0)
            report(output, config)
        except BaseException as error:
            prior = read(output / 'status.json')
            progress(output, 'interrupted', prior['phase'], tasks_done=prior.get('tasks_done', 0), error_type=type(error).__name__)
            report(output, config)
            raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--matched-settings', action='store_true', help='Prepare an 8s/input confirmed-failure evaluation')
    parser.add_argument('--cohort-he', type=Path, help='Saved HumanEval DeepSeek cohort JSON for preparation')
    parser.add_argument('--cohort-mbpp', type=Path, help='Saved MBPP DeepSeek cohort JSON for preparation')
    args = parser.parse_args()
    if args.matched_settings and not args.prepare:
        parser.error('--matched-settings requires --prepare and a new output')
    if args.prepare and (args.cohort_he is None or args.cohort_mbpp is None):
        parser.error('--prepare requires --cohort-he and --cohort-mbpp')
    prepare(args.output, cohort_paths={'humaneval': args.cohort_he, 'mbpp': args.cohort_mbpp},
            matched_settings=args.matched_settings) if args.prepare else run(args.output)
