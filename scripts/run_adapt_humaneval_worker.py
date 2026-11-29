"""Worker for the Prefect adaptHumanEval flow."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from final.src.benchmarks.adapt_humaneval import evaluate, generate, load_selected
from final.src.models import create_model
from final.src.runtime.artifacts import save


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads((args.output / 'config.json').read_text())
    path = Path(config['dataset_path']) if config.get('dataset_path') else None
    tasks = load_selected(config['dataset'], path=path, task_numbers=config['task_numbers'])
    save(args.output / 'tasks_snapshot.json', tasks)
    model = create_model(backend='openrouter', model_name=config['model_name'], context=12288)
    generated = generate(model, tasks, samples_per_task=config['samples_per_task'], seed=config['seed'],
                         temperature=config['temperature'], max_tokens=config['completion_tokens'],
                         output=args.output / 'samples.jsonl')
    save(args.output / 'status.json', {'phase': 'evaluation', 'state': 'running'})
    evaluation = evaluate(tasks, generated['records'], timeout=config['base_test_timeout_seconds'])
    save(args.output / ('cohort_' + config['dataset'] + '.json'), evaluation.pop('cohort'))
    usage = {
        key: sum(record.get('usage', {}).get(key, 0) or 0 for record in generated['records'])
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cost')
    }
    missing_usage = sum(not record.get('usage') for record in generated['records'])
    summary = {'generation': {k: v for k, v in generated.items() if k != 'records'},
               'usage': usage, 'samples_without_usage': missing_usage, 'evaluation': evaluation}
    save(args.output / 'result.json', summary)
    values = evaluation['pass_at_k']
    incomplete = generated['received_samples'] != generated['requested_samples']
    report = (
        '# adaptHumanEval\n\n'
        f"Nhận {generated['received_samples']}/{generated['requested_samples']} completion trên {len(tasks)} task. "
        'Pass đo theo base tests công khai của dataset.\n\n'
        f"pass@1={values['pass@1']}, pass@5={values['pass@5']}, pass@10={values['pass@10']}. "
        'Mỗi metric là trung bình trên toàn bộ task đã yêu cầu, null là pending khi thiếu sample.\n\n'
        f"Model {config['model_name']}, reasoning {config['reasoning_effort']}, "
        f"{config['samples_per_task']} completion/task, temperature {config['temperature']}, "
        f"top_p {config['top_p']}, tối đa {config['completion_tokens']} output tokens/call, "
        f"timeout base tests {config['base_test_timeout_seconds']} giây.\n\n"
        f"Usage nhận từ provider {json.dumps(usage)}, {missing_usage} sample thiếu usage. "
        'cost tính bằng USD. Một completion nhận được được giữ nguyên dù trùng sample khác. '
        'raw_response giữ nguyên để kiểm tra adapter, PUT được xuất theo schema cohort hiện có.\n'
    )
    (args.output / 'REPORT.md').write_text(report, encoding='utf-8')
    save(args.output / 'status.json', {'phase': 'finished', 'state': 'failed' if incomplete else 'complete'})
    if incomplete:
        raise RuntimeError('Some requested completions are missing; inspect samples.jsonl')


if __name__ == '__main__':
    main()
