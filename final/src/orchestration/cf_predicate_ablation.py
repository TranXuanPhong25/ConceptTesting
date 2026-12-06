"""Queue the CF predicate-measurement ablation after the Full 2x model writer."""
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

RECEIPT = WORKTREE / 'cf_predicate_ablation_receipt.json'


def prepare(run_id):
    base_receipt = read(WORKTREE / 'normal_ablation_receipt.json')
    predecessor = read(WORKTREE / 'full_double_budget_receipt.json')
    base_output = Path(base_receipt['output_directory'])
    base = read(base_output / 'config_snapshot.json')
    output = ROOT / 'src/results/cf_predicate_ablation' / str(run_id)
    output.mkdir(parents=True)
    runtime = output / 'runtime'
    shutil.copytree(base['runtime'], runtime, ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache'))
    shutil.copyfile(WORKTREE / 'final/src/benchmarks/cf_predicate_ablation.py', runtime / 'final/src/benchmarks/cf_predicate_ablation.py')
    normal = runtime / 'final/src/benchmarks/normal_ablation.py'
    text = normal.read_text()
    old = "    for variant in ('cf_regular', 'cf_concept', 'cf_concept_no_sampling'):\n"
    assert text.count(old) == 1
    text = text.replace(old, "    for variant in results:\n        if variant == 'vf3_full':\n            continue\n")
    compile(text, str(normal), 'exec')
    normal.write_text(text)
    config = {**base, 'runtime': str(runtime), 'output_directory': str(output),
        'paired_source': str(base_output / 'cf_concept_no_sampling'),
        'baseline_flow_run_id': base_receipt['flow_run_id'],
        'baseline_output': str(base_output),
        'predecessor_flow_run_id': predecessor['flow_run_id'],
        'predecessor_output': predecessor['output_directory'],
        'predicate_measurement': False, 'hypothesis_sampling': False,
        'logical_call_cap_new': 163, 'generation_workers': 16,
        'variant': 'cf_concept_no_predicate',
        'paired_policy': 'Dùng lại propose/retry và mọi construct có request giống hệt; chỉ gọi construct mới khi request thay đổi.',
        'measurement_policy': 'Không chạy predicate trên base/prior/candidate; membership là unknown với reason predicate_measurement_disabled. Giữ schema/syntax validation, concept và trace C1/C2.',
        'worker_policy': 'Chờ Full 2x kết thúc generation; một pool tối đa 16 worker tổng.'}
    config['variants'] = ['vf3_full_reused', 'cf_concept_no_predicate']
    config.pop('cf_no_sampling_new_model_call_cap', None)
    profile = Path.home() / '.config/concepttester/run-endpoints' / f'cf-predicate-ablation-{run_id}.env'
    profile.touch(mode=0o600, exist_ok=False)
    profile.write_text('export FINAL_BASE_URL=http://localhost:8000/v1\nexport FINAL_MODEL=qwen3.5-27b-awq\n')
    save(output / 'config_snapshot.json', config)
    save(output / 'prefect_receipt.json', {'flow_run_id': str(run_id), 'output_directory': str(output)})
    save(output / 'status.json', {'state': 'waiting_model_slot', 'phase': 'waiting_generation', 'tasks_done': 0, 'total_tasks': 164})
    return output, config, profile


def generation_finished(config):
    status = read(Path(config['predecessor_output']) / 'status.json')
    if (status.get('state') in ('complete', 'waiting_native_lock')
            or status.get('step') == 'evaluation'
            or status.get('phase') in ('evaluation', 'waiting_native_lock')):
        return True
    if status.get('state') in ('failed', 'interrupted'):
        pid = status.get('pid')
        return pid is not None and not Path(f'/proc/{pid}').exists()
    return False


def report(output, config, result=None):
    status = read(output / 'status.json')
    text = (f"Trạng thái {status.get('state')}, pha {status.get('phase')}, "
            f"tiến độ {status.get('tasks_done', 0)}/164 task. Kết quả PUT pending.")
    if result:
        row = result['variants']['cf_concept_no_predicate']
        arm = row['arms']['control_flow_obligation_v1_repair']
        text = (f"CF có concept, không đo predicate và không sampling phát hiện {len(arm['detected_puts'])}/1345 PUT. "
                f"Bổ sung {len(row['additional_to_full_vf3'])} PUT ngoài prior Full 1x; hợp {row['vf3_cf_union']}/1345 PUT. "
                f"Có {arm['valid_inputs']} input qua oracle. Usage gồm call dùng lại: {row['usage']}; skip {row['skips']}. "
                'Đây là một lần chạy, cần đối chiếu theo tập PUT với CF có đo predicate và không sampling.')
        if 'predicate_comparison' in result:
            row = result['predicate_comparison']
            text += (f"\n\nSo với có đo predicate, nhánh không đo thêm {row['gain']} PUT, mất {row['loss']} PUT, "
                     f"net {row['net']:+d} PUT khi xét riêng CF. Cùng prior đã xác nhận ở 163/163 task. "
                     f"Dùng lại {row['reused_response_records']} response; {row['new_response_records']} response mới.")
    return text + ('\n\nQwen3.5-27B-AWQ, HumanEval+ 164 task, 163 task đủ điều kiện, 1.345 PUT qua base test. '
        'Cùng prior EP/BVA Full 1x và DT Full 1x, giữ concept/predicate trong prompt, hai lượt, trace feedback C1/C2 và cap 20 input LLM cuối. '
        'Chỉ tắt đánh giá predicate nghĩa vụ trên base/prior/candidate và tắt sampling ở cả đối chứng. '
        'Propose được dùng lại; construct chỉ gọi mới khi request thay đổi, tối đa 163 logical call mới, ba transport attempt/call. '
        'Giữ 10.000 completion, context 40.128 token, seed 314159, timeout 8 giây/input, confirm_first_failures. '
        'Chờ Full 2x nhả generation, pool 16 worker tổng. '
        f"\n\nSource {config['paired_source']}\n\nOutput {output}\n\nRuntime {config['runtime']}")


@flow(name='Qwen HumanEval CF predicate measurement ablation', retries=0, log_prints=False, persist_result=False)
async def cf_predicate_ablation():
    run_id = get_run_context().flow_run.id
    output = ROOT / 'src/results/cf_predicate_ablation' / str(run_id)
    if (output / 'config_snapshot.json').exists():
        config = read(output / 'config_snapshot.json')
        profile = Path.home() / '.config/concepttester/run-endpoints' / f'cf-predicate-ablation-{run_id}.env'
    else:
        output, config, profile = await asyncio.to_thread(prepare, run_id)
    save(RECEIPT, {'flow_run_id': str(run_id), 'output_directory': str(output), 'runtime': config['runtime']})
    await create_markdown_artifact(key='cf-predicate-ablation-config', markdown=json.dumps(config, ensure_ascii=False, indent=2))
    artifact = await create_markdown_artifact(key='cf-predicate-ablation-progress', markdown=report(output, config))
    result = None
    job = None
    try:
        async with get_client() as client:
            while not generation_finished(config):
                await asyncio.sleep(15)
                await client.update_artifact(artifact, ArtifactUpdate(data=report(output, config)))
            job = asyncio.create_task(watch_worker([
                PYTHON, '-P', '-B', Path(config['runtime']) / 'final/src/benchmarks/cf_predicate_ablation.py', output, profile,
            ], output, {**os.environ, 'PYTHONPATH': config['runtime'], 'PYTHONDONTWRITEBYTECODE': '1'}))
            while not job.done():
                await asyncio.wait({job}, timeout=30)
                await client.update_artifact(artifact, ArtifactUpdate(data=report(output, config)))
        await job
        result = read(output / 'result_digest.json')
        async with get_client() as client:
            base_output = Path(config['baseline_output'])
            while True:
                baseline = base_output / 'result_digest.json'
                if baseline.exists():
                    baseline_variants = read(baseline)['variants']
                    break
                partial = base_output / 'partial_results.json'
                baseline_variants = read(partial) if partial.exists() else {}
                if 'cf_concept_no_sampling' in baseline_variants:
                    break
                await asyncio.sleep(30)
            original = baseline_variants['cf_concept_no_sampling']['arms']['control_flow_obligation_v1_repair']
            current = result['variants']['cf_concept_no_predicate']['arms']['control_flow_obligation_v1_repair']
            before, after = (set(map(tuple, row['detected_puts'])) for row in (original, current))
            source = Path(config['paired_source']) / 'tasks'
            target = output / 'cf_concept_no_predicate/tasks'
            checked = 0
            for path in source.glob('*/vf3_prior_inputs.json'):
                assert read(path)['inputs'] == read(target / path.parent.name / path.name)['inputs']
                checked += 1
            assert checked == 163
            receipts = [read(path) for path in target.glob('*/reuse/*.json')]
            result['predicate_comparison'] = {'baseline_detected': len(before), 'without_measurement_detected': len(after),
                'gain': len(after - before), 'loss': len(before - after), 'net': len(after) - len(before),
                'gain_puts': sorted(after - before), 'loss_puts': sorted(before - after),
                'reused_response_records': sum(row['reused'] for row in receipts),
                'new_response_records': sum(not row['reused'] for row in receipts), 'prior_tasks_verified': checked}
            vf3 = set().union(*(set(map(tuple, row['detected_puts']))
                               for row in result['variants']['vf3_full']['arms'].values()))
            result['predicate_comparison'].update(
                baseline_added_to_vf3=len(before - vf3), without_measurement_added_to_vf3=len(after - vf3),
                baseline_vf3_cf_union=len(before | vf3), without_measurement_vf3_cf_union=len(after | vf3))
            save(output / 'result_digest.json', result)
            await create_markdown_artifact(key='cf-predicate-ablation-comparison', markdown=report(output, config, result))
        await create_table_artifact(key='cf-predicate-ablation-results', table=[{'arm': name, 'detected': len(row['detected_puts']), 'valid_inputs': row['valid_inputs']} for name, row in result['variants']['cf_concept_no_predicate']['arms'].items()])
        return result
    finally:
        if job is not None and not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        text = report(output, config, result)
        (output / 'REPORT.md').write_text(text)
        await create_markdown_artifact(key='cf-predicate-ablation-report', markdown=text)
        async with get_client() as client:
            await client.update_artifact(artifact, ArtifactUpdate(data=text))


async def main():
    async with get_client() as client:
        if RECEIPT.exists():
            run = await client.read_flow_run(UUID(read(RECEIPT)['flow_run_id']))
            assert run.state.is_failed() or run.state.is_crashed()
            await client.set_flow_run_state(run.id, Pending(message='Tiếp tục CF predicate ablation trên cùng checkpoint.'), force=True)
            run = await client.read_flow_run(run.id)
        else:
            run = await client.create_flow_run(cf_predicate_ablation,
                name='Qwen · HumanEval+ · CF concept · không đo predicate · không sampling', parameters={})
            save(RECEIPT, {'flow_run_id': str(run.id), 'state': 'registered'})
    print(str(run.id), flush=True)
    state = await run_flow(cf_predicate_ablation, flow_run=run, parameters=run.parameters, return_type='state')
    return int(not state.is_completed())


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
