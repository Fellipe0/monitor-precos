# Arquitetura do Price Monitor

Monitor de preços pessoal. É um app do Windows com janela própria e custa R$ 0. O monitor roda
só enquanto o app está aberto. Não tem login: aceita conexões apenas do próprio PC.

## Fluxo do produto

1. O usuário cola o link de um produto. O app mostra um preview (nome, imagem, preço, loja).
2. "Monitorar" salva o produto e a oferta de origem (confirmada).
3. Em segundo plano, o app busca o mesmo produto nas lojas aprovadas (Amazon, Mercado Livre,
   Magalu, Kabum, Casas Bahia) e calcula o preço de referência.
4. Ofertas duvidosas aparecem para o usuário aprovar ou rejeitar.
5. A cada 6h, com o app aberto, ele relê o preço de cada oferta e guarda o histórico.
6. Se alguma loja ficar X% abaixo da referência (padrão 5%), chega uma notificação do Windows
   com o botão "Abrir loja".
7. O usuário compra por conta própria e marca o produto como **comprado**: o monitoramento
   termina e o histórico fica.

## Onde roda

| Uso | Como | Notificação |
|---|---|---|
| Real (dia a dia) | Nativo no Windows: atalho "Price Monitor" → `pythonw -m app.desktop` no `.venv` | Toast do Windows (`win11toast`) |
| Desenvolvimento | `docker compose up`: Python 3.12 + uv + Chromium, código montado com auto-reload, banco próprio no volume `pm-data` | Só log e tabela `alerts` (container Linux não mostra toast) |

**App do Windows** (`app/desktop.py`): ao abrir, roda as migrations, sobe o servidor FastAPI e o
agendador numa thread do próprio processo e mostra as telas numa janela pywebview (WebView2 do
Windows). Quando a janela fecha, o servidor e o agendador param: o monitor só funciona com o app
aberto. Um mutex do Windows impede dois apps abertos ao mesmo tempo. Se já houver um servidor no
ar (ex.: `scripts\run.bat`), a janela só mostra esse servidor. Links `target=_blank` ("Abrir
loja") abrem no navegador padrão; `file://` é bloqueado na janela.

No container o uvicorn ouve em `0.0.0.0` (exigência do Docker), mas a porta é publicada só em
`127.0.0.1` do host. A config só aceita `0.0.0.0` quando existe `/.dockerenv`.

**Python e Chromium fora do `AppData`:** o app Claude (de onde o ambiente foi criado) é
empacotado, e o Windows desvia as gravações dele em `AppData`. Por isso o Python 3.12 do uv
ficou em `%USERPROFILE%\.uv\python` (`UV_PYTHON_INSTALL_DIR`) e o Chromium do Playwright
dentro do `.venv` (`PLAYWRIGHT_BROWSERS_PATH=0`, padrão do app fora do Docker).

## Stack

Python 3.12 + uv · FastAPI + Uvicorn · Jinja2 + HTMX (servido de `static/`, sem CDN) ·
SQLite + SQLModel + Alembic · httpx + extruct + selectolax (lexbor), Playwright como plano B ·
APScheduler (threads) · win11toast · pydantic-settings · rapidfuzz · pytest + ruff.

## Modelo de dados

Dinheiro sempre em `Decimal`, guardado como texto exato (`DecimalText`): o SQLite guardaria
`NUMERIC` como float. Datas em UTC com fuso.

```text
stores          id, slug, name, domain, enabled, adapter
products        id, title, brand, model, gtin, image_url, source_url,
                status (monitoring | purchased | archived),
                reference_price, reference_updated_at,
                alert_threshold_pct (padrão 5), created_at, purchased_at
offers          id, product_id, store_id, url (única por produto), title, seller_name,
                condition (new | used | refurbished),
                match_status (auto | pending | confirmed | rejected),
                match_score, is_active, last_price, last_checked_at, last_error,
                consecutive_failures
price_snapshots id, offer_id, price_cash, price_card, in_stock, captured_at
alerts          id, product_id, offer_id, price, reference_price, sent_at
api_usage       id, provider, year_month, count   (único por provider + mês)
```

`offers.consecutive_failures` não estava no desenho original: é o contador para desativar uma
oferta após 5 falhas seguidas.

`stores.adapter` diz qual leitor usar: `generic_jsonld`, `mercadolivre` ou um módulo em
`app/sources/stores/` (hoje: `amazon`). O seed mantém o `adapter` igual ao código a cada subida
e nunca mexe em `enabled`.

Fora do banco, em `data/`: `scheduler_state.json` (última verificação geral e última
redescoberta) e `ml_token.json` (refresh token atual do Mercado Livre).

## Regras

**Preço de referência** (`app/services/pricing.py`)

- Base: último `price_cash` de cada oferta `auto`/`confirmed`, ativa, nova, em estoque e
  verificada nos últimos 7 dias.
- Com 4 preços ou mais, tira os que ficam fora de Q1 − 1,5·IQR … Q3 + 1,5·IQR.
- Com 3 preços válidos ou mais: mediana.
- Com menos de 3: mediana dos snapshots em estoque das ofertas válidas nos últimos 30 dias.
- Sem dados: sem referência, sem alerta.
- Recalculada no cadastro, quando o usuário confirma/rejeita uma oferta e na redescoberta
  semanal.

**Alerta** (`app/services/monitor.py`)

- Dispara quando `preço à vista ≤ referência × (1 − X/100)`, a oferta é `auto` ou `confirmed`,
  está em estoque e o produto está `monitoring`.
- Sem alerta repetido: a mesma oferta só alerta de novo depois de 24h ou se o preço cair abaixo
  do último alerta.
- O alerta é gravado em `alerts` antes de avisar; se o toast falhar, o registro fica.

**Comparação de produtos** (`app/services/matching.py`)

1. GTIN igual nos dois: `auto` (score 1,0). GTIN diferente nos dois: `rejected`.
2. Candidato que não é novo: `rejected`.
3. Atributo-chave conflitante: `rejected`. Atributos: capacidade (maior GB/TB do título),
   voltagem (110 = 127; bivolt), cor (inglês vira português), versão
   (pro/max/plus/mini/ultra/lite/slim/air), quantidade/kit, usado/recondicionado/vitrine.
4. Similaridade `token_set_ratio` dos títulos limpos, com peso para marca (30%) e modelo (30%).
5. Score ≥ 0,85 → `auto`; 0,60–0,85 → `pending`; abaixo → `rejected` (limiares no `.env`).

## Fontes de dados

**Páginas das lojas** (`app/sources/fetcher.py`, `generic_jsonld.py`, `stores/`)

- httpx primeiro (timeout 15s, headers de navegador). Se vier 403/429/503, página de bloqueio ou
  HTML sem dados de produto, abre o Chromium headless do Playwright.
- Toda URL é validada contra SSRF: só `http`/`https`, host resolvido precisa ser IP público.
  Vale também para cada redirecionamento (hook do httpx) e para cada requisição do navegador.
- No máximo 1 requisição a cada `REQUEST_MIN_DELAY_SECONDS` (+0–2s aleatórios) por domínio.
- O leitor genérico lê schema.org Product/Offer de JSON-LD, microdata e OpenGraph. Com várias
  ofertas, `price_cash` = menor preço novo; `price_card` = maior, quando diferente.

Teste com páginas reais (2026-11-29, `scripts/refresh_fixtures.py`):

| Loja | Resultado |
|---|---|
| Kabum | Leitor genérico via httpx. O JSON-LD traz o preço PIX. |
| Amazon | Sem schema.org e bloqueia o httpx. Ganhou leitor próprio (`stores/amazon.py`), via navegador. |
| Casas Bahia | Bloqueia até o navegador (HTTP 403). Ofertas dela falham e são desativadas após 5 falhas. |
| Magalu, Mercado Livre | Não testados com página real ainda. O ML usa a API quando há credenciais. |

**SerpApi Google Shopping** (`serpapi_shopping.py`)

- `engine=google_shopping`, `gl=br`, `hl=pt-br`. Os resultados não trazem mais o link da loja,
  só a página do Google. O link final vem de uma chamada `engine=google_immersive_product`
  (`page_token` do resultado escolhido, `more_stores=true`), que lista as lojas daquele produto.
- Fica só o que é de loja aprovada e ativa.
- **Orçamento:** plano grátis de 250 buscas/mês; o app para em `SERPAPI_MONTHLY_LIMIT` (240).
  Cada descoberta gasta 2 buscas (shopping + immersive). Roda no cadastro e na redescoberta
  semanal: cerca de 9–11 buscas por produto por mês, o que dá uns 20–25 produtos ativos no
  plano grátis. As verificações de 6 em 6h leem a loja direto e não gastam cota.
- A cota é contada antes de cada chamada em `api_usage`. Ao atingir o limite, levanta
  `QuotaExceededError`, logada, sem derrubar o app. Sem `SERPAPI_KEY`, a fonte fica desligada.

**API do Mercado Livre** (`mercadolivre.py`)

- Token: `POST https://api.mercadolibre.com/oauth/token` com `grant_type=refresh_token`,
  `client_id`, `client_secret` e `refresh_token` no corpo. O refresh token vale uma vez: o novo
  é salvo em `data/ml_token.json` e tem prioridade sobre o `.env`.
- Busca: `GET /sites/MLB/search?q=…` com o access token. Ficam só itens novos de loja oficial,
  de vendedor platinum/gold ou com reputação ≥ `ML_MIN_REPUTATION_LEVEL` (padrão 4, de 1 a 5).
- Preço atual de uma oferta conhecida: `GET /items/MLB…` (anúncio) ou `GET /products/MLB…`
  (catálogo, `buy_box_winner`). Sem credenciais ou se a API falhar, lê a página.
- **Não confirmado em 2026-11-29:** a documentação do ML recusou leitura automática. Se a busca
  responder 403, a fonte é ignorada naquela rodada com aviso no log. Se algum endpoint mudar,
  ajuste aqui e registre neste arquivo.

## Agendador

APScheduler em threads (`BackgroundScheduler`), `max_instances=1`, `coalesce=True`. Roda só com
o app aberto (sobe e para com o servidor).

- `check_all` a cada `CHECK_INTERVAL_HOURS`.
- Redescoberta semanal (descoberta + referência de cada produto em `monitoring`).
- Recuperação: ao abrir o app, se a última verificação tem mais de `CHECK_INTERVAL_HOURS`, roda
  `check_all` em 1 minuto; se a última redescoberta tem mais de 7 dias, roda em 5 minutos. Na
  primeira subida a semana só começa a contar (o cadastro já buscou ofertas).

## Segurança

- O servidor nativo só sobe com `APP_HOST` = `127.0.0.1`/`localhost`.
- `TrustedHostMiddleware` recusa Host diferente de `127.0.0.1`/`localhost` (DNS rebinding).
- POST com `Origin` de outro site é recusado: sem login, qualquer página aberta no navegador
  poderia mandar formulários para o app.
- Chaves no `.env`, fora do Git; o repositório tem `.env.example`.
- Links externos abrem com `rel="noopener noreferrer"`; links de ofertas só `http`/`https`.
