"""MBPP+ dataset adapter wired onto the shared modular BenchmarkPipeline."""
from __future__ import annotations

import ast
from contextlib import nullcontext
import fcntl
import json
import math
from pathlib import Path

from final.src.models import OPENROUTER_DEFAULT_MODEL
from final.src.modular import selected_arms
from final.src.modular.arm_names import (
    ANALYSIS_FAMILY_COUNTS,
    REPAIRED_OBLIGATION_ARM_NAME,
    VF3_HYBRID_ARM_NAMES,
    VF3_STRUCTURED_ARM_NAMES,
    generation_call_cap,
    retained_input_budget,
)
from final.src.modular.call_builder import CallBuilder
from final.src.modular.context import (
    DEFAULT_CONTEXT_TOKENS,
    DEFAULT_INPUT_TOKENS,
    PipelineSettings,
)
from final.src.modular.pipeline import BenchmarkPipeline
from final.src.runtime.artifacts import save
from .datasets import DatasetLoader


ARM_NAMES = (
    'plain',
    *VF3_HYBRID_ARM_NAMES,
    *ANALYSIS_FAMILY_COUNTS,
    REPAIRED_OBLIGATION_ARM_NAME,
)
DEFAULTS = {
    'dataset': 'mbpp',
    'candidate_path': '',
    'task_numbers': [],
    'arms': ['plain', *VF3_HYBRID_ARM_NAMES],
    'backend': 'qwen',
    'model_name': 'qwen3.5-27b-awq',
    'inputs_per_task': 20,
    'completion_tokens': DEFAULT_INPUT_TOKENS,
    'context_tokens': DEFAULT_CONTEXT_TOKENS,
    'temperature': .7,
    'seed': 314159,
    'reference_seed': 271828,
    'timeout_seconds': 8,
    'scorer': 'confirm_first_failures',
    'tool_runs_dir': '',
}


def normalize(values):
    if set(values) - DEFAULTS.keys():
        raise ValueError('Unknown adapter config field')
    config = {**DEFAULTS, **values}
    if config['dataset'] != 'mbpp':
        raise ValueError('Unknown adapter dataset')
    if config['backend'] not in ('qwen', 'vertex', 'openrouter'):
        raise ValueError('Unknown adapter model backend')
    if config['backend'] == 'openrouter' and 'model_name' not in values:
        config['model_name'] = OPENROUTER_DEFAULT_MODEL
    if not isinstance(config['model_name'], str) or not config['model_name'].strip() or len(config['model_name']) > 120:
        raise ValueError('Invalid model name')
    if not isinstance(config['candidate_path'], str):
        raise ValueError('candidate_path must be a file path string')
    if not isinstance(config['tool_runs_dir'], str):
        raise ValueError('tool_runs_dir must be a directory path string')
    arms = config['arms']
    if not isinstance(arms, list) or not arms or len(set(arms)) != len(arms) or set(arms) - set(ARM_NAMES):
        raise ValueError('Unknown or duplicate adapter arms')
    if any(arm in VF3_STRUCTURED_ARM_NAMES for arm in arms) and config['backend'] not in ('qwen', 'openrouter'):
        raise ValueError('VF3 measured/hybrid arms require qwen or openrouter backend (strict json_schema)')
    if config['tool_runs_dir'].strip() and 'control_flow_4tool' not in arms:
        raise ValueError('tool_runs_dir requires control_flow_4tool arm')
    if config['scorer'] not in ('confirm_first_failures', 'full_two_repeats'):
        raise ValueError('Unknown scorer')
    for field, low, high in (
        ('inputs_per_task', 1, 200),
        ('completion_tokens', 128, 32768),
        ('context_tokens', 512, 131072),
        ('seed', 0, 2147483483),
        ('reference_seed', 0, 2147483483),
    ):
        if type(config[field]) is not int or not low <= config[field] <= high:
            raise ValueError('Invalid ' + field)
    for field, low, high in (('temperature', 0, 2), ('timeout_seconds', .1, 60)):
        if type(config[field]) not in (int, float) or not math.isfinite(config[field]) or not low <= config[field] <= high:
            raise ValueError('Invalid ' + field)
    if config['completion_tokens'] + 128 >= config['context_tokens']:
        raise ValueError('Completion reserve leaves no prompt context')
    numbers = config['task_numbers']
    if not isinstance(numbers, list) or any(type(x) is not int for x in numbers) or len(set(numbers)) != len(numbers):
        raise ValueError('Task numbers must be distinct integers')
    return config


def adapter_task(row):
    task = dict(row)
    tree = ast.parse(task['canonical_solution'])
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == task['entry_point']
    )
    # Only interface metadata, never the reference implementation, is visible.
    stub = ast.FunctionDef(
        name=function.name,
        args=function.args,
        body=[ast.Pass()],
        decorator_list=[],
        returns=None,
    )
    declaration = ast.unparse(ast.fix_missing_locations(stub))
    CallBuilder.for_source(declaration, task['entry_point'])
    task.update(
        declaration=declaration,
        reference_source=task['canonical_solution'],
        example_test=task['test'],
    )
    return task


def _mbpp_prompt(task):
    declaration = task['declaration']
    # A task can pass through the loader before entering the pipeline.
    if task['prompt'].startswith(declaration.removesuffix('\n    pass') + '\n'):
        return task['prompt']
    tree = ast.parse(declaration)
    function = tree.body[0]
    function.body = [ast.Expr(value=ast.Constant(task['prompt']))]
    return ast.unparse(ast.fix_missing_locations(tree)) + '\n'


def tasks_for(config):
    rows = DatasetLoader('MBPP-py').load_tasks()
    available = {int(row['task_id'].split('/')[1]): row for row in rows}
    selected = config['task_numbers'] or sorted(available)
    if set(selected) - available.keys():
        raise ValueError('Selected task is absent from the dataset split')
    return [adapter_task(available[number]) for number in selected]


def load_candidates(path, tasks):
    known_ids = {task['task_id'] for task in tasks}
    result, seen = {}, set()
    for line in Path(path).read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not isinstance(row.get('task_id'), str):
            raise ValueError('Invalid candidate task_id')
        task_id = row['task_id']
        if task_id not in known_ids:
            # Allow a full dataset's frozen file with a requested task subset.
            continue
        identifier = row.get('id')
        if type(identifier) not in (int, str) or not str(identifier) or not str(identifier).replace('_', '').isalnum():
            raise ValueError('Invalid candidate id')
        identifier = str(identifier)
        if (task_id, identifier) in seen:
            raise ValueError('duplicate candidate id')
        seen.add((task_id, identifier))
        if not isinstance(row.get('code'), str) or not row['code'].strip() or len(row['code']) > 100000:
            raise ValueError('Invalid candidate source')
        if row.get('source_format', 'complete') != 'complete':
            raise ValueError('Candidates must contain complete source, including signature/class/imports')
        result.setdefault(task_id, []).append({'id': identifier, 'code': row['code']})
    if not result:
        raise ValueError('No candidates for the selected task set')
    return result


def preview(values):
    config = normalize(values)
    tasks = tasks_for(config)
    cohort = load_candidates(config['candidate_path'], tasks) if config['candidate_path'] else None
    logical_by_arm = {}
    max_input_slots_by_arm = {}
    for arm in config['arms']:
        cap = generation_call_cap(arm)
        logical_by_arm[arm] = cap if cap == 'pending' else cap * len(tasks)
        budget = retained_input_budget(arm, config['inputs_per_task'])
        max_input_slots_by_arm[arm] = budget if budget == 'pending' else budget * len(tasks)
    call_cap = 'pending' if 'pending' in logical_by_arm.values() else sum(logical_by_arm.values())
    return {
        'config': config,
        'requested_task_count': len(tasks),
        'task_ids': [task['task_id'] for task in tasks],
        'cohort_status': 'supplied' if cohort is not None else 'pending',
        'candidate_count': sum(map(len, cohort.values())) if cohort is not None else None,
        'base_pass_put_count': None,
        'logical_calls_by_arm': logical_by_arm,
        'logical_call_cap': call_cap,
        'transport_attempt_cap': 'pending' if call_cap == 'pending' else 3 * call_cap,
        'completion_token_cap': 'pending' if call_cap == 'pending' else call_cap * config['completion_tokens'],
        'max_input_slots_by_arm': max_input_slots_by_arm,
        'input_budget_unit': 'per task per arm',
        'coverage': 'pending',
        'verified_bugs': 'pending',
        'workload_calls': 0,
    }


def _file_lock(path: Path | None):
    if path is None:
        return nullcontext()

    class _Lock:
        def __enter__(self):
            path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = path.open('a+')
            fcntl.flock(self._handle, fcntl.LOCK_EX)
            return self._handle

        def __exit__(self, *unused):
            self._handle.close()

    return _Lock()


def materialize_cohort(
    tasks,
    candidates,
    store,
    config,
    *,
    native_lock=None,
    use_saved_base=False,
    base_runner=None,
):
    """Build a shared modular_cohort.json with traced base verdicts for MBPP+."""
    from .PUT_generation import run_base_tests

    if isinstance(candidates, dict) and 'tasks' in candidates:
        saved_by_id = {row['task_id']: row for row in candidates['tasks']}
    else:
        saved_by_id = None

    runner = base_runner or run_base_tests
    rows = []
    lock_scope = nullcontext() if use_saved_base else _file_lock(native_lock)
    with lock_scope:
        for task in tasks:
            task_id = task['task_id']
            number = task_id.split('/')[1]
            if saved_by_id is not None:
                source_row = saved_by_id.get(task_id, {'programs': [], 'base_input_keys': []})
                source_programs = source_row.get('programs', [])
                saved_keys = set(source_row.get('base_input_keys', []))
            else:
                source_programs = candidates.get(task_id, [])
                saved_keys = set()

            programs = []
            for program in source_programs:
                program_id = str(program['id'])
                if use_saved_base:
                    verdict = program['base']
                else:
                    verdict = store.load_or_compute(
                        f'tasks/{number}/base_verdicts/{program_id}.json',
                        lambda task=task, program=program: runner(
                            task,
                            program,
                            timeout=config['timeout_seconds'],
                            seed=config['seed'],
                        ),
                    )
                programs.append({**program, 'id': program_id, 'base': verdict})

            base_keys = sorted(
                saved_keys
                | {
                    key
                    for program in programs
                    if program['base']['status'] == 'pass'
                    for key in program['base'].get('input_keys', [])
                }
            )
            rows.append({
                'task_id': task_id,
                'programs': programs,
                'generated': len(programs),
                'base_pass': sum(program['base']['status'] == 'pass' for program in programs),
                'base_input_keys': base_keys,
            })

    cohort_path = store.path('modular_cohort.json')
    save(cohort_path, {'tasks': rows})
    return cohort_path


def run_benchmark(
    tasks,
    cohort,
    store,
    values,
    *,
    calls=None,
    native_lock=None,
    arm_factories=None,
    default_tool_runs_dir=None,
    use_saved_base=False,
    generation_workers=1,
    base_runner=None,
):
    """Run Plain, VF3 Hybrid and ControlFlow arms on MBPP+ via BenchmarkPipeline."""
    if store.read_only:
        if calls is not None:
            raise ValueError('Replay cannot accept live calls')
        return store.read('result_digest.json')

    config = normalize(values)
    cohort_path = materialize_cohort(
        tasks,
        cohort,
        store,
        config,
        native_lock=native_lock,
        use_saved_base=use_saved_base,
        base_runner=base_runner,
    )
    settings = PipelineSettings(
        input_budget=config['inputs_per_task'],
        input_tokens=config['completion_tokens'],
        context_tokens=config['context_tokens'],
        input_temperature=config['temperature'],
        input_seed=config['seed'],
        reference_seed=config['reference_seed'],
        timeout_seconds=config['timeout_seconds'],
        scorer=config['scorer'],
    )
    tool_dir = config.get('tool_runs_dir') or default_tool_runs_dir or None
    arms = tuple(
        arm_factories[name]()
        if arm_factories and name in arm_factories
        else selected_arms((name,), tool_runs_dir=tool_dir)[0]
        for name in config['arms']
    )
    pipeline = BenchmarkPipeline(
        cohort_path,
        store,
        arms=arms,
        settings=settings,
        calls=calls,
        dataset=DatasetLoader('mbpp-py'),
        native_lock=native_lock,
        generation_workers=generation_workers,
    )
    summary = pipeline.run(tasks)
    result = {
        **summary,
        'dataset': config['dataset'],
        'tasks': summary['scored_tasks'],
        'config': config,
    }
    store.write('result_digest.json', result)
    return result
