"""Publish CPU-only Pynguin rescoring with the ConceptTesting evaluation policy."""
import asyncio
import json
import os
from pathlib import Path
import shutil
from uuid import UUID

from prefect import flow
from prefect.artifacts import create_markdown_artifact, create_table_artifact
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import ArtifactUpdate
from prefect.context import get_run_context
from prefect.flow_engine import run_flow
from prefect.states import Pending

from final.src.orchestration.flows import watch_worker
from final.src.orchestration.normal_ablation import ROOT, WORKTREE, PYTHON, SOURCE, read, save

RECEIPT = WORKTREE / 'pynguin_aligned_eval_receipt.json'
CAPTURES = ROOT / 'final/out/humaneval_pynguin_lldynamosa_openrouter.r5Tinf'


def prepare(identifier):
    output = ROOT / 'src/results/pynguin_aligned_eval' / str(identifier)
    output.mkdir(parents=True)
    source_runtime = Path(read(SOURCE / 'launch_plan.json')['runtime'])
    runtime = output / 'runtime'
    shutil.copytree(source_runtime, runtime, ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache'))
    shutil.copyfile(WORKTREE / 'final/src/benchmarks/pynguin_aligned_eval.py', runtime / 'final/src/benchmarks/pynguin_aligned_eval.py')
    shutil.copyfile(CAPTURES / 'cohort.json', output / 'cohort.json')
    config = {
        'dataset': 'he-py', 'task_count': 164, 'eligible_task_count': 163,
        'source_put_count': 1450, 'eligible_base_pass_puts': 1345,
        'source': str(CAPTURES), 'source_flow_run_id': '56c1165f-4407-444b-b2e9-3415295c102e',
        'concepttesting_source': str(SOURCE), 'concepttesting_flow_run_id': '35ce674c-29f1-4187-ac63-5321fbd7561e',
        'runtime': str(runtime), 'output_directory': str(output), 'workspace': str(ROOT),
        'oracle_reference': 'HumanEval+ v0.1.10, cùng reference/contract/runtime của run ConceptTesting nguồn',
        'reference_repeats': 1, 'timeout_seconds': 8, 'scorer': 'confirm_first_failures', 'reference_seed': 271828,
        'base_duplicates': 'Loại trước PUT evaluation bằng helper của ConceptTesting',
        'candidate_policy': 'Đọc toàn bộ capture/receipt gốc; không chỉ lấy input qua oracle 2 giây trước đó',
        'new_model_calls': 0, 'new_model_tokens': 0, 'pynguin_search_rerun': False,
        'historical_generation_calls': 251, 'historical_generation_tokens': 505490,
        'native_workers': 1,
        'native_lock': str(ROOT / 'src/results/4x4Strat/hy4_flash_vf3_control_flow_344be603-ef78-4132-b613-8eb4578003aa/.native-evaluation.lock'),
        'resource_policy': 'Chờ slot CF không đo predicate nhả; tối đa ba evaluation cùng lúc với các slot hiện có',
        'limit': 'Không khôi phục các giá trị bị loại lúc capture vì không serialize được; không cân bằng budget sinh giữa Pynguin và ConceptTesting',
    }
    save(output / 'config_snapshot.json', config)
    save(output / 'status.json', {'state': 'prepared', 'phase': 'preparing_saved_inputs'})
    save(output / 'prefect_receipt.json', {'flow_run_id': str(identifier), 'output_directory': str(output)})
    return output, config


def report(output, config, result=None):
    status = read(output / 'status.json')
    if result is None:
        text = (f"Trạng thái {status.get('state')}, bước {status.get('phase')}, "
                f"tiến độ {status.get('tasks_done', 0)}/164 task. Metric PUT pending.")
        if status.get('error_type'):
            text += f" Lỗi {status['error_type']}; giữ checkpoint và xem worker.log."
    else:
        text = (f"Pynguin với policy chấm thống nhất phát hiện **{result['detected']}/1345 PUT qua base test** "
                f"({100*result['detected']/1345:.2f}%). Có {result['tested_base_pass_puts']}/1345 PUT nhận được input mới qua oracle, "
                f"{result['valid_novel_inputs']} input mới hợp lệ; {len(result['tasks_without_novel_inputs'])} task đủ điều kiện không có input mới qua oracle. "
                f"Skip {result['skips']}. ConceptTesting nguồn phát hiện {result['concepttesting_detected']}/1345 PUT; "
                f"hai bộ cùng phát hiện {result['shared_with_concepttesting']} PUT, Pynguin thêm {len(result['pynguin_only'])} PUT "
                f"ngoài ConceptTesting, hợp {result['union_with_concepttesting']}/1345 PUT. "
                'So sánh đã thống nhất evaluation, chưa phải cùng ngân sách sinh hay xác nhận mọi sai khác là lỗi chức năng.')
    text += (
        '\n\nCohort Qwen HumanEval 164 task, 1.450 PUT nguồn, 1.345 PUT qua base test trên 163 task. '
        'Dùng lại toàn bộ capture Pynguin LLDYNAMOSA + GLM cũ, chuẩn hóa theo chính hàm gather đã dùng trước đó. '
        'Reference và contract HumanEval+ v0.1.10 của ConceptTesting, oracle một lượt, timeout 8 giây/input, '
        'loại base duplicate, seed 271828 + task, xác nhận lại input làm PUT fail như ConceptTesting. '
        'Một CPU worker dùng native slot hiện có sau CF, không tăng quá ba evaluation. '
        '0 model call mới, 0 token mới, không chạy lại Pynguin hoặc pytest. '
        'Chi phí generation lịch sử giữ nguyên 251 call/505.490 token. '
        'Không phục hồi được input không serialize được từ capture ban đầu. '
        f"\n\nSource {CAPTURES}\n\nOutput {output}\n\nRuntime {config['runtime']}"
    )
    return text


@flow(name='Pynguin saved captures aligned ConceptTesting evaluation', retries=0, log_prints=False, persist_result=False)
async def pynguin_aligned_eval():
    identifier = get_run_context().flow_run.id
    output = ROOT / 'src/results/pynguin_aligned_eval' / str(identifier)
    if (output / 'config_snapshot.json').exists():
        config = read(output / 'config_snapshot.json')
    else:
        output, config = await asyncio.to_thread(prepare, identifier)
    save(RECEIPT, {'flow_run_id': str(identifier), 'output_directory': str(output), 'runtime': config['runtime']})
    await create_markdown_artifact(key='pynguin-aligned-config', markdown=json.dumps(config, ensure_ascii=False, indent=2))
    artifact = await create_markdown_artifact(key='pynguin-aligned-progress', markdown=report(output, config))
    result = None
    job = asyncio.create_task(watch_worker([
        PYTHON, '-P', '-B', Path(config['runtime']) / 'final/src/benchmarks/pynguin_aligned_eval.py', output,
    ], output, {**os.environ, 'PYTHONPATH': config['runtime'], 'PYTHONDONTWRITEBYTECODE': '1'}))
    try:
        async with get_client() as client:
            while not job.done():
                await asyncio.wait({job}, timeout=30)
                text = report(output, config)
                await client.update_artifact(artifact, ArtifactUpdate(data=text))
                (output / 'REPORT.md').write_text(text)
        await job
        result = read(output / 'result_digest.json')
        await create_table_artifact(key='pynguin-aligned-results', table=[{
            key: result[key] for key in ('eligible_base_pass_puts', 'tested_base_pass_puts', 'detected',
                                        'valid_novel_inputs', 'concepttesting_detected', 'union_with_concepttesting',
                                        'new_model_calls', 'new_model_tokens')}])
        return result
    finally:
        if not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        text = report(output, config, result)
        (output / 'REPORT.md').write_text(text)
        await create_markdown_artifact(key='pynguin-aligned-report', markdown=text)
        async with get_client() as client:
            await client.update_artifact(artifact, ArtifactUpdate(data=text))


async def main():
    async with get_client() as client:
        if RECEIPT.exists():
            run = await client.read_flow_run(UUID(read(RECEIPT)['flow_run_id']))
            assert run.state.is_failed() or run.state.is_crashed()
            await client.set_flow_run_state(run.id, Pending(message='Tiếp tục chấm Pynguin từ checkpoint, không generation.'), force=True)
            run = await client.read_flow_run(run.id)
        else:
            run = await client.create_flow_run(pynguin_aligned_eval,
                name='Pynguin · Qwen HumanEval · cùng oracle ConceptTesting · 8 giây', parameters={})
            save(RECEIPT, {'flow_run_id': str(run.id), 'state': 'registered'})
    print(str(run.id), flush=True)
    state = await run_flow(pynguin_aligned_eval, flow_run=run, parameters=run.parameters, return_type='state')
    return int(not state.is_completed())


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
