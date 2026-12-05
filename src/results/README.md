# Dữ liệu thực nghiệm

## Recovery parser Naive MBPP+

Run [naive_mbpp_parser_recovered_20261205](naive_mbpp_parser_recovered_20261205/REPORT.md)
khôi phục response Naive Qwen và GLM đã lưu, sau đó chấm trên tập PUT nguồn và
tập DeepSeek độc lập. [Trạng thái](naive_mbpp_parser_recovered_20261205/status.json)
và [cấu hình](naive_mbpp_parser_recovered_20261205/config_snapshot.json) được lưu
cùng checkpoint. Cả ba stage đã hoàn tất 378/378 bài, không phát sinh model call
hoặc token mới.

| Bộ ca Naive sau recovery | PUT nguồn phân biệt AST | Mẫu PUT DeepSeek | Thêm so với bản cũ, nguồn / DeepSeek |
|---|---:|---:|---:|
| Qwen | 798/2.359 | 690/3.151 | +11 / +15 |
| GLM | 868/2.681 | 850/3.151 | +102 / +93 |

Cả bốn phép đối chiếu có loss bằng 0. Đầu vào qua oracle là 5.543 của Qwen và
3.544 của GLM. [comparison.json](naive_mbpp_parser_recovered_20261205/comparison.json)
ghi gain/loss, phần giao với ConceptTesting và pass@k. Report giải thích các
trường hợp trống ca còn lại và giới hạn oracle MBPP+. Các bản ghi model call và
usage được kế thừa từ run gốc. Khóa luận đã cập nhật baseline sau recovery. Theo
đơn vị PUT phân biệt AST dùng trong bảng tổng quan, hai bộ ca Naive phát hiện
606/2.207 PUT DeepSeek với Qwen và 726/2.207 PUT với GLM. Các số mẫu DeepSeek trong
bảng trên dùng đủ 10 mẫu/bài, cùng dữ liệu để tính pass@k.

Các cohort mặc định chứa mã PUT và verdict của base tests. Kết quả bộ test tăng cường EvalPlus còn pending.

| Cohort | Task | Tổng PUT | Pass base tests | Bộ base test |
|---|---:|---:|---:|---|
| [HumanEval+](cohort_he-py.json) | 164 | 1.450 | 1.345 | HumanEval gốc |
| [MBPP+](cohort_mbpp-py.json) | 378 | 3.279 | 2.561 | MBPP+ v0.2.0 public tests |

[Flint trên HumanEval+](cohort_flint_he-py.json) có 1.476 PUT trên 164/164 task. Base tests và EvalPlus còn pending.

[Kết quả Naive LLM trên HumanEval Full164](plain-full164/README.md) lưu dữ liệu và checkpoint của đợt đối chiếu đã dùng trong khóa luận.

## Bản đóng gói để đưa lên Git

[Thư mục archives](archives/README.md) chứa các ZIP độc lập và `manifest.json`
ghi tên file, dung lượng, số file và SHA-256. ZIP giữ cấu trúc `src/results/...`,
bao gồm cohort, input/output, model calls, usage, kết quả evaluation, feedback
hit/miss/unknown và runtime snapshot có sẵn khi đóng gói. Ngày 04/12/2026 đã
khôi phục đủ 138 ZIP từ backup gốc trước lần lược diagnostic; ZIP, manifest và
README trong `archives/` giữ nguyên byte của bản gốc, checksum đã được đối chiếu.
Dữ liệu nguồn vẫn giữ local; `.gitignore` tránh thêm file thô mới vào Git.

Ngày 05/12/2026 đã bổ sung hai ZIP của
`naive_mbpp_parser_recovered_20261205` vào cùng manifest, đưa tổng số lên
140 ZIP. Report và checkpoint recovery nằm trong hai part mới. Các ZIP lịch sử
được đối chiếu checksum sau khi bổ sung.

Đây là artifact lịch sử tại thời điểm đóng gói, không phải kết quả chạy bằng
source hiện hành. Replay kết quả dùng source hiện tại, chỉ đọc artifact đã sinh;
không cần runtime snapshot hoặc request cũ. Tiếp tục generation/evaluation là
thao tác riêng, chưa kiểm resume end-to-end.

Sau khi giải nén, chọn thư mục stage có `tasks/*/result.json`:

```bash
python -m src.modular.run --mode replay --artifacts /duong/dan/run/vf3
python -m src.modular.run --mode replay --artifacts /duong/dan/run/control_flow
```

Replay chỉ tổng hợp các verdict đã lưu, không gọi model hoặc chạy lại oracle/PUT.
Task chưa có result thì chưa có kết quả để tổng hợp; yêu cầu task đó bằng
`--task-ids` sẽ báo thiếu artifact.
Tên ZIP, số file, dung lượng và checksum nằm trong `archives/manifest.json`.

Giải nén toàn bộ bằng Python standard library, chạy từ repo root:

```python
from pathlib import Path
from zipfile import ZipFile

for archive in sorted(Path("src/results/archives").glob("*.zip")):
    with ZipFile(archive) as handle:
        handle.extractall("restored")
```

Kết quả ở `restored/src/results/`. Có thể giải nén riêng bất kỳ ZIP nào; các part
là ZIP độc lập, không cần ghép file. Giải nén vào thư mục trống để giữ dữ liệu
local hiện có. Bản đóng gói bỏ log, PID, lock và `__pycache__`; credential và URL
ngrok nếu có được che trong bản sao, danh sách file thay đổi nằm trong manifest.
Không chạy lại experiment/evaluation và không đổi trạng thái run khi đóng gói.
