# Price Monitor

Monitor de preços pessoal que roda no seu computador (Windows, Debian ou Mac). Você cola o link
de um produto; o app acha o mesmo produto em outras lojas, calcula quanto ele costuma custar e
avisa com uma notificação do sistema quando alguma loja vende bem abaixo desse valor. Você compra por conta
própria, no seu navegador, e marca o produto como **comprado**.

- Custa R$ 0: usa o plano grátis da SerpApi (Google Shopping) e, se quiser, a API do Mercado
  Livre.
- Roda só no seu PC: não tem login, não tem nuvem e só aceita conexões do próprio computador.
- É um app com janela própria (atalho "Price Monitor" no menu do sistema). O monitor funciona
  **só enquanto o app está aberto**: fechar a janela para as verificações e os alertas. Para um
  PC que fica ligado servindo os outros, há o [modo servidor](#modo-servidor-sem-janela).
- Precisa de uma chave grátis da [SerpApi](#serpapi-google-shopping), que é por onde o app
  procura o produto nas outras lojas.
- Também monitora **voos**: origem, destino, datas, pessoas e se quer só voo direto. O app olha
  o Google Voos uma vez por dia e avisa quando o preço fica bem abaixo do normal (veja
  [Voos](#voos)).
- Tem app de celular (Android e iPhone) para ver produtos, voos, lojas e lixeira fora de casa,
  receber os alertas e adicionar produtos e voos: você lê um QR code da tela do PC e pronto. Sem
  conta e sem servidor nosso.

Detalhes de funcionamento, regras e decisões técnicas: [docs/ARQUITETURA.md](docs/ARQUITETURA.md).

## Como funciona

1. **Cadastro.** Você cola o link de um produto. O app lê a página e mostra uma prévia: nome,
   imagem, preço e loja. Em **Monitorar**, o produto é salvo. Link curto (bit.ly, amzn.to,
   meli.la...) é seguido até a loja. Se a loja bloqueia leitura automática, o nome sai do
   próprio link (ou você digita) e o preço vem da busca do Google.
2. **Busca em outras lojas.** Em segundo plano, o app procura o mesmo produto no Google Shopping
   (via SerpApi) e no Mercado Livre. Cada resultado passa por uma comparação de produtos (GTIN,
   capacidade, voltagem, cor, versão, número de bocas/serviços, acessório, título). Os parecidos
   entram sozinhos; os duvidosos esperam você aprovar ou rejeitar. A cada verificação, as
   ofertas que você não confirmou são comparadas de novo com as regras de hoje.
3. **Valor médio.** O app calcula quanto o produto costuma custar: a média de todos os preços
   achados, um ponto por dia (a mediana das lojas), começando pela faixa "O preço normalmente é de" do Google. Anúncio
   com preço absurdo (menos da metade ou mais do dobro da mediana) fica de fora, e preço sem
   atualização há mais de 3 semanas também.
4. **Verificação.** A cada 6 horas, com o app aberto, ele relê o preço de cada loja e guarda o
   histórico. Uma vez por semana, refaz a busca em outras lojas.
5. **Alerta.** Se uma loja fica 5% ou mais abaixo do valor médio, chega uma notificação do
   sistema (no Windows, com o botão **Abrir loja**) e, se houver celular conectado, outra no
   celular. A mesma oferta só alerta de novo depois de 24 horas ou se o preço cair mais.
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
  por loja. A lixeira de cada oferta tira só aquela oferta do produto: ela vai para **Ofertas
  que não coincidem**, sai do valor médio e não volta nas buscas (dá para devolver lá).
- **Lojas.** Lojas liberadas e bloqueadas. Uma loja bloqueada deixa de ser consultada, some de
  todos os produtos e sai do valor médio.
- **Lixeira.** Produtos removidos. Dá para restaurar; depois de 30 dias são apagados de vez.
- **Aparelhos.** Onde se conectam o celular e o outro PC. **Adicionar aparelho** abre um painel
  com o QR code (celular), o passo a passo do iPhone e do Android e o código para outro PC, com o
  botão **Copiar**; o código vale por 15 minutos e para um aparelho só. Um card por celular e por
  PC conectado (desde quando, último contato, alertas ligados ou não) com o botão **Remover**, o
  lápis para dar um apelido (para saber qual é qual; vazio volta ao nome do aparelho) e o estado
  da conexão com os relays.
- **Outro PC.** Liga este PC a um PC principal pelo código de conexão (ver abaixo).

### Outro PC usando o PC principal

Um PC fica como principal (o que monitora) e os outros, com o Price Monitor instalado, usam ele:

1. No principal, abra **Aparelhos**, clique em **Adicionar aparelho** e abra **Código para outro
   PC** (vale por 15 minutos e serve para um PC só).
2. No outro PC, abra **Outro PC** no menu, cole o código, dê um nome e clique em **Conectar**.

Dali em diante, o outro PC mostra as telas do principal e faz tudo o que dá para fazer nele:
adicionar e remover produtos, buscar ofertas, bloquear lojas, mudar chaves. Uma faixa no topo
diz qual PC está em uso. Funciona em casa ou fora, pelo mesmo caminho do celular (conexão direta
WebRTC combinada por relays Nostr, tudo cifrado com a chave do código). Enquanto estiver ligado a
um principal, o outro PC não verifica os próprios produtos; **Desconectar** em **Outro PC** volta
aos dados dele. Remover o PC em **Aparelhos**, no principal, corta o acesso na hora. O principal
precisa estar ligado com o app aberto (ou no modo servidor); a atualização de cada PC continua
sendo dele.

### Modo servidor (sem janela)

Para um PC que fica ligado servindo os outros: no Windows, o atalho **Price Monitor (servidor)**
no menu Iniciar (ou `PriceMonitor.exe --servidor`); no Debian, `price-monitor --servidor` no
terminal; no Mac, `"/Applications/Price Monitor.app/Contents/MacOS/PriceMonitor" --servidor`; do
código-fonte, `uv run price-monitor-server`. Ele roda o monitor sem janela e
mostra no terminal o QR code para o celular e o código para outro PC. Quando um código é usado ou
vence, aparece outro. Neste PC a tela continua em <http://127.0.0.1:8765/>; Ctrl+C para.

### App do celular

1. No PC, abra **Aparelhos** e clique em **Adicionar aparelho**. Aponte a câmera do celular
   para o QR code: ele abre o app (<https://fellipe0.github.io/monitor-precos/>).
2. No Android, o app já conecta; para ter o ícone, toque em **Instalar app**. No iPhone, o app
   pede para instalar antes (o código não é gasto): toque em Compartilhar e em **Adicionar à Tela
   de Início**, abra pelo ícone, toque em **Ler QR code** e aponte para o mesmo QR code.
3. A lista chega em segundos. Tocar num produto abre as lojas, o botão **Abrir loja** e o
   mesmo gráfico do PC (7 dias, 30 dias ou tudo, até um ano). O menu de baixo tem as abas do
   PC: **Produtos**, **Voos** (com a página de cada voo: opções de hoje, link do Google Voos e
   gráfico), **Lojas** (liberadas e bloqueadas), **Lixeira** e **Ajustes**. O alerta de voo,
   tocado, abre a página do voo.

Pelo celular dá para adicionar produto e voo: toque em **+ Adicionar** e cole o link (no
Android, também dá para usar **Compartilhar** na loja e escolher o Price Monitor). O link vai para
o PC, que lê a página, salva o produto e procura o mesmo item nas outras lojas, como se tivesse
sido colado no PC. Com o PC desligado, o produto fica guardado no celular em **Aguardando o PC** e
vai para ele sozinho quando o Price Monitor abrir, mesmo com o app do celular fechado. Do mesmo
jeito dá para pausar ou voltar a monitorar, marcar como comprado, mudar o gatilho do alerta,
mandar para a lixeira e restaurar (produtos e voos) e bloquear ou desbloquear loja: a tela já
mostra o resultado, marcado como **Aguardando o PC**, e o PC faz quando ligar. Apagar de vez
só no PC. Com o PC desligado ou o app fechado, ele mostra a lista
da última sincronização e avisa em cima que os preços não estão sendo atualizados. Os alertas
de preço baixo chegam no celular como notificação (no iPhone, só com o app na Tela de Início).
Funciona fora de casa, no 4G: o PC fala com o celular direto (WebRTC) quando dá, e deixa a lista
cifrada numa caixa postal em relays Nostr públicos para quando não dá.

## Voos

Na aba **Voos**, escolha ida e volta ou só ida, a origem e o destino (digite a cidade: "São
Paulo" já traz todos os aeroportos dela; a lista de aeroportos vem dentro do app e funciona sem
internet), as datas, as pessoas (adultos, crianças e bebês no colo) e, se quiser, **Só voo
direto**. Ao salvar, o app já busca o voo no Google Voos (pela mesma chave da SerpApi) e
depois busca de novo uma vez por dia. A mesma ideia dos produtos:

- **Menor preço**: o menor preço total da viagem para todas as pessoas, como o Google Voos
  mostra (em ida e volta, a viagem inteira), com as 3 melhores opções do dia (companhia, voo,
  horários da ida, escalas e duração).
- **Valor médio**: a média do menor preço de cada dia, começando pela faixa de preço normal que
  o Google informa para a viagem.
- **Alerta**: quando o preço fica 5% (ou o que você escolher) abaixo do valor médio, no PC e no
  celular, com o botão **Abrir no Google Voos**.
- **Quem vende**: a checagem traz também todas as lojas (agências e a companhia) que vendem o
  voo mais barato, com o preço de cada uma. A página do voo mostra essas "Lojas de hoje", da
  mais barata para a mais cara, cada uma com a companhia do voo; o menor preço e o alerta usam
  a loja mais barata. Quando o Google não traz as lojas, cada voo aparece vendido pela própria
  companhia.
- **MaxMilhas direto**: na mesma checagem, o app abre a busca da MaxMilhas no navegador dele
  (sem janela, sem gastar busca da SerpApi) e põe o preço dela nas lojas do mesmo voo, com o
  link para comprar lá. Se o Google Voos voltar vazio, o voo fica com o voo mais barato da
  MaxMilhas (só direto, se você pediu). Leva uns 25 segundos a mais por checagem.
- Cada checagem gasta até 3 buscas da SerpApi (a lista, a volta mais barata e as lojas), umas
  90 por mês por voo, e por isso cada voo **ocupa 11 vagas** de
  produto. No dia seguinte ao da ida, o voo é encerrado e para de gastar busca.

O menu mostra quantos produtos estão sendo monitorados, as lojas bloqueadas, os itens na
lixeira, se a SerpApi está ligada (tag verde "API ligada" ou vermelha "API desligada"), as
buscas usadas no mês e a hora da última verificação. Sem nenhuma chave da SerpApi, o app abre com
uma janela (fundo desfocado, com link para serpapi.com) que só some quando uma chave é salva. A
exceção é a tela **Outro PC**: um PC que vai usar outro como principal não precisa de chave
própria. Clicar na tag abre as chaves da SerpApi, onde dá para adicionar, trocar e remover
chaves.

As confirmações (buscar ofertas, bloquear loja, comprei, apagar para sempre) abrem uma janela
do próprio app, com o que vai acontecer e um botão com o nome da ação.

A interface se adapta de telas de 300 px até o desktop: menu embaixo em telas estreitas, uma
coluna de ícones em telas médias e o menu lateral completo em telas largas. Segue o tema claro
ou escuro do sistema.

## Limites e escolhas

- **No máximo 23 vagas por chave da SerpApi**, para caber nas 250 buscas por mês do plano
  grátis: cada produto monitorado ocupa 1 vaga e cada voo, 4. Com 2 chaves são 46. Pausar,
  marcar como comprado ou mandar para a lixeira libera vaga.
- **Lojas que bloqueiam leitura automática** (Magalu, Casas Bahia e o Mercado Livre sem API)
  não são contornadas. O app não abre a página delas: o preço vem do Google Shopping e é
  atualizado na busca semanal (as lojas já conhecidas, semana sim, semana não), então o alerta
  dessas lojas pode chegar com até duas semanas de atraso. Oferta que você confirmou e que o
  Google Shopping não lista nessa loja tem o preço procurado na busca comum do Google, pelo
  próprio link (1 busca da SerpApi por oferta).
- **Loja nova que apareceu só na busca** (Carrefour, Leroy Merlin...) começa sem ter a página
  aberta. Colar um link dela faz o app tentar: se a página abrir com preço, a loja passa a ser
  lida direto a cada verificação.
- **Sem chave da SerpApi** o app não abre: toda tela pede a chave (ver acima).
- **Mesmo produto com nomes diferentes:** adicione os outros links na página do produto
  ("Adicionar link"). O app busca pelo que os nomes têm em comum e compara as ofertas com cada
  um.
- **Busca que não acha o produto:** em "Termos da busca", na página do produto, clique no × dos
  termos que atrapalham (cor, voltagem, palavras soltas). Eles ficam fora também quando um
  link novo refaz a busca, e dá para devolvê-los com um clique.
- **Pack e kit:** produto novo vem com "Aceitar packs" desmarcado: a busca só traz anúncio de 1
  unidade. Marque a caixa na lista de ofertas dele para a busca trazer pack também: "Pack com 3"
  conta pelo preço por unidade, com o aviso de que a compra de 3 é obrigatória. Desmarcar de
  novo só para de trazer pack novo; os que já estão continuam sendo monitorados. Anúncio com
  preço de 2 a 4 unidades e sem a quantidade no nome fica esperando você confirmar.
- **Oferta para confirmar:** o card do produto fica com borda e bolinha amarelas. Abra o
  produto e responda "É o mesmo" ou "Não é" em "Confirme se esse produto coincide".

## Instalação

Baixe o instalador do seu sistema na página de
[releases](https://github.com/Fellipe0/monitor-precos/releases): `setup.exe` para Windows,
`.deb` para Debian 12 ou mais novo e `.dmg` para Mac com Apple Silicon. Os passos e avisos de
cada sistema estão na própria release.

Quando sai uma versão nova, o app mostra o aviso **Nova versão** no topo. No Windows, o botão
**Atualizar agora** instala por cima e abre o app de novo; os dados ficam onde estão.

No app instalado, banco, logs e `.env` ficam na pasta do usuário (`%LOCALAPPDATA%\PriceMonitor`,
`~/.local/share/price-monitor` ou `~/Library/Application Support/PriceMonitor`), e não em
`data\`. Para levar os dados de uma instalação pelo código-fonte, feche o app e copie o conteúdo
de `data\` e o `.env` para essa pasta. Antes, rode `scripts\uninstall.ps1`: ele remove o atalho
antigo, que tem o mesmo nome do novo.

## Instalação pelo código-fonte (Windows)

1. Instale o [uv](https://docs.astral.sh/uv/) e, na pasta do projeto, rode:

   ```powershell
   uv sync
   ```

   Depois instale o Chromium dentro do `.venv` (é lá que o app procura):

   ```powershell
   $env:PLAYWRIGHT_BROWSERS_PATH="0"; uv run playwright install chromium
   ```

2. Copie `.env.example` para `.env`. Ele só precisa ser preenchido para usar o Mercado Livre;
   as chaves da SerpApi são cadastradas no próprio app (veja [Chaves de API](#chaves-de-api)).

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

## Instalação pelo código-fonte (Linux e Mac)

Os mesmos passos, com os comandos do terminal:

```bash
uv sync
PLAYWRIGHT_BROWSERS_PATH=0 uv run playwright install chromium
cp .env.example .env
```

Para abrir com janela, `uv run python -m app.desktop`. No Linux a janela é Qt, que não vem no
`uv sync`: instale antes com `uv sync --group linux-app` (o mesmo grupo que o `.deb` usa). No
Mac a janela usa o WebKit do sistema e não precisa de nada a mais.

Sem janela, `uv run alembic upgrade head` e depois `uv run price-monitor`: as telas ficam em
<http://127.0.0.1:8765> no navegador. Banco e logs ficam em `data/`, como no Windows. No Linux, a
notificação de preço baixo usa o `notify-send` (pacote `libnotify-bin` no Debian); sem ele, o
alerta fica só no log e na página do produto.

## Configuração (`.env`)

| Variável | Padrão | Para que serve |
|---|---|---|
| `SERPAPI_MONTHLY_LIMIT` | `240` | Buscas por mês em cada chave da SerpApi. Ao chegar nele, o app passa para a próxima chave. |
| `ML_CLIENT_ID`, `ML_CLIENT_SECRET`, `ML_REFRESH_TOKEN` | vazio | Credenciais da API do Mercado Livre. |
| `ML_MIN_REPUTATION_LEVEL` | `4` | Reputação mínima do vendedor do Mercado Livre (1 a 5). Lojas oficiais sempre passam. |
| `CHECK_INTERVAL_HOURS` | `6` | Intervalo entre as verificações de preço. |
| `DEFAULT_ALERT_THRESHOLD_PCT` | `5` | Quanto abaixo do valor médio (%) o preço precisa ficar para alertar. |
| `MATCH_AUTO_THRESHOLD`, `MATCH_PENDING_THRESHOLD` | `0.85`, `0.6` | Limiares da comparação de produtos: acima do primeiro entra sozinho; entre os dois, espera aprovação. |
| `REQUEST_MIN_DELAY_SECONDS` | `4` | Intervalo mínimo entre duas leituras do mesmo site. |
| `APP_HOST`, `APP_PORT` | `127.0.0.1`, `8765` | Endereço do servidor. Só aceita o próprio PC. |
| `DATABASE_URL` | `sqlite:///data/monitor.db` | Banco SQLite. |
| `MOBILE_RELAYS`, `MOBILE_STUN_SERVERS` | 4 relays públicos, STUN do Google | Celular e outro PC: relays Nostr que combinam a conexão e guardam a caixa postal, e o servidor STUN da conexão direta. Lista em JSON: `MOBILE_RELAYS=["wss://nos.lol"]`. |
| `DEBUG` | `false` | Liga o log detalhado e a rota de teste de notificação. |

Depois de mudar o `.env`, feche e abra o app de novo.

## Chaves de API

### SerpApi (Google Shopping)

Crie uma conta grátis em serpapi.com (250 buscas por mês), copie a chave e cadastre no app:
clique na tag **API desligada** (ou **API ligada**) no menu e cole a chave em **Adicionar
chave**. O app confere a chave na SerpApi sem gastar busca. A tela mostra só os 4 últimos
caracteres de cada chave.

Dá para cadastrar várias chaves (uma por conta). O app usa a primeira até chegar em
`SERPAPI_MONTHLY_LIMIT` buscas no mês e passa para a próxima; se a SerpApi avisar que a conta
acabou as buscas antes disso, ele também passa. O limite do mês e o máximo de produtos
monitorados somam as chaves: 2 chaves dão 480 buscas e 46 produtos.

A busca do produto pega a lista do Google Shopping (1 busca), com kit e unidade juntos, e
abre os produtos da lista que batem pelo nome para ver as lojas e os links (1 busca cada).
No cadastro, ao adicionar link e no botão **Buscar ofertas de novo** abre até 5 (até 6
buscas); na busca automática de toda semana, 1 (2 buscas): numa semana o de várias lojas, para
atualizar os preços, na outra o de loja que o produto ainda não tem. Isso dá umas 9 buscas por
produto por mês, mais até 6 no mês do cadastro. Oferta confirmada de loja que bloqueia leitura e
que a lista do Google não atualizou gasta mais 1 busca, a do próprio link na busca comum do
Google. As verificações de 6 em 6 horas leem as lojas direto e não gastam buscas.

O app confere o uso real de cada conta na SerpApi (essa consulta não gasta busca) e mostra no
menu e na janela das chaves.

Quem usava uma versão anterior com `SERPAPI_KEY` no `.env`: na atualização, essa chave vira a
primeira da lista. Depois disso o app não lê mais essa linha, e ela pode ser apagada.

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

### Gerar uma release

1. Suba a versão em `pyproject.toml` (com `uv version 0.2.0`, que acerta também o `uv.lock`) e
   em `app/__init__.py` (as duas iguais; um teste confere) e faça o merge na `main`.
2. Crie e envie a tag:

   ```powershell
   git tag v0.2.0; git push origin v0.2.0
   ```

   Sem o repositório no PC, pelo site: **Actions > Release > Run workflow**, deixe a branch
   `main`, marque **Publicar** e clique em **Run workflow**. A tag sai com a versão do
   `pyproject.toml`.

O workflow `.github/workflows/release.yml` compila os três instaladores (PyInstaller, em
`packaging/`), instala e abre cada um numa máquina limpa e publica a release com os arquivos.
O `.dmg` entra na release quando o job do Mac termina. Se o GitHub ficar sem máquina Mac e
cancelar o job, abra a execução em **Actions** e use **Re-run failed jobs**. Para só testar, sem publicar: **Actions > Release > Run workflow** (os instaladores ficam nos
artefatos da execução).

Com a release publicada, o app instalado avisa da versão nova em até meia hora, sem precisar
reabrir. No Windows, **Atualizar agora** baixa o instalador, fecha o app, instala por cima e
abre de novo, com os produtos, o histórico e as chaves no lugar. No Debian e no Mac o aviso
leva à página da release.

### Testes

```powershell
uv run pytest            # todos os testes
uv run pytest --cov      # com cobertura (falha abaixo de 95%)
uv run ruff check .
uv run ruff format --check .
```

Com o `make` instalado, os mesmos comandos têm atalho: `make check` (lint e formatação, como
no CI), `make format` (formata), `make test`, `make cov` e `make help` para ver todos.

O lint também confere as docstrings: toda função, classe e módulo tem docstring no formato
[Google](https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings), com o
texto em português e as seções `Args:`, `Returns:`, `Yields:`, `Raises:` e `Attributes:`.

App do celular (precisa do Node 22):

```powershell
cd mobile
npm ci
npm test                    # testes de unidade (vitest)
npm run build; npm run e2e  # PC de verdade + relay local + celular no Chromium lendo o QR code
```

No Docker: `docker compose run --rm app uv run pytest`. No GitHub, o workflow **Testes** roda
tudo isso a cada push e pull request: os testes do Python em Linux e Windows, e os do app do
celular em Linux.

O desenvolvimento segue TDD: toda mudança de comportamento começa por um teste que falha,
depois vem o código que o faz passar, e por fim a limpeza com os testes verdes. Correção de bug
começa por um teste que reproduz o bug. Detalhes em [CLAUDE.md](CLAUDE.md).

Os testes não dependem de nada do seu PC: cada um tem banco SQLite em memória e pasta `data/`
temporária, ignora o `.env` e as variáveis de ambiente (chaves da SerpApi, do Mercado Livre),
não abre conexão fora de 127.0.0.1 (nem pelo proxy) e nunca abre o Chromium. Um teste que tente
sair para a internet falha com `NetworkBlocked`. Eles usam páginas salvas em
`tests/fixtures/` e APIs simuladas (`httpx.MockTransport`, `monkeypatch`). Para
baixar de novo as páginas reais (quando uma loja mudar o layout), edite
`tests/fixtures/html/real/urls.txt` e rode o comando abaixo. Ele salva só os trechos que os
leitores usam (Open Graph, JSON-LD sem a descrição, microdata e os campos da Amazon), não a
página inteira da loja:

```powershell
uv run python scripts/refresh_fixtures.py
```

## Estrutura

```text
app/
  desktop.py     janela do app (pywebview) com o servidor e o agendador dentro
  server.py      modo servidor (sem janela, códigos de conexão no terminal)
  main.py        servidor FastAPI
  config.py, db.py, models.py, money.py, scheduler.py
  services/      preview e adding (cadastro), discovery (busca em outras lojas), matching
                 (comparação), pricing (valor médio), monitor (verificação e alerta),
                 notifier, history (gráfico e tabelas), listing, products (lista, vagas,
                 lixeira), updater (versão nova)
  sources/       fetcher, generic_jsonld, serpapi_shopping, mercadolivre,
                 stores/ (amazon, google_shopping)
  mobile/        celular e outro PC: crypto, devices (pareamento), snapshot (a lista), sync
                 (relays e WebRTC), push (Web Push), alerts, selftest, link (este PC usando
                 um principal), tunnel (páginas pelo canal direto)
  web/           routes.py, mobile.py, link.py (repasse para o principal), templates/
                 (Jinja2 + HTMX), static/ (app.css, htmx.min.js)
mobile/          app do celular (PWA, JavaScript): src/, public/, test/ (vitest), e2e/
migrations/      Alembic
scripts/         install.ps1, uninstall.ps1, run.bat, seed_stores.py, refresh_fixtures.py
packaging/       PyInstaller (price_monitor.spec) e os instaladores: windows.iss,
                 build_deb.sh, build_dmg.sh, smoke_test.sh (usado pelo workflow de release),
                 release-notes.md (texto de cada release)
tests/           pytest + páginas e respostas de API salvas
docs/            ARQUITETURA.md
Makefile         atalhos de desenvolvimento (make help)
```

## Stack

Python 3.12 e uv · FastAPI e Uvicorn · Jinja2 e HTMX, sem CDN · SQLite, SQLModel e Alembic ·
httpx, extruct e selectolax para ler as páginas, com Playwright como plano B · APScheduler ·
pywebview (WebView2 no Windows, Qt/PySide6 no Linux, WebKit no Mac) · win11toast · rapidfuzz ·
pytest e ruff. Celular: aiortc (WebRTC),
coincurve (Nostr), pywebpush, segno (QR code) e websockets no PC; PWA em JavaScript puro com
@noble/curves, jsQR, esbuild e vitest.

## Licença

GPL-3.0: veja [LICENSE](LICENSE). Pode usar, estudar e alterar; quem distribuir uma versão
alterada tem de publicar o código dela com a mesma licença.
