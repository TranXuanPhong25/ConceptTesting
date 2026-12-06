"""Add the saved predicate-measurement ablation result to the thesis after evaluation."""
import asyncio
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
from uuid import UUID

from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import ArtifactCreate
from final.src.orchestration.normal_ablation_finalize import ROOT, WORKTREE, CF, read


async def main():
    receipt = read(WORKTREE / 'cf_predicate_ablation_receipt.json')
    budget = read(WORKTREE / 'full_double_budget_receipt.json')
    output = Path(receipt['output_directory'])
    with (output / '.thesis-finalizer.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (output / 'thesis_finalization.json').exists():
            return
        async with get_client() as client:
            while True:
                run = await client.read_flow_run(UUID(receipt['flow_run_id']))
                ready = Path(budget['output_directory']) / 'comparison_finalization.json'
                if run.state.is_completed() and ready.exists() and read(ready)['state'] == 'complete':
                    break
                if run.state.is_cancelled():
                    return
                await asyncio.sleep(30)
            result = read(output / 'result_digest.json')
            comparison = result['predicate_comparison']
            current = result['variants']['cf_concept_no_predicate']
            baseline = read(Path(read(output / 'config_snapshot.json')['baseline_output']) / 'result_digest.json')
            original = baseline['variants']['cf_concept_no_sampling']
            lines = [r'\subsubsection{Tác động của phép đo predicate trong ControlFlow}', '',
                'Đối chứng này giữ concept nghĩa vụ, cùng prior EP/BVA full và DT full, hai lượt sinh '
                'và phản hồi dấu vết C1/C2. Cả hai nhánh đều tắt sampling và giữ tối đa 20 đầu vào LLM cuối. '
                'Nhánh không đo vẫn đưa biểu thức predicate vào lời nhắc, nhưng không đánh giá biểu thức '
                'trên các đầu vào để chọn nghĩa vụ hoặc ứng viên. Propose và các construct có request '
                'giống hệt được dùng lại; chỉ request construct thay đổi mới được gọi lại mô hình.', '',
                r'\begin{table}[!htbp]', r'\centering',
                r'\caption[Đối chứng đo predicate của ControlFlow]{Hai nhánh có concept, không sampling trên 1.345 PUT, cùng prior full cố định.}',
                r'\label{tab:cf-predicate-measurement}', r'\small',
                r'\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}lrrr@{}}', r'\toprule',
                r'Phép đo predicate & CF đứng riêng & Thêm ngoài prior & Hợp ba pha \\', r'\midrule']
            for label, row in [('Có đo', original), ('Không đo', current)]:
                lines.append(f"{label} & {len(row['arms'][CF]['detected_puts'])} & {len(row['additional_to_full_vf3'])} & {row['vf3_cf_union']}" + r' \\')
            lines += [r'\bottomrule', r'\end{tabular*}', r'\end{table}', '',
                'Phép đo predicate có thể ảnh hưởng danh sách nghĩa vụ chuyển sang lượt dựng và cách chọn '
                'ứng viên cuối. Vì vậy, đối chứng xét toàn bộ tác dụng của bước đo trong cùng cấu hình '
                'không sampling. Kết quả mô tả một lần chạy trên tập PUT này.', '']
            source = ROOT / 'Thesis___Template__Copy_/chapters/c4/normal_ablation_results.tex'
            previous = source.read_text()
            assert '\\label{tab:cf-predicate-measurement}' not in previous
            shutil.copyfile(source, output / 'thesis_before_predicate_ablation.tex')
            source.write_text(previous + '\n' + '\n'.join(lines))
            thesis = ROOT / 'Thesis___Template__Copy_'
            try:
                with (output / 'thesis_build.log').open('w') as log:
                    await asyncio.to_thread(subprocess.run, [str(ROOT / '.tools/thesis/tectonic'), '--keep-logs', 'thesis.tex'],
                                            cwd=thesis, stdout=log, stderr=log, check=True)
            except BaseException:
                source.write_text(previous)
                raise
            shutil.copyfile(thesis / 'thesis.pdf', thesis / 'TranXuanPhong_conceptTesting.pdf')
            note = f"Đã cập nhật bảng ablation đo predicate của CF vào khóa luận và build PDF. Cùng prior xác nhận {comparison['prior_tasks_verified']}/163 task, không gọi model khi tổng hợp."
            await client.create_artifact(ArtifactCreate(flow_run_id=UUID(receipt['flow_run_id']), key='cf-predicate-thesis-update', type='markdown', data=note))
            (output / 'thesis_finalization.json').write_text(json.dumps({'state': 'complete', 'new_model_calls': 0}))


if __name__ == '__main__':
    asyncio.run(main())
