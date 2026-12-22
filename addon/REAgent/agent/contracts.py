"""Agent loop configuration, structured events, results, and executor protocol."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from REAgent.model.contracts import ToolCall, ToolResult, Usage


@dataclass(frozen=True)
class AgentConfig:
    """Step and context-window bounds for an AgentLoop."""

    max_steps: int = 100
    context_window: int = 1000000


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """Streaming lifecycle or observation event emitted by AgentLoop."""

    kind: str
    step: int
    data: dict[str, Any]


@dataclass(frozen=True)
class AgentResult:
    """Terminal result returned by AgentLoop.run()."""

    status: str
    final_text: str
    usage: Usage
    steps: int
    error: str | None = None


class ToolExecutor(Protocol):
    """Protocol decoupling AgentLoop from concrete CAD/client execution."""

    def execute(self, call: ToolCall) -> ToolResult:
        """Execute a single parsed ToolCall and return its ToolResult."""
        ...
