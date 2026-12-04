#!/usr/bin/env bash
# DMG do Mac, a partir de "dist/Price Monitor.app" do PyInstaller:
#   bash packaging/build_dmg.sh 0.1.0
# Sem assinatura da Apple: só a ad-hoc do PyInstaller, que o Apple Silicon exige para abrir.
set -euo pipefail
VERSION="$1"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/dist/Price Monitor.app"
STAGE="$(mktemp -d)"

codesign --verify --deep --strict --verbose=2 "$APP"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"  # arrastar o app para cá instala
hdiutil create -volname "Price Monitor" -srcfolder "$STAGE" -ov -format UDZO \
  "$ROOT/dist/PriceMonitor-$VERSION.dmg"
