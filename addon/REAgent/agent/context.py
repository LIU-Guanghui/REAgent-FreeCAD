"""Append-only context management with two-stage KV-cache-friendly compaction."""

from __future__ import annotations

from dataclasses import replace
import threading
from typing import Callable, Sequence

from REAgent.errors import CadError, ConfigError, ModelError, ProtocolError
from REAgent.model.contracts import Attachment, Message, ModelClient, Usage


_SECTION_DELIMS = (
    "\n\n[Session summary (",
    "\n\n[Active task contract]:",
    "\n\n[Live CAD snapshot]:",
    "\n\n[Current user request]:",
    "\n\n[Pending tool observation(s)]:",
)


def _is_unpinned_image(att: Attachment) -> bool:
    return not att.pinned and att.media_type.startswith("image/")


def _non_pinned_images(attachments: tuple[Attachment, ...]) -> list[Attachment]:
    return [att for att in attachments if _is_unpinned_image(att)]


def _drop_unpinned(attachments: tuple[Attachment, ...]) -> tuple[tuple[Attachment, ...], list[str]]:
    kept: list[Attachment] = []
    labels: list[str] = []
    for att in attachments:
        if _is_unpinned_image(att):
            labels.append(att.label or att.media_type)
        else:
            kept.append(att)
    return tuple(kept), labels


def _append_note(base: str, labels: list[str], prefix: str) -> str:
    note = f"[{prefix}: {', '.join(labels)}]"
    return f"{base}\n{note}" if base else note


def _history_boundaries(messages: Sequence[Message]) -> tuple[int, int, int]:
    users_start = len(messages)
    while users_start and messages[users_start - 1].role == "user":
        users_start -= 1
    tools_start = users_start
    while tools_start and messages[tools_start - 1].role == "tool":
        tools_start -= 1

    older_end = tools_start
    if (
        older_end
        and messages[older_end - 1].role == "assistant"
        and any(messages[i].tool_result is not None for i in range(tools_start, users_start))
    ):
        older_end -= 1
    return older_end, tools_start, users_start


def _group_image_indices(messages: Sequence[Message], start: int, end: int) -> list[list[int]]:
    groups: list[list[int]] = []
    tool_group: list[int] = []
    for idx in range(start, end):
        msg = messages[idx]
        if msg.role != "tool":
            tool_group = []
        if _non_pinned_images(msg.attachments) or (msg.tool_result is not None and _non_pinned_images(msg.tool_result.attachments)):
            if msg.role == "tool":
                if not tool_group:
                    groups.append(tool_group)
                tool_group.append(idx)
            else:
                groups.append([idx])
    return groups


def evict_old_images(messages: Sequence[Message], *, drop_all: bool = False) -> tuple[list[Message] | None, int]:
    """Retain the two recent image groups, protecting the pending turn during normal eviction."""

    if drop_all:
        to_evict_groups = _group_image_indices(messages, 0, len(messages))
    else:
        _, suffix_start, _ = _history_boundaries(messages)
        older_groups = _group_image_indices(messages, 0, suffix_start)
        tail_groups = _group_image_indices(messages, suffix_start, len(messages))
        keep_older = 1 if tail_groups else 2
        to_evict_groups = older_groups[:-keep_older]

    if not to_evict_groups:
        return None, 0

    updated = list(messages)
    evicted = 0
    for idx in (i for group in to_evict_groups for i in group):
        msg = messages[idx]
        new_atts, msg_labels = _drop_unpinned(msg.attachments)
        new_text = _append_note(msg.text, msg_labels, "omitted earlier image") if msg_labels else msg.text
        result = msg.tool_result
        evicted += len(msg_labels)
        if result is not None:
            tr_atts, tr_labels = _drop_unpinned(result.attachments)
            if tr_labels:
                result = replace(
                    result,
                    content=_append_note(result.content, tr_labels, "omitted earlier render"),
                    attachments=tr_atts,
                )
                evicted += len(tr_labels)
        updated[idx] = replace(msg, text=new_text, attachments=new_atts, tool_result=result)
    return updated, evicted


def evict_old_tool_outputs(
    messages: Sequence[Message],
    *,
    min_chars: int = 2000,
    keep_recent: int = 2,
) -> tuple[list[Message] | None, int]:
    """Replace bulky non-error tool outputs in older turns with compact placeholders."""

    older_end, tools_start, _ = _history_boundaries(messages)

    def is_bulky(msg: Message) -> bool:
        return (
            msg.role == "tool"
            and msg.tool_result is not None
            and not msg.tool_result.is_error
            and len(msg.tool_result.content) >= min_chars
        )

    older_bulky = [idx for idx in range(0, older_end) if is_bulky(messages[idx])]
    tail_count = sum(1 for idx in range(tools_start, len(messages)) if is_bulky(messages[idx]))
    keep_older = max(0, keep_recent - tail_count)
    to_evict = older_bulky if keep_older == 0 else older_bulky[:-keep_older]
    if not to_evict:
        return None, 0

    updated = list(messages)
    for idx in to_evict:
        msg = messages[idx]
        tr = msg.tool_result
        updated[idx] = replace(
            msg,
            tool_result=replace(tr, content=f"[omitted earlier {tr.name} output ({len(tr.content)} chars)]"),
        )
    return updated, len(to_evict)


def extract_original_goal(messages: Sequence[Message]) -> str:
    """Extract the initial user goal reliably, including across multiple compactions and bracketed text."""

    for msg in messages:
        if msg.role != "user":
            continue
        txt = msg.text.strip()
        if not txt:
            continue
        if txt.startswith("[Original goal]:\n"):
            rest = txt[len("[Original goal]:\n"):]
            end = len(rest)
            for delim in _SECTION_DELIMS:
                pos = rest.find(delim)
                if pos != -1 and pos < end:
                    end = pos
            return rest[:end].strip()
        return txt
    return ""


def has_compactable_history(messages: Sequence[Message]) -> bool:
    """Return True if there are older non-system turns eligible for summary compaction."""

    convo = [m for m in messages if m.role != "system"]
    older_end, _, _ = _history_boundaries(convo)
    return older_end > 0


def _clip_middle(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    marker = "\n... [earlier/middle turns trimmed for summary budget] ...\n"
    room = budget - len(marker)
    head = room // 3
    tail = room - head
    return f"{text[:head]}{marker}{text[len(text) - tail:]}"


def _format_transcript(older: Sequence[Message]) -> str:
    lines: list[str] = []
    for msg in older:
        if msg.role == "user":
            img_info = f" (+{len(msg.attachments)} image(s))" if msg.attachments else ""
            lines.append(f"USER{img_info}: {msg.text}")
        elif msg.role == "assistant":
            parts: list[str] = []
            if msg.text:
                parts.append(msg.text)
            if msg.tool_calls:
                calls = ", ".join(f"{tc.name}({tc.raw_arguments})" for tc in msg.tool_calls)
                parts.append(f"[calls: {calls}]")
            lines.append("ASSISTANT: " + " ".join(parts))
        elif msg.role == "tool" and msg.tool_result is not None:
            tr = msg.tool_result
            status = "ERR" if tr.is_error else "OK"
            img_info = f" (+{len(tr.attachments)} render(s))" if tr.attachments else ""
            lines.append(f"TOOL {tr.name} [{status}]{img_info}: {tr.content}")
    return "\n".join(lines)


def compact_with_summary(
    messages: Sequence[Message],
    model: ModelClient,
    *,
    context_window: int,
    snapshot_provider: Callable[[], str] | None = None,
    task_context_provider: Callable[[], str] | None = None,
    original_goal: str | None = None,
    reason: str = "manual",
    drop_pending_images: bool = False,
    cancel: threading.Event | None = None,
    on_warning: Callable[[str], None] | None = None,
    session_id: str | None = None,
) -> tuple[list[Message], Usage]:
    """Stage 2: summarize older history cleanly, reset starting message, and reattach pinned + pending observations."""
    system_msgs = [m for m in messages if m.role == "system"]
    convo = [m for m in messages if m.role != "system"]
    older_end, tools_start, users_start = _history_boundaries(convo)

    summary_budget = min(48000, int(max(400, context_window) * 1.5))
    if older_end:
        transcript = _clip_middle(_format_transcript(convo[:older_end]), summary_budget)
        summary_prompt = [
            Message(
                role="system",
                text=(
                    "Summarize CAD geometry names, dimensions, constraints, fixes and state in plain text. "
                    "Separate user corrections, modeling assumptions, verified results and open checks."
                ),
            ),
            Message(
                role="user",
                text=f"Summarize the following conversation turns ({reason}):\n\n{transcript}",
            ),
        ]
        summary_resp = model.complete(summary_prompt, tools=(), cancel=cancel, session_id=session_id)
        summary_text = summary_resp.message.text.strip()
        if not summary_text:
            raise ModelError("empty_summary", "Model returned an empty context summary")
        summary_usage = summary_resp.usage
    elif drop_pending_images:
        summary_text = "(Initial input compacted after exceeding the context window.)"
        summary_usage = Usage()
    else:
        raise ModelError("nothing_to_compact", "No older turns available to summarize")

    pending_users = convo[users_start:]
    pending_tools = [msg.tool_result for msg in convo[tools_start:users_start] if msg.tool_result is not None]
    pending_user_texts = "\n\n".join(filter(None, (msg.text.strip() for msg in pending_users)))
    goal = original_goal or extract_original_goal(convo)
    sections: list[str] = []
    if goal:
        goal_clip = _clip_middle(goal, summary_budget // 4)
        sections.append(f"[Original goal]:\n{goal_clip}")
    sections.append(f"[Session summary ({reason})]:\n{summary_text}")

    if task_context_provider is not None:
        try:
            task_ctx = task_context_provider().strip()
        except (ConfigError, OSError, UnicodeError) as exc:
            task_ctx = ""
            if on_warning is not None:
                on_warning(f"Failed to reload active task contract during compaction: {exc}")
        if task_ctx:
            sections.append(f"[Active task contract]:\n{task_ctx}")

    if snapshot_provider is not None:
        try:
            snapshot = snapshot_provider().strip()
        except (CadError, ProtocolError) as exc:
            snapshot = ""
            if on_warning is not None:
                on_warning(f"Failed to capture live CAD snapshot during compaction: {exc}")
        if snapshot:
            sections.append(f"[Live CAD snapshot]:\n{_clip_middle(snapshot, max(400, summary_budget // 2))}")

    if pending_user_texts and pending_user_texts != goal:
        sections.append(f"[Current user request]:\n{_clip_middle(pending_user_texts, summary_budget)}")

    kept_attachments: list[Attachment] = []
    for msg in convo:
        kept_attachments.extend(att for att in msg.attachments if att.pinned)
        if msg.tool_result is not None:
            kept_attachments.extend(att for att in msg.tool_result.attachments if att.pinned)
    if not drop_pending_images:
        for msg in pending_users:
            kept_attachments.extend(_non_pinned_images(msg.attachments))

    if pending_tools:
        obs_lines: list[str] = []
        for tr in pending_tools:
            status = "ERROR" if tr.is_error else "OK"
            obs_lines.append(f"- {tr.name} ({status}): {tr.content}")
            unpinned = _non_pinned_images(tr.attachments)
            if unpinned:
                if drop_pending_images:
                    obs_lines.append(f"  [omitted {len(unpinned)} render image(s) due to overflow]")
                else:
                    kept_attachments.extend(unpinned)
        sections.append("[Pending tool observation(s)]:\n" + _clip_middle("\n".join(obs_lines), summary_budget))

    reset_user = Message(role="user", text="\n\n".join(sections), attachments=tuple(kept_attachments))
    return [*system_msgs, reset_user], summary_usage
