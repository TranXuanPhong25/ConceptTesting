import json

import pytest

from final.src.benchmarks.cf_predicate_ablation import PairedCalls, unmeasured_scenario
from final.src.modular.artifacts import ArtifactStore


def test_disabled_measurement_never_reads_or_evaluates_predicate():
    class NoMeasurement:
        def __getattribute__(self, name):
            raise AssertionError('Measurement must not run')
    assert unmeasured_scenario(NoMeasurement(), {}, {}, base=True) == (None, 'predicate_measurement_disabled')


def test_proposal_reused_only_with_identical_request(tmp_path):
    source, output = tmp_path / 'baseline', tmp_path / 'output'
    output.mkdir()
    (output / 'config_snapshot.json').write_text(json.dumps({'paired_source': str(source)}))
    request = {'messages': [{'role': 'user', 'content': 'same'}], 'temperature': .7, 'max_tokens': 10000, 'seed': 1}
    directory = source / 'tasks/0/calls/cf_propose'
    directory.mkdir(parents=True)
    (directory / 'request.json').write_text(json.dumps(request))
    (directory / 'response.json').write_text(json.dumps({'text': '{}', 'usage': {}, 'finish_reason': 'stop'}))
    store = ArtifactStore(output / 'variant')
    calls = PairedCalls(object(), store)
    assert calls.complete(0, 'cf_propose', request['messages'], temperature=.7, max_tokens=10000, seed=1).text == '{}'
    assert store.read('tasks/0/reuse/cf_propose.json')['reused']
    with pytest.raises(AssertionError, match='Paired proposal mismatch'):
        calls.complete(0, 'cf_propose', [], temperature=.7, max_tokens=10000, seed=1)


def test_changed_construct_may_call_model_while_proposal_must_match(tmp_path, monkeypatch):
    from final.src.models.core_model import ModelResponse
    from final.src.modular.calls import RecordedModelCalls
    (tmp_path / 'config_snapshot.json').write_text(json.dumps({'paired_source': str(tmp_path / 'source')}))
    store = ArtifactStore(tmp_path / 'variant')
    calls = PairedCalls(object(), store)
    monkeypatch.setattr(RecordedModelCalls, 'complete', lambda *args, **kwargs: ModelResponse('{}', {}, 'stop'))
    assert calls.complete(0, 'cf_construct', [], temperature=.7, max_tokens=10000, seed=1).text == '{}'
    assert store.read('tasks/0/reuse/cf_construct.json')['new_model_call']
