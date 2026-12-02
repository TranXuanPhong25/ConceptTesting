"""Engineering fixtures; never execute benchmark references or PUTs."""
import ast
import json
from pathlib import Path

import pytest

from final.src.scripts.export_humaneval_tests import export_tests, render_test


TASK = {'task_id': 'HumanEval/0', 'entry_point': 'f', 'prompt': 'def f(x, y=0): pass\n',
        'canonical_solution': '    return x\n', 'test': 'def check(candidate): assert candidate(1) == 1\n'}


def check_for(records, *, task=TASK, atol=0):
    namespace = {}
    exec(render_test(task, records, atol), namespace)
    return namespace['check']


def record(args, expected, kwargs='{}'):
    return {'args': args, 'kwargs': kwargs, 'expected': expected}


def test_exact_assertions_preserve_kwargs_and_escaped_strings():
    text = 'quote\' and newline\n__import__("os")'
    check = check_for([record('()', repr(text), repr({'x': text, 'y': 2}))])
    check(lambda x, y: x)
    with pytest.raises(AssertionError):
        check(lambda x, y: 'wrong')


@pytest.mark.parametrize('expected,actual,atol', [
    ('0.33', 0.33000001, 1e-6),
    ('[0.33, 1.0]', [0.33000001, 1.0], 0),
    ('(0.33,)', (0.33000001,), 0),
])
def test_float_comparison_accepts_rounding_and_rejects_wrong_values(expected, actual, atol):
    check = check_for([record('(1,)', expected)], atol=atol)
    check(lambda x: actual)
    with pytest.raises(AssertionError):
        check(lambda x: 10.0)


def test_comparator_matches_runtime_on_synthetic_values():
    # Extract only the pure comparator; worker.py is otherwise a sandbox entry point.
    path = Path('final/src/runtime/worker.py')
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'equivalent')
    namespace = {}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    from final.src.scripts.export_humaneval_tests import FLOAT_COMPARATOR

    for atol in (0, 1e-6, 1e-4):
        exported = {}
        exec(FLOAT_COMPARATOR.format(atol=atol), exported)
        for actual, expected in [(1, 1), (True, 1), (1.0000001, 1.0), (1, 1.0000001),
                                 ([1.0000001], [1.0]), ([1.0, 2.0], [1.0]),
                                 ((1.0000001,), (1.0,)), ([1.0], (1.0,)),
                                 ([], []), ('x', 'y'), (None, None)]:
            try:
                result = namespace['equivalent']({'entry': 'f', 'atol': atol}, (), {}, actual, expected)
            except Exception as error:
                with pytest.raises(type(error)):
                    exported['_matches'](actual, expected)
            else:
                assert exported['_matches'](actual, expected) == result


def test_root_accepts_different_valid_solutions_and_preserves_coefficients():
    task = {**TASK, 'entry_point': 'find_zero', 'prompt': 'def find_zero(xs): pass\n'}
    check = check_for([record('()', '-1.0', "{'xs': [-1, 0, 1]}")], task=task, atol=1e-4)

    def candidate(xs):
        xs.clear()
        return 1.0

    check(candidate)
    with pytest.raises(AssertionError):
        check(lambda xs: 0.0)


def test_export_merges_bound_calls_reports_missing_and_does_not_overwrite(tmp_path, monkeypatch):
    import final.src.scripts.export_humaneval_tests as module

    monkeypatch.setattr(module, 'load_tasks', lambda: [TASK, {**TASK, 'task_id': 'HumanEval/1'}])
    monkeypatch.setattr(module, 'load_metadata', lambda: {'HumanEval/0': {'atol': 0}})
    source, output = tmp_path / 'source', tmp_path / 'output'
    for stage, tests in [('vf3', [record('(2,)', '2')]),
                         ('control_flow', [record('()', '2', "{'x': 2, 'y': 0}"), record('(3,)', '3')])]:
        path = source / stage / 'tasks/0/oracle_valid.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'tests': tests}))
    manifest = export_tests(source, output)
    assert manifest['inputs'] == 2 and manifest['duplicates_removed'] == 1
    assert manifest['skipped'] == [{'task_id': 'HumanEval/1', 'reason': 'missing_oracle'}]
    row = json.loads((output / 'tests.jsonl').read_text())
    assert row['test'] == (output / 'HumanEval_0.py').read_text()
    dataset = [json.loads(line) for line in (output / 'humaneval.jsonl').read_text().splitlines()]
    assert dataset == [{**TASK, 'concept_testing': row['test']},
                       {**TASK, 'task_id': 'HumanEval/1', 'concept_testing': None}]
    with pytest.raises(FileExistsError):
        export_tests(source, output)
    path.write_text(json.dumps({'tests': [record('(2,)', '99')]}))
    with pytest.raises(ValueError, match='Conflicting expected'):
        export_tests(source, tmp_path / 'conflict')
    assert not (tmp_path / 'conflict').exists()


@pytest.mark.parametrize('row', [record('(1,)', '__import__("os")'),
                                     record('(__import__("os"),)', '1')])
def test_rejects_executable_expressions(row):
    with pytest.raises(ValueError):
        render_test(TASK, [row], 0)
