#!/usr/bin/env python3
"""Run prepared ControlFlow target calls on separate private endpoint profiles."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import hashlib
import fcntl
import json
import os
from pathlib import Path
import sys
import time
import logging
import subprocess
import shutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from final.src.runtime.artifacts import save


MODEL = "qwen3.5-27b-awq"


def load_requests(prepared: Path):
    return sorted(
        (path for path in (prepared / "requests").glob("*/*.json")),
        key=lambda path: (int(path.parent.name), path.name),
    )


def run_shard(shard_index, paths, endpoint_file, output: Path):
    from final.src.models.checkpoint import CheckpointedModelClient, CompletionRetryLimit
    from final.src.models.model import QwenModel, TransportError

    shard_dir = output / f"shard_{shard_index}"
    shard_dir.mkdir(parents=True, exist_ok=True)
    state_path = shard_dir / "status.json"
    save(shard_dir / "process.json", {"pid": os.getpid(), "shard": shard_index})
    model = QwenModel(context=12288, timeout=300, expected_model=MODEL)
    model.endpoint_file = Path(endpoint_file)
    deadline = time.monotonic() + 21600
    while True:
        try:
            readiness = model.check_endpoint()
            save(shard_dir / "endpoint_readiness.json", readiness)
            break
        except TransportError as error:
            if error.error_type == "ContextTooSmall":
                with model.request("models") as response:
                    advertised = json.load(response)["data"]
                model.context = next(row["max_model_len"] for row in advertised if row["id"] == MODEL)
                if model.context < 512:
                    raise ValueError("Endpoint context is too small for prepared requests")
                continue
            save(state_path, {"state": "waiting_endpoint", "error": error.details(), "calls": len(paths)})
            if time.monotonic() >= deadline or (not error.retryable and error.http_status != 404):
                return {"shard": shard_index, "state": "failed", "calls": len(paths), "received": 0, "failed": len(paths)}
            time.sleep(30)
    client = CheckpointedModelClient(model)
    received = failed = 0
    for path in paths:
        record = json.loads(path.read_text())
        task_number = int(record["task_id"].split("/")[-1])
        call_name = f"control_flow_extra_batch_{record['batch_index']:03d}"
        task_dir = output / "tasks" / str(task_number)
        try:
            client.query(
                task_dir,
                call_name,
                record["request"]["messages"],
                temperature=record["request"]["temperature"],
                max_tokens=record["request"]["max_tokens"],
                seed=record["request"]["seed"],
            )
            received += 1
        except (TransportError, CompletionRetryLimit, RuntimeError, ValueError) as error:
            failed += 1
            save(task_dir / "extra_errors" / f"{record['batch_index']:03d}.json", {
                "task_id": record["task_id"], "batch_index": record["batch_index"],
                "error_type": type(error).__name__,
                "error": error.details() if hasattr(error, "details") else str(error),
            })
        save(state_path, {"state": "running", "calls": len(paths), "received": received, "failed": failed})
    save(state_path, {"state": "complete" if failed == 0 else "partial", "calls": len(paths), "received": received, "failed": failed})
    return {"shard": shard_index, "state": "complete" if failed == 0 else "partial", "calls": len(paths), "received": received, "failed": failed}


def evaluate_received(prepared, paths, output):
    from final.src.modular.control_flow import ControlFlowArm
    from final.src.modular.artifacts import ArtifactStore
    from final.src.modular.call_builder import CallBuilder, input_identity
    from final.src.modular.context import PipelineSettings, TaskContext
    from final.src.modular.control_flow.schema import parse_response
    from final.src.modular.generators.frozen import FrozenInputsGenerator
    from final.src.modular.pipeline import BenchmarkPipeline
    from final.src.modular.references import HumanEvalPlusReferencePrograms
    from final.src.modular.rescore import SavedInputMethod
    from final.src.modular.response_json import load_response_json
    from final.src.audits.detection_kinds import evaluation_observations
    from final.src.modular.cohort import call_usage

    inventory = json.loads((prepared / "inventory.json").read_text())
    source = ROOT / inventory["source_directory"]
    runtime = source / "runtime"
    tasks = [json.loads(line) for line in (runtime / "final/data/humaneval.jsonl").read_text().splitlines()]
    metadata = json.loads((runtime / "final/data/contracts.json").read_text())
    cohort = {task["task_id"]: task for task in json.loads((source / "cohort.json").read_text())["tasks"]}
    settings = PipelineSettings(input_budget=20, input_tokens=4096, context_tokens=12288, timeout_seconds=8)
    grouped = {}
    for path in paths:
        record = json.loads(path.read_text())
        grouped.setdefault(record["task_id"], []).append(record)
    staged = output / "saved_inputs"
    store = ArtifactStore(staged)
    arm = ControlFlowArm()
    target_hits = set()
    trace_count = 0
    for task in tasks:
        number = task["task_id"].split("/")[-1]
        task_records = grouped.get(task["task_id"], [])
        candidates = {}
        concepts = []
        errors = []
        rounds = []
        trace_rows = []
        covered = set()
        programs = cohort[task["task_id"]]["programs"]
        builder = CallBuilder.for_source(task["prompt"], task["entry_point"])
        base_keys = arm._base_and_prior_input_keys(builder, programs, None)
        original_task = source / f"generation/{number}/tasks/{number}"
        old_oracle = original_task / "oracle_valid.json"
        if old_oracle.exists():
            for call in json.loads(old_oracle.read_text())["tests"]:
                base_keys.add(repr(input_identity(builder.signature, call)))
        context = TaskContext(task, metadata[task["task_id"]], ArtifactStore(output), settings,
                              cohort_task=cohort[task["task_id"]])
        for index, record in enumerate(task_records):
            response_path = output / f"tasks/{number}/calls/control_flow_extra_batch_{record['batch_index']:03d}/response.json"
            response = json.loads(response_path.read_text())
            payload = json.loads(record["request"]["messages"][-1]["content"])
            targets = payload["targets"]
            try:
                raw, repairs = load_response_json(response["text"])
                parsed = parse_response(raw, targets, builder.signature.parameters)
            except (ValueError, TypeError) as error:
                parsed, repairs = {"inputs": [], "concepts": [], "errors": [type(error).__name__]}, []
            if response["finish_reason"] != "stop":
                parsed["errors"].append("incomplete_response:" + str(response["finish_reason"]))
                parsed["concepts"] = []
            concepts.extend(parsed["concepts"])
            errors.extend(parsed["errors"])
            draws = 40 // len(task_records) + (index < 40 % len(task_records))
            checks = 64 // len(task_records) + (index < 64 % len(task_records))
            ledger, sampling = arm._build_candidate_ledger(context, builder, parsed, index, draws)
            owners = {target["program_id"] for target in targets}
            direct, sampled = arm._queue_candidates(builder, ledger.pool(), candidates, base_keys,
                checks // len(owners), retrace_existing=True)
            observations = arm._trace_candidates(context, programs, targets, direct, candidates, covered, checks)
            observations.extend(arm._trace_candidates(context, programs, targets, sampled, candidates,
                covered, len(sampled) * len(owners)))
            trace_rows.extend(observations)
            rounds.append({"batch_index": record["batch_index"], "target_ids": record["target_ids"],
                           "sampling": sampling, "repairs": repairs, "errors": parsed["errors"]})
        selected, _ = arm._select_inputs(candidates, 20)
        target_hits.update((task["task_id"], identifier) for identifier in covered)
        trace_count += len(trace_rows)
        save(output / f"tasks/{number}/extra_generation.json", {
            "concepts": concepts, "errors": errors, "rounds": rounds, "candidate_receipts": trace_rows,
            "selected_inputs": [row["call"] for row in selected],
        })
        store.write(f"tasks/{number}/inputs.json", {"task_id": task["task_id"], "arms": {
            "control_flow_extra": {"inputs": [row["call"] for row in selected], "status": "generated"},
        }})
    store.write("modular_manifest.json", {"tasks": [task["task_id"] for task in tasks],
        "model": MODEL, "settings": {}, "arms": [{"name": "control_flow_extra", "configuration": {}}]})
    generator = FrozenInputsGenerator(staged, methods=(SavedInputMethod("control_flow_extra", {}),))
    pipeline = BenchmarkPipeline(source / "cohort.json", ArtifactStore(output / "evaluation"),
        input_generator=generator, settings=settings,
        reference_programs=HumanEvalPlusReferencePrograms(runtime / "final/data/humanevalplus_v0.1.10_references.json"))
    summary = pipeline.run(tasks, metadata)
    old_detected = set()
    for path in source.glob("generation/*/tasks/*/result.json"):
        result = json.loads(path.read_text())
        old_detected.update((result["task_id"], str(put)) for put in result.get("arms", {}).get("control_flow", {}).get("detected_put_ids", []))
    extra_detected = set()
    kinds = {"wrong_value": 0, "exception": 0, "timeout": 0}
    for path in (output / "evaluation").glob("tasks/*/result.json"):
        result = json.loads(path.read_text())
        indices = set(result.get("arm_indices", {}).get("control_flow_extra", []))
        for put in result.get("arms", {}).get("control_flow_extra", {}).get("detected_put_ids", []):
            extra_detected.add((result["task_id"], str(put)))
            outcome = result["outcomes"][str(put)]
            observations = evaluation_observations(path.parent, str(put), outcome)
            witnesses = indices.intersection(outcome["failing"])
            if any(all(row["status"] == "fail" for row in observations[i]) for i in witnesses):
                kinds["wrong_value"] += 1
            elif any(any(row["status"] != "timeout" for row in observations[i]) and
                     not any(row["status"] == "timeout" for row in observations[i]) for i in witnesses):
                kinds["exception"] += 1
            else:
                kinds["timeout"] += 1
    return {"arms": summary["arms"], "evaluated_base_pass": summary["evaluated_base_pass"],
            "target_hits": len(target_hits), "additional_targets": inventory["counts"]["missing_targets"],
            "trace_observations": trace_count, "failure_kinds": kinds,
            "baseline_detected": len(old_detected), "additional_detected": len(extra_detected),
            "incremental_puts": sorted(extra_detected - old_detected),
            "union_detected": len(old_detected | extra_detected), "usage": call_usage(output)}


def run_prepared(prepared_directory: str, endpoint_files: list[str], output_root: str, resume_from: str | None = None):
    from prefect import get_run_logger
    from prefect.artifacts import create_markdown_artifact, create_table_artifact
    from prefect.context import get_run_context

    prepared = Path(prepared_directory).resolve()
    run_id = str(get_run_context().flow_run.id)
    output = ROOT / output_root / f"cf_unselected_targets_{run_id}"
    output.mkdir(parents=True, exist_ok=False)
    save(output / "prefect_record.json", {"flow_run_id": run_id})
    paths = load_requests(prepared)
    received_before = 0
    if resume_from:
        source = Path(resume_from).resolve()
        if json.loads((source / "status.json").read_text())["state"] != "cancelled":
            raise ValueError("Continuation source must be cancelled before redistributing its calls")
        shutil.copytree(source / "tasks", output / "tasks")
        inherited = {}
        for path in (source / "tasks").rglob("*"):
            if path.is_file():
                relative = path.relative_to(source)
                expected = hashlib.sha256(path.read_bytes()).hexdigest()
                if hashlib.sha256((output / relative).read_bytes()).hexdigest() != expected:
                    raise ValueError("Copied checkpoint differs from source")
                inherited[str(relative)] = expected
        save(output / "import_receipt.json", {"source_directory": str(source),
            "source_flow_run_id": json.loads((source / "prefect_record.json").read_text())["flow_run_id"],
            "copied_checkpoint_hashes": inherited})
        received_before = len(list((output / "tasks").glob("*/calls/*/response.json")))
    pending = []
    for path in paths:
        record = json.loads(path.read_text())
        number = record["task_id"].split("/")[-1]
        response = output / f"tasks/{number}/calls/control_flow_extra_batch_{record['batch_index']:03d}/response.json"
        if not response.exists():
            pending.append(path)
    shards = [[] for _ in endpoint_files]
    for path in pending:
        index = min(range(len(shards)), key=lambda i: len(shards[i]))
        shards[index].append(path)
    save(output / "shard_plan.json", [[str(path.resolve()) for path in shard] for shard in shards])
    config = {
        "source_preparation": str(prepared), "source_run_id": "8b3acdaa-90bf-4e34-9e18-d3817323a0a0",
        "model": MODEL, "shard_calls": [len(shard) for shard in shards],
        "endpoint_preflight": "Each worker checks its own endpoint",
        "source_run_directory": resume_from,
        "inherited_responses": received_before, "remaining_calls": len(pending),
        "context_tokens": 12288, "completion_tokens": 4096,
        "physical_attempt_cap": 3 * len(paths),
        "native_evaluation": "pending until generation completes",
        "output_directory": str(output), "flow_run_id": run_id,
    }
    save(output / "config.json", config)
    save(output / "status.json", {"state": "running", "phase": "generation", "pid": os.getpid()})
    protected = json.loads((prepared / "source_hashes.json").read_text())
    for path, expected in protected.items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise ValueError("Prepared source artifact changed")
    save(output / "request_inventory.json", [str(path.resolve()) for path in paths])
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logger = get_run_logger()
    logger.info("Run: http://127.0.0.1:4200/runs/flow-run/%s", run_id)
    logger.info("Prepared calls: %s", len(paths))
    create_markdown_artifact(
        key="cf-extra-call-config",
        markdown="Cấu hình call bổ sung từ target chưa chọn.\n\n```json\n" + json.dumps(config, ensure_ascii=False, indent=2) + "\n```",
        description="Giữ nguyên pipeline và source run, chỉ gửi request đã chuẩn bị.",
    )
    results = []

    def launch_shard(index):
        shard_dir = output / f"shard_{index}"
        shard_dir.mkdir(exist_ok=True)
        environment = {**os.environ, "FINAL_ENDPOINT_ENV_FILE": endpoint_files[index - 1]}
        with (shard_dir / "worker.log").open("ab") as log:
            result = subprocess.run([
                str(ROOT / "final/.venv/bin/python"), str(Path(__file__).resolve()),
                "--prepared", str(prepared), "--endpoint-files", *endpoint_files,
                "--worker-index", str(index), "--output", str(output),
            ], cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            return {"shard": index, "state": "failed", "error_type": "WorkerFailure"}
        return json.loads((shard_dir / "result.json").read_text())

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(launch_shard, index) for index in range(1, len(shards) + 1)}
        previous = None
        while futures:
            done, futures = wait(futures, timeout=30, return_when=FIRST_COMPLETED)
            results.extend(future.result() for future in done)
            progress = []
            for index in range(1, len(shards) + 1):
                status = output / f"shard_{index}/status.json"
                if status.exists():
                    progress.append({"shard": index, **json.loads(status.read_text())})
            if progress != previous:
                save(output / "progress.json", {"shards": progress})
                create_table_artifact(key="cf-extra-call-progress", table=progress,
                    description="Call đã nhận response và endpoint đang chờ, đọc checkpoint theo shard.")
                logger.info("Tiến độ: %s", progress)
                previous = progress
    results.sort(key=lambda row: row["shard"])
    report = {
        "state": "generation_complete" if all(row["state"] == "complete" for row in results) else "partial",
        "prepared_calls": len(paths), "shards": results,
        "inherited_responses": received_before,
        "evaluation": "pending",
    }
    if report["state"] == "generation_complete":
        save(output / "status.json", {**report, "state": "running", "phase": "native_evaluation"})
        with (output / "evaluation.log").open("ab") as log:
            evaluated = subprocess.run([
                str(ROOT / "final/.venv/bin/python"), str(Path(__file__).resolve()),
                "--prepared", str(prepared), "--endpoint-files", *endpoint_files,
                "--evaluate-only", "--output", str(output),
            ], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        if evaluated.returncode:
            save(output / "status.json", {"state": "failed", "phase": "native_evaluation"})
            raise RuntimeError("Native evaluation failed; see evaluation.log")
        report["results"] = json.loads((output / "evaluation_metrics.json").read_text())
        report["evaluation"] = "complete"
        report["state"] = "complete"
    save(output / "result_digest.json", report)
    save(output / "status.json", report)
    report_text = "Kết quả call bổ sung ControlFlow từ target chưa chọn.\n\n```json\n" + json.dumps(report, ensure_ascii=False, indent=2) + "\n```\n"
    (output / "REPORT.md").write_text(report_text)
    create_markdown_artifact(key="cf-extra-call-report", markdown=report_text,
        description="Call bổ sung và evaluation input mới, cùng source PUT và reference của CF gốc.")
    if report["state"] != "complete":
        raise RuntimeError("Some prepared calls remain incomplete; checkpoints preserved")
    return {"flow_run_id": run_id, "output": str(output), **report}


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepared", type=Path, required=True)
    parser.add_argument("--endpoint-files", nargs="+", required=True)
    parser.add_argument("--output-root", default="final/out")
    parser.add_argument("--worker-index", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--evaluate-only", action="store_true")
    parser.add_argument("--resume-from", type=Path)
    args = parser.parse_args(arguments)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.worker_index:
        plan = json.loads((args.output / "shard_plan.json").read_text())
        paths = [Path(path) for path in plan[args.worker_index - 1]]
        result = run_shard(args.worker_index, paths, args.endpoint_files[args.worker_index - 1], args.output)
        save(args.output / f"shard_{args.worker_index}/result.json", result)
        return
    if args.evaluate_only:
        with (ROOT / "final/out/.boundary_native.lock").open("a+") as native_lock:
            fcntl.flock(native_lock, fcntl.LOCK_EX)
            result = evaluate_received(args.prepared, load_requests(args.prepared), args.output)
        save(args.output / "evaluation_metrics.json", result)
        return
    from prefect import flow
    run = flow(name="CF gốc · Bổ sung target chưa chọn", retries=0,
               persist_result=False,
               flow_run_name=f"Full164 · Qwen · CF target bổ sung · {len(args.endpoint_files)} shard")(run_prepared)
    result = run(str(args.prepared), args.endpoint_files, args.output_root,
                 str(args.resume_from.resolve()) if args.resume_from else None)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
