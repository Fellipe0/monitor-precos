# Arquitetura do Price Monitor

Monitor de preços pessoal para Windows, Debian e Mac, com janela própria (ou sem janela, no
modo servidor), e custa R$ 0. O monitor roda só enquanto o app está aberto. Não tem login:
aceita conexões apenas do próprio PC.

## Fluxo do produto

1. O usuário cola o link de um produto. O app mostra um preview (nome, imagem, preço, loja;
   ver "Cadastro").
2. "Monitorar" salva o produto e a oferta de origem (confirmada).
3. Em segundo plano, o app busca o mesmo produto em todas as lojas que o Google Shopping
   devolve (menos as da lista negra) e calcula o valor médio.
4. Ofertas duvidosas aparecem para o usuário aprovar ou rejeitar.
5. A cada 6h, com o app aberto, ele relê o preço de cada oferta e guarda o histórico.
6. Se alguma loja ficar X% abaixo do valor médio (padrão 5%), chega uma notificação do sistema
   (no Windows, com o botão "Abrir loja") e, nos celulares conectados, um Web Push.
7. O usuário compra por conta própria e marca o produto como **comprado**: o monitoramento
   termina e o histórico fica.

## Onde roda

| Uso | Como | Notificação |
|---|---|---|
| Real (dia a dia) | Nativo no Windows: atalho "Price Monitor" → `pythonw -m app.desktop` no `.venv` | Toast do Windows (`win11toast`) |
| Instalado (release) | PyInstaller (`packaging/`): `setup.exe` (Inno Setup), `.deb` (Debian 12+, janela Qt) e `.dmg` (Apple Silicon) | Windows: toast. Mac: `osascript`. Linux: `notify-send`. Fora do Windows, sem o botão "Abrir loja" |
| Desenvolvimento | `docker compose up`: Python 3.12 + uv + Chromium, código montado com auto-reload, banco próprio no volume `pm-data` | Só log e tabela `alerts` (container Linux não mostra toast) |

**App com janela** (`app/desktop.py`): ao abrir, roda as migrations, sobe o servidor FastAPI e o
agendador numa thread do próprio processo e mostra as telas numa janela pywebview (WebView2 no
Windows, WebKit no Mac, Qt no Linux). Quando a janela fecha, o servidor e o agendador param: o monitor só funciona com o app
aberto. Um mutex do Windows impede dois apps abertos ao mesmo tempo (nos outros sistemas, a porta em
uso faz esse papel). Se já houver um servidor no
ar (ex.: `scripts\run.bat`), a janela só mostra esse servidor. Links `target=_blank` ("Abrir
loja") abrem no navegador padrão; `file://` é bloqueado na janela.

**App instalado** (`sys.frozen`): banco, logs, `.env` e Chromium ficam na pasta do usuário
(`config.DATA_DIR`), porque a pasta do programa não aceita gravação. O instalador não traz o
Chromium: na primeira abertura, `fetcher.install_browser` baixa o `chromium-headless-shell` em
segundo plano. No Linux a janela é Qt (PySide6, dentro do pacote): o WebKitGTK precisaria bater
com a versão do sistema.

**Atualização** (`app/services/updater.py`): cada tag `vX.Y.Z` vira uma release com os
instaladores. O app instalado consulta `releases/latest` da API do GitHub ao abrir e a cada 30
minutos (job `update_check`; do código-fonte não consulta); versão maior que `app.__version__` (comparação numérica, pré-versões
como `-rc1` ficam de fora) mostra o aviso "Nova versão" no topo de todas as telas. No Windows,
"Atualizar agora" (`POST /update`) baixa o `setup.exe` da release para `<dados>/updates`,
confere o SHA-256 que o GitHub publica (`digest`), fecha a janela e, com o monitor parado, abre o
instalador com `/SILENT /CLOSEAPPLICATIONS /RELAUNCH=1`: ele instala por cima na mesma pasta e
abre a versão nova, que roda as migrations do banco. A pasta de dados não é tocada, e o
instalador baixado é apagado na abertura seguinte. No Linux e no Mac o aviso leva à página da
release (o `.deb` pede senha e o `.dmg` é arrastar). Sem internet, nada muda.

No container o uvicorn ouve em `0.0.0.0` (exigência do Docker), mas a porta é publicada só em
`127.0.0.1` do host. A config só aceita `0.0.0.0` quando existe `/.dockerenv`.

**Python e Chromium fora do `AppData`:** o app Claude (de onde o ambiente foi criado) é
empacotado, e o Windows desvia as gravações dele em `AppData`. Por isso o Python 3.12 do uv
ficou em `%USERPROFILE%\.uv\python` (`UV_PYTHON_INSTALL_DIR`) e o Chromium do Playwright
dentro do `.venv` (`PLAYWRIGHT_BROWSERS_PATH=0`, padrão do app fora do Docker).

## Stack

Python 3.12 + uv · FastAPI + Uvicorn · Jinja2 + HTMX (servido de `static/`, sem CDN) ·
SQLite + SQLModel + Alembic · httpx + extruct + selectolax (lexbor), Playwright como plano B ·
APScheduler (threads) · pywebview (+ PySide6 no Linux) · win11toast · pydantic-settings ·
rapidfuzz · pytest + ruff. Celular e outro PC: aiortc, coincurve, pywebpush, segno, websockets.

## Modelo de dados

Dinheiro sempre em `Decimal`, guardado como texto exato (`DecimalText`): o SQLite guardaria
`NUMERIC` como float. Datas em UTC com fuso.

```text
stores          id, slug, name, domain, enabled, adapter
products        id, title, brand, model, gtin, image_url, source_url,
                status (monitoring | paused | purchased | trashed),
                reference_price (valor médio), reference_updated_at,
                typical_price_low, typical_price_high (faixa do Google),
                alert_threshold_pct (padrão 5), created_at, purchased_at, trashed_at,
                search_removed (termos tirados da busca, um por linha),
                allow_packs (caixa "Aceitar packs"; produto novo: desmarcada)
product_links   id, product_id, url, title, brand, model, gtin, created_at
offers          id, product_id, store_id, url (única por produto), title, seller_name,
                condition (new | used | refurbished),
                match_status (auto | pending | confirmed | rejected),
                match_score, is_active, last_price, last_checked_at, last_error,
                consecutive_failures,
                price_source (page | serpapi | google | mercadolivre)
price_snapshots id, offer_id, price_cash, price_card, in_stock, captured_at
alerts          id, product_id, offer_id, price, reference_price, sent_at
api_usage       id, provider, year_month, count   (único por provider + mês)
serpapi_keys    id, key (única), created_at   (ordem de uso = ordem do id)
```

`offers.consecutive_failures` e `offers.price_source` não estavam no desenho original. O
primeiro é o contador para desativar uma oferta após 5 falhas seguidas. O segundo diz de onde
veio o preço: da página da loja (`page`), da lista do Google Shopping (`serpapi`), do resultado
do próprio link na busca comum do Google (`google`) ou da busca do Mercado Livre
(`mercadolivre`).

Ciclo de vida (`app/services/products.py`):

- Uma tela só: monitorando primeiro, depois os sem monitorar (pausados e comprados). Dentro
  de cada grupo, o maior desconto sobre o valor médio primeiro.
- O switch do card liga/pausa o monitoramento com um clique (`POST /products/{id}/status` com
  `back=list`, que devolve só a lista).
- No máximo 23 produtos em `monitoring` por chave da SerpApi (`MONITORING_PER_KEY`;
  `max_monitoring` conta as chaves, mínimo de uma), para caber no plano grátis da SerpApi
  (~9 buscas por produto por mês, mais até 6 no mês do cadastro). Pausar, marcar como comprado ou mandar para a
  lixeira abre vaga. Cadastrar ou ligar com todas as vagas ocupadas é recusado (`msg=full`).
- Lixeira (`/trash`): o produto deixa de ser monitorado e é apagado de vez 30 dias depois
  (`purge_expired`, ao abrir o app e uma vez por dia). Restaurar volta como pausado. "Apagar
  agora" (`POST /products/{id}/delete`) só vale para o que está na lixeira e não enquanto a
  busca de ofertas dele roda; saem produto, ofertas, histórico de preços e alertas.
- O antigo `archived` virou `paused` (migração 0004).

Links extras (`product_links`, painel "Links deste produto"): outro link do mesmo produto
(outra loja, site do fabricante). O app lê a página e guarda o nome, a marca, o modelo e o GTIN
dela. A descoberta faz uma busca só, com as palavras que todos os nomes têm em comum, na ordem
do nome mais curto, mais as palavras da marca que faltarem (`search_queries`). Os termos saem
em minúsculas, sem acento, com hífen virando espaço e cada palavra uma vez. Se sobrarem menos
de 4 palavras em comum, ou os nomes tiverem números/medidas e nenhum ficar, a busca seria
genérica: aí busca cada nome
(cada um gasta 1 busca da SerpApi a mais). Uma oferta vale se bater com qualquer um dos nomes
(`best_match`). O link entra
também como oferta confirmada (site novo vira loja lida direto). Oferta salva que deixa de bater na comparação vira `rejected`.

Termos da busca (painel "Termos da busca" na página do produto): mostra as buscas que a
descoberta vai fazer, uma lista de palavras por busca. A busca é sempre a automática pelos
links (`search_queries`); a pessoa só tira termos com um clique (o último não sai) e pode
devolvê-los. Os tirados ficam em `products.search_removed` (minúsculas, sem acento) e saem de
todas as buscas (`discovery.queries_for`), também quando um link novo refaz a automática. Se
uma busca ficar vazia ela é pulada; se todas ficarem, vale a automática. Tirar termo não busca
nada: vale na próxima busca (botão ou semanal). A comparação das ofertas continua com os nomes
dos links.

A comparação recusa medidas diferentes (80L × 68L, 128GB × 256GB; ver "Comparação de
produtos").

Histórico de preços (`app/services/history.py`, seção no fim da página do produto, filtrada
por `GET /products/{id}/history?period=7|30|all&store=<id>`):

- Gráfico (SVG desenhado no servidor, sem biblioteca), data no eixo X e preço no Y. Abre com
  duas linhas: o menor preço de cada dia entre as lojas e o valor médio acumulado. O botão
  "Por loja" (`partials/chart_views.html`, o mesmo do voo) troca para o valor médio e uma
  linha por loja (`history.store_lines`, até 8, a mais barata hoje primeiro). Linha
  cruzada e caixa com os valores ao passar o mouse (ou setas, com o gráfico em foco). Cores
  validadas pelo `validate_palette.js` no claro e no escuro.
- Por média: um dia por linha (`pricing.daily_history`, a mesma conta do valor médio).
- Por site: só as leituras em que o preço ou o estoque mudou, com a variação sobre a anterior.
- Resumo: menor e maior preço já vistos (loja e data) e a loja mais barata hoje.
- Dias em UTC, como no cálculo do valor médio. Lojas da lista negra ficam fora de tudo.

Na tabela de ofertas, as ativas vêm do menor preço para o maior, com o desvio do valor médio:
verde abaixo (−x%), cinza até 1% de diferença, vermelho acima (+x%).

Lojas: toda loja vale. As 5 do seed (`db.STORES`) têm o leitor fixado no código; loja que
aparece só na busca é cadastrada sozinha (`ensure_store`, domínio sem subdomínio, nome que o
Google mostra) com `adapter = google_shopping`: o app não abre o site dela, o preço vem da
busca. Site colado pelo usuário (cadastro ou link extra) vira loja com `generic_jsonld`, lida a
cada verificação. Link colado de uma loja que entrou pela busca (fora Magalu e Casas Bahia, que
já se sabe que bloqueiam) faz a prévia tentar a página; se abrir com preço, a loja passa para
`generic_jsonld` ao salvar (`adding.page_opened`).

Lista negra = `stores.enabled = False`, geral para todos os produtos (ícone ⦸ na oferta, ou o
menu Lojas: `/stores` lista as bloqueadas e as liberadas, com bloquear/desbloquear). Loja
bloqueada não é buscada nem lida, some das telas (ofertas, pendentes, alertas, histórico, cards)
e sai do valor médio e dos alertas. Bloquear/desbloquear recalcula o valor médio dos produtos
com oferta nela. O alerta vale para qualquer loja fora da lista negra.

`stores.adapter` diz qual leitor usar: `generic_jsonld`, `google_shopping`, `mercadolivre` ou um
módulo em `app/sources/stores/` (hoje: `amazon`). O seed mantém o `adapter` das 5 lojas igual ao
código a cada subida e nunca mexe em `enabled`.

Celular e outro PC: `mobile_identity` (uma linha: chave Nostr do PC e chave VAPID dos alertas,
criadas no primeiro uso) e `mobile_devices` (um por aparelho pareado ou código esperando
leitura: nome que o aparelho manda, `nickname` (apelido dado no PC, que um "olá" novo não apaga),
`kind` = `phone` ou `pc`, segredo próprio, chave pública do aparelho, assinatura
de push, `expires_at` do código, `paired_at`, `last_seen_at`). Um código que não foi usado em 15
minutos vence e a linha é apagada. `mobile_requests` guarda a resposta dada a cada cadastro que
veio do celular (`device_id`, `req`, `answer` em JSON), para o mesmo pedido chegando de novo não
ser cadastrado duas vezes; some com o aparelho e depois de 30 dias.

Fora do banco, na pasta de dados (`data/` no código-fonte): `scheduler_state.json` (última
verificação geral e última redescoberta), `ml_token.json` (refresh token atual do Mercado
Livre), `pc_principal.json` (a ligação com o PC principal, em "Outro PC") e `logs/`. No app
instalado, também `browsers/` (Chromium) e `updates/` (instalador baixado).

## Regras

**Preço que conta** (`PriceSnapshot.price`)

- O preço pagando parcelado, sem o desconto à vista (Pix/boleto): `price_card` quando a loja
  mostra outro preço, senão `price_cash`. `offers.last_price` guarda esse preço.
- Google Shopping: parcela × número de parcelas (com juros, se a loja só parcela com juros);
  sem parcelamento informado, o preço anunciado, sem cupom e sem frete.

**Valor médio** (`app/services/pricing.py`, guardado em `products.reference_price`)

- Média de todos os preços achados das ofertas `auto`/`confirmed`, ativas e novas.
- Cada dia vale um ponto: a mediana das lojas naquele dia (uma loja cara demais não puxa o
  dia). Vale a última leitura do dia de cada
  loja, e ela continua valendo nos dias seguintes até a próxima leitura (sem estoque tira a
  loja). Assim a loja lida a cada 6h não pesa mais que a atualizada uma vez por semana. Preço
  sem leitura há mais de 21 dias sai (`pricing.STALE_DAYS`): a loja sumiu da busca ou a página
  não lê mais.
- Com 3 lojas ou mais no dia, tira anúncio que não é o produto: menos da metade ou mais do
  dobro da mediana do dia. Uma oferta boa de verdade (ex.: 15% abaixo) continua na média.
- Ponto de partida: a faixa "O preço normalmente é de X–Y" do Google (`price_range` do
  `google_immersive_product`, guardada em `products.typical_price_low/high`) entra como mais um
  dia, com o meio da faixa. Só vale a faixa de um resultado que passou na comparação de
  produtos; a redescoberta semanal atualiza a faixa.
- Pack e kit contam pelo preço por unidade (ver "Pack e kit").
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
3. Atributo-chave conflitante: `rejected`. Atributos:
   - medidas com unidade, por grandeza e convertendo a unidade (1L = 1000ml, 1TB = 1024GB):
     volume, peso, potência, bateria, frequência, BTU, polegadas e GB/TB. Conflita quando cada
     nome tem um valor que o outro não tem: medida a mais num dos nomes não conta (RAM não
     dita), mas RAM diferente com o mesmo armazenamento é outro produto;
   - gás × indução (cooktop e fogão);
   - voltagem (110 = 127; bivolt) e cor (inglês vira português);
   - versão (pro/max/plus/mini/ultra/lite/slim/air/fe/neo/edge): a que todos os nomes do
     produto dizem é obrigatória, a que só um diz é opcional, e nenhuma que nenhum diz;
   - usado/recondicionado/vitrine/seminovo/mostruário/open box/com defeito;
   - número de uma mesma palavra, no singular ou no plural ("5 bocas" × "1 boca", "14
     serviços", "65 polegadas").

   Quantidade (pack/kit) não é conflito: ver "Pack e kit".
   Anúncio que começa por acessório ("Capa", "Película", "Carregador", "Refil"...) é recusado,
   se o produto não é ele mesmo esse acessório.
   Com links extras, os atributos de todos os nomes do produto valem juntos
   (`matching.product_facts`): um nome sem voltagem não deixa passar outra voltagem que outro
   nome diz.
   Acessório recusa: "para"/"p/"/"compatível com" seguido de uma das 2 primeiras palavras de um
   nome do produto ("Grade para cooktop", "Fonte para roteador"), se o produto não é ele mesmo
   um acessório disso.
   Com 2 nomes ou mais, as palavras que todos têm são as que todo vendedor escreve: faltando
   mais da metade, `rejected`; faltando 2 ou mais, no máximo `pending`; faltar 1 é comum.
   Código de modelo diferente também recusa: palavra com letra e número ("BE22", "IE60P"),
   fora medidas ("128gb", "220v", "5ghz"). Se os dois nomes têm código e nenhum aparece no
   outro (comparando junto e sem símbolo), é outro produto ("Deco BE22" × "Archer BE230"). Nome
   sem código não é recusado por isso (`matching.model_codes`).
4. Similaridade `token_set_ratio` dos títulos limpos, com peso para marca (30%) e modelo (30%).
   Hífen e símbolos viram espaço e a ordem não importa ("TP-Link" = "tp link" = "Link TP"). A
   marca confere se aparecer junta ("tplink") ou com todas as palavras, em qualquer ordem; o
   modelo é comparado sem símbolos e junto ("SM-A155M" = "SMA155M"). Outra linha da mesma
   marca (a palavra logo depois da marca: "Dako Select" × "Dako Supreme") nunca passa de
   `pending`.
5. Score ≥ 0,85 → `auto`; 0,60–0,85 → `pending`; abaixo → `rejected` (limiares no `.env`).
6. Revisão sem busca (`discovery.recheck`, a cada verificação de 6h e no fim de cada
   descoberta): as ofertas `auto`/`pending` são comparadas de novo pelo nome salvo, com as regras
   e os nomes de hoje. A que não bate mais vira `rejected`. Oferta lida na página que entrou
   pelo GTIN (nota 1,0) não cai de `auto` para `pending` pelo nome, porque o GTIN não fica
   salvo; a que entrou só pelo nome cai, se a regra de hoje (com os links do produto) pedir
   confirmação.
   Preço por unidade abaixo da metade da mediana das outras lojas (precisa de 2;
   `pricing.too_cheap`) também fica `pending`: quase sempre é outro produto com nome parecido.
   Kit sem a quantidade no nome (`pricing.likely_kit`): preço de 1,5 a 4,2 vezes a mediana do
   preço por unidade das outras lojas (precisa de 3) fica `pending`, e a tela de confirmação diz
   "preço de N unidades das outras lojas" (N arredondado contando ~10% de desconto do kit).
7. Enquanto o produto tem oferta `pending` de loja fora da lista negra, o card dele na lista
   fica com borda e bolinha amarelas, e a tela do produto pede "Confirme se esse produto
   coincide" ("É o mesmo" → `confirmed`, "Não é" → `rejected`).
8. A lixeira de cada oferta na tabela (`POST /offers/{id}/match` com `rejected`) manda a oferta
   para "Ofertas que não coincidem": sai do valor médio e não volta nas buscas. "É o mesmo",
   nessa lista, devolve como `confirmed`.

**Pack e kit** (`matching.pack_size`, `pricing.unit_price`): a quantidade sai do nome do anúncio
("Pack com 3 Unidades", "Kit 2", "3 unidades", "2-Pack"; "pack"/"kit" sem número = quantidade
não informada, preço sem divisão; "5 peças" é um jogo só). O preço guardado é o que a loja
cobra; menor preço, valor médio, alerta, gráfico e a faixa do Google usam o preço por unidade
(pack de 3 = preço ÷ 3), também quando o próprio produto é um pack. A oferta em pack mostra
"Pack com N: compra de N unidades obrigatória" e o total; o aviso do Windows também. A tabela
"Por site" do histórico mostra o preço cobrado, com a quantidade marcada. Com a caixa "Aceitar
packs" desmarcada (`products.allow_packs`, o padrão do produto novo), a descoberta não salva
pack novo nem abre produto em pack do Google Shopping; o pack já salvo continua sendo
monitorado e contando (tela, média e alerta). Pack já salvo de loja que só tem preço pelo
Google é atualizado só pelo preço da lista do Google, que não gasta busca. Para chegar às lojas, a busca abre os produtos da lista do Google Shopping que passam
na comparação pelo nome e a trava aceita, kit ou não (`discovery._choose`): até 5 no
cadastro, ao adicionar link e no botão (`CARDS_FULL`) e 1 na busca semanal
(`CARDS_WEEKLY`), somando todas as buscas da descoberta. Primeiro os de loja que o produto
ainda não tem, depois os de várias lojas, depois os mais parecidos. Na busca semanal das
semanas pares (ISO) não: o de várias lojas vem primeiro, para reabrir as lojas já conhecidas e
atualizar os preços; nas ímpares, loja nova. Se nenhum passa, abre só o mais parecido que a
trava aceita. O log registra cada produto aberto, cada candidato recusado e o motivo.

## Cadastro

A prévia (`app/services/preview.py`) decide como ler o link colado:

- Link de loja desconhecida ou curto (bit.ly, amzn.to, meli.la...): primeiro segue só os
  redirecionamentos (`fetcher.resolve`, sem ler a página) e decide pela loja de destino. A tela
  "verifique sua conta" do Mercado Livre, onde o meli.la cai, é atravessada pelo parâmetro do
  produto (`unwrap_login_wall`).
- Loja que bloqueia leitura: a página não é aberta. O nome sai do próprio link
  (`title_from_url`, a parte do caminho com mais hífens, sem códigos); sem nome no link, a tela
  pede que a pessoa digite. O preço vem da busca do Google depois de salvar.
- Loja que entrou pela busca (ver "Lojas"): tenta a página; se não abrir ou vier sem preço,
  segue como loja que bloqueia.
- Site que bloqueia na hora (403, captcha): segue com o nome do link, se houver.

Salvar (`adding.create`) é o mesmo para o "Monitorar" da tela e o "Adicionar produto" do
celular, e os dois recusam com a lista cheia. O do celular faz a prévia e o salvar num passo só
(`adding.add_from_link`): recusa página sem preço (exceto quando o preço vem da busca), pede o
nome quando o link não traz e, se o link já está cadastrado (também depois de seguir um link
curto), devolve o produto que já existe.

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
  o valor médio e avalia o alerta. Alerta dessas lojas pode chegar com até duas semanas de
  atraso (a semana de loja nova não reabre as lojas conhecidas);
- de graça, a lista do Google também atualiza: produto da lista sem link traz a loja e o preço
  (`url` vazio no `Candidate`), e `discovery._refresh_listed` grava esse preço na oferta daquela
  loja que só tem preço pela busca, se for uma só com nome parecido (90%), mesma quantidade e
  sem conflito;
- se a página de uma loja legível falhar na descoberta, o preço da busca entra como reserva até
  o próximo check de 6h ler a página;
- oferta `confirmed` dessas lojas que a lista do Google Shopping não atualizou na descoberta
  (`discovery._price_links`) é procurada na busca comum do Google: `engine=google`,
  `q = "<nome> site:<domínio>"`, 1 busca por oferta. Se o resultado daquele link mostra preço
  (`serpapi_shopping.link_price`, no rich snippet ou no texto), ele é gravado com
  `price_source = "google"`. Sem resultado com preço, a oferta fica como estava; se nunca teve
  preço, a tabela mostra "sem preço no Google".

**SerpApi Google Shopping** (`serpapi_shopping.py`)

- `engine=google_shopping`, `gl=br`, `hl=pt-br`. Os resultados não trazem mais o link da loja,
  só a página do Google. O link final vem de uma chamada `engine=google_immersive_product`
  (`page_token` de cada resultado escolhido, `more_stores=true`), que lista até 13 lojas
  daquele produto. O resultado da lista não traz quantidade: o pack sai do nome de cada loja.
- Toda loja entra, menos as da lista negra.
- **Chaves** (`serpapi_keys`, cadastradas pela tag da SerpApi no menu): a busca usa a primeira
  chave até `SERPAPI_MONTHLY_LIMIT` buscas no mês e passa para a próxima. HTTP 429 (a conta
  acabou as buscas) ou 401 (chave recusada) marcam a chave como esgotada no mês e a mesma busca
  tenta a próxima. Ao cadastrar ou trocar, a chave é conferida no `account.json` (401/403
  recusa; sem rede, salva sem conferir). A migração 0006 traz a `SERPAPI_KEY` do `.env`, se
  houver, como primeira chave; depois disso o `.env` não é mais lido para isso. Sem nenhuma
  chave, toda página abre a modal obrigatória `#serpapi-required-modal` (sem botão de fechar,
  Esc e clique fora não fecham); ela posta em `POST /serpapi/required`, que salva a chave e
  responde `HX-Refresh: true`.
- **Orçamento:** plano grátis de 250 buscas/mês por conta; o app para em
  `SERPAPI_MONTHLY_LIMIT` (240) em cada chave, e o limite do mês é a soma das chaves.
  Cada descoberta gasta 1 busca (shopping) mais 1 por produto aberto (immersive): até 6 no
  cadastro e 2 na redescoberta semanal, o que dá umas 9 buscas por produto por mês. Mais 1
  por oferta confirmada de loja que bloqueia e que a lista do Google não atualizou (busca
  comum do Google pelo link).
  As verificações de 6 em 6h leem a loja direto e não gastam cota.
- A cota é contada +1 antes de cada chamada em `api_usage`, uma linha por chave e mês
  (`provider = "serpapi:<id da chave>"`; na dúvida, sobra cota). Depois de
  cada checagem (de produto ou de voo) e ao abrir o app, o contador é acertado com o uso real da conta
  (`GET https://serpapi.com/account.json`, campo `this_month_usage`; essa consulta não gasta
  busca). Busca repetida em 1h vem do cache da SerpApi e não conta. Sem rede, fica a contagem
  local. Ao atingir o limite, levanta `QuotaExceededError`, logada, sem derrubar o app. Sem
  chave cadastrada, a fonte fica desligada.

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
- `purge_trash` ao abrir e uma vez por dia (lixeira de 30 dias).
- Enquanto este PC usa outro como principal ("Outro PC"), `check_all` e a redescoberta não
  rodam aqui: quem monitora é o principal.
- Na página do produto, "Buscar ofertas de novo" (`POST /products/{id}/discover`) roda a
  descoberta na hora, com confirmação porque gasta buscas da SerpApi. Não dispara alertas: os
  preços entram no valor médio e na tela. Não existe mais "Verificar agora": a releitura das
  páginas roda sozinha a cada `CHECK_INTERVAL_HOURS`.
- Links são guardados sem rastreio (`canonical_url`: sem querystring; Amazon vira `/dp/ASIN`),
  para o mesmo produto não entrar duas vezes.
- No app instalado, `update_check` procura versão nova ao abrir e a cada 30 minutos.
- `check_flights` de hora em hora (a 1ª em 2 minutos depois de abrir): encerra voos com a ida
  no passado e checa os que não foram checados nas últimas 24 h. Não roda no "Outro PC".
- Recuperação: ao abrir o app, se a última verificação tem mais de `CHECK_INTERVAL_HOURS`, roda
  `check_all` em 1 minuto; se a última redescoberta tem mais de 7 dias, roda em 5 minutos. Na
  primeira subida a semana só começa a contar (o cadastro já buscou ofertas).

## Voos

Aba própria (`app/web/flights.py`, `app/services/flights.py`), com a mesma ideia dos produtos.

- Fonte: `app/sources/serpapi_flights.py`, engine `google_flights` da SerpApi, com as mesmas
  chaves e a mesma cota (`app/sources/serpapi.py`). Até 3 buscas por checagem (ver "Quem
  vende"); repetir em menos de 1 h vem do cache da SerpApi e não gasta. Tudo em reais (`currency=BRL`, `gl=br`).
- Preço: a busca não manda `deep_search` nem `sort_by`. Com qualquer um dos dois o Google Voos
  devolveu a busca vazia ("Google Flights hasn't returned any results", 8 adultos, só direto,
  GYN → MCZ); sem eles, trouxe o voo. A lista traz o preço da companhia (ex.: R$ 47.772 da
  Azul); o das agências (ex.: R$ 21.748) vem das lojas, abaixo. O app ordena a lista por preço.
- Quem vende: na mesma checagem, o voo mais barato ganha as opções de reserva do Google
  (`booking_options`): em ida e volta, 1 busca com o `departure_token` dele traz as voltas e a
  mais barata dá o `booking_token`; só ida já vem com o `booking_token`. Mais 1 busca com ele
  traz todas as lojas (agências e a companhia), guardadas em `sellers` (nome, preço, se é a
  companhia, se são bilhetes separados) e `returning` (a volta usada) na 1ª opção da checagem.
  O preço do dia passa a ser o da loja mais barata, e o resumo ganha o nome dela ("Azul ·
  direto · maxmilhas"). Se essas buscas falharem, fica o preço da lista. A página do voo mostra
  "Lojas de hoje" (o voo, a volta usada e cada loja com a companhia do voo e a diferença
  para o valor médio), sem gastar busca. Sem a lista de lojas (checagem antiga ou o Google não
  trouxe), "Lojas de hoje" mostra os voos da lista vendidos pela própria companhia (coluna Loja
  e Companhia); quando a checagem buscou as lojas e não veio nenhuma (`sellers` vazio; acontece
  com 8 adultos, por exemplo), ganha um aviso com o link do Google Voos.
  O histórico de cada loja sai dessas checagens guardadas (`flights.store_history`, o menor
  preço do dia de cada loja). O gráfico do voo abre com o menor preço do dia e o valor médio;
  o botão "Por loja" troca para uma linha por loja (até 8, cores `.key-s1` a `.key-s8`) e o
  valor médio, sem a linha do menor preço (a loja mais barata já é ela).
- MaxMilhas direto (`app/sources/maxmilhas.py`): depois da SerpApi, `flights._check` chama
  `maxmilhas.add_to`. Ele abre `busca-passagens-aereas/RT/<origem>/<destino>/<ida>/<volta>/
  <adultos>/<crianças>/<bebês>/EC` no navegador do app (`app/sources/browser.py`: o Chromium
  sem janela das lojas, locale pt-BR, sem trocar o user agent, barrando endereços internos) e
  guarda as respostas da API que a própria página chama (`bff-mall.maxmilhas.com.br/search/
  air-offer/offers/<busca>/<companhia>`). Cada oferta traz alternativas por trecho (`bounds`
  com o mesmo `number`: 0 ida, 1 volta), todas com o preço de `priceDetails.totalPrices.total`
  (reais, todas as pessoas); `thirdPartyOffers` com `provider` "airline" é o preço da própria
  companhia. Os horários vêm com "Z", mas são locais. Com a opção do Google, entra o par com os
  mesmos números de voo como a loja "MaxMilhas" (no lugar da "maxmilhas" do Google), com `url`
  para a busca; sem as lojas do Google, entra também o preço da companhia. Google vazio: o voo
  fica com o par mais barato (só direto, se o voo pede). Falha só vai para o log. Testado em
  dezembro de 2026: o Google Voos, aberto pelo navegador automático, volta vazio ou pede CAPTCHA,
  e a 123milhas para numa verificação anti-robô; a MaxMilhas abre sem janela.
- Celular: o pacote leva, por produto e voo, `chart_stores` (as lojas do "Por loja") e, em
  cada dia do histórico, `s` (o preço de cada uma); o voo leva as lojas de hoje com a
  diferença para o valor médio. `mobile/src/chart.js` desenha os dois gráficos como o PC
  (`tests/fixtures/mobile/chart.json` tem um caso "por_loja"). Os tokens não vão para o celular
  (`serpapi_flights.public`).
- Aeroportos: lista embutida em `app/data/airports.csv` (OurAirports, regerada por
  `scripts/refresh_airports.py`), buscada por cidade, nome ou código, sem rede. Cidade com mais
  de um aeroporto vira um lugar só ("São Paulo (CGH, GRU)") e a busca manda os códigos juntos.
- Tabelas: `flights` (rota, datas, pessoas, só direto, situação, valor médio, faixa do Google),
  `flight_quotes` (uma por checagem: menor preço e as 3 opções mais baratas em JSON) e
  `flight_alerts`.
- Vagas: cada voo em `monitoring` ocupa `SLOTS_PER_FLIGHT` = 11 vagas de produto
  (`products.used_slots`). Checado 1 vez por dia, com até 3 buscas, gasta ~93 por mês.
- Valor médio: um ponto por dia (o menor preço do dia); o meio da faixa normal do Google
  (`price_insights.typical_price_range`) entra como o primeiro dia. Alerta quando o preço fica
  `alert_threshold_pct` (padrão 5%) abaixo do valor médio de antes da checagem; o mesmo voo só
  alerta de novo em 24 h, a não ser que o preço caia mais. O aviso no PC abre a busca no Google
  Voos; nos celulares vai como alerta sem produto.
- Ida e volta: o preço da lista é o da viagem inteira. Só a ida é detalhada na lista; a volta
  aparece só na lista de lojas (a mais barata para a ida mais barata).
- Situações: monitorando, pausado, comprado, encerrado (a data da ida passou; não volta) e
  lixeira (30 dias, como os produtos).

## App do celular

PWA em `mobile/` (JavaScript puro, empacotado com esbuild). O visual é o do PC: o build copia
`app/web/static/app.css` para `dist/desktop.css` e as telas (`mobile/src/views.js`) usam o mesmo
HTML e as mesmas classes dos templates (barra no topo, menu embaixo, `row-card`, `hero`,
`table-stack`, formulário de voo); `mobile/public/app.css` tem só o que é do celular. Publicado no GitHub Pages pelo
workflow `mobile-pages.yml` (<https://fellipe0.github.io/monitor-precos/>, `MOBILE_APP_URL`).
Não tem servidor do projeto nem conta: cada PC é o servidor dos próprios celulares.

- **Pareamento.** **Adicionar aparelho**, em Aparelhos, cria um `mobile_devices` com um segredo de 32 bytes e
  mostra `MOBILE_APP_URL#p=<base64url de {v, pc, k, r, vapid}>`: chave pública do PC, segredo,
  relays e chave VAPID. O que vem depois do `#` não sai do celular. O app lê o QR (jsQR na câmera,
  ou a câmera do sistema abrindo o link; no iPhone fora da Tela de Início o app só pede para
  instalar e não gasta o código, porque o app instalado não vê o que o Safari guardou), cria a própria chave e publica um "olá" assinado e
  cifrado. O PC aceita o primeiro olá dentro dos 15 minutos; depois disso, só da mesma chave.
- **Transporte.** Eventos Nostr (NIP-01) nos relays de `MOBILE_RELAYS`. Conteúdo sempre em
  AES-256-GCM com o segredo do celular, sobre zlib. A tag `d` de cada caixa é um hash do segredo,
  então quem lê o relay não sabe o que é nem de quem é.
  - kind 30078 (substituível): `snapshot` (produtos, voos, lojas e lixeira, montados em
    `app/mobile/snapshot.py`, até 60 kB; acima disso vai sem os históricos e depois com até 3
    lojas por produto e 3 opções por voo; o celular mantém o histórico que já tinha),
    `beat` (sinal de vida a cada 5 min) e `hello`. PC antigo, que não manda voos, lojas ou
    lixeira: essas abas do celular pedem para atualizar o PC.
  - kind 21059 (efêmero): oferta e resposta WebRTC.
- **Conexão direta.** O celular manda a oferta WebRTC; o PC responde com aiortc (STUN de
  `MOBILE_STUN_SERVERS`). Pelo canal de dados vem a lista inteira, com histórico, em pedaços de
  16 000 caracteres. Sem conexão direta (NAT simétrico, por exemplo), vale a caixa postal.
- **Ritmo** (`app/mobile/sync.py`, thread com loop asyncio próprio): o PC confere o banco a
  cada 60 s e republica a lista quando ela muda (ou a cada 6 h). Liga ao abrir o app se houver
  aparelho pareado (celular ou PC), ao pedir um código de pareamento e sempre no modo servidor;
  depois de ligada, fica ligada até o app fechar.
- **Adicionar pelo celular.** O celular manda `{t:"add", req, url, title}` num evento efêmero
  (21059) cifrado. O PC só aceita de celular pareado e faz o mesmo caminho da tela **Adicionar**
  (`app/services/adding.py`: valida o link, lê a página, recusa repetido, sem preço ou com a lista
  cheia), dispara a busca nas outras lojas e responde `{t:"added", req, ok, id, title, error,
  needs_title, already}`. O manifesto tem `share_target`: no Android, **Compartilhar** numa loja
  abre a tela de adicionar.
- **Cadastro com o PC desligado** (`mobile/src/queue.js`, `app/mobile/requests.py`). Todo cadastro
  do celular entra antes numa fila no localStorage e num evento guardado (30078, `d` = tag
  "queue") com os itens `{req, kind, …}` que ainda vão para o PC. O celular republica esse evento a
  cada conexão com um relay e, a cada sinal de vida novo, manda de novo o `add` efêmero do que
  espera (no máximo a cada 5 min; PC de versão antiga só entende esse). O PC assina a tag "queue"
  de cada celular, aceita só a fila assinada pela chave do próprio celular, atende um item por vez
  e, pelo `req`, nunca cadastra o mesmo pedido duas vezes. Cada resposta vai no `added` efêmero e
  na caixa "done" (as 30 mais recentes), que o celular lê ao abrir. Resposta boa tira o item da
  fila; recusa fica no item com o motivo (Corrigir ou Remover); `retry` (tipo que este PC não
  conhece) deixa o item esperando uma versão do PC que saiba cadastrar. Voo (`kind: "flight"`,
  com origin, destination, outbound, return_date, adults, children, infants, nonstop) passa por
  `flights.add_from_phone`: as regras do formulário da aba Voos, sem duplicar o mesmo voo, e a
  1ª checagem em segundo plano. Com o PC ligado, a tela
  espera a resposta por até 90 s; com ele desligado, guarda e volta para a lista na hora.
- **Ações com o PC desligado** (`app/mobile/actions.py`). Pausar, voltar a monitorar, Comprei,
  lixeira, restaurar e gatilho do alerta (produto e voo) e bloquear ou desbloquear loja entram
  na mesma fila como `{kind: "action", target, id, do, pct?}`. O PC faz o mesmo que o botão da
  tela dele (mesmas regras de vaga, data do voo e faixa do gatilho); apagar de vez não existe no
  celular. Ação nova sobre a mesma coisa toma o lugar da que ainda espera (pausar e depois
  voltar a monitorar fica só a última; o gatilho é à parte). A tela do celular aplica as ações
  guardadas por cima da lista do PC (`withPending`), com a marca "Aguardando o PC"; feita pelo
  PC, a ação vale sem a marca até a lista nova chegar, e aí sai da fila. Ação que este PC não
  conhece responde `retry`.
- **PC desligado.** O celular considera o PC ligado se o último sinal de vida tem menos de 12
  minutos. Fora disso, mostra a lista salva (localStorage) com o aviso de que os preços não estão
  sendo atualizados. Sem internet, o service worker abre o app do cache.
- **Alertas.** Junto com a notificação do PC, `alerts.notify_phones` manda Web Push (VAPID,
  aes128gcm) para cada celular com assinatura. Resposta 404/410 apaga a assinatura. No iPhone,
  push só funciona com o app na Tela de Início (iOS 16.4+).
- **Teste do pacote.** `GET /mobile/selftest` confere criptografia, QR code, push e WebRTC no
  app instalado; o `smoke_test.sh` da release chama.
- **Testes.** `tests/test_mobile_*.py` (relay Nostr falso em 127.0.0.1), `mobile/test/` (vitest,
  com os mesmos vetores de `tests/fixtures/mobile/vectors.json`) e `mobile/e2e/run.mjs`: o app do
  PC de verdade, um relay local e o celular no Chromium com uma câmera falsa mostrando o QR code.

### Outro PC e modo servidor

- **Pareamento.** O mesmo `mobile_devices` do celular, com `kind` = `pc`. **Adicionar aparelho**
  mostra o QR code e, como texto, o código para outro PC (`PM1-` + o mesmo conteúdo do QR code
  e o nome do PC). O outro PC manda o "olá" com `"kind": "pc"`; a partir daí ele não recebe a
  caixa postal (que é dos celulares), só abre a conexão direta.
- **Páginas** (`app/mobile/tunnel.py`): pelo canal de dados, o outro PC manda o pedido HTTP
  (método, caminho, corpo e os cabeçalhos do HTMX, em pedaços "chunk" com o número do pedido) e o
  principal (`Sync._fetch_page`) repassa para o próprio servidor em 127.0.0.1, sem Origin nem
  Cookie, com `x-price-monitor-remote` = nome do PC (o principal esconde dele o próprio aviso de
  atualização). Ficam só no principal `/update`, `/debug` e `/client`. A cada pedido o principal
  confere se o PC ainda está pareado: removido, responde 401 e o outro PC mostra que foi removido.
- **Outro PC** (`app/mobile/link.py` + `app/web/link.py`): a ligação fica em
  `pc_principal.json` na pasta de dados. Com ela, um middleware manda toda página para o
  principal, menos `/client`, `/static`, `/health` e `/update` (que são deste PC), e põe a faixa
  "Você está usando ..." no topo do HTML. Sem resposta, mostra a página de aviso (ou recarrega,
  num botão HTMX). O agendador deste PC não verifica os próprios produtos enquanto isso.
- **Modo servidor** (`app/server.py`, `--servidor` ou `price-monitor-server`): sobe o mesmo
  monitor sem janela e mostra no terminal o QR code (segno) e o código, trocando por outro quando
  é usado ou vence. No Windows o app não tem console, então abre um.

## Segurança

- O servidor nativo só sobe com `APP_HOST` = `127.0.0.1`/`localhost`.
- `TrustedHostMiddleware` recusa Host diferente de `127.0.0.1`/`localhost` (DNS rebinding).
- POST com `Origin` de outro site é recusado: sem login, qualquer página aberta no navegador
  poderia mandar formulários para o app.
- Chaves no `.env`, fora do Git; o repositório tem `.env.example`. As chaves da SerpApi ficam
  no banco local (`data/`, fora do Git); a tela mostra só os 4 últimos caracteres.
- Links externos abrem com `rel="noopener noreferrer"`; links de ofertas só `http`/`https`.
- Celular: o PC continua sem porta aberta para fora; tudo sai por conexões que ele abre (relays,
  WebRTC). Cada celular tem o próprio segredo; remover o celular na tela **Aparelhos** apaga o
  segredo e ele para de receber. O app do celular só lê, fora o pedido de adicionar um link (que o PC valida como na tela
  **Adicionar**), e escapa todo texto vindo das lojas; a
  CSP do PWA só deixa conectar em `wss:` (e no relay local do teste).
- Outro PC: tem o acesso completo do principal, por escolha (é a mesma pessoa em outro
  computador), menos atualizar o principal e as rotas de diagnóstico. O código vale 15 minutos e
  uma vez; o canal só aceita página de aparelho com `kind` = `pc` e que ainda esteja pareado.
