"""Prompt and packaged knowledge assembly for chat and CAD workflows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

from REAgent.errors import ConfigError

DEFAULT_KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "knowledge"
WORKFLOWS = frozenset({"stp2cad", "stl2cad", "drawing2cad", "image2cad", "text2cad"})
_COMMON_REFS: tuple[str, ...] = (
    "property.md",
    "topology.md",
    "features/datum.md",
    "features/sketch.md",
    "features/primitive.md",
    "features/profile.md",
    "features/dressup.md",
    "features/pattern.md",
    "features/boolean.md",
)


def _read_page(name: str) -> str:
    path = DEFAULT_KNOWLEDGE_DIR / name
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise ConfigError("missing_knowledge", f"Missing knowledge page: {path}") from None


def build_system_prompt(*, include_references: bool = False) -> str:
    """Assemble core guidance and optionally include common modeling references."""
    sections = [
        _read_page("SKILL.md"),
        (
            "## General CAD Session\n"
            "- Answer questions and clarify design intent freely before a reconstruction task starts.\n"
            "- When a reconstruction task starts, you will receive the task guide and common modeling "
            "references. Follow the guide and inspect/render before editing Target geometry."
        ),
    ]
    if include_references:
        for name in _COMMON_REFS:
            sections.append(f"## Reference: {name}\n\n{_read_page(f'references/{name}')}")
    return "\n\n".join(sections)


def build_task_prompt(
    workflow: str,
    user_prompt: str = "",
    *,
    source_info: dict[str, Any] | None = None,
    warnings: Sequence[dict[str, Any]] = (),
    has_source: bool = False,
) -> str:
    """Build the user message activating a workflow with its task guide and inputs."""
    if workflow not in WORKFLOWS:
        raise ConfigError("invalid_workflow", f"Unsupported workflow {workflow!r}; expected {sorted(WORKFLOWS)}")

    name = f"tasks/{workflow}.md"
    task_doc = _read_page(f"references/{name}")
    workspace_mode = (
        "Dual-host session active: inspect/render the read-only Source with workspace='source', "
        "build parametric native features in Target with workspace='target', and compare via cad_render(mode='paired')."
        if has_source
        else "Single Target session active: build parametric native features in the active Target document (workspace='target')."
    )
    parts = [f"Workflow: {workflow}\nWorkspace mode: {workspace_mode}"]
    if goal := user_prompt.strip():
        parts.append(f"[Task request]:\n{goal}")
    parts.append(f"## Task Guide: {name}\n\n{task_doc}")
    if source_info:
        parts.append("[Source workspace info]:\n" + json.dumps(source_info, ensure_ascii=False))
    if warnings:
        lines = "\n".join(f"- {warning['message']}" for warning in warnings)
        parts.append("[Import warnings - verify carefully against rendered views and ask user if ambiguous]:\n" + lines)
    return "\n\n".join(parts)
