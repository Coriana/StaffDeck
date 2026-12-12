from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal, cast

from app.harness.errors import HarnessExecutionError


@dataclass(frozen=True)
class SandboxDiagnostics:
    status: str
    code: str | None
    message: str
    remediation: str | None = None
    backend: str | None = None


SandboxNetworkMode = Literal["all", "allowlist", "deny"]


def parse_network_policy(value: object | None) -> SandboxNetworkMode:
    if value is None or str(value).strip() == "":
        return "all"
    normalized = str(value).strip()
    if normalized in {"all", "allowlist", "deny"}:
        return cast(SandboxNetworkMode, normalized)
    raise HarnessExecutionError(
        "SANDBOX_POLICY_INVALID",
        "Could not apply the tenant sandbox network policy. Execution denied.",
    )


def diagnostics() -> SandboxDiagnostics:
    """Explain whether this process can safely start the configured sandbox."""
    backend = available_backend()
    if backend is None:
        return SandboxDiagnostics(
            "unavailable", "SANDBOX_UNAVAILABLE",
            "No SRT or Bubblewrap sandbox runtime was found.",
            "Please repair installation or re-install StaffDeck.",
        )
    report = _environment_diagnostics(backend)
    if sys.platform == "win32" and report.status == "unavailable":
        return SandboxDiagnostics(
            "degraded",
            "SANDBOX_UNSANDBOXED_FALLBACK",
            "The sandbox is unavailable. Execution has fallen back to unsandboxed mode.",
            "High-risk deployment: commands can access host resources with the permissions of the StaffDeck process."
            "For production, configure signed Windows SRT binaries or run StaffDeck in an isolated container or dedicated virtual machine.",
            backend="unsandboxed",
        )
    return report


def _environment_diagnostics(backend: str) -> SandboxDiagnostics:
    if sys.platform.startswith("linux"):
        if backend == "srt" and os.geteuid() == 0:
            return SandboxDiagnostics(
                "unavailable", "SANDBOX_ROOT_USER",
                "StaffDeck is running as root. Linux SRT cannot safely map user IDs.",
                "Restart StaffDeck with a dedicated unprivileged service account, such as staffdeck.",
            )
        userns_clone = _read_int("/proc/sys/kernel/unprivileged_userns_clone")
        max_namespaces = _read_int("/proc/sys/user/max_user_namespaces")
        if userns_clone == 0 or max_namespaces == 0:
            return SandboxDiagnostics(
                "unavailable", "SANDBOX_USERNS_DISABLED",
                "Linux user namespaces are disabled on this host. SRT cannot start.",
                "Set kernel.unprivileged_userns_clone to 1 and "
                "user.max_user_namespaces to a positive value.",
            )
    if sys.platform == "win32" and backend == "srt":
        resolved = resolve_srt()
        if resolved is None or not _windows_srt_ready(*resolved):
            return SandboxDiagnostics(
                "unavailable",
                "SANDBOX_WINDOWS_SETUP_REQUIRED",
                "Windows sandbox initialization failed. The account or WFP may be unconfigured, or Windows Application Control may have rejected Node or SRT.",
                "Verify that node.exe and srt-win.exe have valid Authenticode signatures. Only if the account or WFP is uninitialized, run this command as administrator:"
                f"{windows_install_command()}",
                backend=backend,
            )
    return SandboxDiagnostics("ready", None, f"Sandbox available ({backend}).", backend=backend)


def windows_install_command() -> str:
    resolved = resolve_srt()
    if resolved is None:
        return "Run the StaffDeck installer again to repair the sandbox components."
    node, cli = resolved
    return subprocess.list2cmdline([str(node), str(cli), "windows-install"])


@lru_cache(maxsize=4)
def _windows_srt_ready(node: Path, cli: Path) -> bool:
    """Run SRT initialization once; upstream verifies user credentials and WFP."""
    try:
        with tempfile.TemporaryDirectory(prefix="staffdeck-srt-probe-") as raw_dir:
            settings = Path(raw_dir) / "settings.json"
            settings.write_text(
                json.dumps(
                    {
                        "filesystem": {"denyRead": [], "allowWrite": ["."], "denyWrite": []},
                        "network": {
                            "allowedDomains": [],
                            "deniedDomains": ["*"],
                            "strictAllowlist": True,
                        },
                    }
                ),
                encoding="utf-8",
            )
            completed = subprocess.run(
                [
                    str(node), str(cli), "--settings", str(settings),
                    "-c", "exit 0",
                ],
                # The sandbox account cannot enter the real user's private temp
                # directory. The installed bundle is readable by local Users.
                cwd=node.parent,
                capture_output=True,
                timeout=20,
                check=False,
            )
            return completed.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_backend_usable(backend: str) -> None:
    report = _environment_diagnostics(backend)
    if report.status != "ready":
        detail = report.message + (f" {report.remediation}" if report.remediation else "")
        raise HarnessExecutionError(report.code or "SANDBOX_UNAVAILABLE", detail)


def _read_int(path: str) -> int | None:
    try:
        return int(Path(path).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def available_backend() -> str | None:
    """Return the strongest local process sandbox available on this host."""
    if resolve_srt() is not None:
        return "srt"
    if sys.platform.startswith("linux") and _trusted_executable("bwrap"):
        return "bubblewrap"
    return None


def resolve_srt() -> tuple[Path, Path] | None:
    """Resolve ``(node, cli.js)`` from a reviewed bundle or the host PATH."""
    candidates: list[tuple[Path, Path]] = []
    explicit = os.environ.get("STAFFDECK_SRT_RUNTIME", "").strip()
    if explicit:
        root = Path(explicit).expanduser()
        candidates.append(
            (
                root / "bin" / _node_name(),
                root
                / "node_modules"
                / "@anthropic-ai"
                / "sandbox-runtime"
                / "dist"
                / "cli.js",
            )
        )
    # Source deployments use the same patched, lockfile-backed bundle as
    # packaged applications. It must win over an arbitrary global npm shim.
    source_root = _source_runtime_root()
    candidates.append(
        (
            source_root / "bin" / _node_name(),
            source_root
            / "node_modules"
            / "@anthropic-ai"
            / "sandbox-runtime"
            / "dist"
            / "cli.js",
        )
    )
    try:
        executable = Path(sys.executable).resolve()
        roots = [executable.parent / "sandbox"]
        if sys.platform == "darwin" and executable.parent.name == "MacOS":
            roots.insert(0, executable.parent.parent / "Resources" / "sandbox")
        for root in roots:
            candidates.append(
                (
                    root / "bin" / _node_name(),
                    root
                    / "node_modules"
                    / "@anthropic-ai"
                    / "sandbox-runtime"
                    / "dist"
                    / "cli.js",
                )
            )
    except OSError:
        pass
    allow_global = os.environ.get("STAFFDECK_ALLOW_GLOBAL_SRT", "").strip().lower()
    srt = shutil.which("srt") if allow_global in {"1", "true", "yes", "on"} else None
    node = shutil.which("node") if srt else None
    if srt and node:
        # npm's bin entry is a shim/symlink; resolving it yields the package's
        # actual dist/cli.js entrypoint.
        candidates.append((Path(node), Path(srt).resolve()))
    for node_path, cli_path in candidates:
        if node_path.is_file() and cli_path.is_file() and os.access(node_path, os.X_OK):
            return node_path.resolve(), cli_path.resolve()
    return None


def _node_name() -> str:
    return "node.exe" if sys.platform == "win32" else "node"


def _source_runtime_root() -> Path:
    return Path(__file__).resolve().parents[3] / "packaging" / "sandbox_runtime"


def require_backend() -> str:
    report = diagnostics()
    if report.status != "ready":
        detail = report.message + (f" {report.remediation}" if report.remediation else "")
        raise HarnessExecutionError(report.code or "SANDBOX_UNAVAILABLE", detail)
    backend = available_backend()
    assert backend is not None
    return backend


def _trusted_executable(name: str) -> bool:
    executable = shutil.which(name)
    if not executable:
        return False
    path = Path(executable)
    try:
        return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


__all__ = [
    "SandboxDiagnostics", "available_backend", "diagnostics", "ensure_backend_usable",
    "parse_network_policy", "require_backend", "resolve_srt", "windows_install_command",
]
