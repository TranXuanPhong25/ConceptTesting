"""Parallel runner for ControlFlow + 4-tool tracing on HumanEval and MBPP+."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import json
import os
from pathlib import Path
import threading
import time

from src.benchmarks.datasets import DatasetLoader
from src.benchmarks.pipeline import load_candidates, materialize_cohort
from src.models import create_model
from src.modular.control_flow import ControlFlowFourToolArm
from src.modular.artifacts import ArtifactStore
from src.modular.calls import RecordedModelCalls
from src.modular.catalogue_reporting import usage_by_arm
from src.modular.cohort import call_usage, load_cohort
from src.modular.context import DEFAULT_INPUT_TOKENS, PipelineSettings, TaskContext
from src.modular.control_flow.tool_inputs import default_tool_runs_dir
from src.modular.generators.methods import MethodInputGenerator
from src.modular.pipeline import BenchmarkPipeline, generate_task_inputs
from src.runtime.artifacts import save

ROOT = Path(__file__).resolve().parents[3]
NATIVE_LOCK = ROOT / "src/results/runs/.boundary_native.lock"
DEFAULT_HE_COHORT = ROOT / "restored/src/results/plain-full164/runtime/cohort.json"


def _render_vietnamese_report(dataset: str, digest_obj: dict) -> str:
    label = "HumanEval" if dataset == "humaneval" else "MBPP+"
    arm = digest_obj["arms"]["control_flow_4tool"]
    cf = digest_obj.get("control_flow_4tool", {})
    union = digest_obj.get("tools4_union", {})
    usage = digest_obj.get("tester_calls", {})
    cfg = digest_obj["config"]
    lines = [
        f"# Kết quả Control-flow + 4-tool trace · {label}",
        "",
        (
            f"**Kết luận ngắn**: `control_flow_4tool` phát hiện **{arm['detected']}/{digest_obj['evaluated_base_pass']}** "
            f"base-pass PUTs lệch oracle trên **{arm['tasks_detected']}/{digest_obj['eligible_tasks']}** eligible task "
            f"(từ **{arm['valid_inputs']}** novel valid inputs). "
            f"4 tool đã cắt target C1/C2 từ **{cf.get('base_targets_before_4tool')} → {cf.get('residual_targets_after_4tool')}** "
            f"(loại **{cf.get('targets_eliminated_by_4tool')}** target, đóng trọn **{cf.get('tasks_closed_by_4tool')}** task với 0 call LLM)."
        ),
        "",
        (
            "**Giới hạn kết luận**: kết quả đo trên frozen cohort hiện có; với MBPP+ chỉ kiểm reference mismatch "
            "(chưa có executable domain contract chung, spec validity còn `pending`). "
            "Số liệu `detected` đếm unique PUT, không phải số input."
        ),
        "",
        "## Cấu hình & chi phí",
        f"- Dataset: `{label}` ({cfg['requested_task_count']} requested tasks, {digest_obj['eligible_tasks']} eligible tasks, {digest_obj['evaluated_base_pass']} base-pass PUTs)",
        f"- Model: `{cfg['model_name']}` (backend `{cfg['model_backend']}`), `context_tokens={cfg['context_tokens']}`, `completion_tokens={cfg['completion_tokens']}`, `inputs_per_task={cfg['inputs_per_task']}`, `timeout_seconds={cfg['timeout_seconds']}`, `workers={cfg['workers']}`",
        f"- 4-tool prior source (oracle-free): `{cfg['tool_runs_dir']}` (4 tool: CrossHair, Pynguin, UTBot, Ghostwriter; loại Klara)",
        f"- Model calls: `{usage.get('received', 0)}/{usage.get('calls', 0)}` responses/attempts (unknown `{usage.get('unknown', 0)}`), known tokens: `{usage.get('known_usage', {}).get('total_tokens', 0)}`",
        "",
        "## So sánh union với bộ 4 tool đã lưu",
        f"- Saved 4-tool detected PUTs (trên tập task chạy): `{union.get('tools4_base_pass_detected')}`",
        f"- `control_flow_4tool` standalone: `{arm['detected']}` PUTs",
        f"- `Tools4 ∪ control_flow_4tool`: `{union.get('union_detected')}` PUTs (tăng ròng ngoài 4 tool: **+{union.get('cf4tool_unique_over_tools4')}** PUTs)",
        "",
        "## Chi tiết JSON",
        "```json",
        json.dumps(digest_obj, ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    return "\n".join(lines)


def _saved_tools4_detected_puts(tool_runs_dir: Path, dataset: str) -> set[tuple[str, str]]:
    """Read post-evaluation saved 4-tool confirmed detections ONLY for final comparison reporting."""
    detected: set[tuple[str, str]] = set()
    four_tools = {"crosshair", "pynguin", "utbot", "ghostwriter"}
    fail_statuses = {"fail", "error", "timeout"}
    prefix = "HumanEval" if dataset == "humaneval" else "MBPP"
    tasks_root = tool_runs_dir / "tasks"
    if not tasks_root.is_dir():
        return detected
    for task_dir in tasks_root.iterdir():
        replay_path = task_dir / "oracle_replay.json"
        if not task_dir.is_dir() or not replay_path.is_file():
            continue
        try:
            doc = json.loads(replay_path.read_text())
        except (OSError, ValueError):
            continue
        task_id = doc.get("task_id") or f"{prefix}/{task_dir.name}"
        inputs = doc.get("inputs", [])
        four_indices = {
            index
            for index, item in enumerate(inputs)
            if any(source.get("tool") in four_tools for source in item.get("sources", []))
        }
        if not four_indices:
            continue
        for put_id, row in doc.get("put_results", {}).items():
            if not isinstance(row, dict) or row.get("base") != "pass":
                continue
            first = row.get("first", [])
            confirmation = row.get("confirmation", {})
            for index in four_indices:
                if index < len(first) and first[index].get("status") in fail_statuses:
                    confirm_row = confirmation.get(str(index))
                    if isinstance(confirm_row, dict) and confirm_row.get("status") in fail_statuses:
                        detected.add((task_id, str(put_id)))
                        break
    return detected


def _cf4tool_detected_puts(output_dir: Path) -> tuple[set[tuple[str, str]], set[str]]:
    found: set[tuple[str, str]] = set()
    scored_task_ids: set[str] = set()
    for result_path in sorted(output_dir.glob("tasks/*/result.json")):
        doc = json.loads(result_path.read_text())
        if "skip" in doc:
            continue
        task_id = doc["task_id"]
        scored_task_ids.add(task_id)
        arm_row = doc.get("arms", {}).get("control_flow_4tool", {})
        if isinstance(arm_row.get("detected_put_ids"), list):
            for put_id in arm_row["detected_put_ids"]:
                found.add((task_id, str(put_id)))
            continue
        arm_indices = set(doc.get("arm_indices", {}).get("control_flow_4tool", []))
        for put_id, row in doc.get("outcomes", {}).items():
            failing = row.get("failing", []) if isinstance(row, dict) else row
            if arm_indices & set(failing):
                found.add((task_id, str(put_id)))
    return found, scored_task_ids


def _make_thread_calls(backend: str, model_name: str, context_tokens: int, store: ArtifactStore):
    local = threading.local()

    def get_calls() -> RecordedModelCalls:
        if not hasattr(local, "calls"):
            model = create_model(backend=backend, model_name=model_name, context=context_tokens)
            local.calls = RecordedModelCalls(model, store)
        return local.calls

    return get_calls


def _run_dataset(
    options,
    output_dir: Path,
    *,
    dataset_code: str,
    dataset_name: str,
    label: str,
    tasks: list[dict],
    metadata: dict,
    cohort_path: Path | None,
    candidates: dict | None,
    config_extra: dict,
    tool_runs_dir: Path,
) -> dict:
    config = {
        "dataset": dataset_name,
        "arm": "control_flow_4tool",
        **config_extra,
        "tool_runs_dir": str(tool_runs_dir.relative_to(ROOT)) if tool_runs_dir.is_relative_to(ROOT) else str(tool_runs_dir),
        "output_directory": str(output_dir.relative_to(ROOT)) if output_dir.is_relative_to(ROOT) else str(output_dir),
        "requested_task_count": len(tasks),
        "task_numbers": [int(t["task_id"].split("/")[1]) for t in tasks] if options.task_numbers else [],
        "model_backend": options.model_backend,
        "model_name": options.model_name,
        "context_tokens": options.context_tokens,
        "completion_tokens": options.completion_tokens,
        "inputs_per_task": options.input_budget,
        "temperature": options.temperature,
        "input_seed": options.seed,
        "reference_seed": options.reference_seed,
        "timeout_seconds": options.timeout_seconds,
        "workers": options.workers,
        "scorer": "confirm_first_failures",
    }
    if options.dry_run:
        return {"dry_run": True, "config": config}

    output_dir.mkdir(parents=True, exist_ok=True)
    save(output_dir / "config_snapshot.json", config)
    save(output_dir / "progress.json", {
        "state": "running", "phase": "preflight", "generated_tasks": 0,
        "total_tasks": len(tasks), "detected_puts": "pending",
        "message": f"Preflight endpoint trước khi sinh input {label} control_flow_4tool.",
    })
    save(output_dir / "status.json", {"state": "preflight", "pid": os.getpid(), "updated_utc": time.time()})

    preflight_model = create_model(
        backend=options.model_backend,
        model_name=options.model_name,
        context=options.context_tokens,
    )
    readiness = preflight_model.check_endpoint()
    save(output_dir / "endpoint_readiness.json", {"checked_utc": time.time(), **readiness})

    dataset = DatasetLoader(dataset_code)
    store = ArtifactStore(output_dir)
    if cohort_path is None:
        cohort_path = materialize_cohort(
            tasks,
            candidates,
            store,
            {"timeout_seconds": options.timeout_seconds, "seed": options.seed},
            native_lock=NATIVE_LOCK,
        )

    settings = PipelineSettings(
        input_budget=options.input_budget,
        input_tokens=options.completion_tokens,
        input_temperature=options.temperature,
        input_seed=options.seed,
        reference_seed=options.reference_seed,
        context_tokens=options.context_tokens,
        timeout_seconds=options.timeout_seconds,
        scorer="confirm_first_failures",
    )
    cohort = load_cohort(cohort_path)
    cohort_tasks = {row["task_id"]: row for row in cohort["tasks"]}
    get_calls = _make_thread_calls(options.model_backend, options.model_name, options.context_tokens, store)

    lock = threading.Lock()
    done_count = 0
    closed_count = 0
    residual_task_count = 0
    started = time.monotonic()

    def run_one_task(task: dict) -> str:
        nonlocal done_count, closed_count, residual_task_count
        arm = ControlFlowFourToolArm(tool_runs_dir=tool_runs_dir)
        generator = MethodInputGenerator((arm,))
        ctx = TaskContext(task, metadata[task["task_id"]], store, settings, get_calls())
        ctx.cohort_task = cohort_tasks[task["task_id"]]
        generator.prepare_context(ctx)
        result = generate_task_inputs(ctx, generator)
        batch = result.get("arms", {}).get("control_flow_4tool", {})
        prior_summary = batch.get("tool4_prior_summary", {})
        with lock:
            done_count += 1
            if prior_summary.get("closed_by_4tool"):
                closed_count += 1
            if (prior_summary.get("residual_targets_after_4tool") or 0) > 0:
                residual_task_count += 1
            prog = {
                "state": "running",
                "phase": "generation",
                "generated_tasks": done_count,
                "total_tasks": len(tasks),
                "tasks_closed_by_4tool": closed_count,
                "tasks_with_residual_gaps": residual_task_count,
                "elapsed_seconds": round(time.monotonic() - started, 1),
                "detected_puts": "pending",
                "message": f"Generation {done_count}/{len(tasks)} {label} tasks ({options.workers} workers).",
            }
            save(output_dir / "progress.json", prog)
            save(output_dir / "status.json", {
                "state": "running", "phase": "generation", "pid": os.getpid(),
                "generated_tasks": done_count, "updated_utc": time.time(),
            })
            step = 15 if dataset_code == "he-py" else 25
            if done_count % step == 0 or done_count == len(tasks):
                print(
                    f"[{label} gen] {done_count}/{len(tasks)} "
                    f"(closed4={closed_count}, residual={residual_task_count}, {prog['elapsed_seconds']}s)",
                    flush=True,
                )
        return task["task_id"]

    try:
        with ThreadPoolExecutor(max_workers=options.workers) as pool:
            futures = [pool.submit(run_one_task, task) for task in tasks]
            for future in as_completed(futures):
                future.result()

        save(output_dir / "progress.json", {
            "state": "running", "phase": "waiting_native_lock",
            "generated_tasks": len(tasks), "total_tasks": len(tasks),
            "detected_puts": "pending", "message": f"Generation xong; chờ native lock để evaluation {label}.",
        })
        save(output_dir / "status.json", {"state": "waiting_native_lock", "pid": os.getpid(), "updated_utc": time.time()})

        NATIVE_LOCK.parent.mkdir(parents=True, exist_ok=True)
        with NATIVE_LOCK.open("a+") as native_handle:
            fcntl.flock(native_handle, fcntl.LOCK_EX)
            save(output_dir / "progress.json", {
                "state": "running", "phase": "evaluation",
                "generated_tasks": len(tasks), "total_tasks": len(tasks),
                "detected_puts": "pending", "message": f"Đang chấm reference oracle và PUT evaluation {label}.",
            })
            save(output_dir / "status.json", {"state": "running", "phase": "evaluation", "pid": os.getpid(), "updated_utc": time.time()})
            arm = ControlFlowFourToolArm(tool_runs_dir=tool_runs_dir)
            generator = MethodInputGenerator((arm,))
            pipeline = BenchmarkPipeline(
                cohort_path,
                store,
                input_generator=generator,
                settings=settings,
                calls=None,
                dataset=dataset,
            )
            summary = pipeline.run(tasks, metadata)

        cf_det, scored_task_ids = _cf4tool_detected_puts(output_dir)
        tools4_det = {pair for pair in _saved_tools4_detected_puts(tool_runs_dir, dataset_name) if pair[0] in scored_task_ids}
        union_det = tools4_det | cf_det

        digest_obj = {
            "dataset": dataset_name,
            "config": config,
            "eligible_tasks": summary["expected_tasks"] - len(summary.get("skips", [])),
            "scored_tasks": summary["scored_tasks"],
            "evaluated_base_pass": summary["evaluated_base_pass"],
            "arms": summary["arms"],
            "control_flow_4tool": summary.get("control_flow_4tool", {}),
            "tester_calls": call_usage(output_dir),
            "tester_calls_by_arm": usage_by_arm(output_dir, ["control_flow_4tool"]),
            "skips": summary.get("skips", []),
            "tools4_union": {
                "tools4_base_pass_detected": len(tools4_det),
                "cf4tool_detected": len(cf_det),
                "union_detected": len(union_det),
                "cf4tool_unique_over_tools4": len(cf_det - tools4_det),
                "cf4tool_unique_put_ids": sorted(f"{tid}#{pid}" for tid, pid in (cf_det - tools4_det)),
            },
            "elapsed_seconds": round(time.monotonic() - started, 1),
        }
        save(output_dir / "result_digest.json", digest_obj)
        (output_dir / "REPORT.md").write_text(_render_vietnamese_report(dataset_name, digest_obj), encoding="utf-8")
        save(output_dir / "progress.json", {
            "state": "complete", "phase": "complete",
            "generated_tasks": len(tasks), "evaluated_tasks": len(tasks), "total_tasks": len(tasks),
            "detected_puts": digest_obj["arms"]["control_flow_4tool"]["detected"],
            "evaluated_base_pass": digest_obj["evaluated_base_pass"],
            "elapsed_seconds": digest_obj["elapsed_seconds"],
            "message": f"Hoàn tất {label} control_flow_4tool: {digest_obj['arms']['control_flow_4tool']['detected']}/{digest_obj['evaluated_base_pass']} PUTs.",
        })
        save(output_dir / "status.json", {"state": "complete", "pid": os.getpid(), "updated_utc": time.time()})
        return digest_obj
    except BaseException as exc:
        save(output_dir / "progress.json", {
            "state": "failed", "phase": "error", "generated_tasks": done_count, "total_tasks": len(tasks),
            "detected_puts": "pending", "error_type": type(exc).__name__, "error": str(exc)[:400],
            "message": f"Dừng do lỗi {type(exc).__name__}; các checkpoint đã lưu vẫn được giữ nguyên.",
        })
        save(output_dir / "status.json", {"state": "failed", "pid": os.getpid(), "error_type": type(exc).__name__, "updated_utc": time.time()})
        raise


def run_humaneval(options, output_dir: Path) -> dict:
    tasks, metadata = DatasetLoader("he-py").load_pipeline_inputs()
    if options.task_numbers:
        wanted = set(options.task_numbers)
        tasks = [t for t in tasks if int(t["task_id"].split("/")[1]) in wanted]
        if len(tasks) != len(wanted):
            raise ValueError("Some requested HumanEval task numbers were not found")
    cohort_path = Path(options.he_cohort).resolve()
    tool_runs_dir = Path(options.tool_runs_dir).resolve() if options.tool_runs_dir else default_tool_runs_dir("HumanEval/0")
    return _run_dataset(
        options,
        output_dir,
        dataset_code="he-py",
        dataset_name="humaneval",
        label="HumanEval",
        tasks=tasks,
        metadata=metadata,
        cohort_path=cohort_path,
        candidates=None,
        config_extra={
            "cohort_path": str(cohort_path.relative_to(ROOT)) if cohort_path.is_relative_to(ROOT) else str(cohort_path),
        },
        tool_runs_dir=tool_runs_dir,
    )


def run_mbpp(options, output_dir: Path) -> dict:
    tasks, metadata = DatasetLoader("mbpp-py").load_pipeline_inputs()
    if options.task_numbers:
        wanted = set(options.task_numbers)
        tasks = [t for t in tasks if int(t["task_id"].split("/")[1]) in wanted]
        if len(tasks) != len(wanted):
            raise ValueError("Some requested MBPP task numbers were not found")
    candidates_path = Path(options.mbpp_candidates).resolve()
    candidates = load_candidates(candidates_path, tasks)
    # Keep only tasks present in the supplied candidate cohort.
    tasks = [t for t in tasks if t["task_id"] in candidates]
    tool_runs_dir = Path(options.tool_runs_dir).resolve() if options.tool_runs_dir else default_tool_runs_dir("MBPP/2")
    return _run_dataset(
        options,
        output_dir,
        dataset_code="mbpp-py",
        dataset_name="mbpp",
        label="MBPP+",
        tasks=tasks,
        metadata=metadata,
        cohort_path=None,
        candidates=candidates,
        config_extra={
            "candidate_path": str(candidates_path.relative_to(ROOT)) if candidates_path.is_relative_to(ROOT) else str(candidates_path),
            "candidate_put_count": sum(len(v) for v in candidates.values()),
        },
        tool_runs_dir=tool_runs_dir,
    )


def parse_args(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=("humaneval", "mbpp", "both"), default="both")
    parser.add_argument("--output-dir", type=Path, help="Output directory (single dataset) or base prefix (both)")
    parser.add_argument("--workers", type=int, default=6, help="Concurrent task workers (match vLLM --max-num-seqs)")
    parser.add_argument("--context-tokens", type=int, default=24576)
    parser.add_argument("--completion-tokens", type=int, default=DEFAULT_INPUT_TOKENS)
    parser.add_argument("--input-budget", type=int, default=20)
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--seed", type=int, default=314159)
    parser.add_argument("--reference-seed", type=int, default=271828)
    parser.add_argument("--timeout-seconds", type=float, default=8.0)
    parser.add_argument("--model-backend", choices=("qwen", "vertex", "openrouter"), default="qwen")
    parser.add_argument("--model-name", default="qwen3.5-27b-awq")
    parser.add_argument("--task-numbers", nargs="+", type=int, default=[])
    parser.add_argument("--he-cohort", type=Path, default=DEFAULT_HE_COHORT)
    parser.add_argument("--mbpp-candidates", type=Path, help="Saved MBPP candidates JSONL, required for mbpp/both")
    parser.add_argument("--tool-runs-dir", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true", help="Print resolved plan without model or native calls")
    options = parser.parse_args(arguments)
    if options.dataset in ('mbpp', 'both') and options.mbpp_candidates is None:
        parser.error('--mbpp-candidates is required for MBPP; pass the saved candidates JSONL explicitly')
    return options


def main(arguments=None) -> int:
    options = parse_args(arguments)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    results = {}
    if options.dataset in ("humaneval", "both"):
        he_out = (
            options.output_dir
            if options.output_dir and options.dataset == "humaneval"
            else (
                Path(str(options.output_dir) + "_humaneval")
                if options.output_dir
                else ROOT / f"src/results/runs/cf_4tool_qwen_{stamp}_humaneval"
            )
        )
        results["humaneval"] = run_humaneval(options, he_out)
    if options.dataset in ("mbpp", "both"):
        mbpp_out = (
            options.output_dir
            if options.output_dir and options.dataset == "mbpp"
            else (
                Path(str(options.output_dir) + "_mbpp")
                if options.output_dir
                else ROOT / f"src/results/runs/cf_4tool_qwen_{stamp}_mbpp"
            )
        )
        results["mbpp"] = run_mbpp(options, mbpp_out)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
