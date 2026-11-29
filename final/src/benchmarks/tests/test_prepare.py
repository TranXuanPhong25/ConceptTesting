import json
import os
import subprocess
import sys

import pytest

from final.src.benchmarks.run import prepare


def test_mbpp_plain_uses_shared_stages(tmp_path):
    from final.src.benchmarks.pipeline import adapter_task, run_benchmark
    from final.src.models.core_model import ModelResponse
    from final.src.modular.artifacts import ArtifactStore

    task = adapter_task({
        'task_id': 'MBPP/11', 'language': 'python', 'prompt': 'Return x plus one.',
        'entry_point': 'f', 'canonical_solution': 'def f(x):\n    return x + 1\n',
        'test': 'assert f(1) == 2', 'tests': ['assert f(1) == 2'],
    })
    candidates = {task['task_id']: [{'id': 'p0', 'code': 'def f(x): return 2\n'}]}
    store = ArtifactStore(tmp_path / 'run')

    class Calls:
        model_id = 'fixture'

        def token_count(self, messages):
            assert '{"inputs":[{"arguments":' in messages[1]['content']
            assert task['reference_source'] not in messages[1]['content']
            return 1

        def complete(self, *args, **kwargs):
            return ModelResponse('{"inputs":[{"arguments":{"x":1}},{"arguments":{"x":3}}]}')

    result = run_benchmark(
        [task],
        candidates,
        store,
        {'arms': ['plain']},
        calls=Calls(),
        native_lock=tmp_path / 'native.lock',
    )
    assert result['arms']['plain']['valid_inputs'] == 1
    assert result['arms']['plain']['detected'] == 1
    assert store.read('tasks/11/oracle_valid.json')['rejected'][0]['reason'] == 'base_duplicate'
    assert store.exists('tasks/11/evaluation/p0_retry_1.json')


def test_prepare_pins_sources_without_creating_model_or_launching_native(tmp_path, monkeypatch):
    monkeypatch.setattr('final.src.models.create_model', lambda **k: pytest.fail('model during prepare'))
    monkeypatch.setattr('final.src.runtime.execution.execute', lambda *a, **k: pytest.fail('native during prepare'))
    directory = tmp_path / 'prepared'
    preview = prepare({'dataset': 'mbpp', 'task_numbers': [11]}, directory)
    assert preview['cohort_status'] == 'pending'
    assert json.loads((directory / 'status.json').read_text())['new_model_calls'] == 0
    assert (directory / 'runtime/final/src/benchmarks/datasets.py').is_file()


def test_frozen_runtime_can_load_input_type_metadata(tmp_path):
    directory = tmp_path / 'prepared'
    prepare({'dataset': 'mbpp', 'task_numbers': [11]}, directory)
    subprocess.run(
        [
            sys.executable, '-P', '-B', '-c',
            'from final.src.modular.call_builder import CallBuilder; '
            'CallBuilder.for_source("def f(x): pass", "f"); '
            'from final.src.benchmarks.datasets import load_tasks; assert len(load_tasks()) == 164',
        ],
        cwd=tmp_path,
        env={**os.environ, 'PYTHONPATH': str(directory / 'runtime')},
        check=True,
        capture_output=True,
        text=True,
    )


def test_model_presets_are_preview_only_and_match_each_dataset():
    from final.src.benchmarks.pipeline import preview

    presets = json.loads(open('final/presets/benchmark_adapters.json').read())
    assert len(presets) == 3
    for preset in presets:
        values = dict(preset['parameters'])
        assert values.pop('preview_only') is True
        description = preview(values)
        assert values['completion_tokens'] == 8192
        if 'control_flow_4tool' in values['arms']:
            assert description['logical_call_cap'] == 'pending'
            assert values['context_tokens'] == 24576
        elif values['backend'] == 'vertex':
            assert values['arms'] == ['plain']
            assert description['logical_call_cap'] == 1
        else:
            assert values['arms'] == ['plain', 'ep_bva_vf3_hybrid', 'decision_table_vf3_hybrid']
            assert description['logical_call_cap'] == 5
        assert description['candidate_count'] is None
