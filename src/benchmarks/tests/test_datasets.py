import ast
import gzip
import json

import pytest

from src.benchmarks.datasets import DatasetLoader, load_humaneval, load_mbpp
from src.benchmarks.datasets import load_tasks


def test_humaneval_preserves_existing_python_tasks():
    rows = load_humaneval()
    assert {row['task_id'] for row in rows} == {f'HumanEval/{i}' for i in range(164)}
    assert rows == [{**task, 'language': 'python'} for task in load_tasks()]


def test_bundled_datasets_have_official_task_sets():
    with gzip.open('src/data/benchmarks/mbppplus_v0.2.0.jsonl.gz', 'rt') as handle:
        official = [json.loads(line) for line in handle if line.strip()]
    tasks = load_mbpp()
    assert len(tasks) == 378
    assert {row['task_id'] for row in tasks} == {f'MBPP/{row["task_id"]}' for row in official}
    assert all(task['canonical_solution'] == row['code'] for task, row in zip(tasks, sorted(official, key=lambda r: int(r['task_id']))))


def test_load_mbpp_normalizes_entry_and_tests(tmp_path):
    path = tmp_path / "mbpp.jsonl"
    path.write_text(json.dumps({
        "task_id": 11,
        "text": "Add two numbers.",
        "code": "def add(a, b):\n    return a + b\n",
        "test_list": ["assert add(1, 2) == 3"],
        "test_setup_code": "from math import prod",
        "challenge_test_list": [],
    }) + "\n")

    rows = load_mbpp(path)

    assert rows == [{
        "task_id": "MBPP/11",
        "language": "python",
        "prompt": "Add two numbers.",
        "entry_point": "add",
        "canonical_solution": "def add(a, b):\n    return a + b\n",
        "test": "from math import prod\nassert add(1, 2) == 3",
        "test_setup_code": "from math import prod",
        "tests": ["assert add(1, 2) == 3"],
    }]


@pytest.mark.parametrize('config,prefix,count', [
    ('HE-py', 'HumanEval', 164),
    ('MBPP-py', 'MBPP', 378),
])
def test_loader_selects_dataset_from_config(config, prefix, count):
    tasks = DatasetLoader(config).load_tasks()
    assert len(tasks) == count
    assert all(task['task_id'].startswith(prefix + '/') for task in tasks)


@pytest.mark.parametrize('config', ['HE-c', 'he-cpp', 'he-java', 'unknown'])
def test_loader_rejects_unavailable_datasets(config):
    with pytest.raises(ValueError):
        DatasetLoader(config)


def test_loader_loads_humaneval_metadata():
    loader = DatasetLoader('HE-py')
    assert set(loader.load_metadata()) == {task['task_id'] for task in loader.load_tasks()}


def test_mbpp_contract_metadata_covers_pinned_tasks_and_compiles():
    loader = DatasetLoader('mbpp-py')
    tasks, metadata = loader.load_pipeline_inputs()
    assert set(metadata) == {task['task_id'] for task in tasks}
    assert len(metadata) == 378
    for task in tasks:
        record = metadata[task['task_id']]
        assert record['contract'].strip()
        assert record['entry_point'] == task['entry_point']
        assert record['atol'] == 0  # This change preserves the existing comparison policy.
        assert set(record) == {'contract', 'atol', 'entry_point'}
        ast.parse(task['prompt'] + record['contract'] + '\n    return True\n')


def test_mbpp_metadata_refuses_a_different_dataset(tmp_path, monkeypatch):
    from src.benchmarks import datasets
    other = tmp_path / 'changed.jsonl.gz'
    other.write_bytes(b'not the pinned dataset')
    monkeypatch.setattr(datasets, 'MBPP_PATH', other)
    with pytest.raises(ValueError, match='does not match the pinned dataset'):
        DatasetLoader('mbpp-py').load_metadata()


def test_mbpp_contract_refuses_mismatched_entry_point():
    loader = DatasetLoader('mbpp-py')
    task = next(t for t in loader.load_tasks() if t['task_id'] == 'MBPP/11')
    task.update(entry_point='unrelated', canonical_solution='def unrelated(x): return x')
    with pytest.raises(ValueError, match='entry point does not match'):
        loader.load_pipeline_inputs([task])


@pytest.mark.parametrize('number,valid,invalid', [
    (11, "('hello', 'l')", "('a', '')"),
    (427, "('2026-01-02',)", "('not-a-date',)"),
    (65, '([[1, 2], [3]],)', "([['bad']],)"),
])
def test_mbpp_loaded_contract_filters_inputs_before_reference(number, valid, invalid, tmp_path):
    from src.modular.artifacts import ArtifactStore
    from src.modular.context import PipelineSettings, TaskContext
    from src.modular.reference_oracle import run_reference_oracle

    loader = DatasetLoader('mbpp-py')
    task = next(t for t in loader.load_tasks() if t['task_id'] == f'MBPP/{number}')
    tasks, metadata = loader.load_pipeline_inputs([task])
    context = TaskContext(tasks[0], metadata[task['task_id']], ArtifactStore(tmp_path),
                          PipelineSettings(), cohort_task={'programs': [], 'base_input_keys': []})
    context.inputs = {'task_id': task['task_id'], 'arms': {'plain': {'inputs': [
        {'args': valid, 'kwargs': '{}'}, {'args': invalid, 'kwargs': '{}'},
    ]}}}
    result = run_reference_oracle(context, reference_programs=loader.load_reference_programs())
    assert [test['args'] for test in result['tests']] == [valid]
    assert result['arm_indices']['plain'] == [0]
    assert result['rejected'][0]['index'] == 1
    assert result['rejected'][0]['outcomes'][0]['status'] == 'invalid_domain'
