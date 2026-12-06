"""Unit tests for the CLI scripts under src.scripts (offline, 0 LLM calls)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.models.core_model import ModelResponse
from src.runtime.artifacts import digest, save
from src.scripts import (
    evaluate_saved,
    generate_puts,
    run_v2_cf,
    test_random_pipeline,
    union_results,
)
from src.scripts._formatting import collect_run_results, format_table, render_arm_union_tables


@pytest.mark.parametrize('table', ['all', 'cohorts', 'overall', 'overlap', 'tools', 'passk', 'phases'])
def test_readme_short_table_commands_delegate_without_running_workloads(tmp_path, monkeypatch, table):
    from src.scripts import readme

    monkeypatch.setattr(readme, 'DATA_ROOT', tmp_path / 'data')
    monkeypatch.setattr(readme, 'RUNS', tmp_path / 'runs')
    calls = []
    monkeypatch.setattr(readme.subprocess, 'run', lambda command, **kwargs: calls.append((command, kwargs)))
    assert readme.main([table]) == 0
    command, options = calls[0]
    assert command[2] == 'src.scripts.reproduce_thesis'
    assert command[command.index('--table') + 1] == table
    assert command[command.index('--data-root') + 1] == str(tmp_path / 'data')
    assert options == {'cwd': readme.ROOT, 'check': True}
    assert not (tmp_path / 'runs').exists()


def test_readme_replay_and_preparation_stay_separate_from_execution(tmp_path, monkeypatch):
    from src.scripts import readme

    source_map = tmp_path / 'sources.json'
    source_map.write_text(json.dumps({'suites': {'he_qwen_ct': {'runs': [
        {'directory': 'ct/vf3'}, {'directory': 'ct/control_flow'}]}}}))
    monkeypatch.setattr(readme, 'SOURCE_MAP', source_map)
    monkeypatch.setattr(readme, 'DEMO_OUTPUT', tmp_path / 'demo')
    monkeypatch.setattr(readme, 'DEEPSEEK_OUTPUT', tmp_path / 'deepseek')
    bundle = tmp_path / 'bundle.zip'
    bundle.touch()
    monkeypatch.setattr(readme, 'BUNDLE', bundle)
    calls = []
    monkeypatch.setattr(readme.subprocess, 'run', lambda command, **kwargs: calls.append(command))
    readme.main(['replay_ct'])
    assert len(calls) == 2 and all(command[command.index('--mode') + 1] == 'replay' for command in calls)
    calls.clear()
    for name, flag in [('prepare_rescore', '--prepare'), ('prepare_pipeline', '--prepare'),
                       ('prepare_deepseek', '--prepare-only')]:
        readme.main([name])
        assert flag in calls[-1]
    calls.clear()
    (tmp_path / 'deepseek').mkdir()
    (tmp_path / 'deepseek/plan.json').write_text('{}')
    bundle.unlink()
    readme.main(['evaluate_deepseek'])
    assert '--bundle' not in calls[0] and '--url' not in calls[0]
    assert '--prepare-only' not in calls[0]
    (tmp_path / 'demo').mkdir()
    with pytest.raises(SystemExit):
        readme.main(['run_demo'])
    assert len(calls) == 1


def test_readme_download_requires_a_configured_bundle_and_preserves_worker_exit_code(tmp_path, monkeypatch):
    import subprocess
    from src.scripts import readme

    monkeypatch.setattr(readme, 'ROOT', tmp_path)
    monkeypatch.setattr(readme, 'BUNDLE', tmp_path / 'bundle.zip')
    monkeypatch.setattr(readme, 'BUNDLE_URL', '')
    path = tmp_path / 'src/scripts/results_download.json'
    path.parent.mkdir(parents=True)
    path.write_text('{}')
    calls = []
    monkeypatch.setattr(readme.subprocess, 'run', lambda command, **kwargs: calls.append(command))
    with pytest.raises(SystemExit):
        readme.main(['download'])
    assert not calls
    (tmp_path / 'bundle.zip').touch()
    readme.main(['download'])
    assert calls[0][calls[0].index('--bundle') + 1] == str(tmp_path / 'bundle.zip')
    def failed(command, **kwargs):
        raise subprocess.CalledProcessError(7, command)
    monkeypatch.setattr(readme.subprocess, 'run', failed)
    assert readme.main(['passk']) == 7


@pytest.mark.parametrize('present', [None, 'config_snapshot.json', 'launch_plan.json'])
def test_full_pipeline_requires_preparation_before_execution(tmp_path, monkeypatch, capsys, present):
    from src.benchmarks import vf3_control_flow as pipeline

    output = tmp_path / 'pipeline'
    if present:
        save(output / present, {})
    monkeypatch.setattr(pipeline, 'enter_frozen_runtime', lambda *a: pytest.fail('launched runtime'))
    monkeypatch.setattr(pipeline, 'create_model', lambda *a, **k: pytest.fail('created model'))
    with pytest.raises(SystemExit) as error:
        pipeline.main([str(output)])
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert 'python -m src.scripts.readme prepare_pipeline' in message
    assert 'Run chưa được chuẩn bị' in message
    assert 'Traceback' not in message


@pytest.mark.parametrize('dataset,task_count', [('he-py', 164), ('mbpp-py', 378)])
def test_readme_put_generation_selects_full_dataset_and_protects_existing_cohort(
        tmp_path, monkeypatch, capsys, dataset, task_count):
    from src.scripts import readme

    monkeypatch.setattr(readme, 'PUT_GENERATION', {**readme.PUT_GENERATION, 'dataset': dataset})
    cohort = tmp_path / 'cohort.json'
    monkeypatch.setattr(readme, 'PUT_OUTPUT', cohort)
    monkeypatch.setattr(generate_puts, 'generate_puts', lambda *a, **k: pytest.fail('generated PUTs'))
    monkeypatch.setattr(generate_puts, 'run_base_tests', lambda *a, **k: pytest.fail('executed PUTs'))
    preview = readme.commands('preview_puts')[0]
    options = generate_puts.build_parser().parse_args(preview[3:])
    assert options.num_tasks == task_count and options.puts_per_task == 9
    assert options.datatype == dataset and options.mode == 'dry-run'
    assert options.output == cohort
    assert generate_puts.main(preview[3:]) == 0
    assert not cohort.exists()
    assert f'{task_count}' in capsys.readouterr().out
    fresh = generate_puts.build_parser().parse_args(readme.commands('generate_puts')[0][3:])
    assert fresh.mode == 'fresh' and fresh.num_tasks == task_count
    cohort.write_text('existing cohort')
    with pytest.raises(ValueError, match='PUT_OUTPUT'):
        readme.commands('generate_puts')
    assert cohort.read_text() == 'existing cohort'
    monkeypatch.setattr(readme, 'PIPELINE_COHORT', cohort)
    pipeline = readme.commands('prepare_pipeline')[0]
    assert pipeline[pipeline.index('--cohort') + 1] == str(cohort)
    monkeypatch.setattr(readme, 'PIPELINE_COHORT', None)
    monkeypatch.setattr(readme, 'PIPELINE', {**readme.PIPELINE, 'dataset': dataset})
    pipeline = readme.commands('prepare_pipeline')[0]
    filename = 'he_qwen.json' if dataset == 'he-py' else 'mbpp_qwen.json'
    assert pipeline[pipeline.index('--cohort') + 1] == str(readme.COHORTS / filename)


def test_readme_examples_only_use_known_short_commands():
    import re
    from src.scripts import readme

    text = (readme.ROOT / 'README.md').read_text()
    examples = re.findall(r'python3? -m src\.scripts\.readme (\w+)', text)
    assert examples and set(examples) <= set(readme.COMMANDS)
    assert not re.search(r'--[a-zA-Z]', text)


def test_parallel_runner_rejects_missing_mbpp_source_before_starting_humaneval(monkeypatch, capsys):
    from src.modular.control_flow import parallel_runner

    monkeypatch.setattr(parallel_runner, 'run_humaneval', lambda *args: pytest.fail('Work started before source validation'))
    with pytest.raises(SystemExit) as error:
        parallel_runner.main(['--dataset', 'both'])
    assert error.value.code == 2
    assert '--mbpp-candidates is required' in capsys.readouterr().err
    options = parallel_runner.parse_args(['--dataset', 'mbpp', '--mbpp-candidates', 'saved.jsonl', '--dry-run'])
    assert options.mbpp_candidates == Path('saved.jsonl')


def _write_result(run_dir: Path, task_number: int, task_id: str, base_pass: int, arms: dict) -> None:
    path = run_dir / f"tasks/{task_number}/result.json"
    save(
        path,
        {
            "task_id": task_id,
            "base_pass": base_pass,
            "arms": arms,
        },
    )


class _FakeModel:
    """Minimal fake model injected via monkeypatch in unit tests only."""

    model_id = "unit-test-fake-model"

    def tokens(self, messages) -> int:
        return max(1, len(json.dumps(messages)) // 4)

    def prepare_generation(self, messages, max_tokens):
        return {"messages": messages, "max_tokens": max_tokens}

    def generate_prepared(self, prepared, *, temperature, seed, response_format=None):
        return self.generate(prepared["messages"], temperature=temperature, max_tokens=prepared["max_tokens"], seed=seed)

    def generate(self, messages, **kwargs) -> ModelResponse:
        text = json.dumps(messages)
        if "Implement this specification" in text:
            payload = {
                "programs": [
                    {
                        "approach": "buggy_false",
                        "code": (
                            "from typing import List\n"
                            "def has_close_elements(numbers: List[float], threshold: float) -> bool:\n"
                            "    return False\n"
                        ),
                    }
                ]
            }
        else:
            payload = {
                "inputs": [
                    {"args": "([1.0, 2.0, 3.9, 4.0, 5.0, 2.2], 0.3)", "kwargs": "{}", "guidance_id": None},
                    {"args": "([1.0, 2.0, 3.0], 0.5)", "kwargs": "{}", "guidance_id": None},
                ]
            }
        return ModelResponse(
            text=json.dumps(payload),
            usage={"prompt_tokens": 50, "completion_tokens": 40, "total_tokens": 90},
            finish_reason="stop",
        )


def test_format_table_and_union_across_runs(tmp_path):
    run_a = tmp_path / "run_a"
    run_b = tmp_path / "run_b"

    _write_result(
        run_a,
        0,
        "HumanEval/0",
        3,
        {
            "ep_bva_v2": {"valid_inputs": 5, "detected": 1, "detected_put_ids": ["0"]},
            "decision_table_v2": {"valid_inputs": 4, "detected": 2, "detected_put_ids": ["0", "1"]},
        },
    )
    _write_result(
        run_b,
        0,
        "HumanEval/0",
        3,
        {
            "control_flow": {"valid_inputs": 6, "detected": 2, "detected_put_ids": ["1", "2"]},
        },
    )

    stats = collect_run_results([run_a, run_b])
    assert stats["eligible_tasks"] == 1
    assert stats["eligible_puts"] == 3
    assert stats["union"]["detected"] == 3
    assert stats["arms"]["ep_bva_v2"]["unique_only"] == 0
    assert stats["arms"]["decision_table_v2"]["unique_only"] == 0
    assert stats["arms"]["control_flow"]["unique_only"] == 1

    table = render_arm_union_tables(stats, show_per_task=True, show_gain=True)
    assert "UNION" in table
    assert "3/3" in table
    assert "HumanEval/0" in table
    assert format_table(["A", "B"], [["1", "2"]]).startswith("+")


def test_union_results_cli(tmp_path, capsys):
    run_dir = tmp_path / "run"
    _write_result(
        run_dir,
        7,
        "HumanEval/7",
        2,
        {
            "ep_bva_v2": {"valid_inputs": 3, "detected": 1, "detected_put_ids": ["0"]},
            "control_flow": {"valid_inputs": 2, "detected": 1, "detected_put_ids": ["1"]},
        },
    )
    export_path = tmp_path / "union.json"
    code = union_results.main(["--sources", str(run_dir), "--per-task", "--export-json", str(export_path)])
    assert code == 0
    out = capsys.readouterr().out
    assert "UNION" in out
    assert "2/2" in out
    exported = json.loads(export_path.read_text())
    assert exported["union"]["detected"] == 2


def test_run_v2_cf_replay_cli(tmp_path, capsys):
    run_dir = tmp_path / "v2_cf"
    _write_result(
        run_dir,
        0,
        "HumanEval/0",
        2,
        {
            "ep_bva_v2": {"valid_inputs": 4, "detected": 1, "detected_put_ids": ["0"]},
            "decision_table_v2": {"valid_inputs": 4, "detected": 1, "detected_put_ids": ["0"]},
            "control_flow": {"valid_inputs": 3, "detected": 1, "detected_put_ids": ["1"]},
        },
    )
    code = run_v2_cf.main(["--replay", "--artifacts", str(run_dir), "--per-task"])
    assert code == 0
    out = capsys.readouterr().out
    assert "ep_bva_v2" in out
    assert "control_flow" in out
    assert "UNION" in out
    assert "2/2" in out


def test_generate_puts_dry_run_cli(capsys):
    code = generate_puts.main(
        ["--datatype", "mbpp-py", "--mode", "dry-run", "--puts-per-task", "5", "--num-tasks", "2"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "PUT Generation Dry-Run" in out
    assert "mbpp-py" in out
    assert "MBPP/" in out


def test_random_pipeline_and_evaluate_saved_end_to_end(tmp_path, monkeypatch, capsys):
    import src.models as models_pkg

    monkeypatch.setattr(models_pkg, "create_model", lambda **kwargs: _FakeModel())

    # Build a tiny 2-PUT cohort for HumanEval/0 so test_random_pipeline runs the real pipeline end-to-end.
    cohort_path = tmp_path / "cohort.json"
    records = [
        {
            "task_id": "HumanEval/0",
            "generated": 2,
            "base_pass": 2,
            "base_input_keys": [],
            "programs": [
                {
                    "id": 0,
                    "approach": "buggy_false",
                    "code": (
                        "from typing import List\n"
                        "def has_close_elements(numbers: List[float], threshold: float) -> bool:\n"
                        "    return False\n"
                    ),
                    "base": {"status": "pass", "calls": [], "coverage": {"lines": [1, 2, 3], "arcs": []}},
                },
                {
                    "id": 1,
                    "approach": "correct_sort",
                    "code": (
                        "from typing import List\n"
                        "def has_close_elements(numbers: List[float], threshold: float) -> bool:\n"
                        "    s = sorted(numbers)\n"
                        "    return any(s[i+1] - s[i] < threshold for i in range(len(s) - 1))\n"
                    ),
                    "base": {"status": "pass", "calls": [], "coverage": {"lines": [1, 2, 3, 4], "arcs": []}},
                },
            ],
        }
    ]
    save(cohort_path, {"tasks": records, "cohort_sha256": digest(records), "dataset_sha256": "unit-test"})

    run_dir = tmp_path / "random_run"
    code = test_random_pipeline.main(
        [
            "--dataset", "he-py",
            "--cohort", str(cohort_path),
            "--arms", "plain",
            "--seed", "42",
            "--output", str(run_dir),
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Stage 0: Random Task & Pipeline Configuration" in out
    assert "Stage 1: PUT Cohort & Base Tests" in out
    assert "Stage [input_generation]" in out
    assert "Stage [reference_oracle]" in out
    assert "Stage [put_evaluation]" in out
    assert "DETECTED" in out
    assert "UNION" in out
    assert (run_dir / "modular_summary.json").exists()

    # Verify pure evaluation script on the saved inputs from that run.
    eval_dir = tmp_path / "eval_only"
    eval_code = evaluate_saved.main(
        [
            "--source", str(run_dir),
            "--cohort", str(cohort_path),
            "--output", str(eval_dir),
            "--dataset", "he-py",
            "--target-programs", "2",

            "--per-task",
        ]
    )
    assert eval_code == 0
    eval_out = capsys.readouterr().out
    assert "Pure Evaluation Summary" in eval_out
    assert "0 LLM calls" in eval_out
    assert "1/2" in eval_out
