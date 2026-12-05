# ConceptTesting

ConceptTesting sinh thêm đầu vào kiểm thử cho các lời giải Python đã vượt qua bộ test cơ sở của HumanEval và MBPP+. Mỗi lời giải được kiểm thử gọi là **PUT** (*program under test*). Pipeline dùng phân lớp tương đương và giá trị biên (EP/BVA), bảng quyết định (DT) hoặc luồng điều khiển (ControlFlow) để chọn input. Oracle chạy chương trình tham chiếu để lấy đáp án. Scorer so sánh từng PUT với đáp án đó và chạy xác nhận khi thấy sai khác.

[Cài đặt](#cài-đặt) · [Triển khai](#triển-khai-trên-máy-linux) · [Demo](#demo-từ-checkpoint-có-sẵn) · [Chạy với model](#chạy-thử-một-task-với-model) · [Thực nghiệm khóa luận](#tái-hiện-các-thực-nghiệm-trong-khóa-luận) · [Cây src để review](#cây-src-để-review) · [Tài liệu PDF](references/)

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

Có thể kiểm tra kết quả ngay sau khi cài bằng lệnh sau. Chế độ `replay` dùng source hiện tại để tổng hợp `tasks/*/result.json` đã lưu; không cần runtime snapshot, request cũ, model hoặc API key. Nó không chạy lại generation, oracle hay PUT. Với ZIP đã giải nén, trỏ `--artifacts` tới thư mục stage có `tasks/`, chẳng hạn `vf3/` hoặc `control_flow/`.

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

## Tái hiện các thực nghiệm trong khóa luận

Chương 4 hiện đối chiếu **Qwen3.5-27B-AWQ** và **GLM 5.3 Flash** sau lọc trùng AST, đồng thời đánh giá chéo trên tập **DeepSeek V4 Flash lấy mẫu độc lập 10 lời giải/task**. Hai benchmark gồm **164 task HumanEval** và **378 task MBPP+**. Các nhóm thực nghiệm và nguồn bảng nằm trong [c4_chapter.tex](Thesis___Template__Copy_/chapters/c4/c4_chapter.tex). Bảng pass@1/5/10 trên DeepSeek nằm trong [benchmark_scores.tex](Thesis___Template__Copy_/chapters/c4/benchmark_scores.tex), còn đối sánh công cụ nằm trong file local `Thesis___Template__Copy_/chapters/c4/deepseek_tools_overall.tex`. Demo Plain 92 PUT ở phần trên thuộc đợt Full164 cũ. Tập Qwen HumanEval ở Chương 4 có 1.272 PUT phân biệt theo AST vượt base test và baseline Plain phát hiện 60 PUT.

| Nội dung trong khóa luận | Bảng để đối chiếu trong LaTeX | File chương trình và dữ liệu cần đọc |
|---|---|---|
| Chuẩn bị PUT và sàng lọc bằng base test | `tab:base-screen`, `tab:put-screening-detail` | [PUT_generation.py](src/benchmarks/PUT_generation.py), [generate_puts.py](src/scripts/generate_puts.py) và `cohort.json` của từng mô hình |
| Hiệu quả tổng thể trên tập Qwen/GLM — RQ1 | `tab:overall-comparison` | [vf3_control_flow.py](src/benchmarks/vf3_control_flow.py), [union_results.py](src/scripts/union_results.py), `vf3/tasks/*/result.json`, `control_flow/tasks/*/result.json` |
| Đối sánh ConceptTesting với Naive LLM sau lọc AST | `tab:naive-overlap`, `tab:naive-overlap-mbpp` | [plain/__init__.py](src/modular/plain/__init__.py), [run.py](src/modular/run.py), `tasks/*/result.json` của baseline cùng cohort |
| Đối sánh Pynguin LLDYNAMOSA + GLM trên PUT HumanEval của Qwen | `tab:pynguin-input-stages` và hàng Pynguin ở `tab:overall-comparison` | `capture_stats.json`, `result_digest.json`, `pynguin/tasks/*/` trong run Pynguin đã chấm cùng policy |
| Đánh giá chéo trên DeepSeek và pass@1/5/10 | `tab:before-after-passk`, `tab:deepseek-tools-overall` | `final/out/cross_eval_*_on_deepseek_*/tasks/*/result.json`, cohort DeepSeek và `summary.json` |
| CrossHair và Pynguin DYNAMOSA trên DeepSeek | `tab:deepseek-tools-overall` | `final/out/two_tools_deepseek_iid_20261204/deepseek_iid_{he,mbpp}/tasks/*/result.json` |
| Đóng góp từng pha và chi phí — RQ2 | `tab:criteria-he`, `tab:criteria-mbpp`, `tab:phase-detection-kinds`, `tab:omit-phase`, `tab:test-generation-usage` | [reporting.py](src/modular/reporting.py), [cohort.py](src/modular/cohort.py), checkpoint từng arm và `calls/*/{attempt,response}.json` |

### Chọn đúng run và cohort

Các thư mục run đầy đủ dưới đây hiện lưu **local trên máy thực nghiệm**. Git đã có cohort Qwen ở `src/results/cohort_he-py.json`, `src/results/cohort_mbpp-py.json` và demo `src/results/plain-full164/`. Những thư mục `vf3_control_flow_*`, các baseline mới, cohort GLM, các run DeepSeek và `src/results/archives/` chưa được commit. Người tái hiện đầy đủ cần nhận thêm các artifact này. ZIP hiện có là snapshot lúc đóng gói, một số baseline mới hoặc kết quả chấm cuối được tạo sau đó.

Bốn run ConceptTesting nằm dưới `src/results/4x4Strat/`. Mỗi run có `config_snapshot.json`, `launch_plan.json`, `result_digest.json`, `REPORT.md` và hai thư mục stage `vf3/`, `control_flow/`.

| Benchmark, mô hình | Tên thư mục run trong `src/results/4x4Strat/` | PUT vượt base sau lọc AST | PUT ConceptTesting sau lọc AST |
|---|---|---:|---:|
| HumanEval, Qwen | `vf3_control_flow_he-py_35ce674c-29f1-4187-ac63-5321fbd7561e` | 1.272 | 128 |
| HumanEval, GLM | `vf3_control_flow_he-py_233ea45e-4f9a-47ef-9a99-b0d9476bd56d` | 1.255 | 175 |
| MBPP+, Qwen | `vf3_control_flow_mbpp-py_6dce567e-5a0e-4e0d-8d33-906c2461eb2c` | 2.359 | 1.171 |
| MBPP+, GLM | `vf3_control_flow_mbpp-py_ac58a1ad-96ff-4f56-8e82-db82a1a4b2b2` | 2.681 | 1.179 |

Các checkpoint vẫn giữ toàn bộ PUT của lần chạy gốc. Để khớp bảng khóa luận hiện hành, bước tổng hợp dùng `ast.dump(ast.parse(code), include_attributes=False)`, giữ PUT xuất hiện đầu tiên cho mỗi AST trong cùng task rồi lọc kết quả về tập đại diện này. Tổng PUT sau lọc lần lượt là 1.376, 1.328, 3.046 và 3.121 theo thứ tự bốn hàng trên.

Cohort chính xác của mỗi run là file `cohort.json` trong thư mục được ghi tại field `runtime` của `launch_plan.json`. Hai cohort GLM hiện ở các đường dẫn sau, tính từ repo root.

- HumanEval GLM — `final/out/run_console/glm-utf8-repair.26OXUi/233ea45e-4f9a-47ef-9a99-b0d9476bd56d/runtime/cohort.json`.
- MBPP+ GLM — `final/out/run_console/glm-utf8-repair.26OXUi/ac58a1ad-96ff-4f56-8e82-db82a1a4b2b2/resume-403/runtime/cohort.json`.

Tên `run_console` trong đường dẫn là nơi lưu snapshot lịch sử. Khi chuyển dữ liệu sang máy khác, đặt `COHORT` tới bản sao file tương ứng vì `launch_plan.json` cũ có thể chứa đường dẫn tuyệt đối của máy thực nghiệm.

| Baseline | Thư mục kết quả đã chấm đầy đủ, tính từ repo root | PUT phát hiện sau lọc AST |
|---|---|---:|
| Plain HumanEval, Qwen | `final/out/plain_4x4_ae60d6d8-a4ac-49b7-9881-ffe8cf673b54` | 60 |
| Plain HumanEval, GLM | `src/results/4x4Strat/plain_he-py_8c348def-4fbc-4ccd-a2d8-5523ff839805_recovered` | 146 |
| Plain MBPP+, Qwen | `src/results/naive_mbpp_parser_recovered_20261205/qwen` | 798 |
| Plain MBPP+, GLM | `src/results/naive_mbpp_parser_recovered_20261205/glm` | 868 |
| Pynguin đã chấm cùng policy, HumanEval Qwen | `src/results/pynguin_aligned_eval/007852bd-e96a-4255-92dd-a2a183c3111e/pynguin` | 71 |

Dùng bản Plain GLM có hậu tố `_recovered` để lấy đủ 164 task. Các lệnh replay hoặc `union_results` đọc số PUT gốc trong checkpoint. Đoạn tổng hợp dưới đây áp dụng tập đại diện AST trước khi đối chiếu bảng khóa luận.

### Tính lại quy mô PUT, phát hiện và đóng góp từng pha sau lọc AST

Chọn một hàng ConceptTesting và baseline cùng benchmark, cùng mô hình. Ví dụ sau dùng Qwen HumanEval. Với GLM, thay cả `CT_RUN`, `NAIVE_RUN` và `COHORT` bằng đường dẫn tương ứng trong các bảng trên.

```bash
export CT_RUN=src/results/4x4Strat/vf3_control_flow_he-py_35ce674c-29f1-4187-ac63-5321fbd7561e
export NAIVE_RUN=final/out/plain_4x4_ae60d6d8-a4ac-49b7-9881-ffe8cf673b54
export COHORT=src/results/cohort_he-py.json
python -m src.scripts.union_results --sources "$CT_RUN/vf3" "$CT_RUN/control_flow" --per-task
python -m src.modular.run --mode replay --artifacts "$NAIVE_RUN"
```

Các lệnh này đọc kết quả đã chấm. Đoạn Python tiếp theo tính lại quy mô cohort, phần giao/riêng, số input duy nhất, số PUT bị mất khi bỏ từng pha và usage của hai stage từ cùng các file. Số input và token giữ theo lượt sinh gốc vì lọc AST chỉ áp dụng khi tổng hợp PUT.

```bash
python - <<'PY'
import ast
import json
import os
from collections import Counter
from pathlib import Path

from src.modular.cohort import call_usage
from src.scripts._formatting import collect_run_results

ct = Path(os.environ['CT_RUN'])
naive = Path(os.environ['NAIVE_RUN'])
tasks = json.loads(Path(os.environ['COHORT']).read_text())['tasks']
representatives = set()
base_counts = Counter()
for task in tasks:
    seen = {}
    for program in task['programs']:
        key = ast.dump(ast.parse(program['code']), include_attributes=False)
        status = program['base']['status']
        if key in seen:
            assert seen[key] == status, 'Identical ASTs have inconsistent base verdicts'
            continue
        seen[key] = status
        representatives.add((task['task_id'], str(program['id'])))
        base_counts[status] += 1
ct_stats = collect_run_results([ct / 'vf3', ct / 'control_flow'])
naive_stats = collect_run_results([naive], arms=['plain'])
ct_puts = {tuple(key) for key in ct_stats['union']['detected_pairs']} & representatives
naive_puts = {tuple(key) for key in naive_stats['union']['detected_pairs']} & representatives
print('Cohort after AST', {'tasks': len(tasks), 'generated': len(representatives),
                           'base_pass': base_counts['pass'], 'base_verdicts': dict(base_counts)})
print('Overlap', {'ConceptTesting': len(ct_puts), 'Naive': len(naive_puts),
                  'shared': len(ct_puts & naive_puts), 'CT_only': len(ct_puts - naive_puts),
                  'Naive_only': len(naive_puts - ct_puts), 'denominator': base_counts['pass']})
arm_sets = {}
for stage in ('vf3', 'control_flow'):
    for path in (ct / stage).glob('tasks/*/result.json'):
        row = json.loads(path.read_text())
        for arm, data in row.get('arms', {}).items():
            arm_sets.setdefault(arm, set()).update(
                (row['task_id'], str(put)) for put in data['detected_put_ids']
                if (row['task_id'], str(put)) in representatives)
for arm, detected in arm_sets.items():
    others = set().union(*(value for name, value in arm_sets.items() if name != arm))
    print(arm, {'detected': len(detected), 'without_arm': len(others), 'lost': len(ct_puts - others)})
all_inputs = set()
for stage in ('vf3', 'control_flow'):
    stage_inputs = set()
    for path in (ct / stage).glob('tasks/*/oracle_valid.json'):
        task_id = json.loads(path.with_name('result.json').read_text())['task_id']
        for test in json.loads(path.read_text())['tests']:
            stage_inputs.add((task_id, test['input_key']))
    all_inputs.update(stage_inputs)
    print(stage, {'unique_valid_inputs': len(stage_inputs), 'usage': call_usage(ct / stage)})
print('ConceptTesting unique valid inputs', len(all_inputs))
PY
```

Đối chiếu Qwen HumanEval sau lọc AST sẽ có **128/1.272 PUT**, Plain **60/1.272 PUT**, phần giao **58**, chỉ ConceptTesting **70**, chỉ Plain **2**. Bỏ EP/BVA, DT và ControlFlow làm mất lần lượt **14**, **3**, **8 PUT**. Hai stage có **8.103** và **5.160 input duy nhất**.

Với các cấu hình còn lại, phần giao/chỉ ConceptTesting/chỉ Naive lần lượt là **134/41/12** trên HumanEval GLM, **787/384/11** trên MBPP+ Qwen và **856/323/12** trên MBPP+ GLM. Số PUT mất khi bỏ EP/BVA/DT/ControlFlow lần lượt là **10/10/13**, **52/42/23** và **13/48/44**. Các phép bỏ pha sử dụng lại input ControlFlow đã sinh từ cả hai pha chức năng.

Bảng token dùng `call_usage()` trong [cohort.py](src/modular/cohort.py). Field `calls` đếm bản ghi attempt, `received` đếm response và `known_usage` cộng token có ghi nhận từ API. `unknown` là số bản ghi chưa có response. Trên Qwen HumanEval, hai stage có 745/406 bản ghi call và 652/385 response, khớp `tab:test-generation-usage`.

### Recovery parser Naive MBPP+

Bản đối chiếu bổ sung sau khi đọc lại response bị parser cũ loại nằm tại
[src/results/naive_mbpp_parser_recovered_20261205/REPORT.md](src/results/naive_mbpp_parser_recovered_20261205/REPORT.md).
Naive Qwen phát hiện 798/2.359 PUT nguồn phân biệt AST và 690/3.151 mẫu DeepSeek,
tăng lần lượt 11 và 15 PUT. Các số tương ứng của GLM là 868/2.681 và 850/3.151,
tăng 102 và 93 PUT. Cả bốn đối chiếu có loss bằng 0 và dùng lại response generation
đã lưu, 0 model call/token mới. Chương 4 đã dùng baseline sau recovery. Bảng tổng
quan và phần giao/riêng cùng lọc AST trên tập nguồn và DeepSeek. Theo đơn vị này,
Naive Qwen phát hiện 606/2.207 PUT DeepSeek và GLM phát hiện 726/2.207 PUT.
pass@k tiếp tục giữ đủ 10 mẫu/bài. Các số được đối chiếu từ checkpoint trong
`Thesis___Template__Copy_/verification/naive_recovery_ast_update_20261205/metrics.json`.

### Đánh giá chéo, công cụ và pass@1/5/10 trên DeepSeek độc lập

Bảng `tab:before-after-passk` hiện dùng tập DeepSeek gồm **10 mẫu/task**, giữ cả lời giải trùng và lỗi cú pháp. Cả 164 task HumanEval và 378 task MBPP+ đều góp vào mẫu số pass@k. Bộ ca của ConceptTesting được lấy từ các run Qwen/GLM ở trên rồi chấm trên mã DeepSeek đã sinh riêng.

| Nội dung | File hoặc thư mục local tính từ repo root |
|---|---|
| Cohort DeepSeek HumanEval, 1.640 mẫu và 1.598 PUT qua base | `final/out/deepseek_v4_flash_iid_he_20261203/cohort_he-py.json` |
| Cohort DeepSeek MBPP+, 3.780 mẫu và 3.151 PUT qua base | `final/out/deepseek_v4_flash_iid_mbpp_20261203/cohort_mbpp-py.json` |
| Cấu hình sinh, response và kết quả base của DeepSeek | `config.json`, `samples.jsonl`, `result.json` trong mỗi thư mục cohort trên |
| Chấm bộ Qwen/GLM và các baseline HumanEval trên DeepSeek | `final/out/cross_eval_all_on_deepseek_he_20261203/` |
| Chấm bộ ConceptTesting Qwen/GLM MBPP+ trên DeepSeek | `final/out/cross_eval_ct_on_deepseek_mbpp_20261203/` |
| CrossHair, Pynguin DYNAMOSA trên HumanEval DeepSeek | `final/out/two_tools_deepseek_iid_20261204/deepseek_iid_he/` |
| CrossHair, Pynguin DYNAMOSA trên MBPP+ DeepSeek | `final/out/two_tools_deepseek_iid_20261204/deepseek_iid_mbpp/` |

Hai run đánh giá chéo ghi `config.json`, `summary.json`, `REPORT.md` và `tasks/<id>/{oracle_valid,result}.json`. Hai run công cụ ghi `config_snapshot.json`, `generation_summary.json`, `result_digest.json`, `REPORT.md` và checkpoint theo task. Nhóm công cụ dùng CrossHair 0.0.114 với 15 giây CPU/condition và 0,25 giây/path, Pynguin 0.48.0 DYNAMOSA với 15 giây tìm kiếm/PUT, tối đa 120 execution, seed 17. Cấu hình đầy đủ và source capture nằm ở `final/out/two_tools_deepseek_iid_20261204/{config_snapshot.json,run.py,tool_generation.py,tool_worker.py,pytest_worker.py}`.

Đoạn dưới tính lại từ `tasks/*/result.json` và cohort gốc, mỗi hàng tương ứng một phương pháp. pass@k được in theo phần trăm.

```bash
python - <<'PY'
import json
from collections import Counter
from math import comb
from pathlib import Path
from src.scripts._formatting import collect_run_results

specs = [
    ('HumanEval', Path('final/out/deepseek_v4_flash_iid_he_20261203/cohort_he-py.json'),
     Path('final/out/cross_eval_all_on_deepseek_he_20261203'),
     Path('final/out/two_tools_deepseek_iid_20261204/deepseek_iid_he')),
    ('MBPP+', Path('final/out/deepseek_v4_flash_iid_mbpp_20261203/cohort_mbpp-py.json'),
     Path('final/out/cross_eval_ct_on_deepseek_mbpp_20261203'),
     Path('final/out/two_tools_deepseek_iid_20261204/deepseek_iid_mbpp')),
]
for dataset, cohort_path, cross, tools in specs:
    tasks = json.loads(cohort_path.read_text())['tasks']
    assert all(len(task['programs']) == task['generated'] == 10 for task in tasks)
    base = sum(task['base_pass'] for task in tasks)
    groups = [('Base', None, None)]
    for model in ('qwen', 'glm'):
        groups.append((f'ConceptTesting {model}', cross, [f'{model}_ep_bva', f'{model}_dt', f'{model}_cf']))
    for tool in ('crosshair', 'pynguin'):
        groups.append((tool, tools, [tool]))
    for label, source, arms in groups:
        detected = set()
        if source is not None:
            stats = collect_run_results([source], arms=arms)
            detected = {tuple(pair) for pair in stats['union']['detected_pairs']}
        by_task = Counter(task_id for task_id, put_id in detected)
        scores = {}
        for k in (1, 5, 10):
            values = []
            for task in tasks:
                n = task['generated']
                c = task['base_pass'] - by_task[task['task_id']]
                assert 0 <= c <= n
                values.append(1 - comb(n - c, k) / comb(n, k))
            scores[f'pass@{k}'] = round(100 * sum(values) / len(values), 2)
        print(dataset, label, {'tasks': len(tasks), 'base_pass': base,
                               'detected': len(detected), 'surviving': base - len(detected), **scores})
PY
```

| Benchmark | Phương pháp | PUT phát hiện / PUT qua base | pass@1 / pass@5 / pass@10 (%) |
|---|---|---:|---:|
| HumanEval | ConceptTesting Qwen | 110/1.598 | 90,73 / 96,16 / 96,95 |
| HumanEval | ConceptTesting GLM | 149/1.598 | 88,35 / 93,86 / 94,51 |
| HumanEval | CrossHair | 53/1.598 | 94,21 / 97,38 / 97,56 |
| HumanEval | Pynguin DYNAMOSA | 54/1.598 | 94,15 / 97,39 / 98,17 |
| MBPP+ | ConceptTesting Qwen | 1.064/3.151 | 55,21 / 67,47 / 71,16 |
| MBPP+ | ConceptTesting GLM | 1.104/3.151 | 54,15 / 66,26 / 69,84 |
| MBPP+ | CrossHair | 606/3.151 | 67,33 / 79,02 / 82,01 |
| MBPP+ | Pynguin DYNAMOSA | 847/3.151 | 60,95 / 73,27 / 76,98 |

Các hàng công cụ của khóa luận báo riêng CrossHair và Pynguin. Trên HumanEval, CrossHair/Pynguin có lần lượt 326/642 input mới qua oracle và 997/1.107 PUT nhận input. Trên MBPP+, các số tương ứng là 1.062/2.259 input và 2.903/2.810 PUT. Trong `result_digest.json`, đọc từng arm ở `arms` và `pass_at_k`; field `pass_at_k` của tool dùng tỷ lệ từ 0 đến 1, còn `summary.json` của đánh giá chéo lưu phần trăm. Ngân sách sinh mã DeepSeek ở `config.json` là temperature 0,8, top_p 0,95, tối đa 4.096 token/sample, DeepInfra FP8, reasoning low. Chạy lại sinh mã hoặc tìm kiếm công cụ là workload mới, tách khỏi việc tổng hợp checkpoint ở đây.

### Đối chiếu loại sai khác và ví dụ cụ thể

Bảng SG/NL/QTG trong khóa luận ưu tiên một PUT có hai lượt cùng `fail`, sau đó hai lượt cùng `error`, rồi hai lượt cùng `timeout`. Đọc `arm_indices` và `detected_put_ids` ở `tasks/<id>/result.json`, sau đó lấy các input gây lỗi từ `outcomes[put_id].failing`. Quan sát nằm trong `evaluation/<put_id>_0.json` và `evaluation/<put_id>_retry_1.json`, với `outcomes[put_id].retested` chỉ ánh xạ chỉ số của lượt xác nhận. Hàm [evaluation_observations()](src/modular/detection_kinds.py) thực hiện ánh xạ này. Các bảng giao dùng loại của ConceptTesting cho PUT được cả hai phương pháp phát hiện.

Trong [detection_kinds.py](src/modular/detection_kinds.py), nhóm `resource` còn gộp `MemoryError` và `RecursionError`. Khi kiểm bảng SG/NL/QTG, đếm theo cặp trạng thái nêu trên để giữ các exception này trong cột ngoại lệ của khóa luận.

```bash
python - <<'PY'
import ast
import json
import os
from collections import Counter
from pathlib import Path

from src.modular.detection_kinds import evaluation_observations

ct = Path(os.environ['CT_RUN'])
representatives = set()
for task in json.loads(Path(os.environ['COHORT']).read_text())['tasks']:
    seen = set()
    for program in task['programs']:
        key = ast.dump(ast.parse(program['code']), include_attributes=False)
        if key not in seen:
            representatives.add((task['task_id'], str(program['id'])))
            seen.add(key)
priority = ['SG', 'NL', 'QTG', 'mixed']
pairs = {('fail', 'fail'): 'SG', ('error', 'error'): 'NL', ('timeout', 'timeout'): 'QTG'}
by_arm = {}
for root in [ct / 'vf3', ct / 'control_flow', Path(os.environ['NAIVE_RUN'])]:
    for path in root.glob('tasks/*/result.json'):
        row = json.loads(path.read_text())
        for arm, data in row.get('arms', {}).items():
            mapping = by_arm.setdefault(arm, {})
            for put_id in data['detected_put_ids']:
                if (row['task_id'], str(put_id)) not in representatives:
                    continue
                outcome = row['outcomes'][str(put_id)]
                observations = evaluation_observations(path.parent, str(put_id), outcome)
                indices = set(row['arm_indices'][arm]) & set(outcome['failing'])
                kinds = {pairs.get(tuple(o['status'] for o in observations[i]), 'mixed') for i in indices}
                mapping[(row['task_id'], str(put_id))] = min(kinds, key=priority.index)
concept = {}
for arm, mapping in by_arm.items():
    if arm == 'plain':
        continue
    print(arm, dict(Counter(mapping.values())))
    for key, kind in mapping.items():
        concept[key] = min([concept.get(key, kind), kind], key=priority.index)
plain = by_arm['plain']
print('ConceptTesting', dict(Counter(concept.values())))
for label, keys, source in [
    ('shared', concept.keys() & plain.keys(), concept),
    ('CT_only', concept.keys() - plain.keys(), concept),
    ('Naive_only', plain.keys() - concept.keys(), plain),
]:
    print(label, dict(Counter(source[key] for key in keys)))
functional = by_arm['ep_bva_vf3_hybrid'].keys() | by_arm['decision_table_vf3_hybrid'].keys()
cf = by_arm['control_flow_obligation_v1_repair']
print('CF_only', dict(Counter(cf[key] for key in cf.keys() - functional)))
PY
```

Để kiểm witness tab của HumanEval/125 đi kèm phần minh họa ở Chương 3, dùng run Qwen HumanEval đã chọn trong `CT_RUN`. Các file cần mở lần lượt là `control_flow/tasks/125/calls/` để xem prompt/response, `control_flow/tasks/125/inputs.json` để xem input giải mã, `control_flow/tasks/125/oracle_valid.json` để tìm `b\ta` ở chỉ số 3, `control_flow/tasks/125/result.json` để xem PUT 0 và `control_flow/tasks/125/evaluation/0_0.json`, `0_retry_1.json` để đối chiếu hai quan sát.

### Đối chiếu Pynguin LLDYNAMOSA với ConceptTesting

```bash
export CT_RUN=src/results/4x4Strat/vf3_control_flow_he-py_35ce674c-29f1-4187-ac63-5321fbd7561e
export COHORT=src/results/cohort_he-py.json
export PYNGUIN_RUN=src/results/pynguin_aligned_eval/007852bd-e96a-4255-92dd-a2a183c3111e
python -m src.scripts.union_results --sources "$CT_RUN/vf3" "$CT_RUN/control_flow" "$PYNGUIN_RUN/pynguin"
python -m json.tool "$PYNGUIN_RUN/capture_stats.json"
python -m json.tool "$PYNGUIN_RUN/result_digest.json"
```

Đặt `CT_RUN` về run **Qwen HumanEval** trước khi dùng nhóm lệnh này. Checkpoint gốc ghi Pynguin **73/1.345 PUT**. Để khớp bảng sau lọc AST, chạy thêm đoạn dưới. Kết quả là Pynguin **71/1.272 PUT**, phần giao **62**, chỉ Pynguin **9**, chỉ ConceptTesting **66** và hợp **137**. `capture_stats.json` ghi 1.417/1.450 PUT sinh được file pytest. `result_digest.json` ghi 1.196 input mới qua oracle. Sau lọc AST, 1.102/1.272 PUT nhận input. `config_snapshot.json` ghi nguồn capture, oracle một lượt, timeout tám giây và chi phí generation lịch sử 251 call/505.490 token.

```bash
python - <<'PY'
import ast
import json
import os
from pathlib import Path
from src.scripts._formatting import collect_run_results

keep = set()
for task in json.loads(Path(os.environ['COHORT']).read_text())['tasks']:
    seen = set()
    for program in task['programs']:
        key = ast.dump(ast.parse(program['code']), include_attributes=False)
        if key not in seen:
            keep.add((task['task_id'], str(program['id'])))
            seen.add(key)
ct = Path(os.environ['CT_RUN'])
full = collect_run_results([ct / 'vf3', ct / 'control_flow'])
pg = collect_run_results([Path(os.environ['PYNGUIN_RUN']) / 'pynguin'])
a = {tuple(key) for key in full['union']['detected_pairs']} & keep
b = {tuple(key) for key in pg['union']['detected_pairs']} & keep
print({'CT': len(a), 'Pynguin': len(b), 'shared': len(a & b),
       'CT_only': len(a - b), 'Pynguin_only': len(b - a), 'union': len(a | b)})
PY
```

Source sinh và capture gốc nằm ở `final/out/humaneval_pynguin_lldynamosa_openrouter.r5Tinf/`, gồm `config_snapshot.json`, `run.py`, `generation.py`, `model_bridge.py`, `pytest_worker.py`, `replay.py` và `tasks/`. Bản đối sánh khóa luận lấy toàn bộ capture rồi chấm lại ở `PYNGUIN_RUN/pynguin/tasks/`. Adapter [src/modular/pynguin/](src/modular/pynguin/) hiện cấu hình DYNAMOSA. Entry point CLI cho cấu hình lịch sử **LLDYNAMOSA + GLM, 120 giây/PUT** chưa được chuyển vào `src/`. Nhóm lệnh trên tái tính đối sánh từ checkpoint đã chấm.

### Chạy lại oracle/PUT hoặc sinh một run mới

**Chấm lại input đã lưu.** Lệnh dưới dùng baseline Plain Qwen HumanEval, chạy oracle/PUT bằng code hiện tại và ghi sang output mới. CLI lấy cấu hình evaluator từ `modular_manifest.json` của run nguồn. Các thư mục `vf3/` và `control_flow/` của bốn run lịch sử chỉ có checkpoint theo task, thiếu manifest cấp stage mà CLI rescore yêu cầu. Các lệnh tổng hợp phía trên vẫn đọc trực tiếp được chúng. [rescore.py](src/modular/rescore.py)

```bash
export NAIVE_RUN=final/out/plain_4x4_ae60d6d8-a4ac-49b7-9881-ffe8cf673b54
export COHORT=src/results/cohort_he-py.json
rescore_dir="final/out/thesis-rescore-$(date +%Y%m%d-%H%M%S)"
python -m src.modular.rescore --source-run "$NAIVE_RUN" --cohort "$COHORT" --artifacts "$rescore_dir"
```

**Sinh lại PUT Qwen/GLM theo lô.** CLI dùng [generate_puts()](src/benchmarks/PUT_generation.py) với tối đa bốn candidate/lượt, bốn lượt/task, mục tiêu chín PUT, temperature 0,9 và giữ các source trùng khi sinh/chấm. Phép lọc AST ở trên được áp dụng lúc tổng hợp số PUT. Ví dụ Qwen HumanEval bên dưới chọn toàn bộ 164 task. Với MBPP+, dùng `--datatype mbpp-py --num-tasks 378`. [generate_puts.py](src/scripts/generate_puts.py)

```bash
python -m src.scripts.generate_puts --datatype he-py --mode fresh --num-tasks 164 \
  --puts-per-task 9 --model-backend qwen --model-name qwen3.5-27b-awq \
  --timeout 8 --output "final/out/thesis-new-puts-$(date +%Y%m%d-%H%M%S)/cohort.json"
```

**Sinh lại ConceptTesting hoặc Plain.** Dùng [vf3_control_flow.py](src/benchmarks/vf3_control_flow.py) cho chuỗi EP/BVA + DT → ControlFlow, và [modular/run.py](src/modular/run.py) với `--arms plain --input-budget 20` cho Naive LLM. Cả hai cùng nhận cohort đã chọn. Sau `--prepare`, đối chiếu `config_snapshot.json` với cấu hình run gốc trước khi thực thi.

| Benchmark, mô hình | ConceptTesting — completion/context token mỗi call | Plain — completion/context token mỗi call |
|---|---:|---:|
| HumanEval Qwen | 10.000 / 40.128 | 4.096 / 12.288 |
| HumanEval GLM | 65.536 / 95.664 | 65.536 / 95.664 |
| MBPP+ Qwen | 10.000 / 20.480 | 6.144 / 40.960 |
| MBPP+ GLM | 65.536 / 95.664 | 65.536 / 81.920 |

CLI chuẩn bị mặc định 4.096/12.288 token. Ví dụ dưới ghi lại các budget thực tế của run Qwen HumanEval trước khi gọi model. EP/BVA và DT giữ hai lượt, tối đa 20 input/lượt. ControlFlow dùng arm `control_flow_obligation_v1_repair`.

```bash
export NEW_CT="final/out/thesis-new-ct-$(date +%Y%m%d-%H%M%S)"
python -m src.benchmarks.vf3_control_flow "$NEW_CT" --prepare --dataset he-py \
  --cohort "$COHORT" --model-backend qwen --model-name qwen3.5-27b-awq
python - <<'PY'
import json
import os
from pathlib import Path

path = Path(os.environ['NEW_CT']) / 'config_snapshot.json'
config = json.loads(path.read_text())
config.update(completion_tokens=10000, context_tokens=40128, generation_workers=6)
path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + '\n')
PY
python -m src.benchmarks.vf3_control_flow "$NEW_CT"
python -m src.modular.run --mode run --dataset he-py --cohort "$COHORT" \
  --arms plain --input-budget 20 --input-tokens 4096 --context-tokens 12288 \
  --model-backend qwen --model-name qwen3.5-27b-awq \
  --artifacts "final/out/thesis-new-plain-$(date +%Y%m%d-%H%M%S)"
```

Với GLM, chọn `--model-backend openrouter --model-name z-ai/glm-5.3-flash`, nạp key vào môi trường theo phần cài đặt và dùng budget của đúng hàng. `config_snapshot.json` lưu cấu hình run, request gốc có tham số của từng call. Bộ ZIP hiện tại đã khôi phục từ backup gốc, giữ feedback, diagnostic và runtime snapshot có sẵn khi đóng gói. Source hiện hành đã khôi phục feedback đo membership/hit cho EP/BVA, DT và ControlFlow. Các run feedback mới, quota-matched Plain hoặc LLDYNAMOSA DeepSeek có thư mục riêng và chỉ được dùng khi bảng khóa luận chỉ rõ chúng. Run mới dùng source hiện tại có thể cho input khác. Kết quả số trong Chương 4 được đối chiếu từ artifact đã lưu, không cần runtime snapshot. Thời gian chấm lại còn phụ thuộc CPU và tải máy.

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
│   ├── rerun_control_flow.py      Chạy lại CF từ VF3 đã lưu, tùy chọn cohort lọc AST
│   ├── run_matched_plain.py       Baseline Plain theo quota input LLM của từng task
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
- [Nguồn khóa luận](Thesis___Template__Copy_/README.md) trình bày phương pháp và kết quả đối sánh. Ví dụ HumanEval/125 ở Chương 3 dùng checkpoint trên máy thực nghiệm. Tra input `b\ta` của ControlFlow trong `oracle_valid.json`, rồi đối chiếu hai lần chấm PUT 0. Tham chiếu trả `['b', 'a']`, còn PUT trả `1`.
