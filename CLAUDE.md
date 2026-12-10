# Price Monitor: regras para quem mexe no código

App desktop de monitoramento de preços (FastAPI + SQLModel + pywebview). Código aberto:
nada no repositório pode depender de dados de uma máquina específica.

## TDD é obrigatório

1. **Vermelho**: escreva primeiro o teste que descreve o comportamento novo (ou reproduz o
   bug) e rode-o para ver falhar pelo motivo certo.
2. **Verde**: escreva o mínimo de código para o teste passar.
3. **Limpeza**: refatore com os testes verdes.

Nenhuma mudança de comportamento entra sem teste. Antes de abrir PR:

```bash
uv run ruff check . && uv run ruff format --check .   # ou: make check
uv run pytest --cov   # ou: make cov; falha se a cobertura de app/ cair abaixo de 95%
```

## Como os testes ficam isolados (tests/conftest.py)

- Configurações voltam aos padrões do código: `.env` e variáveis de ambiente não contam.
  Para testar uma configuração, `monkeypatch.setattr(settings, "campo", valor)`.
- `settings.data_dir` é uma pasta temporária por teste; o banco é SQLite em memória
  (fixtures `engine`, `session`, `client`). Teste com outra thread usando o banco
  (sincronização do celular, modo servidor, outro PC) troca a fixture `engine` por um banco
  em arquivo no `tmp_path` (ver `tests/test_pc_link.py`).
- Celular e outro PC são testados com o relay Nostr de mentira de `tests/mobile_relay.py`
  (`FakeRelay`, `Phone`, `wait_for`), em 127.0.0.1.
- Rede bloqueada: DNS e conexões só para 127.0.0.1 (erro `NetworkBlocked`), proxy removido.
  Simule HTTP com `httpx.MockTransport` e DNS com `monkeypatch` em `socket.getaddrinfo`.
- Playwright é substituído por um módulo falso; o Chromium real nunca abre. Para testar o
  caminho do navegador, coloque um falso em `sys.modules["playwright.sync_api"]`
  (ver `tests/test_fetcher_paths.py`).
- Páginas de loja ficam em `tests/fixtures/` (reduzidas por `scripts/refresh_fixtures.py`);
  nunca salve chaves, tokens ou dados pessoais em fixtures.

## Nome de branch

Toda branch segue `<tipo>/<descricao>`, sem exceção:

- `<tipo>` diz a natureza da mudança: `feat/` (funcionalidade nova), `fix/` (correção de bug),
  `hotfix/` (correção urgente direto para a versão publicada), `docs/` (só documentação),
  `tests/` (só testes), `refactor/` (muda o código sem mudar o comportamento), `chore/`
  (dependências, configuração, versão, CI e manutenção).
- `<descricao>` é em inglês, em minúsculas, com as palavras separadas por `-` (nada de `_`,
  espaço ou camelCase), e diz o que a mudança faz. Ex.: `feat/device-nickname`,
  `fix/duplicate-price-alert`, `chore/release-0-4-4`.
- Nada de nome genérico ou gerado (`claude/project-thread-0ouirc`, `update`, `changes`) nem
  de sufixo aleatório ou numérico. Se a sessão começou numa branch com nome automático,
  renomeie com `git branch -m <tipo>/<descricao>` antes do primeiro push.

## Convenções

- Textos de interface, logs e testes em português.
- Nome de teste descreve o comportamento (`test_offer_the_user_rejected_never_comes_back`).
- Toda função nova (pública ou privada, inclusive as internas e as de teste) tem type hints
  em todos os parâmetros e no retorno, inclusive `-> None`. O ruff não cobra: confira você.
- Toda função, classe e módulo tem docstring no formato Google (`Args:`, `Returns:`,
  `Yields:`, `Raises:`, `Attributes:`), com o texto em português. Teste leva só o resumo do
  comportamento; helpers e fixtures levam as seções. O ruff (regras `D`) cobra só o que é
  público: funções privadas (`_nome`), funções internas e `migrations/versions/` ficam por
  sua conta. Migration nova sai do template (`uv run alembic revision -m "..."`), que já
  gera `upgrade` e `downgrade` com docstring.
- Atalhos para montar dados: `tests/helpers.py` (`make_product`, `make_offer`, `snapshot`).
