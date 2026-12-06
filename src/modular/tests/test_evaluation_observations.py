"""Audit readers preserve original indices and distinguish one pass from two observations."""
import pytest

from src.modular.detection_kinds import evaluation_observations, observation_kind, classify_arm, kind_counts
from src.scripts.reproduce_thesis import counts_by_kind
from src.runtime.artifacts import save


def test_partial_confirmation_maps_subset_index_to_original_input(tmp_path):
    save(tmp_path / "evaluation/4_0.json", {"tests": [{"status": "pass"}, {"status": "fail"}, {"status": "timeout"}]})
    save(tmp_path / "evaluation/4_retry_1.json", {"tests": [{"status": "fail"}, {"status": "pass"}]})
    result = evaluation_observations(tmp_path, "4", {"retested": [1, 2]})
    assert result == [[{"status": "pass"}], [{"status": "fail"}, {"status": "fail"}],
                      [{"status": "timeout"}, {"status": "pass"}]]


def test_all_pass_confirmation_needs_no_second_file(tmp_path):
    save(tmp_path / "evaluation/4_0.json", {"tests": [{"status": "pass"}]})
    assert evaluation_observations(tmp_path, "4", {"retested": []}) == [[{"status": "pass"}]]


def test_historical_full_repeats_remain_readable(tmp_path):
    save(tmp_path / "evaluation/4_0.json", {"tests": [{"status": "pass"}, {"status": "fail"}]})
    save(tmp_path / "evaluation/4_1.json", {"tests": [{"status": "fail"}, {"status": "fail"}]})
    result = evaluation_observations(tmp_path, "4", {"failing": [1], "unstable": [0]})
    assert result[0] == [{"status": "pass"}, {"status": "fail"}]
    assert result[1] == [{"status": "fail"}, {"status": "fail"}]


def test_missing_failure_confirmation_is_an_error_not_a_stable_failure(tmp_path):
    save(tmp_path / "evaluation/4_0.json", {"tests": [{"status": "fail"}]})
    with pytest.raises(ValueError, match="Missing first-failure confirmation"):
        evaluation_observations(tmp_path, "4", {"retested": []})


def test_single_unconfirmed_failure_is_not_a_stable_value_mismatch():
    with pytest.raises(ValueError, match="Not a confirmed failure"):
        observation_kind([{"status": "fail"}])


@pytest.mark.parametrize('first,second,kind,label', [
    ({'status': 'fail'}, {'status': 'fail'}, 'wrong_value', 'SG'),
    ({'status': 'error', 'exception': 'MemoryError'}, {'status': 'error', 'exception': 'MemoryError'}, 'crash', 'NL'),
    ({'status': 'error', 'exception': 'RecursionError'}, {'status': 'error', 'exception': 'RecursionError'}, 'crash', 'NL'),
    ({'status': 'error', 'exception': 'IndexError'}, {'status': 'error', 'exception': 'TypeError'}, 'crash', 'NL'),
    ({'status': 'timeout'}, {'status': 'timeout'}, 'resource', 'QTG'),
    ({'status': 'error', 'exception': 'MemoryError'}, {'status': 'timeout'}, 'mixed', 'mixed'),
    ({'status': 'fail'}, {'status': 'error'}, 'mixed', 'mixed'),
])
def test_report_and_thesis_classify_the_same_saved_failure(tmp_path, first, second, kind, label):
    task = tmp_path / 'tasks/0'
    outcome = {'failing': [0], 'retested': [0]}
    save(task / 'result.json', {'task_id': 'Toy/0', 'arms': {'plain': {'detected_put_ids': ['0']}},
                              'arm_indices': {'plain': [0]}, 'outcomes': {'0': outcome}})
    save(task / 'oracle_valid.json', {'tests': [{'args': '(1,)', 'kwargs': '{}'}]})
    save(task / 'evaluation/0_0.json', {'tests': [first]})
    save(task / 'evaluation/0_retry_1.json', {'tests': [second]})
    before = {p: p.read_bytes() for p in tmp_path.rglob('*.json')}
    detected = classify_arm(tmp_path, 'plain')
    assert set(detected) == {('Toy/0', '0')}
    assert detected[('Toy/0', '0')]['kind'] == kind
    counts = kind_counts(detected)
    assert counts[kind] == counts['total'] == 1
    assert sum(counts[k] for k in ('wrong_value', 'crash', 'resource', 'mixed')) == 1
    thesis = counts_by_kind({('Toy/0', '0'): [(task, '0', outcome, {0})]}, {('Toy/0', '0')})
    assert thesis[label] == sum(thesis.values()) == 1
    assert before == {p: p.read_bytes() for p in tmp_path.rglob('*.json')}


def test_failure_priority_prefers_exception_over_timeout_and_mixed():
    from src.modular.detection_kinds import strongest_kind

    assert strongest_kind({'mixed', 'resource', 'crash'}) == 'crash'
    assert strongest_kind({'mixed', 'resource', 'crash', 'wrong_value'}) == 'wrong_value'


@pytest.mark.parametrize('observations', [[], [{'status': 'pass'}, {'status': 'error'}],
                                          [{'status': 'timeout'}, {'status': 'ok'}]])
def test_unconfirmed_observations_never_receive_a_failure_kind(observations):
    with pytest.raises(ValueError, match='Not a confirmed failure'):
        observation_kind(observations)
