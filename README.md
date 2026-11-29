# ConceptTesting

ConceptTesting bổ sung test cho các lời giải Python đã vượt base test của HumanEval và MBPP. EP/BVA, DT và ControlFlow hướng dẫn LLM chọn input. Hệ thống chốt input, chạy cài đặt tham chiếu và xác nhận sai khác lặp lại trên từng chương trình được kiểm thử.

## Cài đặt và kiểm tra

Cần Git, uv và Linux có Bubblewrap (`bwrap`) với hỗ trợ user namespace. Với Ubuntu hoặc Debian, cài Bubblewrap bằng `sudo apt install bubblewrap`.

```bash
git clone https://github.com/TranXuanPhong25/ConceptTesting.git
cd ConceptTesting
uv venv --python 3.11 final/.venv
uv pip install --python final/.venv/bin/python -r final/src/runtime/requirements.txt \
  'coverage==7.17.0' 'beniget==0.5.1' 'hypothesis==6.170.14' 'evalplus==0.3.1' 'scipy' 'pytest>=9'
```

Từ thư mục gốc, chạy các kiểm tra về gắn kiểu, gộp input và trace. Các kiểm tra này dùng dữ liệu nhỏ trong repo và chạy trên máy.

```bash
final/.venv/bin/python -m pytest -q \
  final/src/modular/tests/test_input_type_admission.py \
  final/src/modular/tests/test_input_union.py \
  final/src/modular/tests/test_control_flow.py::test_native_trace_preserves_source_and_checks_domain \
  final/tests/test_runtime_safety.py::test_random_base_inputs_and_signature_binding_are_reproducible
```

## Giao diện chạy và demo

```bash
uv venv --python 3.11 final/.venv_orchestration
uv pip install --python final/.venv_orchestration/bin/python -r final/src/orchestration/requirements.txt
final/.venv_orchestration/bin/python -m final.src.orchestration.service start
```

Mở giao diện [Prefect local](http://127.0.0.1:4200/deployments). Dùng `preview_only=true` để xem cấu hình và ngân sách. Lần chạy thực cần đường dẫn bộ PUT và endpoint model được cấu hình. Mẫu biến môi trường dùng cho các backend nằm trong [scripts](scripts/), còn tham số chạy được mô tả trong [hướng dẫn Prefect](final/src/orchestration/README.md). Bộ dữ liệu và provenance nằm ở [final/data](final/data/benchmarks/SOURCES.json).

Nếu dùng Gemini qua Vertex AI, cài thêm `uv pip install --python final/.venv/bin/python 'langchain-google-vertexai>=3.2.4,<4'` và cấu hình thông tin xác thực theo hướng dẫn Prefect.

Ví dụ ở [Chương 4 của khóa luận](Thesis___Template__Copy_/thesis.pdf) dùng các bản ghi thực thi đã lưu trên máy thực nghiệm. Với HumanEval/125, mở bản ghi task 125, tìm input `a\tb` đến từ ControlFlow trong `oracle_valid.json` rồi tra PUT 4 trong `result.json` và hai bản ghi chấm. Tham chiếu trả `['a', 'b']`. PUT trả `1` ở cả hai lượt. Các tệp kết quả chạy nằm dưới `final/out/` trên máy thực nghiệm.

## Mã nguồn và báo cáo

- [Mô-đun chuẩn bị context và sinh input](final/src/modular/stages/)
- [EP/BVA và DT](final/src/modular/black_box/) · [ControlFlow](final/src/modular/control_flow/)
- [Pipeline điều phối các stage](final/src/modular/pipeline.py)
- [Nguồn LaTeX và cách biên dịch](Thesis___Template__Copy_/README.md)
- [Dữ liệu và cách tái lập kết quả Naive LLM trên HumanEval](src/results/README.md)
