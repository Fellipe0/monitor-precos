#!/usr/bin/env bash
# CI: abre o app empacotado e confere que ele sobe de verdade: banco migrado, /health ok, página
# inicial, Chromium baixado e janela ainda aberta no fim. Depois fecha o app.
#   bash packaging/smoke_test.sh <executável> <pasta de dados do app>
set -uo pipefail
APP="$1"
LOG="$2/logs/app.log"
URL="http://127.0.0.1:8765"

fail() {
  echo "FALHOU: $1"
  [ -f "$LOG" ] && cat "$LOG"
  exit 1
}

"$APP" &
PID=$!
trap 'kill $PID 2>/dev/null' EXIT

for _ in $(seq 120); do
  kill -0 $PID 2>/dev/null || fail "o app fechou sozinho"
  curl -fsS "$URL/health" >/dev/null 2>&1 && break
  sleep 1
done
# Resposta inteira numa variável antes do grep: com `curl | grep -q`, o grep sai ao achar o texto,
# o curl falha ao escrever o resto ("Failed writing body") e o pipefail derruba o teste.
health="$(curl -fsS "$URL/health")" || fail "/health não respondeu"
grep -q '"status":"ok"' <<<"$health" || fail "/health não respondeu ok"
home="$(curl -fsS "$URL/")" || fail "página inicial não respondeu"
grep -q "Price Monitor" <<<"$home" || fail "página inicial não abriu"

for _ in $(seq 300); do
  grep -q "Chromium pronto" "$LOG" 2>/dev/null && break
  grep -q "Chromium falhou\|baixar o Chromium" "$LOG" 2>/dev/null && break
  sleep 1
done
grep -q "Chromium pronto" "$LOG" || fail "Chromium não foi baixado"
kill -0 $PID 2>/dev/null || fail "a janela fechou"
echo "OK: app abriu, respondeu e baixou o Chromium"
