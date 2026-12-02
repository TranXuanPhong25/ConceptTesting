"""Inspect a saved task's catalogue, generation requests and PUT receipts."""

import argparse
from importlib import import_module
import json
from pathlib import Path
import sys


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def saved_calls(directory, arm):
    names = [arm, f"{arm}_initial", f"{arm}_feedback", f"{arm}_reflection"]
    round_prefix = f"{arm}_round_"
    names.extend(sorted(path.name for path in directory.glob(f"{round_prefix}*")
                        if path.name.removeprefix(round_prefix).isdigit()))
    calls = []
    for name in names:
        request = directory / name / "request.json"
        if not request.is_file():
            continue
        response = request.with_name("response.json")
        messages = read(request)["messages"]
        call = {"request": str(request), "response": str(response) if response.is_file() else None,
                "roles": [message["role"] for message in messages]}
        if calls:
            last_message = dict(messages[-1])
            try:
                last_message["content"] = json.loads(last_message["content"])
            except (json.JSONDecodeError, TypeError):
                pass
            call["last_message"] = last_message
        calls.append(call)
    return calls


def inspect(directory, arm, inputs, oracle, result):
    batch = inputs["arms"][arm]
    result_arm = result["arms"][arm]
    measurement = directory / "catalogue_measurements.json"
    arm_indices = set(result["arm_indices"][arm])
    witnesses = {}
    for put_id in result_arm["detected_put_ids"]:
        outcome = result["outcomes"][put_id]
        witnesses[put_id] = {
            "confirming_inputs": {index: oracle["tests"][index]
                                  for index in sorted(arm_indices.intersection(outcome["failing"]))},
            "outcome": outcome,
            "receipts": [str(path) for path in sorted((directory / "evaluation").glob(f"{put_id}_*.json"))
                         if not path.stem.endswith("_cache")],
        }
    return {
        "task_id": inputs["task_id"],
        "arm": arm,
        "calls": saved_calls(directory / "calls", arm),
        "generation": batch,
        "oracle": {"catalogue_valid_input_indices": oracle.get("catalogue_valid_input_indices", {}).get(arm),
                   "arm_indices": sorted(arm_indices), "artifact": str(directory / "oracle_valid.json")},
        "saved_catalogue_measurement": read(measurement).get(arm) if measurement.is_file() else None,
        "put_evaluation": {**result_arm, "base_pass": result["base_pass"], "witnesses": witnesses,
                           "artifact": str(directory / "result.json")},
    }


def measure(runtime, task_id, arm, batch, indices, budget):
    # Load the checker and task signature from the same frozen runtime.
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(runtime))
    current_layout = (runtime / "src/__init__.py").is_file()
    package = "src" if current_layout else "final.src"
    modular = runtime / ("src/modular" if current_layout else "final/src/modular")
    if (modular / "black_box/catalogue.py").is_file():
        module = "modular.black_box.catalogue"
    elif (modular / "catalogue.py").is_file():
        module = "modular.catalogue"
    else:
        raise ValueError(f"Catalogue checker missing from {runtime}")

    measure_catalogue = import_module(f"{package}.{module}").measure_catalogue
    data = runtime / ("src/data" if current_layout else "final/data")
    with (data / "humaneval.jsonl").open(encoding="utf-8") as tasks:
        task = next((row for row in map(json.loads, tasks) if row["task_id"] == task_id), None)
    if task is None:
        raise ValueError(f"Task {task_id} absent from the runtime's HumanEval data")
    return measure_catalogue(batch, task, indices, arm_name=arm, input_budget=budget)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_directory", type=Path, help="Saved tasks/<n> directory")
    parser.add_argument("arm")
    parser.add_argument("--measure", metavar="RUNTIME", type=Path,
                        help="Also compute membership using this frozen HumanEval runtime")
    parser.add_argument("--input-budget", type=int, help="Effective catalogue input budget for --measure")
    args = parser.parse_args()
    if args.measure is not None and (args.input_budget is None or args.input_budget < 1):
        parser.error("--measure requires a positive --input-budget")

    directory = args.task_directory.resolve()
    try:
        inputs = read(directory / "inputs.json")
        oracle = read(directory / "oracle_valid.json")
        result = read(directory / "result.json")
        report = inspect(directory, args.arm, inputs, oracle, result)
        if args.measure is not None:
            runtime = args.measure.resolve()
            indices = report["oracle"]["catalogue_valid_input_indices"]
            if indices is None:
                raise ValueError("No saved catalogue survivor indices for this arm")
            report["recomputed_catalogue_measurement"] = measure(
                runtime, inputs["task_id"], args.arm, report["generation"], indices, args.input_budget)
    except (OSError, ValueError, TypeError, KeyError, ImportError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
