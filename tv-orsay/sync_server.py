"""Serveur du PC pour la TV Samsung Orsay (UE40H7000, 2014).

Deux rôles, sur le port 80 (le seul que la TV sache interroger pour la synchro, et le seul
que le pare-feu Windows lui ouvre) :

1. Installation : sur la TV connectée au compte `develop`, « IP Setting » pointe sur ce PC
   puis « Start User App Sync » lit /widgetlist.xml et installe le zip fabriqué à la volée
   à partir de `widget/`.
2. Fonctionnement : la coquille installée charge `live/boot.js` (/tv/...) à chaque lancement ;
   les vidéos viennent de `../cache` (/media/...) ; /ws/tv et /qr.svg sont relayés tels quels
   vers l'appli karaoké (`karaoke.py`, 127.0.0.1:8765), qui n'écoute pas sur le réseau ;
   /affiche/<id>.jpg est l'image du clip, floue et assombrie, que la TV met en fond quand elle
   annonce le tour de quelqu'un (elle ne sait pas flouter elle-même : ffmpeg le fait ici).

Tout est consigné dans `sync.log`, y compris ce que la TV renvoie sur /report.

    python sync_server.py [port]      (80 par défaut)
"""
import base64
import hashlib
import io
import re
import select
import socket
import struct
import subprocess
import sys
import threading
import time
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
WIDGET = HERE / "widget"
LIVE = HERE / "live"
CACHE = HERE.parent / "cache"
LOG = HERE / "sync.log"
APP_ID = "Karaoke"
UPSTREAM = ("127.0.0.1", 8765)  # karaoke.py
TUNNELED = ("/ws/tv", "/qr.svg")
QUIET = ("/report", "/tv/version")  # trop bavards pour le journal des requêtes
# Vidéos (« .kara » : voix retirée ; « .v35 » : accompagnement + 35 % de voix, pour les niveaux de voix de la
# télécommande) et pistes de son seul (« .voice.m4a » : la voix isolée, pour le réglage continu de l'écran PC)
MEDIA_NAME = re.compile(r"^[A-Za-z0-9_-]{11}((\.kara|\.v\d{1,3})?(\.tv)?\.mp4|(\.kara|\.voice)?\.m4a)$")
ICONS = {"icon/icon_106.png": (106, 86), "icon/icon_115.png": (115, 95),
         "icon/icon_85.png": (85, 70), "icon/icon_95.png": (95, 78)}
TYPES = {".js": "application/javascript; charset=utf-8", ".html": "text/html; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml", ".mp4": "video/mp4",
         ".m4a": "audio/mp4"}
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# Fond de l'écran « C'est au tour de » de la TV : l'image que karaoke.py tire du clip (`<id>.jpg` du cache),
# traitée comme le fait l'écran Chrome par un filtre CSS (tv.html, #ilBg : image agrandie à 138 % de la largeur
# de l'écran pour que les bandes noires d'un clip en 4/3 en sortent, flou de 5 % de la hauteur, luminosité
# 42 %, couleurs avivées de 25 %), et rendue aux dimensions de la fenêtre de la TV (960x540), qui n'a plus
# qu'à l'afficher. Rien n'est écrit sur le disque : les images faites restent en mémoire (une dizaine de Ko
# chacune, un quart de seconde de ffmpeg la première fois).
POSTER_NAME = re.compile(r"^[A-Za-z0-9_-]{11}\.jpg$")
POSTER_FILTER = ("scale=1325:746:force_original_aspect_ratio=increase,gblur=sigma=27,crop=960:540,"
                 "hue=s=1.25,lutrgb=r=val*0.42:g=val*0.42:b=val*0.42")
POSTERS_MAX = 300
posters: dict = {}
posters_lock = threading.Lock()


def blurred_poster(src: Path):
    """Octets JPEG de l'image `src` floue et assombrie, ou None si ffmpeg n'a rien donné (la TV garde alors
    son fond de couleur). Un échec n'est pas retenu : la chanson suivante refera l'essai."""
    try:
        key = (src.name, src.stat().st_mtime_ns)
    except OSError:
        return None
    with posters_lock:
        if key in posters:
            return posters[key]
    try:
        out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", POSTER_FILTER, "-frames:v", "1",
                              "-q:v", "3", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
                             capture_output=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if out[:2] != b"\xff\xd8":
        return None
    with posters_lock:
        if len(posters) >= POSTERS_MAX:
            posters.clear()
        posters[key] = out
    return out


def png(w: int, h: int, rgb=(255, 79, 139)) -> bytes:
    """PNG uni, sans dépendance : Smart Hub exige quatre icônes aux tailles fixes."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    rows = (b"\x00" + bytes(rgb) * w) * h
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def build_zip(server: str) -> bytes:
    """Zip de l'appli, config.xml à la racine ; `server` remplace __SERVER__ dans les .js."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(WIDGET.rglob("*")):
            if p.is_file():
                data = p.read_bytes()
                if p.suffix == ".js":
                    data = data.replace(b"__SERVER__", server.encode())
                z.writestr(p.relative_to(WIDGET).as_posix(), data)
        for name, (w, h) in ICONS.items():
            z.writestr(name, png(w, h))
    return buf.getvalue()


def live_version() -> str:
    """Change dès qu'un fichier de `live/` est modifié : la TV recharge alors l'écran toute seule."""
    return str(max((p.stat().st_mtime_ns for p in LIVE.rglob("*") if p.is_file() and p.suffix != ".mp4"), default=0))


class Handler(BaseHTTPRequestHandler):
    server_version = "KaraokeSync/2"

    def log_message(self, fmt, *args):
        line = "%s %s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), self.client_address[0], fmt % args)
        sys.stdout.write(line)
        sys.stdout.flush()
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line)

    def log_request(self, code="-", size="-"):
        if not (getattr(self, "quiet", False) or self.path.startswith(QUIET)):
            super().log_request(code, size)

    def reply(self, code: int, body, ctype: str = "text/plain; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_file(self, f: Path):
        """Fichier avec prise en charge de Range : le lecteur vidéo de la TV saute dans le fichier."""
        size = f.stat().st_size
        start, end, partial = 0, size - 1, False
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            else:
                start = max(0, size - int(m.group(2)))
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            partial = True
        video = f.suffix in (".mp4", ".m4a")
        self.quiet = video  # pour une vidéo ou un son, la ligne « MEDIA » ci-dessous remplace la ligne de requête
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", TYPES.get(f.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        t0, sent, cut = time.monotonic(), 0, ""
        try:
            with f.open("rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
                    sent += len(chunk)
        except OSError:
            cut = ", coupée par la TV"  # elle coupe quand elle change de position ou de vidéo
        if video:
            # Ce que la TV demande (tranche bornée ou « jusqu'à la fin ») et ce qu'elle a réellement pris
            self.log_message("MEDIA %s demande=%s -> %d-%d/%d, %d Ko en %.1f s%s", f.name,
                             self.headers.get("Range", "tout"), start, end, size, sent // 1024, time.monotonic() - t0, cut)

    def tunnel(self):
        """Rejoue la requête vers karaoke.py puis recopie les octets dans les deux sens (WebSocket compris)."""
        try:
            up = socket.create_connection(UPSTREAM, timeout=3)
        except OSError:
            self.quiet = True  # la TV réessaie toutes les 5 s tant que karaoke.py est arrêté
            return self.reply(502, "appli karaoke arretee")
        upgrade = self.headers.get("Upgrade", "").lower() == "websocket"
        lines = [self.requestline]
        for k, v in self.headers.items():
            if k.lower() == "connection" and not upgrade:
                continue
            lines.append("%s: %s" % (k, v))
        if not upgrade:
            lines.append("Connection: close")  # sinon la TV réutiliserait le tuyau pour d'autres chemins
        self.close_connection = True
        try:
            up.settimeout(None)
            up.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1"))
            while True:
                ready, _, _ = select.select([self.connection, up], [], [], 120)
                if not ready:
                    return
                for s in ready:
                    data = s.recv(65536)
                    if not data:
                        return
                    (up if s is self.connection else self.connection).sendall(data)
        except OSError:
            pass
        finally:
            up.close()

    def base_url(self) -> str:
        """Adresse sous laquelle la TV nous voit : l'en-tête Host, sinon l'IP locale de la connexion."""
        host = self.headers.get("Host")
        if not host:
            ip, port = self.connection.getsockname()[:2]
            host = ip if port == 80 else "%s:%d" % (ip, port)
        return "http://" + host

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        if path in TUNNELED:
            return self.tunnel()
        if path.lower() == "/widgetlist.xml":
            size = len(build_zip(self.base_url()))
            xml = ('<?xml version="1.0" encoding="UTF-8"?>\r\n<rsp stat="ok">\r\n<list>\r\n'
                   '<widget id="%s">\r\n<title>%s</title>\r\n<compression size="%d" type="zip"/>\r\n'
                   '<description>Ecran karaoke</description>\r\n<download>%s/Widget/%s.zip</download>\r\n'
                   '</widget>\r\n</list>\r\n</rsp>\r\n') % (APP_ID, APP_ID, size, self.base_url(), APP_ID)
            return self.reply(200, xml, "text/xml; charset=utf-8")
        if path == "/Widget/%s.zip" % APP_ID:
            return self.reply(200, build_zip(self.base_url()), "application/zip")
        if path == "/ping":
            return self.reply(200, "pong")
        if path == "/report":
            self.log_message("REPORT %s", parse_qs(u.query).get("d", [""])[0])
            return self.reply(200, "ok")
        if path == "/tv/version":
            return self.reply(200, live_version())
        if path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
            return self.websocket()
        if path.startswith("/media/") and MEDIA_NAME.match(path[7:]) and (CACHE / path[7:]).is_file():
            return self.send_file(CACHE / path[7:])
        if path.startswith("/affiche/") and POSTER_NAME.match(path[9:]) and (CACHE / path[9:]).is_file():
            data = blurred_poster(CACHE / path[9:])
            return self.reply(200, data, "image/jpeg") if data else self.reply(404, "affiche indisponible")
        if path.startswith("/tv/"):
            f = (LIVE / path[4:]).resolve()
            if LIVE.resolve() in f.parents and f.is_file():
                return self.send_file(f)
        self.reply(404, "introuvable")

    do_HEAD = do_GET

    def websocket(self):
        """Poignée de main RFC 6455 puis un seul message « hello » : sert à tester le moteur de la TV."""
        key = self.headers.get("Sec-WebSocket-Key")
        self.log_message("WS demande, version=%s, cle=%s", self.headers.get("Sec-WebSocket-Version", "absente"),
                         "oui" if key else "non (ancien brouillon hixie ?)")
        if not key:
            return self.reply(400, "WebSocket RFC 6455 attendu")
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode())
        self.wfile.write(b"\x81\x05hello")
        self.wfile.flush()
        self.connection.settimeout(5)
        try:
            self.connection.recv(1024)
        except OSError:
            pass
        self.close_connection = True


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 80
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    srv.daemon_threads = True
    print("Serveur TV Orsay en écoute sur le port %d (journal : %s)" % (port, LOG), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
