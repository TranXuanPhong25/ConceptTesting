"""Prepare and run the saved-cohort MBPP+ Pynguin comparison in local Prefect."""
import argparse
import ast
import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'final/out'
BASELINE_ID = 'e048b188-0b00-4863-bfc8-eb2fdcde73d1'
BASELINE = OUT / f'adapters_{BASELINE_ID}'
GUIDED_SOURCE = OUT / 'gemini_pynguin_mechanism_retry3_20261116_143000'
BASE_SOURCE = OUT / 'gemini_mbppplus_cf_v1_20261117_160807/source_records.json'
TABLE = ROOT / 'final/review/results_tables_20261118/build_tables.py'


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def cohort():
    tasks = {row['task_id']: row for row in read(BASELINE / 'tasks_snapshot.json')}
    originals = {row['task_id']: row for row in read(BASE_SOURCE)['tasks']}
    saved = read(BASELINE / 'cohort.json')
    selected = []
    programs = {}
    for task_id, task in tasks.items():
        number = int(task_id.split('/')[1])
        result = read(BASELINE / f'tasks/{number}/result.json')
        if 'skip' in result:
            continue
        owners = {str(owner['id']): owner for owner in originals[task_id]['programs']}
        candidates = {owner['id']: owner['code'] for owner in saved[task_id]}
        assert result['task_id'] == task_id and result['base_pass'] == len(result['outcomes'])
        programs[task_id] = []
        for identifier in result['outcomes']:
            owner = owners[identifier]
            assert owner['code'] == candidates[identifier]
            receipt = read(BASELINE / f'tasks/{number}/base/{identifier}.json')
            assert receipt['status'] == 'ok' and receipt['tests'] == [{'status': 'ok'}]
            # Use base trace evidence only when the source run recorded a base pass.
            base = owner['base'] if owner['base']['status'] == 'pass' else {'status': 'pass'}
            programs[task_id].append({'id': identifier, 'code': owner['code'], 'base': base})
        programs[task_id].sort(key=lambda owner: hashlib.sha256(f'{number}:{owner["id"]}'.encode()).digest())
        selected.append(task)
    assert len(selected) == 255 and sum(map(len, programs.values())) == 2140
    assert all(0 < len(owners) <= 10 for owners in programs.values())
    return selected, programs


def prepare(directory):
    tasks, programs = cohort()
    directory.mkdir(parents=True, exist_ok=False)
    runtime = directory / 'runtime'
    shutil.copytree(GUIDED_SOURCE / 'runtime', runtime, copy_function=shutil.copyfile,
                    ignore=shutil.ignore_patterns('__pycache__', '.hypothesis'))
    frozen_source = runtime / 'final/src'
    for name in ('benchmarks/__init__.py', 'benchmarks/pipeline.py', 'benchmarks/language_runtime.py',
                 'benchmarks/python_worker.py', 'benchmarks/mbpp_pynguin.py',
                 'benchmarks/datasets.py', 'modular/call_builder.py',
                 'modular/pynguin/adapter.py', 'modular/cohort.py', 'modular/calls.py'):
        shutil.copyfile(ROOT / 'src' / name, frozen_source / name)
    shutil.copytree(ROOT / 'src/models', frozen_source / 'models', dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__'))
    # The overlaid dataset reader uses package-local data from this frozen run.
    (frozen_source / 'data').symlink_to('../data', target_is_directory=True)
    shutil.copyfile(BASELINE / 'runtime/final/data/humaneval.jsonl', runtime / 'final/data/humaneval.jsonl')
    shutil.copyfile(TABLE, directory / 'table_reader.py')
    shutil.copyfile(__file__, directory / 'launch_source.py')

    historical = (GUIDED_SOURCE / 'mechanism_trial.py').read_text()
    mechanism, arm = [ast.get_source_segment(historical, node) for node in ast.parse(historical).body if
                      isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'MECHANISM'
                      or isinstance(node, ast.ClassDef) and node.name == 'MechanismArm']
    mechanism = mechanism.replace('Only extracted contract-admitted calls are shown; absence is not infeasibility.',
                                  'The seed calls passed signature validation. Follow the natural-language specification.\n'
                                  'MBPP+ supplies no executable trusted domain contract. An absent seed may still be feasible.')
    (runtime / 'final/src/benchmarks/mbpp_mechanism_snapshot.py').write_text(
        'import hashlib\nfrom final.src.modular.arms.catalogue_refinement import EpBvaVF4Arm\n\n'
        + mechanism + '\n\n' + arm + '\n')

    # Only MBPP may retain signature-valid inputs when trusted domain measurement is unavailable.
    refinement = runtime / 'final/src/modular/arms/catalogue_refinement.py'
    source = refinement.read_text()
    anchor = "            retained=[];ledger=[];unknown=[]\n"
    assert source.count(anchor) == 1
    source = source.replace(anchor, "            signature_only = context.metadata.get('mbpp_signature_only') and domain['status']=='not_provided'\n" + anchor)
    anchor = "                    if receipt['status']=='valid':"
    assert source.count(anchor) == 1
    source = source.replace(anchor, "                    if signature_only:\n"
                            "                        receipt.update(status='not_measured',reason='no_trusted_mbpp_contract')\n"
                            "                    if receipt['status']=='valid' or signature_only:")
    source = source.replace("if any(row['status']!='valid' or row.get('reason')=='duplicate' for row in feedback['admission']):",
                            "if any(row['status'] not in ('valid','not_measured') or row.get('reason')=='duplicate' for row in feedback['admission']):")
    source = source.replace('from ..response_json import load_response_json',
                            'from ..spec_obligation.schema import read_response')
    source = source.replace('try:raw,_=load_response_json(response.text)',
                            'try:raw,repairs=read_response(response.text)')
    source = source.replace('except (ValueError,TypeError,RecursionError):raw={}',
                            'except (ValueError,TypeError,RecursionError):raw={};repairs=[]')
    source = source.replace('text=json.dumps(canonical)', 'text=repr(canonical)')
    source = source.replace("            structured_errors=[]", """            explicit_empty = raw.get('inputs') == [] and response.finish_reason == 'stop' and not repairs
            try:
                json.dumps(relations, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                raw.pop('relational_boundaries', None)
                relations = None
            structured_errors=[]""")
    source = source.replace("            return {**result,'inputs':retained,", """            return {**result,'explicit_empty':explicit_empty,'response_repairs':repairs,
                    'inputs':retained,""")
    refinement.write_text(source)
    feedback = runtime / 'final/src/modular/arms/catalogue_feedback.py'
    source = feedback.read_text()
    anchor = "        measured=measure_catalogue(batch,context.task,admitted,arm_name=self.name,"
    assert source.count(anchor) == 1
    source = source.replace(anchor, "        if context.metadata.get('mbpp_signature_only') and authority['status']=='not_provided':\n"
                            "            admitted = list(range(len(batch['inputs'])))\n"
                            "            for row in admission:\n"
                            "                row.update(status='not_measured',reason='no_trusted_mbpp_contract')\n" + anchor)
    feedback.write_text(source)

    save(directory / 'tasks_snapshot.json', tasks)
    save(directory / 'cohort.json', programs)
    settings = read(GUIDED_SOURCE / 'config_snapshot.json')
    for arm, label, maximum_calls, workers in [('pynguin', 'Pynguin thuần', 0, 8),
                                                ('pynguin_guided', 'Gemini guided từ Pynguin', 510, 4)]:
        target = directory / arm
        target.mkdir()
        config = {'dataset': 'MBPP+ v0.2.0', 'arm': arm, 'label': label,
                  'model': settings['model'] if maximum_calls else None,
                  'settings': {'input_temperature': .7, 'input_seed': 314159, **settings['settings']},
                  'pynguin': settings['pynguin'], 'workers': workers, 'requested_tasks': 255,
                  'requested_puts': 2140, 'logical_call_cap': maximum_calls, 'physical_attempt_cap': 3 * maximum_calls,
                  'configured_owner_searches': 2140 if not maximum_calls else 0,
                  'coverage_observations_per_task_cap': 64 if maximum_calls else 0,
                  'baseline_flow_run_id': BASELINE_ID, 'source_directory': str(BASELINE),
                  'output_directory': str(target), 'runtime': str(runtime), 'guided_source': str(GUIDED_SOURCE),
                  'seed_source': str(directory / 'pynguin') if maximum_calls else None,
                  'admission': 'MBPP signature + stable reference; trusted domain pending'}
        save(target / 'config_snapshot.json', config)
        save(target / 'status.json', {'state': 'prepared'})
        (target / 'REPORT.md').write_text(f'# MBPP+ · {label}\n\nKết quả đang pending trên scope 255 task và 2.140 PUT.\n')
    snapshot(directory, ('pynguin', 'pynguin_guided'))
    print(directory)


def snapshot(directory, arms):
    runtime = directory / 'runtime'
    files = [*runtime.rglob('*.py'), *runtime.rglob('*.json'), *runtime.rglob('*.jsonl'), directory / 'table_reader.py',
             directory / 'launch_source.py', directory / 'tasks_snapshot.json', directory / 'cohort.json',
             *(directory / arm / 'config_snapshot.json' for arm in arms)]
    save(directory / 'source_snapshot.json', {str(file.relative_to(directory)): hashlib.sha256(file.read_bytes()).hexdigest()
                                               for file in files})


def prepare_guided_resume(source, directory, *, evaluation_repair=False):
    arm = source / 'pynguin_guided'
    with (arm / '.worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if read(arm / 'status.json')['state'] not in ('failed', 'interrupted'):
            raise ValueError('Guided source must have stopped with incomplete evaluation')
        repairs = []
        if evaluation_repair:
            from src.modular.call_builder import CallBuilder
            tasks = {row['task_id']: row for row in read(source / 'tasks_snapshot.json')}
            for path in (arm / 'tasks').glob('*/result.json'):
                result = read(path)
                if result.get('skip') != 'evaluation_failed' or result.get('error_type') != 'ValueError':
                    continue
                if any(path.parent.glob('reference_*.json')) or any(path.parent.glob('evaluation/*.json')):
                    continue
                task = tasks[result['task_id']]
                builder = CallBuilder.for_source(task['declaration'], task['entry_point'])
                records = read(path.parent / 'inputs.json')['pynguin_guided']['inputs']
                rejected = 0
                for record in records:
                    try:
                        builder.validate_call(record['call'])
                    except (ValueError, TypeError, SyntaxError, RecursionError):
                        rejected += 1
                if 0 < rejected < len(records):
                    repairs.append(result['task_id'])
            if not repairs:
                raise ValueError('No failed tasks with invalid saved input and eligible calls')
        directory.mkdir(parents=True, exist_ok=False)
        runtime = directory / 'runtime'
        shutil.copytree(source / 'runtime', runtime, ignore=shutil.ignore_patterns('__pycache__', '.hypothesis'))
        shutil.copyfile(ROOT / 'src/modular/calls.py', runtime / 'final/src/modular/calls.py')
        shutil.copyfile(ROOT / 'src/benchmarks/mbpp_pynguin.py', runtime / 'final/src/benchmarks/mbpp_pynguin.py')
        for name in ('cohort.json', 'tasks_snapshot.json'):
            shutil.copyfile(source / name, directory / name)
        shutil.copyfile(TABLE, directory / 'table_reader.py')
        shutil.copyfile(__file__, directory / 'launch_source.py')
        target = directory / 'pynguin_guided'
        target.mkdir()
        tasks = target / 'tasks'
        shutil.copytree(arm / 'tasks', tasks, ignore=shutil.ignore_patterns('*.tmp'))
        imported = {'attempts': sum(1 for _ in tasks.glob('*/calls/*/attempt.json')),
                    'responses': sum(1 for _ in tasks.glob('*/calls/*/response.json'))}
        archived = {}
        for path in tasks.glob('*/result.json'):
            result = read(path)
            if result.get('task_id') in repairs:
                targets = [(path, 'before_admission_result.json'), (path.with_name('inputs.json'), 'previous_inputs.json')]
            elif not evaluation_repair and result.get('error', {}).get('retryable') is True:
                targets = [(path, 'previous_result.json')]
            else:
                continue
            for original, name in targets:
                destination = original.with_name(name)
                if destination.exists():
                    raise ValueError('Existing archived task receipt: ' + name)
                original.rename(destination)
                archived[original.relative_to(target)] = destination
        retained = {}
        for path in (arm / 'tasks').rglob('*.json'):
            relative = path.relative_to(arm)
            copy = archived.get(relative, target / relative)
            expected = hashlib.sha256(path.read_bytes()).hexdigest()
            if hashlib.sha256(copy.read_bytes()).hexdigest() != expected:
                raise ValueError('Imported receipt differs: ' + str(relative))
            retained[str(relative)] = expected
        config = {**read(arm / 'config_snapshot.json'), 'runtime': str(runtime), 'output_directory': str(target),
                  'resume_from': str(arm), 'resume_flow_run_id': read(arm / 'prefect_receipt.json')['flow_run_id'],
                  'imported_calls': imported}
        if evaluation_repair:
            config['evaluation_repair'] = repairs
        save(target / 'config_snapshot.json', config)
        save(target / 'import_receipt.json', {'source_directory': str(arm), 'source_flow_run_id': config['resume_flow_run_id'],
                                              'attempts_and_responses': imported, 'source_hashes': retained})
        save(target / 'status.json', {'state': 'prepared'})
        description = ('Chấm lại các task lỗi validator với input hợp lệ đã lưu. Model calls mới bằng 0.'
                       if evaluation_repair else 'Tiếp tục với checkpoint xử lý retry Vertex 429 theo cap gốc.')
        (target / 'REPORT.md').write_text('# MBPP+ · Gemini guided từ Pynguin\n\n' + description
                                         + ' Kết quả cập nhật pending.\n')
        snapshot(directory, ('pynguin_guided',))
        print(directory)


async def launch(directory, arms):
    from prefect import flow
    from prefect.artifacts import create_table_artifact
    from prefect.client.orchestration import get_client
    from prefect.client.schemas.actions import ArtifactCreate
    from prefect.context import get_run_context
    from uuid import UUID
    from src.orchestration.benchmark_adapters import attach_adapter_outputs
    from src.orchestration.flows import BENCHMARK_PYTHON, command, watch_worker

    @flow(name='MBPP+ · Pynguin', flow_run_name='{name}', retries=0, persist_result=False)
    async def run_arm(arm, name):
        target = directory / arm
        config = read(target / 'config_snapshot.json')
        run_id = str(get_run_context().flow_run.id)
        url = f'http://127.0.0.1:4200/runs/flow-run/{run_id}'
        with (target / 'prefect_receipt.json').open('x') as handle:
            json.dump({'flow_run_id': run_id, 'url': url, 'directory': str(target)}, handle)
        print(url, flush=True)
        job = None
        previous = None
        progress = target / 'progress.json'
        try:
            await attach_adapter_outputs(target)
            environment = {key: value for key, value in os.environ.items() if key in (
                'HOME', 'LANG', 'LC_ALL', 'TZ', 'TMPDIR', 'GOOGLE_APPLICATION_CREDENTIALS',
                'VERTEX_PROJECT', 'GOOGLE_CLOUD_PROJECT', 'VERTEX_LOCATION', 'LLM_THINKING_BUDGET')}
            environment.update(PATH=os.defpath, PYTHONPATH=config['runtime'], PYTHONDONTWRITEBYTECODE='1', LANGCHAIN_TRACING_V2='false')
            job = asyncio.create_task(watch_worker([BENCHMARK_PYTHON, '-P', '-B', '-m',
                                                  'final.src.benchmarks.mbpp_pynguin', target], target, environment))
            while not job.done():
                if progress.is_file():
                    current = read(progress)
                    if current != previous:
                        await create_table_artifact(key='adapter-progress', table=[current],
                                                    description='Số task và PUT đã evaluation trên MBPP+.')
                        previous = current
                await asyncio.wait([job], timeout=90)
            await job
            if progress.is_file() and (current := read(progress)) != previous:
                await create_table_artifact(key='adapter-progress', table=[current],
                                            description='Tiến độ cuối của task và PUT trên MBPP+.')
        except BaseException as error:
            if job and not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
            failure = target / 'failure.json'
            if not failure.exists() and (target / 'worker_stop.json').exists():
                failure = target / 'worker_stop.json'
            status = read(failure) if failure.exists() else {'phase': 'orchestration', 'error_type': type(error).__name__}
            save(target / 'status.json', {**status, 'state': 'failed'})
            if not (target / 'result_digest.json').exists():
                (target / 'REPORT.md').write_text('# MBPP+\n\nWorker dừng ở ' + str(status.get('phase', 'startup'))
                                                   + ' do ' + status['error_type'] + '. Kết quả còn pending. Xem worker.log.\n')
            raise
        finally:
            await attach_adapter_outputs(target)
        if read(target / 'status.json')['state'] != 'complete':
            raise RuntimeError('Một số task lỗi hoặc kết quả còn pending. Xem adapter-report.')

    # Reserve the existing native lock for the bounded CPU workers in these two arms.
    labels = {'pynguin': 'MBPP+255 · Pynguin thuần', 'pynguin_guided': 'MBPP+255 · Gemini guided từ Pynguin'}
    if len(arms) == 1:
        config = read(directory / 'pynguin_guided/config_snapshot.json')
        labels['pynguin_guided'] += ' · sửa admission' if config.get('evaluation_repair') else ' · tiếp tục'
    with (OUT / '.boundary_native.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        outcomes = await asyncio.gather(*(run_arm(arm, labels[arm]) for arm in arms), return_exceptions=True)
    await command([BENCHMARK_PYTHON, '-P', '-B', TABLE, '--mbpp-pynguin', directory],
                  env={'PATH': os.defpath, 'PYTHONPATH': str(ROOT)})
    pair_report = (directory / 'PAIR_REPORT.md').read_text()
    async with get_client() as client:
        seed_source = Path(read(directory / 'pynguin_guided/config_snapshot.json')['seed_source'])
        for output in (seed_source, directory / 'pynguin_guided'):
            path = output / 'prefect_receipt.json'
            if not path.is_file():
                continue
            receipt = read(path)
            await client.create_artifact(ArtifactCreate(key='mbpp-pynguin-union', type='markdown', data=pair_report,
                flow_run_id=UUID(receipt['flow_run_id']), description='Gain của guided ngoài Pynguin thuần trên task chung.'))
    if any(isinstance(outcome, BaseException) for outcome in outcomes):
        raise RuntimeError('Xem hai Prefect receipts và report đã lưu cho trạng thái từng arm')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'prepare-guided-resume', 'run'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--evaluation-repair', action='store_true')
    args = parser.parse_args()
    directory = args.directory.resolve()
    if args.action == 'prepare':
        prepare(directory)
    elif args.action == 'prepare-guided-resume':
        if args.source is None:
            parser.error('prepare-guided-resume needs --source')
        sys.path.insert(0, str(ROOT))
        prepare_guided_resume(args.source.resolve(), directory, evaluation_repair=args.evaluation_repair)
    else:
        with (directory / '.launch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            arms = [arm for arm in ('pynguin', 'pynguin_guided') if (directory / arm / 'config_snapshot.json').exists()]
            if 'pynguin_guided' not in arms:
                raise ValueError('No prepared guided run')
            for arm in arms:
                if (directory / arm / 'prefect_receipt.json').exists():
                    raise ValueError('This run already has a Prefect receipt')
            for name, expected in read(directory / 'source_snapshot.json').items():
                if hashlib.sha256((directory / name).read_bytes()).hexdigest() != expected:
                    raise ValueError('Prepared source changed: ' + name)
            os.environ.update(PREFECT_API_URL='http://127.0.0.1:4200/api', PREFECT_SERVER_ALLOW_EPHEMERAL_MODE='false')
            os.environ.pop('PREFECT_API_KEY', None)
            sys.path.insert(0, str(ROOT))
            asyncio.run(launch(directory, arms))


if __name__ == '__main__':
    main()
