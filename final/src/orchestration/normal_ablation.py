"""Run the authorized Qwen concept ablation with one Prefect record."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess

from prefect import flow
from prefect.artifacts import create_markdown_artifact, create_table_artifact
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import ArtifactUpdate
from prefect.context import get_run_context
from prefect.flow_engine import run_flow
from prefect.states import Pending

from final.src.orchestration.flows import watch_worker

ROOT = Path('/home/phong/dev/ConceptTester')
WORKTREE = Path(__file__).resolve().parents[3]
SOURCE = ROOT / 'src/results/4x4Strat/vf3_control_flow_he-py_35ce674c-29f1-4187-ac63-5321fbd7561e'
OLD_ABLATION = ROOT / 'src/results/4x4Strat/ablation_he-py_d3ef9e67-f0e2-43d7-94b9-74760881eba7'
PYTHON = ROOT / 'final/.venv/bin/python'
RECEIPT = WORKTREE / 'normal_ablation_receipt.json'
ARM_NAMES = ('ep_bva_vf3_hybrid', 'decision_table_vf3_hybrid')


def read(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temp.replace(path)


def prepare(run_id, workers):
    assert 1 <= workers <= 16
    output = ROOT / 'src/results/normal_ablation' / str(run_id)
    output.mkdir(parents=True)
    runtime = output / 'runtime'
    source_runtime = Path(read(SOURCE / 'launch_plan.json')['runtime'])
    shutil.copytree(WORKTREE / 'final/src', runtime / 'final/src',
                    ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache'))
    cf_source = ROOT / 'final/src/modular/spec_obligation'
    for name in ('arm.py', 'evidence.py', 'schema.py', 'prompts.py'):
        shutil.copyfile(cf_source / name, runtime / 'final/src/modular/spec_obligation' / name)
    (runtime / 'final/__init__.py').touch()
    shutil.copytree(source_runtime / 'final/data', runtime / 'final/data')
    shutil.copyfile(source_runtime / 'cohort.json', runtime / 'cohort.json')
    env = {**os.environ, 'PYTHONPATH': str(runtime), 'PYTHONDONTWRITEBYTECODE': '1'}
    subprocess.run([str(PYTHON), '-P', '-B', '-c',
                    'from final.src.benchmarks.normal_ablation import pin_cf; import sys; pin_cf(sys.argv[1])',
                    str(runtime)], env=env, cwd=ROOT, check=True)
    config = {
        'dataset': 'he-py', 'model_name': 'qwen3.5-27b-awq', 'task_count': 164,
        'eligible_task_count': 163, 'base_pass_put_count': 1345, 'source_put_count': 1450,
        'inputs_per_task_per_round': 20, 'rounds': 2, 'completion_tokens': 10000,
        'context_tokens': 40128, 'prompt_budget_tokens': 30000, 'temperature': .7,
        'seed': 314159, 'reference_seed': 271828, 'timeout_seconds': 8,
        'scorer': 'confirm_first_failures', 'generation_workers': workers,
        'worker_policy': 'Một pool generation, chạy tuần tự các biến thể; tổng tối đa 16 worker.',
        'source': str(SOURCE), 'source_flow_run_id': '35ce674c-29f1-4187-ac63-5321fbd7561e',
        'full_sources': {arm: str(OLD_ABLATION / ('no_feedback_' + arm)) for arm in ARM_NAMES},
        'full_source_flow_run_id': 'd3ef9e67-f0e2-43d7-94b9-74760881eba7',
        'full_reuse': 'Dùng đúng response và input của hai arm không feedback đã chấm; không sinh lại.',
        'variants': ['ep_full', 'ep_no_concept', 'dt_full', 'dt_no_concept',
                     'plain_two_rounds', 'cf_regular', 'cf_concept', 'cf_concept_no_sampling'],
        'cf_prior': 'Cùng danh sách input EP/BVA full ∪ DT full, trước oracle; không dùng nhánh không concept.',
        'cf_construct_policy': 'Hai lượt cho cả CF thường và CF có concept, kể cả khi hết target C1/C2.',
        'cf_source_directory': str(cf_source),
        'cf_predicate_measurement': False,
        'cf_predicate_review': 'Construct nhận draft_inputs và native C1/C2 feedback, trả predicate_review cùng input sửa.',
        'cf_llm_retained_cap': 20, 'cf_obligation_limit': 6, 'hypothesis_draws_per_obligation': 32,
        'logical_call_cap_new': 1956, 'transport_attempt_cap_per_call': 3,
        'cf_no_sampling_new_model_call_cap': 0,
        'native_lock': str(ROOT / 'final/out/.boundary_native.lock'),
        'workspace': str(ROOT), 'worktree': str(WORKTREE), 'runtime': str(runtime),
        'output_directory': str(output),
        'source_revision': subprocess.check_output(['git', '-C', str(WORKTREE), 'rev-parse', 'HEAD'], text=True).strip(),
    }
    profile = Path.home() / '.config/concepttester/run-endpoints' / f'normal-ablation-{run_id}.env'
    profile.touch(mode=0o600, exist_ok=False)
    profile.write_text('export FINAL_BASE_URL=http://localhost:8000/v1\nexport FINAL_MODEL=qwen3.5-27b-awq\n')
    save(output / 'config_snapshot.json', config)
    save(output / 'status.json', {'state': 'prepared', 'phase': 'preflight'})
    save(output / 'prefect_receipt.json', {'flow_run_id': str(run_id), 'output_directory': str(output)})
    return output, config, profile


def report(output, config, result=None):
    status = read(output / 'status.json')
    if result is None:
        text = (f"Trạng thái {status.get('state')}, biến thể {status.get('variant', 'pending')}, "
                f"bước {status.get('phase')}; đã xử lý {status.get('tasks_done', 0)}/164 task. "
                'Các metric PUT còn pending.\n\n')
        if status.get('error_type'):
            text += f"Lỗi {status['error_type']}; xem worker.log và generation_errors.json.\n\n"
    else:
        text = ('Đã chấm đủ các biến thể trên 1.345 PUT qua base test. '
                'Số phát hiện là sai khác lặp lại với reference; đây là một lần chạy, chưa chứng minh ưu thế nhiều seed.\n\n'
                '| Biến thể | Arm | PUT phát hiện / 1.345 | Input qua oracle | PUT chỉ lượt đầu | Input lượt đầu qua oracle |\n'
                '|---|---|---:|---:|---:|---:|\n')
        for variant, values in result['variants'].items():
            for arm, row in values['arms'].items():
                first = len(row['first_round_detected_puts']) if 'first_round_detected_puts' in row else '—'
                text += f"| {variant} | {arm} | {len(row['detected_puts'])}/1345 | {row['valid_inputs']} | {first} | {row.get('first_round_valid_inputs', '—')} |\n"
        text += '\n'
        for variant in ('cf_regular', 'cf_concept', 'cf_concept_no_sampling'):
            row = result['variants'][variant]
            text += f"{variant} thêm {len(row['additional_to_full_vf3'])} PUT ngoài prior full; hợp phát hiện {row['vf3_cf_union']}/1345 PUT.\n\n"
        for variant, values in result['variants'].items():
            usage = values['usage']
            text += (f"{variant}: {usage['calls']} call record, {usage['received']} response, "
                     f"{usage['unknown']} record chưa có response, known token {usage['known_usage']}; "
                     f"skip {values.get('skips', {})}.\n\n")
    text += (
        'Qwen3.5-27B-AWQ, HumanEval+ 164 task, 163 task có PUT qua base test; 1.450 PUT nguồn, 1.345 PUT qua base test. '
        'EP/BVA, DT và Plain có hai lượt tối đa 20+20 input; kết quả một lượt lấy từ đúng input lượt đầu. '
        'Không concept nghĩa là giữ hướng dẫn kỹ thuật/soft example và PUT visibility, chỉ output input, không catalogue/predicate/covers. '
        'Full EP/BVA và DT dùng lại hai arm no-feedback đã có cùng 30K/10K và seed; catalogue chỉ hỗ trợ model tự audit, không feedback coverage. '
        'CF thường và CF có concept đều nhận cùng prior full và cùng hai lượt propose/trace/construct. '
        'CF không sampling dùng lại chính response của CF có concept, không gọi model mới. '
        'Giữ trần 20 input LLM cuối của CF; input Hypothesis được ghi riêng trong generation artifact. '
        'Tối đa 16 generation worker tổng, một biến thể tại một thời điểm; evaluation dùng native lock hiện có. '
        'Completion 10.000 token/call, prompt tối đa 30.000 token, timeout 8 giây/input, scorer confirm_first_failures. '
        'Trần 1.956 logical call mới, tối đa ba transport attempt/call. '
        'Token của full là usage dùng lại; token của nhánh CF không sampling cũng dùng lại, không cộng thành chi phí model mới. '
        'Khi fail, giữ metric thiếu là pending và giữ checkpoint.\n\n'
        f"Source {SOURCE}\n\nOutput {output}\n\nRuntime {config['runtime']}\n\nWorktree {WORKTREE}"
    )
    if config.get('cf_predicate_review'):
        text += (f"\n\nCF tự rà soát predicate bằng model. {config['cf_predicate_review']} "
                 'Bước đo predicate và các field membership đã gỡ khỏi artifact mới. '
                 'Sampling dùng strategies, predicate witness tắt.')
    return text


@flow(name='Qwen HumanEval concept ablation', retries=0, log_prints=False, persist_result=False)
async def normal_ablation(workers: int = 16):
    run_id = get_run_context().flow_run.id
    output = ROOT / 'src/results/normal_ablation' / str(run_id)
    if (output / 'config_snapshot.json').exists():
        config = read(output / 'config_snapshot.json')
        assert config['generation_workers'] == workers
        profile = Path.home() / '.config/concepttester/run-endpoints' / f'normal-ablation-{run_id}.env'
    else:
        output, config, profile = await asyncio.to_thread(prepare, run_id, workers)
    save(RECEIPT, {'flow_run_id': str(run_id), 'output_directory': str(output), 'runtime': config['runtime']})
    await create_markdown_artifact(key='normal-ablation-config', markdown=json.dumps(config, ensure_ascii=False, indent=2))
    artifact = await create_markdown_artifact(key='normal-ablation-progress', markdown=report(output, config))
    result = None
    try:
        env = {**os.environ, 'PYTHONPATH': config['runtime'], 'PYTHONDONTWRITEBYTECODE': '1'}
        job = asyncio.create_task(watch_worker([
            PYTHON, '-P', '-B', Path(config['runtime']) / 'final/src/benchmarks/normal_ablation.py', output, profile,
        ], output, env))
        async with get_client() as client:
            while not job.done():
                await asyncio.wait({job}, timeout=30)
                text = report(output, config)
                await client.update_artifact(artifact, ArtifactUpdate(data=text))
                (output / 'REPORT.md').write_text(text)
        await job
        result = read(output / 'result_digest.json')
        await create_table_artifact(key='normal-ablation-results', table=[
            {'variant': variant, 'arm': arm, 'detected_puts': len(row['detected_puts']),
             'evaluable_puts': 1345, 'valid_inputs': row['valid_inputs']}
            for variant, values in result['variants'].items() for arm, row in values['arms'].items()
        ])
        return result
    finally:
        if 'job' in locals() and not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        text = report(output, config, result)
        (output / 'REPORT.md').write_text(text)
        await create_markdown_artifact(key='normal-ablation-report', markdown=text)
        async with get_client() as client:
            await client.update_artifact(artifact, ArtifactUpdate(data=text))


async def main():
    async with get_client() as client:
        if RECEIPT.exists():
            from uuid import UUID
            run = await client.read_flow_run(UUID(read(RECEIPT)['flow_run_id']))
            assert run.state.is_failed() or run.state.is_crashed()
            backup = Path(read(RECEIPT)['output_directory']) / 'prefect_before_resume.json'
            if not backup.exists():
                backup.write_text(run.model_dump_json(indent=2))
            await client.set_flow_run_state(run.id, Pending(message='Tiếp tục cùng checkpoint sau sửa preflight.'), force=True)
            run = await client.read_flow_run(run.id)
        else:
            run = await client.create_flow_run(normal_ablation,
                name='Qwen · HumanEval+ · Concept ablation · hai lượt · tối đa 16 worker', parameters={'workers': 16})
            save(RECEIPT, {'flow_run_id': str(run.id), 'state': 'registered'})
    print(str(run.id), flush=True)
    state = await run_flow(normal_ablation, flow_run=run, parameters=run.parameters, return_type='state')
    return int(not state.is_completed())


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
