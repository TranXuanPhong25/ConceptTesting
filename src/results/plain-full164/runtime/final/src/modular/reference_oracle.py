"""Admit generated inputs and compute expected outputs with a reference oracle."""
from __future__ import annotations

from final.src.runtime.execution import execute_isolated_inputs as execute
from final.src.runtime.contracts import bound_call_key
from .cohort import base_call_keys
from .input_contract import validate_input_literal
from .references import HumanEvalPlusReferencePrograms


def run_reference_oracle(context, *, reference_programs=None) -> dict | None:
    """Validate input types/domain and compute expected outputs using pinned references."""
    if context.inputs is None:
        raise RuntimeError("Reference execution requires generated or saved inputs")
    if context.inputs.get("skip"):
        return None
    valid_path = context.task_directory + "/oracle_valid.json"
    if context.artifacts.exists(valid_path):
        context.oracle = context.artifacts.read(valid_path)
        return context.oracle

    reference_programs = reference_programs or HumanEvalPlusReferencePrograms()
    reference = reference_programs.for_task(context.task, context.metadata)
    raw_inputs = []
    builder = context.typed_call_builder()
    type_rejections = {}
    input_keys = {}
    original_arm_indices = {}
    for arm_name, arm_record in context.inputs["arms"].items():
        original_arm_indices[arm_name] = []
        for input_record in arm_record["inputs"]:
            original_arm_indices[arm_name].append(len(raw_inputs))
            try:
                validate_input_literal(input_record)
                input_keys[len(raw_inputs)] = bound_call_key(builder.validate_call(input_record))
            except (ValueError, TypeError, KeyError, SyntaxError, RecursionError) as error:
                type_rejections[len(raw_inputs)] = str(error)
            raw_inputs.append(input_record)
    admitted_indices = [index for index in range(len(raw_inputs)) if index not in type_rejections]
    job = {
        "mode": "oracle",
        "context": reference["context"],
        "source": reference["source"],
        "entry": reference["entry"],
        "contract": reference["contract"],
        "tests": [raw_inputs[index] for index in admitted_indices],
        "timeout": context.settings.timeout_seconds,
        "seed": context.settings.reference_seed + context.task_number,
    }
    observations = []
    if admitted_indices:
        outcome = context.artifacts.load_or_compute(
            context.task_directory + "/oracle_0.json",
            lambda: execute(job),
        )
        observations = outcome["tests"]
    if len(observations) != len(admitted_indices):
        raise ValueError("Reference result count does not match admitted inputs")
    reference_results = dict(zip(admitted_indices, observations))
    valid_tests = []
    rejected_inputs = []
    raw_to_valid_index = {}
    valid_index_by_input_key = {}
    base_input_keys = base_call_keys(context.cohort_task, builder.signature)
    for raw_index, input_record in enumerate(raw_inputs):
        if raw_index in type_rejections:
            rejected_inputs.append({
                "index": raw_index,
                "reason": "input_type_rejects",
                "detail": type_rejections[raw_index],
            })
            continue
        observation = reference_results[raw_index]
        # VALIDATION START: domain/reference acceptance and base duplicates.
        if observation["status"] != "ok":
            reason = (
                "reference_output_limit" if observation.get("reason") == "reference_output_limit"
                else "domain_or_reference_rejects"
            )
            rejected_inputs.append({
                "index": raw_index,
                "reason": reason,
                "outcomes": [observation],
            })
            continue
        input_key = observation["input_key"]
        if input_key in base_input_keys or input_keys[raw_index] in base_input_keys:
            rejected_inputs.append({"index": raw_index, "reason": "base_duplicate"})
            continue
        # VALIDATION END: domain/reference acceptance and base duplicates.
        call_key = input_keys[raw_index]
        if call_key not in valid_index_by_input_key:
            valid_index_by_input_key[call_key] = len(valid_tests)
            valid_tests.append({
                "args": input_record["args"],
                "kwargs": input_record["kwargs"],
                "expected": observation["expected"],
                "input_key": call_key,
            })
        raw_to_valid_index[raw_index] = valid_index_by_input_key[call_key]
    arm_indices = {}
    for arm_name, raw_indices in original_arm_indices.items():
        unique_indices = []
        for raw_index in raw_indices:
            if raw_index in raw_to_valid_index:
                valid_index = raw_to_valid_index[raw_index]
                if valid_index not in unique_indices:
                    unique_indices.append(valid_index)
        arm_indices[arm_name] = unique_indices
    context.oracle = {"tests": valid_tests, "rejected": rejected_inputs, "arm_indices": arm_indices}
    # Arm-local survivor indices preserve catalogue labels through reference
    # rejection and global deduplication, including differently encoded calls.
    catalogue_survivors = {}
    for arm_name, raw_indices in original_arm_indices.items():
        if "catalogue_status" in context.inputs["arms"][arm_name]:
            catalogue_survivors[arm_name] = [
                index for index, raw_index in enumerate(raw_indices) if raw_index in raw_to_valid_index
            ]
    if catalogue_survivors:
        context.oracle["catalogue_valid_input_indices"] = catalogue_survivors
    context.artifacts.write(valid_path, context.oracle)
    return context.oracle
