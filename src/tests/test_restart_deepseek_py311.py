from pathlib import Path

import pytest

from src.scripts.restart_deepseek_py311 import OUTPUTS, evaluator_output, restart_script


def test_restart_uses_new_outputs_and_python_without_finalizing_old_cache():
    commands = '\n'.join(f'python3 -m src.scripts.evaluate_deepseek_from_drive --output src/results/{name} --workers 1 --finalize-saved'
                         for name in OUTPUTS)
    script = restart_script(commands, Path('/repo/.venv311/bin/python'))
    assert script.count('"/repo/.venv311/bin/python" -m') == 5
    assert '--finalize-saved' not in script
    assert all(f'--output src/results/{name}-py311 ' in script for name in OUTPUTS)
    with pytest.raises(ValueError, match='five evaluator commands'):
        restart_script(commands.splitlines()[0], Path('/repo/.venv311/bin/python'))


def test_process_matching_resolves_each_process_cwd_and_ignores_other_modules():
    args = ['python3', '-m', 'src.scripts.evaluate_deepseek_from_drive', '--output', 'src/results/job']
    assert evaluator_output(args, Path('/first/repo')) == Path('/first/repo/src/results/job')
    assert evaluator_output(args, Path('/other/repo')) == Path('/other/repo/src/results/job')
    assert evaluator_output(['python', '-P', '-B', '-m', 'src.scripts.cross_evaluate_saved',
                             '/repo/src/results/job/evaluation'], Path('/repo/runtime')) == Path('/repo/src/results/job/evaluation')
    assert evaluator_output(['python', '-m', 'src.scripts.run_matched_plain', '--output', 'src/results/job'],
                            Path('/repo')) is None


def test_keep_full_glm_does_not_launch_it_again_or_wait_for_missing_pid():
    source = '\n'.join(f'python3 -m src.scripts.evaluate_deepseek_from_drive --output src/results/{name} --workers 1\np{i}=$!'
                       for i, name in enumerate(OUTPUTS, 1))
    source += '\nfor item in \'full-glm:\'"$p1" \'full-qwen:\'"$p2"; do :; done\n'
    result = restart_script(source, Path('/repo/.venv311-parallel/bin/python'), keep_full_glm=True)
    assert result.count('-m src.scripts.evaluate_deepseek_from_drive') == 4
    assert '--output src/results/deepseek-mbpp-contract-full-glm' not in result
    assert '$p1' not in result
