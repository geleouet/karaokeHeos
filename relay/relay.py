"""Relais karaoké : fait passer les messages entre les téléphones et le PC de la TV.

Le PC (l'« hôte ») ouvre une connexion WebSocket sortante vers /ws/host et y
déclare un code de salle. Les téléphones ouvrent /<CODE> (page mobile), qui se
connecte à /ws/room/<CODE>. Le relais ne connaît rien au karaoké : il transmet.

  téléphone -> relais -> hôte : {"from": cid, "msg": <message du téléphone>}
  relais -> hôte              : {"event": "join"|"leave", "cid": cid}
  hôte -> relais              : {"to": cid | "*", "msg": <message>}
  relais -> téléphone         : <message> tel quel, ou {"t": "host_offline"}
  hôte -> relais              : {"lan": "192.168.x.y"}, son adresse sur le réseau de la maison

L'appli d'une TV demande /tv/pc pour trouver le PC : le relais ne donne cette adresse qu'à un appareil sorti
sur Internet par la même box que le PC. La TV parle ensuite au PC directement.

Configuration par variables d'environnement :
  KARAOKE_HOST_TOKEN  secret partagé avec le PC (obligatoire)
  KARAOKE_BIND        adresse d'écoute (défaut 127.0.0.1)
  KARAOKE_PORT        port d'écoute (défaut 9200)
"""

import asyncio
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path

from aiohttp import WSMsgType, web

log = logging.getLogger("relay")

ROOM_RE = re.compile(r"^[A-Z]{4}$")
STATIC = Path(__file__).with_name("static")
MAX_CLIENTS_PER_ROOM = 60
MAX_CLIENT_MSG = 16 * 1024
MAX_HOST_MSG = 1024 * 1024
RATE_BURST = 20          # messages d'un téléphone acceptés d'un coup
RATE_PER_SEC = 2.0       # puis ce débit moyen
ROOM_GRACE_SEC = 6 * 3600  # une salle sans hôte disparaît après ce délai


class Room:
    def __init__(self, code: str):
        self.code = code
        self.host: web.WebSocketResponse | None = None
        self.clients: dict[str, web.WebSocketResponse] = {}
        self.host_lost_at = 0.0
        self.host_at = 0.0
        self.origin = ""     # adresse publique d'où vient l'hôte
        self.lan = ""        # son adresse sur le réseau de la maison, s'il l'a dite


class Bucket:
    """Seau à jetons : limite le débit de messages d'un téléphone."""

    def __init__(self):
        self.tokens = float(RATE_BURST)
        self.last = time.monotonic()

    def take(self) -> bool:
        now = time.monotonic()
        self.tokens = min(RATE_BURST, self.tokens + (now - self.last) * RATE_PER_SEC)
        self.last = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False


rooms: dict[str, Room] = {}


def origin_of(request: web.Request) -> str:
    """Adresse publique du demandeur : nginx, seul à joindre le relais, l'écrit lui-même dans X-Forwarded-For."""
    return request.headers.get("X-Forwarded-For") or request.remote or ""


def lan_address(value) -> str:
    """`value` si c'est une adresse IPv4 de réseau privé, sinon rien."""
    try:
        ip = ipaddress.IPv4Address(value) if isinstance(value, str) else None
    except ValueError:
        return ""
    return str(ip) if ip is not None and ip.is_private else ""


async def send(ws: web.WebSocketResponse | None, payload) -> None:
    if ws is None or ws.closed:
        return
    try:
        await ws.send_str(payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False))
    except (ConnectionResetError, RuntimeError):
        pass


async def ws_host(request: web.Request) -> web.WebSocketResponse:
    token = request.app["token"]
    given = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not hmac.compare_digest(given.encode(), token.encode()):
        raise web.HTTPUnauthorized()
    code = request.query.get("room", "")
    if not ROOM_RE.match(code):
        raise web.HTTPBadRequest(text="code de salle : 4 lettres majuscules")

    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=MAX_HOST_MSG)
    await ws.prepare(request)

    room = rooms.setdefault(code, Room(code))
    if room.host is not None and not room.host.closed:
        log.info("salle %s : nouvel hôte, l'ancien est remplacé", code)
        await room.host.close(code=4000, message=b"remplace")
    room.host = ws
    room.host_at = time.monotonic()
    room.origin, room.lan = origin_of(request), ""
    log.info("salle %s : hôte connecté (%d téléphones)", code, len(room.clients))
    for cid in list(room.clients):
        await send(ws, {"event": "join", "cid": cid})

    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
                if isinstance(data, dict) and "lan" in data:
                    room.lan = lan_address(data["lan"])
                    continue
                to, body = data["to"], data["msg"]
            except (ValueError, KeyError, TypeError):
                continue
            text = json.dumps(body, ensure_ascii=False)
            if to == "*":
                await asyncio.gather(*(send(c, text) for c in list(room.clients.values())))
            else:
                await send(room.clients.get(to), text)
    finally:
        if room.host is ws:
            room.host = None
            room.host_lost_at = time.monotonic()
            log.info("salle %s : hôte déconnecté", code)
            await asyncio.gather(*(send(c, {"t": "host_offline"}) for c in list(room.clients.values())))
    return ws


async def ws_room(request: web.Request) -> web.WebSocketResponse:
    code = request.match_info["code"].upper()
    room = rooms.get(code)
    if room is None:
        raise web.HTTPNotFound(text="salle inconnue")
    if len(room.clients) >= MAX_CLIENTS_PER_ROOM:
        raise web.HTTPServiceUnavailable(text="salle pleine")

    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=MAX_CLIENT_MSG)
    await ws.prepare(request)
    cid = secrets.token_hex(6)
    room.clients[cid] = ws
    bucket = Bucket()
    if room.host is None:
        await send(ws, {"t": "host_offline"})
    else:
        await send(room.host, {"event": "join", "cid": cid})

    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT or not bucket.take():
                continue
            try:
                body = json.loads(msg.data)
            except ValueError:
                continue
            if room.host is None:
                await send(ws, {"t": "host_offline"})
            else:
                await send(room.host, {"from": cid, "msg": body})
    finally:
        room.clients.pop(cid, None)
        await send(room.host, {"event": "leave", "cid": cid})
    return ws


async def page_room(request: web.Request) -> web.StreamResponse:
    code = request.match_info["code"].upper()
    if not ROOM_RE.match(code):
        raise web.HTTPNotFound()
    if code != request.match_info["code"]:
        raise web.HTTPFound(f"/{code}")
    return web.FileResponse(STATIC / "remote.html", headers={"Cache-Control": "no-cache"})


async def page_home(request: web.Request) -> web.StreamResponse:
    return web.FileResponse(STATIC / "home.html", headers={"Cache-Control": "no-cache"})


async def tv_pc(request: web.Request) -> web.Response:
    """Où est le PC, pour l'appli d'une TV de la même maison : {"pc": "192.168.x.y"}, ou {"pc": null}."""
    origin = origin_of(request)
    here = [r for r in rooms.values() if r.host is not None and r.lan and origin and r.origin == origin]
    pc = max(here, key=lambda r: r.host_at).lan if here else None
    return web.json_response({"pc": pc}, headers={"Cache-Control": "no-store"})


async def healthz(request: web.Request) -> web.Response:
    hosts = sum(1 for r in rooms.values() if r.host is not None)
    phones = sum(len(r.clients) for r in rooms.values())
    return web.json_response({"ok": True, "rooms": len(rooms), "hosts": hosts, "phones": phones})


async def sweep_rooms(app: web.Application) -> None:
    while True:
        await asyncio.sleep(600)
        now = time.monotonic()
        for code, room in list(rooms.items()):
            if room.host is None and (not room.clients or now - room.host_lost_at > ROOM_GRACE_SEC):
                for c in list(room.clients.values()):
                    await c.close()
                rooms.pop(code, None)
                log.info("salle %s supprimée", code)


async def start_sweeper(app: web.Application):
    task = asyncio.create_task(sweep_rooms(app))
    yield
    task.cancel()


def make_app(token: str) -> web.Application:
    app = web.Application()
    app["token"] = token
    app.cleanup_ctx.append(start_sweeper)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/tv/pc", tv_pc)
    app.router.add_get("/ws/host", ws_host)
    app.router.add_get("/ws/room/{code}", ws_room)
    app.router.add_static("/static/", STATIC)
    app.router.add_get("/", page_home)
    app.router.add_get("/{code}", page_room)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    token = os.environ.get("KARAOKE_HOST_TOKEN", "")
    if len(token) < 24:
        raise SystemExit("KARAOKE_HOST_TOKEN manquant ou trop court (24 caractères minimum)")
    web.run_app(
        make_app(token),
        host=os.environ.get("KARAOKE_BIND", "127.0.0.1"),
        port=int(os.environ.get("KARAOKE_PORT", "9200")),
        access_log=None,
    )


if __name__ == "__main__":
    main()
