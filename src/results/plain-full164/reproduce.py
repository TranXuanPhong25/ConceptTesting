"""Recompute Plain and the thesis comparisons from saved observations."""

from collections import Counter
from math import comb
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parent
RUN = ROOT / "run"
sys.path.insert(0, str(ROOT / "runtime"))

from final.src.audits.detection_kinds import classify_arm, kind_counts
from final.src.modular.artifacts import ArtifactStore
from final.src.modular.cohort import call_usage
from final.src.modular.reporting import Reporter

KINDS = ("wrong_value", "exception", "timeout")


def read(path):
    return json.loads(path.read_text())


def merge(left, right):
    return {
        key: min((table[key] for table in (left, right) if key in table), key=KINDS.index)
        for key in left.keys() | right.keys()
    }


def describe(detections):
    counts = Counter(detections.values())
    return {**{kind: counts[kind] for kind in KINDS}, "total": len(detections)}


def compare(left, right):
    return {
        "shared": len(left.keys() & right.keys()),
        "concepttesting_only": describe({key: left[key] for key in left.keys() - right.keys()}),
        "plain_only": describe({key: right[key] for key in right.keys() - left.keys()}),
    }


def pass_scores(detections, base):
    dropped = Counter(task for task, _ in detections)
    remaining = [passed - dropped[task] for task, passed in base.items()]
    assert all(0 <= count <= 10 for count in remaining)
    return {
        "remaining_puts": sum(remaining),
        "pass_at_k_percent": {
            k: 100 * sum(1 - comb(10 - count, k) / comb(10, k) for count in remaining) / len(remaining)
            for k in (1, 5, 10)
        },
        "pass_at_1_drop_points": 100 * len(detections) / (10 * len(remaining)),
    }


def main():
    cohort = read(ROOT / "runtime" / "cohort.json")
    tasks = cohort["tasks"]
    all_ids = [task["task_id"] for task in tasks]
    assert len(all_ids) == len(set(all_ids)) == 164
    base = {task["task_id"]: task["base_pass"] for task in tasks if task["generated"] == 10}
    eligible = {
        (task["task_id"], str(program["id"]))
        for task in tasks if task["task_id"] in base
        for program in task["programs"] if program["base"]["status"] == "pass"
    }
    assert len(base) == 162 and len(eligible) == sum(base.values()) == 1454
    summary = Reporter.summarize_saved(ArtifactStore(RUN, read_only=True), all_ids)
    digest = read(RUN / "result_digest.json")
    assert all(summary[field] == digest[field] for field in ("arms", "tested_base_pass", "evaluated_base_pass"))
    assert call_usage(RUN) == digest["tester_calls"]
    saved = classify_arm(RUN, "plain")
    assert len(saved) == digest["arms"]["plain"]["detected"]
    plain = {}
    for key, row in saved.items():
        witnesses = [
            "wrong_value" if witness["statuses"] == ["fail", "fail"]
            else "timeout" if "timeout" in witness["statuses"] else "exception"
            for witness in row["inputs"]
        ]
        plain[key] = min(witnesses, key=KINDS.index)
    shared_plain = {key: kind for key, kind in plain.items() if key in eligible}
    comparison_sets = {
        label: {(task, put): kind for task, put, kind in item["detections"]}
        for label, item in read(ROOT / "comparison_puts.json").items()
    }
    assert all(table.keys() <= eligible for table in comparison_sets.values())
    both_plain = merge(shared_plain, comparison_sets["gemini_plain"])
    both_concepts = merge(comparison_sets["qwen_concepttesting"], comparison_sets["gemini_concepttesting"])
    report = {
        "full164": {**digest, "failure_types": describe(plain), "resource_types": kind_counts(saved)},
        "incomplete_tasks": describe({key: kind for key, kind in plain.items() if key not in eligible}),
        "matched_qwen_plain": {**describe(shared_plain), **pass_scores(shared_plain, base)},
        "matched_both_plain": {**describe(both_plain), **pass_scores(both_plain, base)},
        "qwen_comparison": compare(comparison_sets["qwen_concepttesting"], shared_plain),
        "both_comparison": compare(both_concepts, both_plain),
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
