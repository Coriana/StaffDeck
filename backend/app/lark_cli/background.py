"""Manage the interactive Feishu application setup process. Check the profile for a new application even if the CLI is still waiting for input."""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.lark_cli.runner import configured_app_ids, process_environment

_URL_PATTERN = re.compile(r"https://[^\s\"'<>]+")
_WAIT_FOR_URL_SECONDS = 20.0
_PROCESS_TTL_SECONDS = 900.0
_MAX_OUTPUT_CHARS = 20_000
_PIDFILE_NAME = "config_init_new.pid"


@dataclass
class _InitProcess:
    process: subprocess.Popen[str]
    started_at: float
    output: list[str] = field(default_factory=list)
    output_chars: int = 0
    verification_url: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    reader: threading.Thread | None = None


_REGISTRY: dict[str, _InitProcess] = {}
_REGISTRY_LOCK = threading.RLock()


def config_init_new_status(binary: Path, home: Path) -> dict[str, object]:
    """Start or inspect the current user's config init --new process."""

    key = str(home)
    with _REGISTRY_LOCK:
        # A saved application takes precedence over the current process state.
        apps = configured_app_ids(home)
        if apps:
            entry = _REGISTRY.pop(key, None)
            if entry is not None:
                _terminate(entry)
            _remove_pidfile(home)
            return {
                "status": "configured",
                "app_ids": sorted(apps),
                "next_step": (
                    "Application created and configured. Run auth status to check whether the user is signed in. "
                    "If the user is not signed in, start the device-code login flow."
                ),
            }
        entry = _REGISTRY.get(key)
        if entry is not None:
            exit_code = entry.process.poll()
            if exit_code is not None:
                _REGISTRY.pop(key, None)
                _remove_pidfile(home)
                if entry.reader is not None:
                    # Drain the remaining output before reporting the error.
                    entry.reader.join(timeout=2)
                return _failed(
                    f"Application setup exited with code {exit_code} without creating a configuration: "
                    f"{_output_tail(entry)}"
                )
            if time.monotonic() - entry.started_at > _PROCESS_TTL_SECONDS:
                _REGISTRY.pop(key, None)
                _terminate(entry)
                _remove_pidfile(home)
                return _failed(
                    f"Application setup timed out after {_PROCESS_TTL_SECONDS:.0f} seconds. "
                    "The process has stopped. You can start setup again."
                )
        else:
            _kill_stale_pidfile(home)
            entry = _spawn(binary, home)
            _REGISTRY[key] = entry
    url = _wait_for_url(entry)
    # The process may have finished while we waited for the URL.
    if entry.process.poll() is not None:
        return config_init_new_status(binary, home)
    return {
        "status": "pending_user",
        "verification_url": url,
        "next_step": (
            "Show verification_url to the user. Ask them to sign in to the Feishu developer console in a browser and "
            "create the application. After they reply, run config init --new again to check progress."
            if url
            else "Setup has started. Run config init --new again later to get the verification URL."
        ),
    }


def _spawn(binary: Path, home: Path) -> _InitProcess:
    process = subprocess.Popen(
        [str(binary), "config", "init", "--new"],
        cwd=str(home),
        env=process_environment(home),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=(os.name == "posix"),
    )
    _write_pidfile(home, process.pid)
    entry = _InitProcess(process=process, started_at=time.monotonic())
    entry.reader = threading.Thread(target=_read_output, args=(entry,), daemon=True)
    entry.reader.start()
    return entry


def _read_output(entry: _InitProcess) -> None:
    stream = entry.process.stdout
    if stream is None:
        return
    for line in stream:
        with entry.lock:
            if entry.output_chars < _MAX_OUTPUT_CHARS:
                entry.output.append(line)
                entry.output_chars += len(line)
            if entry.verification_url is None:
                match = _URL_PATTERN.search(line)
                if match:
                    entry.verification_url = match.group(0).rstrip(".,;)")


def _wait_for_url(entry: _InitProcess) -> str | None:
    deadline = time.monotonic() + _WAIT_FOR_URL_SECONDS
    while time.monotonic() < deadline:
        with entry.lock:
            if entry.verification_url:
                return entry.verification_url
        if entry.process.poll() is not None:
            break
        time.sleep(0.2)
    with entry.lock:
        return entry.verification_url


def _output_tail(entry: _InitProcess) -> str:
    with entry.lock:
        return "".join(entry.output)[-800:].strip() or " (No output)"


def _failed(detail: str) -> dict[str, object]:
    return {"status": "failed", "detail": detail}


def _terminate(entry: _InitProcess) -> None:
    if entry.process.poll() is not None:
        return
    _kill_pid(entry.process.pid)
    with contextlib.suppress(Exception):
        entry.process.wait(timeout=5)


def _pidfile(home: Path) -> Path:
    tmp = home / "tmp"
    tmp.mkdir(exist_ok=True)
    return tmp / _PIDFILE_NAME


def _write_pidfile(home: Path, pid: int) -> None:
    with contextlib.suppress(OSError):
        _pidfile(home).write_text(str(pid), encoding="utf-8")


def _remove_pidfile(home: Path) -> None:
    with contextlib.suppress(OSError):
        _pidfile(home).unlink(missing_ok=True)


def _kill_stale_pidfile(home: Path) -> None:
    """After a restart use the recorded PID to clean up the previous setup process."""

    try:
        pid = int(_pidfile(home).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return
    _kill_pid(pid)
    _remove_pidfile(home)


def _kill_pid(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "posix":
        try:
            os.killpg(pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError):
            pass
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL if os.name == "posix" else signal.SIGTERM)
