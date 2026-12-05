"""Run the independent-completion HumanEval adapter from a local snapshot."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.benchmarks.datasets import dataset_sha256
from src.runtime.artifacts import save
from src.runtime.snapshot import copy_runtime


def run(output_root: str = "src/results/runs", dataset: str = 'he-py',
              dataset_path: str | None = None, task_numbers: list[int] | None = None):
    run_id = str(uuid4())
    directory = ROOT / output_root / f"adaptHumanEval_{run_id}"
    directory.mkdir(parents=True, exist_ok=False)
    config = {
        "dataset": dataset, "dataset_path": dataset_path, "task_numbers": task_numbers,
        "samples_per_task": 10, "model_backend": "openrouter", "model_name": "openai/gpt-6-luna",
        "reasoning_effort": "low", "temperature": 0.8, "top_p": 0.95,
        "completion_tokens": 1024, "seed": 20261122, "retries": 0,
        "base_test_timeout_seconds": 8, "output": str(directory), "run_id": run_id,
    }
    runtime = directory / 'runtime'
    copy_runtime(ROOT, runtime)
    worker = runtime / 'run_adapt_humaneval_worker.py'
    shutil.copyfile(ROOT / 'scripts/run_adapt_humaneval_worker.py', worker)
    if dataset_path:
        copied = runtime / 'input' / Path(dataset_path).name
        copied.parent.mkdir()
        shutil.copyfile(Path(dataset_path), copied)
        config['dataset_path'] = str(copied)
    save(directory / 'source_snapshot.json', {str(p.relative_to(runtime)): dataset_sha256(p)
                                             for p in runtime.rglob('*') if p.is_file()})
    (directory / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    env = dict(os.environ, OPENROUTER_REASONING_EFFORT='low', OPENROUTER_TOP_P='.95',
               PYTHONPATH=str(runtime))
    save(directory / 'status.json', {'phase': 'generation', 'state': 'running'})
    print(directory, flush=True)
    try:
        with (directory / 'worker.log').open('ab') as log:
            subprocess.run([sys.executable, str(worker), '--output', directory], cwd=runtime,
                           env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    except BaseException:
        report = directory / 'REPORT.md'
        if not report.exists():
            save(directory / 'status.json', {'state': 'failed', 'evaluation': 'pending'})
            report.write_text('# adaptHumanEval chưa hoàn tất\n\n'
                              'Generation hoặc evaluation bị gián đoạn. Xem sample checkpoint và worker.log.\n',
                              encoding='utf-8')
        raise
    return json.loads((directory / 'result.json').read_text())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', choices=('he-py', 'mbpp-py'), default='he-py')
    parser.add_argument('--dataset-path', type=Path)
    parser.add_argument('--task-numbers', type=int, nargs='+')
    args = parser.parse_args()
    run(dataset=args.dataset,
        dataset_path=str(args.dataset_path.resolve()) if args.dataset_path else None,
        task_numbers=args.task_numbers)
