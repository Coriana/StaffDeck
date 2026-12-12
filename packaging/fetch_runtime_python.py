# packaging/fetch_runtime_python.py
# Usage: python packaging/fetch_runtime_python.py <dest_dir> [--expect-arch arm64|x86_64]
#
# Download an install_only Python build for the target platform and install the
# packages used by general skills. The build scripts copy it into runtime/.
import os
import platform
import subprocess
import sys
import tarfile
import urllib.request
import urllib.error
import time
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

# Pinned standalone release. Check asset availability before updating this and the build docs.
BASE = "https://github.com/astral-sh/python-build-standalone/releases/download/20240415"
ASSETS = {
    ("Darwin", "arm64"): "cpython-3.11.9+20240415-aarch64-apple-darwin-install_only.tar.gz",
    ("Darwin", "x86_64"): "cpython-3.11.9+20240415-x86_64-apple-darwin-install_only.tar.gz",
    ("Linux", "x86_64"): "cpython-3.11.9+20240415-x86_64-unknown-linux-gnu-install_only.tar.gz",
    ("Windows", "AMD64"): "cpython-3.11.9+20240415-x86_64-pc-windows-msvc-install_only.tar.gz",
}
# Bundle Word and Excel support. Larger packages such as pandas are installed on demand.
PRELOAD = ["requests", "httpx", "beautifulsoup4", "lxml", "python-docx",
           "openpyxl", "python-dateutil"]

# Normalize architecture names across Windows, macOS and Linux.
ARCH_ALIASES = {
    "amd64": "x86_64", "x86_64": "x86_64", "x64": "x86_64",
    "arm64": "arm64", "aarch64": "arm64",
}


def _norm_arch(value: str) -> str:
    return ARCH_ALIASES.get(value.lower(), value.lower())


def _machine() -> str:
    machine = platform.machine() or os.environ.get("PROCESSOR_ARCHITECTURE", "")
    if machine:
        return machine
    if platform.system() == "Windows" and sys.maxsize > 2**32:
        return "AMD64"
    return machine


def _download(url: str, destination: Path, *, attempts: int = 5) -> None:
    """Download a release asset with retries for transient GitHub 5xx errors."""
    temporary = destination.with_suffix(destination.suffix + ".part")
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "StaffDeck-runtime-fetch/1.0", "Accept": "application/octet-stream"},
            )
            with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
            temporary.replace(destination)
            return
        except (OSError, urllib.error.HTTPError) as error:
            last_error = error
            temporary.unlink(missing_ok=True)
            if attempt == attempts:
                break
            delay = min(30, 2 ** (attempt - 1))
            print(f"Download attempt {attempt}/{attempts} failed: {error}. Retrying in {delay}s.", file=sys.stderr)
            time.sleep(delay)
    raise RuntimeError(f"Runtime download failed after {attempts} attempts: {url}: {last_error}") from last_error


def main(argv: list[str]) -> int:
    dest = argv[0]
    expect_arch = None
    if "--expect-arch" in argv:
        expect_arch = argv[argv.index("--expect-arch") + 1]

    key = (platform.system(), _machine())
    if key not in ASSETS:
        print(f"Unsupported platform or architecture: {key}", file=sys.stderr)
        return 3
    # Bundled Python must match the architecture of the PyInstaller executable.
    if expect_arch and _norm_arch(expect_arch) != _norm_arch(key[1]):
        print(f"Architecture mismatch: expected {expect_arch}, got {key[1]}", file=sys.stderr)
        return 4

    asset = ASSETS[key]
    dest_dir = Path(dest)
    # Avoid mixing packages from different runtime builds.
    if dest_dir.exists():
        import shutil
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    tgz = dest_dir / asset
    print(f"Download {BASE}/{asset} ...")
    _download(f"{BASE}/{asset}", tgz)
    with tarfile.open(tgz) as tar:
        tar.extractall(dest_dir)
    py = dest_dir / "python" / ("python.exe" if key[0] == "Windows" else "bin/python3")

    # Use the bundled pip to avoid partially upgrading the dependency resolver.
    subprocess.run(
        [
            str(py), "-m", "pip", "install",
            "--no-cache-dir", "--disable-pip-version-check",
            "--timeout", "30", "--retries", "5",
            *PRELOAD,
        ],
        check=True,
    )

    # Verify TLS and document support before shipping the runtime.
    check = subprocess.run(
        [str(py), "-c",
         "import ssl, requests, docx, openpyxl; "
         "print(ssl.get_default_verify_paths().cafile or 'certifi')"],
        capture_output=True, text=True,
    )
    if check.returncode != 0:
        print(f"Bundled Python self-check failed (ssl/requests/docx/openpyxl): {check.stderr}", file=sys.stderr)
        return 5
    print(f"runtime ready at {py} (ssl: {check.stdout.strip()})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
