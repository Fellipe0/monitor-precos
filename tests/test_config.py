"""Pasta de dados por sistema e log em arquivo."""

import logging
from pathlib import Path

import pytest

from app import config


@pytest.mark.parametrize(
    ("platform", "env", "expected"),
    [
        ("win32", {"LOCALAPPDATA": "C:/Users/u/AppData/Local"},
         Path("C:/Users/u/AppData/Local/PriceMonitor")),
        ("linux", {"XDG_DATA_HOME": "/xdg"}, Path("/xdg/price-monitor")),
    ],
)  # fmt: skip
def test_user_data_dir(monkeypatch, platform, env, expected):
    """A pasta de dados do app instalado segue o padrão de cada sistema."""
    monkeypatch.setattr(config.sys, "platform", platform)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert config._user_data_dir() == expected


def test_user_data_dir_mac_and_linux_default(monkeypatch, tmp_path):
    """Sem variável de ambiente, Mac e Linux usam a pasta padrão do usuário."""
    monkeypatch.setattr(config.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(config.sys, "platform", "darwin")
    assert config._user_data_dir() == tmp_path / "Library/Application Support/PriceMonitor"
    monkeypatch.setattr(config.sys, "platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert config._user_data_dir() == tmp_path / ".local/share/price-monitor"


def test_in_container_looks_for_dockerenv(monkeypatch):
    """Dentro do Docker é detectado pelo arquivo /.dockerenv."""
    monkeypatch.setattr(config.Path, "exists", lambda self: self.as_posix() == "/.dockerenv")
    assert config._in_container()


def test_setup_logging_writes_to_data_dir_once(monkeypatch):
    """O log vai para <data_dir>/logs/app.log e não duplica ao configurar de novo."""
    root = logging.getLogger()
    before = list(root.handlers)
    monkeypatch.setattr(config, "_logging_ready", False)
    try:
        config.setup_logging()
        added = [h for h in root.handlers if h not in before]
        config.setup_logging()  # segunda chamada não duplica
        assert [h for h in root.handlers if h not in before] == added
        logging.getLogger("teste").info("olá log")
        for handler in added:
            handler.flush()
        log_file = config.settings.data_dir / "logs" / "app.log"
        assert "olá log" in log_file.read_text(encoding="utf-8")
        assert logging.getLogger("httpx").level == logging.WARNING
    finally:
        for handler in root.handlers[:]:
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(logging.WARNING)
