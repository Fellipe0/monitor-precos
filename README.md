# Price Monitor

Monitor de preços pessoal que roda no seu PC. Você cola o link de um produto, o app procura o
mesmo item em lojas confiáveis (Amazon, Mercado Livre, Magalu, Kabum, Casas Bahia), calcula um
preço de referência e avisa com uma notificação do Windows quando alguma loja fica abaixo dele.
Você compra por conta própria e marca o produto como **comprado**.

É um app do Windows com janela própria (atalho "Price Monitor" no menu Iniciar). O monitor roda
**só enquanto o app está aberto**: fechar a janela para as verificações e os alertas. Aceita
conexões só do próprio PC e custa R$ 0.
Detalhes de funcionamento: [docs/ARQUITETURA.md](docs/ARQUITETURA.md).

## Duas formas de rodar

- **Uso real: nativo no Windows.** É assim que a janela do app e a notificação com o botão
  "Abrir loja" funcionam.
- **Desenvolvimento: Docker.** Ambiente pronto (Python 3.12, uv, Chromium), código com
  auto-reload e banco próprio, separado do banco real. Dentro do Docker o alerta só aparece no
  log e na página do produto.

## Desenvolvimento com Docker

Requer Docker Desktop.

```powershell
docker compose up --build
```

Abra `http://127.0.0.1:8765`. Edições em `app/` recarregam o servidor sozinhas.

Testes e lint:

```powershell
docker compose run --rm app uv run pytest
```

```powershell
docker compose run --rm app uv run ruff check .
```

Outras coisas úteis:

- Banco do container: volume `pm-data`. Para zerar: `docker compose down -v` (apaga os dados de
  desenvolvimento).
- Se o app nativo já estiver usando a porta 8765, suba o de desenvolvimento em outra:
  `$env:DEV_PORT=8766; docker compose up`.
- O container lê o mesmo `.env`. Cuidado com o Mercado Livre: o refresh token só vale uma vez,
  então o container e o app nativo usando a mesma credencial se atrapalham. Use credenciais do
  ML em um dos dois só.
- Depois de mudar dependências no `pyproject.toml`: `docker compose run --rm app uv lock` e
  `docker compose build`.

## Instalação no Windows (uso real)

1. Instale o [uv](https://docs.astral.sh/uv/) e, na pasta do projeto:

   ```powershell
   uv sync
   ```

   O Chromium vai para dentro do `.venv` (o app procura lá), não para o `AppData`:

   ```powershell
   $env:PLAYWRIGHT_BROWSERS_PATH="0"; uv run playwright install chromium
   ```

2. Copie `.env.example` para `.env` e preencha as chaves da SerpApi e do Mercado Livre (as duas
   são opcionais; sem elas o app só monitora o link que você cadastrou).

   ```powershell
   Copy-Item .env.example .env
   ```

3. Crie o atalho **Price Monitor** no menu Iniciar e na área de trabalho:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
   ```

4. Abra o **Price Monitor** pelo menu Iniciar. Para deixar na barra de tarefas: clique com o
   botão direito no atalho do menu Iniciar → **Fixar na barra de tarefas**.

Como funciona:

- O app (`pythonw -m app.desktop`) abre uma janela com o WebView2 do Windows e roda o monitor
  dentro dela. Ao abrir, cria/atualiza o banco sozinho.
- Fechar a janela para o monitor. Ao abrir de novo, se passou da hora da verificação (6h), ela
  roda 1 minuto depois.
- Abrir o atalho com o app já aberto só avisa: há um monitor por vez.
- Os links "Abrir loja" abrem no seu navegador, onde você compra.

Para rodar só o servidor, sem janela e com logs no console (útil para desenvolver):
`scripts\run.bat` (ou `uv run price-monitor`, depois de `uv run alembic upgrade head`). Aí as
telas ficam em `http://127.0.0.1:8765`, e o app, se aberto, só mostra esse servidor.

Logs: `data\logs\app.log`. Banco: `data\monitor.db`.

Para testar a notificação: coloque `DEBUG=true` no `.env`, reinicie e rode

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8765/debug/test-notification
```

### Desinstalar

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
```

Remove os atalhos. A pasta `data\` (banco e logs) fica; apague à mão se quiser.

## Chaves de API

### SerpApi (Google Shopping)

Crie uma conta grátis em serpapi.com (250 buscas/mês) e coloque a chave em `SERPAPI_KEY`. Cada
produto gasta 2 buscas no cadastro e 2 por semana; o app para em `SERPAPI_MONTHLY_LIMIT` (240).
O uso do mês aparece no topo da tela.

### Como criar o app no Mercado Livre e obter o refresh token

1. Entre em `https://developers.mercadolivre.com.br`, vá em **Minhas aplicações** e crie uma
   aplicação. Em **URI de redirect**, coloque uma URL https sua (ex.: `https://localhost/`; ela
   só precisa receber o código na barra de endereço).
2. Marque o escopo `offline_access` (é ele que dá o refresh token) e `read`.
3. Anote o **Client ID** e o **Client Secret**.
4. No navegador, abra (troque `CLIENT_ID` e a URI de redirect):

   `https://auth.mercadolivre.com.br/authorization?response_type=code&client_id=CLIENT_ID&redirect_uri=https://localhost/`

   Autorize. O navegador vai para a URI de redirect com `?code=TG-...` no endereço. Copie o código
   (ele vence em poucos minutos).
5. Troque o código pelo refresh token:

   ```powershell
   Invoke-RestMethod -Method Post https://api.mercadolibre.com/oauth/token -Body @{grant_type="authorization_code"; client_id="CLIENT_ID"; client_secret="CLIENT_SECRET"; code="TG-..."; redirect_uri="https://localhost/"}
   ```

6. Coloque `ML_CLIENT_ID`, `ML_CLIENT_SECRET` e o `refresh_token` da resposta em
   `ML_REFRESH_TOKEN` no `.env`.

Daí em diante o app renova sozinho e guarda o token novo em `data\ml_token.json`. Se aparecer
"O Mercado Livre recusou o refresh token" no log, repita os passos 4 a 6 e apague
`data\ml_token.json`. Os passos seguem a documentação do ML conhecida até 2025; a página de
desenvolvedores não pôde ser conferida em 2026-11-29.

## Testes

```powershell
uv run pytest
```

```powershell
uv run ruff check .
```

Os testes não acessam a rede: usam páginas salvas em `tests/fixtures/` e APIs simuladas. Para
baixar de novo as páginas reais (quando uma loja mudar o layout), edite
`tests/fixtures/html/real/urls.txt` e rode:

```powershell
uv run python scripts/refresh_fixtures.py
```

## Estrutura

```text
app/
  main.py, desktop.py (janela), config.py, db.py, models.py, money.py, scheduler.py
  services/   preview, discovery, matching, pricing, monitor, notifier
  sources/    fetcher, generic_jsonld, serpapi_shopping, mercadolivre, stores/amazon
  web/        routes.py, templates/, static/ (app.css, htmx.min.js)
migrations/   Alembic
scripts/      run.bat, install.ps1, uninstall.ps1, seed_stores.py,
              refresh_fixtures.py
tests/        pytest + fixtures
docs/         ARQUITETURA.md
```
