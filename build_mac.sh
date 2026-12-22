#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "[1/3] Ensuring PyInstaller is installed..."
if ! python3 -m PyInstaller --version >/dev/null 2>&1; then
    python3 -m pip install pyinstaller
fi

echo "[2/3] Building dist/SDCardOrganizer.app ..."
python3 -m PyInstaller --noconfirm --clean --onedir --windowed --name SDCardOrganizer main.py

echo "[3/3] Archiving dist/SDCardOrganizer-macOS.zip ..."
cd dist
rm -f SDCardOrganizer-macOS.zip
ditto -c -k --sequesterRsrc --keepParent SDCardOrganizer.app SDCardOrganizer-macOS.zip

echo "Build complete: $(pwd)/SDCardOrganizer-macOS.zip"
