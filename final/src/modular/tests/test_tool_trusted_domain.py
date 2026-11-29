"""Dependent Hypothesis constructors and deferred oracle contract regressions."""
import pytest

from final.src.modular.common.predicates import evaluate


def test_safe_domain_helpers_preserve_numeric_repr_and_enforce_limits():
    assert evaluate('is_numeric(a) and numeric_value(a) == numeric_value(b)', {'a': '2,3', 'b': 2.3})
    assert not evaluate('is_numeric(a)', {'a': 'abc'})
    assert not evaluate('is_numeric(a)', {'a': True})
    assert evaluate('chars_in(a, "01") and all_in_range(xs, -1000, 1000)', {'a': '010', 'xs': [-1000, 1000]})
    with pytest.raises(ValueError):
        evaluate('chars_in(a, "01")', {'a': '0' * 1001})
    with pytest.raises(ValueError):
        evaluate('all_in_range(xs, 0, 1)', {'xs': [0] * 1001})
    with pytest.raises(ValueError):
        evaluate('a.replace("a", "b") == "b"', {'a': 'a'})


def test_len_dependent_bound_uses_only_previously_generated_parameter():
    from final.src.modular.tool_sampling.constructors import bound_value
    assert bound_value('len(arr)', {'arr': [1, 2, 3]}) == 3
    assert bound_value('len(a) - 1', {'a': '010'}) == 2
    with pytest.raises(ValueError):
        bound_value('arr.pop()', {'arr': [1, 2]})
    with pytest.raises(ValueError):
        bound_value('sum(arr)', {'arr': [1, 2]})


def test_string_constructor_supports_joint_equal_length_without_arbitrary_cap():
    from hypothesis import given, settings, Phase
    from final.src.modular.tool_sampling.constructors import strategy
    spec = {'kind': 'str', 'min_size': 'len(a)', 'max_size': 'len(a)', 'alphabet': '01'}

    @settings(max_examples=4, phases=(Phase.generate,), database=None)
    @given(strategy(spec, {'a': '010'}))
    def check(value):
        assert len(value) == 3 and set(value) <= {'0', '1'}
    check()


def test_hypothesis_sampler_and_ledger_defer_contract_to_reference_oracle(tmp_path):
    from final.src.modular.artifacts import ArtifactStore
    from final.src.modular.call_builder import CallBuilder
    from final.src.modular.context import PipelineSettings, TaskContext
    from final.src.modular.reference_oracle import run_reference_oracle
    from final.src.modular.references import TaskReferencePrograms
    from final.src.modular.tool_sampling.constructors import sample_hypothesis
    from final.src.modular.tool_sampling.ledger import CandidateLedger

    task = {'task_id': 'HumanEval/7', 'entry_point': 'f', 'prompt': 'def f(a, b=0):\n    pass\n',
            'canonical_solution': '    return str(a)\n'}
    metadata = {'contract': '\n    allow = lambda x: isinstance(x, str) or x >= 0\n    assert allow(a)\n',
                'input_types': {'b': 'int'}, 'atol': 0}
    builder = CallBuilder.for_source(task['prompt'], task['entry_point'])
    ledger = CandidateLedger(task['task_id'], 'obligation', builder, {
        'strategies': {
            'a': {'kind': 'sampled', 'values': [-1, 'ok']},
            'b': {'kind': 'sampled', 'values': [0]},
        },
        'targets': [],
    })
    receipt = sample_hypothesis(ledger, draws=8, seed=17, seconds=2)
    assert receipt['status'] == 'complete' and receipt['draws'] > 0
    assert all(row['domain'] == 'pending' for row in ledger.pool())

    context = TaskContext(task, metadata, ArtifactStore(tmp_path), PipelineSettings())
    context.cohort_task = {'programs': [], 'base_input_keys': []}
    context.inputs = {'arms': {'obligation': {'inputs': [
        {'args': '(-1, 0)', 'kwargs': '{}'},
        {'args': "('ok', 0)", 'kwargs': '{}'},
        {'args': "('ok', 'wrong type')", 'kwargs': '{}'},
    ]}}}
    oracle = run_reference_oracle(context, reference_programs=TaskReferencePrograms())
    assert [row['args'] for row in oracle['tests']] == ["('ok', 0)"]
    assert sorted(row['reason'] for row in oracle['rejected']) == ['domain_or_reference_rejects', 'input_type_rejects']
    assert [row['outcomes'][0]['status'] for row in oracle['rejected'] if 'outcomes' in row] == ['invalid_domain']
