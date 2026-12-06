"""Run VF3 Hybrid and ControlFlow on the benchmark cohorts and publish to Prefect."""
import asyncio
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from prefect import flow
from prefect.artifacts import create_markdown_artifact, create_table_artifact
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import ArtifactUpdate
from prefect.client.schemas.filters import ArtifactFilter, ArtifactFilterFlowRunId
from prefect.context import get_run_context

from final.src.benchmarks.datasets import DatasetLoader
from final.src.modular.arm_names import REPAIRED_OBLIGATION_ARM_NAME, VF3_HYBRID_ARM_NAMES, generation_call_cap
from final.src.modular.cohort import call_usage
from .flows import BENCHMARK_PYTHON, OUT, ROOT, watch_worker
from .history import read_if
from .worker import private_endpoint, save

RESULTS = ROOT / 'src/results'
DATASETS = {'he-py': 'HumanEval+', 'mbpp-py': 'MBPP+'}


def prepare(output, run_id, dataset, *, model_backend='qwen', model_name='qwen3.5-27b-awq', source_cohort=None):
    source = Path(source_cohort).resolve() if source_cohort is not None else RESULTS / f'cohort_{dataset}.json'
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
    output.mkdir()
    save(output / 'config_snapshot.json', config)
    runtime = OUT / f'vf3_cf_{run_id}' / 'runtime'
    for folder in ('final/src', 'final/data'):
        shutil.copytree(ROOT / folder, runtime / folder,
                        ignore=shutil.ignore_patterns('tests', '__pycache__', '.pytest_cache'))
    shutil.copyfile(ROOT / 'final/__init__.py', runtime / 'final/__init__.py')
    (runtime / 'cohort.json').write_bytes(raw)
    (runtime / 'cohort.json').chmod(0o444)
    plan = {'runtime': str(runtime), 'workspace': str(ROOT),
            'native_lock': str(OUT / '.boundary_native.lock'),
            'endpoint_env_file': str(private_endpoint(output, model_name)) if model_backend == 'qwen' else None}
    save(output / 'launch_plan.json', plan)
    save(output / 'status.json', {'state': 'prepared', 'phase': 'vf3'})
    return config, plan


def report(output, config):
    status = read_if(output / 'status.json')
    result = read_if(output / 'result_digest.json')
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


@flow(name='VF3 Hybrid to ControlFlow', retries=0, log_prints=False, persist_result=False)
async def sequence(dataset: str):
    run_id = get_run_context().flow_run.id
    output = RESULTS / f'vf3_control_flow_{dataset}_{run_id}'
    legacy_output = RESULTS / '4x4Strat' / output.name
    if not output.exists() and legacy_output.is_dir():
        output = legacy_output
    if read_if(output / 'status.json').get('state') == 'ready_to_continue':
        config, plan = (read_if(output / name) for name in ('config_snapshot.json', 'launch_plan.json'))
        if config['dataset'] != dataset:
            raise ValueError('Saved run dataset differs from requested dataset')
    else:
        config, plan = await asyncio.to_thread(prepare, output, run_id, dataset)
    async with get_client() as client:
        display_name = f'{DATASETS[dataset]} · VF3 Hybrid → CF Obligation'
        if config.get('model_backend') == 'openrouter':
            display_name += f" · {config['model_name']}"
        await client.update_flow_run(run_id, name=display_name)
        records = await client.read_artifacts(artifact_filter=ArtifactFilter(flow_run_id=ArtifactFilterFlowRunId(any_=[run_id])))
        artifact_ids = {record.key: record.id for record in records}
        progress_id = artifact_ids.get('sequence-progress')
        if progress_id:
            await client.update_artifact(progress_id, ArtifactUpdate(data=report(output, config)))
    if 'sequence-config' not in artifact_ids:
        await create_markdown_artifact(key='sequence-config', markdown='Cấu hình và nguồn cohort.\n\n```json\n'
                                       + json.dumps(config, ensure_ascii=False, indent=2) + '\n```')
    if progress_id is None:
        progress_id = await create_markdown_artifact(key='sequence-progress', markdown=report(output, config))
    env = {key: os.environ[key] for key in ('HOME', 'LANG', 'LC_ALL', 'TZ', 'TMPDIR') if key in os.environ}
    env.update(PATH=os.defpath, PYTHONPATH=plan['runtime'], PYTHONDONTWRITEBYTECODE='1')
    worker = asyncio.create_task(watch_worker(
        [BENCHMARK_PYTHON, '-P', '-B', '-m', 'final.src.benchmarks.vf3_control_flow', output], output, env))
    try:
        async with get_client() as client:
            while not worker.done():
                await asyncio.wait({worker}, timeout=45)
                await client.update_artifact(progress_id, ArtifactUpdate(data=report(output, config)))
        await worker
        result = read_if(output / 'result_digest.json')
        if not result or read_if(output / 'status.json').get('state') != 'complete':
            raise RuntimeError('Worker exited without a completed evaluation')
        for stage in config['stages']:
            if len(list((output / stage).glob('tasks/*/result.json'))) != config['task_count']:
                raise RuntimeError(f'Missing task results in {stage}')
        await create_table_artifact(key='sequence-results', table=[
            {'arm': arm, **values} for arm, values in result['arms'].items()
        ], description='Input và số PUT phát hiện sau oracle.')
    finally:
        if not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        text = report(output, config)
        (output / 'REPORT.md').write_text(text + '\n')
        async with get_client() as client:
            await client.update_artifact(progress_id, ArtifactUpdate(data=text))
            if report_id := artifact_ids.get('sequence-report'):
                await client.update_artifact(report_id, ArtifactUpdate(data=text))
        if 'sequence-report' not in artifact_ids:
            await create_markdown_artifact(key='sequence-report', markdown=text)
    return result


async def main():
    private = Path.home() / '.config/concepttester'
    with TemporaryDirectory(prefix='vf3-cf-local-', dir=private) as directory:
        profile = Path(directory) / 'endpoint.env'
        profile.touch(mode=0o600)
        profile.write_text('export FINAL_BASE_URL=http://localhost:8000/v1\n')
        os.environ['FINAL_ENDPOINT_ENV_FILE'] = str(profile)
        runs = await asyncio.gather(*(sequence(dataset) for dataset in DATASETS), return_exceptions=True)
        for run in runs:
            if isinstance(run, BaseException):
                raise run


if __name__ == '__main__':
    asyncio.run(main())
