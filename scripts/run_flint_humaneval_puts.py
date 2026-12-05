#!/usr/bin/env python3
"""Generate a separate HumanEval PUT cohort with OpenRouter Flint."""
import argparse
import json
from pathlib import Path
import sys
import subprocess
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.benchmarks import CANDIDATES_PER_CALL, MAX_GENERATION_CALLS, MAX_PUTS_PER_TASK
from src.runtime.artifacts import save


MODEL = "recursive/flint-v1.0:free"


def progress(output, total_tasks):
    try:
        tasks = json.loads(output.read_text())["tasks"]
    except (OSError, ValueError, KeyError, TypeError):
        return {"tasks_saved": 0, "tasks_with_programs": 0, "programs": 0,
                "base_pass": 0, "total_tasks": total_tasks}
    return {
        "tasks_saved": len(tasks),
        "tasks_with_programs": sum(bool(task.get("programs")) for task in tasks),
        "programs": sum(len(task.get("programs", [])) for task in tasks),
        "base_pass": sum(task.get("base_pass", 0) for task in tasks),
        "total_tasks": total_tasks,
    }


def run_flint(output_root: str, puts_per_task: int):
    run_id = str(uuid4())
    output_directory = ROOT / output_root / f"flint_humaneval_{run_id}"
    output_directory.mkdir(parents=True, exist_ok=False)
    output = output_directory / "cohort_he-py.json"
    config = {
        "dataset_type": "he-py",
        "task_scope": "HumanEval/0..163",
        "task_count": 164,
        "puts_per_task": puts_per_task,
        "candidates_per_call": CANDIDATES_PER_CALL,
        "generation_call_cap_per_task": MAX_GENERATION_CALLS,
        "model_backend": "openrouter",
        "model_name": MODEL,
        "provider": "recursive/bf16",
        "allow_fallbacks": False,
        "reasoning_enabled": True,
        "output": str(output),
        "protected_existing_puts": "No existing cohort is modified. Output uses a new run directory.",
        "run_id": run_id,
        "transport_attempt_cap": 3,
        "base_test_timeout_seconds": 8,
        "completion_tokens": 4072,
        "temperature": 0.9,
        "seed": 20261030,
    }
    save(output_directory / "config.json", config)
    print(output_directory, flush=True)
    error = None
    try:
        with (output_directory / "worker.log").open("ab") as log:
            subprocess.run([
                sys.executable, "-m", "src.benchmarks.PUT_generation",
                "--dataset-type", "he-py", "--model-backend", "openrouter",
                "--model-name", MODEL, "--num-tasks", "164", "--puts-per-task",
                str(puts_per_task), "--output", str(output),
            ], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True)
    except BaseException as exc:
        error = type(exc).__name__
        raise
    finally:
        current = progress(output, 164)
        current["status"] = "failed" if error else "completed_generation"
        current["error"] = error
        save(output_directory / "status.json", current)
        report = (
            "Kết quả sinh PUT HumanEval bằng OpenRouter Flint.\n\n"
            f"Đã lưu {current['tasks_saved']}/164 task, {current['programs']} PUT, "
            f"trong đó {current['base_pass']} PUT pass base test. "
            f"Trạng thái generation: {current['status']}.\n"
            "PUT/cohort Gemini không bị ghi đè. Full evaluation sau base test: pending.\n\n"
            f"Output: `{output}`\nConfig: `{output_directory / 'config.json'}`\n"
            f"Log: `{output_directory / 'worker.log'}`\n"
        )
        (output_directory / "REPORT.md").write_text(report)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", default="src/results/runs/put_generation")
    parser.add_argument(
        "--puts-per-task", type=int, choices=range(1, MAX_PUTS_PER_TASK + 1), default=MAX_PUTS_PER_TASK,
    )
    args = parser.parse_args(arguments)
    run_flint(args.output_root, args.puts_per_task)


if __name__ == "__main__":
    main()
