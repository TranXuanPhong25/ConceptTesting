"""New methods plug into the orchestration/reference contract without concept stages."""
from types import SimpleNamespace

import pytest

from final.src.modular.plain import PlainArm
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.context import PipelineSettings
from final.src.modular.generators import InputGenerator, MethodInputGenerator
from final.src.modular.input_preparation import prepare_task_packet
from final.src.modular.pipeline import BenchmarkPipeline
from final.src.modular.references import TaskReferencePrograms
from final.src.modular.tests.helpers import TASK, META, write_cohort, PlainFixtureModel, FixtureCalls, make_context


class SavedInputsGenerator(InputGenerator):
    def __init__(self, argument="([5, 6],)"):
        self.argument = argument
        self.invocations = 0

    def configuration(self):
        return {"argument": self.argument}

    def generate(self, context):
        self.invocations += 1
        return {"task_id": context.task["task_id"], "arms": {"new_method": {
            "inputs": [{"args": self.argument, "kwargs": "{}"}]}}}


class CustomInputMethod:
    """An ordinary object can produce inputs without inheriting InputGenerationMethod."""
    name = "another_method"

    def configuration(self):
        return {}

    def run(self, context):
        return {"inputs": [{"args": "([8, 9],)", "kwargs": "{}"}], "status": "generated"}




def test_plain_prompt_overflow_keeps_all_visible_puts(tmp_path):
    calls = SimpleNamespace(token_count=lambda messages: messages[-1]["content"].count('"code":') * 5000)
    context = make_context(tmp_path, calls)

    packet = prepare_task_packet(context, (PlainArm(),))

    assert packet["skip"] == "prompt_too_large"
    assert packet["reason"] == "full_prompt_exceeds_context"
    assert set(packet["visible_put_ids"]) == {0, 1}
    assert packet["required_prompt_tokens"] == 10000


def test_oversized_vf3_does_not_block_plain_or_remove_puts(tmp_path, monkeypatch):
    from final.src.modular.black_box import EpBvaArm
    from final.src.modular.spec_obligation import RepairedControlFlowObligationArm

    calls = SimpleNamespace(token_count=lambda messages: 10000 if 'VF3 HYBRID' in messages[-1]['content'] else 1)
    context = make_context(tmp_path, calls)
    plain = PlainArm()
    obligation = RepairedControlFlowObligationArm()
    generator = MethodInputGenerator((plain, EpBvaArm(), obligation))
    monkeypatch.setattr(plain, 'run', lambda ctx: {'inputs': []})

    def run_obligation(ctx):
        assert set(ctx.packet['visible_put_ids']) == {0, 1}
        return {'inputs': []}

    monkeypatch.setattr(obligation, 'run', run_obligation)
    generator.prepare_context(context)
    batches = generator.generate(context)['arms']
    assert batches['ep_bva_vf3_hybrid']['status'] == 'prompt_too_large'
    assert set(batches) == {plain.name, 'ep_bva_vf3_hybrid', obligation.name}


def test_default_shell_has_no_concept_or_witness_stages(tmp_path, monkeypatch):
    path = write_cohort(tmp_path / "cohort.json")
    artifacts = ArtifactStore(tmp_path / "run")
    model = PlainFixtureModel()
    calls = FixtureCalls(model, artifacts.directory)
    pipeline = BenchmarkPipeline(path, artifacts, calls=calls, reference_programs=TaskReferencePrograms())
    result = pipeline.run([TASK], {TASK["task_id"]: META})
    assert set(result["arms"]) == {"plain"}
    assert result["tested_base_pass"] == 1
    assert len(model.requests) == 1
    assert "guidance_id" not in model.requests[0][-1]["content"]
    saved_inputs = artifacts.read("tasks/7/inputs.json")["arms"]["plain"]["inputs"]
    assert saved_inputs == [{"args": "([7, 8],)", "kwargs": "{}"}]
    assert [e["stage"] for e in pipeline.stage_events if e["state"] == "complete"] == [
        "input_context", "input_generation", "reference_oracle", "put_evaluation"
    ]
    assert "analysis" not in artifacts.read("tasks/7/packet.json")
    assert "witnesses" not in artifacts.read("tasks/7/packet.json")


def test_injected_generator_needs_no_arm_packet_model_or_concepts(tmp_path, monkeypatch):
    path = write_cohort(tmp_path / "cohort.json")
    artifacts = ArtifactStore(tmp_path / "run")
    generator = SavedInputsGenerator()
    pipeline = BenchmarkPipeline(path, artifacts, input_generator=generator,
                                 settings=PipelineSettings(), reference_programs=TaskReferencePrograms())
    summary = pipeline.run([TASK], {TASK["task_id"]: META})
    assert summary["arms"]["new_method"]["detected"] == 1
    assert "input_context" not in [e["stage"] for e in pipeline.stage_events]
    assert not artifacts.exists("tasks/7/packet.json")
    assert generator.invocations == 1
    assert pipeline.run([TASK], {TASK["task_id"]: META}) == summary
    assert generator.invocations == 1
    replay = BenchmarkPipeline(path, ArtifactStore(artifacts.directory, read_only=True),
                               input_generator=SavedInputsGenerator(), settings=PipelineSettings(), reference_programs=TaskReferencePrograms())
    assert replay.run([TASK], {TASK["task_id"]: META}) == summary
    assert replay.input_generator.invocations == 0


def test_any_input_producing_stage_can_use_method_adapter(tmp_path, monkeypatch):
    path = write_cohort(tmp_path / "cohort.json")
    generator = MethodInputGenerator([CustomInputMethod()], prepare_packet=False)
    artifacts = ArtifactStore(tmp_path / "run")
    pipeline = BenchmarkPipeline(path, artifacts, input_generator=generator,
                                 settings=PipelineSettings(), reference_programs=TaskReferencePrograms())
    summary = pipeline.run([TASK], {TASK["task_id"]: META})
    assert summary["arms"]["another_method"]["valid_inputs"] == 1
    assert summary["arms"]["another_method"]["detected"] == 1
    assert not artifacts.exists("tasks/7/packet.json")
    assert "input_context" not in [e["stage"] for e in pipeline.stage_events]


@pytest.mark.parametrize("arguments", ["(__import__('os').getcwd(),)", "1", "{}"])
def test_invalid_calls_are_saved_and_rejected_without_execution(tmp_path, monkeypatch, arguments):
    path = write_cohort(tmp_path / "cohort.json")
    artifacts = ArtifactStore(tmp_path / "run")
    monkeypatch.setattr("final.src.modular.reference_oracle.execute", lambda job: pytest.fail("Reference ran"))
    generator = SavedInputsGenerator(arguments)
    pipeline = BenchmarkPipeline(path, artifacts, input_generator=generator,
                                 settings=PipelineSettings(), reference_programs=TaskReferencePrograms())
    summary = pipeline.run([TASK], {TASK["task_id"]: META})
    assert summary["arms"]["new_method"]["valid_inputs"] == 0
    assert summary["tested_base_pass"] == summary["arms"]["new_method"]["tested_base_pass"] == 0
    assert summary["evaluated_base_pass"] == 1
    assert summary["diagnostics"]["oracle_rejections"]["input_type_rejects"] == 1
    assert not artifacts.exists("generation_frozen.json")
    assert artifacts.read("tasks/7/inputs.json")["arms"]["new_method"]["inputs"][0]["args"] == arguments


def test_saved_inputs_are_loaded_despite_generator_configuration_changes(tmp_path, monkeypatch):
    path = write_cohort(tmp_path / "cohort.json")
    artifacts = ArtifactStore(tmp_path / "run")
    BenchmarkPipeline(path, artifacts, input_generator=SavedInputsGenerator(),
                      settings=PipelineSettings(), reference_programs=TaskReferencePrograms()).run([TASK], {TASK["task_id"]: META})
    write = artifacts.write

    def reject_input_rewrite(relative_path, data):
        if relative_path == "tasks/7/inputs.json":
            pytest.fail("Rewrote the saved inputs checkpoint")
        return write(relative_path, data)

    monkeypatch.setattr(artifacts, "write", reject_input_rewrite)
    changed = SavedInputsGenerator("([10, 11],)")
    BenchmarkPipeline(path, artifacts, input_generator=changed,
                      settings=PipelineSettings(), reference_programs=TaskReferencePrograms()).run([TASK], {TASK["task_id"]: META})
    assert changed.invocations == 0


def test_all_injected_inputs_freeze_before_reference_across_tasks(tmp_path):
    tasks = [TASK, {**TASK, "task_id": "HumanEval/8"}]
    path = write_cohort(tmp_path / "cohort.json", tasks)
    pipeline = BenchmarkPipeline(path, ArtifactStore(tmp_path / "run"), input_generator=SavedInputsGenerator(),
                                 settings=PipelineSettings(), reference_programs=TaskReferencePrograms())
    pipeline.run(tasks, {task["task_id"]: META for task in tasks})
    generated_positions = [index for index, event in enumerate(pipeline.stage_events)
                           if event["stage"] == "input_generation" and event["state"] == "complete"]
    oracle_positions = [index for index, event in enumerate(pipeline.stage_events)
                        if event["stage"] == "reference_oracle" and event["state"] == "started"]
    assert max(generated_positions) < min(oracle_positions)
