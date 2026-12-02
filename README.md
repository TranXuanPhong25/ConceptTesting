# ConceptTesting

ConceptTesting sinh thêm đầu vào kiểm thử cho các lời giải Python đã vượt qua bộ test cơ sở của HumanEval và MBPP+. Mỗi lời giải được kiểm thử gọi là **PUT** (*program under test*). Pipeline dùng phân lớp tương đương và giá trị biên (EP/BVA), bảng quyết định (DT) hoặc luồng điều khiển (ControlFlow) để chọn input. Oracle chạy chương trình tham chiếu để lấy đáp án. Scorer so sánh từng PUT với đáp án đó và chạy xác nhận khi thấy sai khác.

[Cài đặt](#cài-đặt) · [Triển khai](#triển-khai-trên-máy-linux) · [Demo](#demo-từ-checkpoint-có-sẵn) · [Chạy với model](#chạy-thử-một-task-với-model) · [Cây src để review](#cây-src-để-review) · [Tài liệu PDF](references/)

## Cài đặt

Dùng Linux, Python 3.11 và `uv`. Bubblewrap (`bwrap`) tạo sandbox chạy mã Python của PUT. Graphviz và các gói build phục vụ `python-graphs` khi cài thành phần phân tích đồ thị. Trên Ubuntu/Debian, chạy các lệnh sau từ tài khoản có quyền cài gói hệ thống.

```bash
sudo apt-get update
sudo apt-get install -y git bubblewrap graphviz libgraphviz-dev pkg-config build-essential pipx
pipx install uv
export PATH="$HOME/.local/bin:$PATH"
```

Nếu đã có `uv`, bắt đầu từ bước lấy mã. Các lệnh còn lại trong README chạy từ thư mục gốc của repo.

```bash
git clone https://github.com/TranXuanPhong25/ConceptTesting.git
cd ConceptTesting
uv python install 3.11
uv venv --python 3.11 final/.venv
source final/.venv/bin/activate
uv pip install -r src/runtime/requirements.txt \
  'coverage==7.17.0' 'beniget==0.5.1' 'hypothesis==6.170.14' \
  'allpairspy==2.5.1' 'python-graphs==1.2.3' 'evalplus==0.3.1' scipy 'pytest>=9'
python -m src.modular.run --help
```

## Triển khai trên máy Linux

Cài repo và virtualenv trên máy sẽ thực hiện benchmark. Giao diện vận hành là CLI. Tiến trình đọc dataset trong `src/data/`, đọc cohort do người chạy chọn và ghi artifact vào thư mục truyền qua `--artifacts`. Khi mở phiên shell mới, vào repo và kích hoạt lại môi trường. Dùng tài khoản thường có quyền ghi thư mục kết quả.

```bash
source final/.venv/bin/activate
mkdir -p final/out
python -m pytest -q \
  src/modular/tests/test_input_type_admission.py::test_wrong_declared_types_never_reach_reference_oracle \
  src/modular/tests/test_control_flow.py::test_native_trace_preserves_source_and_checks_domain \
  final/tests/test_runtime_safety.py::test_random_base_inputs_and_signature_binding_are_reproducible
```

Các test này kiểm tra kiểu input trước oracle, thực thi trong sandbox và tái lập theo seed. Nếu test báo `bwrap` không tạo được namespace, kiểm tra chính sách user namespace của host hoặc container trước khi chạy PUT.

**Kiểm tra cả các tích hợp tùy chọn.** Bộ test đầy đủ kiểm tra cả SDK Vertex AI và Pynguin. Cài SDK vào môi trường chính và Pynguin vào virtualenv riêng để hai nhóm dependency độc lập. Lệnh cuối chạy các test phần mềm.

```bash
uv pip install --python final/.venv/bin/python -r src/runtime/requirements.txt 'langchain-google-vertexai>=3.2.4,<4'
uv venv --python 3.11 final/.venv_pynguin
uv pip install --python final/.venv_pynguin/bin/python -r src/pynguin-requirements.txt
final/.venv/bin/python -m pytest -q
```

## Demo từ checkpoint có sẵn

Có thể kiểm tra kết quả ngay sau khi cài bằng lệnh sau. Chế độ `replay` chỉ đọc các file đã lưu, nên demo chạy được khi chưa cấu hình model hoặc API key.

```bash
python -m src.modular.run --mode replay --artifacts src/results/plain-full164/run
```

Với bộ Plain trên HumanEval, CLI in JSON sau.

```json
{
  "mode": "replay",
  "scored_tasks": 164,
  "arms": {
    "plain": {
      "valid_inputs": 2910,
      "detected": 92,
      "tasks_detected": 30,
      "tested_base_pass": 1425
    }
  }
}
```

Trong 164 bản ghi task, có 2.910 input qua oracle. Có 1.425 PUT đã vượt base test và nhận ít nhất một input bổ sung. Trong số đó, 92 PUT thuộc 30 task có sai khác được xác nhận. Có thể tra input trong `run/tasks/<id>/oracle_valid.json`, sau đó đối chiếu kết quả từng PUT trong `result.json` và `evaluation/`. [Dữ liệu và cách tính lại](src/results/plain-full164/README.md)

## Chạy thử một task với model

Ví dụ dưới đây dùng endpoint Qwen tương thích OpenAI đang phục vụ model `qwen3.5-27b-awq`. Đặt `FINAL_BASE_URL` thành URL API của endpoint, gồm phần `/v1`. Nếu endpoint yêu cầu xác thực, nạp `FINAL_API_KEY` qua môi trường riêng. Với cấu hình nghiên cứu local đã có sẵn, dùng `source scripts/research_env.sh`. Một checkout mới chỉ có các file cấu hình mẫu. [Mẫu môi trường](scripts/research_env.example.sh)

```bash
export FINAL_BASE_URL='http://127.0.0.1:8000/v1'
run_dir="final/out/demo-he0-$(date +%Y%m%d-%H%M%S)"
python -m src.modular.run --mode run \
  --dataset he-py --cohort src/results/cohort_he-py.json \
  --task-ids HumanEval/0 --arms plain --input-budget 3 \
  --model-backend qwen --model-name qwen3.5-27b-awq \
  --artifacts "$run_dir"
python -m src.modular.run --mode replay --artifacts "$run_dir"
```

Lệnh đầu thực sự gọi model và chấm PUT cho một task. `--input-budget 3` yêu cầu tối đa ba input cho arm Plain. Số input được chấp nhận và số PUT có sai khác phụ thuộc phản hồi model và kết quả thực thi. Thư mục run chứa `status.json`, `modular_manifest.json`, các checkpoint theo task và `modular_summary.json` khi pipeline hoàn tất. Với MBPP+, chọn `--dataset mbpp-py`, `--cohort src/results/cohort_mbpp-py.json` và một ID dạng `MBPP/<id>`.

Để dùng đúng chuỗi **EP/BVA + DT → ControlFlow**, CLI riêng tách bước chuẩn bị khỏi bước thực thi. Ví dụ này chuẩn bị **toàn bộ cohort HumanEval**. Xem số task, tổng PUT và giới hạn model call theo stage trong `config_snapshot.json` trước khi quyết định chạy.

```bash
sequence_dir="final/out/vf3-cf-he-$(date +%Y%m%d-%H%M%S)"
python -m src.benchmarks.vf3_control_flow "$sequence_dir" \
  --prepare --dataset he-py --model-backend openrouter --model-name deepseek/deepseek-v4-flash
python -m json.tool "$sequence_dir/config_snapshot.json"
```

Khi chủ động chạy, nạp `OPENROUTER_API_KEY` vào môi trường rồi gọi `python -m src.benchmarks.vf3_control_flow "$sequence_dir"`. CLI sử dụng snapshot của run, ghi tiến độ và checkpoint vào thư mục đã chọn. [Cấu hình backend mẫu](scripts/openrouter_env.example.sh)

## Cây src để review

Đọc từ `modular/run.py` đến `modular/pipeline.py` để theo một task từ cohort đến kết quả. Cây dưới đây nhóm các file theo đường chạy. Các file `__init__.py` thông thường, từng test case và nội dung từng checkpoint được lược khỏi cây.

```text
src/
├── benchmarks/                      Định dạng bài, nguồn PUT và CLI theo benchmark
│   ├── datasets.py                  Đọc HumanEval/MBPP+ đã ghim theo đúng schema và task ID
│   ├── PUT_generation.py             Sinh PUT theo lượt, chạy base test và ghi cohort
│   ├── adapt_humaneval.py            Sinh completion độc lập theo định dạng HumanEval
│   ├── run.py, pipeline.py           Preview/chuẩn bị snapshot và nối benchmark với pipeline chung
│   ├── vf3_control_flow.py           Chuyển input VF3 sang ControlFlow trước khi chấm hai stage
│   ├── language_runtime.py           Chuẩn bị lời gọi có kiểu và giới hạn thực thi
│   ├── python_worker.py              Worker benchmark chạy trong Bubblewrap
│   ├── mbpp_pynguin.py               Chấm cohort MBPP+ với kết quả Pynguin đã lưu
│   └── tests/                       Kiểm tra loader, CLI, snapshot và pipeline benchmark
├── modular/                         Các bước sinh, lọc, chấm và tổng hợp
│   ├── run.py, pipeline.py           Đọc tham số CLI, chọn task/arm, thực hiện các stage đúng thứ tự
│   ├── context.py, arm_names.py      Truyền dữ liệu của task, tên arm và giới hạn theo phương pháp
│   ├── cohort.py                    Nạp tập PUT, truy xuất base calls và đếm usage đã ghi
│   ├── input_preparation.py         Chọn PUT đã pass base test và kiểm tra độ dài prompt
│   ├── input_prompts.py             Dựng prompt từ đặc tả, mã PUT và ví dụ đã có
│   ├── call_builder.py              Gắn đối số theo chữ ký hàm, nhận diện các lời gọi trùng
│   ├── input_contract.py            Kiểm tra literal và cấu trúc bản ghi input
│   ├── response_json.py             Đọc phản hồi, phục hồi bản ghi đủ dữ liệu khi phần đuôi bị cắt
│   ├── calls.py, artifacts.py        Đọc/ghi request, response và checkpoint trong cùng run
│   ├── generators/                  base.py định nghĩa giao diện, methods.py chạy arm, frozen.py đọc input cũ
│   ├── plain/                       Baseline sinh input trực tiếp từ prompt
│   ├── common/                      input_method.py giải mã phản hồi, predicates.py giới hạn phép đo,
│   │                                membership.py tổng hợp số input khớp từng tập
│   ├── black_box/
│   │   ├── ep_bva.py                Mô hình lớp tương đương và biên, nhắm lỗi xử lý ở hai phía ngưỡng
│   │   ├── decision_table.py        Biểu diễn tổ hợp điều kiện và hành động, nhắm nhánh quy tắc bị bỏ sót
│   │   ├── vf3_hybrid.py            Điều phối hai lượt lập danh mục và bổ sung input
│   │   ├── vf3_hybrid_schema.py     Ràng buộc cấu trúc phản hồi lượt đầu
│   │   ├── catalogue.py             Kiểm tra lớp, biên, luật rồi đo trên input
│   │   ├── catalogue_response.py    Đọc hợp đồng danh mục trong phản hồi model
│   │   └── catalogue_membership.py  Đo input thực sự thuộc lớp/luật nào
│   ├── control_flow/
│   │   ├── analysis.py, arm.py      Tìm dòng/nhánh chưa quan sát, dùng trace hướng dẫn lượt sau
│   │   ├── prompts.py, schema.py    Dựng yêu cầu và kiểm tra concept model trả về
│   │   └── tool_inputs.py, parallel_runner.py   Nạp input công cụ đã lưu và chạy các task song song
│   ├── spec_obligation/             evidence.py thu bằng chứng, prompts.py dựng yêu cầu,
│   │                                schema.py và arm.py xử lý nghĩa vụ kiểm thử và input ứng viên
│   ├── tool_sampling/               constructors.py lấy mẫu, ledger.py giữ dấu vết ứng viên,
│   │                                membership.py và predicate_worker.py đo predicate trong sandbox
│   ├── pynguin/                     config.py và adapter.py cấu hình công cụ, runner.py và
│   │                                extraction.py chạy cách ly rồi lấy đối số từ test sinh được
│   ├── references.py                Chọn chương trình tham chiếu ứng với task
│   ├── reference_oracle.py          Lọc input theo miền, bỏ base duplicate, lấy expected từ tham chiếu
│   ├── put_evaluation.py            Chạy PUT và xác nhận lại các lần fail, error, timeout
│   ├── detection_kinds.py           Phân biệt sai giá trị, exception và giới hạn tài nguyên
│   ├── reporting.py, catalogue_reporting.py    Tổng hợp theo task, PUT và mức phủ danh mục
│   ├── rescore.py                   Chấm lại từ input đã lưu
│   └── tests/                       Fixture cho admission, oracle, trace, checkpoint và replay
├── models/
│   ├── __init__.py, core_model.py   Chọn backend và định nghĩa kiểu response, lỗi
│   ├── model.py                     Qwen/vLLM, giới hạn context, streaming và timeout
│   ├── openrouter.py, vertex.py     Adapter provider và các tham số request
│   └── environment.py, checkpoint.py   Nạp cấu hình riêng, lưu attempt/response để retry đúng call
├── runtime/
│   ├── contracts.py                 Chuẩn hóa lời gọi và bản ghi test trước thực thi
│   ├── execution.py, worker.py      Tạo sandbox, kiểm tra miền và chạy oracle/PUT với timeout
│   ├── artifacts.py                 Ghi JSON nguyên tử và kiểm tra file đầu ra của sandbox
│   ├── snapshot.py                  Đóng gói đúng source và dataset cho worker của run
│   └── requirements.txt             Phiên bản thư viện transport và parser
├── scripts/
│   ├── generate_puts.py, build_evalplus_cohorts.py  CLI sinh và sàng lọc cohort
│   ├── run_v2_cf.py, test_random_pipeline.py       Các đường chạy thử có gọi model
│   ├── evaluate_saved.py            Chấm input đã lưu bằng oracle và PUT
│   ├── union_results.py, evaluate_input_union.py   Tổng hợp và kiểm tra bằng chứng chấm đã lưu
│   ├── export_humaneval_tests.py    Xuất input/expected thành hàm check(candidate)
│   ├── package_results.py           Đóng gói artifact thành ZIP
│   └── _formatting.py               Đọc kết quả theo task và trình bày bảng terminal
├── data/                            Đề bài, contract, bản tham chiếu, dataset MBPP+ và license
├── results/                         Cohort và checkpoint đi kèm demo
└── pynguin-requirements.txt         Phiên bản Pynguin cho môi trường riêng
```

| Khi review | File nên mở | Sai sót cần đối chiếu |
|---|---|---|
| Model sinh input thiếu đối số hoặc truyền sai kiểu | [call_builder.py](src/modular/call_builder.py), [input_contract.py](src/modular/input_contract.py) | Một lời gọi chỉ được giữ nếu gắn được vào chữ ký và qua kiểm tra literal/kiểu tương ứng. |
| Input ngoài miền hoặc trùng bộ base | [reference_oracle.py](src/modular/reference_oracle.py) | Đọc lý do loại trong `oracle_valid.json` trước khi tính số input bổ sung. |
| Một lần timeout hoặc exception làm tăng số phát hiện | [put_evaluation.py](src/modular/put_evaluation.py), [detection_kinds.py](src/modular/detection_kinds.py) | Kiểm tra checkpoint xác nhận và tách lỗi tài nguyên khỏi sai giá trị khi diễn giải. |
| Một PUT sai trên nhiều input bị đếm nhiều lần | [reporting.py](src/modular/reporting.py), [union_results.py](src/scripts/union_results.py) | Đối chiếu ID theo task và PUT khi lấy hợp. Mẫu số ở đây là số PUT. |
| Mã PUT treo hoặc truy cập tài nguyên host | [execution.py](src/runtime/execution.py), [worker.py](src/runtime/worker.py) | Kiểm tra namespace, mount, timeout và giới hạn tài nguyên ở đường thực thi. |

## Bố cục repository và tài liệu

- [src/](src/) chứa chương trình, dataset và demo. [src/modular/ARTIFACTS.md](src/modular/ARTIFACTS.md) giải thích các file của một run.
- [references/](references/) chứa tài liệu tham khảo PDF và nguồn xuất bản.
- [Nguồn khóa luận](Thesis___Template__Copy_/README.md) trình bày phương pháp và kết quả đối sánh. Ví dụ HumanEval/125 ở Chương 4 dùng checkpoint trên máy thực nghiệm. Tra input `a\tb` của ControlFlow trong `oracle_valid.json`, rồi đối chiếu hai lần chấm PUT 4. Tham chiếu trả `['a', 'b']`, còn PUT trả `1`.
