#!/bin/bash
# Сборка Punto Avix.app на этом Mac (то же делает GitHub Actions: .github/workflows/build.yml).
set -e
cd "$(dirname "$0")"
echo "== Punto Avix: сборка приложения =="
if ! xcode-select -p >/dev/null 2>&1; then
  echo "Установите Command Line Tools: xcode-select --install"
  read -r -p "Нажмите Enter после установки..."
fi
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
ICON=()
[ -f icon.icns ] && ICON=(--icon icon.icns)
python -m PyInstaller --noconfirm --clean --windowed \
  --name "Punto Avix" \
  --osx-bundle-identifier "org.avix.punto" \
  --add-data "model.json.gz:." \
  --collect-all rumps \
  --hidden-import AppKit --hidden-import Quartz \
  "${ICON[@]}" \
  punto_avix.py
PLIST="dist/Punto Avix.app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :LSUIElement bool true" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSHumanReadableCopyright string 'Punto Avix — MIT'" "$PLIST" 2>/dev/null || true
codesign --force --deep --sign - "dist/Punto Avix.app"
echo
echo "Готово: dist/Punto Avix.app — перетащите в «Программы»."
[ -n "${CI:-}" ] || open dist