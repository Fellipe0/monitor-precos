Monitor de preços pessoal: você cola o link de um produto, o app acha o mesmo produto em outras
lojas e avisa quando alguma vende bem abaixo do valor médio. Roda só no seu computador.

## Qual arquivo baixar

| Sistema | Arquivo |
|---|---|
| Windows 10 ou 11 (64 bits) | `PriceMonitor-<versão>-setup.exe` |
| Debian 12 ou mais novo (amd64) | `price-monitor_<versão>_amd64.deb` |
| Mac com Apple Silicon (M1 em diante) | `PriceMonitor-<versão>.dmg` |

## Como instalar

**Windows.** Abra o `setup.exe`. Como o instalador não tem assinatura digital, o Windows pode
mostrar "O Windows protegeu o computador": clique em **Mais informações** e em **Executar assim
mesmo**. Não pede senha de administrador.

**Debian.** No terminal, na pasta do download:

```
sudo apt install ./price-monitor_*_amd64.deb
```

O app aparece no menu como **Price Monitor** (ou rode `price-monitor`).

**Mac.** Abra o `.dmg` e arraste o **Price Monitor** para **Aplicativos**. Na primeira vez, o Mac
bloqueia porque o app não é assinado pela Apple: abra **Ajustes do Sistema > Privacidade e
Segurança** e clique em **Abrir Mesmo Assim**. Se aparecer "está danificado", rode no Terminal:

```
xattr -dr com.apple.quarantine "/Applications/Price Monitor.app"
```

## Bom saber

- Na primeira vez, o app pede uma chave da SerpApi, que é por onde ele procura o produto nas
  outras lojas. A conta é grátis (250 buscas por mês) em serpapi.com: copie a chave no painel
  e cole no app. Um PC que vai usar outro como principal (**Outro PC**) não precisa de chave.
- Atualizar: o app avisa quando sai uma versão nova. No Windows, clique em **Atualizar agora**:
  ele instala por cima e abre de novo. No Debian e no Mac, baixe e instale o arquivo novo por
  cima do antigo. Nos dois casos os dados continuam.

- Vários PCs: um fica como principal e os outros usam ele em **Outro PC**, com o código que
  aparece em **Aparelhos** no principal. Para um PC que só serve os outros, use o modo servidor
  (atalho **Price Monitor (servidor)** no Windows, ou `price-monitor --servidor`).
- Na primeira vez que abre, o app baixa o Chromium (uns 100 MB) em segundo plano. Ele é o plano
  B para ler a página das lojas que recusam a leitura simples. As lojas que bloqueiam leitura
  automática (Magalu, Casas Bahia) não são abertas: o preço delas vem da busca do Google.
- Banco, logs e configurações ficam na pasta do usuário, e desinstalar não apaga:
  - Windows: `%LOCALAPPDATA%\PriceMonitor`
  - Debian: `~/.local/share/price-monitor`
  - Mac: `~/Library/Application Support/PriceMonitor`
- O `.env` (Mercado Livre) vai nessa mesma pasta. As chaves da SerpApi são cadastradas no app.
- No Mac e no Linux, o alerta de preço é uma notificação simples, sem o botão **Abrir loja**.
