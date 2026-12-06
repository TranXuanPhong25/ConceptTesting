"""Run only the authorized GLM CF predicate pair, preserving the original Full artifacts."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
from uuid import UUID

from prefect import flow
from prefect.artifacts import create_markdown_artifact
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import ArtifactUpdate
from prefect.context import get_run_context
from prefect.flow_engine import run_flow
from prefect.states import Pending

from final.src.orchestration.flows import watch_worker
from final.src.orchestration.normal_ablation import ROOT, WORKTREE, PYTHON, read, save

SOURCE = ROOT / 'src/results/4x4Strat/vf3_control_flow_he-py_233ea45e-4f9a-47ef-9a99-b0d9476bd56d'
RECEIPT = WORKTREE / 'glm_cf_predicate_receipt.json'


def prepare(run_id):
    base = read(SOURCE / 'config_snapshot.json')
    plan = read(SOURCE / 'launch_plan.json')
    output = ROOT / 'src/results/cf_model_predicate' / str(run_id)
    output.mkdir(parents=True)
    runtime = output / 'runtime'
    shutil.copytree(plan['runtime'], runtime, ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache'))
    for name in ('normal_ablation', 'cf_predicate_ablation', 'cf_model_predicate'):
        shutil.copyfile(WORKTREE / f'final/src/benchmarks/{name}.py', runtime / f'final/src/benchmarks/{name}.py')
    env = {**os.environ, 'PYTHONPATH': str(runtime), 'PYTHONDONTWRITEBYTECODE': '1'}
    subprocess.run([str(PYTHON), '-P', '-B', '-c',
        'from final.src.benchmarks.cf_model_predicate import pin_no_sampling; import sys; pin_no_sampling(sys.argv[1])',
        str(runtime)], cwd=ROOT, env=env, check=True)
    config = {**base, 'source': str(SOURCE), 'paired_source': str(SOURCE / 'control_flow'),
        'source_flow_run_id': '233ea45e-4f9a-47ef-9a99-b0d9476bd56d',
        'output_directory': str(output), 'runtime': str(runtime), 'workspace': str(ROOT),
        'generation_workers': 16, 'hypothesis_sampling': False,
        'variants': ['predicate_on', 'predicate_off'], 'new_logical_call_cap': 328,
        'transport_attempt_cap_per_call': 3, 'price_per_million': {'prompt': .0356, 'completion': .0815},
        'measurement_policy': 'Chỉ tắt Evidence.scenario ở predicate_off; giữ schema/static validation, concept và C1/C2.',
        'reuse_policy': 'Propose/retry bắt buộc request giống source ở cả hai nhánh; construct chỉ gọi mới khi request thay đổi.',
        'prior_policy': 'Cùng đúng input EP/BVA + DT trước oracle đã cấp cho CF gốc; không sinh lại EP/BVA/DT.',
        'evaluation_policy': 'Dùng witness đã chấm khi input là tập con source; input chưa chấm dùng oracle/scorer/timeout gốc.',
        'native_lock': str(ROOT / 'final/out/.boundary_native.lock')}
    config['stages'] = {'control_flow': base['stages']['control_flow']}
    config['logical_call_cap_by_stage'] = {'control_flow': 328}
    save(output / 'config_snapshot.json', config)
    save(output / 'status.json', {'state': 'prepared', 'phase': 'preflight', 'tasks_done': 0})
    save(output / 'prefect_receipt.json', {'flow_run_id': str(run_id), 'output_directory': str(output)})
    return output, config


def report(output, config, result=None):
    status = read(output / 'status.json')
    denominator = config['base_pass_put_count']
    if result is None:
        text = (f"Trạng thái {status['state']}, nhánh {status.get('variant', 'pending')}, pha {status['phase']}; "
                f"{status.get('tasks_done', 0)}/{config['task_count']} task. Số PUT phát hiện còn pending.\n\n")
        if status.get('error_type'):
            text += f"Lỗi {status['error_type']}; giữ checkpoint và xem worker.log/generation_errors.json.\n\n"
    else:
        text = '| CF | PUT phát hiện | PUT thêm ngoài prior | Hợp với prior | Input qua oracle |\n|---|---:|---:|---:|---:|\n'
        for variant, row in result['variants'].items():
            text += (f"| {variant} | {len(row['detected_puts'])}/{denominator} | {len(row['additional_to_vf3'])} | "
                     f"{row['vf3_cf_union']}/{denominator} | {row['valid_inputs']} |\n")
        row = result['comparison']
        text += (f"\nNhánh tắt đo thêm {row['gain']} PUT, mất {row['loss']} PUT, net {row['net']:+d} PUT "
                 f"so với có đo. Xác nhận cùng prior ở {row['prior_tasks_verified']} task.\n\n")
        for name, row in result['variants'].items():
            text += (f"{name}: {row['new_responses']} response mới, {row['reused_responses']} response dùng lại; "
                     f"usage kể cả dùng lại {row['usage']}; skip {row['skips']}.\n\n")
    return text + (
        f"GLM-5.3-Flash, HumanEval+ {config['task_count']} task, {config['eligible_task_count']} task đủ điều kiện; "
        f"{denominator} PUT qua base test. Chỉ chạy CF, giữ nguyên prior EP/BVA + DT từ run Full nguồn. "
        'So có/không đo predicate, giữ concept/predicate trong prompt và feedback trace C1/C2. '
        'Sampling tắt ở cả hai nhánh. Giữ nguyên prompt/runtime nguồn, chỉ vô hiệu vòng sampler; '
        'hai pha propose/construct theo điều kiện gốc, cap 20 input CF cuối, 6 obligation và 64 native observation. '
        'Giữ 65.536 completion và 95.664 context token/call, temperature 0,7, input seed 314159, '
        'oracle seed 271828, reasoning high, timeout 8 giây/input, scorer confirm_first_failures. '
        'Tối đa 16 generation workers tổng, các nhánh tuần tự; evaluation dùng native lock chung. '
        'Relace FP4, không fallback; giá prompt/completion 0,0356/0,0815 USD mỗi triệu token. '
        'Propose/retry bắt buộc dùng lại cùng request; construct của mỗi nhánh chỉ gọi mới nếu request thay đổi. '
        'Tối đa 328 logical construct mới, ba transport attempt/call. '
        'Đối chiếu một cặp cùng proposal; kết quả chỉ áp dụng khi không sampling. '
        f"\n\nSource {SOURCE}\n\nOutput {output}\n\nRuntime {config['runtime']}"
    )


@flow(name='GLM HumanEval ControlFlow predicate measurement', retries=0, log_prints=False, persist_result=False)
async def cf_model_predicate():
    run_id = get_run_context().flow_run.id
    output = ROOT / 'src/results/cf_model_predicate' / str(run_id)
    if (output / 'config_snapshot.json').exists():
        config = read(output / 'config_snapshot.json')
    else:
        output, config = await asyncio.to_thread(prepare, run_id)
    save(RECEIPT, {'flow_run_id': str(run_id), 'output_directory': str(output), 'runtime': config['runtime']})
    await create_markdown_artifact(key='glm-cf-predicate-config', markdown=json.dumps(config, ensure_ascii=False, indent=2))
    artifact = await create_markdown_artifact(key='glm-cf-predicate-progress', markdown=report(output, config))
    result = None
    job = asyncio.create_task(watch_worker([
        PYTHON, '-P', '-B', Path(config['runtime']) / 'final/src/benchmarks/cf_model_predicate.py', output,
    ], output, {**os.environ, 'PYTHONPATH': config['runtime'], 'PYTHONDONTWRITEBYTECODE': '1'}))
    try:
        async with get_client() as client:
            while not job.done():
                await asyncio.wait({job}, timeout=30)
                text = report(output, config)
                (output / 'REPORT.md').write_text(text)
                await client.update_artifact(artifact, ArtifactUpdate(data=text))
        await job
        result = read(output / 'result_digest.json')
        await create_markdown_artifact(key='glm-cf-predicate-results', markdown=report(output, config, result))
        return result
    finally:
        if not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        text = report(output, config, result)
        (output / 'REPORT.md').write_text(text)
        await create_markdown_artifact(key='glm-cf-predicate-report', markdown=text)
        async with get_client() as client:
            await client.update_artifact(artifact, ArtifactUpdate(data=text))


async def main():
    async with get_client() as client:
        if RECEIPT.exists():
            run = await client.read_flow_run(UUID(read(RECEIPT)['flow_run_id']))
            assert run.state.is_failed() or run.state.is_crashed()
            await client.set_flow_run_state(run.id, Pending(message='Tiếp tục cặp CF GLM cùng checkpoint.'), force=True)
            run = await client.read_flow_run(run.id)
        else:
            run = await client.create_flow_run(cf_model_predicate,
                name='GLM · HumanEval+ · riêng CF · có/không đo predicate · không sampling', parameters={})
            save(RECEIPT, {'flow_run_id': str(run.id), 'state': 'registered'})
    print(str(run.id), flush=True)
    state = await run_flow(cf_model_predicate, flow_run=run, parameters=run.parameters, return_type='state')
    return int(not state.is_completed())


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
