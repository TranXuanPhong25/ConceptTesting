"""Rescore saved Pynguin captures with the ConceptTesting oracle and PUT scorer."""
import ast
from collections import Counter
import fcntl
import json
from pathlib import Path
import sys
import time

from final.src.benchmarks.datasets import DatasetLoader
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.call_builder import CallBuilder, entry_function, input_signature, input_identity
from final.src.modular.context import PipelineSettings, TaskContext
from final.src.modular.input_contract import validate_input_literal, validate_generated_inputs
from final.src.modular.put_evaluation import evaluate_puts
from final.src.modular.reference_oracle import run_reference_oracle
from final.src.runtime.artifacts import save


def read(path):
    return json.loads(Path(path).read_text())


def capture_reader(source, metadata):
    """Reuse the reviewed extraction normalization; do not import generation/model bridge code."""
    path = source / 'replay.py'
    tree = ast.parse(path.read_text())
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'gather')
    def summary_path(row, program, tool):
        return source / 'tasks' / row['task_id'].split('/')[-1] / str(program['id']) / tool / 'receipt.json'
    namespace = dict(ast=ast, Counter=Counter, TOOLS=('pynguin',), CallBuilder=CallBuilder,
                     input_signature=input_signature, entry_function=entry_function, input_identity=input_identity,
                     validate_input_literal=validate_input_literal, metadata=metadata,
                     read=read, summary_path=summary_path)
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace['gather']


def run(output, config):
    source = Path(config['source'])
    dataset = DatasetLoader('he-py')
    tasks, metadata = dataset.load_pipeline_inputs()
    cohort = {row['task_id']: row for row in read(output / 'cohort.json')['tasks']}
    assert len(tasks) == len(cohort) == 164
    assert sum(row['base_pass'] for row in cohort.values()) == 1345
    gather = capture_reader(source, metadata)
    settings = PipelineSettings(timeout_seconds=8, reference_seed=271828, scorer='confirm_first_failures')
    store = ArtifactStore(output / 'pynguin')
    contexts, capture_stats = [], Counter()
    def progress(phase, done=0):
        save(output / 'status.json', {'state': 'running', 'phase': phase, 'tasks_done': done, 'total_tasks': 164,
                                      'pid': __import__('os').getpid(), 'updated_utc': time.time()})
    progress('preparing_saved_inputs')
    for task in tasks:
        row = cohort[task['task_id']]
        context = TaskContext(task, metadata[task['task_id']], store, settings, cohort_task=row)
        path = f'{context.task_directory}/inputs.json'
        if not store.exists(path):
            candidates, stats = gather(row, task)
            store.write(f'{context.task_directory}/captured_candidates.json', candidates)
            store.write(f'{context.task_directory}/capture_stats.json', dict(stats['pynguin']))
            if not row['base_pass']:
                inputs = {'task_id': task['task_id'], 'skip': 'no_base_pass'}
            else:
                inputs = {'task_id': task['task_id'], 'arms': {'pynguin': {
                    'inputs': [{key: candidate[key] for key in ('args', 'kwargs')} for candidate in candidates],
                    'status': 'saved_pynguin_captures',
                }}}
            validate_generated_inputs(inputs, task_id=task['task_id'])
            store.write(path, inputs)
        context.inputs = store.read(path)
        capture_stats.update(store.read(f'{context.task_directory}/capture_stats.json'))
        contexts.append(context)
    stats_path = output / 'capture_stats.json'
    save(stats_path, dict(capture_stats))
    progress('waiting_native_lock')
    found, tested, valid, skipped, empty = set(), 0, 0, Counter(), []
    with Path(config['native_lock']).open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        references = dataset.load_reference_programs()
        for done, context in enumerate(contexts, 1):
            path = f'{context.task_directory}/result.json'
            if store.exists(path):
                result = store.read(path)
            else:
                run_reference_oracle(context, reference_programs=references)
                result = evaluate_puts(context)
            if result.get('skip'):
                skipped[result['skip']] += 1
            else:
                arm = result['arms']['pynguin']
                valid += arm['valid_inputs']
                if arm['valid_inputs']:
                    tested += result['base_pass']
                else:
                    empty.append(result['task_id'])
                found.update((result['task_id'], str(put)) for put in arm['detected_put_ids'])
            progress('evaluation', done)
    comparison_source = Path(config['concepttesting_source'])
    concept = set()
    for stage in ('vf3', 'control_flow'):
        for path in (comparison_source / stage / 'tasks').glob('*/result.json'):
            row = read(path)
            for arm in row.get('arms', {}).values():
                concept.update((row['task_id'], str(put)) for put in arm['detected_put_ids'])
    save(output / 'result_digest.json', {
        'eligible_base_pass_puts': 1345, 'tested_base_pass_puts': tested,
        'detected_puts': sorted(found), 'detected': len(found), 'valid_novel_inputs': valid,
        'tasks_without_novel_inputs': empty, 'skips': dict(skipped), 'new_model_calls': 0, 'new_model_tokens': 0,
        'concepttesting_detected': len(concept), 'shared_with_concepttesting': len(found & concept),
        'pynguin_only': sorted(found - concept), 'concepttesting_only': sorted(concept - found),
        'union_with_concepttesting': len(found | concept),
    })
    progress('complete', 164)
    save(output / 'status.json', {**read(output / 'status.json'), 'state': 'complete'})


if __name__ == '__main__':
    output = Path(sys.argv[1]).resolve()
    with (output / '.worker.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            run(output, read(output / 'config_snapshot.json'))
        except BaseException as error:
            status = read(output / 'status.json') if (output / 'status.json').exists() else {}
            save(output / 'status.json', {**status, 'state': 'failed', 'error_type': type(error).__name__})
            raise
