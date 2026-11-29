"""Frozen program cohort validation and recorded model-call accounting."""
import json
from pathlib import Path

from final.src.runtime.contracts import bound_call_key
from .call_builder import bind_call_arguments, input_identity


def recorded_base_calls(programs):
    return [
        call
        for program in programs
        for call in program.get("base", {}).get("calls", [])
    ]


def base_identity_keys(
    signature,
    programs,
    extra_calls=(),
):
    keys = set()
    for call in [*recorded_base_calls(programs), *extra_calls]:
        try:
            keys.add(repr(input_identity(signature, call)))
        except (ValueError, TypeError, KeyError, SyntaxError, RecursionError):
            pass
    return keys


def base_call_keys(cohort_task, signature):
    saved = set(cohort_task['base_input_keys'])
    recorded = set()
    for call in recorded_base_calls(cohort_task.get('programs', [])):
        try:
            arguments = bind_call_arguments(signature, call)
        except (ValueError, TypeError, KeyError, SyntaxError, RecursionError):
            continue
        saved.discard(bound_call_key(arguments, legacy=True))
        recorded.add(bound_call_key(arguments))
    return saved | recorded


def load_cohort(path: Path):
    return json.loads(path.read_text())


def call_usage(directory):
    attempts = list(directory.glob("tasks/*/calls/*/attempt.json"))
    responses = list(directory.glob("tasks/*/calls/*/response.json"))
    totals = {key: 0 for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    for path in responses:
        usage = json.loads(path.read_text()).get("usage", {})
        for key in totals:
            value = usage.get(key, 0)
            if type(value) in (int, float):
                totals[key] += value
    return dict(
        calls=len(attempts),
        received=len(responses),
        unknown=len(attempts) - len(responses),
        known_usage=totals,
    )
