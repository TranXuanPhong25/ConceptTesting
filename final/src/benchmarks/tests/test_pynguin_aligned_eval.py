import ast
import json
from pathlib import Path

from final.src.benchmarks.pynguin_aligned_eval import capture_reader


def test_capture_normalization_reuses_original_function_without_importing_generation(tmp_path):
    original = Path('/home/phong/dev/ConceptTester/final/out/humaneval_pynguin_lldynamosa_openrouter.r5Tinf/replay.py')
    (tmp_path / 'replay.py').write_text("raise AssertionError('Generation module must not be imported')\n" + original.read_text())
    task = {'task_id': 'HumanEval/0', 'entry_point': 'f', 'prompt': 'def f(x):\n    pass\n'}
    programs = []
    for identifier, parameter in [('0', 'a'), ('1', 'other')]:
        program = {'id': identifier, 'code': f'def f({parameter}):\n    return {parameter}\n'}
        programs.append(program)
        receipt = {'generation': 'generated', 'pytest': 'pass', 'pytest_detail': {},
                   'cases': 1, 'files': ['test.py'], 'base': 'pass', 'calls': [
                       {'args': '()', 'kwargs': repr({parameter: 3}), 'node': 'test_0'}]}
        if identifier == '1':
            receipt['calls'].append({'args': '(3,)', 'kwargs': '[]'})
        path = tmp_path / 'tasks/0' / identifier / 'pynguin/receipt.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(receipt))
    gather = capture_reader(tmp_path, {'HumanEval/0': {}})
    candidates, stats = gather({'task_id': task['task_id'], 'programs': programs}, task)
    assert len(candidates) == 1
    assert candidates[0]['args'] == '(3,)'
    assert len(candidates[0]['sources']) == 2
    assert stats['pynguin']['captured_calls'] == 3
    assert stats['pynguin']['capture_type_or_signature_rejected'] == 1


def test_rescore_worker_contains_no_model_or_tool_generation_calls():
    source = Path(__file__).resolve().parents[1] / 'pynguin_aligned_eval.py'
    tree = ast.parse(source.read_text())
    calls = [node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
    assert 'create_model' not in calls
    assert 'run_reference_oracle' in calls and 'evaluate_puts' in calls
