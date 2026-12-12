#!/usr/bin/env bash
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
VERSION="${VERSION:-0.1.0}"
HOST_ARCH="$(uname -m)"
TARGET_ARCH="${STAFFDECK_MACOS_ARCH:-$HOST_ARCH}"
MAC_SIGN_ID="${MAC_SIGN_ID:-}"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"
NOTARY_KEYCHAIN="${NOTARY_KEYCHAIN:-}"

normalize_arch() {
  case "$1" in
    arm64|aarch64) echo "arm64" ;;
    x86_64|amd64|x64) echo "x86_64" ;;
    *) echo "$1" ;;
  esac
}

HOST_ARCH="$(normalize_arch "$HOST_ARCH")"
ARCH="$(normalize_arch "$TARGET_ARCH")"
case "$ARCH" in
  arm64|x86_64) ;;
  *)
    echo "Unsupported macOS architecture: $ARCH. Use arm64 or x86_64." >&2
    exit 1
    ;;
esac
if [ "$ARCH" != "$HOST_ARCH" ]; then
  echo "Target $ARCH does not match host $HOST_ARCH. Build on a native $ARCH runner." >&2
  exit 1
fi

verify_bundle_arch() {
  local app="$1"
  local checked=0
  local item
  local item_arches
  while IFS= read -r -d '' item; do
    if ! file -b "$item" | grep -q "Mach-O"; then
      continue
    fi
    item_arches="$(lipo -archs "$item")"
    case " $item_arches " in
      *" $ARCH "*) ;;
      *)
        echo "Architecture mismatch: $item supports [$item_arches], expected $ARCH." >&2
        return 1
        ;;
    esac
    checked=$((checked + 1))
  done < <(python3 packaging/macho_candidates.py "$app")
  if [ "$checked" -eq 0 ]; then
    echo "Architecture check failed: no Mach-O files found in $app." >&2
    return 1
  fi
  echo "✓ All $checked Mach-O files support $ARCH"
}

sign_code() {
  local target="$1"
  shift
  if [ -n "$MAC_SIGN_ID" ]; then
    codesign --force --timestamp --options runtime --sign "$MAC_SIGN_ID" "$@" "$target"
  else
    codesign --force --timestamp=none --sign - "$target" 2>/dev/null || true
  fi
}

sign_app_bundle() {
  local app="$1"
  local node_entitlements="$REPO/packaging/macos-node.entitlements"
  if [ "$ARCH" = "x86_64" ]; then
    node_entitlements="$REPO/packaging/macos-intel-node.entitlements"
  fi
  xattr -cr "$app" 2>/dev/null || true
  if [ -n "$MAC_SIGN_ID" ]; then
    echo "Signing with Developer ID"
    while IFS= read -r -d '' item; do
      if ! file -b "$item" | grep -q "Mach-O"; then
        continue
      fi
      case "$item" in
        "$app/Contents/MacOS/staffdeck")
          sign_code "$item" --entitlements "$REPO/packaging/macos-app.entitlements"
          ;;
        "$app/Contents/Resources/sandbox/bin/node")
          sign_code "$item" --entitlements "$node_entitlements"
          ;;
        "$app/Contents/Resources/computer-use/node")
          sign_code "$item" --entitlements "$node_entitlements"
          ;;
        "$app/Contents/Resources/computer-use/"*".app/Contents/"*)
          # The staged helper bundle is already signed and verified.
          ;;
        *) sign_code "$item" ;;
      esac
    done < <(python3 packaging/macho_candidates.py "$app")
    # Bundle signing also signs the main executable.
    sign_code "$app" --entitlements "$REPO/packaging/macos-app.entitlements"
  else
    echo "MAC_SIGN_ID is unset. Using an ad hoc signature."
    find "$app/Contents/Frameworks" -type f -name "*.dylib" 2>/dev/null \
      -exec codesign --force --timestamp=none --sign - {} \; 2>/dev/null || true
    codesign --force --timestamp=none --sign - "$app/Contents/MacOS/staffdeck" 2>/dev/null || true
    sign_code "$app"
  fi
}

echo "==> [1/5] Build Frontend"
if [ "${SKIP_FRONTEND:-0}" = "1" ]; then
  test -f frontend-enterprise/dist/index.html || { echo "Missing prebuilt frontend" >&2; exit 1; }
else
  npm --prefix frontend-enterprise run build
fi

echo "==> [2/5] Prepare the backend environment, dependencies and packaging tools"
cd backend
if [ ! -x ".venv/bin/python" ]; then
  python3 -m venv .venv
  .venv/bin/python -m ensurepip --upgrade 2>/dev/null || true
fi
PYTHON_ARCH="$(normalize_arch "$(.venv/bin/python -c 'import platform; print(platform.machine())')")"
if [ "$PYTHON_ARCH" != "$ARCH" ]; then
  echo "backend/.venv uses $PYTHON_ARCH. Recreate it for $ARCH and try again." >&2
  exit 1
fi
# Reapply the pyproject constraints so reused environments get cryptography/OpenSSL fixes.
DEPS="$(.venv/bin/python -c "import tomllib,pathlib; print(' '.join(tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['dependencies']))")"
if .venv/bin/python -m pip --version >/dev/null 2>&1; then
  .venv/bin/python -m pip install -U pip
  # Expand the generated dependency list as separate arguments.
  # shellcheck disable=SC2086
  .venv/bin/python -m pip install $DEPS "pyinstaller>=6.6.0" "certifi>=2024.2.2"
elif command -v uv >/dev/null 2>&1; then
  # shellcheck disable=SC2086
  VIRTUAL_ENV="$(pwd)/.venv" uv pip install $DEPS "pyinstaller>=6.6.0" "certifi>=2024.2.2"
else
  echo "Cannot install packaging dependencies: neither pip nor uv is available." >&2
  exit 1
fi
# The Dock application and embedded UI require PyObjC.
if ! .venv/bin/python -c "import AppKit, WebKit" >/dev/null 2>&1; then
  if .venv/bin/python -m pip --version >/dev/null 2>&1; then
    .venv/bin/python -m pip install \
      "pyobjc-framework-Cocoa>=10.0" \
      "pyobjc-framework-WebKit>=10.0"
  elif command -v uv >/dev/null 2>&1; then
    VIRTUAL_ENV="$(pwd)/.venv" uv pip install \
      "pyobjc-framework-Cocoa>=10.0" \
      "pyobjc-framework-WebKit>=10.0"
  fi
fi

echo "==> [3/5] Build StaffDeck.app with PyInstaller"
.venv/bin/python ../packaging/distribution/install_dependencies.py
.venv/bin/pyinstaller ../packaging/ultrarag.spec --noconfirm \
  --distpath ../packaging/out --workpath ../packaging/build
cd "$REPO"
APP="packaging/out/StaffDeck.app"
test -d "$APP" || { echo "PyInstaller did not produce $APP"; exit 1; }
python3 packaging/bundle_engine.py "$APP/Contents/Resources/harness-engine"
"$APP/Contents/MacOS/staffdeck" --packaging-smoke
"$APP/Contents/MacOS/staffdeck-cli" --version
"$APP/Contents/MacOS/staffdeck-cli" guide >/dev/null

echo "==> [4/5] Bundle the Python runtime in Contents/Resources/runtime"
# In Contents/MacOS, codesign treats runtime scripts, links and directories as code.
# Under Resources they are sealed as data, so the signed bundle can launch normally.
python3 packaging/fetch_runtime_python.py packaging/runtime_dl --expect-arch "$ARCH"
rm -rf "$APP/Contents/Resources/runtime" "$APP/Contents/MacOS/runtime"
cp -R packaging/runtime_dl/python "$APP/Contents/Resources/runtime"

echo "==> [4b/5] Bundle SRT and Node"
rm -rf packaging/sandbox_runtime "$APP/Contents/Resources/sandbox"
python3 packaging/fetch_sandbox_runtime.py packaging/sandbox_runtime
cp -R packaging/sandbox_runtime "$APP/Contents/Resources/sandbox"
python3 packaging/smoke_sandbox_bundle.py "$APP/Contents/Resources/sandbox"

echo "==> [4c/5] Bundle the Computer Use runtime"
backend/.venv/bin/python packaging/stage_computer_use.py "$APP/Contents/Resources/computer-use" --arch "$ARCH"

echo "==> [5/5] Sign the application and create the DMG"
verify_bundle_arch "$APP"
sign_app_bundle "$APP"

if codesign --verify --deep --strict "$APP" 2>/dev/null; then
  echo "✓ Signature and resource seal verified"
else
  echo "Warning: resource seal verification failed. Finder may not open the application."
fi
# A simple Node startup can pass before V8 allocates compiled-code pages.
for node_runtime in sandbox/bin/node computer-use/node; do
  "$APP/Contents/Resources/$node_runtime" -e '
  function increment(value) { return value + 1 }
  for (let i = 0; i < 100000; i++) {
    if (increment(i) !== i + 1) process.exit(1)
  }
'
done
backend/.venv/bin/python packaging/smoke_sandbox_runtime.py "$APP/Contents/Resources/sandbox"

# Launch the native app on this runner to catch cryptography/OpenSSL ABI mismatches.
bash packaging/smoke_macos_app.sh "$APP"

DMG="packaging/out/StaffDeck-macos-${ARCH}.dmg"
DMG_ROOT="packaging/out/dmg-root"
DMG_BACKGROUND="packaging/build/staffdeck-dmg-background.png"
rm -f "$DMG"
rm -f "packaging/out/rw."*"StaffDeck-macos-${ARCH}.dmg" 2>/dev/null || true
rm -rf "$DMG_ROOT"
mkdir -p "$DMG_ROOT"
ditto "$APP" "$DMG_ROOT/StaffDeck.app"

if [ "${GITHUB_ACTIONS:-}" != "true" ] && command -v create-dmg >/dev/null 2>&1; then
  python3 packaging/make_dmg_background.py "$DMG_BACKGROUND"
  LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8 create-dmg --volname "StaffDeck" \
    --window-pos 120 100 --window-size 840 360 \
    --background "$DMG_BACKGROUND" \
    --icon-size 96 --text-size 13 \
    --icon "StaffDeck.app" 230 180 \
    --hide-extension "StaffDeck.app" \
    --app-drop-link 610 175 \
    --app-drop-link-name "Applications" \
    --volicon "packaging/assets/staffdeck.icns" \
    --no-internet-enable --overwrite \
    "$DMG" "$DMG_ROOT" \
    || { ln -s /Applications "$DMG_ROOT/Applications"; hdiutil create -volname StaffDeck -srcfolder "$DMG_ROOT" -ov -format UDZO "$DMG"; }
else
  ln -s /Applications "$DMG_ROOT/Applications"
  hdiutil create -volname StaffDeck -srcfolder "$DMG_ROOT" -ov -format UDZO "$DMG"
fi
rm -rf "$DMG_ROOT"
rm -f "packaging/out/rw."*"StaffDeck-macos-${ARCH}.dmg" 2>/dev/null || true

if [ -n "$MAC_SIGN_ID" ]; then
  codesign --force --timestamp --sign "$MAC_SIGN_ID" "$DMG"
  codesign --verify --strict "$DMG"
fi

if [ -n "$NOTARY_PROFILE" ]; then
  if [ -z "$MAC_SIGN_ID" ]; then
    echo "NOTARY_PROFILE requires MAC_SIGN_ID." >&2
    exit 1
  fi
  NOTARY_ARGS=(--keychain-profile "$NOTARY_PROFILE")
  if [ -n "$NOTARY_KEYCHAIN" ]; then
    NOTARY_ARGS+=(--keychain "$NOTARY_KEYCHAIN")
  fi
  xcrun notarytool submit "$DMG" "${NOTARY_ARGS[@]}" --wait
  xcrun stapler staple "$DMG"
  xcrun stapler validate "$DMG"
  spctl -a -vvv -t open --context context:primary-signature "$DMG"
fi

echo "built $DMG"
ls -lh "$DMG"
