@echo off
rem Roda o Price Monitor com console, para ver os logs na hora.
rem A tarefa agendada (install_startup.ps1) usa pythonw direto, sem janela.
cd /d "%~dp0.."
uv run price-monitor
