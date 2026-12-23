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

Une TV qui ne peut pas le joindre ainsi passe par le relais, si le PC l'accepte :
  TV -> relais /tv/lier       : {"code": "123456", "wait": …}, le code s'affiche ; puis /tv/lier?wait=… : {"key": …}
  hôte -> relais              : {"pair": "123456", "key": <clé>}, code tapé sur un téléphone de la salle
  relais -> hôte              : {"event": "paired", "code": "123456", "ok": true | false}
  hôte -> relais              : {"tvs": [<SHA-256 des clés acceptées>]}
  TV -> relais /e/<clé>/…     : ce qu'elle demanderait au PC (écran, vidéos, /ws/tv)
  TV -> relais /e/<clé>/billet : {"media": <billet>}, puis /m/<billet>/<fichier> : une vidéo, en HTTP simple (le
                                lecteur des vieilles TV refuse le HTTPS) ; le billet ne donne droit à rien d'autre
  relais -> hôte              : {"event": "open", "pipe": id, "path": …, "query": …, "range": …}
  hôte -> relais              : {"pipe": id, "status", "type", "body"}, ou une liaison /ws/pipe?id=… (vidéo, /ws/tv)

Configuration par variables d'environnement :
  KARAOKE_HOST_TOKEN  secret partagé avec le PC (obligatoire)
  KARAOKE_BIND        adresse d'écoute (défaut 127.0.0.1)
  KARAOKE_PORT        port d'écoute (défaut 9200)
"""

import asyncio
import base64
import hashlib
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
PAIR_SEC = 600           # durée de vie d'un code affiché par une TV
PAIRS_MAX = 200          # codes en attente en tout,
PAIRS_PER_ORIGIN = 4     # et par adresse publique
TV_ASKS_MAX = 24         # demandes de TV en cours, par salle
TV_ANSWER_SEC = 15       # attente de la réponse du PC
TV_PATH = re.compile(r"/(ping|report|qr\.svg|tv/[\w.-]+|affiche/[\w.-]+|media/[\w.-]+|ws/tv)", re.ASCII)
KEPT = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")


class Room:
    def __init__(self, code: str):
        self.code = code
        self.host: web.WebSocketResponse | None = None
        self.clients: dict[str, web.WebSocketResponse] = {}
        self.host_lost_at = 0.0
        self.host_at = 0.0
        self.origin = ""     # adresse publique d'où vient l'hôte
        self.lan = ""        # son adresse sur le réseau de la maison, s'il l'a dite
        self.tvs: set[str] = set()   # empreintes des clés des TV qu'il accepte
        self.asks: set[asyncio.Future] = set()                 # demandes de TV en cours
        self.pipes: dict[web.WebSocketResponse, str] = {}      # tuyaux ouverts -> empreinte de la TV servie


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
waiting: dict[str, asyncio.Future] = {}   # demande d'une TV -> réponse du PC (petite réponse, ou tuyau)
pairs: dict[str, dict] = {}               # code affiché par une TV -> {"wait", "origin", "at", "key"}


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


def host_only(request: web.Request) -> None:
    given = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not hmac.compare_digest(given.encode(), request.app["token"].encode()):
        raise web.HTTPUnauthorized()


async def close_pipes(room: Room, keep: set[str] = frozenset()) -> None:
    await asyncio.gather(*(ws.close() for ws, tv in list(room.pipes.items()) if tv not in keep), return_exceptions=True)


async def host_says(room: Room, data: dict) -> bool:
    """Ce que le PC dit au relais lui-même ; faux si le message est pour un téléphone."""
    if "lan" in data:
        room.lan = lan_address(data["lan"])
    elif "tvs" in data:
        room.tvs = {h for h in data["tvs"][:50] if isinstance(h, str)} if isinstance(data["tvs"], list) else set()
        await close_pipes(room, room.tvs)
    elif "pair" in data:
        code, key = str(data["pair"]), data.get("key")
        pair = live_pairs().get(code)
        ok = pair is not None and pair["key"] is None and isinstance(key, str) and len(key) >= 24
        if ok:
            pair["key"] = key
            room.tvs.add(hashlib.sha256(key.encode()).hexdigest())
        await send(room.host, {"event": "paired", "code": code, "ok": ok})
    elif "pipe" in data:
        answer = waiting.get(str(data["pipe"]))
        if answer is not None and not answer.done():
            answer.set_result(data)
    else:
        return False
    return True


async def ws_host(request: web.Request) -> web.WebSocketResponse:
    host_only(request)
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
    room.origin, room.lan, room.tvs = origin_of(request), "", set()
    log.info("salle %s : hôte connecté (%d téléphones)", code, len(room.clients))
    for cid in list(room.clients):
        await send(ws, {"event": "join", "cid": cid})

    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
                if isinstance(data, dict) and "to" not in data and await host_says(room, data):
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
            for answer in list(room.asks):
                answer.cancel()
            await close_pipes(room)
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


# ---------- TV qui passe par le relais ----------
def live_pairs() -> dict[str, dict]:
    now = time.monotonic()
    for code in [c for c, p in pairs.items() if now - p["at"] > PAIR_SEC]:
        del pairs[code]
    return pairs


async def tv_pair(request: web.Request) -> web.Response:
    """Sans « wait » : un nouveau code à afficher. Avec : la clé, une seule fois, dès que le PC a accepté le code."""
    live, wait, origin = live_pairs(), request.query.get("wait"), origin_of(request)
    headers = {"Cache-Control": "no-store"}
    if wait:
        code = next((c for c, p in live.items() if hmac.compare_digest(p["wait"].encode(), wait.encode())), None)
        if code is None:
            raise web.HTTPNotFound(text="code expiré")
        key = live[code]["key"]
        if key is not None:
            del live[code]
        return web.json_response({"key": key}, headers=headers)
    mine = [c for c, p in live.items() if p["origin"] == origin]   # du plus ancien au plus récent
    for code in mine[:max(0, len(mine) - PAIRS_PER_ORIGIN + 1)]:
        del live[code]
    if len(live) >= PAIRS_MAX:
        raise web.HTTPServiceUnavailable(text="trop de codes en attente")
    while (code := f"{secrets.randbelow(10 ** 6):06d}") in live:
        pass
    live[code] = {"wait": secrets.token_urlsafe(24), "origin": origin, "at": time.monotonic(), "key": None}
    return web.json_response({"code": code, "wait": live[code]["wait"]}, headers=headers)


async def ws_pipe(request: web.Request) -> web.WebSocketResponse:
    """Le tuyau que le PC ouvre pour répondre à une demande : la TV servie en dispose, puis il se ferme."""
    host_only(request)
    answer = waiting.get(request.query.get("id", ""))
    if answer is None or answer.done():
        raise web.HTTPNotFound()
    # Pas de battement ici : une TV qui ne lit plus (mémoire pleine) retiendrait la réponse du PC au battement,
    # et le tuyau serait coupé à tort. La liaison du PC a le sien, et sa perte ferme les tuyaux.
    ws = web.WebSocketResponse(max_msg_size=MAX_HOST_MSG)
    await ws.prepare(request)
    done = asyncio.Event()
    if not answer.done():
        answer.set_result((ws, done))
        await done.wait()
    await ws.close()
    return ws


def ticket_of(app: web.Application, tv: str) -> str:
    """Le billet des vidéos d'une TV : il se recalcule, le relais n'a rien à retenir, et il tombe avec elle."""
    return hmac.new(app["token"].encode(), b"media:" + tv.encode(), hashlib.sha256).hexdigest()


async def tv_ask(request: web.Request) -> web.StreamResponse:
    """/e/<clé>/<chemin> : la demande d'une TV reliée, transmise au PC qui l'accepte."""
    tv = hashlib.sha256(request.match_info["key"].encode()).hexdigest()
    room = next((r for r in rooms.values() if r.host is not None and tv in r.tvs), None)
    if room is None:
        raise web.HTTPForbidden(text="TV inconnue, ou PC absent")
    path = "/" + request.match_info["path"]
    if path == "/billet":
        return web.json_response({"media": ticket_of(request.app, tv)}, headers={"Cache-Control": "no-store"})
    return await relayed(request, room, tv, path)


async def tv_media(request: web.Request) -> web.StreamResponse:
    """/m/<billet>/<fichier> : une vidéo pour une TV reliée, et rien d'autre."""
    given = request.match_info["ticket"].encode()
    for room in rooms.values():
        for tv in room.tvs if room.host is not None else ():
            if hmac.compare_digest(ticket_of(request.app, tv).encode(), given):
                return await relayed(request, room, tv, "/media/" + request.match_info["name"])
    raise web.HTTPForbidden(text="TV inconnue, ou PC absent")


async def relayed(request: web.Request, room: Room, tv: str, path: str) -> web.StreamResponse:
    if not TV_PATH.fullmatch(path):
        raise web.HTTPNotFound()
    if len(room.asks) >= TV_ASKS_MAX:
        raise web.HTTPServiceUnavailable()
    pid, answer = secrets.token_hex(16), asyncio.get_running_loop().create_future()
    waiting[pid] = answer
    room.asks.add(answer)
    try:
        await send(room.host, {"event": "open", "pipe": pid, "path": path, "query": request.query_string,
                               "range": request.headers.get("Range", "")})
        await asyncio.wait([answer], timeout=TV_ANSWER_SEC)
        if not answer.done() or answer.cancelled():
            raise web.HTTPGatewayTimeout(text="le PC ne répond pas")
        got = answer.result()
    finally:
        answer.cancel()   # sans effet si la réponse est là
        waiting.pop(pid, None)
        room.asks.discard(answer)
    if isinstance(got, dict):
        return small_answer(got)
    ws, done = got
    room.pipes[ws] = tv
    try:
        return await (tv_screen if path == "/ws/tv" else tv_stream)(request, ws)
    finally:
        room.pipes.pop(ws, None)
        done.set()


def small_answer(got: dict) -> web.Response:
    try:
        return web.Response(status=int(got["status"]), body=base64.b64decode(got["body"]),
                            headers={"Content-Type": str(got["type"]), "Cache-Control": "no-store"})
    except (KeyError, ValueError, TypeError):
        raise web.HTTPBadGateway() from None


async def tv_stream(request: web.Request, ws: web.WebSocketResponse) -> web.StreamResponse:
    try:
        head = json.loads((await ws.receive(timeout=TV_ANSWER_SEC)).data)
        resp = web.StreamResponse(status=int(head["status"]), headers={k: str(head["headers"][k]) for k in KEPT if k in head["headers"]})
        left = int(head["headers"]["Content-Length"])
        resp.headers["X-Accel-Buffering"] = "no"   # nginx suit le rythme de la TV, sans mettre la vidéo sur son disque
    except (asyncio.TimeoutError, ValueError, KeyError, TypeError):
        raise web.HTTPBadGateway() from None
    await resp.prepare(request)
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                await resp.write(msg.data)
                left -= len(msg.data)
        if left == 0:
            await resp.write_eof()
        elif request.transport is not None:
            request.transport.close()   # réponse incomplète : la TV doit le voir, et redemander
    except (ConnectionResetError, RuntimeError):
        pass   # la TV est partie, ou saute ailleurs dans la vidéo
    return resp


async def tv_screen(request: web.Request, ws: web.WebSocketResponse) -> web.WebSocketResponse:
    tv = web.WebSocketResponse(heartbeat=25, max_msg_size=MAX_CLIENT_MSG)
    await tv.prepare(request)

    async def copy(a, b) -> None:
        async for msg in a:
            if msg.type == WSMsgType.TEXT:
                await send(b, msg.data)

    await ws.receive()   # {"status": 101} : l'écran est ouvert côté PC
    ways = [asyncio.create_task(copy(ws, tv)), asyncio.create_task(copy(tv, ws))]
    try:
        await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in ways:
            w.cancel()
        await asyncio.gather(*ways, return_exceptions=True)
        await tv.close()
    return tv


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
    app.router.add_get("/tv/lier", tv_pair)
    app.router.add_get("/e/{key}/{path:.+}", tv_ask, allow_head=False)
    app.router.add_get("/m/{ticket}/{name}", tv_media, allow_head=False)
    app.router.add_get("/ws/pipe", ws_pipe)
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
