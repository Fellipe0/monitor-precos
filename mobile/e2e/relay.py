"""Relay Nostr local para o teste de ponta a ponta (o mesmo dos testes do PC)."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))

from mobile_relay import FakeRelay  # noqa: E402

relay = FakeRelay()
print(relay.url, flush=True)
while True:
    time.sleep(3600)
