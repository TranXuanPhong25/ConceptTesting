"""Queue the authorized Full 2x run behind the existing model writer."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
from uuid import UUID

from prefect import flow
from prefect.artifacts import create_markdown_artifact, create_table_artifact
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import ArtifactUpdate
from prefect.context import get_run_context
from prefect.flow_engine import run_flow
from prefect.states import Pending

from final.src.orchestration.flows import watch_worker
from final.src.orchestration.normal_ablation import ROOT, WORKTREE, PYTHON, read, save

RECEIPT = WORKTREE / 'full_double_budget_receipt.json'


def prepare(run_id):
    base_receipt = read(WORKTREE / 'normal_ablation_receipt.json')
    base_output = Path(base_receipt['output_directory'])
    base = read(base_output / 'config_snapshot.json')
    output = ROOT / 'src/results/full_double_budget' / str(run_id)
    output.mkdir(parents=True)
    runtime = output / 'runtime'
    shutil.copytree(base['runtime'], runtime, ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache'))
    shutil.copyfile(WORKTREE / 'final/src/benchmarks/full_double_budget.py', runtime / 'final/src/benchmarks/full_double_budget.py')
    subprocess.run([str(PYTHON), '-P', '-B', '-c',
        'from final.src.benchmarks.full_double_budget import pin_budget; import sys; pin_budget(sys.argv[1])', str(runtime)],
        cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(runtime)}, check=True)
    config = {key: base[key] for key in ('dataset', 'model_name', 'task_count', 'eligible_task_count',
        'base_pass_put_count', 'source_put_count', 'completion_tokens', 'context_tokens', 'prompt_budget_tokens',
        'temperature', 'seed', 'reference_seed', 'timeout_seconds', 'scorer', 'source', 'full_sources', 'native_lock')}
    config.update(inputs_per_task=40, inputs_per_round=40, retained_inputs_per_vf3_arm=80,
        cf_llm_retained_cap=40, cf_obligation_limit=6, hypothesis_draws_per_obligation=32,
        cf_native_observation_cap=64, generation_workers=16, logical_call_cap_new=1141,
        transport_attempt_cap_per_call=3, rounds=2,
        stages={'vf3': ['ep_bva_vf3_hybrid', 'decision_table_vf3_hybrid'],
                'control_flow': ['control_flow_obligation_v1_repair']},
        workspace=str(ROOT), worktree=str(WORKTREE), runtime=str(runtime), output_directory=str(output),
        predecessor_flow_run_id=base_receipt['flow_run_id'], predecessor_output=str(base_output),
        worker_policy='Đợi run ablation cũ kết thúc toàn bộ generation rồi dùng một pool 16 worker; không cộng dồn thành 32.',
        cf_prior='Input EP/BVA Full 2x ∪ DT Full 2x của chính run này, trước oracle.',
        cf_construct_policy='Hai lượt như CF có concept trong ablation 1x, kể cả khi hết target.',
        prompt_policy='Dùng lại context/template Full 1x; chỉ đổi mốc input 20 thành 40 và trạng thái do lượt đầu mới sinh.',
        sampling_policy='Giữ 32 draw/nghĩa vụ và 64 native observations; chỉ tăng budget input LLM.')
    profile = Path.home() / '.config/concepttester/run-endpoints' / f'full-double-budget-{run_id}.env'
    profile.touch(mode=0o600, exist_ok=False)
    profile.write_text('export FINAL_BASE_URL=http://localhost:8000/v1\nexport FINAL_MODEL=qwen3.5-27b-awq\n')
    save(output / 'config_snapshot.json', config)
    save(output / 'prefect_receipt.json', {'flow_run_id': str(run_id), 'output_directory': str(output)})
    save(output / 'status.json', {'state': 'waiting_model_slot', 'phase': 'waiting_generation', 'tasks_done': 0, 'total_tasks': 164})
    return output, config, profile


def generation_finished(config):
    status = read(Path(config['predecessor_output']) / 'status.json')
    if status.get('state') == 'complete' or status.get('phase') in ('evaluation', 'waiting_native_lock'):
        return True
    if status.get('state') in ('failed', 'interrupted'):
        pid = status.get('pid')
        return pid is not None and not Path(f'/proc/{pid}').exists()
    return False


def report(output, config, result=None):
    status = read(output / 'status.json')
    if result is None:
        if status['state'] == 'waiting_model_slot':
            text = 'Đang chờ run ablation trước hoàn tất generation để giữ tổng tối đa 16 worker. Metric PUT pending.'
        else:
            text = (f"Trạng thái {status.get('state')}, pha {status.get('phase')}, bước {status.get('step')}; "
                    f"đã xử lý {status.get('tasks_done', 0)}/164 task. Metric PUT pending.")
        if status.get('error_type'):
            text += f" Lỗi {status['error_type']}; xem worker.log và generation_errors.json."
    else:
        text = (f"Full 2x phát hiện sai khác lặp lại ở {result['full_union']}/1345 PUT qua base test. "
                f"Hợp EP/BVA và DT phát hiện {result['vf3_union']}/1345 PUT; CF thêm "
                f"{len(result['control_flow_additional_puts'])} PUT ngoài hai pha. Kết quả một lần chạy.\n\n")
        for arm, row in result['arms'].items():
            text += f"{arm}: {row['detected']}/1345 PUT, {row['valid_inputs']} input qua oracle.\n\n"
        text += f"Lượt gọi/token thực tế: {result['tester_calls']}. Skip theo lý do: {result['skips']}.\n\n"
    return text + (
        '\n\nQwen3.5-27B-AWQ, HumanEval+ 164 task, 163 task đủ điều kiện, 1.450 PUT nguồn và 1.345 PUT qua base test. '
        'EP/BVA và DT có concept, catalogue chỉ dùng để model tự rà soát, 40 input/lượt × 2 = tối đa 80 input/arm. '
        'CF có concept giữ tối đa 40 input LLM cuối và nhận prior Full 2x của chính run này. '
        'Giữ 6 nghĩa vụ, 32 Hypothesis draw/nghĩa vụ và 64 native observations; không nhân đôi sampling hoặc trace budget. '
        'Giữ hai lượt, 10.000 completion token/call, 30.000 prompt token, context 40.128 token, temperature 0,7, seed 314159. '
        'Chấm 8 giây/input, confirm_first_failures, reference seed 271828. '
        'Trần 1.141 logical call mới, tối đa 3 transport attempt/call; một pool 16 worker sau khi run cũ nhả generation. '
        'Ngân sách input là trần, không bảo đảm model sinh đủ hoặc đủ input qua oracle. '
        f"\n\nSource cohort và context {config['source']}\n\nOutput {output}\n\nRuntime {config['runtime']}"
    )


@flow(name='Qwen HumanEval Full double input budget', retries=0, log_prints=False, persist_result=False)
async def full_double_budget():
    run_id = get_run_context().flow_run.id
    output = ROOT / 'src/results/full_double_budget' / str(run_id)
    if (output / 'config_snapshot.json').exists():
        config = read(output / 'config_snapshot.json')
        profile = Path.home() / '.config/concepttester/run-endpoints' / f'full-double-budget-{run_id}.env'
    else:
        output, config, profile = await asyncio.to_thread(prepare, run_id)
    save(RECEIPT, {'flow_run_id': str(run_id), 'output_directory': str(output), 'runtime': config['runtime']})
    await create_markdown_artifact(key='full-double-budget-config', markdown=json.dumps(config, ensure_ascii=False, indent=2))
    artifact = await create_markdown_artifact(key='full-double-budget-progress', markdown=report(output, config))
    result = None
    job = None
    try:
        async with get_client() as client:
            while not generation_finished(config):
                await asyncio.sleep(15)
                await client.update_artifact(artifact, ArtifactUpdate(data=report(output, config)))
            job = asyncio.create_task(watch_worker([
                PYTHON, '-P', '-B', Path(config['runtime']) / 'final/src/benchmarks/full_double_budget.py', output, profile,
            ], output, {**os.environ, 'PYTHONPATH': config['runtime'], 'PYTHONDONTWRITEBYTECODE': '1'}))
            while not job.done():
                await asyncio.wait({job}, timeout=30)
                await client.update_artifact(artifact, ArtifactUpdate(data=report(output, config)))
        await job
        result = read(output / 'result_digest.json')
        await create_table_artifact(key='full-double-budget-results', table=[{'arm': name, **row} for name, row in result['arms'].items()])
        return result
    finally:
        if job is not None and not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        text = report(output, config, result)
        (output / 'REPORT.md').write_text(text)
        await create_markdown_artifact(key='full-double-budget-report', markdown=text)
        async with get_client() as client:
            await client.update_artifact(artifact, ArtifactUpdate(data=text))


async def main():
    async with get_client() as client:
        if RECEIPT.exists():
            run = await client.read_flow_run(UUID(read(RECEIPT)['flow_run_id']))
            assert run.state.is_failed() or run.state.is_crashed()
            await client.set_flow_run_state(run.id, Pending(message='Tiếp tục Full 2x trên cùng checkpoint.'), force=True)
            run = await client.read_flow_run(run.id)
        else:
            run = await client.create_flow_run(full_double_budget,
                name='Qwen · HumanEval+ · Full 2x · EP/BVA-DT 40+40 · CF40', parameters={})
            save(RECEIPT, {'flow_run_id': str(run.id), 'state': 'registered'})
    print(str(run.id), flush=True)
    state = await run_flow(full_double_budget, flow_run=run, parameters=run.parameters, return_type='state')
    return int(not state.is_completed())


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
