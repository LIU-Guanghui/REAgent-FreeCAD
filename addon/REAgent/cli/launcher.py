"""Launch isolated FreeCAD windows and stop their host bridges."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
from typing import Any, Callable

from REAgent.client.bridge import BridgeClient
from REAgent.errors import CadError, ConfigError, ProtocolError
from REAgent.protocol import HOST

_LAUNCH_TIMEOUT = 90.0
_STOP_TIMEOUT = 45.0
_EMPTY_USER_CFG = (
    '<?xml version="1.0" encoding="utf-8" standalone="no" ?>\n'
    '<FCParameters>\n'
    '  <FCParamGroup Name="Root"/>\n'
    '</FCParameters>\n'
)


def is_port_open(port: int, timeout: float = 0.25) -> bool:
    """Return whether the local bridge port accepts connections."""
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_freecad_exe(freecad_exe: str | Path | None = None) -> Path:
    """Resolve an explicit executable path or the FREECAD_EXE setting."""
    candidate = freecad_exe or os.environ.get("FREECAD_EXE")
    if not candidate:
        raise ConfigError("freecad_not_found", "Specify --freecad-exe or set FREECAD_EXE to launch FreeCAD")
    path = Path(candidate).expanduser().resolve()
    if not path.is_file():
        raise ConfigError("freecad_not_found", f"FreeCAD executable not found at {path}")
    return path


def default_user_cfg_path(freecad_exe: Path) -> Path | None:
    """Find the selected installation's Target configuration."""
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            return None
        root = Path(appdata) / "FreeCAD"
        match = re.search(r"FreeCAD\s+(\d+)\.(\d+)", str(freecad_exe), re.IGNORECASE)
        if match:
            versioned = root / f"v{match[1]}-{match[2]}" / "user.cfg"
            if versioned.is_file():
                return versioned
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "FreeCAD"

    unversioned = root / "user.cfg"
    return unversioned if unversioned.is_file() else None


def _prepare_temp_user_cfg(source: Path | None, temp_dir: Path) -> Path:
    path = temp_dir / "user.cfg"
    if source is None:
        path.write_text(_EMPTY_USER_CFG, encoding="utf-8")
    else:
        shutil.copy2(source, path)
    return path


def _wait_until(check: Callable[[], bool], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while not check():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.1, remaining))
    return True


def _wait_windows_exit(pid: int, timeout: float) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER for a PID that no longer exists
            return True
        raise ctypes.WinError(error)
    try:
        status = kernel32.WaitForSingleObject(handle, round(timeout * 1000))
        if status == 0:  # WAIT_OBJECT_0
            return True
        if status == 0x102:  # WAIT_TIMEOUT
            return False
        raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


def _wait_process_exit(pid: int, timeout: float) -> bool:
    def exited() -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    try:
        if os.name == "nt":
            return _wait_windows_exit(pid, timeout)
        return _wait_until(exited, timeout)
    except OSError as exc:
        raise CadError("process_query_failed", f"Could not confirm FreeCAD process {pid} exited: {exc}") from exc


def _rollback_launch(spawned: dict[Path, subprocess.Popen[bytes] | None]) -> list[str]:
    failures: list[str] = []
    for temp_dir, proc in spawned.items():
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=4.0)
            shutil.rmtree(temp_dir)
        except (OSError, subprocess.SubprocessError) as exc:
            failures.append(f"{temp_dir}: {exc}")
    return failures


def _ping_host(client: BridgeClient, role: str, *, idle: bool = False) -> dict[str, Any]:
    ping = client.ping()
    if ping.get("role") != role:
        raise CadError("role_mismatch", f"Bridge on port {client.port} reported role {ping.get('role')!r}, expected {role!r}")
    pid = ping.get("process_id")
    if type(pid) is not int or pid <= 0:
        raise ProtocolError("invalid_response", f"{role.title()} bridge reported an invalid process ID: {pid!r}")
    if idle and ping.get("binding") is not None:
        raise CadError("session_active", f"{role.title()} instance retains an active session; close it before reuse")
    return ping


def launch_instances(
    *,
    role: str = "both",
    freecad_exe: str | Path | None = None,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
    port_open_fn: Callable[[int], bool] = is_port_open,
    popen_fn: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
) -> dict[str, Any]:
    """Launch missing roles or reuse idle instances."""
    if role not in ("both", "target", "source"):
        raise ProtocolError("invalid_role", f"launch role must be 'both', 'target', or 'source', got {role!r}")
    roles = ("target", "source") if role == "both" else (role,)

    ready: dict[str, dict[str, Any]] = {}
    missing: dict[str, BridgeClient] = {}
    for name in roles:
        client = bridge_factory(name)
        if not port_open_fn(client.port):
            missing[name] = client
            continue
        ping = _ping_host(client, name, idle=True)
        ready[name] = {**ping, "reused": True, "spawned_by_cli": False}

    spawned: dict[Path, subprocess.Popen[bytes] | None] = {}
    try:
        if missing:
            exe = resolve_freecad_exe(freecad_exe)
            target_cfg = default_user_cfg_path(exe) if "target" in missing else None
            processes: dict[str, subprocess.Popen[bytes]] = {}
            for name in missing:
                temp_dir = Path(tempfile.mkdtemp(prefix=f"reagent_{name}_"))
                spawned[temp_dir] = None
                cfg_path = _prepare_temp_user_cfg(target_cfg if name == "target" else None, temp_dir)
                env = {
                    **os.environ,
                    "REAGENT_BOOTSTRAP_ROLE": name,
                    "REAGENT_CLI_MANAGED": "1",
                    "REAGENT_USER_CFG_DIR": str(temp_dir),
                }
                proc = popen_fn([str(exe), "--user-cfg", str(cfg_path)], env=env)
                spawned[temp_dir] = proc
                processes[name] = proc

            deadline = time.monotonic() + _LAUNCH_TIMEOUT
            while missing:
                for name, client in tuple(missing.items()):
                    proc = processes[name]
                    if (code := proc.poll()) is not None:
                        raise CadError("process_exited", f"Spawned FreeCAD '{name}' exited early with code {code}")
                    try:
                        ping = _ping_host(client, name, idle=True)
                    except CadError as exc:
                        if exc.code == "bridge_connect_error":
                            continue
                        raise
                    if ping["process_id"] != proc.pid:
                        raise CadError("pid_mismatch", f"{name.title()} ping PID {ping['process_id']} != spawned PID {proc.pid}")
                    ready[name] = {**ping, "reused": False, "spawned_by_cli": True}
                    del missing[name]
                if missing:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise CadError("startup_timeout", f"Timed out waiting {_LAUNCH_TIMEOUT}s for FreeCAD roles {sorted(missing)}")
                    time.sleep(min(0.2, remaining))

        if role == "both" and ready["source"]["process_id"] == ready["target"]["process_id"]:
            raise CadError("same_process", "Source and Target must run in separate FreeCAD processes")
        return ready
    except (Exception, KeyboardInterrupt) as exc:
        failures = _rollback_launch(spawned)
        if failures:
            raise CadError("launch_rollback_failed", f"{exc}; FreeCAD startup rollback failed: {'; '.join(failures)}") from exc
        raise


def stop_instances(
    *,
    role: str = "both",
    quit_app: bool = False,
    bridge_factory: Callable[[str], BridgeClient] = BridgeClient,
    port_open_fn: Callable[[int], bool] = is_port_open,
) -> dict[str, Any]:
    """Check both hosts before stopping their bridges, then optionally wait for exit."""
    if role not in ("both", "target", "source"):
        raise ProtocolError("invalid_role", f"stop role must be 'both', 'target', or 'source', got {role!r}")
    roles = ("source", "target") if role == "both" else (role,)
    online: dict[str, tuple[BridgeClient, dict[str, Any]]] = {}
    for name in roles:
        client = bridge_factory(name)
        if not port_open_fn(client.port):
            continue
        ping = _ping_host(client, name)
        if quit_app and not ping.get("cli_managed"):
            raise CadError("unmanaged_quit_refused", f"{name.title()} FreeCAD window (pid={ping['process_id']}) was not launched by REAgent CLI")
        online[name] = (client, ping)

    results: dict[str, Any] = {}
    for name in roles:
        if name not in online:
            results[name] = {"status": "not_running"}
            continue
        client, ping = online[name]
        client.host_stop(ping["instance_id"], quit_app=quit_app)
        if not _wait_until(lambda: not port_open_fn(client.port), _STOP_TIMEOUT):
            raise CadError("stop_timeout", f"{name.title()} bridge port {client.port} stayed open after host_stop")
        if quit_app and not _wait_process_exit(ping["process_id"], _STOP_TIMEOUT):
            raise CadError("quit_timeout", f"{name.title()} FreeCAD process pid={ping['process_id']} did not exit within {_STOP_TIMEOUT}s")
        if quit_app and (user_cfg_dir := ping.get("user_cfg_dir")):
            path = Path(user_cfg_dir)
            if path.name.startswith(f"reagent_{name}_") and (path / "user.cfg").is_file():
                shutil.rmtree(path, ignore_errors=True)
        results[name] = {"status": "stopped", "process_exited": True if quit_app else None}

    return {"session_released": True, "quit_requested": quit_app, "roles": results}
