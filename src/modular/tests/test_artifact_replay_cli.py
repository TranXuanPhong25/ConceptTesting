"""Replay exported results without generation history or a runtime snapshot."""
import json

import pytest

from src.modular import run
from src.runtime.artifacts import save


def test_cli_replays_result_artifacts_without_generation_dependencies(tmp_path, monkeypatch, capsys):
    directory = tmp_path / 'exported'
    save(directory / 'tasks/0/result.json', {
        'task_id': 'HumanEval/0', 'base_pass': 3,
        'arms': {'ep_bva_vf3_hybrid': {'valid_inputs': 2, 'detected_put_ids': [1]}},
    })
    save(directory / 'tasks/1/result.json', {
        'task_id': 'HumanEval/1', 'base_pass': 2,
        'arms': {'ep_bva_vf3_hybrid': {'valid_inputs': 0, 'detected_put_ids': []}},
    })
    before = {p: p.read_bytes() for p in directory.rglob('*') if p.is_file()}

    def forbidden(*args, **kwargs):
        pytest.fail('Artifact replay must not load generation settings, datasets, models or executors')

    for name in ('load_pipeline_settings', 'prepare_pipeline', 'construct_pipeline', 'BenchmarkPipeline'):
        monkeypatch.setattr(run, name, forbidden)
    monkeypatch.setattr('src.models.create_model', forbidden)
    monkeypatch.setattr('src.modular.reference_oracle.execute', forbidden)
    monkeypatch.setattr('src.modular.put_evaluation.execute', forbidden)
    assert run.main(['--mode', 'replay', '--artifacts', str(directory)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        'mode': 'replay', 'scored_tasks': 2,
        'arms': {'ep_bva_vf3_hybrid': {
            'valid_inputs': 2, 'detected': 1, 'tasks_detected': 1, 'tested_base_pass': 3,
        }},
    }
    assert {p: p.read_bytes() for p in directory.rglob('*') if p.is_file()} == before
    assert run.main(['--artifacts', str(directory), '--task-ids', 'HumanEval/1']) == 0
    assert json.loads(capsys.readouterr().out)['arms']['ep_bva_vf3_hybrid']['valid_inputs'] == 0
    with pytest.raises(FileNotFoundError, match='Missing saved task results'):
        run.main(['--mode', 'replay', '--artifacts', str(directory), '--task-ids', 'HumanEval/2'])
    assert {p: p.read_bytes() for p in directory.rglob('*') if p.is_file()} == before
