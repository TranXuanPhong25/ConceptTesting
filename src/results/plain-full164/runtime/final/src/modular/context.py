"""Explicit data passed from one pipeline stage to the next."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any, Protocol

from .call_builder import CallBuilder

if TYPE_CHECKING:
    from final.src.models.core_model import ModelResponse
    from .artifacts import ArtifactStore

JsonObject = dict[str, Any]
DEFAULT_INPUT_TOKENS = 8192
DEFAULT_CONTEXT_TOKENS = 16384


class ModelCalls(Protocol):
    @property
    def model_id(self) -> str: ...

    def token_count(self, messages: list[dict[str, str]]) -> int: ...

    def complete(
        self,
        task_number: int,
        call_name: str,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        seed: int,
        response_format: dict | None = None,
    ) -> ModelResponse: ...


@dataclass(frozen=True)
class PipelineSettings:
    input_budget: int = 20
    input_tokens: int = DEFAULT_INPUT_TOKENS
    input_temperature: float = .7
    input_seed: int = 314159
    reference_seed: int = 271828
    context_tokens: int = DEFAULT_CONTEXT_TOKENS
    timeout_seconds: float = 8
    scorer: str = "confirm_first_failures"

    @classmethod
    def from_snapshot(cls, settings):
        settings = dict(settings)
        for name in ('target_programs', 'writer_rounds', 'writer_seed'):
            settings.pop(name, None)
        return cls(**settings)


@dataclass
class TaskContext:
    task: JsonObject
    metadata: JsonObject
    artifacts: ArtifactStore
    settings: PipelineSettings
    calls: ModelCalls | None = None
    cohort_task: JsonObject | None = None
    packet: JsonObject | None = None
    inputs: JsonObject | None = None
    oracle: JsonObject | None = None
    result: JsonObject | None = None
    extensions: JsonObject = field(default_factory=dict)

    @property
    def task_number(self) -> int:
        return int(self.task["task_id"].split("/")[1])

    @property
    def task_directory(self) -> str:
        return f"tasks/{self.task_number}"

    @cached_property
    def call_builder(self) -> CallBuilder:
        return CallBuilder.for_source(
            self.task["prompt"],
            self.task["entry_point"],
        )

    def typed_call_builder(self) -> CallBuilder:
        input_types = self.metadata.get("input_types")
        if not input_types:
            return self.call_builder
        return CallBuilder.for_source(
            self.task["prompt"],
            self.task["entry_point"],
            input_types=input_types,
        )

    @cached_property
    def trusted_domain(self) -> JsonObject:
        from .tool_sampling.trusted_domain import compile_domain

        return compile_domain(
            self.metadata.get("contract", ""),
            self.call_builder.signature.parameters,
        )

    def base_pass_programs(self, *, visible_only: bool = False) -> list[JsonObject]:
        programs = (self.cohort_task or {}).get("programs", [])
        visible = set(self.packet["visible_put_ids"]) if visible_only and self.packet is not None else None
        return [
            program
            for program in programs
            if program["base"]["status"] == "pass" and (visible is None or program["id"] in visible)
        ]
