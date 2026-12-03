# Arquitetura do Price Monitor

Monitor de preços pessoal. É um app do Windows com janela própria e custa R$ 0. O monitor roda
só enquanto o app está aberto. Não tem login: aceita conexões apenas do próprio PC.

## Fluxo do produto

1. O usuário cola o link de um produto. O app mostra um preview (nome, imagem, preço, loja).
2. "Monitorar" salva o produto e a oferta de origem (confirmada).
3. Em segundo plano, o app busca o mesmo produto em todas as lojas que o Google Shopping
   devolve (menos as da lista negra) e calcula o valor médio.
4. Ofertas duvidosas aparecem para o usuário aprovar ou rejeitar.
5. A cada 6h, com o app aberto, ele relê o preço de cada oferta e guarda o histórico.
6. Se alguma loja ficar X% abaixo do valor médio (padrão 5%), chega uma notificação do Windows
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
                status (monitoring | paused | purchased | trashed),
                reference_price (valor médio), reference_updated_at,
                typical_price_low, typical_price_high (faixa do Google),
                alert_threshold_pct (padrão 5), created_at, purchased_at, trashed_at
offers          id, product_id, store_id, url (única por produto), title, seller_name,
                condition (new | used | refurbished),
                match_status (auto | pending | confirmed | rejected),
                match_score, is_active, last_price, last_checked_at, last_error,
                consecutive_failures, price_source (page | serpapi | mercadolivre)
price_snapshots id, offer_id, price_cash, price_card, in_stock, captured_at
alerts          id, product_id, offer_id, price, reference_price, sent_at
api_usage       id, provider, year_month, count   (único por provider + mês)
```

`offers.consecutive_failures` e `offers.price_source` não estavam no desenho original. O
primeiro é o contador para desativar uma oferta após 5 falhas seguidas. O segundo diz de onde
veio o preço: da página da loja ou da busca, quando a loja bloqueia leitura automática.

Ciclo de vida (`app/services/products.py`):

- Uma tela só: monitorando primeiro, depois os sem monitorar (pausados e comprados). Dentro
  de cada grupo, o maior desconto sobre o valor médio primeiro.
- O switch do card liga/pausa o monitoramento com um clique (`POST /products/{id}/status` com
  `back=list`, que devolve só a lista).
- No máximo 25 produtos em `monitoring` (`MAX_MONITORING`), para caber no plano grátis da
  SerpApi (~9 buscas por produto por mês). Pausar, marcar como comprado ou mandar para a
  lixeira abre vaga. Cadastrar ou ligar com 25 monitorados é recusado (`msg=full`).
- Lixeira (`/trash`): o produto deixa de ser monitorado e é apagado de vez 30 dias depois
  (`purge_expired`, ao abrir o app e uma vez por dia). Restaurar volta como pausado. "Apagar
  agora" (`POST /products/{id}/delete`) só vale para o que está na lixeira e não enquanto a
  busca de ofertas dele roda; saem produto, ofertas, histórico de preços e alertas.
- O antigo `archived` virou `paused` (migração 0004).

Links extras (`product_links`, painel "Links deste produto"): outro link do mesmo produto
(outra loja, site do fabricante). O app lê a página e guarda o nome, a marca, o modelo e o GTIN
dela. A descoberta faz uma busca só, com as palavras que todos os nomes têm em comum, na ordem
do nome mais curto, mais a marca (`search_queries`). Se sobrarem menos de 4 palavras em comum,
ou os nomes tiverem números/medidas e nenhum ficar, a busca seria genérica: aí busca cada nome
(cada um gasta 2 buscas da SerpApi). Uma oferta vale se bater com qualquer um dos nomes
(`best_match`). O link entra
também como oferta confirmada (site novo vira loja lida direto). Oferta salva que deixa de bater na comparação vira `rejected`.

A comparação recusa capacidade diferente em GB/TB e em litros (80L × 68L).

Histórico de preços (`app/services/history.py`, seção no fim da página do produto, filtrada
por `GET /products/{id}/history?period=7|30|all&store=<id>`):

- Gráfico (SVG desenhado no servidor, sem biblioteca): duas linhas no mesmo eixo de R$, o
  valor médio acumulado de cada dia e o preço da loja mais barata hoje em cada dia. Linha
  cruzada e caixa com os valores ao passar o mouse (ou setas, com o gráfico em foco). Cores
  validadas pelo `validate_palette.js` no claro e no escuro.
- Por média: um dia por linha (`pricing.daily_history`, a mesma conta do valor médio).
- Por site: só as leituras em que o preço ou o estoque mudou, com a variação sobre a anterior.
- Resumo: menor e maior preço já vistos (loja e data) e a loja mais barata hoje.
- Dias em UTC, como no cálculo do valor médio. Lojas da lista negra ficam fora de tudo.

Na tabela de ofertas, as ativas vêm do menor preço para o maior, com o desvio do valor médio:
verde abaixo (−x%), cinza até 1% de diferença, vermelho acima (+x%).

Lojas: toda loja vale. As 5 do seed têm leitor próprio; loja que aparece só na busca é
cadastrada sozinha (`ensure_store`, domínio sem subdomínio, nome que o Google mostra) com
`adapter = google_shopping`: o app não abre o site dela, o preço vem da busca. Site colado pelo
usuário (cadastro ou link extra) vira loja com `generic_jsonld`, lida a cada verificação.

Lista negra = `stores.enabled = False`, geral para todos os produtos (ícone ⦸ na oferta, ou o
menu Lojas: `/stores` lista as bloqueadas e as liberadas, com bloquear/desbloquear). Loja
bloqueada não é buscada nem lida, some das telas (ofertas, pendentes, alertas, histórico, cards)
e sai do valor médio e dos alertas. Bloquear/desbloquear recalcula o valor médio dos produtos
com oferta nela. O alerta vale para qualquer loja fora da lista negra.

`stores.adapter` diz qual leitor usar: `generic_jsonld`, `google_shopping`, `mercadolivre` ou um
módulo em `app/sources/stores/` (hoje: `amazon`). O seed mantém o `adapter` das 5 lojas igual ao
código a cada subida e nunca mexe em `enabled`.

Fora do banco, em `data/`: `scheduler_state.json` (última verificação geral e última
redescoberta) e `ml_token.json` (refresh token atual do Mercado Livre).

## Regras

**Preço que conta** (`PriceSnapshot.price`)

- O preço pagando parcelado, sem o desconto à vista (Pix/boleto): `price_card` quando a loja
  mostra outro preço, senão `price_cash`. `offers.last_price` guarda esse preço.
- Google Shopping: parcela × número de parcelas (com juros, se a loja só parcela com juros);
  sem parcelamento informado, o preço anunciado, sem cupom e sem frete.

**Valor médio** (`app/services/pricing.py`, guardado em `products.reference_price`)

- Média de todos os preços achados das ofertas `auto`/`confirmed`, ativas e novas.
- Cada dia vale um ponto: a média das lojas naquele dia. Vale a última leitura do dia de cada
  loja, e ela continua valendo nos dias seguintes até a próxima leitura (sem estoque tira a
  loja). Assim a loja lida a cada 6h não pesa mais que a atualizada uma vez por semana.
- Com 3 lojas ou mais no dia, tira anúncio que não é o produto: menos da metade ou mais do
  dobro da mediana do dia. Uma oferta boa de verdade (ex.: 15% abaixo) continua na média.
- Ponto de partida: a faixa "O preço normalmente é de X–Y" do Google (`price_range` do
  `google_immersive_product`, guardada em `products.typical_price_low/high`) entra como mais um
  dia, com o meio da faixa. Só vale a faixa de um resultado que passou na comparação de
  produtos; a redescoberta semanal atualiza a faixa.
- Sem preços nem faixa do Google: sem valor médio, sem alerta.
- Recalculado no cadastro, a cada verificação, quando o usuário confirma/rejeita uma oferta e na
  redescoberta semanal.

**Alerta** (`app/services/monitor.py`)

- Dispara quando `preço parcelado ≤ valor médio × (1 − X/100)`, a oferta é `auto` ou
  `confirmed`, está em estoque e o produto está `monitoring`.
- Compara com o valor médio de antes da leitura; o preço novo entra na média depois. Senão o
  próprio preço baixo puxaria a média para baixo e esconderia o alerta.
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
| Magalu, Casas Bahia | Bloqueiam até o navegador (HTTP 403). Leitor `google_shopping`: o app não abre a página; o preço vem do Google Shopping. |
| Mercado Livre | Sem API, manda para verificação de conta (bloqueio). Com credenciais usa a API; sem, o preço vem da busca. |

**Lojas que bloqueiam leitura automática.** O app não tenta contornar o bloqueio (nada de
disfarçar o navegador). O adapter da loja expõe `readable()`; quando é falso, `load_product`
recusa abrir a página (`PageReadingBlocked`), e:

- a descoberta grava o preço que a busca mostrou (`price_source = "serpapi"`), sem custo extra
  de cota: o preço de cada loja já vem na chamada `google_immersive_product`;
- o monitor de 6h pula essas ofertas sem contar falha;
- a redescoberta semanal atualiza esses preços (inclusive de ofertas já confirmadas), recalcula
  o valor médio e avalia o alerta. Alerta dessas lojas pode chegar com até uma semana de atraso;
- se a página de uma loja legível falhar na descoberta, o preço da busca entra como reserva até
  o próximo check de 6h ler a página.

**SerpApi Google Shopping** (`serpapi_shopping.py`)

- `engine=google_shopping`, `gl=br`, `hl=pt-br`. Os resultados não trazem mais o link da loja,
  só a página do Google. O link final vem de uma chamada `engine=google_immersive_product`
  (`page_token` do resultado escolhido, `more_stores=true`), que lista as lojas daquele produto.
- Toda loja entra, menos as da lista negra.
- **Orçamento:** plano grátis de 250 buscas/mês; o app para em `SERPAPI_MONTHLY_LIMIT` (240).
  Cada descoberta gasta 2 buscas (shopping + immersive). Roda no cadastro e na redescoberta
  semanal: cerca de 9–11 buscas por produto por mês, o que dá uns 20–25 produtos ativos no
  plano grátis. As verificações de 6 em 6h leem a loja direto e não gastam cota.
- A cota é contada +1 antes de cada chamada em `api_usage` (na dúvida, sobra cota). Depois de
  cada busca e ao abrir o app, o contador é acertado com o uso real da conta
  (`GET https://serpapi.com/account.json`, campo `this_month_usage`; essa consulta não gasta
  busca). Busca repetida em 1h vem do cache da SerpApi e não conta. Sem rede, fica a contagem
  local. Ao atingir o limite, levanta `QuotaExceededError`, logada, sem derrubar o app. Sem
  `SERPAPI_KEY`, a fonte fica desligada.

**API do Mercado Livre** (`mercadolivre.py`)

- Token: `POST https://api.mercadolibre.com/oauth/token` com `grant_type=refresh_token`,
  `client_id`, `client_secret` e `refresh_token` no corpo. O refresh token vale uma vez: o novo
  é salvo em `data/ml_token.json` e tem prioridade sobre o `.env`.
- Busca: `GET /sites/MLB/search?q=…` com o access token. Ficam só itens novos de loja oficial,
  de vendedor platinum/gold ou com reputação ≥ `ML_MIN_REPUTATION_LEVEL` (padrão 4, de 1 a 5).
- Preço atual de uma oferta conhecida: `GET /items/MLB…` (anúncio) ou `GET /products/MLB…`
  (catálogo, `buy_box_winner`). Sem credenciais o app não abre a página (bloqueio, ver acima);
  se a API falhar, tenta a página.
- **Não confirmado em 2026-11-29:** a documentação do ML recusou leitura automática. Se a busca
  responder 403, a fonte é ignorada naquela rodada com aviso no log. Se algum endpoint mudar,
  ajuste aqui e registre neste arquivo.

## Agendador

APScheduler em threads (`BackgroundScheduler`), `max_instances=1`, `coalesce=True`. Roda só com
o app aberto (sobe e para com o servidor).

- `check_all` a cada `CHECK_INTERVAL_HOURS`.
- Redescoberta semanal (descoberta + valor médio de cada produto em `monitoring`, e alerta sobre
  os preços vindos da busca).
- Na página do produto, "Buscar ofertas de novo" (`POST /products/{id}/discover`) roda a
  descoberta na hora, com confirmação porque gasta buscas da SerpApi. Não dispara alertas: os
  preços entram no valor médio e na tela. Não existe mais "Verificar agora": a releitura das
  páginas roda sozinha a cada `CHECK_INTERVAL_HOURS`.
- Links são guardados sem rastreio (`canonical_url`: sem querystring; Amazon vira `/dp/ASIN`),
  para o mesmo produto não entrar duas vezes.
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
