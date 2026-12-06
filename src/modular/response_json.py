"""Decode a model's JSON response, falling back to a Python literal reading.

Models often mix Python syntax into JSON: ``True``/``False``/``None``, tuples
``(2, 3)``, a trailing comma or a ``\\x00`` escape. Strict ``json.loads`` then
rejects the whole response and every input in it is lost.

The decoder first tries strict JSON. Only when that fails does it read the same
text as one Python literal with ``ast.literal_eval`` (standard library, no code
execution), treating the JSON words ``true``/``false``/``null`` as the Python
constants. Input decoders can also recover complete records from a truncated
inputs array. Downstream validation still handles each recovered record.
"""
from __future__ import annotations

import ast
import json
import re
from decimal import Decimal
from io import BytesIO
from itertools import islice

from ijson.backends.python import items, parse
from ijson.common import JSONError

JSON_CONSTANTS = {"true": True, "false": False, "null": None}


def strip_code_fence(text: str) -> str:
    return text.strip().removeprefix("```json").removesuffix("```").strip()


class JsonConstantsToPython(ast.NodeTransformer):
    def visit_Name(self, node):
        if node.id in JSON_CONSTANTS:
            return ast.copy_location(ast.Constant(JSON_CONSTANTS[node.id]), node)
        return node


def read_python_literal(text: str):
    try:
        tree = ast.parse(text, mode="eval")
        tree = ast.fix_missing_locations(JsonConstantsToPython().visit(tree))
        return ast.literal_eval(tree)
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError) as error:
        raise ValueError(f"Response is neither JSON nor a Python literal: {type(error).__name__}") from None


def load_response_json(text: str) -> tuple[object, list[str]]:
    """Return the decoded object and the list of repairs applied (empty if strict JSON)."""
    cleaned = strip_code_fence(text)
    try:
        return json.loads(cleaned), []
    except json.JSONDecodeError:
        return read_python_literal(cleaned), ["python_literal_fallback"]


def recover_input_records(array_text):
    """Read complete objects from a possibly truncated JSON array."""
    records = []
    stream = BytesIO(array_text.encode('utf-8', errors='backslashreplace'))

    def recovery_events():
        depth = 0
        for path, event, value in parse(stream):
            if event in ('start_array', 'start_map'):
                depth += 1
                if depth > 64:
                    # ijson builds a longer path for each level of a deeply nested tail.
                    raise JSONError('recovery nesting limit')
            elif event in ('end_array', 'end_map'):
                depth -= 1
            # Preserve json.loads number semantics, including arbitrary-size integers.
            yield path, event, float(value) if isinstance(value, Decimal) else value

    try:
        for record in islice(items(recovery_events(), 'item'), 128):
            if not isinstance(record, dict):
                break
            records.append(record)
    except (JSONError, json.JSONDecodeError):
        pass
    if not records:
        raise ValueError('no_complete_input_records')
    return records


def read_input_object(text, *, allow_input_list=False):
    if not isinstance(text, str) or len(text) > 160000:
        raise ValueError('response_size_limit')
    try:
        raw, repairs = load_response_json(text)
        if allow_input_list and isinstance(raw, list):
            return {'inputs': raw}, repairs + ['input_list_envelope_restored']
        if not isinstance(raw, dict):
            raise ValueError('response_object_required')
        return raw, repairs
    except (ValueError, SyntaxError, TypeError, RecursionError):
        cleaned = strip_code_fence(text)
        try:
            raw, end = json.JSONDecoder().raw_decode(cleaned)
            tail = cleaned[end:].removeprefix('```').strip()
            if isinstance(raw, dict) and tail and not tail.startswith(('{', '[')):
                return raw, ['trailing_response_text_ignored']
            if allow_input_list and isinstance(raw, list) and tail and not tail.startswith(('{', '[')):
                return {'inputs': raw}, ['input_list_envelope_restored', 'trailing_response_text_ignored']
        except (ValueError, RecursionError):
            pass
        # Keep complete records preceding a truncated tail.
        if allow_input_list and cleaned.startswith('['):
            inputs = recover_input_records(cleaned)
            return {'inputs': inputs}, ['input_list_envelope_restored', 'complete_input_records_recovered']
        match = re.search(r'"inputs"\s*:\s*(?=\[)', text)
        if match is None:
            raise ValueError('no_complete_input_records') from None
        inputs = recover_input_records(text[match.end():])
        return {'inputs': inputs, 'obligations': []}, ['complete_input_records_recovered']
