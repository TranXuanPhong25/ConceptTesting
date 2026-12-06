"""One class per experiment type; shared mechanics, no name-based dispatch."""
from __future__ import annotations

from abc import ABC, abstractmethod

from ..context import TaskContext, JsonObject
from ..input_contract import validate_input_literal
from ..input_prompts import render_input_prompt
from ..response_json import load_response_json, read_input_object


class InputGenerationMethod(ABC):
    name: str
    uses_model: bool = True
    uses_shared_prompt: bool = True

    def extend_summary(self, contexts, summary, reporting):
        """Optional arm-specific accounting after shared evaluation/reporting."""

    def configuration(self) -> dict:
        return {}

    def build_messages(self, packet: JsonObject) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": "You generate valid Python function inputs to expose implementation bugs."},
            {"role": "user", "content": self.build_prompt(packet) + "\n" + self.build_guidance(packet)},
        ]

    def build_prompt(self, packet: JsonObject) -> str:
        return render_input_prompt(packet)

    @abstractmethod
    def build_guidance(self, packet: JsonObject) -> str:
        """Only this method changes the guidance for a model-generated arm."""

    def run(self, context: TaskContext) -> JsonObject:
        if context.calls is None or context.packet is None:
            raise RuntimeError("A model arm requires prepared context and model calls")
        settings = context.settings
        response = context.calls.complete(
            context.task_number, self.name, self.build_messages(context.packet),
            temperature=settings.input_temperature, max_tokens=settings.input_tokens,
            seed=settings.input_seed + context.task_number,
        )
        return self.decode_response(response, context)

    def decorate_input(self, accepted, input_record, record_index):
        return accepted

    def decode_response(self, response, context):
        response_repairs = []
        try:
            try:
                # Preserve complete responses; bounded ijson recovery handles malformed tails.
                decoded_response, response_repairs = load_response_json(response.text)
                if isinstance(decoded_response, list):
                    decoded_response = {'inputs': decoded_response}
                    response_repairs.append('input_list_envelope_restored')
            except (ValueError, TypeError, RecursionError):
                decoded_response, response_repairs = read_input_object(response.text, allow_input_list=True)
            input_records = decoded_response["inputs"]
            # Validate the response envelope before iterating individual calls.
            if not isinstance(input_records, list):
                raise ValueError("inputs must be a list")
        except (KeyError, TypeError, ValueError, RecursionError):
            result = {"inputs": [], "rejected": [{"reason": "invalid_response"}],
                      "finish_reason": response.finish_reason}
        else:
            result = self._decode_input_records(
                input_records[:context.settings.input_budget],
                context,
                finish_reason=response.finish_reason,
            )
        if response_repairs:
            result["response_repairs"] = response_repairs
        return result

    def _decode_input_records(self, input_records, context, *, finish_reason):
        rejected_records = []
        accepted_records = []
        builder = context.call_builder
        for record_index, input_record in enumerate(input_records):
            try:
                # VALIDATION START: shared named-argument encoder, or validated Python literals.
                if isinstance(input_record, dict) and "arguments" in input_record:
                    accepted = builder.build(input_record["arguments"])
                else:
                    accepted = self.parse_input(input_record)
                # VALIDATION END: shared named-argument encoder, or validated Python literals.
                accepted_records.append(self.decorate_input(accepted, input_record, record_index))
            except (ValueError, SyntaxError, TypeError, RecursionError) as error:
                reason = "invalid_literal"
                if isinstance(input_record, dict) and "arguments" in input_record and type(error) is ValueError:
                    reason = str(error)
                rejected_records.append({"index": record_index, "reason": reason})
        return {"inputs": accepted_records, "rejected": rejected_records, "finish_reason": finish_reason}

    @staticmethod
    def parse_input(input_record: JsonObject) -> JsonObject:
        validate_input_literal(input_record)
        return {
            "args": input_record["args"],
            "kwargs": input_record["kwargs"],
        }
