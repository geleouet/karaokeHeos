"""Ampli HEOS (Denon / Marantz) du réseau local : le trouver, lire et régler son volume, suivre ce qu'il joue.

Protocole (HEOS CLI) : une connexion TCP sur le port 1255 de l'ampli ; commandes texte
« heos://groupe/commande?attr=valeur », réponses et évènements en JSON, une ligne chacun :
    {"heos": {"command": "player/get_volume", "result": "success", "message": "pid=1&level=27"}}
    {"heos": {"command": "event/player_volume_changed", "message": "pid=1&level=28&mute=off"}}
L'ampli accepte plusieurs connexions : celle-ci ne gêne ni l'appli HEOS du téléphone ni une autre session.

Ce module ne commande que le volume et le silence, et seulement quand on le lui demande. Il ne lance, n'arrête
ni ne change jamais ce que l'ampli joue.
"""

import asyncio
import json
import logging
import re
import socket
import time
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger("karaoke.heos")

PORT = 1255
SEARCH_TARGET = "urn:schemas-denon-com:device:ACT-Denon:1"
RETRY_SEC = 300        # ampli introuvable (éteint à la prise, autre réseau) : nouvel essai toutes les 5 min
SILENCE_SEC = 75       # sans aucune ligne de l'ampli pendant ce temps (battement toutes les 20 s) : on reconnecte
JUMP_SEC = 1.5         # écart de position au-delà duquel c'est un saut dans le morceau, pas une imprécision


def local_address(peer: str = "192.168.1.1") -> str | None:
    """Adresse de ce poste sur le réseau local (celle de la carte qui mène à `peer`) : sur un poste à plusieurs
    cartes (VPN, machines virtuelles), la découverte doit sortir par la bonne."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer, 9))  # n'envoie rien
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def discover(timeout: float = 4.0, via: str | None = None) -> list[tuple[str, str]]:
    """Cherche les appareils HEOS du réseau local (découverte UPnP, une question SSDP ciblée). Renvoie
    [(adresse, nom)], liste vide si aucun ne répond. Bloquant : à lancer hors de la boucle asyncio."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    found: dict[str, str] = {}
    try:
        via = via or local_address()
        if via:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(via))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.settimeout(0.5)
        msg = (f'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\nMX: 2\r\n'
               f"ST: {SEARCH_TARGET}\r\n\r\n").encode()
        for _ in range(2):
            s.sendto(msg, ("239.255.255.250", 1900))
            time.sleep(0.1)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            head = dict((k.upper(), v.strip()) for k, v in re.findall(r"(?m)^([A-Za-z-]+):[ \t]*(.*)$", data.decode("utf-8", "replace")))
            if "denon" in (head.get("ST", "") + head.get("USN", "")).lower():
                found.setdefault(addr[0], head.get("LOCATION", ""))
    except OSError as e:
        log.warning("découverte de l'ampli : %s", e)
    finally:
        s.close()
    out = []
    for ip, loc in found.items():
        name = ""
        try:
            if loc.startswith("http://" + ip):  # la description est lue sur l'appareil lui-même, nulle part ailleurs
                with urllib.request.urlopen(loc, timeout=4) as r:
                    m = re.search(r"<friendlyName>(.*?)</friendlyName>", r.read(65536).decode("utf-8", "replace"))
                    name = m.group(1).strip() if m else ""
        except OSError:
            pass
        out.append((ip, name))
    return out


def fields(message: str) -> dict:
    """« pid=1&level=27&mute=off » → {"pid": "1", "level": "27", "mute": "off"}."""
    return {k: v[0] for k, v in urllib.parse.parse_qs(message or "", keep_blank_values=True).items()}


class Amp:
    """L'ampli HEOS de la maison, tel que l'appli le voit. `on_change(kind)` (coroutine) est appelée à chaque
    changement : "link" (trouvé ou perdu), "volume", "media" (autre morceau), "state" (lecture, pause, arrêt),
    "seek" (saut dans le morceau, ou position mieux connue)."""

    def __init__(self, memo: Path | None = None, on_change=None, max_level: int = 45, step: int = 2,
                 host: str | None = None, port: int = PORT):
        self.memo = memo                    # fichier où retenir l'adresse d'une fois sur l'autre
        self.on_change = on_change
        self.max_level, self.step_size = max_level, step
        self.fixed, self.port = host, port  # adresse imposée (essais) : ni découverte ni fichier
        self.host: str | None = None
        self.name: str | None = None
        self.pid: str | None = None
        self.connected = False
        self.level: int | None = None       # 0 à 100
        self.mute: bool | None = None
        self.state: str | None = None       # play, pause, stop
        self.media: dict | None = None      # ce qu'il joue : type, song, artist, album, image_url, mid, sid, station
        self.duration: float | None = None
        self._starts: list[float] = []      # instants (monotonic) où le morceau aurait commencé, d'après chaque relevé
        self._start: float | None = None
        self._frozen: float | None = None   # position gardée pendant une pause
        self._fresh: float | None = None    # instant où l'ampli a annoncé ce morceau (il commençait alors)
        self._writer: asyncio.StreamWriter | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self._heard = 0.0

    # ---------- ce que l'appli lit ----------
    @property
    def playing(self) -> bool:
        return self.connected and self.state == "play"

    def position(self) -> float | None:
        """Position dans le morceau, en secondes (None si inconnue). L'ampli l'annonce de temps en temps, avec
        un retard variable et arrondie à la seconde : chaque relevé dit quand le morceau aurait commencé, et
        le plus ancien de ces instants sur les vingt derniers relevés est le plus juste (un relevé n'arrive
        jamais en avance). Contre un faux ampli qui tronque à la seconde, un relevé par seconde : 0 à 0,4 s de
        retard. Le vrai M-CR612 jouant Deezer (mesuré le 2026-12-21) : un relevé toutes les 5 s, en secondes
        entières, deux relevés de suite d'accord à 0,01 s près sur le début du morceau."""
        if not self.connected:
            return None
        if self.state != "play":
            return self._frozen
        if self._start is None:
            return self._frozen
        return max(0.0, time.monotonic() - self._start)

    def song(self) -> dict | None:
        """Le morceau en cours s'il a un titre et un artiste, et s'il ne vient pas d'une entrée de l'ampli.

        Le type annoncé ne suffit pas à le dire. Mesuré sur le M-CR612 le 2026-12-21 : un morceau de Deezer
        lancé depuis un artiste arrive en `type: "station"` (station = l'artiste, sid 5, `mid` = numéro du
        morceau, titre, artiste et album remplis), tout comme l'entrée optique (`mid: "inputs/optical_in_1"`,
        sid 1027). Une radio qui ne donne pas d'artiste est écartée par la même règle."""
        m = self.media
        if not self.connected or not m or m.get("type") not in ("song", "station"):
            return None
        if not m.get("song") or not m.get("artist") or str(m.get("mid") or "").startswith("inputs/"):
            return None
        return m

    def summary(self) -> dict | None:
        if not self.connected or self.level is None:
            return None
        return {"name": self.name or "Ampli", "level": self.level, "mute": bool(self.mute), "max": self.max_level}

    # ---------- commandes de volume ----------
    async def set_level(self, level: int) -> bool:
        """Règle le volume, sans jamais dépasser `max_level` (un téléphone ne doit pas pouvoir faire hurler
        l'ampli). Baisser reste toujours possible, même si le volume a été monté plus haut à la télécommande."""
        if not self.connected or self.pid is None or self.level is None:
            return False
        level = max(0, int(level))
        if level > self.level:
            level = min(level, self.max_level)
            if level <= self.level:
                return False
        r = await self._ask(f"player/set_volume?pid={self.pid}&level={level}")
        return bool(r) and r["heos"].get("result") == "success"

    async def nudge(self, up: bool) -> bool:
        if self.level is None:
            return False
        return await self.set_level(self.level + (self.step_size if up else -self.step_size))

    async def set_mute(self, on: bool) -> bool:
        if not self.connected or self.pid is None:
            return False
        r = await self._ask(f"player/set_mute?pid={self.pid}&state={'on' if on else 'off'}")
        return bool(r) and r["heos"].get("result") == "success"

    # ---------- liaison ----------
    async def run(self) -> None:
        """Tient la liaison avec l'ampli, pour toute la durée de l'appli : le retrouve et se reconnecte seule."""
        loop = asyncio.get_running_loop()
        while True:
            try:
                if self.fixed:
                    if not await self._session(self.fixed):
                        await asyncio.sleep(25)
                    await asyncio.sleep(5)
                    continue
                host = self._remembered()
                if host is None or not await self._session(host):
                    found = await loop.run_in_executor(None, discover)
                    if found:
                        host, name = found[0]
                        self.name = name or self.name
                        self._remember(host, name)
                        await self._session(host)
                    else:
                        log.info("ampli HEOS introuvable sur le réseau, nouvel essai dans %d min", RETRY_SEC // 60)
                        await asyncio.sleep(RETRY_SEC)
                        continue
            except Exception:  # une erreur de ce module ne doit ni arrêter l'appli ni couper l'ampli pour la soirée
                log.exception("liaison avec l'ampli interrompue par une erreur, nouvel essai dans 30 s")
                await asyncio.sleep(25)
            await asyncio.sleep(5)

    def _remembered(self) -> str | None:
        try:
            host = json.loads(self.memo.read_text(encoding="utf-8")).get("host") if self.memo else None
            return host if isinstance(host, str) and re.match(r"^\d{1,3}(\.\d{1,3}){3}$", host) else None
        except (OSError, ValueError):
            return None

    def _remember(self, host: str, name: str) -> None:
        if self.memo:
            try:
                self.memo.write_text(json.dumps({"host": host, "name": name}, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass

    async def _session(self, host: str) -> bool:
        """Une liaison avec l'ampli, jusqu'à ce qu'elle tombe. Renvoie False si elle n'a pas pu s'établir."""
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, self.port), 4)
        except (OSError, asyncio.TimeoutError):
            return False
        self.host, self._writer, self._heard = host, writer, time.monotonic()
        tasks = [asyncio.create_task(self._read(reader)), asyncio.create_task(self._beat())]
        try:
            await self._ask("system/register_for_change_events?enable=on")
            players = (await self._ask("player/get_players") or {}).get("payload") or []
            mine = next((p for p in players if p.get("ip") == host), players[0] if players else None)
            if not isinstance(mine, dict) or "pid" not in mine:
                return False
            self.pid, self.name = str(mine["pid"]), mine.get("name") or self.name
            await self._refresh()
            self.connected = True
            log.info("ampli « %s » relié (%s) : volume %s, %s", self.name, host, self.level, self.state)
            await self._changed("link")
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            return True
        except (OSError, asyncio.TimeoutError, KeyError, ValueError) as e:
            log.warning("liaison avec l'ampli : %s", e)
            return self.connected
        finally:
            for t in tasks:
                t.cancel()
            was = self.connected
            self.connected, self._writer = False, None
            for f in self._pending.values():
                if not f.done():
                    f.cancel()
            self._pending.clear()
            try:
                writer.close()
            except OSError:
                pass
            if was:
                log.info("liaison avec l'ampli perdue")
                await self._changed("link")

    async def _refresh(self) -> None:
        pid = self.pid
        v = await self._ask(f"player/get_volume?pid={pid}")
        if v:
            self._volume(fields(v["heos"].get("message", "")))
        m = await self._ask(f"player/get_mute?pid={pid}")
        if m:
            self.mute = fields(m["heos"].get("message", "")).get("state") == "on"
        s = await self._ask(f"player/get_play_state?pid={pid}")
        if s:
            self.state = fields(s["heos"].get("message", "")).get("state")
        await self._now_playing()

    async def _now_playing(self) -> bool:
        r = await self._ask(f"player/get_now_playing_media?pid={self.pid}")
        media = (r or {}).get("payload") or None
        if not isinstance(media, dict):
            media = None
        def key(m: dict | None) -> tuple:
            return (m or {}).get("mid"), (m or {}).get("song"), (m or {}).get("artist")

        changed = key(media) != key(self.media)
        self.media = media
        if changed:
            self.duration, self._starts, self._start, self._frozen, self._fresh = None, [], None, None, None
        return changed

    def _volume(self, f: dict) -> None:
        try:
            self.level = int(float(f["level"]))
        except (KeyError, ValueError):
            pass
        if "mute" in f:
            self.mute = f["mute"] == "on"

    async def _ask(self, command: str, timeout: float = 6.0) -> dict | None:
        """Envoie une commande et attend sa réponse (None si l'ampli ne répond pas)."""
        name = command.split("?")[0]
        async with self._lock:
            w = self._writer
            if w is None:
                return None
            fut = asyncio.get_running_loop().create_future()
            self._pending[name] = fut
            try:
                w.write(f"heos://{command}\r\n".encode())
                await w.drain()
                return await asyncio.wait_for(fut, timeout)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise  # c'est cette tâche qu'on arrête, pas la liaison qui est tombée pendant l'attente
                return None
            except (OSError, asyncio.TimeoutError):
                return None
            finally:
                self._pending.pop(name, None)

    async def _beat(self) -> None:
        while True:
            await asyncio.sleep(20)
            if time.monotonic() - self._heard > SILENCE_SEC:
                log.warning("l'ampli ne répond plus")
                return
            asyncio.ensure_future(self._ask("system/heart_beat"))

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while True:
            line = await reader.readline()
            if not line:
                return
            self._heard = time.monotonic()
            try:
                m = json.loads(line)
                head = m["heos"]
                command = head["command"]
            except (ValueError, KeyError, TypeError):
                continue
            if command.startswith("event/"):
                # hors de la boucle de lecture : un évènement peut poser une question à l'ampli
                asyncio.ensure_future(self._event(command[6:], fields(head.get("message", ""))))
            elif "command under process" not in head.get("message", ""):
                fut = self._pending.get(command)
                if fut is not None and not fut.done():
                    fut.set_result(m)

    async def _event(self, name: str, f: dict) -> None:
        try:
            if f.get("pid") not in (None, self.pid):
                return  # un autre lecteur HEOS de la maison
            if name == "player_volume_changed":
                before = (self.level, self.mute)
                self._volume(f)
                if (self.level, self.mute) != before:
                    await self._changed("volume")
            elif name == "player_state_changed":
                state = f.get("state")
                if state != self.state:
                    if self.state == "play":
                        self._frozen = max(0.0, time.monotonic() - self._start) if self._start is not None else self._frozen
                    elif state == "play" and self._frozen is not None:
                        self._start = time.monotonic() - self._frozen
                        self._starts = [self._start]
                    elif state == "play" and self._start is None and self._fresh and time.monotonic() - self._fresh < 5:
                        self._start = self._fresh  # morceau annoncé juste avant la mise en lecture
                    self.state = state
                    if state == "play" and self.media is None:
                        await self._now_playing()
                    await self._changed("state")
            elif name == "player_now_playing_changed":
                at = time.monotonic()
                if await self._now_playing():
                    # Le morceau commence : faute de relevé de position (certaines sources n'en donnent jamais),
                    # on compte à partir de l'annonce. Le premier relevé, une seconde plus tard, corrige.
                    self._fresh = at
                    if self.state == "play":
                        self._start = at
                    await self._changed("media")
            elif name == "player_now_playing_progress":
                await self._progress(float(f.get("cur_pos") or 0) / 1000, float(f.get("duration") or 0) / 1000)
        except Exception as e:  # un évènement mal compris ne doit pas coûter la liaison
            log.warning("évènement %s de l'ampli mal compris : %s", name, e)

    async def _progress(self, pos: float, duration: float) -> None:
        if not self._starts and self.state == "play":
            # premier relevé du morceau (ou après un saut) : dit, dans le journal, avec quelle finesse l'ampli compte
            log.info("ampli : position annoncée %.3f s sur %.1f s", pos, duration)
        self.duration = duration or self.duration
        if self.state != "play":
            # en pause, la position gardée est plus fine que ce relevé, sauf si on a déplacé la lecture
            if self._frozen is None or abs(pos - self._frozen) > JUMP_SEC:
                self._frozen = pos
                await self._changed("seek")
            return
        implied = time.monotonic() - pos
        if self._start is None or abs(implied - self._start) > JUMP_SEC:
            self._starts, self._start = [implied], implied   # nouveau morceau, reprise, ou saut dans le morceau
            await self._changed("seek")
            return
        self._starts = (self._starts + [implied])[-20:]
        best = min(self._starts)
        if abs(best - self._start) >= 0.15:
            self._start = best
            await self._changed("seek")
        else:
            self._start = best

    async def _changed(self, kind: str) -> None:
        if self.on_change is not None:
            try:
                await self.on_change(kind)
            except Exception:
                log.exception("suite donnée à un changement de l'ampli (%s)", kind)
