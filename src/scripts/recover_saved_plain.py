"""Recover rejected Plain responses and evaluate them without model calls."""
import argparse
import ast
from collections import Counter
from dataclasses import asdict
import fcntl
import hashlib
from pathlib import Path
import shutil

from src.benchmarks.datasets import DatasetLoader
from src.benchmarks.vf3_control_flow import evaluate_stage, progress
from src.models.core_model import ModelResponse
from src.modular.artifacts import ArtifactStore
from src.modular.cohort import call_usage
from src.modular.context import PipelineSettings, TaskContext
from src.modular.detection_kinds import classify_arm, kind_counts
from src.modular.input_contract import validate_generated_inputs
from src.modular.plain import PlainArm
from src.modular.reporting import Reporter
from src.runtime.artifacts import read, save

ROOT = Path(__file__).resolve().parents[2]


def source_hashes(source):
    return {
        str(path.relative_to(source)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((source / 'tasks').rglob('*.json'))
    }


def check(output):
    config = read(output / 'config_snapshot.json')
    source = Path(config['recovered_from'])
    receipt = read(output / 'recovery_audit.json')
    if source_hashes(source) != receipt['source_files_sha256']:
        raise ValueError('Original source checkpoints changed')
    changed = {row['task_id'] for row in receipt['changed_tasks']}
    cohort = read(output / 'cohort.json')
    for task in cohort['tasks']:
        number = task['task_id'].split('/')[-1]
        old = read(source / 'tasks' / number / 'inputs.json')
        batch = read(output / 'tasks' / number / 'inputs.json')
        validate_generated_inputs(batch, task_id=task['task_id'])
        if task['task_id'] in changed:
            assert not old['arms']['plain']['inputs']
            assert 0 < len(batch['arms']['plain']['inputs']) <= config['settings']['input_budget']
        else:
            assert old == batch
            assert read(source / 'tasks' / number / 'result.json') == read(output / 'tasks' / number / 'result.json')
    return config, cohort


def prepare(source, output):
    source, output = source.resolve(), output.resolve()
    if output == source or source in output.parents or output in source.parents:
        raise ValueError('Recovery requires a separate new output directory')
    if output.exists():
        raise ValueError('Recovery output already exists')
    if read(source / 'status.json')['state'] != 'complete':
        raise ValueError('Original evaluation must be complete')
    original = read(source / 'config_snapshot.json')
    dataset = DatasetLoader(original['dataset'])
    tasks, metadata = dataset.load_pipeline_inputs()
    cohort_path = Path(original['source_cohort'])
    cohort = read(cohort_path)
    by_id = {task['task_id']: task for task in cohort['tasks']}
    assert set(by_id) == {task['task_id'] for task in tasks}
    settings = PipelineSettings(
        input_budget=original['inputs_per_task'], input_tokens=original['completion_tokens'],
        context_tokens=original['context_tokens'], input_temperature=original['temperature'],
        input_seed=original['seed'], reference_seed=original['reference_seed'],
        timeout_seconds=original['timeout_seconds'], scorer=original['scorer'])
    fingerprints = source_hashes(source)
    output.mkdir(parents=True)
    shutil.copy2(cohort_path, output / 'cohort.json')
    shutil.copytree(source / 'tasks', output / 'tasks')
    store = ArtifactStore(output)
    changed, unresolved = [], []
    for task in tasks:
        directory = output / 'tasks' / task['task_id'].split('/')[-1]
        batch = read(directory / 'inputs.json')
        if batch.get('skip'):
            continue
        old = batch['arms']['plain']
        if old['inputs'] or not any(r['reason'] == 'invalid_response' for r in old.get('rejected', [])):
            continue
        response = ModelResponse(**read(directory / 'calls/plain/response.json'))
        context = TaskContext(task, metadata[task['task_id']], store, settings, cohort_task=by_id[task['task_id']])
        decoded = PlainArm().decode_response(response, context)
        if not decoded['inputs']:
            unresolved.append(task['task_id'])
            continue
        batch['arms']['plain'] = decoded
        validate_generated_inputs(batch, task_id=task['task_id'])
        save(directory / 'inputs.json', batch)
        for name in ('oracle_valid.json', 'oracle_0.json', 'result.json'):
            (directory / name).unlink(missing_ok=True)
        shutil.rmtree(directory / 'evaluation', ignore_errors=True)
        changed.append({'task_id': task['task_id'], 'decoded_inputs': len(decoded['inputs']),
                        'rejected': decoded['rejected'], 'response_repairs': decoded.get('response_repairs', [])})
    config = {
        'dataset': original['dataset'], 'model_name': original['model_name'],
        'recovered_from': str(source), 'source_cohort': str(cohort_path),
        'source_cohort_sha256': hashlib.sha256(cohort_path.read_bytes()).hexdigest(),
        'settings': asdict(settings), 'evaluation_workers': 4, 'task_count': len(tasks),
        'new_model_calls': 0, 'new_model_tokens': 0, 'inherited_usage': call_usage(source),
        'authorization': 'User: chạy đi, rồi gộp vào cái đống results để hoàn chỉnh',
    }
    save(output / 'config_snapshot.json', config)
    save(output / 'modular_manifest.json', {
        'tasks': [task['task_id'] for task in tasks], 'settings': asdict(settings),
        'arms': [{'name': 'plain', 'configuration': {}}],
        'input_generator': {'mode': 'saved-response-recovery', 'source_run': str(source)},
        'model': original['model_name']})
    save(output / 'recovery_audit.json', {
        'source_files_sha256': fingerprints, 'changed_tasks': changed,
        'unresolved_invalid_response_tasks': unresolved,
        'policy': 'Keep original accepted batches and evaluation checkpoints. Reparse only rejected empty responses.',
        'new_model_calls': 0, 'new_model_tokens': 0})
    check(output)
    progress(output, 'prepared', 'recovery', tasks_done=0, changed_tasks=len(changed))
    (output / 'REPORT.md').write_text('Kết quả oracle và PUT pending. Đã khôi phục response đã lưu, không gọi model.\n')
    return config


def detected(directory, representatives):
    return {
        (row['task_id'], str(pid))
        for path in directory.glob('tasks/*/result.json')
        for row in [read(path)]
        for pid in row.get('arms', {}).get('plain', {}).get('detected_put_ids', [])
    } & representatives


def run(output):
    output = output.resolve()
    with (output / '.run.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if read(output / 'status.json')['state'] == 'complete':
            return
        config, cohort = check(output)
        store = ArtifactStore(output)
        dataset = DatasetLoader(config['dataset'])
        tasks, metadata = dataset.load_pipeline_inputs()
        by_id = {task['task_id']: task for task in cohort['tasks']}
        settings = PipelineSettings.from_snapshot(config['settings'])
        contexts = [TaskContext(task, metadata[task['task_id']], store, settings,
                               cohort_task=by_id[task['task_id']],
                               inputs=read(output / 'tasks' / task['task_id'].split('/')[-1] / 'inputs.json'))
                    for task in tasks]
        try:
            _, rows = evaluate_stage(output, 'saved_response_recovery', store, contexts,
                                     dataset.load_reference_programs(), ROOT / 'src/results/runs/.boundary_native.lock',
                                     workers=config['evaluation_workers'])
            summary = Reporter.result_counts(rows)
            assert summary['scored_tasks'] == len(tasks)
            assert summary['evaluated_base_pass'] == sum(task['base_pass'] for task in cohort['tasks'])
            representatives = set()
            base = 0
            for task in cohort['tasks']:
                seen = set()
                for program in task['programs']:
                    key = ast.dump(ast.parse(program['code']), include_attributes=False)
                    if key not in seen and program['base']['status'] == 'pass':
                        representatives.add((task['task_id'], str(program['id'])))
                        base += 1
                    seen.add(key)
            source = Path(config['recovered_from'])
            old, new = detected(source, representatives), detected(output, representatives)
            kinds = classify_arm(output, 'plain')
            ast_kinds = {key: value for key, value in kinds.items() if key in representatives}
            assert new == set(ast_kinds) and old <= new
            rejections = Counter()
            for context in contexts:
                if not read(output / context.task_directory / 'result.json').get('skip'):
                    rejections.update(r['reason'] for r in read(output / context.task_directory / 'oracle_valid.json')['rejected'])
            receipt = read(output / 'recovery_audit.json')
            metrics = {
                'summary': summary, 'ast_base_pass': base, 'ast_detected': len(new),
                'ast_tasks_detected': len({t for t, p in new}), 'ast_detected_pairs': sorted(new),
                'gain_over_source': sorted(new - old), 'loss_vs_source': sorted(old - new),
                'detection_kinds': kind_counts(kinds), 'ast_detection_kinds': kind_counts(ast_kinds),
                'oracle_rejections': dict(rejections), 'recovered_tasks': len(receipt['changed_tasks']),
                'new_model_calls': 0, 'new_model_tokens': 0, 'inherited_usage': config['inherited_usage'],
            }
            check(output)
            save(output / 'modular_summary.json', summary)
            save(output / 'result_digest.json', metrics)
            progress(output, 'complete', 'evaluation', tasks_done=len(rows), new_model_calls=0)
            row = summary['arms']['plain']
            (output / 'REPORT.md').write_text(
                f"Naive sau recovery phát hiện {len(new)}/{base} PUT phân biệt AST, "
                f"tăng {len(new-old)} và mất {len(old-new)} PUT so với run nguồn.\n\n"
                "Kết quả dùng chương trình tham chiếu MBPP+ và giới hạn thực thi của run gốc. "
                "MBPP+ thiếu contract thực thi nên sai khác cần được đọc trong phạm vi oracle.\n\n"
                f"{len(tasks)} task, {summary['evaluated_base_pass']} PUT qua base trước lọc AST; "
                f"{row['valid_inputs']} input qua oracle và {row['tasks_detected']} task có phát hiện.\n\n"
                f"Khôi phục {len(receipt['changed_tasks'])} task; "
                f"{len(receipt['unresolved_invalid_response_tasks'])} task còn invalid_response. "
                f"Oracle rejection: {dict(rejections)}.\n\n"
                f"Budget {settings.input_budget} input/task, timeout {settings.timeout_seconds}s/input, "
                f"reference seed {settings.reference_seed}, scorer {settings.scorer}. "
                "0 model call và 0 token mới. Usage generation nguồn được giữ trong config_snapshot.json.\n\n"
                f"Nguồn {source}\n\nArtifact {output}\n")
        except BaseException as error:
            progress(output, 'interrupted', 'evaluation', error_type=type(error).__name__)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--prepare-from', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.prepare_from:
        prepare(args.prepare_from, args.output)
    elif args.check:
        check(args.output.resolve())
        print('Recovery checkpoints verified; no model or native execution.')
    else:
        run(args.output)


if __name__ == '__main__':
    main()
