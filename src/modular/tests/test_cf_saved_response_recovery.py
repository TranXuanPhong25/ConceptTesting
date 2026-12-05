import json

import pytest

from src.modular.response_json import read_input_object
from src.modular.spec_obligation.evidence import Evidence
from src.modular.spec_obligation.schema import parse_obligations
from src.modular.tests.test_repaired_obligation import context, obligation


def test_complete_fenced_proposal_keeps_obligations_before_review_prose():
    payload = {'obligations': [{**obligation(), 'strategies': None}],
               'inputs': [{'args': [[4, 4]], 'kwargs': {}}]}
    text = '```json\n' + json.dumps(payload) + '\n```\n\nPredicate self-review: the repeated values satisfy the scenario.'
    raw, repairs = read_input_object(text)
    assert raw == payload
    assert repairs == ['trailing_response_text_ignored']


def test_null_strategies_preserves_valid_obligation_and_json_call(tmp_path):
    evidence = Evidence(context(tmp_path, None), 'fixture')
    raw = {'obligations': [{**obligation(), 'strategies': None}]}
    accepted, errors = parse_obligations(raw, evidence)
    assert not errors
    assert len(accepted) == 1 and accepted[0]['strategies'] == {}
    assert raw['obligations'][0]['strategies'] is None
    assert evidence.standard_call({'args': [[4, 4]], 'kwargs': {}, 'program_id': 'p0'}) == {
        'args': '([4, 4],)', 'kwargs': '{}'}
    assert evidence.standard_call({'args': '([4, 4],)', 'kwargs': '{}'}) == {
        'args': '([4, 4],)', 'kwargs': '{}'}
    for record in ({'args': [], 'kwargs': {'unknown': 1}},
                   {'args': '__import__("os").system("false")', 'kwargs': '{}'},
                   {'args': [['x' * 16001]], 'kwargs': {}}):
        with pytest.raises((ValueError, TypeError)):
            evidence.standard_call(record)
