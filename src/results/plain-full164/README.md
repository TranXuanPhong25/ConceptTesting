# Naive LLM trên HumanEval Full164

Qwen3.5-27B-AWQ sinh 3.026 input qua bộ lọc ban đầu, trong đó 2.910 input qua oracle. Trong 1.465 PUT vượt base test, 1.425 PUT nhận ít nhất một ca bổ sung và 92 PUT có sai khác lặp lại với tham chiếu, trên 30/159 bài đủ điều kiện. Theo quy tắc của khóa luận, 92 PUT gồm 61 sai giá trị, 16 ngoại lệ và 15 quá giờ. Những số này mô tả hành vi quan sát dưới oracle và thời hạn đã dùng. [Run Prefect](http://127.0.0.1:4200/runs/flow-run/067c1abe-8b1a-4249-b613-05a77da126d1)

Các bảng đối sánh của khóa luận giới hạn phép so sánh ở 1.454 PUT qua base test thuộc 157 bài đủ mười lời giải. Trên giao này, Naive LLM phát hiện 90 PUT, gồm 61 sai giá trị, 14 ngoại lệ và 15 quá giờ. Hai phát hiện ngoài giao đều ở HumanEval/32. Phép tính pass@k xét 162 bài đủ mười lời giải, gồm năm bài có toàn bộ PUT trượt base test.

## Tệp dữ liệu

| Đường dẫn | Nội dung |
|---|---|
| `runtime/cohort.json` | 1.634 PUT qua bước lọc mã trên 164 bài, gồm mã nguồn, mã PUT và kết quả base test của cả PUT đạt và trượt |
| `run/tasks/<id>/calls/plain/` | Request, response gốc và usage. Có 159 response, 382.845 token và bốn lỗi parse, trong đó hai phản hồi chạm trần output |
| `run/tasks/<id>/inputs.json` | Đầu vào đã gắn đối số trước oracle, cùng bản ghi đầu vào bị loại ở bước đọc phản hồi |
| `run/tasks/<id>/oracle_valid.json` | Đầu vào mới qua oracle, đáp án tham chiếu và lý do loại |
| `run/tasks/<id>/result.json` và `evaluation/` | Kết quả theo PUT, quan sát ở lượt đầu và checkpoint xác nhận thất bại |
| `run/config_snapshot.json`, `run/modular_manifest.json`, `run/result_digest.json` | Cấu hình sinh/chấm, môi trường của run gốc và số liệu tổng hợp |
| `comparison_puts.json` | Mã task, mã PUT, loại sai khác và nguồn của các lần chấm ConceptTesting và Gemini đã dùng trong đối sánh |
| `runtime/final/` | Snapshot mã chấm, bài HumanEval, contract và mã tham chiếu HumanEval+ v0.1.10 |

HumanEval kèm giấy phép MIT và mã tham chiếu HumanEval+ kèm giấy phép Apache 2.0 trong `runtime/final/data/`. [HumanEval](https://github.com/openai/human-eval) · [EvalPlus](https://github.com/evalplus/evalplus)

## Tính lại từ checkpoint

Chạy từ thư mục này với Python 3.11+.

```bash
sha256sum -c --quiet SHA256SUMS
python3 -B reproduce.py
```

Lệnh tính tổng, pass@1/5/10, và các tập PUT phát hiện chung hoặc riêng từ checkpoint đã lưu. Hai nhóm `failure_types` và `resource_types` dùng quy ước khác nhau. `failure_types` xếp `MemoryError` và `RecursionError` vào ngoại lệ như khóa luận. `resource_types` gộp hai loại ngoại lệ này với timeout.

## Chấm lại các input đã sinh

Trên Linux có Bubblewrap với user namespace, dùng Python 3.11.14 và môi trường riêng. Lệnh chạy lại oracle và PUT bằng snapshot, giữ giới hạn tám giây mỗi input và xác nhận các lần thất bại. Kết quả mới ghi vào thư mục riêng. CPU và tải của máy có thể ảnh hưởng nhóm quá giờ.

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
package_dir=$(pwd)
replay_parent=$(mktemp -d)
PYTHONPATH="$package_dir/runtime" .venv/bin/python -P -B -m final.src.modular.rescore \
  --source-run "$package_dir/run" \
  --cohort "$package_dir/runtime/cohort.json" \
  --artifacts "$replay_parent/rescore"
```

Đối chiếu `rescore/modular_summary.json` và `rescore/rescore_metrics.json` với `run/result_digest.json` và kết quả của `reproduce.py`. Việc chấm lại từ input đã lưu dùng CPU và không gọi LLM. Request gốc giữ prompt, seed và budget cho người cần khảo sát lại bước sinh, vốn có thể cho phản hồi khác khi thay môi trường phục vụ.
