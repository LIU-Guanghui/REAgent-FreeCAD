"""Parse and dispatch CLI commands with a uniform JSON envelope."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys
from typing import Any, Callable, Sequence, TextIO

from REAgent.cli.commands import RunReceipt, cmd_call, cmd_close, cmd_open, cmd_run, cmd_save, cmd_status, cmd_task, cmd_verify
from REAgent.cli.launcher import launch_instances, stop_instances
from REAgent.client.prompts import WORKFLOWS
from REAgent.errors import ProtocolError, REAgentError
from REAgent.tools import CAD_RENDER_VIEWS


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ProtocolError("invalid_arguments", message)


def _call(op: str, *, args: str | None = None, args_file: str | None = None, **options: Any) -> dict[str, Any]:
    raw = Path(args_file).read_text(encoding="utf-8") if args_file is not None else args
    params = {} if raw is None else json.loads(raw)
    if not isinstance(params, dict):
        raise ProtocolError("invalid_arguments", "JSON arguments must decode to a JSON object")
    return cmd_call(op, params=params, **options)


def _add_model_args(parser: argparse.ArgumentParser, *, allow_overrides: bool = True) -> None:
    parser.add_argument(
        "--model", dest="config_path" if allow_overrides else "model", help="Path to models.json or model.json",
    )
    parser.add_argument(
        "--profile", dest="profile_name" if allow_overrides else "profile", help="Named profile from ~/.reagent/models.json",
    )
    if allow_overrides:
        parser.add_argument("--provider")
        parser.add_argument("--model-name", dest="model")
        parser.add_argument("--base-url")
        parser.add_argument("--protocol")
    parser.add_argument("--max-steps", type=int)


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
    launch.add_argument("--user-cfg", help="Target configuration file")
    launch.add_argument("--timeout", type=float)
    launch.add_argument("--no-reuse", dest="reuse", action="store_false")

    stop = add("stop", "Stop host bridges and optionally quit CLI-managed windows", stop_instances)
    stop.add_argument("--role", choices=("both", "target", "source"))
    stop.add_argument("--quit", dest="quit_app", action="store_true")
    stop.add_argument("--timeout", type=float)
    stop.add_argument("--no-cleanup-temp-docs", dest="cleanup_temp_docs", action="store_false")

    add("status", "Show host status and the active logical session", cmd_status)

    chat = add("open", "Start a pure chat without binding a CAD document", cmd_open)
    chat.add_argument("--session-dir", help="Remember an output directory for a later task")

    task = add("task", "Start a CAD reconstruction workflow in the active chat", cmd_task)
    task.add_argument("workflow", choices=sorted(WORKFLOWS))
    task.add_argument("--source-path")
    task.add_argument("--images", nargs="+")
    task.add_argument("--prompt")
    task.add_argument("--run", dest="run_after", action="store_true")
    task.add_argument("--session-dir")
    _add_model_args(task)

    run = add("run", "Run a chat/task turn or compact conversation history", cmd_run)
    run.add_argument("--prompt")
    run.add_argument("--compact", action="store_true", help="Compact the active conversation history")
    _add_model_args(run)

    verify = add("verify", "Verify the current task and export its evidence", cmd_verify)
    verify.add_argument("--view", choices=("four_view", *CAD_RENDER_VIEWS), default=None)
    verify.add_argument("--out-dir", help="Output directory (defaults to <task_dir>/verify)")
    hlr = verify.add_mutually_exclusive_group()
    hlr.add_argument("--hlr", dest="include_hlr", action="store_true", default=None)
    hlr.add_argument("--no-hlr", dest="include_hlr", action="store_false")
    verify.add_argument("--review", action="store_true", default=False, help="Request an AI review after saving the report")
    verify.add_argument("--prompt", default=None, help="Optional review focus")
    _add_model_args(verify, allow_overrides=False)

    save = add("save", "Save the bound Target document to .FCStd", cmd_save)
    save.add_argument("--path")

    add("close", "Release active session bindings and finish its journal", cmd_close)

    call = add("call", "Execute a direct CAD primitive or session_save", _call)
    call.add_argument("op")
    args = call.add_mutually_exclusive_group()
    args.add_argument("--args")
    args.add_argument("--args-file")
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
        if command == "verify" and options.get("prompt") is not None and not options["review"]:
            raise ProtocolError("invalid_args", "--prompt requires --review")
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
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        envelope = _envelope(False, command, error={"code": "cli_error", "message": str(exc)})
    print(json.dumps(envelope, ensure_ascii=False, indent=2), file=stream)
    return 0 if envelope["ok"] else 1
