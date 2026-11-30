"""Generate VF3 inputs, hand them to ControlFlow Obligation, then score both stages."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sys
import time

from final.src.models import create_model
from final.src.models.model import TransportError
from final.src.modular import selected_arms
from final.src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME, VF3_HYBRID_ARM_NAMES
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.black_box import measure_task_catalogues
from final.src.modular.calls import RecordedModelCalls
from final.src.modular.cohort import call_usage
from final.src.modular.context import PipelineSettings, TaskContext
from final.src.modular.generators import MethodInputGenerator
from final.src.modular.input_contract import validate_input_literal
from final.src.modular.pipeline import generate_task_inputs
from final.src.modular.put_evaluation import evaluate_puts
from final.src.modular.reference_oracle import run_reference_oracle
from final.src.orchestration.worker import load_model_environment, read, save
from .datasets import DatasetLoader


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
    with ThreadPoolExecutor(max_workers=config['generation_workers']) as pool:
        futures = [pool.submit(generate, context) for context in contexts]
        for done, future in enumerate(as_completed(futures), 1):
            future.result()
            progress(output, 'running', stage, step='generation', tasks_done=done, total_tasks=len(tasks))
    return store, contexts


@contextmanager
def native_stage(output, stage, step, count, lock_path):
    progress(output, 'waiting_native_lock', stage, step=step, tasks_done=0, total_tasks=count)
    with lock_path.open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        progress(output, 'running', stage, step=step, tasks_done=0, total_tasks=count)
        yield


def evaluate_stage(output, stage, store, contexts, references, lock_path):
    results = []
    with native_stage(output, stage, 'evaluation', len(contexts), lock_path):
        for done, context in enumerate(contexts, 1):
            result_path = f'{context.task_directory}/result.json'
            if store.exists(result_path):
                result = store.read(result_path)
            else:
                run_reference_oracle(context, reference_programs=references)
                if stage == 'vf3':
                    measure_task_catalogues(context, VF3_HYBRID_ARM_NAMES)
                result = evaluate_puts(context)
            results.append(result)
            progress(output, 'running', stage, step='evaluation', tasks_done=done, total_tasks=len(contexts))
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
        os.environ['OPENROUTER_REASONING_EFFORT'] = config['reasoning_effort']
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
    vf3 = evaluate_stage(output, 'vf3', vf3_store, vf3_contexts, refs, lock_path)
    cf = evaluate_stage(output, 'control_flow', cf_store, cf_contexts, refs, lock_path)
    save(output / 'result_digest.json', summarize(config, {'vf3': vf3, 'control_flow': cf}))


def main():
    output = Path(sys.argv[1]).resolve()
    config, plan = (read(output / name) for name in ('config_snapshot.json', 'launch_plan.json'))
    with (output / '.worker.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        progress(output, 'preflight', 'vf3')
        try:
            run(output, config, plan)
        except BaseException as error:
            status = read(output / 'status.json')
            details = error.details() if isinstance(error, TransportError) else {}
            save(output / 'status.json', {**status, 'state': 'failed', 'updated_utc': time.time(),
                                          'error_type': type(error).__name__, **details})
            raise
        progress(output, 'complete', 'control_flow')


if __name__ == '__main__':
    main()
