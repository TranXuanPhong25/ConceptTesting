import pytest


def test_tool_membership_accepts_python_predicates():
    from final.src.modular.tool_sampling.membership import evaluate

    assert evaluate('isinstance(n, float) and n >= 0', {'n': 0.5})
    assert evaluate('n is None', {'n': None})
    assert evaluate("all(c in 'aeiouAEIOU' for c in s)", {'s': 'Ae'})
    assert evaluate("'y' in s and not s.endswith('y')", {'s': 'yab'})
    assert evaluate('len(s.split()) == 2', {'s': 'hello world'})
    assert evaluate('all(x < limit for x in xs)', {'xs': [1, 2], 'limit': 3})
    assert evaluate('any(x % 2 == 0 for x in xs)', {'xs': [1, 2]})
    assert evaluate('numeric_value(a) == numeric_value(b)', {'a': '2,3', 'b': 2.3})
    assert evaluate('distinct_count(xs) == 2', {'xs': [(1, 2), (1, 2), (3, 4)]})


@pytest.mark.parametrize('text', [
    "__import__('os').getcwd() == ''", "open('/etc/passwd').read() == ''",
    's.__class__ is str', "s.format_map({}) == ''", 'xs.append(1) is None',
    '(lambda: True)()', '(x := 1) == 1', 'getattr(s, "upper")() == s',
])
def test_membership_rejects_io_private_attributes_mutation_and_arbitrary_code(text):
    from final.src.modular.tool_sampling.membership import expression
    with pytest.raises(ValueError):
        expression(text, {'s', 'xs'})


def test_python_predicate_timeout_does_not_affect_next_request():
    from final.src.modular.tool_sampling.membership import evaluate

    with pytest.raises(ValueError, match='predicate_timeout'):
        evaluate('all(x >= 0 for x in range(10**12))', {})
    assert evaluate('s.isupper()', {'s': 'ABC'})


def test_non_boolean_result_is_rejected():
    from final.src.modular.tool_sampling.membership import evaluate

    with pytest.raises(ValueError, match='predicate_must_return_bool'):
        evaluate('len(s)', {'s': 'abc'})
    with pytest.raises(ValueError, match='predicate_must_return_bool'):
        evaluate('s.upper()', {'s': 'abc'})
