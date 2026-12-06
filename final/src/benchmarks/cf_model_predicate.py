"""Compare CF predicate measurement using one model's frozen Full prior and proposals."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import os
from pathlib import Path
import shutil
import sys
import time

from final.src.benchmarks.cf_predicate_ablation import PairedCalls, unmeasured_scenario
from final.src.benchmarks.datasets import DatasetLoader
from final.src.benchmarks.normal_ablation import read
from final.src.models import create_model
from final.src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME as CF
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.cohort import call_usage
from final.src.modular.context import PipelineSettings, TaskContext
from final.src.modular.generators import MethodInputGenerator
from final.src.modular.pipeline import generate_task_inputs
from final.src.modular.put_evaluation import evaluate_puts
from final.src.modular.reference_oracle import run_reference_oracle
from final.src.modular.spec_obligation import RepairedControlFlowObligationArm
from final.src.modular.spec_obligation.evidence import Evidence
from final.src.orchestration.worker import load_model_environment
from final.src.runtime.artifacts import save
from final.src.runtime.contracts import bound_call_key


def pin_no_sampling(runtime):
    path = Path(runtime) / 'final/src/modular/spec_obligation/arm.py'
    source = path.read_text()
    old = '        for obligation in selected_obligations:\n'
    assert source.count(old) == 1
    source = source.replace(old, '        for obligation in ():  # Sampling off in both predicate variants.\n')
    compile(source, str(path), 'exec')
    path.write_text(source)


def project_saved_result(context, source):
    """Reuse saved oracle and confirmed PUT witnesses only for a subset of saved inputs."""
    path = f'{context.task_directory}/'
    original = source.read(path + 'inputs.json')
    if context.inputs.get('skip'):
        return {'task_id': context.task['task_id'], 'skip': context.inputs['skip']}
    key = lambda row: bound_call_key(context.call_builder.bind_call(row))
    before = {key(row) for row in original['arms'][CF]['inputs']}
    selected = {key(row) for row in context.inputs['arms'][CF]['inputs']}
    if not selected.issubset(before):
        return None
    oracle = source.read(path + 'oracle_valid.json')
    indices = {index for index in oracle['arm_indices'][CF] if key(oracle['tests'][index]) in selected}
    result = source.read(path + 'result.json')
    detected = [pid for pid, row in result['outcomes'].items() if indices.intersection(row['failing'])]
    return {'task_id': context.task['task_id'], 'base_pass': result['base_pass'],
            'arms': {CF: {'detected_put_ids': detected, 'valid_inputs': len(indices)}},
            'evaluation_reused': True, 'source': str(source.directory),
            'source_oracle_indices': sorted(indices)}


def run(output, config):
    os.environ['CONCEPTTESTER_WORKSPACE'] = config['workspace']
    os.environ['OPENROUTER_REASONING_EFFORT'] = config['reasoning_effort']
    os.environ['OPENROUTER_HTTP_TIMEOUT'] = str(config['http_timeout_seconds'])
    load_model_environment(config['workspace'], 'openrouter')
    model = create_model(backend='openrouter', model_name=config['model_name'], context=config['context_tokens'])
    save(output / 'endpoint_readiness.json', model.check_endpoint())
    dataset = DatasetLoader(config['dataset'])
    tasks, metadata = dataset.load_pipeline_inputs()
    cohort = {row['task_id']: row for row in read(Path(config['runtime']) / 'cohort.json')['tasks']}
    assert len(tasks) == len(cohort) == config['task_count']
    settings = PipelineSettings(input_budget=config['inputs_per_task'], input_tokens=config['completion_tokens'],
        context_tokens=config['context_tokens'], input_temperature=config['temperature'],
        input_seed=config['seed'], reference_seed=config['reference_seed'],
        timeout_seconds=config['timeout_seconds'], scorer=config['scorer'])
    source = ArtifactStore(Path(config['paired_source']), read_only=True)
    original_scenario = Evidence.scenario
    stores = {variant: ArtifactStore(output / variant) for variant in ('predicate_on', 'predicate_off')}

    def progress(variant, phase, done=0, **extra):
        save(output / 'status.json', {'state': 'running', 'variant': variant, 'phase': phase,
            'tasks_done': done, 'total_tasks': len(tasks), 'pid': os.getpid(), 'updated_utc': time.time(), **extra})

    def context_for(task, store, calls=None):
        context = TaskContext(task, metadata[task['task_id']], store, settings,
                              calls=calls, cohort_task=cohort[task['task_id']])
        path = context.task_directory + '/'
        original = source.read(path + 'inputs.json')
        context.packet = ({'task_id': task['task_id'], 'skip': original['skip']} if original.get('skip')
                          else source.read(path + 'packet.json'))
        if not original.get('skip'):
            prior = source.read(path + 'vf3_prior_inputs.json')
            context.extensions['prior_stage_inputs'] = prior['inputs']
            store.write(path + 'vf3_prior_inputs.json', prior)
        return context

    try:
        for variant, store in stores.items():
            Evidence.scenario = original_scenario if variant == 'predicate_on' else unmeasured_scenario
            def generate(task):
                context = context_for(task, store, PairedCalls(model, store))
                for name in ('prior', 'traces'):
                    old = source.directory / context.task_directory / CF / name
                    new = store.directory / context.task_directory / CF / name
                    if old.exists() and not new.exists():
                        shutil.copytree(old, new)
                store.write(context.task_directory + '/packet.json', context.packet)
                return generate_task_inputs(context, MethodInputGenerator((RepairedControlFlowObligationArm(),),
                                                                          prepare_packet=False))
            progress(variant, 'generation')
            errors = []
            with ThreadPoolExecutor(max_workers=config['generation_workers']) as pool:
                futures = {pool.submit(generate, task): task['task_id'] for task in tasks}
                for done, future in enumerate(as_completed(futures), 1):
                    try:
                        future.result()
                    except Exception as error:
                        errors.append({'task_id': futures[future], 'error_type': type(error).__name__,
                                       'message': str(error)[:500]})
                        save(output / variant / 'generation_errors.json', errors)
                    progress(variant, 'generation', done, errors=errors)
            if errors:
                raise RuntimeError(f'{variant}: {len(errors)} task generation lỗi; giữ checkpoint.')
    finally:
        Evidence.scenario = original_scenario

    results = {}
    references = dataset.load_reference_programs()
    vf3_source = ArtifactStore(Path(config['source']) / 'vf3', read_only=True)
    vf3 = {(row['task_id'], str(pid)) for task in tasks
           for row in [vf3_source.read(f"tasks/{task['task_id'].split('/')[-1]}/result.json")]
           for arm in row.get('arms', {}).values() for pid in arm.get('detected_put_ids', [])}
    for variant, store in stores.items():
        progress(variant, 'waiting_native_lock')
        with Path(config['native_lock']).open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            detected, valid, reused_tasks, skips = set(), 0, 0, {}
            for done, task in enumerate(tasks, 1):
                context = context_for(task, store)
                generate_task_inputs(context, None)
                path = context.task_directory + '/result.json'
                if store.exists(path):
                    result = store.read(path)
                else:
                    result = project_saved_result(context, source)
                    if result is None:
                        run_reference_oracle(context, reference_programs=references)
                        result = evaluate_puts(context)
                    else:
                        store.write(path, result)
                if result.get('skip'):
                    skips[result['skip']] = skips.get(result['skip'], 0) + 1
                else:
                    row = result['arms'][CF]
                    detected.update((task['task_id'], str(pid)) for pid in row['detected_put_ids'])
                    valid += row['valid_inputs']
                    reused_tasks += bool(result.get('evaluation_reused'))
                progress(variant, 'evaluation', done)
            receipts = [read(path) for path in store.directory.glob('tasks/*/reuse/*.json')]
            results[variant] = {'detected_puts': sorted(detected), 'valid_inputs': valid,
                'additional_to_vf3': sorted(detected - vf3), 'vf3_cf_union': len(vf3 | detected),
                'evaluation_reused_tasks': reused_tasks, 'usage': call_usage(store.directory), 'skips': skips,
                'reused_responses': sum(row['reused'] for row in receipts),
                'new_responses': sum(not row['reused'] for row in receipts)}
            save(output / 'partial_results.json', results)
    on, off = (set(map(tuple, results[name]['detected_puts'])) for name in stores)
    verified = 0
    for task in tasks:
        relative = f"tasks/{task['task_id'].split('/')[-1]}/vf3_prior_inputs.json"
        if stores['predicate_on'].exists(relative):
            assert stores['predicate_on'].read(relative) == stores['predicate_off'].read(relative) == source.read(relative)
            verified += 1
    assert verified == config['eligible_task_count']
    save(output / 'result_digest.json', {'variants': results, 'vf3_detected': len(vf3),
        'comparison': {'gain': len(off - on), 'loss': len(on - off), 'net': len(off) - len(on),
                       'gain_puts': sorted(off - on), 'loss_puts': sorted(on - off),
                       'prior_tasks_verified': verified}})
    progress('both', 'complete', len(tasks))
    status = read(output / 'status.json')
    save(output / 'status.json', {**status, 'state': 'complete'})


if __name__ == '__main__':
    output = Path(sys.argv[1])
    with (output / '.worker.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            run(output, read(output / 'config_snapshot.json'))
        except BaseException as error:
            status = read(output / 'status.json')
            save(output / 'status.json', {**status, 'state': 'failed', 'error_type': type(error).__name__})
            raise
