"""Relay Nostr mínimo para testar a prova de conceito sem internet (só 127.0.0.1).

Repassa eventos efêmeros, guarda o mais recente de cada evento endereçável (kind + autor + "d")
e responde REQ com os filtros que a prova de conceito usa (kinds, authors, #p, #d, since).
"""

import asyncio
import json
import sys

import websockets

stored: dict[tuple, dict] = {}
subs: dict = {}  # websocket -> {sub_id: filter}


def matches(flt: dict, ev: dict) -> bool:
    if "kinds" in flt and ev["kind"] not in flt["kinds"]:
        return False
    if "authors" in flt and ev["pubkey"] not in flt["authors"]:
        return False
    if "since" in flt and ev["created_at"] < flt["since"]:
        return False
    for key, values in flt.items():
        if key.startswith("#"):
            tag = key[1:]
            if not any(t[0] == tag and t[1] in values for t in ev["tags"]):
                return False
    return True


async def handler(ws):
    subs[ws] = {}
    try:
        async for raw in ws:
            msg = json.loads(raw)
            if msg[0] == "EVENT":
                ev = msg[1]
                if 30000 <= ev["kind"] < 40000:
                    d = next((t[1] for t in ev["tags"] if t[0] == "d"), "")
                    stored[(ev["kind"], ev["pubkey"], d)] = ev
                await ws.send(json.dumps(["OK", ev["id"], True, ""]))
                for other, flts in list(subs.items()):
                    for sid, flt in flts.items():
                        if matches(flt, ev):
                            await other.send(json.dumps(["EVENT", sid, ev]))
            elif msg[0] == "REQ":
                sid, flt = msg[1], msg[2]
                subs[ws][sid] = flt
                for ev in stored.values():
                    if matches(flt, ev):
                        await ws.send(json.dumps(["EVENT", sid, ev]))
                await ws.send(json.dumps(["EOSE", sid]))
            elif msg[0] == "CLOSE":
                subs[ws].pop(msg[1], None)
    finally:
        subs.pop(ws, None)


async def main(port: int) -> None:
    async with websockets.serve(handler, "127.0.0.1", port):
        print(f"relay local em ws://127.0.0.1:{port}", flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 7447))
