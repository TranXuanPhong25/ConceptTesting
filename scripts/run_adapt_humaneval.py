"""Run the independent-completion HumanEval adapter and record it in Prefect."""
from __future__ import annotations

import asyncio
import argparse
import json
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from prefect import flow
from prefect.artifacts import create_markdown_artifact, create_table_artifact
from prefect.context import get_run_context

from final.src.orchestration.flows import BENCHMARK_PYTHON, command
from final.src.benchmarks.datasets import dataset_sha256
from final.src.runtime.artifacts import save

@flow(name="adaptHumanEval · FullHumanEvalTask", retries=0, persist_result=False)
async def run(output_root: str = "final/out", dataset: str = 'he-py',
              dataset_path: str | None = None, task_numbers: list[int] | None = None):
    run_id = str(get_run_context().flow_run.id)
    directory = ROOT / output_root / f"adaptHumanEval_{run_id}"
    directory.mkdir(parents=True, exist_ok=False)
    config = {
        "dataset": dataset, "dataset_path": dataset_path, "task_numbers": task_numbers,
        "samples_per_task": 10, "model_backend": "openrouter", "model_name": "openai/gpt-6-luna",
        "reasoning_effort": "low", "temperature": 0.8, "top_p": 0.95,
        "completion_tokens": 1024, "seed": 20261122, "retries": 0,
        "base_test_timeout_seconds": 8, "output": str(directory), "flow_run_id": run_id,
    }
    runtime = directory / 'runtime'
    shutil.copytree(ROOT / 'final/src', runtime / 'final/src',
                    ignore=shutil.ignore_patterns('tests', '__pycache__'))
    shutil.copytree(ROOT / 'final/data', runtime / 'final/data')
    shutil.copyfile(ROOT / 'final/__init__.py', runtime / 'final/__init__.py')
    worker = runtime / 'run_adapt_humaneval_worker.py'
    shutil.copyfile(ROOT / 'scripts/run_adapt_humaneval_worker.py', worker)
    if dataset_path:
        copied = runtime / Path(dataset_path).name
        shutil.copyfile(Path(dataset_path), copied)
        config['dataset_path'] = str(copied)
    save(directory / 'source_snapshot.json', {str(p.relative_to(runtime)): dataset_sha256(p)
                                             for p in runtime.rglob('*') if p.is_file()})
    (directory / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    await create_markdown_artifact(key="adapt-humaneval-config", markdown="```json\n"
        + json.dumps(config, indent=2) + "\n```", description="Config thực tế và output của generation độc lập.")
    env = dict(os.environ, OPENROUTER_REASONING_EFFORT='low', OPENROUTER_TOP_P='.95',
               PYTHONPATH=str(runtime))
    save(directory / 'status.json', {'phase': 'generation', 'state': 'running'})
    job = asyncio.create_task(command([BENCHMARK_PYTHON, str(worker), '--output', directory],
                                     env=env, log_path=directory / 'worker.log'))
    try:
        while not job.done():
            done, _ = await asyncio.wait({job}, timeout=30)
            if done:
                break
            path = directory / 'samples.jsonl'
            lines = path.read_text().splitlines(keepends=True) if path.exists() else []
            rows = [json.loads(line) for line in lines if line.endswith('\n')]
            await create_table_artifact(key='adapt-humaneval-progress', table=[{
                'attempted_samples': len(rows), 'received_samples': sum('completion' in r for r in rows),
                'tasks_seen': len({r['task_id'] for r in rows}),
                'output': str(directory),
            }], description='Tiến độ sample từ checkpoint, metric pass@k còn pending.')
        await job
    finally:
        if not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        report = directory / 'REPORT.md'
        if not report.exists():
            save(directory / 'status.json', {'state': 'failed', 'evaluation': 'pending'})
            report.write_text('# adaptHumanEval chưa hoàn tất\n\n'
                              'Generation hoặc evaluation bị gián đoạn. Metric pass@k và usage tổng còn pending. '
                              'Xem sample checkpoint và worker.log để kiểm tra nguyên nhân.\n', encoding='utf-8')
        await create_markdown_artifact(key='adapt-humaneval-report', markdown=report.read_text(),
                                      description='Kết quả hoặc lý do run dở dang.')
    summary = json.loads((directory / "result.json").read_text())
    await create_table_artifact(key="adapt-humaneval-results", table=[{
        "tasks": summary["evaluation"]["tasks"], "evaluated_tasks": summary["evaluation"]["evaluated_tasks"],
        **summary["evaluation"]["pass_at_k"], **summary["usage"],
    }], description="Pass@1/5/10 trung bình trên task và token usage thực tế.")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', choices=('he-py', 'mbpp-py'), default='he-py')
    parser.add_argument('--dataset-path', type=Path)
    parser.add_argument('--task-numbers', type=int, nargs='+')
    args = parser.parse_args()
    os.environ['PREFECT_API_URL'] = 'http://127.0.0.1:4200/api'
    os.environ['PREFECT_SERVER_ALLOW_EPHEMERAL_MODE'] = 'false'
    os.environ.pop("PREFECT_API_KEY", None)
    asyncio.run(run(dataset=args.dataset,
                    dataset_path=str(args.dataset_path.resolve()) if args.dataset_path else None,
                    task_numbers=args.task_numbers))
