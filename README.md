# ConceptTesting

ConceptTesting sinh thêm đầu vào kiểm thử cho các lời giải Python đã vượt qua bộ test cơ sở của HumanEval và MBPP+. Mỗi lời giải được kiểm thử gọi là **PUT** (*program under test*). Pipeline dùng phân lớp tương đương và giá trị biên (EP/BVA), bảng quyết định (DT) hoặc luồng điều khiển (ControlFlow) để chọn input. Oracle chạy chương trình tham chiếu để lấy đáp án. Scorer so sánh từng PUT với đáp án đó và chạy xác nhận khi thấy sai khác.

[Cài đặt](#cài-đặt) · [Triển khai](#triển-khai-trên-máy-linux) · [Demo](#demo-từ-checkpoint-có-sẵn) · [Chạy với model](#chạy-thử-một-task-với-model) · [Thực nghiệm khóa luận](#tái-hiện-các-bảng-kết-quả-trong-khóa-luận) · [Cây src để review](#cây-src-để-review) · [Tài liệu PDF](references/)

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
uv venv --python 3.11 .venv
source .venv/bin/activate
uv pip install -r src/runtime/requirements.txt \
  'coverage==7.17.0' 'beniget==0.5.1' 'hypothesis==6.170.14' \
  'allpairspy==2.5.1' 'python-graphs==1.2.3' 'evalplus==0.3.1' scipy 'pytest>=9'
python -m src.modular.run --help
```

## Triển khai trên máy Linux

Cài repo và virtualenv trên máy sẽ thực hiện benchmark. Giao diện vận hành là CLI. Tiến trình đọc dataset trong `src/data/`, đọc cohort do người chạy chọn và ghi artifact vào thư mục truyền qua `--artifacts`. Khi mở phiên shell mới, vào repo và kích hoạt lại môi trường. Dùng tài khoản thường có quyền ghi thư mục kết quả.

```bash
source .venv/bin/activate
mkdir -p src/results/runs
python -m pytest -q \
  src/modular/tests/test_input_type_admission.py::test_wrong_declared_types_never_reach_reference_oracle \
  src/modular/tests/test_control_flow.py::test_native_trace_preserves_source_and_checks_domain \
  src/tests/test_runtime_safety.py::test_random_base_inputs_and_signature_binding_are_reproducible
```

Các test này kiểm tra kiểu input trước oracle, thực thi trong sandbox và tái lập theo seed. Nếu test báo `bwrap` không tạo được namespace, kiểm tra chính sách user namespace của host hoặc container trước khi chạy PUT.

**Kiểm tra cả các tích hợp tùy chọn.** Bộ test đầy đủ kiểm tra cả SDK Vertex AI và Pynguin. Cài SDK vào môi trường chính và Pynguin vào virtualenv riêng để hai nhóm dependency độc lập. Lệnh cuối chạy các test phần mềm.

```bash
uv pip install --python .venv/bin/python -r src/runtime/requirements.txt 'langchain-google-vertexai>=3.2.4,<4'
uv venv --python 3.11 .venv_pynguin
uv pip install --python .venv_pynguin/bin/python -r src/pynguin-requirements.txt
.venv/bin/python -m pytest -q
```

## Demo từ checkpoint có sẵn

Kết quả, cohort và demo được tải từ Drive; `src/results/` chỉ lưu local và không được Git track. Sau khi cài, tải bundle rồi replay theo lệnh dưới. Chế độ `replay` dùng source hiện tại để tổng hợp `tasks/*/result.json` đã lưu; không cần runtime snapshot, request cũ, model hoặc API key. Nó không chạy lại generation, oracle hay PUT. Với ZIP đã giải nén, trỏ `--artifacts` tới thư mục stage có `tasks/`, chẳng hạn `vf3/` hoặc `control_flow/`.

```bash
python3 -m src.scripts.download_results --output restored
python -m src.modular.run --mode replay --artifacts restored/src/results/plain-full164/run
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

Trong 164 bản ghi task, có 2.910 input qua oracle. Có 1.425 PUT đã vượt base test và nhận ít nhất một input bổ sung. Trong số đó, 92 PUT thuộc 30 task có sai khác được xác nhận. Dữ liệu demo nằm ở `restored/src/results/plain-full164/`. Có thể tra input trong `run/tasks/<id>/oracle_valid.json`, sau đó đối chiếu kết quả từng PUT trong `result.json` và `evaluation/`.

## Chạy thử một task với model

Ví dụ dưới đây dùng endpoint Qwen tương thích OpenAI đang phục vụ model `qwen3.5-27b-awq`. Đặt `FINAL_BASE_URL` thành URL API của endpoint, gồm phần `/v1`. Nếu endpoint yêu cầu xác thực, nạp `FINAL_API_KEY` qua môi trường riêng. Với cấu hình nghiên cứu local đã có sẵn, dùng `source scripts/research_env.sh`. Một checkout mới chỉ có các file cấu hình mẫu. [Mẫu môi trường](scripts/research_env.example.sh)

```bash
export FINAL_BASE_URL='http://127.0.0.1:8000/v1'
run_dir="src/results/runs/demo-he0-$(date +%Y%m%d-%H%M%S)"
python -m src.modular.run --mode run \
  --dataset he-py --cohort restored/src/results/cohort_he-py.json \
  --task-ids HumanEval/0 --arms plain --input-budget 3 \
  --model-backend qwen --model-name qwen3.5-27b-awq \
  --artifacts "$run_dir"
python -m src.modular.run --mode replay --artifacts "$run_dir"
```

Lệnh đầu thực sự gọi model và chấm PUT cho một task. `--input-budget 3` yêu cầu tối đa ba input cho arm Plain. Số input được chấp nhận và số PUT có sai khác phụ thuộc phản hồi model và kết quả thực thi. Thư mục run chứa `status.json`, `modular_manifest.json`, các checkpoint theo task và `modular_summary.json` khi pipeline hoàn tất. Với MBPP+, chọn `--dataset mbpp-py`, `--cohort restored/src/results/cohort_mbpp-py.json` và một ID dạng `MBPP/<id>`.

Để dùng đúng chuỗi **EP/BVA + DT → ControlFlow**, CLI riêng tách bước chuẩn bị khỏi bước thực thi. Ví dụ này chuẩn bị **toàn bộ cohort HumanEval**. Xem số task, tổng PUT và giới hạn model call theo stage trong `config_snapshot.json` trước khi quyết định chạy.

```bash
sequence_dir="src/results/runs/vf3-cf-he-$(date +%Y%m%d-%H%M%S)"
python -m src.benchmarks.vf3_control_flow "$sequence_dir" \
  --prepare --dataset he-py --model-backend openrouter --model-name deepseek/deepseek-v4-flash
python -m json.tool "$sequence_dir/config_snapshot.json"
```

Khi chủ động chạy, nạp `OPENROUTER_API_KEY` vào môi trường rồi gọi `python -m src.benchmarks.vf3_control_flow "$sequence_dir"`. CLI sử dụng snapshot của run, ghi tiến độ và checkpoint vào thư mục đã chọn. [Cấu hình backend mẫu](scripts/openrouter_env.example.sh)

## Tái hiện các bảng kết quả trong khóa luận

[reproduce_thesis.py](src/scripts/reproduce_thesis.py) gom các bước tổng hợp thành CLI. Chạy từ repo root với Python 3.11 trở lên. Lệnh đọc cohort, `tasks/<id>/result.json`, input qua oracle và hai lượt xác nhận đã lưu để tính lại bảng. Có thể chạy bằng Python standard library trước khi cài dependency của pipeline.

Source map mặc định và bundle `concepttesting-results-20261205.zip` tái hiện **snapshot kết quả ngày 05/12**. Các run MBPP+ với contract mới và kết quả nhận ngày 06/12 chưa được đưa vào source map này. Vì vậy số liệu và nhãn bảng dưới đây thuộc snapshot đó; chưa dùng chúng để đối chiếu toàn bộ bản khóa luận mới nhất.

Nếu vừa clone repo, tải bundle theo mục bên dưới trước và thêm `--data-root restored` vào các lệnh tổng hợp. Các lệnh không có tùy chọn này đọc cây artifact local trên máy thực nghiệm.

```bash
python3 -m src.scripts.reproduce_thesis --table all \
  --output "src/results/runs/thesis-tables-$(date +%Y%m%d-%H%M%S)"
```

Thư mục output mới có `REPORT.md` chứa các bảng, `results.json` chứa số liệu máy đọc được và `thesis_sources.json` ghi toàn bộ nguồn. Tên bảng bám các label trong [c4_chapter.tex](Thesis___Template__Copy_/chapters/c4/c4_chapter.tex) và [benchmark_scores.tex](Thesis___Template__Copy_/chapters/c4/benchmark_scores.tex). Mỗi lệnh sau in riêng nhóm bảng ra terminal.

| Kết quả trong khóa luận | Lệnh tính lại |
|---|---|
| Quy mô cohort và thất bại ở base test — `tab:base-screen`, `tab:put-screening-detail` | `python3 -m src.scripts.reproduce_thesis --table cohorts` |
| Phát hiện trên PUT nguồn và DeepSeek — `tab:overall-comparison` | `python3 -m src.scripts.reproduce_thesis --table overall` |
| Phần giao/riêng với Naive trên HE/MBPP+ — `tab:naive-overlap`, `tab:naive-overlap-mbpp` | `python3 -m src.scripts.reproduce_thesis --table overlap` |
| CrossHair/Pynguin so với CT khi chuyển bộ test Qwen sang DeepSeek — `tab:pynguin-input-stages` | `python3 -m src.scripts.reproduce_thesis --table tools` |
| pass@1/5/10, số bài phát hiện và số bài còn mẫu vượt — `tab:before-after-passk` | `python3 -m src.scripts.reproduce_thesis --table passk` |
| Input/PUT từng pha và hợp hai pha, loại sai khác, bỏ pha — `tab:criteria-he`, `tab:criteria-mbpp`, `tab:phase-detection-kinds`, `tab:omit-phase` | `python3 -m src.scripts.reproduce_thesis --table phases` |

Có thể thêm `--json` vào một lệnh để in JSON hoặc `--output <thư-mục-mới>` để lưu cả Markdown và JSON. Report dùng field `base_pass` làm mẫu số PUT. `valid_inputs` đếm input phân biệt trong từng task, `tested_puts` đếm PUT nhận input, còn `tasks_detected` đếm task có ít nhất một PUT phát hiện. SG/NL/QTG tương ứng sai lệch giá trị, ngoại lệ và quá thời gian. `mixed` ghi các cặp thất bại khác loại nếu có.

### Code tính metric và cách chạy riêng

Một entry point dùng chung cho các nhóm bảng. `--table all` tính tất cả; chọn một giá trị khác chỉ tính nhóm được chọn. Download, replay và rescore có lệnh riêng, không được thực thi bởi `reproduce_thesis`.

| Metric | Code trực tiếp tính | Lệnh/field đầu ra |
|---|---|---|
| Số PUT phát hiện và tỷ lệ trên PUT vượt base test | `SavedResults.cohort()`, `SavedResults.suite()` và `detection_row()` trong [reproduce_thesis.py](src/scripts/reproduce_thesis.py) | `--table overall`: `source_detected`, `source_base`, `source_percent` và các field `deepseek_*` |
| Từng loại sai khác SG/NL/QTG | `counts_by_kind()` trong [reproduce_thesis.py](src/scripts/reproduce_thesis.py), đọc hai lượt quan sát bằng `evaluation_observations()` trong [detection_kinds.py](src/modular/detection_kinds.py) | `--table overlap`: mỗi nhóm giao/riêng có `SG`, `NL`, `QTG`, `mixed`, `total`; `--table phases`: các field đó trong `phase_kinds` |
| pass@1, pass@5, pass@10 | Nhánh `selected == 'passk'` của `make_tables()` trong [reproduce_thesis.py](src/scripts/reproduce_thesis.py) | `--table passk`: `pass@1`, `pass@5`, `pass@10`, `selected_suite`, `tasks_detected`, `tasks_surviving` |
| Input/PUT theo pha và số PUT mất khi bỏ pha | Nhánh `selected == 'phases'` của `make_tables()` trong [reproduce_thesis.py](src/scripts/reproduce_thesis.py) | `--table phases`: `phases`, `phase_kinds`, `omit_phases` |

Sau khi tải bundle vào `restored/`, có thể chạy từng nhóm độc lập:

```bash
# Chỉ pass@k
python3 -m src.scripts.reproduce_thesis --data-root restored --table passk --json

# Giao/riêng với Naive, tách SG/NL/QTG trong từng nhóm
python3 -m src.scripts.reproduce_thesis --data-root restored --table overlap --json

# Từng pha: số input/PUT, SG/NL/QTG và bỏ pha
python3 -m src.scripts.reproduce_thesis --data-root restored --table phases --json
```

Tỷ lệ phát hiện tính bằng `100 × số PUT phát hiện / số PUT vượt base test` sau lọc AST. Khi phân loại, một PUT chỉ được đếm một lần trong mỗi nhóm: ưu tiên SG (hai lượt cùng `fail`), rồi NL (cùng `error`), rồi QTG (cùng `timeout`); hai lượt thất bại khác loại ghi `mixed`. Replay, rescore, cross-evaluation và CLI tái hiện đều dùng `observation_kind()` trong `detection_kinds.py`. Mọi exception, kể cả `MemoryError` và `RecursionError`, thuộc NL. Để giữ schema JSON cũ, `wrong_value` tương ứng SG, `crash` tương ứng NL, `resource` chỉ còn timeout/timeout (QTG); `mixed` ghi hai lượt thất bại khác loại. `non_resource` giữ công thức `total - resource`, nên có thể gồm cả `mixed`.

pass@k dùng công thức trung bình trên các task của `1 − C(n − c, k) / C(n, k)`, với `n = 10` mẫu gốc và `c` là số mẫu còn vượt bộ kiểm thử sau khi trừ các PUT phát hiện. Giữ cả mẫu trùng và mẫu lỗi, chọn một suite đại diện cho mỗi phương pháp bằng số phát hiện raw lớn nhất và dùng suite đó cho cả ba giá trị k. Kết quả CLI xuất theo phần trăm. Các đường evaluation khác dùng hàm tổng quát `pass_at_k()` trong [adapt_humaneval.py](src/benchmarks/adapt_humaneval.py), trả tỷ lệ từ 0 đến 1.

### Tải bộ artifact từ Google Drive

Bundle dùng để chia sẻ có tên `concepttesting-results-20261205.zip`, dung lượng **671.582.874 byte** (khoảng 672 MB). File gồm 140 ZIP lịch sử và 72.156 file artifact bổ sung để bộ lệnh tái hiện có đủ cohort, input, verdict và checkpoint xác nhận. SHA-256 của bundle được lưu trong [results_download.json](src/scripts/results_download.json).

Bộ kết quả đã được upload lên [Google Drive](https://drive.google.com/file/d/1Al26XSxIRMQjvZbinzxAWqr-KIwV2fxF/view). Lệnh dưới tải về cache, kiểm kích thước/SHA-256 rồi khôi phục các ZIP và bổ sung artifact mới vào cây `restored/`. `uvx` đi kèm `uv` được dùng để chạy `gdown` phiên bản 5.2.0 cho link Drive. Link cần cho phép người chạy tải file.

```bash
python3 -m src.scripts.download_results --output restored
python3 -m src.scripts.reproduce_thesis --data-root restored --table all
```

Một bản bundle đã tải đúng checksum sẽ được dùng lại. Thư mục khôi phục mặc định nằm riêng ở `restored/`; các source map dùng đường dẫn tương đối từ root này. Có thể tải lại theo cùng lệnh nếu lần tải trước bị ngắt. Link Drive đã được lưu trong index. Lệnh trên tự dùng link này.

[prepare_results_upload.py](src/scripts/prepare_results_upload.py) tạo lại một bundle từ ZIP đã có và các artifact được `thesis_sources.json` tham chiếu. Lệnh cần một output mới và chỉ đọc dữ liệu nguồn.

```bash
python3 -m src.scripts.prepare_results_upload --output src/results/runs/results-upload-new
```

Đã thử tải file thật từ Drive và xác nhận SHA-256 khớp. Bản gốc trên máy thực nghiệm nằm ở `final/out/results_drive_20261205/concepttesting-results-20261205.zip`. Artifact bổ sung được chép sau khi giải nén các ZIP lịch sử để các verdict mới nhất của đúng run được dùng khi tổng hợp. Bản gốc của các ZIP được giữ nguyên trong bundle.

### Tải từ Drive rồi chấm lại trên DeepSeek ở máy khác

[evaluate_deepseek_from_drive.py](src/scripts/evaluate_deepseek_from_drive.py) tải bundle,
kiểm kích thước/SHA-256, lấy các bộ input đã được oracle nguồn chấp nhận rồi thực thi
trên cohort DeepSeek trong bundle. Không gọi model hoặc sinh PUT/input mới. Máy chạy
cần Linux, Python 3.11, các dependency ở mục cài đặt và `bwrap` tạo được namespace;
container Vast chặn namespace không chạy được bước chấm này.

```bash
python -m src.scripts.evaluate_deepseek_from_drive \
  --dataset mbpp-py --suites mbpp_glm_naive mbpp_glm_ct \
  --data-root restored --output src/results/deepseek-mbpp-evaluation \
  --workers 4
```

Script sẽ hỏi client dán link Google Drive của **file bundle**; có thể truyền thẳng
`--url 'https://drive.google.com/file/d/FILE_ID/view'`. Đây phải là bundle theo format
`prepare_results_upload.py`, không phải link folder hoặc một ZIP tùy ý. Index mặc định
`src/scripts/results_download.json` chỉ khớp bundle lịch sử hiện có. Bundle mới phải
đi kèm index checksum của nó (`--index /path/results_download.json`) và source map
tương ứng nếu đường dẫn run thay đổi (`--source-map /path/thesis_sources.json`).
Các run MBPP+ có contract mới mở ngày 05/12 chưa được tự thêm vào bundle lịch sử.
Nếu nhận ZIP qua Tailscale/scp, dùng `--bundle /path/bundle.zip` thay `--url`;
script kiểm kích thước/SHA-256 theo index rồi khôi phục như bản tải từ Drive.

Chọn `--dataset he-py` với các suite như `he_glm_naive`, `he_glm_ct` để chấm HumanEval.
Các tên `mbpp_qwen_naive`, `mbpp_qwen_ct`, `mbpp_qwen_crosshair`, `mbpp_qwen_pynguin`
cũng có trong [source map](src/scripts/thesis_sources.json). ConceptTesting gộp input
các pha của chính nó; mỗi suite và mỗi tool được báo riêng.

Thêm `--prepare-only` nếu chỉ muốn tải và freeze, chưa chạy oracle/PUT. Sau đó bỏ cờ
này và chạy lại cùng lệnh để chấm. Nếu bị ngắt, dùng lại đúng lệnh và output để resume;
script giữ checkpoint, snapshot code/data và cấu hình đã ghim, không tải lại bundle.
Thay suite, dataset hoặc số worker cần một output mới.

Nếu đã có đủ checkpoint nhưng guard expected dừng do Python 3.12 cộng float khác
Python 3.11, dùng `--check-expected` của `cross_evaluate_saved` để xem giá trị lệch.
Thêm `--finalize-saved` vào lệnh Drive cũ để chỉ tổng hợp checkpoint: kiểm hash
runtime/input/config như khi resume, kiểm đủ kết quả và quan sát PUT, chấp nhận
hai giá trị float hữu hạn liền nhau (1 ULP). Mismatch khác vẫn bị chặn. Không chạy
lại oracle/PUT hoặc sửa snapshot; report ghi số mismatch, quy tắc và hash code
tổng hợp trong `saved_finalization.json`. Verdict giữ expected tính lại trên máy
evaluation, cùng scorer đã đóng băng. Để tái hiện cùng môi trường nguồn, dùng
Python 3.11 cho run mới.

Kết quả nằm ở `OUTPUT/REPORT.md` và `OUTPUT/result_digest.json`: raw và AST phát hiện
trên số PUT vượt base, input qua oracle, pass@1/5/10 giữ đủ 10 mẫu gốc mỗi bài, cùng
số input bị loại. `OUTPUT/evaluation/status.json` ghi tiến độ. Runtime hiện hành được
đóng băng khi chuẩn bị, gồm contract MBPP+ mới; do đó đây là **đánh giá lại bộ input**,
không phải replay verdict lịch sử. `atol` và special comparator MBPP hiện chưa khớp
hoàn toàn EvalPlus; script ghi rõ policy này trong report và không sửa artifact nguồn.

### File nào tạo ra từng kết quả

[thesis_sources.json](src/scripts/thesis_sources.json) ghi đường dẫn cụ thể, arm và cohort cho từng bộ kiểm thử. Field `cohorts` chọn tập PUT, `suites` chọn `directory` và `arms` của các run, `overall` ghép phép đối sánh nguồn–đích, còn `passk_candidates` xác định các bộ tham gia chọn đại diện cho bảng pass@k. In toàn bộ ánh xạ bằng lệnh sau.

```bash
python3 -m src.scripts.reproduce_thesis --list-sources
```

| Nhóm artifact | File/thư mục local của snapshot 05/12 |
|---|---|
| CT HumanEval Qwen | `src/results/4x4Strat/vf3_control_flow_he-py_35ce674c-29f1-4187-ac63-5321fbd7561e/{vf3,control_flow}/tasks/` |
| CT HumanEval GLM | `src/results/4x4Strat/vf3_control_flow_he-py_233ea45e-4f9a-47ef-9a99-b0d9476bd56d/{vf3,control_flow}/tasks/` |
| CT MBPP+ Qwen | `src/results/4x4Strat/vf3_control_flow_mbpp-py_6dce567e-5a0e-4e0d-8d33-906c2461eb2c/{vf3,control_flow}/tasks/` |
| CT MBPP+ GLM | `src/results/4x4Strat/vf3_control_flow_mbpp-py_ac58a1ad-96ff-4f56-8e82-db82a1a4b2b2/{vf3,control_flow}/tasks/` |
| Naive HumanEval Qwen | `final/out/plain_4x4_ae60d6d8-a4ac-49b7-9881-ffe8cf673b54/tasks/` |
| Naive HumanEval GLM | `src/results/4x4Strat/plain_he-py_8c348def-4fbc-4ccd-a2d8-5523ff839805_recovered/tasks/` |
| Naive MBPP+ sau recovery parser | `src/results/naive_mbpp_parser_recovered_20261205/{qwen,glm}/tasks/` |
| Naive FullQuota HumanEval Qwen | `src/results/naive_qwen_he_fill_quota_recovered_20261204/tasks/` |
| Naive FullQuota HumanEval GLM | `src/results/naive_glm_he_fill_quota_prepared_20261204/tasks/` |
| Tool sinh trên Qwen | `final/out/two_tools_qwen_4x4_he_prepared_20261204/qwen_4x4_he/tasks/` và `final/out/two_tools_qwen_4x4_mbpp_20261204/qwen_4x4_mbpp/tasks/` |
| Cohort DeepSeek độc lập | `final/out/deepseek_v4_flash_iid_he_20261203/cohort_he-py.json` và `final/out/deepseek_v4_flash_iid_mbpp_20261203/cohort_mbpp-py.json` |
| CT và Naive HumanEval chuyển sang DeepSeek | `final/out/cross_eval_all_on_deepseek_he_20261203/tasks/` |
| CT MBPP+ chuyển sang DeepSeek | `final/out/cross_eval_ct_on_deepseek_mbpp_20261203/tasks/` |
| Naive MBPP+ recovery chuyển sang DeepSeek | `src/results/naive_mbpp_parser_recovered_20261205/deepseek/tasks/` |
| FullQuota chuyển sang DeepSeek | `src/results/cross_eval_fullquota_on_deepseek_he_20261205/tasks/` |
| Tool Qwen chuyển sang DeepSeek | `src/results/cross_eval_qwen_tools_on_deepseek_{he,mbpp}_20261204/tasks/` |

Các run đầy đủ và hai cohort GLM đã có trong bundle Drive. Dùng lệnh download phía trên để khôi phục artifact theo source map. Có thể giải nén/copy chúng vào một cây thư mục riêng rồi truyền root của cây đó, hoặc sửa một bản sao source map để trỏ tới các file đã nhận.

```bash
python3 -m src.scripts.reproduce_thesis --data-root /duong/dan/restored --table all
python3 -m src.scripts.reproduce_thesis --sources /duong/dan/thesis_sources.json --table overall
```

CLI dừng và chỉ rõ file khi thiếu một task. Output cũ được bảo vệ bằng yêu cầu thư mục output mới. Các lệnh tổng hợp có 0 model call mới và 0 lượt chạy oracle/PUT mới.

### Quy tắc đếm cần giữ để khớp bảng

- Các bảng đếm PUT dùng đại diện xuất hiện đầu tiên cho mỗi AST trong từng task, tính bằng `ast.dump(ast.parse(code), include_attributes=False)`. Mẫu số nguồn sau lọc AST là 1.272/1.255 PUT trên HumanEval và 2.359/2.681 PUT trên MBPP+, theo thứ tự Qwen/GLM. DeepSeek có 1.190/2.207 PUT phân biệt qua base test.
- Bảng quy mô và pass@k trên DeepSeek giữ đủ 10 mẫu/task, kể cả bản trùng và lỗi cú pháp. Mẫu số raw là 1.598/3.151 PUT qua base test trên 164/378 task. Một bộ đại diện được chọn cho từng nhóm phương pháp bằng số mẫu phát hiện lớn nhất và dùng chung cho cả ba giá trị k.
- Phần giao ConceptTesting/Naive dùng loại sai khác của ConceptTesting. Phân loại đọc quan sát qua [evaluation_observations()](src/modular/detection_kinds.py), ưu tiên hai lượt cùng `fail`, rồi cùng `error`, rồi cùng `timeout`.
- Bỏ EP/BVA hoặc DT ở RQ2 là phép bỏ input sau khi đã sinh xong các pha. Input CF được giữ từ run đầy đủ.
- Naive MBPP+ hiện dùng các run parser-recovery ngày 05/12. Các verdict raw và report trước recovery thuộc phiên bản dữ liệu trước đó. Demo Plain 92 PUT ở đầu README cũng dùng cohort Full164 cũ.

Với snapshot trong bundle 05/12, `--table overall` phải có CT/Naive lần lượt **128/60**, **175/146**, **1.171/798**, **1.179/868 PUT** trên các tập nguồn HE Qwen, HE GLM, MBPP+ Qwen, MBPP+ GLM. `--table passk` phải chọn GLM ConceptTesting và GLM Naive trên cả hai benchmark, CrossHair trên HumanEval, Pynguin DYNAMOSA trên MBPP+. pass@1/5/10 của CT GLM trong snapshot này là **88,35/93,86/94,51%** trên HumanEval và **54,15/66,26/69,84%** trên MBPP+.

### Replay từng run và rescore input đã sinh

**Replay** tổng hợp verdict đang lưu. Ví dụ sau đọc stage VF3 và ControlFlow của Qwen HumanEval. Kết quả replay là số PUT raw theo ID của run gốc, còn các bảng khóa luận dùng bước lọc AST trong `reproduce_thesis`.

```bash
ct=restored/src/results/4x4Strat/vf3_control_flow_he-py_35ce674c-29f1-4187-ac63-5321fbd7561e
python -m src.modular.run --mode replay --artifacts "$ct/vf3"
python -m src.modular.run --mode replay --artifacts "$ct/control_flow"
```

Đã kiểm replay trên 22 thư mục run/stage được source map tham chiếu, chặn lời gọi model/native trong phép kiểm và xác nhận các file verdict giữ nguyên byte. Biên bản kiểm nằm local ở `final/review/thesis_replay_rescore_20261205/replay_checks.json`.

**Rescore** chạy lại oracle và PUT trên input đã sinh. [rescore_thesis.py](src/scripts/rescore_thesis.py) chuẩn bị input và cohort của một suite trong source map, rồi gọi [rescore.py](src/modular/rescore.py). Bước chuẩn bị xử lý cả stage lịch sử thiếu manifest cấp run. Khi nguồn có `inputs.json`, các input trước oracle được giữ để lọc lại. Khi chỉ còn `oracle_valid.json`, bản chuẩn bị lấy các lời gọi đã được oracle cũ chấp nhận và ghi rõ phạm vi đó trong `preparation.json`.

Ví dụ chuẩn bị toàn bộ ba arm CT Qwen HumanEval vào output mới. Lệnh có `--prepare` ghi cohort, manifest và input để xem trước.

```bash
rescore_dir="src/results/runs/rescore-he-qwen-$(date +%Y%m%d-%H%M%S)"
python -m src.scripts.rescore_thesis "$rescore_dir" --prepare --suite he_qwen_ct --data-root restored
python -m json.tool "$rescore_dir/preparation.json"
```

Khi chủ động chạy lại oracle/PUT, dùng lệnh tiếp theo. Sau khi hoàn tất, replay đọc kết quả mới. Rescore dùng timeout 8 giây/input, seed 271828 cộng task index và `confirm_first_failures`, ghi kết quả vào `evaluation/` trong output đã chuẩn bị.

```bash
python -m src.scripts.rescore_thesis "$rescore_dir"
python -m src.modular.run --mode replay --artifacts "$rescore_dir/evaluation"
```

Các suite khác gồm `he_glm_ct`, `mbpp_qwen_ct`, `mbpp_glm_ct`, `he_qwen_naive`, `mbpp_glm_naive`, `he_qwen_crosshair`, `mbpp_qwen_pynguin` và các ID hậu tố `_deepseek` trong `thesis_sources.json`. Rescore CT gộp các arm đã chọn trước khi chạy oracle và loại trùng input. Runtime và oracle lấy từ source hiện tại. Kết quả có thể khác checkpoint lịch sử do thay đổi evaluator, chuẩn hóa input hoặc tải máy ảnh hưởng timeout. Trạng thái chuẩn bị được kiểm ở tác vụ này, còn evaluation benchmark mới chờ người chạy gọi lệnh thực thi.

### Script sinh và chấm dữ liệu gốc

| Bước cần chạy lại | Entry point hiện có và cấu hình đối chiếu |
|---|---|
| Sinh PUT theo lô rồi base test | [generate_puts.py](src/scripts/generate_puts.py), dùng [PUT_generation.py](src/benchmarks/PUT_generation.py), tối đa 4 candidate/lượt, 4 lượt/task, mục tiêu 9 PUT |
| Sinh CT và chấm trên cohort nguồn | [vf3_control_flow.py](src/benchmarks/vf3_control_flow.py), cấu hình trong `config_snapshot.json` của run CT |
| Sinh Naive tối đa 20 input/task | [modular/run.py](src/modular/run.py) với `--arms plain --input-budget 20` |
| Naive FullQuota | [run_matched_plain.py](src/scripts/run_matched_plain.py), quota từ input LLM trước oracle của CT, đọc `input_quotas.json` và `config_snapshot.json` của run |
| Recovery Naive MBPP+ | [recover_saved_plain.py](src/scripts/recover_saved_plain.py), đọc lại response và lưu input cứu được trước bước chấm |
| Chấm bộ test đã sinh trên cohort khác | [cross_evaluate_saved.py](src/scripts/cross_evaluate_saved.py), đọc `config_snapshot.json` của run đánh giá chéo |
| CrossHair/Pynguin DYNAMOSA | `run.py`, `tool_generation.py`, `tool_worker.py`, `pytest_worker.py` trong hai thư mục `final/out/two_tools_qwen_4x4_*_20261204/` ở bảng nguồn |

Các đường dẫn `final/out/...` trong source map là tên artifact lịch sử bên trong cây đã khôi phục, ví dụ `restored/final/out/...`. Source chạy hiện tại nằm trong `src/`, test ở `src/tests/`, output mới mặc định ở `src/results/runs/`. Toàn bộ `src/results/` và `restored/` được ignore; clone mới cần tải bundle trước khi dùng cohort/demo. CLI mặc định đọc cohort từ `restored/src/results/`; có thể truyền `--cohort` để chọn file khác.

Nhánh `control_flow_4tool` đọc artifact tại `src/results/tools/{humaneval,mbpp}/` hoặc đường dẫn được chọn bằng `--tool-runs-dir`. Artifact công cụ được cung cấp riêng. CLI `src.modular.control_flow.parallel_runner` yêu cầu `--mbpp-candidates <file.jsonl>` khi chọn MBPP. CLI EvalPlus khi chuẩn bị run yêu cầu `--cohort-he <file.json> --cohort-mbpp <file.json>` để chọn rõ hai cohort.

Các bước generation hoặc chấm mới dùng model/tool/CPU thực sự. Để nhận đúng các số đã in trong khóa luận, dùng CLI tổng hợp ở trên với checkpoint gốc. Sinh lại model có thể tạo bộ input khác, và việc chấm lại timeout phụ thuộc tải máy.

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
│   │   ├── vf3_hybrid.py            Điều phối hai lượt, đo membership và gửi feedback hit/miss/unknown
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
│   ├── detection_kinds.py           Phân biệt sai giá trị, exception, timeout và mixed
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
│   ├── reproduce_thesis.py, thesis_sources.json   Lệnh tái tính từng bảng và ánh xạ artifact nguồn
│   ├── rescore_thesis.py           Chuẩn bị input/cohort từng suite và chạy lại evaluator
│   ├── download_results.py, results_download.json   Tải bundle và kiểm SHA-256
│   ├── prepare_results_upload.py   Gom ZIP lịch sử và bổ sung artifact phục vụ tái hiện
│   ├── run_v2_cf.py, test_random_pipeline.py       Các đường chạy thử có gọi model
│   ├── rerun_control_flow.py      Chạy lại CF từ VF3 đã lưu, tùy chọn cohort lọc AST
│   ├── run_matched_plain.py       Baseline Plain theo quota input LLM của từng task
│   ├── evaluate_saved.py            Chấm input đã lưu bằng oracle và PUT
│   ├── union_results.py, evaluate_input_union.py   Tổng hợp và kiểm tra bằng chứng chấm đã lưu
│   ├── export_humaneval_tests.py    Xuất input/expected thành hàm check(candidate)
│   ├── package_results.py           Đóng gói artifact thành ZIP
│   └── _formatting.py               Đọc kết quả theo task và trình bày bảng terminal
├── tests/                           Kiểm tra CLI, sandbox, download, replay và rescore
├── data/                            Đề bài, contract, bản tham chiếu, dataset MBPP+ và license
├── results/                         Output, cache và checkpoint local, không được Git track
└── pynguin-requirements.txt         Phiên bản Pynguin cho môi trường riêng
```

| Khi review | File nên mở | Sai sót cần đối chiếu |
|---|---|---|
| Model sinh input thiếu đối số hoặc truyền sai kiểu | [call_builder.py](src/modular/call_builder.py), [input_contract.py](src/modular/input_contract.py) | Một lời gọi chỉ được giữ nếu gắn được vào chữ ký và qua kiểm tra literal/kiểu tương ứng. |
| Input ngoài miền hoặc trùng bộ base | [reference_oracle.py](src/modular/reference_oracle.py) | Đọc lý do loại trong `oracle_valid.json` trước khi tính số input bổ sung. |
| Một lần timeout hoặc exception làm tăng số phát hiện | [put_evaluation.py](src/modular/put_evaluation.py), [detection_kinds.py](src/modular/detection_kinds.py) | Kiểm tra checkpoint xác nhận và phân biệt sai giá trị, exception, timeout và mixed. |
| Một PUT sai trên nhiều input bị đếm nhiều lần | [reporting.py](src/modular/reporting.py), [union_results.py](src/scripts/union_results.py) | Đối chiếu ID theo task và PUT khi lấy hợp. Mẫu số ở đây là số PUT. |
| Mã PUT treo hoặc truy cập tài nguyên host | [execution.py](src/runtime/execution.py), [worker.py](src/runtime/worker.py) | Kiểm tra namespace, mount, timeout và giới hạn tài nguyên ở đường thực thi. |

## Bố cục repository và tài liệu

- [src/](src/) chứa chương trình, dataset và demo. Một run lưu cấu hình trong `config_snapshot.json`, input qua oracle trong `tasks/<id>/oracle_valid.json`, verdict trong `tasks/<id>/result.json` và các lượt chấm trong `tasks/<id>/evaluation/`.
- [references/](references/) chứa tài liệu tham khảo PDF và nguồn xuất bản.
- [Nguồn khóa luận](Thesis___Template__Copy_/thesis.tex) trình bày phương pháp và kết quả đối sánh. Ví dụ HumanEval/125 ở Chương 3 dùng checkpoint trên máy thực nghiệm. Tra input `b\ta` của ControlFlow trong `oracle_valid.json`, rồi đối chiếu hai lần chấm PUT 0. Tham chiếu trả `['b', 'a']`, còn PUT trả `1`.
