"""Count inputs in existing response and batch artifacts without running workloads."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from final.src.modular.black_box.catalogue_response import read_catalogue_response


def response_input_count(response):
    raw, repairs = read_catalogue_response(response['text'])
    records = raw.get('inputs', [])
    if not isinstance(records, list):
        raise ValueError('inputs_list_required')
    return len(records), bool(repairs)


def summarize(source):
    responses = defaultdict(Counter)
    paired_responses = defaultdict(Counter)
    response_groups = defaultdict(Counter)
    batches = defaultdict(Counter)
    errors = []
    for path in sorted(source.rglob('response.json')):
        if path.parent.parent.name != 'calls':
            continue
        relative = path.relative_to(source)
        if any(part in ('runtime', 'source_snapshot') for part in relative.parts):
            continue
        call = path.parent.name
        if '_unknown_attempt_' in call:
            continue
        counts = responses[call]
        counts['responses'] += 1
        pair = None
        if call.endswith(('_initial', '_feedback')):
            arm = call.rsplit('_', 1)[0]
            if arm in ('ep_bva_vf3_hybrid', 'decision_table_vf3_hybrid'):
                pair = paired_responses[(str(path.parents[2]), arm)]
                pair['responses'] += 1
        try:
            response = json.loads(path.read_text())
            count, repaired = response_input_count(response)
            counts[f'inputs_{count}'] += 1
            counts['repaired'] += repaired
            counts['at_least_20'] += count >= 20
            counts['at_least_40'] += count >= 40
            counts['length'] += response.get('finish_reason') in ('length', 'max_tokens')
            if pair is not None:
                pair['parsed_responses'] += 1
                pair['inputs'] += count
        except (ValueError, TypeError, KeyError, RecursionError, MemoryError) as error:
            counts['parse_errors'] += 1
            errors.append({'path': str(path), 'error': type(error).__name__})
    for (_, arm), pair in paired_responses.items():
        counts = response_groups[arm]
        counts['tasks_with_responses'] += 1
        if pair['responses'] != 2:
            counts['missing_round'] += 1
        elif pair['parsed_responses'] != 2:
            counts['parse_errors'] += 1
        else:
            counts['parsed_pairs'] += 1
            counts['exact_40'] += pair['inputs'] == 40
            counts['at_least_40'] += pair['inputs'] >= 40
    for path in sorted(source.rglob('inputs.json')):
        if path.parent.parent.name != 'tasks':
            continue
        relative = path.relative_to(source)
        if any(part in ('runtime', 'source_snapshot') for part in relative.parts):
            continue
        try:
            batch = json.loads(path.read_text())
            if batch.get('skip'):
                batches['skipped_tasks'][batch['skip']] += 1
            for arm, record in batch.get('arms', {}).items():
                count = len(record['inputs'])
                counts = batches[arm]
                counts['batches'] += 1
                counts[f'inputs_{count}'] += 1
                target = 40 if arm in ('ep_bva_vf3_hybrid', 'decision_table_vf3_hybrid') else 20
                counts['target'] = target
                counts['at_least_target'] += count >= target
        except (ValueError, TypeError, KeyError) as error:
            errors.append({'path': str(path), 'error': type(error).__name__})
    return {'source': str(source), 'responses': dict(responses), 'response_groups': dict(response_groups),
            'batches': dict(batches), 'errors': errors}


def print_summary(result):
    print('\n' + result['source'])
    print('Response đã lưu, số input đọc được trước validation và oracle')
    print('| Call | Response | Đúng 20 | ≥20 | Đúng 40 | ≥40 | 0 input | Lỗi đọc | Có phục hồi | Chạm cap |')
    print('|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
    for call, counts in sorted(result['responses'].items()):
        fields = ('responses', 'inputs_20', 'at_least_20', 'inputs_40', 'at_least_40',
                  'inputs_0', 'parse_errors', 'repaired', 'length')
        print('| ' + call + ' | ' + ' | '.join(str(counts.get(key, 0)) for key in fields) + ' |')
    print('\nVF3 cộng input trong hai response initial và feedback, trước validation và loại trùng')
    print('| Arm | Task có response | Cặp đọc được | Đúng 40 | ≥40 | Thiếu lượt | Lỗi đọc |')
    print('|---|---:|---:|---:|---:|---:|---:|')
    for arm, counts in sorted(result['response_groups'].items()):
        fields = ('tasks_with_responses', 'parsed_pairs', 'exact_40', 'at_least_40', 'missing_round', 'parse_errors')
        print('| ' + arm + ' | ' + ' | '.join(str(counts.get(key, 0)) for key in fields) + ' |')
    print('\nBatch đã lưu sau xử lý generation')
    print('| Arm | Batch | Mốc input/batch | Đúng mốc | ≥mốc | 0 input |')
    print('|---|---:|---:|---:|---:|---:|')
    for arm, counts in sorted(result['batches'].items()):
        if arm == 'skipped_tasks':
            continue
        target = counts['target']
        values = (counts['batches'], target, counts.get(f'inputs_{target}', 0),
                  counts.get('at_least_target', 0), counts.get('inputs_0', 0))
        print('| ' + arm + ' | ' + ' | '.join(map(str, values)) + ' |')
    print('Task skip ' + json.dumps(result['batches'].get('skipped_tasks', {}), ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directories', type=Path, nargs='+')
    parser.add_argument('--json', action='store_true', help='Print full counts and error paths as JSON.')
    args = parser.parse_args()
    for source in args.directories:
        if not source.is_dir():
            parser.error(f'Directory does not exist: {source}')
    results = [summarize(source.resolve()) for source in args.directories]
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for result in results:
            print_summary(result)


if __name__ == '__main__':
    main()
