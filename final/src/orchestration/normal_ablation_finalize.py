"""Finalize saved ablation comparisons and the thesis after evaluation completes."""
import asyncio
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
from uuid import UUID

from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import ArtifactCreate

ROOT = Path('/home/phong/dev/ConceptTester')
WORKTREE = Path(__file__).resolve().parents[3]
EP, DT = 'ep_bva_vf3_hybrid', 'decision_table_vf3_hybrid'
CF = 'control_flow_obligation_v1_repair'


def read(path):
    return json.loads(Path(path).read_text())


def hits(result, variant, arm, first=False):
    field = 'first_round_detected_puts' if first else 'detected_puts'
    return set(map(tuple, result['variants'][variant]['arms'][arm][field]))


def compare(result):
    variants = result['variants']
    baseline = hits(result, 'vf3_full', EP) | hits(result, 'vf3_full', DT)
    rows = []
    for arm, off in ((EP, 'ep_no_concept'), (DT, 'dt_no_concept')):
        for first in (True, False):
            full = hits(result, 'vf3_full', arm, first)
            pure = hits(result, off, arm, first)
            rows.append({'arm': arm, 'rounds': 1 if first else 2,
                         'full_detected': len(full), 'no_concept_detected': len(pure),
                         'gain_full_vs_no_concept': len(full - pure),
                         'loss_full_vs_no_concept': len(pure - full), 'net': len(full) - len(pure)})
    unions = []
    for ep_variant in ('vf3_full', 'ep_no_concept'):
        for dt_variant in ('vf3_full', 'dt_no_concept'):
            found = hits(result, ep_variant, EP) | hits(result, dt_variant, DT)
            unions.append({'ep': ep_variant, 'dt': dt_variant, 'detected': len(found),
                           'gain_vs_full': len(found - baseline), 'loss_vs_full': len(baseline - found),
                           'net': len(found) - len(baseline)})
    for variant, values in variants.items():
        for arm, row in values['arms'].items():
            if 'first_round_detected_puts' in row:
                assert hits(result, variant, arm, True) <= hits(result, variant, arm)
    return {'evaluable_puts': 1345, 'pairs': rows, 'unions': unions}


def render_thesis(result, comparison, previous=''):
    lines = [r'\subsubsection{Ablation concept trên Qwen}', r'\label{sec:ablation}', '',
        'Các đối chứng dùng chung tập 1.345 PUT của Qwen đã vượt bộ kiểm thử cơ sở. '
        'Ở EP/BVA và DT, cấu hình không concept giữ hướng dẫn kỹ thuật, ví dụ gợi ý và mã PUT, '
        'nhưng mô hình chỉ trả đầu vào. Cấu hình có concept yêu cầu danh mục cùng đầu vào ở lượt đầu, '
        'rồi đưa các trường của danh mục và đầu vào đã giữ sang lượt hai để mô hình tự rà soát. '
        'Cả hai cấu hình có tối đa 20 đầu vào mỗi lượt, 10.000 token đầu ra mỗi lời gọi và cùng seed. '
        'Kết quả một lượt được lấy từ tập đầu vào lượt đầu của chính run hai lượt, '
        'dựa trên các witness đã chấm; mỗi PUT được đếm một lần.', '',
        r'\begin{table}[!htbp]', r'\centering',
        r'\caption[Ablation concept và số lượt sinh]{Số PUT phát hiện trên 1.345 PUT HumanEval của Qwen. Mỗi pha được xét riêng.}',
        r'\label{tab:ablation}', r'\small',
        r'\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}llrr@{}}', r'\toprule',
        r'Pha & Cấu hình & Một lượt & Hai lượt \\', r'\midrule']
    for label, arm, off in (('EP/BVA', EP, 'ep_no_concept'), ('DT', DT, 'dt_no_concept')):
        for concept, variant in (('Không concept', off), ('Có concept', 'vf3_full')):
            lines.append(f'{label} & {concept} & {len(hits(result, variant, arm, True))} & {len(hits(result, variant, arm))}' + r' \\')
    lines.append(f"Naive LLM & Sinh trực tiếp & {len(hits(result, 'plain_two_rounds', 'plain', True))} & {len(hits(result, 'plain_two_rounds', 'plain'))}" + r' \\')
    lines += [r'\bottomrule', r'\end{tabular*}', r'\end{table}', '',
        'Phép so sánh một lượt với hai lượt đồng thời tăng trần tổng số đầu vào từ 20 lên 40. '
        'Vì vậy, chênh lệch mô tả đóng góp của lượt sinh bổ sung trong ngân sách đã đặt ra. '
        'Phép so sánh có và không concept trong cùng cột giữ nguyên số lượt và trần đầu vào. '
        'Các cấu hình vẫn có thể khác số đầu vào hợp lệ và lượng token thực tế.', '',
        r'\begin{table}[!htbp]', r'\centering',
        r'\caption[Phối hợp EP/BVA và DT]{Số PUT trong hợp hai bộ đầu vào sau hai lượt. Gain/loss so với hợp hai pha có concept.}',
        r'\label{tab:concept-unions}', r'\small',
        r'\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}llrrr@{}}', r'\toprule',
        r'EP/BVA & DT & PUT phát hiện & Gain & Loss \\', r'\midrule']
    for row in comparison['unions']:
        ep = 'Có concept' if row['ep'] == 'vf3_full' else 'Không concept'
        dt = 'Có concept' if row['dt'] == 'vf3_full' else 'Không concept'
        lines.append(f"{ep} & {dt} & {row['detected']} & {row['gain_vs_full']} & {row['loss_vs_full']}" + r' \\')
    lines += [r'\bottomrule', r'\end{tabular*}', r'\end{table}', '',
        'Hai biến thể ControlFlow đều nhận đúng cùng danh sách đầu vào từ EP/BVA có concept và DT có concept. '
        'Cả hai cùng thực hiện lượt đề xuất và lượt dựng, kể cả khi không còn đích C1/C2 chưa phủ. '
        'Biến thể có concept bổ sung nghĩa vụ theo đặc tả. Một đối chứng tiếp theo giữ chính các phản hồi '
        'của biến thể này nhưng tắt lấy mẫu Hypothesis, rồi xử lý và chấm lại các ứng viên LLM. '
        'Các phản hồi được dùng lại ở nhánh tắt sampling không phát sinh lời gọi mô hình mới.', '',
        r'\begin{table}[!htbp]', r'\centering',
        r'\caption[Đối chứng concept và sampling của ControlFlow]{Số PUT phát hiện trên cùng 1.345 PUT. Phát hiện thêm được tính ngoài hợp EP/BVA và DT có concept cố định.}',
        r'\label{tab:cf-concept-ablation}', r'\small',
        r'\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}lrrr@{}}', r'\toprule',
        r'ControlFlow & Đứng riêng & Thêm ngoài hai pha & Hợp ba pha \\', r'\midrule']
    for label, variant in [('Thường', 'cf_regular'), ('Có concept, không sampling', 'cf_concept_no_sampling'),
                           ('Có concept và sampling', 'cf_concept')]:
        row = result['variants'][variant]
        lines.append(f"{label} & {len(hits(result, variant, CF))} & {len(row['additional_to_full_vf3'])} & {row['vf3_cf_union']}" + r' \\')
    lines += [r'\bottomrule', r'\end{tabular*}', r'\end{table}', '',
        'Các số liệu ablation mô tả một lần chạy trên tập PUT này. Đóng góp theo tập PUT và '
        'số đầu vào qua oracle được xét riêng; cùng giới hạn token không đồng nghĩa cùng chi phí thực tế. '
        'Hai bộ đầu vào có concept của EP/BVA và DT được dùng lại từ các checkpoint đã lưu; '
        'các nhánh mới giữ cùng giới hạn prompt, seed, oracle và scorer. '
        'Những bảng đối chiếu đa mô hình ở các mục trước giữ nguyên các bộ kiểm thử và kết quả đã lưu của từng run.', '']
    source = '\n'.join(lines)
    headings = (r'\subsubsection{Độ nhạy với ngân sách đầu vào}',
                r'\subsubsection{Tác động của phép đo predicate trong ControlFlow}')
    starts = [previous.index(heading) for heading in headings if heading in previous]
    if starts:
        source += '\n' + previous[min(starts):]
    return source


def finalize(output):
    result = read(output / 'result_digest.json')
    assert result['evaluable_puts'] == 1345
    assert read(output / 'status.json')['state'] == 'complete'
    priors = {}
    for variant in ('cf_regular', 'cf_concept', 'cf_concept_no_sampling'):
        priors[variant] = {f.parent.name: read(f)['inputs'] for f in (output / variant / 'tasks').glob('*/vf3_prior_inputs.json')}
        assert len(priors[variant]) == 163
    assert priors['cf_regular'] == priors['cf_concept'] == priors['cf_concept_no_sampling']
    comparison = compare(result)
    (output / 'concept_comparisons.json').write_text(json.dumps(comparison, ensure_ascii=False, indent=2) + '\n')
    table = ['| Arm | Lượt | Full | Không concept | Gain của full | Loss của full | Net |',
             '|---|---:|---:|---:|---:|---:|---:|']
    for row in comparison['pairs']:
        table.append(f"| {row['arm']} | {row['rounds']} | {row['full_detected']} | {row['no_concept_detected']} | {row['gain_full_vs_no_concept']} | {row['loss_full_vs_no_concept']} | {row['net']:+d} |")
    text = ('Đã đối chiếu đủ ba nhánh CF: cùng prior ở 163/163 task. '
            'So sánh dưới đây dùng mẫu số 1.345 PUT qua base test; gain/loss là số PUT theo tập, không phải số input.\n\n'
            + '\n'.join(table) + '\n\nCác phép hợp bốn cấu hình EP/BVA–DT nằm trong concept_comparisons.json. '
            'Kết quả một lần chạy; chưa đánh giá nhiều seed. Không gọi model khi tổng hợp.\n')
    (output / 'COMPARISON.md').write_text(text)
    thesis = ROOT / 'Thesis___Template__Copy_'
    chapter = thesis / 'chapters/c4/c4_chapter.tex'
    previous = chapter.read_text()
    marker = '\\subsection{Ablation về lượt sinh, mã PUT và nghĩa vụ theo đặc tả}'
    included = '\\input{chapters/c4/normal_ablation_results}' in previous
    assert included or previous.count(marker) == 1
    shutil.copyfile(chapter, output / 'c4_before_final_ablation.tex')
    section = thesis / 'chapters/c4/normal_ablation_results.tex'
    previous_section = section.read_text() if section.exists() else None
    source = render_thesis(result, comparison, previous_section or '')
    section.write_text(source)
    if not included:
        start = previous.index(marker)
        end = previous.index('\\subsection{Chi phí sinh ca kiểm thử', start)
        chapter.write_text(previous[:start] + '\\input{chapters/c4/normal_ablation_results}\n\n' + previous[end:])
    try:
        with (output / 'thesis_build.log').open('w') as log:
            subprocess.run([str(ROOT / '.tools/thesis/tectonic'), '--keep-logs', 'thesis.tex'],
                           cwd=thesis, stdout=log, stderr=log, check=True)
    except BaseException:
        chapter.write_text(previous)
        if previous_section is None:
            section.unlink(missing_ok=True)
        else:
            section.write_text(previous_section)
        raise
    shutil.copyfile(thesis / 'thesis.pdf', thesis / 'TranXuanPhong_conceptTesting.pdf')
    (output / 'finalization.json').write_text(json.dumps({'state': 'complete', 'prior_tasks_verified': 163,
        'comparison': str(output / 'COMPARISON.md'), 'thesis': str(thesis / 'thesis.pdf'), 'new_model_calls': 0}, indent=2))
    return text


async def main():
    receipt = read(WORKTREE / 'normal_ablation_receipt.json')
    output = Path(receipt['output_directory'])
    identifier = UUID(receipt['flow_run_id'])
    with (output / '.finalizer.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (output / 'finalization.json').exists() and read(output / 'finalization.json')['state'] == 'complete':
            return
        (output / 'finalization.json').write_text(json.dumps({'state': 'pending', 'reason': 'evaluation_running'}))
        async with get_client() as client:
            while True:
                run = await client.read_flow_run(identifier)
                if run.state.is_completed():
                    break
                if run.state.is_final():
                    (output / 'finalization.json').write_text(json.dumps({'state': 'pending', 'reason': run.state.name}))
                    if run.state.is_cancelled():
                        return
                await asyncio.sleep(30)
            try:
                text = await asyncio.to_thread(finalize, output)
            except Exception as error:
                note = f'Chấm đã hoàn tất nhưng tổng hợp/cập nhật khóa luận lỗi {type(error).__name__}; xem log finalizer. Không gọi model mới.'
                await client.create_artifact(ArtifactCreate(flow_run_id=identifier, key='normal-ablation-finalization', type='markdown', data=note))
                raise
            await client.create_artifact(ArtifactCreate(flow_run_id=identifier, key='normal-ablation-comparison-report', type='markdown', data=text,
                description='Gain/loss theo tập PUT và xác nhận prior cố định của ba biến thể CF; 0 model call mới.'))


if __name__ == '__main__':
    asyncio.run(main())
