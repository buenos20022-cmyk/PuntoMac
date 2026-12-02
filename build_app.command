#!/bin/bash
set -e
cd "$(dirname "$0")"

echo "== Punto Mac: сборка приложения =="
if ! xcode-select -p >/dev/null 2>&1; then
  echo "Установи Command Line Tools: xcode-select --install"
  read -r -p "Нажми Enter после установки..."
fi

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

python -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --name "Punto Mac" \
  --osx-bundle-identifier "com.inspired.puntomac" \
  --collect-all wordfreq \
  --collect-all rumps \
  --collect-all pynput \
  --hidden-import AppKit \
  punto_mac.py

echo
echo "Готово: dist/Punto Mac.app"
echo "Перетащи приложение в папку Applications."
open dist
