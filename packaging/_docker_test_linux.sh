#!/usr/bin/env bash
# Test build_linux.sh inside an x86_64 Ubuntu container. Mount the checkout
# read-write at /work. Packages are copied to /work/packaging/out.
set -e

echo "=========================================="
echo "  Container architecture: $(uname -m)"
echo "=========================================="

echo "==> Installing system dependencies"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq \
  curl wget file software-properties-common \
  ruby ruby-dev build-essential \
  libfuse2 fuse \
  ca-certificates \
  >/dev/null 2>&1 || { echo "Could not install system dependencies"; exit 1; }

echo "==> Installing Python 3.11 (Ubuntu 22.04 ships with Python 3.10)"
add-apt-repository -y ppa:deadsnakes/ppa >/dev/null 2>&1
apt-get update -qq
apt-get install -y -qq python3.11 python3.11-venv python3.11-dev >/dev/null 2>&1
echo "python3.11: $(python3.11 --version 2>&1)"

echo "==> Installing Node.js 20"
curl -fsSL https://deb.nodesource.com/setup_20.x 2>/dev/null | bash - >/dev/null 2>&1
apt-get install -y -qq nodejs >/dev/null 2>&1
echo "node: $(node -v 2>&1), npm: $(npm -v 2>&1)"

echo "==> Installing fpm"
gem install --no-document fpm >/dev/null 2>&1 && echo "fpm: $(fpm --version 2>&1)" || echo "Could not install fpm"

echo "==> Downloading appimagetool"
cd /tmp
wget -q -O appimagetool.AppImage \
  https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-x86_64.AppImage
chmod +x appimagetool.AppImage
# QEMU may lack FUSE. Extract the AppImage and run AppRun directly.
./appimagetool.AppImage --appimage-extract >/dev/null 2>&1 || true
if [ -x /tmp/squashfs-root/AppRun ]; then
  cat > /usr/local/bin/appimagetool <<'WRAP'
#!/bin/sh
exec /tmp/squashfs-root/AppRun "$@"
WRAP
  chmod +x /usr/local/bin/appimagetool
  echo "Using the extracted appimagetool"
else
  cp appimagetool.AppImage /usr/local/bin/appimagetool
  chmod +x /usr/local/bin/appimagetool
  echo "Could not extract appimagetool. Using the original AppImage, which requires FUSE."
fi
cd /work

echo "==> python: $(python3 --version 2>&1)"

echo ""
echo "=========================================="
echo "  Copying sources into the container"
echo "=========================================="
# Build on the container filesystem to avoid Python symlink issues with macOS bind mounts.
rm -rf /build && mkdir -p /build
# Exclude dependencies and artifacts built for the host architecture.
apt-get install -y -qq rsync >/dev/null 2>&1
rsync -a --exclude='.git' --exclude='backend/.venv' \
  --exclude='frontend-enterprise/node_modules' \
  --exclude='packaging/out' --exclude='packaging/build' \
  --exclude='packaging/runtime_dl' --exclude='frontend-enterprise/dist' \
  --exclude='.dev' \
  /work/ /build/
cd /build

echo "==> Installing frontend dependencies and building the console"
( cd frontend-enterprise && npm install >/dev/null 2>&1 && npm run build )
echo "Frontend build ready (x86_64)"

# Set the packaging tools, version, Python interpreter and package index.
export APPIMAGETOOL=/usr/local/bin/appimagetool
export VERSION=0.1.0
ln -sf /usr/bin/python3.11 /usr/local/bin/python 2>/dev/null || true
echo "python -> $(python --version 2>&1)"
mkdir -p /etc/pip
cat > /etc/pip.conf <<'PIPCONF'
[global]
index-url = https://mirrors.aliyun.com/pypi/simple/
timeout = 120
retries = 5
PIPCONF

echo ""
echo "=========================================="
echo "  Running build_linux.sh with the prebuilt frontend"
echo "=========================================="
# Copy any successful builds even if the AppImage step fails under QEMU.
set +e
SKIP_FRONTEND=1 bash packaging/build_linux.sh
BUILD_RC=$?
set -e
echo "build_linux.sh Exit Code: $BUILD_RC"

echo ""
echo "==> Copying packages to /work/packaging/out"
mkdir -p /work/packaging/out
cp -f packaging/out/StaffDeck-linux-x86_64.deb /work/packaging/out/ 2>/dev/null && echo "✓ Copied Debian package" || echo "✗ Debian package missing"
cp -f packaging/out/StaffDeck-linux-x86_64.AppImage /work/packaging/out/ 2>/dev/null && echo "✓ Copied AppImage" || echo "✗ AppImage missing; check FUSE support in the container"
ls -lh /work/packaging/out/StaffDeck-linux-x86_64.* 2>/dev/null || echo "No Linux packages found."
