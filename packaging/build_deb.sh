#!/usr/bin/env bash
# .deb do Linux (Debian 12 ou mais novo, amd64), a partir de dist/price-monitor do PyInstaller:
#   bash packaging/build_deb.sh 0.1.0
# O app vai para /opt/price-monitor, com o comando price-monitor e o atalho no menu.
set -euo pipefail
VERSION="$1"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PKG="$(mktemp -d)/price-monitor"

# Janela (Qt, que vai dentro do pacote), Chromium do Playwright e notify-send. Debian 13 trocou
# alguns nomes (sufixo t64), por isso as alternativas. libatomic1: o node do Playwright, que
# baixa o Chromium. libstdc++6: o spec não embute a do build.
DEPENDS=(
  libnotify-bin libatomic1 libstdc++6
  libegl1 libgl1 libfontconfig1 libdbus-1-3 "libglib2.0-0 | libglib2.0-0t64"
  libx11-xcb1 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-image0
  libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 libxcb-randr0 libxcb-xinerama0
  libnss3 libnspr4 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libxtst6 libxkbfile1
  libgbm1 libdrm2 libpango-1.0-0 libcairo2 "libasound2 | libasound2t64"
  "libatk1.0-0 | libatk1.0-0t64" "libatk-bridge2.0-0 | libatk-bridge2.0-0t64"
  "libatspi2.0-0 | libatspi2.0-0t64" "libcups2 | libcups2t64"
)

mkdir -p "$PKG/DEBIAN" "$PKG/opt" "$PKG/usr/bin" "$PKG/usr/share/applications" \
  "$PKG/usr/share/icons/hicolor/256x256/apps"
cp -a "$ROOT/dist/price-monitor" "$PKG/opt/price-monitor"
ln -s /opt/price-monitor/price-monitor "$PKG/usr/bin/price-monitor"
cp "$ROOT/app/web/static/icon.png" "$PKG/usr/share/icons/hicolor/256x256/apps/price-monitor.png"

cat > "$PKG/usr/share/applications/price-monitor.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Price Monitor
Comment=Monitor de preços
Exec=price-monitor
Icon=price-monitor
Terminal=false
Categories=Utility;
StartupWMClass=price-monitor
DESKTOP

cat > "$PKG/DEBIAN/control" <<CONTROL
Package: price-monitor
Version: $VERSION
Section: utils
Priority: optional
Architecture: amd64
Maintainer: Price Monitor <noreply@github.com>
Homepage: https://github.com/Fellipe0/monitor-precos
Installed-Size: $(du -sk "$PKG" | cut -f1)
Depends: $(IFS=,; echo "${DEPENDS[*]}" | sed 's/,/, /g')
Description: Monitor de preços local
 Acompanha o preço de produtos em várias lojas e avisa quando algum fica
 abaixo do valor médio. Roda só no seu computador, com janela própria.
CONTROL

dpkg-deb --build --root-owner-group -Zzstd "$PKG" "$ROOT/dist/price-monitor_${VERSION}_amd64.deb"
