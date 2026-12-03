# Price Monitor

Monitor de preços pessoal que roda no seu PC com Windows. Você cola o link de um produto; o app
acha o mesmo produto em outras lojas, calcula quanto ele costuma custar e avisa com uma
notificação do Windows quando alguma loja vende bem abaixo desse valor. Você compra por conta
própria, no seu navegador, e marca o produto como **comprado**.

- Custa R$ 0: usa o plano grátis da SerpApi (Google Shopping) e, se quiser, a API do Mercado
  Livre.
- Roda só no seu PC: não tem login, não tem nuvem e só aceita conexões do próprio computador.
- É um app com janela própria (atalho "Price Monitor" no menu Iniciar). O monitor funciona
  **só enquanto o app está aberto**: fechar a janela para as verificações e os alertas.

Detalhes de funcionamento, regras e decisões técnicas: [docs/ARQUITETURA.md](docs/ARQUITETURA.md).

## Como funciona

1. **Cadastro.** Você cola o link de um produto. O app lê a página e mostra uma prévia: nome,
   imagem, preço e loja. Em **Monitorar**, o produto é salvo.
2. **Busca em outras lojas.** Em segundo plano, o app procura o mesmo produto no Google Shopping
   (via SerpApi) e no Mercado Livre. Cada resultado passa por uma comparação de produtos (GTIN,
   capacidade, voltagem, cor, versão, título). Os parecidos entram sozinhos; os duvidosos
   esperam você aprovar ou rejeitar.
3. **Valor médio.** O app calcula quanto o produto costuma custar: a média de todos os preços
   achados, um ponto por dia, começando pela faixa "O preço normalmente é de" do Google. Anúncio
   com preço absurdo (menos da metade ou mais do dobro da mediana) fica de fora.
4. **Verificação.** A cada 6 horas, com o app aberto, ele relê o preço de cada loja e guarda o
   histórico. Uma vez por semana, refaz a busca em outras lojas.
5. **Alerta.** Se uma loja fica 5% ou mais abaixo do valor médio, chega uma notificação do
   Windows com o botão **Abrir loja**. A mesma oferta só alerta de novo depois de 24 horas ou se
   o preço cair mais.
6. **Compra.** Você compra na loja e clica em **Comprei**. O monitoramento termina e o
   histórico fica.

O preço que conta é sempre o **parcelado**, sem o desconto à vista (Pix ou boleto), para
comparar lojas do mesmo jeito.

## Telas

- **Produtos.** Campo para colar um link e a lista de produtos: primeiro os monitorados,
  depois os pausados e comprados. Cada um mostra o menor preço, a loja, o desconto sobre o
  valor médio e um switch para ligar ou pausar o monitoramento.
- **Página do produto.** Resumo (menor preço, valor médio, faixa do Google, gatilho do alerta),
  tabela de ofertas da mais barata para a mais cara, ofertas esperando aprovação, links extras
  do mesmo produto, alertas enviados e histórico de preços com gráfico e filtro por período e
  por loja.
- **Lojas.** Lojas liberadas e bloqueadas. Uma loja bloqueada deixa de ser consultada, some de
  todos os produtos e sai do valor médio.
- **Lixeira.** Produtos removidos. Dá para restaurar; depois de 30 dias são apagados de vez.

O menu mostra quantos produtos estão sendo monitorados, as lojas bloqueadas, os itens na
lixeira, se a SerpApi está ligada (tag verde "API ligada" ou vermelha "API desligada"), as
buscas usadas no mês e a hora da última verificação.

A interface se adapta de telas de 300 px até o desktop: menu embaixo em telas estreitas, uma
coluna de ícones em telas médias e o menu lateral completo em telas largas. Segue o tema claro
ou escuro do Windows.

## Limites e escolhas

- **No máximo 25 produtos monitorados ao mesmo tempo**, para caber nas 250 buscas por mês do
  plano grátis da SerpApi. Pausar, marcar como comprado ou mandar para a lixeira libera vaga.
- **Lojas que bloqueiam leitura automática** (Magalu, Casas Bahia e o Mercado Livre sem API)
  não são contornadas. O app não abre a página delas: o preço vem do Google Shopping e é
  atualizado na busca semanal, então o alerta dessas lojas pode chegar com até uma semana de
  atraso.
- **Sem SerpApi**, o app acompanha só o link que você colou e os links extras que adicionar.
- **Mesmo produto com nomes diferentes:** adicione os outros links na página do produto
  ("Adicionar link"). O app busca pelo que os nomes têm em comum e compara as ofertas com cada
  um.

## Instalação no Windows

1. Instale o [uv](https://docs.astral.sh/uv/) e, na pasta do projeto, rode:

   ```powershell
   uv sync
   ```

   Depois instale o Chromium dentro do `.venv` (é lá que o app procura):

   ```powershell
   $env:PLAYWRIGHT_BROWSERS_PATH="0"; uv run playwright install chromium
   ```

2. Copie `.env.example` para `.env` e preencha as chaves da SerpApi e do Mercado Livre. As duas
   são opcionais (veja [Chaves de API](#chaves-de-api)).

   ```powershell
   Copy-Item .env.example .env
   ```

3. Crie o atalho **Price Monitor** no menu Iniciar e na área de trabalho:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
   ```

4. Abra o **Price Monitor** pelo menu Iniciar. Para deixar na barra de tarefas, clique com o
   botão direito no atalho do menu Iniciar e escolha **Fixar na barra de tarefas**.

Como o app se comporta:

- Abre uma janela com o WebView2 do Windows e roda o monitor dentro dela. Ao abrir, cria ou
  atualiza o banco sozinho.
- Ao abrir de novo depois de um tempo fechado, se passou da hora da verificação, ela roda 1
  minuto depois.
- Abrir o atalho com o app já aberto só mostra um aviso: há um monitor por vez.
- Os links **Abrir loja** abrem no seu navegador padrão.
- Logs em `data\logs\app.log` e banco em `data\monitor.db`.

Para desinstalar:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
```

Isso remove os atalhos. A pasta `data\` (banco e logs) fica; apague à mão se quiser.

## Configuração (`.env`)

| Variável | Padrão | Para que serve |
|---|---|---|
| `SERPAPI_KEY` | vazio | Chave da SerpApi. Sem ela, a busca em outras lojas fica desligada. |
| `SERPAPI_MONTHLY_LIMIT` | `240` | O app para de buscar ao chegar neste número de buscas no mês. |
| `ML_CLIENT_ID`, `ML_CLIENT_SECRET`, `ML_REFRESH_TOKEN` | vazio | Credenciais da API do Mercado Livre. |
| `ML_MIN_REPUTATION_LEVEL` | `4` | Reputação mínima do vendedor do Mercado Livre (1 a 5). Lojas oficiais sempre passam. |
| `CHECK_INTERVAL_HOURS` | `6` | Intervalo entre as verificações de preço. |
| `DEFAULT_ALERT_THRESHOLD_PCT` | `5` | Quanto abaixo do valor médio (%) o preço precisa ficar para alertar. |
| `MATCH_AUTO_THRESHOLD`, `MATCH_PENDING_THRESHOLD` | `0.85`, `0.6` | Limiares da comparação de produtos: acima do primeiro entra sozinho; entre os dois, espera aprovação. |
| `REQUEST_MIN_DELAY_SECONDS` | `4` | Intervalo mínimo entre duas leituras do mesmo site. |
| `APP_HOST`, `APP_PORT` | `127.0.0.1`, `8765` | Endereço do servidor. Só aceita o próprio PC. |
| `DATABASE_URL` | `sqlite:///data/monitor.db` | Banco SQLite. |
| `DEBUG` | `false` | Liga a rota de teste de notificação. |

Depois de mudar o `.env`, feche e abra o app de novo.

## Chaves de API

### SerpApi (Google Shopping)

Crie uma conta grátis em serpapi.com (250 buscas por mês) e coloque a chave em `SERPAPI_KEY`.
Cada produto gasta 2 buscas no cadastro e 2 por semana, o que dá 9 a 11 por mês. As
verificações de 6 em 6 horas leem as lojas direto e não gastam buscas. O botão **Buscar ofertas
de novo**, na página do produto, refaz a busca na hora e gasta pelo menos 2 buscas.

O app confere o uso real na sua conta da SerpApi (essa consulta não gasta busca) e mostra no
menu.

### Mercado Livre

1. Entre em `https://developers.mercadolivre.com.br`, vá em **Minhas aplicações** e crie uma
   aplicação. Em **URI de redirect**, coloque uma URL https sua (ex.: `https://localhost/`; ela
   só precisa receber o código na barra de endereço).
2. Marque os escopos `offline_access` (é ele que dá o refresh token) e `read`.
3. Anote o **Client ID** e o **Client Secret**.
4. No navegador, abra o endereço abaixo, trocando `CLIENT_ID` e a URI de redirect:

   `https://auth.mercadolivre.com.br/authorization?response_type=code&client_id=CLIENT_ID&redirect_uri=https://localhost/`

   Autorize. O navegador vai para a URI de redirect com `?code=TG-...` no endereço. Copie o
   código; ele vence em poucos minutos.
5. Troque o código pelo refresh token:

   ```powershell
   Invoke-RestMethod -Method Post https://api.mercadolibre.com/oauth/token -Body @{grant_type="authorization_code"; client_id="CLIENT_ID"; client_secret="CLIENT_SECRET"; code="TG-..."; redirect_uri="https://localhost/"}
   ```

6. Coloque `ML_CLIENT_ID`, `ML_CLIENT_SECRET` e o `refresh_token` da resposta em
   `ML_REFRESH_TOKEN`, no `.env`.

Daí em diante o app renova o token sozinho e guarda o novo em `data\ml_token.json`. Se aparecer
"O Mercado Livre recusou o refresh token" no log, repita os passos 4 a 6 e apague
`data\ml_token.json`. Esses passos seguem a documentação do Mercado Livre conhecida até 2025; a
página de desenvolvedores não pôde ser conferida em 2026-11-29.

## Desenvolvimento

### Com Docker

Ambiente pronto (Python 3.12, uv, Chromium), com auto-reload e banco próprio, separado do banco
real. Requer Docker Desktop.

```powershell
docker compose up --build
```

Abra `http://127.0.0.1:8765`. Edições em `app/` recarregam o servidor sozinhas. Dentro do
Docker não há notificação do Windows: o alerta aparece só no log e na página do produto.

- O banco do container fica no volume `pm-data`. Para zerar: `docker compose down -v` (apaga os
  dados de desenvolvimento).
- Se o app nativo já estiver usando a porta 8765, suba em outra:
  `$env:DEV_PORT=8766; docker compose up`.
- O container lê o mesmo `.env`. O refresh token do Mercado Livre só vale uma vez, então use as
  credenciais do Mercado Livre só no container ou só no app nativo.
- Depois de mudar dependências no `pyproject.toml`: `docker compose run --rm app uv lock` e
  `docker compose build`.

### Sem janela, no Windows

`scripts\run.bat` sobe só o servidor, com logs no console (ou `uv run price-monitor`, depois de
`uv run alembic upgrade head`). As telas ficam em `http://127.0.0.1:8765`, e o app, se for
aberto, só mostra esse servidor.

Para testar a notificação, coloque `DEBUG=true` no `.env`, reinicie e rode:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8765/debug/test-notification
```

### Testes

```powershell
uv run pytest
```

```powershell
uv run ruff check .
```

No Docker: `docker compose run --rm app uv run pytest`.

Os testes não acessam a rede: usam páginas salvas em `tests/fixtures/` e APIs simuladas. Para
baixar de novo as páginas reais (quando uma loja mudar o layout), edite
`tests/fixtures/html/real/urls.txt` e rode:

```powershell
uv run python scripts/refresh_fixtures.py
```

## Estrutura

```text
app/
  desktop.py     janela do app (pywebview) com o servidor e o agendador dentro
  main.py        servidor FastAPI
  config.py, db.py, models.py, money.py, scheduler.py
  services/      preview, discovery (busca em outras lojas), matching (comparação),
                 pricing (valor médio), monitor (verificação e alerta), notifier,
                 history (gráfico e tabelas), products (lista, vagas, lixeira)
  sources/       fetcher, generic_jsonld, serpapi_shopping, mercadolivre,
                 stores/ (amazon, google_shopping)
  web/           routes.py, templates/ (Jinja2 + HTMX), static/ (app.css, htmx.min.js)
migrations/      Alembic
scripts/         install.ps1, uninstall.ps1, run.bat, seed_stores.py, refresh_fixtures.py
tests/           pytest + páginas e respostas de API salvas
docs/            ARQUITETURA.md
```

## Stack

Python 3.12 e uv · FastAPI e Uvicorn · Jinja2 e HTMX, sem CDN · SQLite, SQLModel e Alembic ·
httpx, extruct e selectolax para ler as páginas, com Playwright como plano B · APScheduler ·
pywebview (WebView2) · win11toast · rapidfuzz · pytest e ruff.
