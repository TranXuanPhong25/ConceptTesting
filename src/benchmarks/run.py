"""Prepare/preview by default. Live work is launched only by an explicit Run."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import signal

from src.runtime.artifacts import save
from src.modular.artifacts import ArtifactStore
from src.modular.calls import RecordedModelCalls
from src.models.environment import load_model_environment, private_endpoint
from src.modular.control_flow.tool_inputs import default_tool_runs_dir
from src.runtime.snapshot import copy_runtime, enter_frozen_runtime
from .pipeline import load_candidates, preview, run_benchmark, tasks_for

ROOT = Path(__file__).resolve().parents[2]


def prepare(values, directory):
    description = preview(values)
    config = description['config']
    directory = Path(directory).resolve()
    if directory.exists():
        raise ValueError('Use a new artifact directory')
    tasks = tasks_for(config)
    cohort = load_candidates(config['candidate_path'], tasks) if config['candidate_path'] else {}
    directory.mkdir(parents=True)
    runtime = directory / 'runtime'
    copy_runtime(ROOT, runtime, read_only=True)
    save(directory / 'config_snapshot.json', config)
    save(directory / 'preview.json', description)
    save(directory / 'tasks_snapshot.json', tasks)
    save(directory / 'cohort.json', cohort)
    plan = {'runtime': str(runtime), 'workspace': str(ROOT), 'dataset': config['dataset']}
    if 'control_flow_4tool' in config['arms']:
        resolved_tools = (
            (ROOT / config['tool_runs_dir']).resolve()
            if config.get('tool_runs_dir')
            else default_tool_runs_dir('MBPP/0', workspace=ROOT)
        )
        plan['tool_runs_dir'] = str(resolved_tools)
    save(directory / 'launch_plan.json', plan)
    save(
        directory / 'status.json',
        {'state': 'prepared', 'new_model_calls': 0, 'cohort_status': description['cohort_status']},
    )
    return description


def execute(directory, *, replay=False):
    directory = Path(directory).resolve()
    config = json.loads((directory / 'config_snapshot.json').read_text())
    plan = json.loads((directory / 'launch_plan.json').read_text())
    if not Path(__file__).resolve().is_relative_to(Path(plan['runtime'])):
        raise RuntimeError('Worker must use the frozen runtime from launch_plan.json')
    tasks = json.loads((directory / 'tasks_snapshot.json').read_text())
    cohort = json.loads((directory / 'cohort.json').read_text())
    if not cohort:
        raise ValueError('No PUT cohort supplied. Import saved complete source before Run; no automatic writer calls.')
    store = ArtifactStore(directory, read_only=replay)
    if replay:
        return store.read('result_digest.json')
    with (directory / '.worker.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (directory / 'worker_started.json').open('x') as marker:
            json.dump({'pid': os.getpid(), 'automatic_restart': False}, marker)

        def interrupt(*unused):
            raise InterruptedError('User/orchestrator interrupted the worker')

        signal.signal(signal.SIGTERM, interrupt)
        save(directory / 'status.json', {'state': 'running', 'phase': 'generation', 'pid': os.getpid()})
        try:
            if plan.get('workspace'):
                os.environ.setdefault('CONCEPTTESTER_WORKSPACE', plan['workspace'])
            if config['backend'] == 'qwen':
                os.environ['FINAL_ENDPOINT_ENV_FILE'] = str(private_endpoint(directory, config['model_name']))
            elif config['backend'] == 'openrouter':
                load_model_environment(plan['workspace'], config['backend'])
            from src.models import create_model

            model = create_model(
                backend=config['backend'],
                model_name=config['model_name'],
                context=config['context_tokens'],
            )
            calls = RecordedModelCalls(model, store)
            native_lock = Path(plan['workspace']) / 'src/results/runs/.boundary_native.lock'
            native_lock.parent.mkdir(parents=True, exist_ok=True)
            result = run_benchmark(
                tasks,
                cohort,
                store,
                config,
                calls=calls,
                native_lock=native_lock,
                default_tool_runs_dir=plan.get('tool_runs_dir'),
            )
            save(
                directory / 'status.json',
                {
                    'state': 'complete',
                    'pid': os.getpid(),
                    'read_only_replay_matches': None,
                    'source_hashes_verified': None,
                },
            )
            return result
        except BaseException as error:
            save(
                directory / 'status.json',
                {
                    'state': 'interrupted' if isinstance(error, (InterruptedError, KeyboardInterrupt)) else 'failed',
                    'pid': os.getpid(),
                    'error_type': type(error).__name__,
                    'results': 'pending; see saved task receipts',
                },
            )
            raise


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--artifacts', type=Path)
    parser.add_argument('--action', choices=('preview', 'prepare', 'run', 'replay'), default='preview')
    args = parser.parse_args(arguments)
    if args.action in ('run', 'replay'):
        if args.artifacts is None:
            parser.error('--artifacts is required')
        directory = args.artifacts.resolve()
        plan = json.loads((directory / 'launch_plan.json').read_text())
        enter_frozen_runtime(__file__, plan['runtime'], 'benchmarks.run',
                             ['--action', args.action, '--artifacts', str(directory)])
        result = execute(args.artifacts, replay=args.action == 'replay')
    else:
        values = json.loads(args.config.read_text()) if args.config else {}
        if args.action == 'prepare':
            if args.artifacts is None:
                parser.error('--artifacts is required for prepare')
            result = prepare(values, args.artifacts)
        else:
            result = preview(values)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
