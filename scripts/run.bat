@echo off
rem Roda o Price Monitor com console, para ver os logs na hora.
rem O app do dia a dia (atalho "Price Monitor") roda o monitor dentro da própria janela.
cd /d "%~dp0.."
uv run price-monitor
