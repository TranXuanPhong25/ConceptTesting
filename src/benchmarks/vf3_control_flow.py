"""Generate VF3 inputs, hand them to ControlFlow Obligation, then score both stages."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import time

from src.models import OPENROUTER_DEFAULT_MODEL, create_model
from src.models.environment import load_model_environment, private_endpoint
from src.models.model import TransportError
from src.modular import selected_arms
from src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME, VF3_HYBRID_ARM_NAMES, generation_call_cap
from src.modular.artifacts import ArtifactStore
from src.modular.black_box import measure_task_catalogues
from src.modular.calls import RecordedModelCalls
from src.modular.cohort import call_usage
from src.modular.context import PipelineSettings, TaskContext
from src.modular.generators import MethodInputGenerator
from src.modular.input_contract import validate_input_literal
from src.modular.pipeline import generate_task_inputs
from src.modular.put_evaluation import evaluate_puts
from src.modular.reference_oracle import run_reference_oracle
from src.runtime.artifacts import read, save
from src.runtime.snapshot import copy_runtime, enter_frozen_runtime
from .datasets import DatasetLoader


ROOT = Path(__file__).resolve().parents[2]


def prepare(output, dataset, *, model_backend, model_name, source_cohort=None):
    source = (Path(source_cohort).resolve() if source_cohort is not None else
              ROOT / 'src/results/cohorts' / ('he_qwen.json' if dataset == 'he-py' else 'mbpp_qwen.json'))
    raw = source.read_bytes()
    cohort = json.loads(raw)['tasks']
    tasks = DatasetLoader(dataset).load_tasks()
    if len(cohort) != len(tasks) or {row['task_id'] for row in cohort} != {row['task_id'] for row in tasks}:
        raise ValueError(f'Cohort {dataset} must cover the full benchmark split')
    for row in cohort:
        programs = row['programs']
        passed = sum(p['base']['status'] == 'pass' for p in programs)
        if len({str(p['id']) for p in programs}) != row['generated'] or passed != row['base_pass']:
            raise ValueError(f'Invalid PUT IDs or base verdicts for {row["task_id"]}')
    eligible = sum(row['base_pass'] > 0 for row in cohort)
    stages = {'vf3': VF3_HYBRID_ARM_NAMES, 'control_flow': (REPAIRED_OBLIGATION_ARM_NAME,)}
    config = {
        'dataset': dataset, 'source_cohort': str(source),
        'output_directory': str(output), 'task_count': len(tasks), 'eligible_task_count': eligible,
        'source_put_count': sum(row['generated'] for row in cohort),
        'base_pass_put_count': sum(row['base_pass'] for row in cohort),
        'stages': stages, 'control_flow_input_source': 'inputs.json',
        'model_name': model_name, 'model_backend': model_backend, 'generation_workers': 4,
        'inputs_per_task': 20, 'completion_tokens': 4096, 'context_tokens': 12288,
        'temperature': .7, 'seed': 314159, 'reference_seed': 271828, 'timeout_seconds': 8,
        'scorer': 'confirm_first_failures',
        'logical_call_cap_by_stage': {stage: eligible * sum(map(generation_call_cap, names))
                                      for stage, names in stages.items()},
    }
    output.mkdir(parents=True)
    save(output / 'config_snapshot.json', config)
    runtime = output / 'runtime'
    copy_runtime(ROOT, runtime, read_only=True)
    (runtime / 'cohort.json').write_bytes(raw)
    (runtime / 'cohort.json').chmod(0o444)
    plan = {'runtime': str(runtime), 'workspace': str(ROOT),
            'native_lock': str(ROOT / 'src/results/runs/.boundary_native.lock'),
            'endpoint_env_file': None}
    save(output / 'launch_plan.json', plan)
    save(output / 'status.json', {'state': 'prepared', 'phase': 'vf3'})
    return config, plan


def report(output, config):
    status = read(output / 'status.json')
    result_file = output / 'result_digest.json'
    result = read(result_file) if result_file.exists() else None
    state = status.get('state', 'pending')
    if state == 'complete' and result:
        total_puts = result['evaluable_puts']
        additional = len(result['control_flow_additional_puts'])
        lines = [f'Hợp pipeline phát hiện sai khác được xác nhận ở **{result["full_union"]}/{total_puts} PUT**. '
                 f'VF3 riêng phát hiện {result["vf3_union"]}/{total_puts} PUT, ControlFlow bổ sung {additional} PUT.', '',
                 '| Arm | Input qua oracle | PUT phát hiện / PUT được chấm |', '|---|---:|---:|']
        for arm, values in result['arms'].items():
            lines.append(f"| {arm} | {values['valid_inputs']} | {values['detected']}/{values['evaluated_base_pass']} |")
        for stage, skipped in result['skips'].items():
            from collections import Counter
            lines.append(f"Task skip ở {stage} theo lý do: {dict(Counter(row['reason'] for row in skipped))}.")
    else:
        lines = [f'Worker `{state}` ở giai đoạn `{status.get("phase", "pending")}` '
                 f'và bước `{status.get("step", "pending")}`. '
                 f'Đã xử lý {status.get("tasks_done", 0)}/{config["task_count"]} task ở bước này. '
                 'Kết quả tổng hợp PUT pending.']
        if status.get('error_type'):
            failure = ' '.join(str(status[key]) for key in ('operation', 'error_type', 'http_status') if status.get(key))
            lines.append(f"Lý do `{failure}`. Chi tiết trong worker log.")
    caps = config['logical_call_cap_by_stage']
    lines.extend(['',
        f"Cohort có {config['task_count']} task và {config['source_put_count']} PUT nguồn. "
        f"Có {config['eligible_task_count']} task đủ điều kiện và {config['base_pass_put_count']} PUT qua base test.",
        f"Model `{config['model_name']}` qua `{config.get('provider', config.get('model_backend', 'qwen'))}`. "
        f"Budget prompt {config['context_tokens'] - config['completion_tokens'] - 128} token/call.",
        f"Budget mỗi task là 20 input/lượt/arm, {config['completion_tokens']} completion và "
        f"{config['context_tokens']} context token/call. Trần VF3 {caps['vf3']} và ControlFlow {caps['control_flow']} "
        f"model call. Dùng {config['generation_workers']} generation worker và timeout chấm {config['timeout_seconds']} giây/input.",
        ('ControlFlow nhận call VF3 từ inputs.json và trace coverage trên PUT của cùng cohort trước khi chấm.'
         if config.get('control_flow_input_source') == 'inputs.json'
         else 'ControlFlow nhận call VF3 đã qua oracle và trace coverage trên PUT của cùng cohort.'),
        'Report đếm PUT có sai khác theo quy tắc xác nhận của benchmark.',
        'Oracle chạy reference một lượt và kiểm contract khi benchmark cung cấp. '
        'Scorer xác nhận lại các input làm PUT fail.',
        '',
    ])
    for stage in config['stages']:
        usage = call_usage(output / stage)
        tokens = usage['known_usage']
        lines.append(f"{stage} có {usage['calls']} bản ghi call, {usage['received']} response, {usage['unknown']} call còn chưa có response. "
                     f"Đã ghi {tokens['prompt_tokens']} prompt, {tokens['completion_tokens']} completion và {tokens['total_tokens']} token tổng.")
    lines.extend(['', f"Nguồn cohort `{config['source_cohort']}`", f"Kết quả `{output}`"])
    return '\n'.join(lines)


def progress(output, state, stage, **fields):
    save(output / 'status.json', {
        'state': state, 'phase': stage, 'pid': os.getpid(), 'updated_utc': time.time(), **fields,
    })


def make_tasks(dataset):
    return DatasetLoader.load_pipeline_inputs(dataset)


def handoff(vf3, context):
    prefix = context.task_directory
    batch = vf3.read(f'{prefix}/inputs.json')
    calls = (row for arm in batch.get('arms', {}).values() for row in arm['inputs'])
    builder = context.call_builder
    prior = []
    for index, row in enumerate(calls):
        try:
            validate_input_literal(row)
            builder.validate_call(row)
        except (ValueError, TypeError, SyntaxError, RecursionError):
            continue
        prior.append({'args': row['args'], 'kwargs': row['kwargs'],
                      'input_id': f'vf3-{index}', 'source_stage': 'vf3_hybrid'})
    context.extensions['prior_stage_inputs'] = prior
    context.artifacts.write(f'{prefix}/vf3_prior_inputs.json', {'source': str(vf3.directory), 'inputs': prior})


def generate_stage(output, stage, tasks, metadata, cohort, config, settings, model, *, prior=None):
    path = output / stage
    store = ArtifactStore(path)
    arm_names = VF3_HYBRID_ARM_NAMES if prior is None else (REPAIRED_OBLIGATION_ARM_NAME,)
    generator = MethodInputGenerator(selected_arms(arm_names))
    calls = RecordedModelCalls(model, store)
    contexts = [TaskContext(task, metadata[task['task_id']], store, settings, calls=calls,
                            cohort_task=cohort[task['task_id']]) for task in tasks]

    def generate(context):
        if store.exists(f'{context.task_directory}/inputs.json'):
            generate_task_inputs(context, generator)
            return
        generator.prepare_context(context)
        if prior is not None and not (context.packet or {}).get('skip'):
            handoff(prior, context)
        generate_task_inputs(context, generator)

    progress(output, 'running', stage, step='generation', tasks_done=0, total_tasks=len(tasks))
    errors = []
    with ThreadPoolExecutor(max_workers=config['generation_workers']) as pool:
        futures = [pool.submit(generate, context) for context in contexts]
        for done, future in enumerate(as_completed(futures), 1):
            try:
                future.result()
            except Exception as error:
                errors.append(error)
            progress(output, 'running', stage, step='generation', tasks_done=done,
                     total_tasks=len(tasks), failed_tasks=len(errors))
    if errors:
        raise errors[0]
    return store, contexts


@contextmanager
def native_stage(output, stage, step, count, lock_path):
    progress(output, 'waiting_native_lock', stage, step=step, tasks_done=0, total_tasks=count)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        progress(output, 'running', stage, step=step, tasks_done=0, total_tasks=count)
        yield


def evaluate_stage(output, stage, store, contexts, references, lock_path, *, workers=1):
    results = []

    def evaluate(context):
        result_path = f'{context.task_directory}/result.json'
        if store.exists(result_path):
            return store.read(result_path)
        run_reference_oracle(context, reference_programs=references)
        if stage == 'vf3':
            measure_task_catalogues(context, VF3_HYBRID_ARM_NAMES)
        return evaluate_puts(context)

    with native_stage(output, stage, 'evaluation', len(contexts), lock_path):
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(evaluate, context) for context in contexts]
            errors = []
            for done, future in enumerate(as_completed(futures), 1):
                try:
                    results.append(future.result())
                except Exception as error:
                    errors.append(error)
                progress(output, 'running', stage, step='evaluation', tasks_done=done,
                         total_tasks=len(contexts), failed_tasks=len(errors))
        if errors:
            raise errors[0]
    return store, results


def summarize(config, stages):
    arms, all_detected, usage, skips = {}, {}, {}, {}
    for stage, (store, rows) in stages.items():
        usage[stage] = call_usage(store.directory)
        skips[stage] = [{'task_id': row['task_id'], 'reason': row['skip']} for row in rows if 'skip' in row]
        evaluated = sum(row.get('base_pass', 0) for row in rows)
        for name in config['stages'][stage]:
            detected = {(row['task_id'], str(pid)) for row in rows
                        for pid in row.get('arms', {}).get(name, {}).get('detected_put_ids', [])}
            all_detected[name] = detected
            arms[name] = {'valid_inputs': sum(row.get('arms', {}).get(name, {}).get('valid_inputs', 0) for row in rows),
                          'detected': len(detected), 'evaluated_base_pass': evaluated}
    vf3 = set().union(*(all_detected[name] for name in VF3_HYBRID_ARM_NAMES))
    control_flow = all_detected[REPAIRED_OBLIGATION_ARM_NAME]
    return {'arms': arms, 'vf3_union': len(vf3), 'full_union': len(vf3 | control_flow),
            'control_flow_additional_puts': sorted(control_flow - vf3),
            'evaluable_puts': config['base_pass_put_count'], 'tester_calls': usage, 'skips': skips}


def run(output, config, plan):
    backend = config.get('model_backend', 'qwen')
    if plan.get('endpoint_env_file'):
        os.environ['FINAL_ENDPOINT_ENV_FILE'] = plan['endpoint_env_file']
    os.environ['CONCEPTTESTER_WORKSPACE'] = plan['workspace']
    load_model_environment(plan['workspace'], backend)
    if backend == 'openrouter':
        if 'reasoning_effort' in config:
            os.environ['OPENROUTER_REASONING_EFFORT'] = config['reasoning_effort']
        if 'http_timeout_seconds' in config:
            os.environ['OPENROUTER_HTTP_TIMEOUT'] = str(config['http_timeout_seconds'])
    model = create_model(backend=backend, model_name=config['model_name'], context=config['context_tokens'])
    save(output / 'endpoint_readiness.json', model.check_endpoint())
    dataset = DatasetLoader(config['dataset'])
    tasks, metadata = make_tasks(dataset)
    cohort = {row['task_id']: row for row in read(Path(plan['runtime']) / 'cohort.json')['tasks']}
    settings = PipelineSettings(input_budget=config['inputs_per_task'], input_tokens=config['completion_tokens'],
        context_tokens=config['context_tokens'], input_temperature=config['temperature'],
        input_seed=config['seed'], reference_seed=config['reference_seed'],
        timeout_seconds=config['timeout_seconds'], scorer=config['scorer'])
    vf3_store, vf3_contexts = generate_stage(output, 'vf3', tasks, metadata, cohort, config, settings, model)
    cf_store, cf_contexts = generate_stage(
        output, 'control_flow', tasks, metadata, cohort, config, settings, model, prior=vf3_store,
    )
    refs = dataset.load_reference_programs()
    lock_path = Path(plan['native_lock'])
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    vf3 = evaluate_stage(output, 'vf3', vf3_store, vf3_contexts, refs, lock_path)
    cf = evaluate_stage(output, 'control_flow', cf_store, cf_contexts, refs, lock_path)
    save(output / 'result_digest.json', summarize(config, {'vf3': vf3, 'control_flow': cf}))


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='Directory for the prepared run and its checkpoints')
    parser.add_argument('--prepare', action='store_true', help='Write configuration and snapshot only')
    parser.add_argument('--dataset', choices=('he-py', 'mbpp-py'))
    parser.add_argument('--cohort', type=Path, help='Override the default dataset cohort for preparation')
    parser.add_argument('--model-backend', choices=('qwen', 'openrouter'))
    parser.add_argument('--model-name')
    args = parser.parse_args(arguments)
    output = args.output.resolve()
    if args.prepare:
        if not args.dataset:
            parser.error('--dataset is required with --prepare')
        backend = args.model_backend or 'qwen'
        model = args.model_name or (OPENROUTER_DEFAULT_MODEL if backend == 'openrouter' else 'qwen3.5-27b-awq')
        config, _ = prepare(output, args.dataset, source_cohort=args.cohort, model_backend=backend, model_name=model)
        print(json.dumps(config, ensure_ascii=False))
        return
    if args.dataset or args.cohort or args.model_backend or args.model_name:
        parser.error('Set dataset, cohort and model options when preparing the run')
    required = ('config_snapshot.json', 'launch_plan.json')
    missing = [name for name in required if not (output / name).is_file()]
    if missing:
        parser.error(f'Run chưa được chuẩn bị tại {output}; thiếu {", ".join(missing)}. '
                     'Với lệnh README, chạy python -m src.scripts.readme prepare_pipeline '
                     'trước run_pipeline, dùng cùng PIPELINE_OUTPUT.')
    config, plan = (read(output / name) for name in required)
    enter_frozen_runtime(__file__, plan['runtime'], 'benchmarks.vf3_control_flow', [str(output)])
    with (output / '.worker.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if read(output / 'status.json').get('state') == 'complete':
            return
        progress(output, 'preflight', 'vf3')
        try:
            if config.get('model_backend', 'qwen') == 'qwen' and not plan.get('endpoint_env_file'):
                plan['endpoint_env_file'] = str(private_endpoint(output, config['model_name']))
                save(output / 'launch_plan.json', plan)
            run(output, config, plan)
        except BaseException as error:
            status = read(output / 'status.json')
            details = error.details() if isinstance(error, TransportError) else {}
            save(output / 'status.json', {**status, 'state': 'failed', 'updated_utc': time.time(),
                                          'error_type': type(error).__name__, **details})
            raise
        else:
            progress(output, 'complete', 'control_flow')
        finally:
            (output / 'REPORT.md').write_text(report(output, config) + '\n')


if __name__ == '__main__':
    main()
