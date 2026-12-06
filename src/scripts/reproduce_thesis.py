"""Recompute the thesis tables from saved cohorts, verdicts and confirmations."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import json
import hashlib
from math import comb
from pathlib import Path

from src.modular.detection_kinds import (
    evaluation_observations, observation_kind, strongest_kind,
    KIND_ORDER as FAILURE_KIND_ORDER, KIND_LABELS, SAME_KIND as FAILURE_SAME_KIND,
)

ROOT = Path(__file__).resolve().parents[2]
SOURCE_MAP = Path(__file__).with_name('thesis_sources.json')
TABLES = {
    'cohorts': 'tab:base-screen / tab:put-screening-detail',
    'overall': 'tab:overall-comparison',
    'overlap': 'tab:naive-overlap / tab:naive-overlap-mbpp',
    'tools': 'tab:pynguin-input-stages',
    'passk': 'tab:before-after-passk',
    'phases': 'tab:glm-phase-ablation / tab:glm-phase-ablation-mbpp',
}
KIND_ORDER = tuple(KIND_LABELS[kind] for kind in FAILURE_KIND_ORDER)
SAME_KIND = {statuses: KIND_LABELS[kind] for statuses, kind in FAILURE_SAME_KIND.items()}


def read(path):
    return json.loads(path.read_text())


def selected_indices(root, source, task_id, row, oracle):
    """Project a combined target suite onto one tool's saved source inputs."""
    selected = set().union(*(set(row['arm_indices'][arm]) for arm in source['arms']))
    membership = source.get('input_membership')
    if membership is None:
        return selected
    directory = root / membership['directory'] / 'tasks' / task_id.split('/')[-1]
    original = read(directory / 'result.json')
    if original['task_id'] != task_id:
        raise ValueError(f'{directory}: wrong membership task ID')
    if original.get('skip') == 'no_base_pass':
        return set()
    if original.get('skip'):
        raise ValueError(f'{directory}: unresolved tool membership')
    inputs = read(directory / 'oracle_valid.json')
    keys = {inputs['tests'][index]['input_key'] for index in inputs['arm_indices'][membership['arm']]}
    return {index for index in selected if oracle['tests'][index]['input_key'] in keys}


class SavedResults:
    def __init__(self, root, sources):
        self.root = root
        self.sources = sources
        self.cohorts = {}
        self.suites = {}

    def cohort(self, name):
        if name in self.cohorts:
            return self.cohorts[name]
        definition = self.sources['cohorts'][name]
        tasks = read(self.root / definition['path'])['tasks']
        by_id = {task['task_id']: task for task in tasks}
        if len(by_id) != len(tasks) or len(tasks) != definition['tasks']:
            raise ValueError(f'{name}: incomplete or duplicate cohort tasks')
        representatives, passing, raw_passing = set(), set(), set()
        verdicts = Counter()
        for task in tasks:
            if task['generated'] != len(task['programs']):
                raise ValueError(f'{name}: inconsistent generated count for {task["task_id"]}')
            seen, ids = {}, set()
            for program in task['programs']:
                key = (task['task_id'], str(program['id']))
                if key in ids:
                    raise ValueError(f'{name}: duplicate PUT ID {key}')
                ids.add(key)
                status = program['base']['status']
                if status == 'pass':
                    raw_passing.add(key)
                try:
                    syntax = ast.dump(ast.parse(program['code']), include_attributes=False)
                except SyntaxError:
                    if status == 'pass':
                        raise ValueError(f'{name}: syntax error marked base-pass at {key}')
                    syntax = ('syntax_error', program['code'])
                if syntax in seen:
                    if seen[syntax] != status:
                        raise ValueError(f'{name}: identical ASTs have inconsistent base verdicts')
                    continue
                seen[syntax] = status
                representatives.add(key)
                verdicts[status] += 1
                if status == 'pass':
                    passing.add(key)
            if sum(p['base']['status'] == 'pass' for p in task['programs']) != task['base_pass']:
                raise ValueError(f'{name}: inconsistent base-pass count for {task["task_id"]}')
        result = {**definition, 'tasks': by_id, 'representatives': representatives,
                  'passing': passing, 'raw_passing': raw_passing, 'verdicts': verdicts}
        self.cohorts[name] = result
        return result

    def suite(self, name):
        if name in self.suites:
            return self.suites[name]
        definition = self.sources['suites'][name]
        cohort = self.cohort(definition['cohort'])
        detected, tested, inputs, evidence = set(), set(), set(), {}
        for source in definition['runs']:
            directory = self.root / source['directory']
            for task_id in cohort['tasks']:
                task_directory = directory / 'tasks' / task_id.split('/')[-1]
                row = read(task_directory / 'result.json')
                if row['task_id'] != task_id:
                    raise ValueError(f'{task_directory}: wrong task ID')
                if row.get('skip'):
                    if row['skip'] != 'no_base_pass' or cohort['tasks'][task_id]['base_pass']:
                        raise ValueError(f'{task_directory}: unresolved task {row["skip"]}')
                    continue
                for arm in source['arms']:
                    data = row['arms'][arm]
                    keys = {(task_id, str(put)) for put in data['detected_put_ids']}
                    if not keys <= cohort['raw_passing']:
                        raise ValueError(f'{task_directory}: detected PUT failed the base suite')
                    indices = set(row['arm_indices'][arm])
                    if data['valid_inputs'] != len(indices):
                        raise ValueError(f'{task_directory}: inconsistent valid-input count')
                    if source.get('input_membership'):
                        oracle = read(task_directory / 'oracle_valid.json')['tests']
                        indices &= selected_indices(self.root, source, task_id, row, {'tests': oracle})
                        keys = {(task_id, str(put)) for put, outcome in row['outcomes'].items()
                                if indices & set(outcome['failing'])}
                        if not keys <= cohort['raw_passing']:
                            raise ValueError(f'{task_directory}: projected detection failed base tests')
                    detected.update(keys)
                    if indices:
                        oracle = read(task_directory / 'oracle_valid.json')['tests']
                        inputs.update((task_id, oracle[index]['input_key']) for index in indices)
                        tested.update((task_id, str(put)) for put in row['outcomes'])
                    for key in keys & cohort['representatives']:
                        outcome = row['outcomes'][key[1]]
                        failing = indices & set(outcome['failing'])
                        if not failing:
                            raise ValueError(f'{task_directory}: detection has no witness for {key}')
                        evidence.setdefault(key, []).append((task_directory, key[1], outcome, failing))
        result = {'cohort': definition['cohort'], 'raw': detected,
                  'detected': detected & cohort['representatives'],
                  'tested': tested & cohort['passing'], 'inputs': inputs, 'evidence': evidence}
        self.suites[name] = result
        return result


def counts_by_kind(evidence, keys):
    counts = dict.fromkeys(KIND_ORDER, 0)
    for key in keys:
        kinds = set()
        for directory, put, outcome, indices in evidence[key]:
            observations = evaluation_observations(directory, put, outcome)
            for index in indices:
                kinds.add(observation_kind(observations[index]))
        counts[KIND_LABELS[strongest_kind(kinds)]] += 1
    return counts


def detection_row(results, suite_name):
    suite = results.suite(suite_name)
    cohort = results.cohort(suite['cohort'])
    denominator = len(cohort['passing'])
    detected = len(suite['detected'])
    return {'detected': detected, 'base_pass': denominator,
            'percent': round(100 * detected / denominator, 2) if denominator else None}


def make_tables(results, selected):
    sources = results.sources
    tables = {}
    if selected in ('all', 'cohorts'):
        rows = []
        for name in sources['cohorts']:
            cohort = results.cohort(name)
            raw = cohort['model'] == 'deepseek'
            verdicts = Counter(p['base']['status'] for t in cohort['tasks'].values()
                               for p in t['programs']) if raw else cohort['verdicts']
            raw_count = sum(t['generated'] for t in cohort['tasks'].values())
            rows.append({'benchmark': cohort['benchmark'], 'model': cohort['model'],
                         'tasks': len(cohort['tasks']),
                         'eligible_tasks': len({task for task, put in cohort['passing']}),
                         'count_basis': '10 mẫu/task' if raw else 'AST',
                         'total_puts': raw_count if raw else len(cohort['representatives']),
                         'base_pass': verdicts['pass'], 'base_fail': verdicts['fail'],
                         'base_error': verdicts['error'], 'base_timeout': verdicts['timeout']})
        tables['cohorts'] = rows
    if selected in ('all', 'overall'):
        rows = []
        for entry in sources['overall']:
            cohort = results.cohort(results.sources['suites'][entry['source']]['cohort'])
            original = detection_row(results, entry['source'])
            target = detection_row(results, entry['target'])
            rows.append({'benchmark': cohort['benchmark'], 'model': cohort['model'], 'method': entry['method'],
                         'source_detected': original['detected'], 'source_base': original['base_pass'],
                         'source_percent': original['percent'], 'deepseek_detected': target['detected'],
                         'deepseek_base': target['base_pass'], 'deepseek_percent': target['percent']})
        tables['overall'] = rows
    if selected in ('all', 'overlap'):
        rows = []
        for entry in sources['overlap']:
            cohort = results.cohort(entry['cohort'])
            ct, naive = (results.suite(entry[method]) for method in ('ct', 'naive'))
            for label, keys, evidence in [
                ('shared', ct['detected'] & naive['detected'], ct['evidence']),
                ('CT_only', ct['detected'] - naive['detected'], ct['evidence']),
                ('Naive_only', naive['detected'] - ct['detected'], naive['evidence']),
            ]:
                rows.append({'benchmark': cohort['benchmark'], 'model': cohort['model'], 'group': label,
                             **counts_by_kind(evidence, keys), 'total': len(keys)})
        tables['overlap'] = rows
    if selected in ('all', 'tools'):
        rows = []
        for entry in sources['tools']:
            ct = results.suite(entry['ct'])
            cohort = results.cohort(ct['cohort'])
            suite = results.suite(entry['suite'])
            rows.append({'benchmark': cohort['benchmark'], 'model': entry['model'], 'tool': entry['tool'],
                         'valid_inputs': len(suite['inputs']), 'tested_puts': len(suite['tested']),
                         'detected': len(suite['detected']), 'base_pass': len(cohort['passing']),
                         'tool_only': len(suite['detected'] - ct['detected']),
                         'CT_only': len(ct['detected'] - suite['detected'])})
        tables['tools'] = rows
    if selected in ('all', 'passk'):
        rows = []
        for name, groups in sources['passk_candidates'].items():
            cohort = results.cohort(name)
            tasks = list(cohort['tasks'].values())
            if any(task['generated'] != 10 for task in tasks):
                raise ValueError(f'{name}: pass@k requires all ten original samples')
            chosen = {'Base': None}
            for method, candidates in groups.items():
                chosen[method] = max(candidates, key=lambda suite: len(results.suite(suite)['raw']))
            for method, suite_name in chosen.items():
                detected = results.suite(suite_name)['raw'] if suite_name else set()
                by_task = Counter(task for task, put in detected)
                remaining = [task['base_pass'] - by_task[task['task_id']] for task in tasks]
                if any(c < 0 or c > 10 for c in remaining):
                    raise ValueError(f'{suite_name}: invalid remaining PUT count')
                scores = {f'pass@{k}': round(100 * sum(1 - comb(10 - c, k) / comb(10, k)
                                                     for c in remaining) / len(tasks), 2) for k in (1, 5, 10)}
                rows.append({'benchmark': cohort['benchmark'], 'method': method, 'selected_suite': suite_name,
                             'surviving_puts': sum(remaining), 'tasks_detected': len(by_task) if suite_name else None,
                             'tasks_surviving': sum(c > 0 for c in remaining), 'tasks': len(tasks), **scores})
        tables['passk'] = rows
    if selected in ('all', 'phases'):
        rows = []
        for name, configurations in sources['phases'].items():
            cohort = results.cohort(name)
            for entry in configurations:
                suite = results.suite(entry['suite'])
                detected = len(suite['detected'])
                denominator = len(cohort['passing'])
                rows.append({'benchmark': cohort['benchmark'], 'model': cohort['model'], 'phase': entry['phase'],
                             'valid_inputs': len(suite['inputs']), 'detected': detected, 'base_pass': denominator,
                             'percent': round(100 * detected / denominator, 2),
                             **counts_by_kind(suite['evidence'], suite['detected'])})
        tables['phases'] = rows
    return tables


def markdown(tables):
    lines = ['# Tái tính bảng kết quả khóa luận', '',
             'Kết quả tính từ checkpoint gốc. Đếm PUT theo đại diện AST đầu tiên trong mỗi task. '
             'Quy mô cohort DeepSeek và pass@1/5/10 giữ đủ 10 mẫu/task. SG là sai giá trị, NL là ngoại lệ, '
             'QTG là timeout, mixed là hai lượt thất bại khác loại.',
             '0 model call mới, 0 lượt chạy oracle/PUT mới. Artifact thiếu làm lệnh dừng và chỉ rõ file.', '']
    for table, rows in tables.items():
        label = TABLES[table]
        lines += [f'## {label}', '']
        headers = list(rows[0])
        lines += ['| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join('---' for _ in headers) + ' |']
        for row in rows:
            lines.append('| ' + ' | '.join('--' if row[key] is None else str(row[key]) for key in headers) + ' |')
        lines.append('')
    return '\n'.join(lines)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--table', choices=['all', *TABLES], default='all')
    parser.add_argument('--sources', type=Path, default=SOURCE_MAP, help='JSON mapping cohorts, suites and table rows')
    parser.add_argument('--data-root', type=Path, default=ROOT, help='Root of the original or restored artifact tree')
    parser.add_argument('--list-sources', action='store_true', help='Print source paths without reading run artifacts')
    parser.add_argument('--json', action='store_true', help='Print the computed tables as JSON')
    parser.add_argument('--output', type=Path, help='New directory for REPORT.md, results.json and the source map')
    args = parser.parse_args(arguments)
    sources = read(args.sources)
    if args.list_sources:
        print(json.dumps(sources, ensure_ascii=False, indent=2))
        return 0
    if args.output is not None and args.output.exists():
        parser.error('--output must name a new directory')
    results = SavedResults(args.data_root.resolve(), sources)
    try:
        receipt = results.root / '.concepttesting-results.json'
        if receipt.is_file() and sources.get('snapshot_date'):
            package = read(receipt)
            if package.get('snapshot_date') != sources['snapshot_date']:
                raise ValueError(f"Bundle không cùng snapshot {sources['snapshot_date']}; cần tải bundle kết quả mới")
            if package.get('source_map_sha256') != hashlib.sha256(args.sources.read_bytes()).hexdigest():
                raise ValueError('Source map khác bản trong bundle; dùng --sources trỏ tới src/scripts/thesis_sources.json trong cây đã khôi phục')
        tables = make_tables(results, args.table)
    except (OSError, KeyError, ValueError, IndexError) as error:
        parser.exit(1, f'Không tính được bảng: {error}\n')
    report = markdown(tables)
    if args.output is not None:
        args.output.mkdir(parents=True, exist_ok=False)
        (args.output / 'REPORT.md').write_text(report + '\n')
        (args.output / 'results.json').write_text(json.dumps(tables, ensure_ascii=False, indent=2) + '\n')
        (args.output / 'thesis_sources.json').write_text(json.dumps(sources, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(tables, ensure_ascii=False, indent=2) if args.json else report)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
