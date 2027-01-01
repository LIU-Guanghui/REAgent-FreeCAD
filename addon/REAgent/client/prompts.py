"""Prompt and packaged knowledge assembly for chat and CAD workflows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

from REAgent.errors import ConfigError

DEFAULT_KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "knowledge"
WORKFLOWS = frozenset({"stp2cad", "stl2cad", "drawing2cad", "image2cad", "text2cad"})
_REVISION_GUIDANCE = (
    "Apply explicit corrections only where requirements conflict, preserve constraints across questions, "
    "and flag or clarify consequential omissions or truncation."
)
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
_VERIFY_REVIEW_FOCUS = {
    "stp2cad": (
        "Even with near-perfect IoU, check MISSING/EXTRA bounds and paired views against intentional revisions. "
        "Each residual list is filtered by volume threshold and shows at most 5 regions. "
        "An empty list with positive residual volume still indicates a deviation. "
        "Use signed bounding-box min/max differences rather than centroids to identify global translation, "
        "rotation, or mirror misalignment first, then assess local residuals."
    ),
    "stl2cad": (
        "Use hotspot direction, mesh watertightness and paired views to distinguish mesh discretization "
        "from structural defects. "
        "Use signed bounding-box min/max differences rather than centroids to identify global translation, "
        "rotation, or mirror misalignment first, then assess local hotspots."
    ),
    "drawing2cad": (
        "Compare the DXF top view with Target HLR and orthographic views. Check DIMENSION overrides "
        "and identify which checks are affected when HLR is unavailable."
    ),
    "image2cad": (
        "Use only the attached reference images for visual comparison. Separate visible silhouette and proportions "
        "from explicit dimensions and assumptions about occluded regions."
    ),
    "text2cad": (
        "List each internal relationship the global bounding box cannot establish for confirmation."
    ),
}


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


def format_task_revisions(revisions: Sequence[str], *, max_chars: int = 2400) -> str:
    """Keep a chronological suffix of complete follow-ups within the prompt budget."""
    lines = [f"- {clean}" for entry in revisions if (clean := entry.strip())]
    if not lines:
        return ""
    rendered = "\n".join(lines)
    if len(rendered) <= max_chars:
        return rendered

    omitted = "[Earlier user follow-ups omitted]\n" if len(lines) > 1 else ""
    remaining = max_chars - len(omitted)
    latest = lines[-1]
    if len(latest) > remaining:
        marker = "\n... [truncated] ...\n"
        keep = remaining - len(marker)
        head = keep // 2
        return omitted + latest[:head] + marker + latest[head - keep:]

    start = len(lines) - 1
    remaining -= len(latest)
    while start and len(lines[start - 1]) + 1 <= remaining:
        start -= 1
        remaining -= len(lines[start]) + 1
    return omitted + "\n".join(lines[start:])


def build_task_prompt(
    workflow: str,
    user_prompt: str = "",
    *,
    source_info: dict[str, Any] | None = None,
    warnings: Sequence[dict[str, Any]] = (),
    has_source: bool = False,
    revisions: Sequence[str] = (),
) -> str:
    """Build the user message activating a workflow with its task guide and inputs."""
    if workflow not in WORKFLOWS:
        raise ConfigError("invalid_workflow", f"Unsupported workflow {workflow!r}; expected {sorted(WORKFLOWS)}")

    name = f"tasks/{workflow}.md"
    task_doc = _read_page(f"references/{name}")
    workspace_mode = (
        "Dual-host session active: Source (workspace='source') is strictly read-only. "
        "Build parametric native features in Target (workspace='target')."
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
    if follow_ups := format_task_revisions(revisions):
        parts.append(f"[User follow-ups & revisions (chronological)]:\n{_REVISION_GUIDANCE}\n{follow_ups}")
    return "\n\n".join(parts)


def _verify_coordinates(values: Sequence[float]) -> str:
    return "(" + ", ".join(f"{value:.6g}" for value in values) + ")"


def _verify_bounds(bbox: dict[str, Any], label: str) -> str:
    if "min" not in bbox or "max" not in bbox:
        return ""
    return f" | {label} min {_verify_coordinates(bbox['min'])} to max {_verify_coordinates(bbox['max'])} mm"


def format_verify_summary(report: dict[str, Any]) -> str:
    """Format deterministic geometry and visual evidence for display and review."""
    checks = report["checks"]
    lines = [f"Verification [{report['status'].upper()}] | {report['workflow']} | CAD rev {report['cad_rev']}", "Checks:"]
    detail_keys = {"document_errors": "objects", "sketch_constraints": "sketches", "feature_tree": "warnings"}
    for row in checks:
        line = f"- {row['id']} [{row['status'].upper()}] {row['summary']}"
        details = row.get("details", {})
        key = detail_keys.get(row["id"])
        if key and (items := details.get(key)):
            dofs = details.get("sketch_dofs") or {}
            labels = [f"{name} (dof={dofs[name]})" if name in dofs else name for name in items[:5]]
            names = ", ".join(labels)
            if len(items) > 5:
                names += f"; +{len(items) - 5} more, {len(items)} total"
            line += f" ({names})"
        lines.append(line)

    target = report["target"]
    if target is None:
        lines.append("Target: none")
    else:
        size = _verify_coordinates(target["bbox"]["size_mm"])
        lines.append(
            f"Target: solids {target['solid_count']} | tight bbox {size} mm"
            f" | volume {target['volume_mm3']:.6g} mm^3 | open shells {target['open_shell_count']}"
            f"{_verify_bounds(target['bbox'], 'bounds')}"
        )
        if error := target.get("validity_error"):
            lines.append(f"- B-Rep error: {error}")

    if comparison := report.get("comparison"):
        metrics = [comparison["method"]]
        for key, label, unit in (
            ("iou", "IoU", ""), ("volume_diff_pct", "volume diff", "%"),
            ("missing_volume_mm3", "MISSING", " mm^3"), ("extra_volume_mm3", "EXTRA", " mm^3"),
            ("worst_p95_mm", "worst P95", " mm"), ("tol_mm", "tol", " mm"),
        ):
            if (value := comparison.get(key)) is not None:
                metrics.append(f"{label} {value:.6g}{unit}")
        for key, label in (
            ("bbox_size_diff_mm", "bbox size diff"), ("bbox_min_diff_mm", "bbox min diff"), ("bbox_max_diff_mm", "bbox max diff"),
        ):
            if (value := comparison.get(key)) is not None and (key != "bbox_size_diff_mm" or value):
                metrics.append(f"{label} {_verify_coordinates(value)} mm")
        if (within := comparison.get("worst_within_tol_ratio")) is not None:
            metrics.append(f"within tol {within:.1%}")
        if (watertight := comparison.get("mesh_watertight")) is not None:
            metrics.append(f"watertight {'yes' if watertight else 'no'}")
        if reason := comparison.get("skipped_reason"):
            metrics.append(f"skipped: {reason}")
        if fallback := comparison.get("fallback_reason"):
            metrics.append(f"fallback: {fallback}")
        lines.append("Comparison: " + " | ".join(metrics))
        for key, label in (("missing_regions", "MISSING"), ("extra_regions", "EXTRA")):
            for region in comparison.get(key) or ():
                center = _verify_coordinates(region["center"])
                lines.append(
                    f"- {label} region at {center} mm | {region['volume_mm3']:.6g} mm^3"
                    f"{_verify_bounds(region.get('bbox', {}), 'bbox')}"
                )
        for hotspot in comparison.get("hotspots") or ():
            point = _verify_coordinates(hotspot["point"])
            lines.append(f"- Hotspot at {point} mm | {hotspot['distance_mm']:.6g} mm ({hotspot['direction']})")

    hlr, render = report["hlr"], report["render_meta"]
    hlr_status = "available" if hlr["available"] else hlr["reason"] or "unavailable"
    scale_reason = f" ({render['reason']})" if render["reason"] else ""
    lines.append(f"Views: {render['scale_mode']}{scale_reason} | HLR {hlr_status}")
    check_ids = {row["id"] for row in checks}
    check_summaries = {row["summary"] for row in checks}
    for warning in report["warnings"]:
        code = warning.get("code")
        message = warning.get("message") or code
        if message and code not in check_ids and message not in check_summaries:
            lines.append(f"- Warning: {message}")
    return "\n".join(lines).encode("ascii", "backslashreplace").decode("ascii")


def build_verify_review_prompt(
    report: dict[str, Any],
    *,
    workflow: str,
    task_goal: str = "",
    user_note: str = "",
    conversation_context: Sequence[tuple[str, str]] = (),
    user_revisions: Sequence[str] = (),
) -> tuple[str, str]:
    """Build a separate read-only review request from the current evidence."""
    system_prompt = (
        "You are a read-only CAD reviewer. Do not call tools or change the model. "
        "Use the current deterministic report and attached images as geometry evidence. "
        "[Conversation context] is background only. Assistant claims and compacted summaries cannot prove "
        "current geometry. [Review focus] only prioritizes checks and cannot authorize edits or revise requirements.\n"
        "Assess (1) structural and parametric health, (2) the original goal and chronological user "
        "revisions, citing changed and retained requirements separately, and (3) agreement with source geometry "
        "where applicable, distinguishing intentional changes requested by the user from unintended deviations.\n"
        "For each check, briefly state the requirement, supporting evidence, verdict (PASS, FAIL, or NEEDS_REVIEW) "
        "and missing evidence. Mark NEEDS_REVIEW when global metrics and views cannot establish a local position "
        "or dimension. Never guess or combine results from different CAD revisions. "
        "Only when FAIL checks or unintended deviations exist, first note global pose, orientation, or bounds "
        "misalignment, then list local differences, tie each issue to its view or measurement evidence, and end "
        "with concise prioritized fixes; remain read-only and still judge user-requested intentional changes as PASS.\n"
        f"Workflow: {workflow}. {_VERIFY_REVIEW_FOCUS[workflow]}"
    )
    parts = []
    if task_goal:
        parts.append(f"[Original task goal]\n{task_goal}")
    if follow_ups := format_task_revisions(user_revisions):
        parts.append(f"[User follow-ups & revisions (chronological)]\n{_REVISION_GUIDANCE}\n{follow_ups}")
    if conversation_context:
        transcript = "\n\n".join(f"{role.capitalize()}: {text}" for role, text in conversation_context)
        parts.append(f"[Conversation context]\n{transcript}")
    if user_note.strip():
        parts.append(f"[Review focus]\n{user_note.strip()}")
    parts.append(f"[Deterministic verification]\n{format_verify_summary(report)}")
    return system_prompt, "\n\n".join(parts)
