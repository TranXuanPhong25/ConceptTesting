"""Export saved oracle tests and HumanEval JSONL with a concept_testing field.

No model, reference or PUT execution. Accepts a modular run or a VF3/CF run.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

from final.src.benchmarks.datasets import load_metadata, load_tasks
from final.src.modular.call_builder import bind_call_arguments, entry_function, input_signature
from final.src.modular.input_contract import validate_input_literal
from final.src.runtime.contracts import bound_call_key


# Match runtime/worker.py:equivalent, including type/shape checks and relative tolerance.
FLOAT_COMPARATOR = '''def _matches(actual, expected):
    import numpy as np
    if actual == expected:
        return True
    atol = {atol!r}
    float_expected = isinstance(expected, float) or (
        isinstance(expected, (list, tuple)) and bool(expected)
        and all(isinstance(x, float) for x in expected))
    if atol == 0 and float_expected:
        atol = 1e-6
    if atol and type(actual) == type(expected):
        if isinstance(expected, (list, tuple)) and len(actual) != len(expected):
            return False
        return bool(np.allclose(actual, expected, rtol=1e-7, atol=atol))
    return False


'''


def render_test(task, records, atol):
    signature = input_signature(entry_function(task['prompt'], task['entry_point']))
    lines = ['def check(candidate):']
    needs_float = False
    root = task['entry_point'] == 'find_zero'
    for index, record in enumerate(records):
        validate_input_literal(record)
        bound = bind_call_arguments(signature, record)
        expected = ast.literal_eval(record['expected'])
        # Unparse validated literals so strings stay data and kwargs keep their call form.
        args = ast.parse(record['args'], mode='eval').body.elts
        kwargs = ast.parse(record['kwargs'], mode='eval').body
        call = ast.Call(func=ast.Name(id='candidate', ctx=ast.Load()), args=args,
                        keywords=[ast.keyword(arg=None, value=kwargs)] if kwargs.keys else [])
        expression = ast.unparse(call)
        if root:
            coefficients = next(iter(bound.values()))
            lines.extend([
                f'    result = {expression}',
                '    assert abs(sum([c * math.pow(result, i) for i, c in enumerate('
                f'{coefficients!r})])) <= {atol!r}, "input {index}"',
            ])
        else:
            floating = bool(atol) or isinstance(expected, float) or (
                isinstance(expected, (list, tuple)) and bool(expected)
                and all(isinstance(value, float) for value in expected))
            needs_float |= floating
            literal = ast.unparse(ast.parse(record['expected'], mode='eval').body)
            assertion = f'_matches({expression}, {literal})' if floating else f'{expression} == {literal}'
            lines.append(f'    assert {assertion}, "input {index}"')
    if not records:
        raise ValueError('Cannot export an empty test suite')
    prefix = 'import math\n\n\n' if root else ''
    if needs_float:
        prefix += FLOAT_COMPARATOR.format(atol=atol)
    source = prefix + '\n'.join(lines) + '\n'
    compile(source, '<exported-tests>', 'exec')
    return source


def write_dataset(tasks, exported, path: Path):
    tests = {row['task_id']: row['test'] for row in exported}
    with path.open('x', encoding='utf-8') as handle:
        for task in tasks:
            row = {**task, 'concept_testing': tests.get(task['task_id'])}
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')


def export_tests(source: Path, output: Path):
    tasks = load_tasks()
    metadata = load_metadata()
    stages = [path for path in (source, source / 'vf3', source / 'control_flow')
              if (path / 'tasks').is_dir()]
    if not stages:
        raise ValueError(f'No saved tasks found in {source}')
    exported, skipped = [], []
    for task in tasks:
        number = task['task_id'].split('/')[1]
        signature = input_signature(entry_function(task['prompt'], task['entry_point']))
        unique = {}
        artifacts = []
        source_inputs = 0
        for stage in stages:
            path = stage / 'tasks' / number / 'oracle_valid.json'
            if not path.exists():
                continue
            records = json.loads(path.read_text())['tests']
            artifacts.append({'path': str(path.relative_to(source)), 'inputs': len(records)})
            source_inputs += len(records)
            for record in records:
                validate_input_literal(record)
                key = bound_call_key(bind_call_arguments(signature, record))
                expected = ast.literal_eval(record['expected'])
                if key in unique:
                    if repr(ast.literal_eval(unique[key]['expected'])) != repr(expected):
                        raise ValueError(f"Conflicting expected outputs: {path}, {task['task_id']}")
                else:
                    unique[key] = record
        if not unique:
            skipped.append({'task_id': task['task_id'], 'reason':
                            'no_valid_inputs' if artifacts else 'missing_oracle'})
            continue
        exported.append({
            'task_id': task['task_id'], 'entry_point': task['entry_point'],
            'test': render_test(task, list(unique.values()), metadata[task['task_id']]['atol']),
            'inputs': len(unique), 'duplicates_removed': source_inputs - len(unique),
            'source_artifacts': artifacts,
        })
    if not exported:
        raise ValueError(f'No nonempty saved oracle tests found in {source}')
    output.mkdir(parents=True, exist_ok=False)
    for row in exported:
        (output / (row['task_id'].replace('/', '_') + '.py')).write_text(row['test'])
    with (output / 'tests.jsonl').open('w') as handle:
        for row in exported:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    write_dataset(tasks, exported, output / 'humaneval.jsonl')
    manifest = {
        'source': str(source.resolve()), 'tasks': len(exported), 'total_tasks': len(tasks),
        'inputs': sum(row['inputs'] for row in exported),
        'duplicates_removed': sum(row['duplicates_removed'] for row in exported),
        'skipped': skipped, 'new_model_calls': 0, 'evaluation': 'not_run',
    }
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='New directory for exported tests')
    options = parser.parse_args()
    print(json.dumps(export_tests(options.source, options.output), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
