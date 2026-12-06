"""Compare the authorized Full 1x/2x saved results and add the thesis budget table."""
import asyncio
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
from uuid import UUID

from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import ArtifactCreate

from final.src.orchestration.normal_ablation_finalize import ROOT, WORKTREE, EP, DT, CF, hits, read


def double_sets(output):
    full = {arm: set() for arm in (EP, DT, CF)}
    for stage, arms in (('vf3', (EP, DT)), ('control_flow', (CF,))):
        files = list((output / stage / 'tasks').glob('*/result.json'))
        assert len(files) == 164, (stage, len(files))
        for path in files:
            row = read(path)
            for arm in arms:
                full[arm].update((row['task_id'], str(put))
                                 for put in row.get('arms', {}).get(arm, {}).get('detected_put_ids', []))
    return full


def comparison(base, double, sets):
    before = {EP: hits(base, 'vf3_full', EP), DT: hits(base, 'vf3_full', DT), CF: hits(base, 'cf_concept', CF)}
    before['vf3_union'] = before[EP] | before[DT]
    before['full_union'] = before['vf3_union'] | before[CF]
    after = {**sets, 'vf3_union': sets[EP] | sets[DT], 'full_union': sets[EP] | sets[DT] | sets[CF]}
    assert len(after['full_union']) == double['full_union']
    return [{'arm': arm, 'detected_1x': len(before[arm]), 'detected_2x': len(after[arm]),
             'gain_2x_vs_1x': len(after[arm] - before[arm]), 'loss_2x_vs_1x': len(before[arm] - after[arm]),
             'net': len(after[arm]) - len(before[arm]), 'evaluable_puts': 1345}
            for arm in (EP, DT, CF, 'vf3_union', 'full_union')]


def render(rows):
    labels = {EP: 'EP/BVA', DT: 'DT', CF: 'ControlFlow', 'vf3_union': 'Hợp EP/BVA và DT', 'full_union': 'Hợp ba pha'}
    lines = [r'\subsubsection{Độ nhạy với ngân sách đầu vào}', '',
        'Phép đối chiếu giữ mô hình Qwen, tập 1.345 PUT, số lượt sinh và giới hạn 10.000 token đầu ra mỗi lời gọi. '
        'Ở ngân sách gấp đôi, EP/BVA và DT được yêu cầu tối đa 40 đầu vào mỗi lượt, tương ứng 80 đầu vào mỗi pha sau hai lượt; '
        'ControlFlow giữ tối đa 40 đầu vào LLM cuối thay cho 20. '
        'ControlFlow nhận đầu vào EP/BVA và DT của chính cấu hình đang xét. '
        'Giới hạn sáu nghĩa vụ, 32 lượt rút mẫu Hypothesis mỗi nghĩa vụ và 64 lượt quan sát native được giữ nguyên. '
        'Vì prior của ControlFlow cũng thay đổi, chênh lệch hợp ba pha mô tả tác động của tăng budget trong toàn pipeline.', '',
        r'\begin{table}[!htbp]', r'\centering',
        r'\caption[Ngân sách đầu vào thường và gấp đôi]{Số PUT phát hiện trên cùng 1.345 PUT. Gain và loss tính theo tập PUT của ngân sách gấp đôi so với ngân sách thường.}',
        r'\label{tab:double-input-budget}', r'\small',
        r'\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}lrrrr@{}}', r'\toprule',
        r'Bộ đầu vào & Thường & Gấp đôi & Gain & Loss \\', r'\midrule']
    for row in rows:
        lines.append(f"{labels[row['arm']]} & {row['detected_1x']} & {row['detected_2x']} & {row['gain_2x_vs_1x']} & {row['loss_2x_vs_1x']}" + r' \\')
    lines += [r'\bottomrule', r'\end{tabular*}', r'\end{table}', '',
        'Các mức 20 và 40 đầu vào mỗi lượt là giới hạn yêu cầu, không bảo đảm mô hình sinh đủ đầu vào '
        'hoặc mọi đầu vào đều qua oracle. Kết quả được ghi cùng số input thực tế, số phản hồi chạm token cap '
        'và lượng token sử dụng trong artifact của từng run. Đây là một lần chạy với mỗi budget.', '']
    return '\n'.join(lines)


async def main():
    base_receipt = read(WORKTREE / 'normal_ablation_receipt.json')
    receipt = read(WORKTREE / 'full_double_budget_receipt.json')
    output, base_output = Path(receipt['output_directory']), Path(base_receipt['output_directory'])
    with (output / '.comparison-finalizer.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (output / 'comparison_finalization.json').exists():
            return
        async with get_client() as client:
            while True:
                runs = [await client.read_flow_run(UUID(item['flow_run_id'])) for item in (base_receipt, receipt)]
                finalized = base_output / 'finalization.json'
                if all(run.state.is_completed() for run in runs) and finalized.exists() and read(finalized)['state'] == 'complete':
                    break
                if any(run.state.is_cancelled() for run in runs):
                    return
                await asyncio.sleep(30)
            base, double = read(base_output / 'result_digest.json'), read(output / 'result_digest.json')
            rows = comparison(base, double, double_sets(output))
            (output / 'budget_comparison.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n')
            text = ('So sánh Full 2x với Full 1x trên cùng 1.345 PUT qua base test. '
                    'Gain/loss đếm theo tập PUT, không phải số input; kết quả một lần chạy. '
                    'CF dùng prior của cấu hình tương ứng, token cap/call và sampling không đổi.\n\n'
                    '| Bộ input | 1x | 2x | Gain | Loss | Net |\n|---|---:|---:|---:|---:|---:|\n')
            for row in rows:
                text += f"| {row['arm']} | {row['detected_1x']} | {row['detected_2x']} | {row['gain_2x_vs_1x']} | {row['loss_2x_vs_1x']} | {row['net']:+d} |\n"
            (output / 'COMPARISON.md').write_text(text)
            thesis = ROOT / 'Thesis___Template__Copy_'
            source = thesis / 'chapters/c4/normal_ablation_results.tex'
            original = source.read_text()
            assert '\\label{tab:double-input-budget}' not in original
            shutil.copyfile(source, output / 'thesis_before_budget_comparison.tex')
            source.write_text(original + '\n' + render(rows))
            try:
                with (output / 'thesis_build.log').open('w') as log:
                    await asyncio.to_thread(subprocess.run, [str(ROOT / '.tools/thesis/tectonic'), '--keep-logs', 'thesis.tex'],
                                            cwd=thesis, stdout=log, stderr=log, check=True)
            except BaseException:
                source.write_text(original)
                raise
            shutil.copyfile(thesis / 'thesis.pdf', thesis / 'TranXuanPhong_conceptTesting.pdf')
            for item in (base_receipt, receipt):
                await client.create_artifact(ArtifactCreate(flow_run_id=UUID(item['flow_run_id']),
                    key='full-input-budget-comparison', type='markdown', data=text,
                    description='Full 1x/2x: cùng cohort và token cap; gain/loss theo tập PUT, CF nhận prior cùng budget. 0 model call khi tổng hợp.'))
            (output / 'comparison_finalization.json').write_text(json.dumps({'state': 'complete', 'new_model_calls': 0,
                'thesis': str(thesis / 'thesis.pdf'), 'baseline_flow_run_id': base_receipt['flow_run_id']}))


if __name__ == '__main__':
    asyncio.run(main())
