"""Rerun current ControlFlow from saved VF3 inputs, without a runtime snapshot."""
from __future__ import annotations

import argparse
import ast
import copy
from dataclasses import asdict
import fcntl
import os
from pathlib import Path

from src.benchmarks.datasets import DatasetLoader
from src.benchmarks.vf3_control_flow import evaluate_stage, generate_stage, progress
from src.models import OPENROUTER_PROFILES, create_model
from src.models.environment import load_model_environment
from src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME, generation_call_cap
from src.modular.artifacts import ArtifactStore
from src.modular.cohort import call_usage, load_cohort
from src.modular.context import PipelineSettings, TaskContext
from src.modular.input_contract import validate_generated_inputs
from src.modular.reporting import Reporter
from src.runtime.artifacts import read, save


ROOT = Path(__file__).resolve().parents[2]


def deduplicate_cohort(cohort):
    cohort = copy.deepcopy(cohort)
    mapping = {}
    for task in cohort['tasks']:
        unique, representatives = {}, {}
        for program in task['programs']:
            key = ast.dump(ast.parse(program['code']), include_attributes=False)
            if key in unique and unique[key]['base']['status'] != program['base']['status']:
                raise ValueError('Identical ASTs have inconsistent base verdicts')
            unique.setdefault(key, program)
            representatives[str(program['id'])] = str(unique[key]['id'])
        task['programs'] = list(unique.values())
        task['generated'] = len(task['programs'])
        task['base_pass'] = sum(p['base']['status'] == 'pass' for p in task['programs'])
        mapping[task['task_id']] = representatives
    return cohort, mapping


def prepare(source, output, prior_arms, *, deduplicate_puts=False,
            generation_workers=None, evaluation_workers=None):
    source, output = source.resolve(), output.resolve()
    if output == source or source in output.parents:
        raise ValueError('Use a new output outside the source run')
    config = read(source / 'config_snapshot.json')
    if config['dataset'] != 'he-py':
        raise ValueError('This rerun is scoped to HumanEval')
    cohort_path = Path(config['source_cohort'])
    cohort = load_cohort(cohort_path)
    original_put_count = sum(row['generated'] for row in cohort['tasks'])
    if deduplicate_puts:
        cohort, mapping = deduplicate_cohort(cohort)
    tasks = DatasetLoader('he-py').load_tasks()
    if {t['task_id'] for t in tasks} != {t['task_id'] for t in cohort['tasks']}:
        raise ValueError('Source cohort does not cover HumanEval')
    prior_arms = list(prior_arms or [])
    batches = []
    for task in tasks:
        number = task['task_id'].split('/')[-1]
        batch = read(source / f'vf3/tasks/{number}/inputs.json')
        validate_generated_inputs(batch, task_id=task['task_id'])
        if not batch.get('skip'):
            batch = {'task_id': task['task_id'], 'arms': {
                arm: {'inputs': batch['arms'][arm]['inputs']} for arm in prior_arms}}
        batches.append((number, batch))
    settings = PipelineSettings(
        input_budget=config['inputs_per_task'], input_tokens=config['completion_tokens'],
        context_tokens=config['context_tokens'], input_temperature=config['temperature'],
        input_seed=config['seed'], reference_seed=config['reference_seed'],
        timeout_seconds=config['timeout_seconds'], scorer=config['scorer'],
    )
    eligible = sum(row['base_pass'] > 0 for row in cohort['tasks'])
    model_name = config['model_name']
    prepared = {
        'dataset': 'he-py', 'source_run': str(source), 'source_cohort': str(cohort_path),
        'source_prior': str(source / 'vf3'), 'prior_arms': prior_arms,
        'output_directory': str(output), 'settings': asdict(settings),
        'model_backend': config.get('model_backend', 'qwen'), 'model_name': model_name,
        'model_profile': OPENROUTER_PROFILES.get(model_name),
        'generation_workers': generation_workers or config['generation_workers'],
        'evaluation_workers': evaluation_workers or 1,
        'task_count': len(tasks), 'eligible_task_count': eligible,
        'source_put_count': sum(row['generated'] for row in cohort['tasks']),
        'original_source_put_count': original_put_count,
        'cohort_deduplication': 'ast_without_locations' if deduplicate_puts else 'none',
        'base_pass_put_count': sum(row['base_pass'] for row in cohort['tasks']),
        'logical_call_cap': eligible * generation_call_cap(REPAIRED_OBLIGATION_ARM_NAME),
        'transport_attempt_cap_per_call': 3,
        'prior_input_records': sum(len(arm['inputs']) for _, batch in batches
                                   for arm in batch.get('arms', {}).values()),
        'evaluation': 'merged_prior_and_new_cf_inputs_shared_oracle_and_scorer',
        'runtime_snapshot': False, 'predicate_measurement': True,
        'hypothesis_sampling': True,
    }
    output.mkdir(parents=True, exist_ok=False)
    save(output / 'config_snapshot.json', prepared)
    save(output / 'cohort.json', cohort)
    if deduplicate_puts:
        save(output / 'ast_representatives.json', mapping)
    prior = ArtifactStore(output / 'prior')
    for number, batch in batches:
        prior.write(f'tasks/{number}/inputs.json', batch)
    progress(output, 'prepared', 'control_flow', step='generation', tasks_done=0)
    write_report(output, prepared)
    return prepared


def merge_inputs(prior, current):
    if prior['task_id'] != current['task_id']:
        raise ValueError('Prior and ControlFlow task IDs differ')
    if current.get('skip'):
        return current
    if prior.get('skip'):
        raise ValueError('Cannot evaluate a generated ControlFlow task with skipped prior inputs')
    if set(prior['arms']) & set(current['arms']):
        raise ValueError('Prior and ControlFlow arm names overlap')
    return {'task_id': current['task_id'], 'arms': {**prior['arms'], **current['arms']}}


def write_report(output, config):
    status = read(output / 'status.json')
    result = read(output / 'result_digest.json') if (output / 'result_digest.json').is_file() else None
    lines = [
        (f"Hợp prior và ControlFlow phát hiện {result['union_detected']}/{config['base_pass_put_count']} PUT; "
         f"ControlFlow thêm {result['additional_over_prior']} PUT ngoài prior."
         if result else f"Kết quả PUT pending; trạng thái {status['state']}, pha {status['phase']}."),
        'Kết quả của một lần chạy; không cô lập tác động riêng của prompt tự kiểm predicate.', '',
        f"HumanEval: {config['task_count']} task, {config['source_put_count']} PUT nguồn, "
        f"{config['base_pass_put_count']} PUT qua base test.",
        f"Lọc trùng PUT: {config.get('cohort_deduplication', 'none')}.",
        f"Model {config['model_name']}; prior {config['prior_arms']}, "
        f"{config['prior_input_records']} input records trước kiểm tra/dedup/oracle.",
        f"Budget: {config['settings']}; tối đa {config['logical_call_cap']} logical model calls "
        f"với tối đa 3 transport attempts/call; {config['generation_workers']} worker.",
        'Chỉ sinh mới ControlFlow, có Hypothesis sampling; '
        + ('đo predicate và dùng membership theo snapshot cũ; '
           if config.get('predicate_measurement') else 'LLM predicate_review và không đo predicate; ')
        + 'không sinh lại EP/BVA/DT. '
        'Gộp input prior và CF trước một evaluation dùng chung oracle, dedup và scorer.',
        f"Nguồn run: {config['source_run']}", f"Nguồn cohort: {config['source_cohort']}",
        f"Output: {output}", '',
    ]
    usage = call_usage(output / 'control_flow')
    lines.append(f"Model calls/usage mới: {usage}")
    if result:
        lines.extend(['', '| Arm | Input qua oracle | PUT phát hiện | Task phát hiện |', '|---|---:|---:|---:|'])
        for arm, row in result['summary']['arms'].items():
            lines.append(f"| {arm} | {row['valid_inputs']} | {row['detected']}/{config['base_pass_put_count']} | "
                         f"{row['tasks_detected']}/{config['eligible_task_count']} |")
        lines.append(f"Task skip: {result['skips']}")
    elif status.get('error_type'):
        lines.append(f"Lỗi: {status['error_type']}; giữ checkpoint để tiếp tục trong budget cũ.")
    (output / 'REPORT.md').write_text('\n\n'.join(lines) + '\n')


def run(output):
    config = read(output / 'config_snapshot.json')
    if read(output / 'status.json')['state'] == 'complete':
        return
    with (output / '.run.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            settings = PipelineSettings.from_snapshot(config['settings'])
            load_model_environment(ROOT, config['model_backend'])
            if config['model_backend'] == 'openrouter':
                os.environ['OPENROUTER_REASONING_EFFORT'] = 'high'
            model = create_model(backend=config['model_backend'], model_name=config['model_name'],
                                 context=settings.context_tokens)
            save(output / 'endpoint_readiness.json', model.check_endpoint())
            dataset = DatasetLoader('he-py')
            tasks, metadata = dataset.load_pipeline_inputs()
            cohort = {row['task_id']: row for row in read(output / 'cohort.json')['tasks']}
            prior = ArtifactStore(output / 'prior', read_only=True)
            generation_config = {'generation_workers': config['generation_workers']}
            cf, contexts = generate_stage(output, 'control_flow', tasks, metadata, cohort,
                                          generation_config, settings, model, prior=prior)
            evaluation = ArtifactStore(output / 'evaluation')
            evaluation_contexts = []
            for context in contexts:
                path = context.task_directory + '/inputs.json'
                merged = merge_inputs(prior.read(path), cf.read(path))
                evaluation.write(path, merged)
                evaluation_contexts.append(TaskContext(
                    context.task, context.metadata, evaluation, settings,
                    cohort_task=context.cohort_task, inputs=merged,
                ))
            _, rows = evaluate_stage(output, 'evaluation', evaluation, evaluation_contexts,
                                     dataset.load_reference_programs(), output / '.native.lock',
                                     workers=config.get('evaluation_workers', 1))
            summary = Reporter.result_counts(rows)
            evaluation.write_metadata('modular_summary.json', summary)
            prior_detected, cf_detected = set(), set()
            for row in rows:
                for arm, values in row.get('arms', {}).items():
                    found = {(row['task_id'], str(pid)) for pid in values['detected_put_ids']}
                    (cf_detected if arm == REPAIRED_OBLIGATION_ARM_NAME else prior_detected).update(found)
            save(output / 'result_digest.json', {
                'summary': summary, 'union_detected': len(prior_detected | cf_detected),
                'additional_over_prior': len(cf_detected - prior_detected),
                'prior_only': len(prior_detected - cf_detected),
                'skips': [{'task_id': r['task_id'], 'reason': r['skip']} for r in rows if r.get('skip')],
                'tester_calls': call_usage(output / 'control_flow'),
            })
            progress(output, 'complete', 'evaluation', tasks_done=len(tasks))
        except BaseException as error:
            previous = read(output / 'status.json')
            progress(output, 'interrupted', previous['phase'], step=previous.get('step'),
                     tasks_done=previous.get('tasks_done', 0), error_type=type(error).__name__)
            raise
        finally:
            write_report(output, config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--deduplicate-puts', action='store_true', help='Keep one PUT per AST within each task')
    parser.add_argument('--prior-arms', nargs='*', default=[],
                        choices=('ep_bva_vf3_hybrid', 'decision_table_vf3_hybrid'))
    parser.add_argument('--generation-workers', type=int)
    parser.add_argument('--evaluation-workers', type=int)
    args = parser.parse_args()
    if args.prepare:
        if args.source is None:
            parser.error('--prepare requires --source')
        prepare(args.source, args.output, args.prior_arms,
                deduplicate_puts=args.deduplicate_puts,
                generation_workers=args.generation_workers,
                evaluation_workers=args.evaluation_workers)
    else:
        run(args.output.resolve())


if __name__ == '__main__':
    main()
