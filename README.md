# ConceptTesting

ConceptTesting sinh ca kiểm thử bổ sung nhằm nâng cao khả năng phát hiện sai khác cho những lời giải đã vượt qua bộ kiểm thử cơ sở. Giải pháp định hướng LLM sinh đầu vào qua tầng biểu diễn trung gian gọi là **khái niệm** (concept), mô tả các tình huống kiểm thử có khả năng phát hiện sai khác được xây dựng từ đặc tả, mã nguồn và thông tin thực thi theo các tiêu chí kiểm thử phần mềm. Việc tách bước xác định tình huống kiểm thử khỏi bước tạo dữ liệu cụ thể cung cấp các mục tiêu tường minh để mô hình chọn đầu vào và rà soát những trường hợp chưa được xét. Các đầu vào được giữ sau kiểm tra chữ ký hàm, ràng buộc đầu vào (contract) và thực thi chương trình tham chiếu đi kèm đầu ra mong đợi để tạo thành bộ kiểm thử bổ sung.

[Cài đặt](#cài-đặt) · [Triển khai](#triển-khai-trên-máy-linux) · [Demo](#demo-từ-checkpoint-có-sẵn) · [Sinh PUT](#sinh-put-theo-cách-44) · [Chạy với model](#chạy-thử-một-task-với-model) · [Full pipeline](#chạy-toàn-bộ-task-qua-full-pipeline) · [Thực nghiệm khóa luận](#tái-hiện-các-bảng-kết-quả-trong-khóa-luận) · [Bố cục repo](#bố-cục-repository-và-tài-liệu) · [Tài liệu PDF](references/)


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
python3 -m src.scripts.readme setup
source .venv/bin/activate
python -m src.scripts.readme sources
```

[pyproject.toml](pyproject.toml) là nguồn khai báo dependency; [uv.lock](uv.lock) ghim phiên bản cài đặt. Extra `test` cung cấp pytest, extra `vertex` cung cấp SDK Vertex AI. Pynguin giữ môi trường riêng theo `src/pynguin-requirements.txt`. File `src/runtime/requirements.txt` được xuất từ lock, không sửa bằng tay. Khi thay dependency trong pyproject, cập nhật bằng:

```bash
python -m src.scripts.readme lock
```

## Triển khai trên máy Linux

Cài repo và virtualenv trên máy sẽ thực hiện benchmark. Giao diện vận hành là CLI. Tiến trình đọc dataset trong `src/data/`, đọc cohort do người chạy chọn và ghi artifact vào thư mục cấu hình ở đầu `src/scripts/readme.py`. Khi mở phiên shell mới, vào repo và kích hoạt lại môi trường. Dùng tài khoản thường có quyền ghi thư mục kết quả.

```bash
source .venv/bin/activate
python -m src.scripts.readme test_smoke
```

Các test này kiểm tra kiểu input trước oracle, thực thi trong sandbox và tái lập theo seed. Nếu test báo `bwrap` không tạo được namespace, kiểm tra chính sách user namespace của host hoặc container trước khi chạy PUT.

**Kiểm tra cả các tích hợp tùy chọn.** Bộ test đầy đủ kiểm tra cả SDK Vertex AI và Pynguin. Cài SDK vào môi trường chính và Pynguin vào virtualenv riêng để hai nhóm dependency độc lập. Lệnh cuối chạy các test phần mềm.

```bash
python -m src.scripts.readme setup_tools
python -m src.scripts.readme test
```

## Cohort PUT dùng trong khóa luận

Các cohort được gom tại `src/results/cohorts/`, cùng cấp với `src/results/runs/`. Lệnh tải bundle cũng tự tạo các file dưới đây; chạy lại được nếu đã khôi phục bundle trước đó:

```bash
python -m src.scripts.readme download
```

| Cohort | File | Số task |
|---|---|---:|
| HumanEval Qwen | `src/results/cohorts/he_qwen.json` | 164 |
| HumanEval GLM | `src/results/cohorts/he_glm.json` | 164 |
| HumanEval DeepSeek | `src/results/cohorts/he_deepseek.json` | 164 |
| MBPP+ Qwen | `src/results/cohorts/mbpp_qwen.json` | 378 |
| MBPP+ GLM | `src/results/cohorts/mbpp_glm.json` | 378 |
| MBPP+ DeepSeek | `src/results/cohorts/mbpp_deepseek.json` | 378 |

`COHORTS` trong [readme.py](src/scripts/readme.py) trỏ tới thư mục này. Demo và full pipeline mặc định chọn cohort Qwen của benchmark đã cấu hình. Ví dụ chạy pipeline trên PUT DeepSeek HumanEval: đặt `PIPELINE_COHORT = COHORTS / 'he_deepseek.json'`; với MBPP+ chọn `mbpp_deepseek.json` và dataset `mbpp-py`. Đặt `PIPELINE_OUTPUT` sang thư mục run mới rồi prepare trước khi chạy.

Các file cohort tại đây giữ nguyên byte và SHA-256 của nguồn trong bundle, không sinh/chấm lại PUT. Những đường dẫn `final/out/...` trong source map là đường dẫn lịch sử bên trong bundle để kiểm checksum và tái hiện kết quả; khi chọn cohort để chạy mới, dùng các tên ngắn ở trên. Script từ chối ghi đè một cohort đích có nội dung khác nguồn. Cohort vẫn là dữ liệu local đã ignore.

## Demo từ checkpoint có sẵn

Kết quả, cohort và demo được chia sẻ bằng bundle; `src/results/` chỉ lưu local và không được Git track. Nhận bản 06/12 theo mục tải artifact bên dưới rồi khôi phục và replay. Chế độ `replay` dùng source hiện tại để tổng hợp `tasks/*/result.json` đã lưu; không cần runtime snapshot, request cũ, model hoặc API key. Nó không chạy lại generation, oracle hay PUT. Thư mục stage dùng cho replay phải có `tasks/`, chẳng hạn `vf3/` hoặc `control_flow/`.

```bash
python -m src.scripts.readme download
python -m src.scripts.readme demo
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

Trong 164 bản ghi task, có 2.910 input qua oracle. Có 1.425 PUT đã vượt base test và nhận ít nhất một input bổ sung. Trong số đó, 92 PUT thuộc 30 task có sai khác được xác nhận. Dữ liệu demo nằm ở `DATA_ROOT/src/results/plain-full164/`. Có thể tra input trong `run/tasks/<id>/oracle_valid.json`, sau đó đối chiếu kết quả từng PUT trong `result.json` và `evaluation/`.

## Sinh PUT theo cách 4×4

[generate_puts.py](src/scripts/generate_puts.py) sinh lời giải Python (PUT), chạy bộ kiểm thử cơ sở rồi lưu cohort để đưa vào ConceptTesting. Generator dùng chung nằm ở [PUT_generation.py](src/benchmarks/PUT_generation.py): mỗi lượt yêu cầu tối đa **4 candidate**, tối đa **4 model call/task tính cả retry**, dừng khi giữ đủ **9 PUT/task**. Candidate phải qua kiểm tra cấu trúc mã và entry point; giữ cả lời giải trùng, có thể nhận ít hơn 9 PUT nếu hết budget. “4×4” không có nghĩa là giữ 16 PUT/task. Mặc định temperature là 0,9, tối đa 4.072 completion token/call.

Cấu hình ở đầu [readme.py](src/scripts/readme.py): `PUT_GENERATION` chọn dataset, backend, model, số PUT/task, seed và timeout base test; `PUT_OUTPUT` chọn file cohort mới. Mặc định sinh toàn bộ **164 task HumanEval**, tối đa **1.476 PUT**, bằng OpenRouter/DeepSeek V4 Flash. Đổi dataset thành `mbpp-py` để sinh toàn bộ **378 task MBPP+**, tối đa **3.402 PUT**, đồng thời đổi `PUT_OUTPUT` để giữ riêng cohort. Backend/model sinh PUT có thể khác backend/model sinh input trong `PIPELINE`.

Xem trước cấu hình và danh sách task, không gọi model hoặc chạy PUT:

```bash
python -m src.scripts.readme preview_puts
```

Khi chủ động sinh PUT, nạp API key cho backend đã chọn. Với môi trường nghiên cứu local:

```bash
source scripts/research_env.sh
python -m src.scripts.readme generate_puts
```

Lệnh sinh lần lượt từng task rồi chạy base test cho các PUT; terminal có thanh tiến độ riêng cho generation và base tests. Cohort được ghi sau mỗi task vào `PUT_OUTPUT`, mặc định `src/results/runs/put-generation-he/cohort.json`. Mỗi task giữ `programs`, `generated`, `base_pass`, `base_input_keys` và verdict `base` của từng PUT sau khi chấm. Chỉ dùng cohort cho pipeline khi generation và toàn bộ base tests đã hoàn tất; file được tạo giữa generation chưa phải cohort đã chấm xong. Lệnh ngắn từ chối ghi đè cohort đã có.

Để chạy ConceptTesting trên **cohort vừa sinh**, đặt `PIPELINE_COHORT = PUT_OUTPUT`, chọn cùng dataset trong `PIPELINE` và đặt `PIPELINE_OUTPUT` sang thư mục run mới. Sau đó thực hiện hai bước `prepare_pipeline` và `run_pipeline` ở mục full pipeline bên dưới. Nếu để `PIPELINE_COHORT = None`, pipeline tiếp tục dùng cohort có sẵn từ `COHORTS`; không cần sinh PUT mới để replay hay tái hiện kết quả khóa luận.

## Chạy thử một task với model

Ví dụ dưới đây dùng endpoint Qwen tương thích OpenAI đang phục vụ model `qwen3.5-27b-awq`. Đặt `FINAL_BASE_URL` thành URL API của endpoint, gồm phần `/v1`. Nếu endpoint yêu cầu xác thực, nạp `FINAL_API_KEY` qua môi trường riêng. Với cấu hình nghiên cứu local đã có sẵn, dùng `source scripts/research_env.sh`. Một checkout mới chỉ có các file cấu hình mẫu. [Mẫu môi trường](scripts/research_env.example.sh)

```bash
export FINAL_BASE_URL='http://127.0.0.1:8000/v1'
python -m src.scripts.readme run_demo
python -m src.scripts.readme replay_demo
```

Lệnh đầu thực sự gọi model và chấm PUT cho một task. `DEMO` đặt tối đa ba input cho arm Plain trên HumanEval/0. Số input được chấp nhận và số PUT có sai khác phụ thuộc phản hồi model và kết quả thực thi. Thư mục run chứa `status.json`, `modular_manifest.json`, các checkpoint theo task và `modular_summary.json` khi pipeline hoàn tất. Để đổi sang MBPP+, sửa dataset và task trong `DEMO`; cohort tương ứng được chọn từ `COHORTS`.

## Chạy toàn bộ task qua full pipeline

Chuỗi đầy đủ là **EP/BVA + DT → ControlFlow → oracle → chấm PUT**. Mặc định `PIPELINE` trong [readme.py](src/scripts/readme.py) chọn toàn bộ **164 task HumanEval**, backend OpenRouter và model `deepseek/deepseek-v4-flash`; task không có PUT vượt base được skip. Để chạy **378 task MBPP+**, đổi `PIPELINE['dataset']` thành `mbpp-py` và đặt `PIPELINE_OUTPUT` sang thư mục run mới. Khi `PIPELINE_COHORT = None`, cohort lấy từ `COHORTS/he_qwen.json` hoặc `COHORTS/mbpp_qwen.json`, cần chạy `download` trước nếu chưa gom cohort. Để dùng cohort khác đã chấm base, đặt `PIPELINE_COHORT` tới file đó trước bước chuẩn bị.

**Bước 1 — chuẩn bị:** lệnh sau chỉ ghi cấu hình và snapshot, chưa gọi model/chấm PUT. Bắt buộc chạy trước `run_pipeline` và giữ nguyên `PIPELINE_OUTPUT` giữa hai bước.

```bash
python -m src.scripts.readme prepare_pipeline
```

**Bước 2 — thực thi:** xem số task, tổng PUT và giới hạn model call theo stage trong `PIPELINE_OUTPUT/config_snapshot.json`, rồi nạp API key cho backend đã chọn. Với môi trường nghiên cứu local, dùng `source scripts/research_env.sh`; checkout mới dùng [cấu hình backend mẫu](scripts/openrouter_env.example.sh) để nạp `OPENROUTER_API_KEY`. Sau đó chạy:

```bash
python -m src.scripts.readme run_pipeline
```

Lệnh này thực sự gọi model, chạy oracle và chấm PUT. CLI sử dụng snapshot đã chuẩn bị, ghi tiến độ vào `status.json`, checkpoint theo task ở `vf3/` và `control_flow/`, báo cáo vào `REPORT.md`. Chạy lại `run_pipeline` với cùng output để resume; không chuẩn bị đè lên run đã có. Nếu báo thiếu `config_snapshot.json` hoặc `launch_plan.json`, kiểm tra bước chuẩn bị và đường dẫn `PIPELINE_OUTPUT`.

Mở terminal khác để theo dõi tiến độ, cập nhật mỗi 2 giây:

```bash
watch -n 2 cat src/results/runs/vf3-cf-he/status.json
```

Nếu đổi `PIPELINE_OUTPUT`, thay đường dẫn trong lệnh theo thư mục run đã chọn. `phase` cho biết stage hiện tại, `step` là generation hoặc evaluation, `tasks_done`/`total_tasks` là tiến độ của công đoạn đó và `failed_tasks` là số task lỗi. Hoàn tất generation chưa có nghĩa đã chấm PUT xong; toàn bộ pipeline hoàn tất khi `state` là `complete`.

## Tái hiện các bảng kết quả trong khóa luận

[reproduce_thesis.py](src/scripts/reproduce_thesis.py) gom các bước tổng hợp thành CLI. Chạy từ repo root với Python 3.11 trở lên. Lệnh đọc cohort, `tasks/<id>/result.json`, input qua oracle và hai lượt xác nhận đã lưu để tính lại bảng. Có thể chạy bằng Python standard library trước khi cài dependency của pipeline.

Source map mặc định tái hiện **kết quả khóa luận cập nhật ngày 06/12/2026**: Naive LLM theo quota, các run MBPP+ áp contract, công cụ từ cả Qwen/GLM và bảy cấu hình cắt giảm trên mỗi benchmark với GLM.

Nếu vừa clone repo, nhận bundle theo mục bên dưới và chạy `download` trước. Các lệnh ngắn đọc cùng `DATA_ROOT` trong wrapper, mặc định là `src/results/restored-thesis-20261206/`.

```bash
python -m src.scripts.readme all
```

Thư mục output mới có `REPORT.md` chứa các bảng, `results.json` chứa số liệu máy đọc được và `thesis_sources.json` ghi toàn bộ nguồn. Report giữ các nhãn bảng để đối chiếu với bản khóa luận được cung cấp riêng. [Source map](src/scripts/thesis_sources.json) chỉ rõ cohort, run và arm tạo ra mỗi nhóm kết quả. Mỗi lệnh sau in riêng nhóm bảng ra terminal.

| Kết quả trong khóa luận | Lệnh tính lại |
|---|---|
| Quy mô cohort và thất bại ở base test — `tab:base-screen`, `tab:put-screening-detail` | `python -m src.scripts.readme cohorts` |
| Phát hiện trên PUT nguồn và DeepSeek — `tab:overall-comparison` | `python -m src.scripts.readme overall` |
| Phần giao/riêng với Naive trên HE/MBPP+ — `tab:naive-overlap`, `tab:naive-overlap-mbpp` | `python -m src.scripts.readme overlap` |
| CrossHair/Pynguin so với CT khi chuyển bộ test Qwen/GLM sang DeepSeek — `tab:pynguin-input-stages` | `python -m src.scripts.readme tools` |
| pass@1/5/10, số bài phát hiện và số bài còn mẫu vượt — `tab:before-after-passk` | `python -m src.scripts.readme passk` |
| Bảy cấu hình cắt giảm GLM, input/PUT và loại sai khác — `tab:glm-phase-ablation`, `tab:glm-phase-ablation-mbpp` | `python -m src.scripts.readme phases` |

Các lệnh theo nhóm in JSON; lệnh `all` lưu Markdown, JSON và source map vào thư mục mới có timestamp trong `src/results/runs/`. Report dùng field `base_pass` làm mẫu số PUT. `valid_inputs` đếm input phân biệt trong từng task, `tested_puts` đếm PUT nhận input, còn `tasks_detected` đếm task có ít nhất một PUT phát hiện. SG/NL/QTG tương ứng sai lệch giá trị, ngoại lệ và quá thời gian. `mixed` ghi các cặp thất bại khác loại nếu có.

### Code tính metric và cách chạy riêng

Một entry point dùng chung cho các nhóm bảng. `all` tính tất cả; tên nhóm chỉ tính nhóm đó. Download, replay và rescore có lệnh riêng, không được thực thi bởi `reproduce_thesis`.

| Metric | Code trực tiếp tính | Lệnh/field đầu ra |
|---|---|---|
| Số PUT phát hiện và tỷ lệ trên PUT vượt base test | `SavedResults.cohort()`, `SavedResults.suite()` và `detection_row()` trong [reproduce_thesis.py](src/scripts/reproduce_thesis.py) | `overall`: `source_detected`, `source_base`, `source_percent` và các field `deepseek_*` |
| Từng loại sai khác SG/NL/QTG | `counts_by_kind()` trong [reproduce_thesis.py](src/scripts/reproduce_thesis.py), đọc hai lượt quan sát bằng `evaluation_observations()` trong [detection_kinds.py](src/modular/detection_kinds.py) | `overlap`: mỗi nhóm giao/riêng có `SG`, `NL`, `QTG`, `mixed`, `total`; `phases`: các field đó trong từng hàng `phases` |
| pass@1, pass@5, pass@10 | Nhánh `selected == 'passk'` của `make_tables()` trong [reproduce_thesis.py](src/scripts/reproduce_thesis.py) | `passk`: `pass@1`, `pass@5`, `pass@10`, `selected_suite`, `tasks_detected`, `tasks_surviving` |
| Input/PUT, tỷ lệ và loại sai khác của từng cấu hình cắt giảm | Nhánh `selected == 'phases'` của `make_tables()` trong [reproduce_thesis.py](src/scripts/reproduce_thesis.py) | `phases`: `phases`, gồm `valid_inputs`, `detected`, `percent`, `SG`, `NL`, `QTG`, `mixed` |

Sau khi khôi phục bundle vào `DATA_ROOT`, có thể chạy từng nhóm độc lập:

```bash
# Chỉ pass@k
python -m src.scripts.readme passk

# Giao/riêng với Naive, tách SG/NL/QTG trong từng nhóm
python -m src.scripts.readme overlap

# Bảy cấu hình cắt giảm mỗi benchmark: input/PUT và SG/NL/QTG
python -m src.scripts.readme phases
```

Tỷ lệ phát hiện tính bằng `100 × số PUT phát hiện / số PUT vượt base test` sau lọc AST. Khi phân loại, một PUT chỉ được đếm một lần trong mỗi nhóm: ưu tiên SG (hai lượt cùng `fail`), rồi NL (cùng `error`), rồi QTG (cùng `timeout`); hai lượt thất bại khác loại ghi `mixed`. Replay, rescore, cross-evaluation và CLI tái hiện đều dùng `observation_kind()` trong `detection_kinds.py`. Mọi exception, kể cả `MemoryError` và `RecursionError`, thuộc NL. Để giữ schema JSON cũ, `wrong_value` tương ứng SG, `crash` tương ứng NL, `resource` chỉ còn timeout/timeout (QTG); `mixed` ghi hai lượt thất bại khác loại. `non_resource` giữ công thức `total - resource`, nên có thể gồm cả `mixed`.

pass@k dùng công thức trung bình trên các task của `1 − C(n − c, k) / C(n, k)`, với `n = 10` mẫu gốc và `c` là số mẫu còn vượt bộ kiểm thử sau khi trừ các PUT phát hiện. Giữ cả mẫu trùng và mẫu lỗi, chọn một suite đại diện cho mỗi phương pháp bằng số phát hiện raw lớn nhất và dùng suite đó cho cả ba giá trị k. Kết quả CLI xuất theo phần trăm. Các đường evaluation khác dùng hàm tổng quát `pass_at_k()` trong [adapt_humaneval.py](src/benchmarks/adapt_humaneval.py), trả tỷ lệ từ 0 đến 1.

## Lệnh ngắn và cấu hình

Các lệnh trong README đi qua [readme.py](src/scripts/readme.py), chỉ dùng tên thao tác, không cần cờ cấu hình. File này gọi các CLI hiện có; logic sinh/chấm và tính metric vẫn ở các file gốc.

Sửa cấu hình ở đầu `src/scripts/readme.py` trước khi chạy:

| Biến | Mục đích |
|---|---|
| `DATA_ROOT` | Cây artifact đã khôi phục, mặc định `src/results/restored-thesis-20261206/` |
| `BUNDLE` | File ZIP nhận được, mặc định trong `src/results/download_cache/` |
| `BUNDLE_URL` | Share link của đúng bundle, dùng khi chưa có ZIP local |
| `SOURCE_MAP` | Ánh xạ run/cohort/arm dùng để tính bảng |
| `DEMO`, `DEMO_OUTPUT` | Dataset/task/model và output của demo có gọi model |
| `PIPELINE`, `PIPELINE_OUTPUT` | Cấu hình và output của chuỗi EP/BVA + DT → ControlFlow |
| `RESCORE_SUITE`, `RESCORE_OUTPUT` | Bộ input cần chấm lại và output mới |
| `DEEPSEEK`, `DEEPSEEK_OUTPUT` | Dataset, suite, worker và output chấm DeepSeek |

`all`, các tên nhóm bảng, `sources`, `demo` và `replay_*` chỉ đọc kết quả đã lưu. `prepare_*` chuẩn bị artifact, chưa thực thi workload. `run_demo`, `run_pipeline`, `rescore` và `evaluate_deepseek` thực sự gọi model hoặc thực thi oracle/PUT; chỉ chạy khi chủ động muốn mở thí nghiệm.

### Tải bộ artifact từ Google Drive

Bundle mới là `concepttesting-results-20261206.zip`, dung lượng **724.500.730 byte** (khoảng 725 MB), gồm 140 ZIP lịch sử và 94.465 file bổ sung. File chứa đủ cohort, verdict/xác nhận, input và metadata của các run dùng trong bảng hiện tại; source map được đặt tại `src/scripts/thesis_sources.json` bên trong cây khôi phục. Checksum và hash source map nằm trong [results_download.json](src/scripts/results_download.json).

Bundle 06/12 đã có trên [Google Drive](https://drive.google.com/file/d/1EUdVr0cYAUHPYqdo80IGlTxXvv1qaBtl/view). Link được lưu trong index checksum nên clone mới có thể chạy ngay lệnh dưới. Nếu đã nhận ZIP local, đặt file tại `BUNDLE` hoặc sửa biến này tới file đã tải; wrapper ưu tiên bản local và vẫn kiểm checksum.

```bash
python -m src.scripts.readme download
python -m src.scripts.readme all
```

Bản ZIP gốc trên máy thực nghiệm nằm ở `src/results/runs/thesis-bundle-current-20261206/concepttesting-results-20261206.zip`. Khi dùng một link riêng khác, điền vào `BUNDLE_URL`; mặc định không cần sửa biến này.

Nếu đã có cây khôi phục cũ, đặt `DATA_ROOT` tới một thư mục mới. Mặc định `src/results/restored-thesis-20261206/` nằm riêng với `restored/` cũ. Downloader không ghi đè cây cũ. CLI tái hiện kiểm ngày snapshot và hash source map để tránh trộn bundle/source map khác phiên bản. Các ZIP lịch sử giữ nguyên; artifact cập nhật được chép bổ sung sau khi giải nén.

[prepare_results_upload.py](src/scripts/prepare_results_upload.py) tạo lại bundle từ ZIP đã có, artifact mà source map tham chiếu và metadata đi kèm. Lệnh chỉ đọc nguồn và cần output mới:

```bash
python -m src.scripts.readme package
```

### Đóng gói bộ kiểm thử HumanEval và MBPP+ từ Drive

Repo có sẵn [test-suites.zip](src/results/test-suites.zip) (**8.104.372 byte**, khoảng 8,1 MB), tải trực tiếp hoặc lấy khi clone, không cần tải bundle Drive để dùng bộ test. SHA-256: `51ed416537cbcdddad5877e4db58ecb213609206017b04322508bf18624cdcb4`. Đây là file results duy nhất được đưa vào Git cho bản phát hành bộ test; các results khác vẫn được ignore.

[package_tests.py](src/scripts/package_tests.py) dùng downloader ở trên để tải/kiểm SHA-256 và khôi phục bundle, rồi tạo `src/results/test-suites.zip` chứa cả HumanEval và MBPP+. Nếu đã có ZIP trong `BUNDLE` và cây `DATA_ROOT` hợp lệ thì dùng lại. Chạy sau khi cài môi trường:

Nếu muốn tự đóng gói lại sau khi clone, đặt `OUTPUT` ở đầu script sang đường dẫn mới trước khi chạy vì ZIP phát hành đã tồn tại.

```bash
python -m src.scripts.readme package_tests
```

Gói gồm tám suite riêng: HumanEval (`he_qwen_ct`, `he_glm_ct`, `he_qwen_naive`, `he_glm_naive`, mỗi suite 164 task) và MBPP+ (`mbpp_qwen_ct`, `mbpp_glm_ct`, `mbpp_qwen_naive`, `mbpp_glm_naive`, mỗi suite 378 task). Mỗi suite có `source_suites/<suite>/tests.jsonl` chứa `task_id`, các input + expected đã qua oracle và metadata (contract/atol). Các field `args`, `kwargs`, `expected` là chuỗi Python literal; task không có input vẫn được giữ với `tests=[]`. Input trùng giữa các arm trong cùng suite được gộp theo `input_key`; các benchmark, model và phương pháp vẫn giữ riêng.

Gói còn giữ layout `tasks/<id>/oracle_valid.json`, `result.json` tối thiểu và `status.json` để đọc bằng pipeline cross-evaluation hiện có; không chứa PUT sinh bởi model. `manifest.json` ghi số task/input, snapshot và hash bundle; `source_provenance.json` của từng suite ghi hash artifact nguồn; `checksums.json` kiểm các file đóng gói. Chỉnh `SUITES`/`OUTPUT` ở đầu script nếu cần chọn suite hoặc nơi lưu khác; script từ chối ghi đè ZIP đã có. Output nằm trong results đã ignore, không tự đưa dữ liệu vào Git.

Lệnh chỉ đóng gói artifact, không sinh input, chạy oracle hay chấm PUT. Expected được giữ nguyên; khi chấm cần dùng contract, atol và special comparator của runtime trong repo, không chỉ so sánh `==`. Bộ input này phụ thuộc những task có PUT vượt base của cohort nguồn, không bảo đảm mọi task đều có input bổ sung.

### Tải từ Drive rồi chấm lại trên DeepSeek ở máy khác

[evaluate_deepseek_from_drive.py](src/scripts/evaluate_deepseek_from_drive.py) tải bundle,
kiểm kích thước/SHA-256, lấy các bộ input đã được oracle nguồn chấp nhận rồi thực thi
trên cohort DeepSeek trong bundle. Không gọi model hoặc sinh PUT/input mới. Máy chạy
cần Linux, Python 3.11, các dependency ở mục cài đặt và `bwrap` tạo được namespace;
container Vast chặn namespace không chạy được bước chấm này.

Trong `DEEPSEEK`, chọn dataset, các suite và số worker; `DEEPSEEK_OUTPUT` chọn thư mục kết quả. Mặc định chấm hai bộ Naive/CT của GLM trên MBPP+ với 4 worker. Nguồn bundle lấy từ `BUNDLE` hoặc `BUNDLE_URL`, cùng checksum trong index.

```bash
python -m src.scripts.readme prepare_deepseek
```

Lệnh trên chỉ khôi phục và freeze input. Xem `plan.json` và `REPORT.md` trong `DEEPSEEK_OUTPUT` trước khi chủ động thực thi:

```bash
python -m src.scripts.readme evaluate_deepseek
```

Lệnh thực thi chạy oracle/PUT, không gọi model hoặc sinh input mới. Dùng lại cùng lệnh và cấu hình để resume; không sửa runtime/checkpoint đã đóng băng. Nếu đổi dataset, suite hoặc worker, chọn một `DEEPSEEK_OUTPUT` mới. Các suite HumanEval như `he_glm_naive`, `he_glm_ct` và các suite MBPP+ đều được ghi trong source map.

Khi chỉ cần chẩn đoán expected hoặc tổng hợp checkpoint đã có:

```bash
python -m src.scripts.readme check_expected
python -m src.scripts.readme finalize_deepseek
```

Hai lệnh này không thực thi lại oracle/PUT. Bước tổng hợp kiểm hash và đủ checkpoint, chỉ chấp nhận sai khác 1 ULP giữa hai float hữu hạn do khác phiên bản Python; mismatch khác vẫn bị chặn. Để tái hiện môi trường nguồn, dùng Python 3.11. Kết quả nằm ở `DEEPSEEK_OUTPUT/REPORT.md` và `result_digest.json`, tiến độ ở `evaluation/status.json`.

### File nào tạo ra từng kết quả

[thesis_sources.json](src/scripts/thesis_sources.json) ghi đường dẫn cụ thể, arm và cohort cho từng bộ kiểm thử. Field `cohorts` chọn tập PUT, `suites` chọn `directory` và `arms` của các run, `overall` ghép phép đối sánh nguồn–đích, còn `passk_candidates` xác định các bộ tham gia chọn đại diện cho bảng pass@k. In toàn bộ ánh xạ bằng lệnh sau.

```bash
python -m src.scripts.readme sources
```

| Nhóm artifact | File/thư mục trong bundle 06/12, tính từ data root |
|---|---|
| CT HumanEval Qwen/GLM | `src/results/4x4Strat/vf3_control_flow_he-py_{35ce674c-29f1-4187-ac63-5321fbd7561e,233ea45e-4f9a-47ef-9a99-b0d9476bd56d}/{vf3,control_flow}/tasks/` |
| CT MBPP+ Qwen/GLM | `src/results/concepttesting_{qwen,glm}_mbpp_contract_20261205/evaluation/tasks/` |
| Naive HumanEval Qwen | `src/results/naive_qwen_he_fill_quota_recovered_20261204/tasks/` |
| Naive HumanEval GLM | `src/results/naive_glm_he_fill_quota_prepared_20261204/tasks/` |
| Naive MBPP+ Qwen/GLM | `src/results/naive_{qwen,glm}_mbpp_fullquota_contract_20261205/tasks/` |
| Tool nguồn MBPP+ | `src/results/two_tools_mbpp_contract_rescore_20261205/{qwen,glm}/evaluation/tasks/` |
| Tool nguồn HumanEval GLM | `final/out/two_tools_glm_4x4_20261205/glm_4x4_he/tasks/` |
| Cohort DeepSeek độc lập | `final/out/deepseek_v4_flash_iid_{he,mbpp}_20261203/cohort_{he,mbpp}-py.json` |
| CT MBPP+ chuyển sang DeepSeek, Qwen | `final/out/deepseek_full_qwen_return_20261206/restored/deepseek-mbpp-contract-full-qwen-py311/evaluation/tasks/` |
| CT MBPP+ chuyển sang DeepSeek, GLM | `src/results/deepseek-mbpp-contract-full-glm-local-20261205/evaluation/tasks/` |
| Naive MBPP+ chuyển sang DeepSeek | `src/results/deepseek-{qwen,glm}-fullquota-mbpp-contract-20261205/evaluation/tasks/` |
| Tool chuyển sang DeepSeek, HumanEval GLM | `final/out/deepseek_tools_client_return_20261206/restored/deepseek-he-tools-glm-py311/evaluation/tasks/` |
| Tool chuyển sang DeepSeek, MBPP+ Qwen/GLM | `final/out/deepseek_tools_client_return_20261206/restored/deepseek-mbpp-tools-contract-qwen-glm-py311/evaluation/tasks/` |
| Cắt giảm HumanEval GLM | `src/results/thesis_inputs_20261206/he_ablation/{cf_only,ep_bva_cf,dt_cf}/evaluation/tasks/` |
| Cắt giảm MBPP+ GLM | `src/results/ablation_glm_mbpp_contract_20261205/{cf_only,ep_bva_cf,dt_cf}/evaluation/tasks/` |

Source map ghi chính xác từng đường dẫn và arm. Với bộ tool MBPP+ được chấm gộp, field `input_membership` chọn đúng input của từng tool theo `input_key` từ oracle nguồn; chỉ những witness thuộc tool đó mới được dùng để đếm PUT, loại sai khác và pass@k. Không dùng nguyên số phát hiện của arm gộp cho từng tool.

```bash
python -m src.scripts.readme all
python -m src.scripts.readme overall
```

CLI dừng và chỉ rõ file khi thiếu một task. Output cũ được bảo vệ bằng yêu cầu thư mục output mới. Các lệnh tổng hợp có 0 model call mới và 0 lượt chạy oracle/PUT mới.

### Quy tắc đếm cần giữ để khớp bảng

- Các bảng đếm PUT dùng đại diện xuất hiện đầu tiên cho mỗi AST trong từng task, tính bằng `ast.dump(ast.parse(code), include_attributes=False)`. Mẫu số nguồn sau lọc AST là 1.272/1.255 PUT trên HumanEval và 2.359/2.681 PUT trên MBPP+, theo thứ tự Qwen/GLM. DeepSeek có 1.190/2.207 PUT phân biệt qua base test.
- Bảng quy mô và pass@k trên DeepSeek giữ đủ 10 mẫu/task, kể cả bản trùng và lỗi cú pháp. Mẫu số raw là 1.598/3.151 PUT qua base test trên 164/378 task. Một bộ đại diện được chọn cho từng nhóm phương pháp bằng số mẫu phát hiện lớn nhất và dùng chung cho cả ba giá trị k.
- Phần giao ConceptTesting/Naive dùng loại sai khác của ConceptTesting. Phân loại đọc quan sát qua [evaluation_observations()](src/modular/detection_kinds.py), ưu tiên hai lượt cùng `fail`, rồi cùng `error`, rồi cùng `timeout`.
- RQ2 dùng bảy cấu hình GLM trên mỗi benchmark. Ba cấu hình EP/BVA, DT, EP/BVA + DT đọc các arm tương ứng của run đầy đủ. Chỉ ControlFlow, EP/BVA + ControlFlow và DT + ControlFlow dùng run riêng đã sinh lại ControlFlow với đúng input/ngữ cảnh giữ lại; không thay bằng phép trừ input sau khi sinh.
- Naive LLM hiện chọn các run theo quota input của ConceptTesting trên cả hai benchmark. ID/đường dẫn lịch sử có chữ `fullquota` vẫn giữ để truy vết. Demo Plain 92 PUT ở đầu README thuộc cohort Full164 cũ và không phải baseline Naive của bảng hiện tại.

Với bundle 06/12, `overall` cho CT/Naive lần lượt **128/50**, **175/141**, **634/431**, **774/620 PUT** trên các tập nguồn HE Qwen, HE GLM, MBPP+ Qwen, MBPP+ GLM. Số CT trên DeepSeek tương ứng **97/129 PUT HumanEval** và **555/607 PUT MBPP+**. Bảng pass@k chọn GLM ConceptTesting và GLM Naive trên cả hai benchmark, CrossHair Qwen trên HumanEval và Pynguin Qwen trên MBPP+. pass@1/5/10 của CT GLM là **88,35/93,86/94,51%** trên HumanEval và **64,87/72,63/75,13%** trên MBPP+.

### Replay từng run và rescore input đã sinh

**Replay** tổng hợp verdict đang lưu. Ví dụ sau đọc stage VF3 và ControlFlow của Qwen HumanEval. Kết quả replay là số PUT raw theo ID của run gốc, còn các bảng khóa luận dùng bước lọc AST trong `reproduce_thesis`.

```bash
python -m src.scripts.readme replay_ct
```

Ở snapshot 05/12, đã kiểm replay trên 22 thư mục run/stage được source map cũ tham chiếu, chặn lời gọi model/native trong phép kiểm và xác nhận các file verdict giữ nguyên byte. Biên bản kiểm nằm local ở `final/review/thesis_replay_rescore_20261205/replay_checks.json`.

**Rescore** chạy lại oracle và PUT trên input đã sinh. [rescore_thesis.py](src/scripts/rescore_thesis.py) chuẩn bị input và cohort của một suite trong source map, rồi gọi [rescore.py](src/modular/rescore.py). Bước chuẩn bị xử lý cả stage lịch sử thiếu manifest cấp run. Khi nguồn có `inputs.json`, các input trước oracle được giữ để lọc lại. Khi chỉ còn `oracle_valid.json`, bản chuẩn bị lấy các lời gọi đã được oracle cũ chấp nhận và ghi rõ phạm vi đó trong `preparation.json`.

Ví dụ chuẩn bị toàn bộ ba arm CT Qwen HumanEval vào output mới. Lệnh `prepare_rescore` ghi cohort, manifest và input để xem trước. `RESCORE_SUITE` chọn suite, `RESCORE_OUTPUT` chọn output mới.

```bash
python -m src.scripts.readme prepare_rescore
```

Khi chủ động chạy lại oracle/PUT, dùng lệnh tiếp theo. Sau khi hoàn tất, replay đọc kết quả mới. Rescore dùng timeout 8 giây/input, seed 271828 cộng task index và `confirm_first_failures`, ghi kết quả vào `evaluation/` trong output đã chuẩn bị.

```bash
python -m src.scripts.readme rescore
python -m src.scripts.readme replay_rescore
```

Các suite khác gồm `he_glm_ct`, `mbpp_qwen_ct`, `mbpp_glm_ct`, `he_qwen_naive`, `mbpp_glm_naive`, `he_qwen_crosshair`, `mbpp_qwen_pynguin` và các ID hậu tố `_deepseek` trong `thesis_sources.json`. Rescore CT gộp các arm đã chọn trước khi chạy oracle và loại trùng input. Runtime và oracle lấy từ source hiện tại. Kết quả có thể khác checkpoint lịch sử do thay đổi evaluator, chuẩn hóa input hoặc tải máy ảnh hưởng timeout. Trạng thái chuẩn bị được kiểm ở tác vụ này, còn evaluation benchmark mới chờ người chạy gọi lệnh thực thi.

### Script sinh và chấm dữ liệu gốc

| Bước cần chạy lại | Entry point hiện có và cấu hình đối chiếu |
|---|---|
| Sinh PUT theo lô rồi base test | [generate_puts.py](src/scripts/generate_puts.py), dùng [PUT_generation.py](src/benchmarks/PUT_generation.py), tối đa 4 candidate/lượt, 4 lượt/task, mục tiêu 9 PUT |
| Sinh CT và chấm trên cohort nguồn | [vf3_control_flow.py](src/benchmarks/vf3_control_flow.py), cấu hình trong `config_snapshot.json` của run CT |
| Sinh Naive tối đa 20 input/task | [modular/run.py](src/modular/run.py), arm Plain và budget input trong cấu hình |
| Naive FullQuota | [run_matched_plain.py](src/scripts/run_matched_plain.py), quota từ input LLM trước oracle của CT, đọc `input_quotas.json` và `config_snapshot.json` của run |
| Recovery Naive MBPP+ | [recover_saved_plain.py](src/scripts/recover_saved_plain.py), đọc lại response và lưu input cứu được trước bước chấm |
| Chấm bộ test đã sinh trên cohort khác | [cross_evaluate_saved.py](src/scripts/cross_evaluate_saved.py), đọc `config_snapshot.json` của run đánh giá chéo |
| CrossHair/Pynguin DYNAMOSA | `run.py`, `tool_generation.py`, `tool_worker.py`, `pytest_worker.py` trong hai thư mục `final/out/two_tools_qwen_4x4_*_20261204/` ở bảng nguồn |

Các đường dẫn `final/out/...` trong source map là tên artifact lịch sử bên trong cây đã khôi phục, ví dụ `restored/final/out/...`. Source chạy hiện tại nằm trong `src/`, test ở `src/tests/`, output mới mặc định ở `src/results/runs/`. Toàn bộ `src/results/` và `restored/` được ignore; clone mới cần tải bundle trước khi dùng cohort/demo. Wrapper chọn cohort trong `src/results/cohorts/`; downloader gom từ `DATA_ROOT`, còn các đường dẫn gốc của run được giữ trong source map.

Nhánh `control_flow_4tool` đọc artifact công cụ đã lưu và được cung cấp riêng. Mã CLI chi tiết vẫn nằm trong source, còn các lệnh mẫu ở README đi qua wrapper cấu hình sẵn.

Các bước generation hoặc chấm mới dùng model/tool/CPU thực sự. Để nhận đúng các số đã in trong khóa luận, dùng CLI tổng hợp ở trên với checkpoint gốc. Sinh lại model có thể tạo bộ input khác, và việc chấm lại timeout phụ thuộc tải máy.

## Bố cục repository và tài liệu

- [src/](src/) chứa chương trình, dataset và demo. Một run lưu cấu hình trong `config_snapshot.json`, input qua oracle trong `tasks/<id>/oracle_valid.json`, verdict trong `tasks/<id>/result.json` và các lượt chấm trong `tasks/<id>/evaluation/`.
- [references/](references/) hiện lưu bản local của 36/40 nguồn được khóa luận trích dẫn, gồm PDF paper/tài liệu và PDF snapshot của nguồn web. **Chưa có PDF đầy đủ của SDART, ConAgent, ConAI và DeepMOSA** do nguồn tải chặn truy cập hoặc yêu cầu quyền truy cập. DOI, link preprint nếu có và tình trạng từng bài nằm trong [missing-fulltext.txt](references/missing-fulltext.txt). Chưa kiểm chứng toàn bộ chi tiết phương pháp được trích dẫn từ bốn bài này bằng full text. [manifest.json](references/manifest.json) ghi nguồn, checksum và các mục còn thiếu; [content-verification.json](references/content-verification.json) ghi kiểm tra danh tính và khả năng đọc của các PDF đã lưu.
- README hướng dẫn cài đặt, triển khai, demo và tái hiện kết quả. Mã nguồn LaTeX và PDF khóa luận được lưu riêng, không được Git track trong repository này.
