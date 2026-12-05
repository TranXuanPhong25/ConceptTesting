# Input-generation benchmark

Từ repo root, chạy `final/.venv/bin/python -m src.modular.run --help` để xem các tùy chọn. Chọn phương pháp bằng `--arms`. Mặc định là `plain`; các lựa chọn khác gồm `ep_bva_vf3_hybrid`, `decision_table_vf3_hybrid`, `control_flow`, `control_flow_4tool` và `control_flow_obligation_v1_repair`.

Các arm dùng chung `BenchmarkPipeline`, được chọn bằng `arms`. Runtime hiện chỉ
đọc `modular_manifest.json` và `modular_summary.json`; không fallback sang
`manifest.json`/`summary.json` của pipeline cũ.

## Saved inputs và evaluation — giản lược validation (17/11/2026)

Generation lưu inputs trước evaluation; không tạo `generation_frozen.json` hoặc quét source hashes. Manifest ghi task IDs, arms, settings, model và môi trường thực tế; không dùng để reject vì khác run cũ. Treatment/concept diagnostics của `MethodInputGenerator` không chặn evaluation.

Rescore đọc input hiện có, giữ nguyên labels/config metadata mà không khởi tạo generator cũ hay model. Không ép input count theo budget generation cũ. Rescore phải dùng output directory mới ngoài source run. Input sai literal/signature/type/domain được ghi rejection, không tính thành detection và không làm fail cả task. Sandbox, timeout, reference stability và confirmation vẫn giữ.

`--mode replay` và rescore `--replay` chỉ đọc per-task `result.json` rồi tổng hợp counts; không chạy generation, reference hoặc PUT, không so với summary/hash cũ. Union đọc `result.json`, `oracle_valid.json` và evaluation observations để tính unique PUT/input attribution, kinds và comparisons. Các summary này mô tả lần evaluation đã lưu; sửa `inputs.json` không tự thay outcomes cũ.


## Hướng phát triển từ V2 — quyết định 17/11/2026

Giữ `ep_bva_v2` và `decision_table_v2` làm nền cho bước tiếp theo. Saved Gemini
comparison cho thấy feedback hiện tại dùng 2,41 lần known tokens của V2 nhưng
chưa vượt V2 về tổng PUT detections; sửa interface không chứng minh tăng chất
lượng test. Chi tiết: `final/out/gemini_replacement_gate_recovery_20261117_145702/FEEDBACK_V2_VF3_COMPARISON.md`.

Bước đầu chỉ dùng ablation có sẵn `CatalogueSettings(catalogue=False)` / CLI
`--catalogue-off`: giữ V2 technique guidance, fault-oriented reasoning guidance,
soft examples và public visibility; model chỉ cần trả `inputs` với named
`arguments`. Không yêu cầu catalogue, executable predicates, `covers` hoặc
fault-hypothesis annotations. Đây là ablation của V2, không phải method mới.

So với V2 gốc, chỉ đổi yêu cầu output catalogue. Giữ một call/task/arm, cùng
input budget, model, context/completion cap, sampling, frozen data, reference và
scorer. Không giảm token cap cùng lúc để tránh lẫn hai nguyên nhân. `catalogue=off`
nghĩa là concept guidance vẫn có, nhưng mechanical concept coverage không được đo;
không báo coverage là 0% hoặc 100%.

Đánh giá bằng union PUT detections ngoài baseline, gained/lost PUT, wrong-value,
exception/resource, valid inputs, calls và tokens thực tế. Một input mới hữu ích
chưa đủ chứng minh cải thiện ổn định; không mở rộng cohort hoặc retune trên các
PUT vừa biết lỗi để cứu một kết quả yếu. Giữ raw responses và source provenance.

Chỉ thêm feedback sau khi bước đơn giản có evidence: một thay đổi/lần, một gap
cụ thể gắn với kỹ thuật kiểm thử và evidence được kiểm tra, output tiếp tục chỉ
là inputs. Metadata không chặn input hợp lệ; oracle vẫn sau generation. Không nối
replacement/Obligation/CF thành một pipeline mới trong bước này. Các cơ chế đó
và checkpoint lịch sử vẫn giữ để đối chiếu.

Chưa launch run mới. Preparation và prompt check ở
`final/review/v2_inputs_only_20261117.json`; cần snapshot cùng data/reference của
baseline và independent review trước khi người dùng quyết định chạy.

```text
frozen PUT cohort → input preparation → input generation
→ lưu inputs → reference/domain checks
→ catalogue measurement (EP/BVA/DT) → PUT evaluation → report
```

## Code ở đâu

| Module | Trách nhiệm |
|---|---|
| `pipeline.py` | Điều phối generation/evaluation, ghi manifest và run lock |
| `generators/` | Interface sinh input có thể thay thế; đọc saved inputs hiện có |
| `__init__.py` | Registry chọn arm cho CLI và pipeline |
| `plain/` | Naive baseline sinh input trực tiếp |
| `common/` | Interface và cơ chế chung cho các arm dùng model |
| `control_flow/` | ControlFlow và biến thể 4-tool dùng chung engine C1/C2, Hypothesis và coverage feedback. [Contract và budget](control_flow/README.md) |
| `tool_sampling/`, `pynguin/` | Generator, cấu hình và logic riêng cho từng hướng tool |
| `spec_obligation/` | CF Obligation Repaired. [Protocol](spec_obligation/README.md) |
| `black_box/ep_bva.py`, `black_box/decision_table.py` | Guidance, schema catalogue và tóm tắt catalogue cho lượt tự audit |
| `black_box/vf3_hybrid.py`, `black_box/vf3_hybrid_schema.py` | Engine VF3 hai lượt và schema response dùng chung |
| `black_box/catalogue.py`, `black_box/catalogue_membership.py` | Kiểm tra catalogue, đo coverage class, boundary, rule và đối chiếu covers |
| `black_box/catalogue_response.py` | Đọc JSON catalogue và phục hồi các input record đầy đủ khi response lỗi format |
| `catalogue_reporting.py` | Report tiếng Việt, matched-budget comparison và token accounting theo arm |
| `call_builder.py` | Encode named arguments thành Python literals |
| `../benchmarks/datasets.py`, `cohort.py` | Load specs/domain metadata/references và frozen PUT cohort |
| `references.py` | Chọn corrected HumanEval+ reference |
| `reference_oracle.py` | Kiểm domain, chạy reference lấy expected output |
| `put_evaluation.py` | Chạy PUT một lần; hỗ trợ `confirm_first_failures` và `full_two_repeats` |
| `../runtime/execution.py` | Tạo subprocess và sandbox `bwrap` |
| `../runtime/worker.py` | Load Python function và gọi bằng `args`/`kwargs` |
| `../models/model.py`, `../models/vertex.py` | Qwen transport và LangChain Vertex AI; CLI chọn `--model-backend qwen\|vertex` |
| `../runtime/checkpoint.py` | Ghi request/response và giữ lịch sử retry |
| `calls.py` | Adapter `RecordedModelCalls` / `CachedModelCalls` cho pipeline |

`prompt + canonical_solution` tạo thành reference source hoàn chỉnh. Worker load
source bằng `compile`/`exec`, lấy function theo `entry_point`, rồi gọi với input.
Reference source và output chỉ được dùng sau input freeze.

PUT evaluation dừng sau lần đầu nếu input pass. Input fail/error/timeout được
chạy lại cùng seed; chỉ tính detection khi lần hai cũng fail/error/timeout.
`outcomes.retested` lưu index gốc của các input chạy lại, theo thứ tự kết quả
trong checkpoint `evaluation/<program_id>_retry_1.json`. `unstable` chỉ kiểm tra
status thay đổi trong nhóm này; input pass lần đầu không được kiểm tra stability.
Modular oracle kiểm tra domain và chạy reference một lượt cho mỗi input.

Mỗi input của reference và PUT chạy trong một sandbox riêng.

## Chạy

```bash
final/.venv/bin/python -m src.modular.run --mode run \
  --cohort final/out/cohorts/qwen35_27b_humaneval164/cohort.json \
  --artifacts final/out/plain_ep_dt_v2 \
  --arms plain ep_bva_vf3_hybrid decision_table_vf3_hybrid --input-budget 20
```

Transport đọc configuration từ environment hoặc private env file hiện có.
`--mode replay` là default và tổng hợp verdict từ `tasks/*/result.json` đã lưu.
Không cần runtime snapshot, request, model, API key hoặc source/settings của run cũ.
Thiếu result của task được yêu cầu thì báo thiếu artifact, không chạy bù.
CLI không còn các option concept/V11 hoặc legacy adapter.

## Testing arms EP/BVA/DT

Các arm dùng chung visibility, input budget, CallBuilder, freeze, corrected
reference và scorer. Mỗi task/arm có tối đa một generation
completion, không có feedback loop. Guidance kỹ thuật dài không quá 8 dòng;
schema catalogue và shared input instructions là phần riêng.

| Arm | Vai trò |
|---|---|
| `ep_bva_v2` | Behavioral equivalence classes và boundary values, với fault hypotheses |
| `decision_table_v2` | Boolean conditions và feasible rules, với fault hypotheses |

Các arm EP, BVA và DT v1 cùng `boundary_value_analysis/` cũ đã được gỡ bỏ khỏi codebase.

Decoder catalogue giữ inputs hợp lệ khi catalogue thiếu/sai, ghi
`catalogue_invalid` thay vì loại toàn response. Expected outputs chỉ do reference
cung cấp sau freeze. Các selector máy đọc được gồm parameter value, length,
count và parsed int/float; float neighbor dùng `math.nextafter` khi không có step
theo spec. Pydantic kiểm schema; `itertools` xử lý combinations/products có cap.
Catalogue measurement dùng predicate Python. Biểu thức được kiểm cú pháp và tên,
rồi đo membership trên input. Kết quả phải là `bool`; lỗi khi đo được ghi là `unknown`.
Bước đo chỉ đọc input, không gọi PUT/reference hoặc dùng expected outputs.

`catalogue_measurements.json` thêm `observed`: EP dùng class `predicate` hoặc
input selector/members/interval cũ; DT dùng `condition_predicates` (condition ID
→ boolean expression trên đúng tên parameters), với condition values là boolean
hoặc `T`/`F`. Điều kiện nhiều giá trị chưa hỗ trợ được ghi `unknown`. Original
rule coverage dùng declared feasible `original_rules`; khi không có metadata
merge, unmerged rules có thể làm originals. Không suy feasibility từ predicate.
BVA kiểm từng target value trong đúng context; boundary chỉ `hit` khi đủ target
values, còn single-fault/nominal được đo riêng trong các field cũ.

Mỗi obligation có `hit/miss/unknown`, `input_indices` trong danh sách survivors
và `source_input_indices` trỏ về index trong batch inputs của arm. `label_checks`
ghi covers sai, covers chưa kiểm được và hits chưa khai. Summary đếm obligations,
không phải inputs; thiếu original denominator ghi null. Predicate lỗi/unsupported,
selector không đọc được hoặc hết budget ghi unknown, không gộp vào miss.
Budget mỗi task/arm: tối đa512predicate checks, ngừng bắt đầu check mới sau5giây;
extended sandbox call đang chạy có timeout riêng2giây. Cache condition checks
để không evaluate lại cùng expression/input. Base coverage vẫn pending.

VF3 giữ nguyên guidance, soft example và fault-hypothesis note của v2. Schema
chấp nhận và lưu annotation. Prompt chung giữ đủ visible PUTs, kể cả khi chỉ
chạy Plain. Arm dùng prompt chung báo `prompt_too_large` nếu vượt giới hạn.
Lượt tự audit của VF3 dùng lại toàn bộ prompt ban đầu và cũng báo
`prompt_too_large` nếu vượt giới hạn.

VF3 (`ep_bva_vf3_hybrid`, `decision_table_vf3_hybrid`) dùng JSON Schema qua transport có sẵn,
không sửa notebook hoặc cài decoder. Mỗi lượt có budget cố định 20 input. Lượt
tự audit bổ sung input mới, đưa trần tổng lên 40 input mỗi task mỗi arm.
Input xác định trùng cohort base_input_keys hoặc input đã retained bị loại trước coverage/quota.
Plain vẫn20inputs. VF4 đã retired15/11/2026; implementation không còn trong active source.
Theo yêu cầu rollback ngày 03/12/2026, generation đã khôi phục feedback/hit từ
runtime của run GLM HumanEval `233ea45e` được dùng trong khóa luận. Sau lượt đầu,
EP/BVA và DT đo membership trước oracle, ghi `round_0_feedback.json` và gửi
`missed_targets`, `unknown_targets`, lỗi metadata sang lượt hai. Sau lượt hai
ghi `round_1_feedback.json`. Catalogue lượt đầu được giữ nguyên; reporting sau
oracle vẫn đo trên input được reference chấp nhận. Predicate lỗi hoặc không hỗ
trợ ghi `unknown`. Snapshot nguồn và artifact lịch sử không bị sửa; provenance
và các khác biệt I/O nằm trong `final/review/hit_rollback_20261203/manifest.json`.

VF3 argument schema dùng annotation hiện có: integer±2^32, list<=30items,
string<=1000characters; kiểu chưa hỗ trợ dùng generic JSON và validation sau decode.
Đây là generation limits, không phải spec/domain boundaries. EP bắt buộc executable
predicate. BVA context/nominal bị khóa theo tên parameters; unsupported selectors
và semantic grounding vẫn phải report riêng, không coi schema là bằng chứng đúng spec.

Treatment gate giữ riêng readiness của method: `spec_obligation` phải trả
`obligations` hoặc explicit reason cho empty result; native observation trên ít
nhất một candidate hợp lệ mới cho `measured`. Không có obligation/native evidence
thì inputs vẫn được lưu để chẩn đoán nhưng treatment không được báo `applied`.
`context:null` chỉ chuẩn hóa thành `{}`; không tạo metadata còn thiếu. Đây là
readiness gate, không phải semantic bug proof hoặc superiority claim.

Ngày15/11/2026, shared prompt và soft BVA khôi phục wording nhỏ/bounded từ Git,
bỏ lời gợi ý large inputs/PUT timeout và câu numeric cap trong prompt. Schema cap
ở trên vẫn giữ; wording cũ “execution under 3 seconds” là hướng dẫn generation,
không đổi native timeout8s. Frozen runtimes/results lịch sử giữ nguyên.

Ngày17/11/2026, user yêu cầu gỡ VF3 replacement và DT prompt rollback.
Implementation, CLI allowlist, factories và launcher của hai hướng đã gỡ;
VF3 append catalogue (`ep_bva_vf3`, `decision_table_vf3`) vẫn giữ20+10.
Historical output/checkpoint/source snapshots và read-only comparison readers
vẫn giữ. Các hướng VF4, validated V2, Simple discovery và Native Tool Agent đã
retire từ trước, không có active implementation để khôi phục. Control-flow,
spec obligation, LargeInput và Pynguin chưa được user chọn xóa. Chi tiết phạm vi,
kết quả và lý do: [cleanup log](../../review/retired_arms_cleanup_20261117.md).

DT VF3 chọn số conditionsC1..Cn theo spec, không có hard cap số conditions.
Table object phải có tất cả2^nrowsRbits, được local validator kiểm tra
(R01=C1false,C2true). LLM viết predicate/action/feasibility/reason; code dựng
Boolean assignments và legacyoriginal_rules/rules views. Không có hai bảng
độc lập hay redundant model exclusions để mâu thuẫn nhau. JSON Schema đảm bảo row shape; local validation kiểm tra tên/bit-width/đủ combinations.
Completion token budget vẫn giới hạn độ dài thực tế; bảng lớn có thể thiếu hoặc truncate,
được báo metadata error và có tối đa một lượt repair; không claim catalogue bao hết spec.

Coverage hiện chỉ dùng **novel inputs đã qua domain/reference**. `covers` là
self-report, không phải chứng minh class membership. Mechanical checks chỉ đo
phần có metadata đủ; prose, tính đầy đủ/rời nhau của partition, semantic grounding
và base-call coverage còn `pending`. DT coverage dùng feasible rules gốc;
merged rule ID không tự phủ tất cả original combinations. `budget_limited`
được tính khi declared design/Cartesian size vượt input budget; thiếu dữ liệu
để tính thì giữ `pending`, không suy ra từ coverage thấp. Xem
[plan](../../PLAN_TESTING_ARMS.md) và [PREREG](PREREG.md) trước run mới.

`bva_robust` chỉ gọi model nếu metadata của task có
`testing_arms.out_of_domain_behavior_defined=true` và `testing_arms.spec_evidence`
không rỗng. Không có eligibility này thì `not_applicable` và không gọi model;
shared domain/reference vẫn kiểm mọi generated input.

CLI dùng mặc định 8.192 completion token mỗi call và 16.384 context token. Có thể đổi bằng `--input-tokens` và `--context-tokens`.

## Input generation và reference

Inject `InputGenerator` hoặc truyền các method bằng `arms`. Interface và ví dụ ở
[generators/README.md](generators/README.md). Method dùng chung base class
`InputGenerationMethod`.

Corrected references mặc định là HumanEval+ v0.1.10, chỉ gồm reference source và
metadata, không chứa hidden input arrays. Xem [reference data](../data/humanevalplus_v0.1.10_references.json).
`TaskReferencePrograms` chỉ dùng khi được truyền tường minh cho diagnostics hoặc
synthetic fixtures. Rescore giữ nguyên các input đã freeze:

```bash
final/.venv/bin/python -m src.modular.rescore \
  --source-run <saved-run> --cohort <cohort.json> --artifacts <new-output>
```

## Sandbox và checkpoint

Mỗi input được thực thi trong sandbox mới. Run mới và rescore tự thực thi reference
và PUT. Resume dùng lại checkpoint của run nguồn. Replay đọc kết quả đã lưu.

## Kiểm tra

```bash
final/.venv/bin/python -m pytest src/modular/tests -q
```

Tests bao gồm sandbox execution, plain/BVA integration, corrected references,
freeze barrier, cache invalidation/reuse, manifest drift, read-only replay và
transport/retry. Dependency test chặn import historical research packages để bảo
đảm pipeline hiện tại chạy độc lập. Results/checkpoints cũ được giữ để truy nguyên. Code concept và baseline cũ đã
được gỡ; chỉ còn một runtime cho pipeline hiện tại.


## V2: behavioral rules, Fault Hypotheses và soft examples

`ep_bva_v2` và `decision_table_v2` ghép guidance mới với1soft example/technique.
V1giữ làmcontrol. Examples productionpackaging/Werkzeug có provenance và
verification ở[nguồn examples](../../final/research/testing_arm_examples/README.md).
Fault Hypotheses làoptionalannotationclass/rule,không phảiconfirmedbug hoặc
executablepredicate. Input expectedoutputs vẫn do correctedreference saufreeze.

Userchọnsmoke6fourarms24logicalcalls,20inputs/task/arm,completion4096/context8192,
nativetimeout8. Followup chờ BOTHfullruns hiện tạiCompleted vàverifiedevaluation/
source/replay;frozenJSON+code snapshot trướcwait,khônggọi model khiwait. Source
prompts v1không đổi;comparison đo cảinstruction+examples,khôngisolatehypothesis.
Xem[planv2](../../PLAN_TESTING_ARMS_V2.md) vàPREREG trước kết quả mới.

## Tool sampling EP/BVA/DT (opt-in)

`ToolInputGenerator` dùng shared catalogue/membership, candidate ledger và Hypothesis.
Planner `allpairspy` đề xuất tổ hợp. Hypothesis tìm concrete input cho các tổ hợp đó.
Các artifact sau freeze ghi nhận selection loss.
[Cách gọi, artifacts và giới hạn](../../../research/testing-tools-ep-bva-dt-2026-11-09/IMPLEMENTATION.md).

### Independent signed target controls

`ToolInputGenerator(..., semantic_controls=<task-ID → signed controls>)` và CLI
`--tool-config` nhận optional `semantic_controls`. Khi supplied, mọi target phải
qua independent positive/negative membership checks trước freeze/reference/PUT;
missing/unknown/mismatched controls fail gate. Infeasible target không cần fake
positive; full-domain target không cần fake negative nhưng phải có explanation.
Checks này đối chiếu membership với nhãn độc lập trên input bind được.
Controls/provenance nằm trong manifest configuration. Labels chỉ cung cấp evidence
trên các ví dụ đã gán nhãn.
Generic helpers thêm distinct_count, bounded sequence membership/type/stride/
congruence và overlap; không có task-ID dispatch trong checker/constructors.

### Membership Python

Catalogue VF3 và source-bound obligations sinh predicate Python. Dùng `and`,
`or`, `not`, `len(xs)`, `"A" in s` và `all(x > 0 for x in xs)`. Evaluator dùng
bubblewrap cho các biểu thức mở rộng như generator và string method. VF3 đo
membership để reporting sau oracle, không đưa kết quả đo vào lượt sinh tiếp theo.
Oracle kiểm contract gốc sau freeze.

`response_audit` phân biệt preparation dùng được một phần với fully_supported.

## Source-bound obligation arms — 2026-11-13

Chọn `control_flow_obligation_v1_repair` để dùng bản repaired lấy từ worktree.
[Protocol hiện tại và lịch sử](spec_obligation/README.md).


## LargeInput stress arm

`large_input` dùng một model call/task, sinh input stress trong contract; không catalogue
hoặc feedback từ PUT. Numeric magnitude cap2^32, string/container length cap1000,
cap nhỏ hơn trong spec/contract luôn ưu tiên. Lọc literal/cap và supported-domain trước
freeze; contract unsupported giữ unknown, không claim valid. Chỉ input qua hai lượt
independent reference/domain checks mới đến PUT scoring. Defaults20inputs/task,
không refill hoặc tự mở budget khi model trả ít input. CLI dùng `--arms large_input`;
backend/model được truyền qua `--model-backend vertex --model-name gemini-3.1-flash-lite`.
Không tự đổi default arm hoặc sửa VF3.

Resource accounting phải đếm mọi confirmedresourcewitness, kể cả PUT đồng thời có
wrong-value/crash; report thêm strict both-resource và subtype. Reference accepted
trong cùng limits không chứng minh asymptotic complexity/time ratio. Full run được
người dùng cho phép15/11/2026 dùng frozen cohort/reference cũ và runtime riêng;
workspace hiện có thể có reference mới, nên comparison tiếp cần pin source rõ ràng.

Catalogue reflection (`ep_bva_reflection`, `decision_table_reflection`) dùng2calls/task và cùng final input budget: catalogue + public rationale + initial inputs ở lượt1; exact history + checklist bắt buộc theo slides ở lượt2,chỉ output final inputs. Không tool/oraclefeedback trước freeze;metadata thiếu/sai không block validinputs. Semantic compliance chưa được kiểm chứng độc lập. [Nguồn và giới hạn](../../../research/catalogue-reflection-2026-11-17/README.md). `scripts/prepare_catalogue_reflection.py` chỉ prepare full157snapshot; chỉ launch khi user yêu cầu. Recovery giữ calls/attempts cũ và không import parsedinputs sai.

`ep_bva_catalogue_then_inputs` và `decision_table_catalogue_then_inputs` tách design và instantiation: lượt1 chỉ catalogue + public rationale; lượt2 nhận nguyên history để sinh final inputs theo weak EP + normal BVA hoặc DT cơ bản. Không V2 fault hypotheses/soft examples hay tự review suite cũ. Accidental inputs ở lượt1 bị bỏ, chỉ lượt2 đi qua decoder/CallBuilder/domain/oracle hiện có. Hai calls/task/arm, final budget không tăng; catalogue sai chỉ diagnostic, semantic compliance chưa được kiểm chứng.

## Naive HumanEval GLM sinh đủ quota input — 04Dec2026

`src.scripts.run_matched_plain` ở các run chuẩn bị mới sinh bổ sung tới khi mỗi
task đủ quota input duy nhất trước oracle. Mỗi request giữ full spec, mã PUT,
contract, base tests và danh sách input đã giữ; yêu cầu **exactly** số còn thiếu.
Chỉ đếm input hợp lệ theo chữ ký, khác base tests và không trùng input đã có.
Oracle vẫn chạy sau khi toàn bộ generation đã freeze, nên số input qua oracle
có thể thấp hơn quota. Không dùng kết quả oracle/PUT để quyết định sinh bù.

Mỗi lượt có checkpoint riêng; resume không gọi lại lượt đã có response. Ba lượt
liên tiếp không thêm input mới làm task dừng `quota_not_reached`, run chưa hoàn
tất và chưa evaluation. Nếu full prompt kèm input đã giữ vượt context budget,
runner dừng, không tự cắt spec/PUT/contract. Số call và tổng token tăng theo số
lượt, không còn cùng budget với Naive một lượt.

Để chuẩn bị output mới từ input/call checkpoint của run một lượt đã chấm:

```bash
final/.venv/bin/python -m src.scripts.run_matched_plain \
  src/results/naive_glm_he_fill_quota_prepared_20261204 --prepare \
  --source src/results/4x4Strat/vf3_control_flow_he-py_233ea45e-4f9a-47ef-9a99-b0d9476bd56d \
  --baseline src/results/4x4Strat/plain_he-py_8c348def-4fbc-4ccd-a2d8-5523ff839805_recovered \
  --continue-from src/results/naive_glm_he_matched_llm_inputs_20261203_220706
```

Lệnh `--prepare` không gọi model hoặc chấm PUT. Output mới chỉ kế thừa call và
input lượt đầu, không nhập kết quả oracle/evaluation cũ. Run lịch sử không có
`generation_policy` vẫn giữ hành vi một call/task. Xem `config_snapshot.json`,
`input_quotas.json`, `tasks/*/quota_progress.json` và `REPORT.md`; usage của
continuation tách phần kế thừa và phần token mới.

Khi người dùng cho phép chấm phần đã sinh dù còn thiếu quota, dùng
`final/.venv/bin/python -m src.scripts.run_matched_plain <output> --evaluate-only`.
Chế độ này chỉ đọc round/input checkpoint, không tạo model hoặc nạp API key;
giữ cả task rỗng trong mẫu số, ghi phần thiếu và authorization trong
`evaluation_scope.json`. `complete` lúc này là đủ evaluation task, không xác
nhận đủ quota generation. Không sửa round và không gọi sinh bù theo oracle.
