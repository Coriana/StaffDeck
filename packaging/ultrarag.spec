# packaging/ultrarag.spec
# Run: cd backend && pyinstaller ../packaging/ultrarag.spec --noconfirm
import os
import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

BACKEND = Path.cwd()  # Run PyInstaller from backend/.
REPO = BACKEND.parent
# collect_submodules/data_files run before Analysis applies pathex. Resolve the
# CLI and framework from THIS checkout even when another editable tree exists.
sys.path[:0] = [str(BACKEND), str(BACKEND / "src")]
DIST = REPO / "frontend-enterprise" / "dist"
ASSETS = REPO / "packaging" / "assets"
ICNS = ASSETS / "staffdeck.icns"
ICO = ASSETS / "staffdeck.ico"
assert DIST.exists(), "Build front-end first: npm --prefix frontend-enterprise run build"

RAW_VERSION = os.environ.get("VERSION", "0.1.0").strip() or "0.1.0"
if not re.fullmatch(
    r"[vV]?\d+(?:\.\d+)*(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?",
    RAW_VERSION,
):
    raise ValueError(f"VERSION must be a valid StaffDeck version, got: {RAW_VERSION!r}")
BUNDLE_VERSION = RAW_VERSION[1:] if RAW_VERSION[:1].lower() == "v" else RAW_VERSION
VERSION_FILE = REPO / "packaging" / "build" / "staffdeck-version.txt"
VERSION_FILE.parent.mkdir(parents=True, exist_ok=True)
VERSION_FILE.write_text(BUNDLE_VERSION + "\n", encoding="utf-8")

# Windows uses an .ico file. The macOS bundle sets its .icns icon below.
_exe_icon = None
if sys.platform == "win32" and ICO.exists():
    _exe_icon = str(ICO)

datas = [
    (str(DIST), "frontend-enterprise/dist"),
    (str(VERSION_FILE), "."),
    (str(REPO / "CLI.md"), "."),
    (str(REPO / "LICENSE"), "licenses/StaffDeck"),
    (str(ASSETS / "staffdeck.png"), "packaging/assets"),
    (str(BACKEND / "app" / "llm" / "prompts"), "app/llm/prompts"),
    (str(BACKEND / "app" / "db" / "seed_fixtures"), "app/db/seed_fixtures"),
    (str(BACKEND / "mock_servers"), "mock_servers"),
] + collect_data_files("tzdata") + copy_metadata("lark-channel-sdk")
datas += collect_data_files("staffdeck")

if (REPO / "distribution" / "manifest.json").is_file():
    assert (REPO / "harness-engine" / "apps" / "cli" / "lib" / "bin.js").is_file(), "Run prepare.py to build Harness v3 before packaging."
    datas += [(str(REPO / "distribution"), "distribution")]
    # Node packages are staged after freezing: preserve pnpm links and avoid
    # treating optional provider executables as Python framework binaries.
    if (REPO / "frontend-business" / "dist").is_dir():
        datas.append((str(REPO / "frontend-business" / "dist"), "frontend-business/dist"))

hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("sqlmodel")
    + collect_submodules("lark_channel")
    + collect_submodules("app")
    # Harness v3 pluggable runtime (admin API is mounted by default; the Node
    # engine itself is an external checkout selected by HARNESS_V3_ROOT).
    + collect_submodules("staffdeck_harness")
    + collect_submodules("staffdeck")
    + collect_submodules("mcp", filter=lambda name: not name.startswith(("mcp.cli", "mcp.__main__")))
    + [
        # Uvicorn loads single_port_app:app by name at runtime.
        "single_port_app",
        "feishu_connector_worker",
        "app.channels.feishu_runtime",
        "cryptography", "certifi", "python_multipart", "docx", "pypdf", "bs4", "openai",
        "anthropic",
        # Dependencies imported dynamically by the web framework.
        "pydantic", "pydantic_settings", "pydantic.deprecated.decorator",
        "starlette", "anyio", "email_validator", "sqlalchemy",
        # The channel adapter imports these dependencies on first use.
        "aibot", "websockets", "aiohttp", "pyee", "dotenv",
    ]
)

# The macOS Dock and menu bar integration uses PyObjC.
if (REPO / "distribution" / "manifest.json").is_file():
    import json
    profile = json.loads((REPO / "distribution" / "manifest.json").read_text(encoding="utf-8"))
    for spec in profile.get("assembly", {}).get("extra_modules", []):
        hiddenimports += collect_submodules(spec.split(":")[0].split(".")[0])
    sdk = REPO / "harness-engine" / "python" / "sdk" / "src"
    if sdk.is_dir():
        for module in sdk.iterdir():
            if module.is_dir() and (module / "__init__.py").is_file():
                hiddenimports += collect_submodules(module.name)
if sys.platform == "darwin":
    hiddenimports = hiddenimports + collect_submodules("objc") + [
        "AppKit", "Foundation", "WebKit", "PyObjCTools", "PyObjCTools.AppHelper",
    ]

a = Analysis(
    [str(BACKEND / "desktop_launcher.py")],
    pathex=[str(BACKEND), str(BACKEND / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
# Desktop builds use a GUI launcher that redirects logs to the user data directory.
exe = EXE(pyz, a.scripts, [('X utf8', None, 'OPTION')], exclude_binaries=True, name="staffdeck",
          # Linux users need to run `staffdeck setup` from a headless terminal;
          # macOS/Windows retain their desktop-shell behavior.
          console=sys.platform == "linux", disable_windowed_traceback=False, icon=_exe_icon)
# A separate console executable also works in macOS/Windows GUI releases,
# whose desktop executable has no stdout/stderr console handles.
cli_analysis = Analysis(
    [str(BACKEND / "cli_launcher.py")],
    pathex=[str(BACKEND), str(BACKEND / "src")],
    datas=collect_data_files("staffdeck") + [(str(REPO / "distribution/manifest.json"), "distribution")],
    # `staffdeck serve` dynamically loads the same ASGI app as the desktop
    # launcher. Each executable owns its PYZ, so the console also needs the
    # complete server imports rather than only the HTTP client modules.
    hiddenimports=hiddenimports,
    excludes=["tkinter"],
)
cli_exe = EXE(PYZ(cli_analysis.pure), cli_analysis.scripts, [('X utf8', None, 'OPTION')],
              exclude_binaries=True, name="staffdeck-cli", console=True)
coll = COLLECT(exe, cli_exe, a.binaries, a.datas, cli_analysis.binaries, cli_analysis.datas,
               strip=False, upx=False, name="staffdeck")

# PyInstaller lays out the macOS frameworks. The build script then copies the
# Python and sandbox runtimes to Contents/Resources.
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="StaffDeck.app",
        icon=str(ICNS) if ICNS.exists() else None,
        bundle_identifier="ai.staffdeck.desktop",
        info_plist={
            "CFBundleName": "StaffDeck",
            "CFBundleDisplayName": "StaffDeck",
            # Keep this name in sync with EXE, COLLECT and the packaging scripts.
            "CFBundleExecutable": "staffdeck",
            "CFBundleShortVersionString": BUNDLE_VERSION,
            "CFBundleVersion": BUNDLE_VERSION,
            "CFBundleURLTypes": [
                {
                    "CFBundleURLName": "StaffDeck URL",
                    "CFBundleURLSchemes": ["staffdeck"],
                },
            ],
            "NSHighResolutionCapable": True,
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
            # Allow Dock activation as a regular foreground app.
            "LSBackgroundOnly": False,
            "LSUIElement": False,
        },
    )
