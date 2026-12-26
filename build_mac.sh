#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "[1/4] Ensuring PyInstaller is installed..."
if ! python3 -m PyInstaller --version >/dev/null 2>&1; then
    python3 -m pip install pyinstaller
fi

echo "[2/4] Building dist/SDCardOrganizer.app ..."
python3 -m PyInstaller --noconfirm --clean --onedir --windowed --name SDCardOrganizer main.py

echo "[3/4] Applying ad-hoc code signature..."
codesign --force --deep --sign - dist/SDCardOrganizer.app
codesign --verify --deep --verbose=2 dist/SDCardOrganizer.app

echo "[4/4] Archiving dist/SDCardOrganizer-macOS.zip ..."
cd dist
rm -f SDCardOrganizer-macOS.zip
ditto -c -k --sequesterRsrc --keepParent SDCardOrganizer.app SDCardOrganizer-macOS.zip

echo "Build complete: $(pwd)/SDCardOrganizer-macOS.zip"
