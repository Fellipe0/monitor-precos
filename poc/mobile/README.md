# Prova de conceito: app de celular

Descartável. Mede, no celular de verdade e no 4G, se o caminho escolhido funciona antes de
construir o app: pareamento por QR code, conexão direta PC ↔ celular (WebRTC) combinada pelos
relays públicos do Nostr, "caixa postal" cifrada quando a conexão direta não abre, aviso de PC
desligado e notificação (Web Push) enviada direto pelo PC. Nenhum servidor nem conta do projeto.

- `pc.py`: o lado do PC (Python, dependências no cabeçalho, o `uv` instala sozinho).
- `src/main.js` + `web/`: o app do celular (PWA). Publicado em
  <https://fellipe0.github.io/monitor-precos/poc/> pelo workflow `poc-mobile-pages.yml`.
- `relay_local.py` + `e2e_local.cjs`: teste de ponta a ponta sem internet (relay em 127.0.0.1).

## Rodar no Windows

1. Instale o uv (uma vez), no PowerShell:
   `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
2. Com o Price Monitor aberto ou não (o banco é copiado, nunca alterado):

   ```powershell
   uv run https://raw.githubusercontent.com/Fellipe0/monitor-precos/main/poc/mobile/pc.py --db "$env:LOCALAPPDATA\PriceMonitor\monitor.db"
   ```

   Sem `--db` (ou com `--demo`), usa dois produtos de demonstração. O Windows pode perguntar
   se o Python pode usar a rede: permita em redes privadas.
3. O QR code abre numa janela. As chaves ficam em `%USERPROFILE%\.price-monitor-poc`.

## No celular

- **iPhone:** abra o link no Safari → Compartilhar → Adicionar à Tela de Início → abra pelo
  ícone → "Ler QR code". Notificação só funciona assim (iOS 16.4+).
- **Android:** abra o link no Chrome → "Ler QR code" (instalar é opcional).

O quadro "Diagnóstico" mostra o tempo de cada etapa e o caminho da conexão (`host`/`srflx` =
direto; se não abrir, "usando a caixa postal").

## Teste local (sem internet)

```bash
cd poc/mobile && npm ci && npm run build
python relay_local.py 7447 &
(cd web && python -m http.server 8099 --bind 127.0.0.1 &)
uv run pc.py --demo --relay ws://127.0.0.1:7447 --app-url http://127.0.0.1:8099/ --state /tmp/pm-poc
node e2e_local.cjs "<link que o pc.py mostrou>"
```
