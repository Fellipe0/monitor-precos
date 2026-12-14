#!/usr/bin/env bash
# CI: abre o app empacotado e confere que ele sobe de verdade: banco migrado, /health ok, página
# inicial, tela Aparelhos (com o QR code e o que o app do celular precisa), Chromium baixado e janela ainda
# aberta no fim. Depois fecha o app e confere o modo servidor (--servidor, sem janela).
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
# Celular: criptografia, QR code, notificação e conexão direta (bibliotecas nativas no pacote).
mobile="$(curl -fsS "$URL/mobile/selftest")" || fail "/mobile/selftest não respondeu"
grep -q '"ok":true' <<<"$mobile" || fail "app do celular sem o que precisa: $mobile"
page="$(curl -fsS "$URL/devices")" || fail "tela Aparelhos não abriu"
grep -q "Adicionar aparelho" <<<"$page" || fail "tela Aparelhos sem o botão Adicionar aparelho"
voos="$(curl -fsS "$URL/voos")" || fail "aba Voos não abriu"
grep -q "Monitorar um voo" <<<"$voos" || fail "aba Voos sem o formulário"
aeroportos="$(curl -fsS "$URL/voos/aeroportos?q=guarulhos")" || fail "busca de aeroportos não respondeu"
grep -q "GRU" <<<"$aeroportos" || fail "lista de aeroportos fora do app instalado"
qr="$(curl -fsS -X POST "$URL/mobile/pair")" || fail "Adicionar aparelho não respondeu"
grep -q "<svg" <<<"$qr" || fail "Adicionar aparelho sem QR code"

for _ in $(seq 300); do
  grep -q "Chromium pronto" "$LOG" 2>/dev/null && break
  grep -q "Chromium falhou\|baixar o Chromium" "$LOG" 2>/dev/null && break
  sleep 1
done
grep -q "Chromium pronto" "$LOG" || fail "Chromium não foi baixado"
kill -0 $PID 2>/dev/null || fail "a janela fechou"
kill $PID 2>/dev/null
wait $PID 2>/dev/null

# Modo servidor: o mesmo executável, sem janela, sobe o monitor e a sincronização.
"$APP" --servidor &
PID=$!
for _ in $(seq 120); do
  kill -0 $PID 2>/dev/null || fail "o modo servidor fechou sozinho"
  curl -fsS "$URL/health" >/dev/null 2>&1 && grep -q "Modo servidor" "$LOG" 2>/dev/null && break
  sleep 1
done
grep -q "Modo servidor" "$LOG" || fail "modo servidor não subiu"
devices="$(curl -fsS "$URL/devices")" || fail "tela Aparelhos não respondeu no modo servidor"
grep -q "Aparelhos" <<<"$devices" || fail "tela Aparelhos não abriu no modo servidor"
echo "OK: app abriu, respondeu, passou no teste do celular, baixou o Chromium e roda como servidor"
