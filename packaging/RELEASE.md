# Build an OSS release

Build from the public repository using `distribution/manifest.json`. A tag
or manual input overrides the version. The source package includes the
runtime and third-party licenses. StaffDeck uses Apache-2.0.

## GitHub Actions

- `oss-checks` verifies the public distribution boundary, upgrades, CLI and
  clean console and Harness builds. Non-draft pull requests also build
  unsigned installers for all four targets. PRs never use signing secrets.
- The release workflow accepts `v*` or numeric tags and `workflow_dispatch`.
  After the same checks it builds macOS arm64 and x86_64, Windows x64 and
  Linux x64. Tags publish installers and the source ZIP to Releases. Manual
  runs upload Actions artifacts only. Merging does not tag or publish.
- Build tools and the main service use Node 22.19.0. Computer Use uses
  Node 24 on macOS and Windows and a native X11 helper on Linux.
- Each build runs `prepare.py --without-backend`. Native scripts install
  the backend and SDK and reuse the console with `SKIP_FRONTEND=1`.
- Test platform components, login, CLI help, employee listing, personal twins
  and local document queries from the installed application. Restart with
  `staffdeck serve` against the same database and check the original credentials.
  Test both DEB and AppImage on Linux.
- On macOS, header checks identify candidates before `file` and `lipo`
  architecture checks. Sign every Mach-O binary. Actions uses system tools to
  create disk images. Manual previews use configured signing and run installation
  checks. Apple notarization runs on tags. macOS and Windows builds use existing
  repository secrets; without them, artifacts remain unsigned.
- On macOS and Windows, choose Computer Use in local personal chat and grant
  access to the target application. macOS also requires Accessibility and
  Screen Recording access. Linux packages support window capture, clicks and
  typing with the current keyboard layout in an X11 desktop session. The
  control is hidden under Wayland and on headless systems.
- The source ZIP uses tracked public files and includes a SHA-256 checksum.
  It excludes local environments, databases, credentials, build caches,
  enterprise-only code and internal build infrastructure.

## Reproduce locally

```sh
corepack enable
python3 prepare.py --no-cli-link
backend/.venv/bin/python -m pip install pytest pytest-asyncio
backend/.venv/bin/python -m pytest backend/tests/test_cli_console.py backend/tests/test_oss_storage_upgrade.py
python3 packaging/source_release.py --version 0.6.0 --output oss-source-output
```

Set `VERSION` and `SKIP_FRONTEND=1`. Run `packaging/build_macos.sh`,
`packaging/build_linux.sh` or `packaging/build_windows.ps1` on the target
platform and architecture. Windows builds need Git and the .NET 10 SDK.
The installer bundles the runtime and checks path length before copying.
Linux builds need `pkg-config`, a C compiler and development libraries for
X11, XComposite, XTest and xkbcommon.
