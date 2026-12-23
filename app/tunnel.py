"""Une TV qui ne peut pas joindre ce PC directement (autre maison, pare-feu fermé) passe par le relais.

Le PC n'ouvre aucun port : le relais lui transmet chaque demande de la TV sur la liaison déjà ouverte
({"event": "open", …}, voir relay/relay.py), le PC la fait lui-même au serveur local de la TV (tv-orsay/sync_server.py,
port 80) et renvoie la réponse. Une petite réponse (l'écran, une image) repart sur la même liaison ; une vidéo ou la
liaison de l'écran (/ws/tv), qui durent, passent chacune par une liaison sortante à elle, un « tuyau » (/ws/pipe).

Une TV a le droit de demander si elle est reliée : elle affiche un code, quelqu'un de la salle le tape sur son
téléphone, et elle reçoit une clé. Ce PC ne garde que l'empreinte de chaque clé (Links) ; retirer la TV de la liste
suffit à lui fermer la porte.
"""

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import time
from pathlib import Path

import aiohttp
from aiohttp import WSMsgType

log = logging.getLogger("karaoke")

TV_BASE = "http://127.0.0.1:80"     # tv-orsay/sync_server.py
# Ce qu'une TV reliée peut demander, et rien d'autre du serveur local (ni installation, ni page de préparation).
ALLOWED = re.compile(r"/(ping|report|qr\.svg|tv/[\w.-]+|affiche/[\w.-]+|media/[\w.-]+|ws/tv)", re.ASCII)
SMALL_MAX = 600 * 1024              # réponse renvoyée d'un bloc ; le relais prend 1 Mio par message, base64 compris
CHUNK = 64 * 1024
LINKS_MAX = 20
KEPT = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class Links:
    """Les TV reliées : pour chacune l'empreinte de sa clé, qui l'a reliée et quand."""

    def __init__(self, file: Path):
        self.file, self.items = file, []
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            self.items = [it for it in data if re.fullmatch(r"[0-9a-f]{64}", it["hash"]) and it["id"]][-LINKS_MAX:]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("liste des TV reliées illisible (%s) : aucune n'est acceptée", file.name)

    def save(self) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.file)

    def add(self, key: str, by: str) -> None:
        self.items = [*self.items, {"id": secrets.token_hex(4), "hash": digest(key), "by": by, "at": int(time.time())}][-LINKS_MAX:]
        self.save()

    def remove(self, link_id) -> bool:
        left = [it for it in self.items if it["id"] != link_id]
        if len(left) == len(self.items):
            return False
        self.items = left
        self.save()
        return True

    def hashes(self) -> list[str]:
        return [it["hash"] for it in self.items]

    def public(self) -> list[dict]:
        return [{"id": it["id"], "by": it.get("by") or "?", "at": it.get("at") or 0} for it in self.items]


class Tunnel:
    def __init__(self, session: aiohttp.ClientSession, host: aiohttp.ClientWebSocketResponse, pipe_url: str, token: str,
                 base: str = TV_BASE):
        self.session, self.host, self.pipe_url, self.base = session, host, pipe_url, base
        self.auth = {"Authorization": f"Bearer {token}"}

    async def serve(self, ask: dict) -> None:
        """Une demande transmise par le relais. Une TV qui s'en va, une liaison qui tombe : sans suite, elle redemandera."""
        pid, path = str(ask.get("pipe") or ""), str(ask.get("path") or "")
        try:
            if not ALLOWED.fullmatch(path):
                await self.small(pid, 404)
            elif path == "/ws/tv":
                await self.screen(pid, self.url(ask, path))
            else:
                await self.fetch(pid, ask, path)
        except (aiohttp.ClientError, ConnectionResetError, OSError, TimeoutError) as e:
            log.debug("demande d'une TV éloignée abandonnée (%s) : %r", path, e)
            if not self.host.closed:
                try:   # sans effet si le relais a déjà eu sa réponse
                    await self.small(pid, 502)
                except (ConnectionResetError, RuntimeError):
                    pass

    def url(self, ask: dict, path: str) -> str:
        query = str(ask.get("query") or "")
        return self.base + path + ("?" + query if query else "")

    async def small(self, pid: str, status: int, kind: str = "text/plain; charset=utf-8", body: bytes = b"") -> None:
        await self.host.send_str(json.dumps({"pipe": pid, "status": status, "type": kind,
                                             "body": base64.b64encode(body).decode()}))

    def pipe(self, pid: str):
        return self.session.ws_connect(self.pipe_url, params={"id": pid}, headers=self.auth, max_msg_size=1024 * 1024)

    async def fetch(self, pid: str, ask: dict, path: str) -> None:
        headers = {"Range": str(ask["range"])} if ask.get("range") else {}
        limits = aiohttp.ClientTimeout(total=None, connect=5, sock_read=30)
        async with self.session.get(self.url(ask, path), headers=headers, timeout=limits, allow_redirects=False) as r:
            if not path.startswith("/media/") or r.status >= 400:
                body = await r.content.read(SMALL_MAX + 1)
                while len(body) <= SMALL_MAX and (more := await r.content.read(SMALL_MAX + 1 - len(body))):
                    body += more
                if len(body) > SMALL_MAX:
                    log.warning("réponse trop grosse pour une TV éloignée : %s", path)
                    await self.small(pid, 502)
                else:
                    await self.small(pid, r.status, r.headers.get("Content-Type", "application/octet-stream"), body)
                return
            async with self.pipe(pid) as ws:
                await ws.send_json({"status": r.status, "headers": {k: r.headers[k] for k in KEPT if k in r.headers}})
                async for chunk in r.content.iter_chunked(CHUNK):
                    await ws.send_bytes(chunk)   # attend que le relais suive : le PC ne garde pas la vidéo en mémoire

    async def screen(self, pid: str, url: str) -> None:
        """La liaison de l'écran, recopiée dans les deux sens jusqu'à ce qu'un côté la ferme."""
        async def copy(a, b) -> None:
            async for msg in a:
                if msg.type == WSMsgType.TEXT:
                    await b.send_str(msg.data)

        async with self.session.ws_connect(url, max_msg_size=0) as local, self.pipe(pid) as far:
            log.info("une TV éloignée ouvre l'écran, par le relais")
            await far.send_json({"status": 101})
            ways = [asyncio.create_task(copy(local, far)), asyncio.create_task(copy(far, local))]
            try:
                await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in ways:
                    w.cancel()
                await asyncio.gather(*ways, return_exceptions=True)
