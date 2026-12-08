# Atalhos de desenvolvimento. Tudo roda pelo uv, no ambiente do projeto (.venv).
# No Windows, o make vem com o Git Bash, o WSL ou `winget install GnuWin32.Make`; sem ele,
# rode direto os comandos de cada alvo.

.DEFAULT_GOAL := help
.PHONY: help install format lint lint-fix check test cov

help: ## Lista os alvos
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-9s %s\n", $$1, $$2}'

install: ## Instala as dependências (inclusive as de desenvolvimento)
	uv sync

format: ## Formata o código com o ruff
	uv run ruff format .
	uv run ruff check --select I --fix .

lint: ## Confere lint (inclusive as docstrings Google) sem alterar nada
	uv run ruff check .

lint-fix: ## Corrige o que o ruff sabe corrigir sozinho
	uv run ruff check --fix .

check: ## Lint e formatação, como no CI (não altera nada)
	uv run ruff check .
	uv run ruff format --check .

test: ## Roda os testes
	uv run pytest

cov: ## Roda os testes com cobertura (falha abaixo de 95%)
	uv run pytest --cov
