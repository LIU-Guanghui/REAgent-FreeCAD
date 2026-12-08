"""Parse and dispatch CLI commands with a uniform JSON envelope."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
import sys
from typing import Any, Callable, Sequence, TextIO

from REAgent.cli.commands import RunReceipt, cmd_call, cmd_close, cmd_compact, cmd_open, cmd_run, cmd_save, cmd_task, cmd_verify
from REAgent.cli.launcher import launch_instances, stop_instances
from REAgent.client.prompts import WORKFLOWS
from REAgent.errors import ProtocolError, REAgentError


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ProtocolError("invalid_arguments", message)


def _parse_json_object(raw: str) -> dict[str, Any]:
    try:
        params = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"Invalid JSON: {exc}") from None
    if not isinstance(params, dict):
        raise argparse.ArgumentTypeError("JSON arguments must decode to a JSON object")
    return params


def _build_parser() -> tuple[argparse.ArgumentParser, list[str]]:
    root = _Parser(prog="python -m REAgent", description="REAgent FreeCAD CLI")
    sub = root.add_subparsers(dest="command", metavar="<command>", required=True)

    def add(name: str, description: str, handler: Callable[..., Any]) -> argparse.ArgumentParser:
        parser = sub.add_parser(name, help=description, description=description, argument_default=argparse.SUPPRESS)
        parser.set_defaults(handler=handler)
        return parser

    launch = add("launch", "Launch or reuse idle FreeCAD instances", launch_instances)
    launch.add_argument("--role", choices=("both", "target", "source"))
    launch.add_argument("--freecad-exe", help="Executable path for a new window (or set FREECAD_EXE)")

    stop = add("stop", "Stop host bridges and optionally quit CLI-managed windows", stop_instances)
    stop.add_argument("--role", choices=("both", "target", "source"))
    stop.add_argument("--quit", dest="quit_app", action="store_true")

    chat = add("open", "Start a pure chat without binding a CAD document", cmd_open)
    chat.add_argument("--config", dest="config_path", help="Path to models.json for this session")

    task = add("task", "Start a CAD reconstruction workflow in the active chat", cmd_task)
    task.add_argument("workflow", choices=sorted(WORKFLOWS))
    task.add_argument("--source-path")
    task.add_argument("--images", nargs="+")
    task.add_argument("--prompt")
    task.add_argument("--out-dir", dest="session_dir", help="Directory for this task's files")

    run = add("run", "Run one chat or task turn", cmd_run)
    run.add_argument("--prompt")

    add("compact", "Compact the active conversation history", cmd_compact)

    verify = add("verify", "Verify the current task and export its evidence", cmd_verify)
    verify.add_argument("--prompt", help="Optional focus for the AI review")

    save = add("save", "Save the bound Target document to .FCStd", cmd_save)
    save.add_argument("--path")

    add("close", "Release active session bindings and finish its journal", cmd_close)

    call = add("call", "Execute a direct CAD primitive or session_save", cmd_call)
    call.add_argument("op")
    call.add_argument("--args", dest="params", metavar="JSON", type=_parse_json_object)
    call.add_argument("--workspace", choices=("target", "source"))
    return root, list(sub.choices)


def _envelope(ok: bool, command: str | None, result: Any = None, error: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ok": ok, "command": command, "result": result, "error": error}


def main(argv: Sequence[str] | None = None, *, stream: TextIO | None = None) -> int:
    """Print JSON for commands and argument errors, or plain text for --help."""
    if stream is None:
        sys.stdout.reconfigure(encoding="utf-8", errors="strict")
        stream = sys.stdout
    tokens = sys.argv[1:] if argv is None else argv
    parser, commands = _build_parser()
    if not tokens:
        print(json.dumps(_envelope(True, "help", {"commands": commands}), ensure_ascii=False, indent=2), file=stream)
        return 0

    try:
        with redirect_stdout(stream):
            options = vars(parser.parse_args(tokens))
        command = options.pop("command")
    except ProtocolError as exc:
        print(json.dumps(_envelope(False, None, error=exc.to_dict()), ensure_ascii=False, indent=2), file=stream)
        return 2
    except SystemExit:
        return 0

    handler = options.pop("handler")
    try:
        result = handler(**options)
        if isinstance(result, RunReceipt):
            envelope = _envelope(result.ok, command, result.result, result.error)
        else:
            envelope = _envelope(True, command, result)
    except REAgentError as exc:
        envelope = _envelope(False, command, error=exc.to_dict())
    except (OSError, UnicodeDecodeError) as exc:
        envelope = _envelope(False, command, error={"code": "cli_error", "message": str(exc)})
    print(json.dumps(envelope, ensure_ascii=False, indent=2), file=stream)
    return 0 if envelope["ok"] else 1
