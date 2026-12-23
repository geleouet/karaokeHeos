"""Appli karaoké du PC branché à la TV.

- sert l'écran TV sur http://127.0.0.1:8765/tv (Chrome en plein écran sur la TV) ;
- se connecte au relais (https://karaoke.egaetan.me) pour recevoir les demandes des téléphones ;
- cherche les vidéos sur YouTube et Rutube et les télécharge avec yt-dlp, dans ../cache (sources.py) ; un lien
  collé à la place d'une recherche donne la vidéo de ce lien (YouTube, Rutube, VK, Dzen, OK.ru) ;
- quand YouTube refuse le téléchargement, fait jouer la vidéo par le lecteur YouTube intégré de l'écran
  Chrome (« lecture directe », voix d'origine) si son propriétaire l'autorise ;
- pour un clip original (pas une vidéo karaoké) : retire la voix et cale les paroles (processing.py), et prépare
  le réglage du niveau de voix pendant la chanson : la voix seule, que l'écran Chrome mélange en direct, et le
  clip avec la voix à 35 %, troisième niveau de la TV entre « sans voix » et « voix d'origine » ;
- tient la file d'attente, l'enregistre (un redémarrage ne la perd pas) et dit à l'écran TV quoi jouer ;
- propose des « artiste — titre » pendant la saisie sur le téléphone (annuaire public de Deezer, deezer.py) ;
- se relie à l'ampli HEOS de la maison (heos.py) : les téléphones règlent son volume, et quand le karaoké ne
  joue rien, les écrans affichent les paroles du morceau que l'ampli joue (« mode écoute ») ;
- prépare à l'avance une liste de chansons donnée sur http://127.0.0.1:8765/preparer (titres tapés, ou
  playlist publique de Deezer), quand aucune chanson de la soirée n'attend : elles démarreront sans attente.

Messages des téléphones (via le relais) : hello, search, add (keep_voice, artist, track et `for`, le prénom de
qui chantera, facultatifs), remove, skip, suggest (aide à la saisie), amp (volume de l'ampli : do = up, down ou
mute), catalog (les chansons du cache prêtes sans attente), ctl (réglage de la chanson en cours : do = pause,
voice ou lyrics, dir = 1 ou -1).
Messages vers les téléphones : state (dont amp ; screen : l'écran qui a la main, « tv », « pc », « attente » ou
null ; ready : nombre de chansons prêtes sans attente ; ctl : l'écran sait-il appliquer les réglages), results,
suggestions, catalog, amp, toast, notice, who.
Messages vers les écrans : state (dont listen, le mode écoute), lyrics, listen (position de l'ampli), toast,
ctl (réglage demandé par un téléphone, avec `by`, à l'écran qui s'est annoncé avec ctl=1).
Messages des écrans : ended, error, skip (avec le numéro `qid` de la chanson).
Un seul écran a la main quand plusieurs sont branchés (Party.pick_screen : l'appli de la TV d'abord) : les
autres reçoivent un état sans chanson, avec `standby`, et leurs messages ne comptent pas.
"""

import argparse
import asyncio
import hashlib
import io
import json
import logging
import os
import random
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
import segno
from aiohttp import WSMsgType, web

sys.path.insert(0, str(Path(__file__).resolve().parent))  # lancé avec python -I : le dossier n'y est pas
import deezer  # noqa: E402
import heos  # noqa: E402
import processing  # noqa: E402
import sources  # noqa: E402
import tunnel  # noqa: E402
from sources import MAX_DURATION, VIDEO_ID, YT_COMMON, YT_FORMAT, YoutubeBlocked  # noqa: E402,F401

log = logging.getLogger("karaoke")

APP_DIR = Path(__file__).resolve().parent
STATIC = APP_DIR / "static"
CACHE = APP_DIR.parent / "cache"
TOKEN_FILE = APP_DIR.parent / "host-token.txt"
RELAY = "karaoke.egaetan.me"
# Journal de l'appli : un fichier par jour dans karaoke\journal, en plus de la fenêtre de lancement. Sans lui,
# rien ne restait d'une soirée ou d'un plantage (le 2026-12-21 : impossible de dire à quelle heure, ni comment,
# l'appli de la TV s'était débranchée). plantage.log reçoit la pile d'un arrêt brutal de Python.
LOG_DIR = APP_DIR.parent / "journal"
LOG_KEEP = 30   # jours de journal gardés

# Format que le décodeur de la TV lit sans faiblir. Un clip en 1350x1080 s'y est figé (image arrêtée,
# son et horloge continuant jusqu'au bout) alors qu'un 960x720 passait : taille standard, débit plafonné.
TV_W, TV_H = 1280, 720
MEDIA_NAME = re.compile(r"^[A-Za-z0-9_-]{11}((\.kara|\.v\d\d)?\.(mp4|m4a)|\.voice\.m4a|\.jpg)$")
MID_PCT = round(processing.MID_VOICE * 100)  # {id}.v35.mp4 : le clip avec la voix à 35 %
MEDIA_TYPES = {".mp4": "video/mp4", ".m4a": "audio/mp4", ".jpg": "image/jpeg"}
SAVED =("qid", "id", "title", "mode", "duration", "by", "uid", "status", "stage", "step", "info", "lyrics", "hint")
# Liste de préparation (page /preparer, voir Party.prep_next) : ce qui est gardé de chaque chanson, combien elle
# en porte au plus, et les égards pour YouTube, qui bloque les rafales de téléchargements (précautions, pas des
# seuils mesurés) : PREP_YT_GAP secondes au moins entre deux téléchargements YouTube de la liste, PREP_RETRY
# avant de retenter une chanson qu'il vient de refuser.
PREP_SAVED = ("pid", "id", "title", "mode", "duration", "hint", "status", "step", "took")
PREP_MAX, PREP_YT_GAP, PREP_RETRY = 200, 45.0, 180.0
POLL = 5.0   # secondes entre deux coups d'œil d'une tâche de fond qui attend son tour (idle, refiner)
SEARCH_MAX = 500   # caractères lus d'une recherche : 100 suffisent à des mots, un lien collé en porte bien plus
DEMUCS_THREADS = max(2, (os.cpu_count() or 4) // 2)  # garder de la marge pour la vidéo en cours
ROOM_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # sans I ni O, trop proches de 1 et 0
# Plusieurs écrans peuvent être branchés (appli de la TV, Chrome du PC resté ouvert) : un seul a la main, voir
# Party.pick_screen. L'appli de la TV qui avait la main et se débranche (coupure du wifi, rechargement de
# karaoke.py : elle revient en 5 s) la garde ce temps-là, avant que l'écran Chrome la prenne.
SCREEN_GRACE = 12.0

# Ampli HEOS de la maison. Un téléphone ne monte pas le volume (0 à 100) au-delà de AMP_MAX : pour un autre
# plafond, écrire le nombre dans karaoke\ampli-max.txt ; pour ne pas toucher à l'ampli du tout, créer
# karaoke\sans-ampli.txt. L'adresse de l'ampli est retenue dans le cache d'une fois sur l'autre.
AMP_MAX, AMP_STEP = 45, 2
AMP_MAX_FILE = APP_DIR.parent / "ampli-max.txt"
AMP_OFF_FILE = APP_DIR.parent / "sans-ampli.txt"
AMP_MEMO = CACHE / "ampli.json"
LISTEN = CACHE / "ecoute"      # mode écoute : une fiche de paroles par morceau que l'ampli a joué
COVER_URL = re.compile(r"^https?://[^\s\"'<>\\]{4,300}$")


def text(v, limit: int) -> str:
    return v.strip()[:limit] if isinstance(v, str) else ""


class DailyLog(logging.Handler):
    """Le journal dans `folder`, un fichier karaoke-AAAA-MM-JJ.log par jour, ouvert en ajout et jamais renommé :
    sous Windows un fichier ouvert ne se renomme pas, et les journaux à rotation de `logging` échouent dès qu'un
    deuxième processus (un essai, une appli relancée trop tôt) écrit dans le même. Chaque ligne est écrite tout
    de suite : un arrêt brutal ne perd rien. Les fichiers au-delà de `keep` jours sont supprimés."""

    def __init__(self, folder: Path, keep: int = LOG_KEEP):
        super().__init__()
        self.folder, self.keep, self.day, self.stream = folder, keep, None, None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = time.strftime("%Y-%m-%d", time.localtime(record.created))
            if day != self.day or self.stream is None:
                self.open(day)
            self.stream.write(self.format(record) + "\n")
            self.stream.flush()
        except Exception:
            self.handleError(record)

    def open(self, day: str) -> None:
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        self.folder.mkdir(exist_ok=True)
        self.stream = (self.folder / f"karaoke-{day}.log").open("a", encoding="utf-8")
        self.day = day
        for old in sorted(self.folder.glob("karaoke-????-??-??.log"))[:-self.keep]:
            try:
                old.unlink()
            except OSError:
                pass

    def close(self) -> None:
        try:
            if self.stream is not None:
                self.stream.close()
                self.stream = None
        finally:
            super().close()


_crash_file = None   # gardé ouvert : faulthandler y écrit au moment d'un arrêt brutal


def setup_logging(folder: Path | None = LOG_DIR) -> None:
    """Le journal : la fenêtre de lancement comme avant, et un fichier par jour dans `folder` (None : fenêtre
    seule). Un dossier qu'on ne peut pas écrire n'empêche pas l'appli de démarrer."""
    global _crash_file
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    if folder is None:
        return
    try:
        handler = DailyLog(folder)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        handler.open(time.strftime("%Y-%m-%d"))
        logging.getLogger().addHandler(handler)
    except OSError as e:
        log.warning("pas de journal dans un fichier (%s) : %s", folder, e)
        return
    try:
        import faulthandler
        _crash_file = (folder / "plantage.log").open("a", encoding="utf-8")
        faulthandler.enable(_crash_file)
    except (OSError, RuntimeError) as e:
        log.warning("pas de trace des arrêts brutaux : %s", e)

    def uncaught(kind, value, trace) -> None:
        log.critical("arrêt de l'appli sur une erreur", exc_info=(kind, value, trace))
        sys.__excepthook__(kind, value, trace)

    sys.excepthook = uncaught


_priority: str | None = None   # « normale » ou « basse » : la priorité que l'appli s'est donnée en dernier


def set_priority(level: str) -> None:
    """Donne à l'appli (et à ce qu'elle lancera : ffmpeg) la priorité « normale » ou « basse » de Windows.
    Sans effet ailleurs, et quand elle l'a déjà."""
    global _priority
    if level == _priority or sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)   # instance à part : rien n'est changé pour les autres
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    # NORMAL_PRIORITY_CLASS, BELOW_NORMAL_PRIORITY_CLASS
    if k32.SetPriorityClass(k32.GetCurrentProcess(), 0x20 if level == "normale" else 0x4000):
        if _priority is not None:
            log.info("priorité %s", "normale : une chanson se prépare" if level == "normale" else "basse")
        _priority = level


def amp_max() -> int:
    try:
        return max(0, min(100, int(AMP_MAX_FILE.read_text(encoding="utf-8").strip())))
    except (OSError, ValueError):
        return AMP_MAX


class Party:
    def __init__(self, room: str, relay: str = RELAY):
        self.room = room
        # Un relais sur ce poste (essais) se joint sans chiffrement ; le vrai, toujours en https et wss.
        local = relay.split(":")[0] in ("127.0.0.1", "localhost")
        self.join_url = f"{'http' if local else 'https'}://{relay}/{room}"
        self.relay_url = f"{'ws' if local else 'wss'}://{relay}/ws/host?room={room}"
        self.queue_file = CACHE / f"file-attente.{room}.json"
        self.queue: list[dict] = []
        self.now: dict | None = None
        self.people: dict[str, dict | None] = {}  # cid du relais -> {"name", "uid"}
        self.relay_ws: aiohttp.ClientWebSocketResponse | None = None
        # TV éloignées, servies par le relais (tunnel.py) : celles qu'on accepte, et les codes en cours de validation.
        self.links = tunnel.Links(CACHE / "tv-reliees.json")
        self.tunnel: tunnel.Tunnel | None = None
        self.tv_base = tunnel.TV_BASE
        self.pairing: dict[str, tuple[str, str, str]] = {}   # code -> (clé proposée, cid du téléphone, prénom)
        self.pair_misses: list[float] = []                   # instants des derniers codes refusés
        self.tvs: set[web.WebSocketResponse] = set()
        self.embed_tvs: set[web.WebSocketResponse] = set()  # écrans capables de la lecture directe (Chrome)
        self.ctl_tvs: set[web.WebSocketResponse] = set()    # écrans qui appliquent les réglages des téléphones
        self.screen: web.WebSocketResponse | None = None    # l'écran qui a la main : le seul à jouer la chanson
        self.screen_seq: dict[web.WebSocketResponse, int] = {}  # ordre d'arrivée des écrans branchés
        self.screen_n = 0
        self.tv_had = False     # l'appli de la TV est-elle le dernier écran à avoir eu la main (enregistré)
        self.tv_hold = 0.0      # horloge monotone : jusque-là, on attend le retour de l'appli de la TV
        self.hold_timer: asyncio.TimerHandle | None = None
        self.wake_downloader = asyncio.Event()
        self.wake_separator = asyncio.Event()
        self.wake_refiner = asyncio.Event()
        self.wake_hearer = asyncio.Event()   # une chanson du cache, peut-être sans paroles, vient d'entrer dans la file
        self.refined: set[str] = set()   # chansons déjà passées par l'alignement mot à mot depuis le lancement
        self.refining: str | None = None
        self.refining_bg = False         # la chanson en cours d'alignement vient du cache, pas de la soirée
        self.refiner_on = False          # l'alignement mot à mot est en service (modèle installé)
        self.rescan = False              # le cache a reçu des chansons à affiner : la liste est à refaire
        self.recheck = False             # le cache a reçu des fiches à contrôler à l'oreille : de même (hearer)
        self.checking: str | None = None  # chanson dont la fiche est en cours de contrôle à l'oreille
        self.to_check = 0                # fiches du cache, hors soirée, qui attendent ce contrôle (à la dernière lecture)
        # Chansons à préparer à l'avance (page /preparer), après celles de la soirée : voir prep_next.
        self.prep: list[dict] = []
        self.prep_file = CACHE / "preparation.json"
        self.prep_paused = False
        self.next_pid = 1
        self.prep_yt_at = -PREP_YT_GAP   # horloge monotone du dernier téléchargement YouTube de la liste
        self.next_qid = 1
        self.jobs: set[asyncio.Task] = set()   # demandes de téléphones traitées sans retenir les autres messages
        self.search_q: dict[str, str] = {}     # cid -> recherche en cours ou en attente (la dernière compte)
        self.suggest_q: dict[str, str] = {}    # cid -> saisie à compléter (la dernière compte)
        self.search_lock = asyncio.Lock()      # une recherche de vidéos à la fois
        self.amp: heos.Amp | None = None
        self.amp_at: dict[str, float] = {}     # cid -> instant de sa dernière commande de volume
        self.amp_by: tuple[str, float] | None = None  # qui vient de toucher au volume, et quand
        self.ctl_at: dict[str, float] = {}     # cid -> instant de son dernier réglage de la chanson en cours
        # Chansons du cache prêtes sans attente, pour les téléphones (build_catalog) ; None : liste à refaire.
        self.catalog: list[dict] | None = None
        self.ready_n = 0                       # leur nombre, annoncé dans l'état des téléphones
        self.listen: dict | None = None        # mode écoute : le morceau que l'ampli joue, et ses paroles
        # Chanson qui jouait à l'arrêt de l'appli, reprise en tête de file : l'écran l'a gardée à l'image, ses
        # fichiers ne doivent pas être remplacés (level_song) même si elle n'est pas encore redevenue `now`.
        self.resumed: str | None = None

    def can_embed(self) -> bool:
        """La lecture directe (lecteur YouTube intégré) est-elle possible : il faut que l'écran qui a la main
        soit un écran Chrome. L'appli de la TV n'a pas ce lecteur."""
        return self.screen is not None and self.screen in self.embed_tvs

    # ---------- écrans ----------
    # Plusieurs écrans peuvent être branchés en même temps : l'appli de la TV Samsung, et Chrome resté ouvert
    # sur le PC. Un seul « a la main » : lui seul reçoit la chanson à jouer, et lui seul fait avancer la file
    # (fin de chanson, erreur de lecture, « passer »). Les autres restent à l'accueil, `standby` dans leur
    # état. Avant cela (jusqu'au 2026-12-21), chaque écran jouait la chanson avec le son, et le premier à
    # finir — ou le seul à ne pas réussir à la lire — faisait passer à la suivante sur l'autre.
    def screen_kind(self, ws: web.WebSocketResponse | None = None) -> str | None:
        """« tv » (appli de la TV Samsung) ou « pc » (écran Chrome) : le genre de l'écran `ws`, par défaut de
        celui qui a la main ; None s'il n'y en a pas."""
        ws = self.screen if ws is None else ws
        return None if ws is None else "pc" if ws in self.embed_tvs else "tv"

    def pick_screen(self) -> web.WebSocketResponse | None:
        """L'écran qui doit avoir la main. L'appli de la TV passe avant l'écran Chrome : quand elle tourne,
        c'est elle que la télé montre, et Chrome, resté ouvert sur l'entrée HDMI, ne se voit pas ; ainsi une
        reconnexion ou un rechargement de la page Chrome ne lui reprend jamais la chanson. Entre deux écrans
        du même genre, le dernier branché. Quand l'appli de la TV avait la main et vient de se débrancher,
        personne ne l'a jusqu'à `tv_hold` : on attend son retour (coupure du wifi, rechargement de karaoke.py)
        au lieu de relancer la chanson au début sur l'écran Chrome."""
        by_age = sorted(self.tvs, key=lambda ws: self.screen_seq.get(ws, 0))
        tv = [ws for ws in by_age if ws not in self.embed_tvs]
        if tv:
            return tv[-1]
        if time.monotonic() < self.tv_hold:
            return None
        return by_age[-1] if by_age else None

    def screen_state(self, ws: web.WebSocketResponse, full: dict | None = None) -> dict:
        """L'état pour l'écran `ws` : complet s'il a la main ; sinon sans chanson ni mode écoute, avec
        `standby` qui dit pourquoi : « tv » (l'appli de la TV a la main), « pc » (un autre écran Chrome),
        « attente » (l'appli de la TV vient de se débrancher, on attend son retour)."""
        full = self.tv_state() if full is None else full
        if ws is self.screen:
            return full
        return {**full, "now": None, "listen": None, "standby": self.screen_kind() or "attente"}

    async def screen_joined(self, ws: web.WebSocketResponse, embed: bool, fresh: bool = False,
                            ctl: bool = False) -> None:
        """Un écran vient de se brancher. `embed` : écran Chrome (tv.html), qui sait faire la lecture directe ;
        `fresh` : sa page vient d'être ouverte par quelqu'un, ce n'est pas une reconnexion ; `ctl` : il sait
        appliquer les réglages demandés par les téléphones (pause, niveau de voix, décalage des paroles)."""
        self.screen_n += 1
        self.screen_seq[ws] = self.screen_n
        self.tvs.add(ws)
        if ctl:
            self.ctl_tvs.add(ws)
        if embed:
            self.embed_tvs.add(ws)
            if fresh:
                # Écran du PC ouvert à l'instant (ecran.ps1 pc ferme l'appli de la TV puis ouvre Chrome) : on ne
                # fait pas attendre le retour de l'appli de la TV à celui qui vient de changer d'écran.
                self.tv_hold = 0.0
        log.info("écran branché : %s (%d en tout)", "Chrome du PC" if embed else "l'appli de la TV", len(self.tvs))
        if self.repick():
            await self.screen_took_over()
        else:
            await self.send_screen(ws, self.screen_state(ws))  # la main n'a pas bougé : son état, à lui seul

    def screen_left(self, ws: web.WebSocketResponse) -> None:
        """Un écran s'est débranché. Sans attente (appelée à la fermeture de sa connexion) : la suite, redonner
        la main, part en tâche de fond."""
        if ws not in self.tvs:
            return
        if ws is self.screen and ws not in self.embed_tvs:
            self.tv_hold = time.monotonic() + SCREEN_GRACE  # l'appli de la TV avait la main : on l'attend un peu
        log.info("écran débranché : %s (%d restant(s))", "Chrome du PC" if ws in self.embed_tvs else "l'appli de la TV",
                 len(self.tvs) - 1)
        self.tvs.discard(ws)
        self.embed_tvs.discard(ws)
        self.ctl_tvs.discard(ws)
        self.screen_seq.pop(ws, None)
        if self.repick():
            self.spawn(self.screen_took_over())

    def repick(self) -> bool:
        """Redonne la main, sans attente : `screen` est toujours None ou un écran branché. Vrai si elle a
        changé de mains ; il reste alors à le dire (screen_took_over)."""
        new = self.pick_screen()
        if new is None and time.monotonic() < self.tv_hold and self.hold_timer is None:
            # On attend encore le retour de l'appli de la TV : on y revient à la fin du délai, pour donner la
            # main à l'écran Chrome s'il y en a un, et sinon dire aux téléphones qu'aucun écran n'est ouvert.
            def again() -> None:
                self.hold_timer = None
                self.spawn(self.hold_over())
            self.hold_timer = asyncio.get_running_loop().call_later(
                max(0.0, self.tv_hold - time.monotonic()) + 0.05, again)
        if new is self.screen:
            return False
        self.screen = new
        if new is not None:
            self.tv_had = new not in self.embed_tvs
            log.info("écran qui a la main : %s (%d branché(s))",
                     "l'appli de la TV" if self.tv_had else "Chrome du PC", len(self.tvs))
        else:
            log.info("plus d'écran qui ait la main%s", "" if not self.tvs else
                     " : on attend %.0f s le retour de l'appli de la TV" % max(0.0, self.tv_hold - time.monotonic()))
        now = self.now
        if new is not None and now is not None and now["mode"] == "embed" and new not in self.embed_tvs:
            # Lecture directe en cours sur l'écran Chrome, et l'appli de la TV prend la main : elle n'a pas de
            # lecteur YouTube. La chanson retourne en tête de file, où maybe_start la retire en le disant.
            self.queue.insert(0, now)
            self.now = self.resumed = None
        return True

    async def screen_took_over(self) -> None:
        """La main vient de changer : relance ce qui attendait un écran, puis dit à chacun son état. Dans cet
        ordre : après un redémarrage de l'appli, l'écran qui se rebranche reçoit d'emblée la chanson qu'il
        joue déjà (même numéro) et continue. L'ordre inverse lui annonçait « rien ne joue », et il reprenait
        la chanson au début."""
        before = self.now
        await self.maybe_start()
        if self.now is before:  # sinon maybe_start vient de démarrer une chanson, et de le dire à tous
            await self.broadcast()

    async def screens_changed(self) -> None:
        """Redonne la main : à appeler quand un écran arrive."""
        if self.repick():
            await self.screen_took_over()

    async def hold_over(self) -> None:
        """L'attente du retour de l'appli de la TV prend fin : la main va à l'écran Chrome s'il y en a un ;
        sinon les téléphones apprennent qu'aucun écran n'est ouvert (`screen` passe de « attente » à null)."""
        if self.repick():
            await self.screen_took_over()
        else:
            await self.to_phone("*", self.phone_state())

    def screen_for_phones(self) -> str | None:
        """L'écran qui a la main, vu des téléphones : « tv », « pc », « attente » pendant qu'on attend le
        retour de l'appli de la TV, None quand aucun écran n'est ouvert (les chansons ne démarreront pas)."""
        return self.screen_kind() or ("attente" if time.monotonic() < self.tv_hold else None)

    # ---------- file enregistrée ----------
    def save(self) -> None:
        """Enregistre la file et la chanson en cours : un redémarrage de l'appli pendant la soirée ne perd rien."""
        data = {"room": self.room, "at": time.time(), "next_qid": self.next_qid,
                "screen": "tv" if self.tv_had else "pc",  # le dernier écran à avoir eu la main
                "now": {k: self.now.get(k) for k in SAVED} if self.now else None,
                "queue": [{k: it.get(k) for k in SAVED} for it in self.queue]}
        try:
            tmp = self.queue_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.queue_file)
        except OSError as e:
            log.warning("file d'attente non enregistrée : %s", e)

    def restore(self) -> None:
        """Reprend la file enregistrée il y a moins de 3 h pour la même salle. La chanson qui jouait revient
        en tête avec le même numéro : l'écran, qui l'a gardée à l'image, continue sans la recharger."""
        try:
            data = json.loads(self.queue_file.read_text(encoding="utf-8"))
            if data.get("room") != self.room or time.time() - data.get("at", 0) > 3 * 3600:
                return
            if data.get("screen") == "tv":
                # L'appli de la TV avait la main : elle se rebranche 5 s après l'arrêt, l'écran Chrome en 2 s.
                # On l'attend, pour que Chrome ne reparte pas au début d'une chanson que la TV joue encore.
                self.tv_had, self.tv_hold = True, time.monotonic() + SCREEN_GRACE
            for it in ([data["now"]] if data.get("now") else []) + list(data.get("queue") or []):
                if not (isinstance(it.get("qid"), int) and VIDEO_ID.match(it.get("id") or "") and it.get("uid")
                        and it.get("mode") in ("kara", "asis", "embed")):
                    continue
                it["title"], it["by"] = text(it.get("title"), 150) or it["id"], text(it.get("by"), 24) or "?"
                if it.get("status") != "ready":
                    # préparation interrompue : reprise au téléchargement, immédiat si le fichier est déjà là
                    it.update(status="preparing", stage="download", step="reprise")
                    if it["mode"] == "embed":
                        it["mode"] = "asis"
                self.queue.append(it)
            self.next_qid = max([int(data.get("next_qid") or 1)] + [it["qid"] + 1 for it in self.queue])
            if data.get("now") and self.queue and self.queue[0]["qid"] == data["now"].get("qid"):
                self.resumed = self.queue[0]["id"]
        except Exception as e:  # fichier absent, abîmé ou d'un autre format : on repart d'une file vide
            if not isinstance(e, FileNotFoundError):
                log.warning("file d'attente enregistrée illisible : %s", e)
            self.queue.clear()
            return
        if self.queue:
            log.info("file d'attente reprise : %d chanson(s)", len(self.queue))
            self.wake_downloader.set()

    # ---------- états ----------
    def _item(self, it: dict) -> dict:
        d = {k: it.get(k) for k in ("qid", "id", "title", "by", "uid", "status", "step", "mode", "duration")}
        # Secondes restantes avant que la chanson soit prête (estimation) : le téléphone fait le compte à rebours.
        eta = it.get("eta")
        d["eta_in"] = max(0, round(eta - time.time())) if eta and it.get("status") == "preparing" else None
        if it.get("stage") == "separate" and not it.get("separating"):
            ahead = sum(1 for o in self.queue if o.get("stage") == "separate" and o is not it
                        and self.queue.index(o) < self.queue.index(it))
            d["step"] = "en attente du retrait de la voix" + (f" ({ahead} avant)" if ahead else "")
        return d

    def status_line(self) -> str:
        """Une ligne pour la TV : ce qui se prépare, sinon ce qui vient ensuite."""
        prep = [it for it in self.queue if it.get("status") == "preparing"]
        if prep:
            it = prep[0]
            d = self._item(it)
            when = f", prête dans ~{max(1, round(d['eta_in'] / 60))} min" if d["eta_in"] and d["eta_in"] > 50 else (
                ", presque prête" if d["eta_in"] is not None else "")
            more = f" (+{len(prep) - 1} en préparation)" if len(prep) > 1 else ""
            return f"En préparation : {it['title']} pour {it['by']} : {d['step'] or 'préparation'}{when}{more}"
        ready = [it for it in self.queue if it.get("status") == "ready"]
        if ready:
            return f"Ensuite : {ready[0]['title']} ({ready[0]['by']})"
        return ""

    def amp_state(self) -> dict | None:
        """L'ampli vu des téléphones : nom, volume (0 à 100), silence, plafond, et le morceau qu'il joue de
        lui-même (None s'il ne fait que rendre le son de la TV). None si l'ampli n'est pas relié."""
        amp = self.amp
        s = amp.summary() if amp is not None else None
        if s is None:
            return None
        song = amp.song() if amp.state in ("play", "pause") else None
        s["song"] = f"{song['artist']} — {song['song']}"[:140] if song else None
        return s

    def listen_state(self) -> dict | None:
        """Le mode écoute, pour les écrans : le morceau que l'ampli joue, ses paroles et où il en est. None dès
        que le karaoké joue quelque chose. `lyrics` : None tant qu'on les cherche, {"found": False} s'il n'y en
        a pas ; `pos` : la position (s) à l'instant de l'envoi, que l'écran prolonge tant que `playing`."""
        L, amp = self.listen, self.amp
        if L is None or amp is None or self.now is not None:
            return None
        pos = amp.position()
        return {"id": L["key"], "title": L["title"], "artist": L["artist"], "album": L["album"], "cover": L["cover"],
                "duration": amp.duration, "pos": None if pos is None else round(pos, 2), "playing": amp.playing,
                "lyrics": L["lyrics"]}

    def phone_state(self) -> dict:
        return {"t": "state", "now": self._item(self.now) if self.now else None,
                "queue": [self._item(it) for it in self.queue], "line": self.status_line(), "amp": self.amp_state(),
                "screen": self.screen_for_phones(), "ready": self.ready_n,
                "ctl": self.screen is not None and self.screen in self.ctl_tvs}

    def tv_state(self) -> dict:
        now = None
        if self.now and self.now["mode"] == "embed":
            # Lecture directe : l'écran Chrome joue la vidéo avec le lecteur YouTube intégré, sans fichier local.
            now = {**self._item(self.now), "embed": self.now["id"], "lyrics": self.now.get("lyrics")}
        elif self.now:
            n = self.now
            base = n["id"] + (".kara" if n["mode"] == "kara" else "")
            # Une chanson traitée démarre avec la voix moyenne (35 %, la touche verte de la TV), quand ce
            # fichier existe : demandé le 2026-12-21 (« Le mode bouton vert par défaut »). Rouge et « - »
            # ramènent au fond de voix. Une chanson gardée avec sa voix d'origine démarre avec elle.
            mid = n["mode"] == "kara" and all((CACHE / f"{n['id']}{s}.mp4").exists() for s in (f".v{MID_PCT}", ".kara"))
            now = {**self._item(n), "src": f"/media/{n['id']}.v{MID_PCT}.mp4" if mid else f"/media/{base}.mp4",
                   "lyrics": n.get("lyrics")}
            # Variante sans vidéo pour l'appli de la TV, dont le lecteur se fige sur les vidéos longues :
            # le son seul (quelques Mo) et une image fixe tirée du clip.
            if (CACHE / f"{base}.m4a").exists():
                now["audio"] = f"/media/{base}.m4a"
            if (CACHE / f"{n['id']}.jpg").exists():
                now["poster"] = f"/media/{n['id']}.jpg"
            # Réglage du niveau de voix, sur l'écran Chrome seulement (la TV ne joue qu'un son à la fois) :
            # il mélange la version karaoké et la voix seule. `start` est la part de voix d'origine dans le
            # son de `src`, d'où part le réglage ; `level` (0 : version karaoké, 1 : voix d'origine) reste
            # pour une page d'écran plus ancienne.
            if (CACHE / f"{n['id']}.voice.m4a").exists() and (CACHE / f"{n['id']}.kara.m4a").exists():
                now["voice"] = {"kara": f"/media/{n['id']}.kara.m4a", "only": f"/media/{n['id']}.voice.m4a",
                                "guide": processing.GUIDE_VOICE, "level": 0 if n["mode"] == "kara" else 1,
                                "start": processing.MID_VOICE if mid else processing.GUIDE_VOICE if n["mode"] == "kara" else 1}
            # Sur la TV, trois niveaux de voix par changement de fichier (touches rouge, verte, jaune), de la
            # voix la plus faible à la plus forte ; `src` ci-dessus est toujours l'un des trois, celui de départ.
            if (CACHE / f"{n['id']}.v{MID_PCT}.mp4").exists() and (CACHE / f"{n['id']}.kara.mp4").exists():
                now["voices"] = [{"pct": round(processing.GUIDE_VOICE * 100), "src": f"/media/{n['id']}.kara.mp4"},
                                 {"pct": MID_PCT, "src": f"/media/{n['id']}.v{MID_PCT}.mp4"},
                                 {"pct": 100, "src": f"/media/{n['id']}.mp4"}]
        try:
            ver = int((STATIC / "tv.html").stat().st_mtime)  # l'écran Chrome se recharge quand sa page change
        except OSError:
            ver = 0
        return {"t": "state", "room": self.room, "url": self.join_url, "relay": self.relay_ws is not None, "ver": ver,
                "now": now, "queue": [self._item(it) for it in self.queue], "line": self.status_line(),
                "listen": self.listen_state()}

    # ---------- envois ----------
    async def to_phone(self, cid: str, msg: dict) -> None:
        ws = self.relay_ws
        if ws is not None and not ws.closed:
            try:
                await ws.send_str(json.dumps({"to": cid, "msg": msg}, ensure_ascii=False))
            except (ConnectionResetError, RuntimeError):
                pass

    async def send_screen(self, ws: web.WebSocketResponse, msg: dict) -> None:
        try:
            await ws.send_str(json.dumps(msg, ensure_ascii=False))
        except (ConnectionResetError, RuntimeError):
            pass  # écran en train de se débrancher : ws_tv le retire (screen_left)

    async def to_tvs(self, msg: dict) -> None:
        """À l'écran qui a la main : un message, les paroles affinées, la position de l'ampli. L'état, lui, va
        à tous les écrans, chacun le sien : state_to_tvs."""
        if self.screen is not None:
            await self.send_screen(self.screen, msg)

    async def state_to_tvs(self) -> None:
        """À chaque écran son état : la chanson pour celui qui a la main, l'accueil pour les autres."""
        full = self.tv_state()
        for ws in list(self.tvs):
            await self.send_screen(ws, self.screen_state(ws, full))

    async def to_singer(self, item: dict, msg: dict) -> None:
        """À la personne qui a demandé la chanson. Un téléphone change d'identifiant de connexion à chaque
        reconnexion (veille, redémarrage de l'appli) : on la retrouve par son uid, sur tous ses téléphones."""
        for cid, person in list(self.people.items()):
            if person and person["uid"] == item.get("uid"):
                await self.to_phone(cid, msg)

    async def drop(self, item: dict, why: str, what: str = "n'a pas pu être récupérée") -> None:
        """Retire une chanson impossible à jouer, en le disant à qui l'a demandée et sur la TV."""
        item["stage"] = item["status"] = "error"
        if item.get("prep"):   # chanson de la liste de préparation : elle y reste, la page /preparer dit pourquoi
            item["step"] = why
            return
        await self.to_singer(item, {"t": "notice", "level": "error", "text": f"« {item['title']} » {what}. {why}"})
        await self.to_tvs({"t": "toast", "text": f"⚠ « {item['title']} » indisponible"})
        if item in self.queue:
            self.queue.remove(item)  # le message suffit : pas de ligne morte dans la file

    def tune_priority(self) -> None:
        """La priorité de l'appli suit ce qu'on attend d'elle : normale tant qu'elle prépare une chanson de la
        soirée ou en affine les paroles, basse (« inférieure à la normale ») le reste du temps, pour que le
        travail de fond — liste de préparation, cache à mettre à niveau, paroles du cache à affiner — ne gêne
        ni la vidéo que Chrome joue sur ce poste, ni qui se sert du poste entre-temps.
        « priorite = 0 » dans calcul.txt garde la priorité basse en toutes circonstances.

        Jusqu'au 2026-12-21 l'appli demandait la priorité basse une fois pour toutes, au démarrage, mais cet
        appel à Windows échouait sans rien dire (poignée du processus passée sans type, refusée en 64 bits :
        erreur 6). Elle a donc toujours tourné en priorité normale, et toutes les soirées et toutes les mesures
        de durée se sont faites ainsi. La préparation d'une chanson attendue garde cette priorité, que la vidéo
        en cours passe par l'appli de la TV ou par Chrome sur ce poste ; seul le travail de fond descend."""
        waited = (any(it.get("status") == "preparing" for it in self.queue)
                  or (self.refining is not None and not self.refining_bg))
        set_priority("normale" if waited and processing.tuning().get("priorite", 1) else "basse")

    async def broadcast(self) -> None:
        self.save()
        self.tune_priority()
        await self.to_phone("*", self.phone_state())
        await self.state_to_tvs()

    # ---------- file d'attente ----------
    async def maybe_start(self) -> None:
        """Démarre la chanson suivante si rien ne joue et qu'un écran a la main."""
        changed, started = False, None
        while self.now is None and self.queue and self.screen is not None:
            head = self.queue[0]
            if head["status"] == "error":
                self.queue.pop(0)
                changed = True
                continue
            if head["status"] != "ready":
                break  # la tête de file est encore en téléchargement : on l'attend
            if head["mode"] == "embed" and not self.can_embed():
                # prévue en lecture directe, mais l'écran branché (appli de la TV) n'a pas de lecteur YouTube
                await self.drop(head, "YouTube bloque les téléchargements et cet écran ne peut pas la lire "
                                      "directement.", "ne peut pas être jouée")
                changed = True
                continue
            self.now = started = self.queue.pop(0)
            log.info("joue : %s (%s)", started["title"], started["by"])
            changed = True
        if changed:
            await self.broadcast()
        # Pendant l'envoi ci-dessus, un « passer » a pu remettre self.now à None : on regarde `started`.
        if started is None or self.now is not started:
            return
        lyrics, amp = started.get("lyrics") or {}, self.amp
        if amp is not None and amp.playing and amp.song():
            # l'ampli joue sa propre musique : il ne rend donc pas le son de la TV, la chanson ne s'entendra pas
            await self.to_tvs({"t": "toast", "text": "♪ L'ampli joue sa propre musique : remets-le sur l'entrée de la TV"})
        elif lyrics.get("loose"):
            # texte seul, sans fiche synchronisée, que le modèle n'a pas (encore) posé sur la voix
            await self.to_tvs({"t": "toast", "text": "Paroles sans repères de temps : elles défilent à l'estime"})
        elif lyrics.get("heard"):
            # aucune fiche de paroles : celles-ci ont été transcrites depuis la voix, elles peuvent se tromper
            await self.to_tvs({"t": "toast", "text": heard_note(lyrics)})
        elif lyrics.get("sure") is False:
            # clip remonté ou fiche de paroles d'une autre version : autant le savoir avant le premier couplet
            await self.to_tvs({"t": "toast", "text": "Paroles peut-être décalées : ↑ / ↓ pour les recaler"})
        elif (lyrics.get("ear") or {}).get("added"):
            # la fiche ne portait pas tout ce qui est chanté dans ce clip : des lignes viennent de la transcription
            await self.to_tvs({"t": "toast", "text": "Paroles complétées à l'oreille par endroits : ces passages peuvent se tromper"})

    async def advance(self, qid) -> None:
        if self.now is not None and self.now["qid"] == qid:
            self.now = None
            self.resumed = None
            await self.broadcast()
            await self.maybe_start()

    # ---------- relais ----------
    def relay_lost(self) -> None:
        """La liaison au relais vient de tomber : plus aucun téléphone n'est joignable, et le relais ne dira
        jamais qui est parti entre-temps. Redémarré, il a tout oublié et donne d'autres identifiants de
        connexion ; resté debout, il ne garde pas les départs pour un PC absent. On oublie donc tout le monde :
        à la reconnexion, le relais annonce de nouveau chaque téléphone resté dans la salle (« join »), et
        chacun redit son prénom (« who »). Sans cet oubli, les téléphones d'avant la coupure restaient comptés
        tant que l'appli tournait (le 22/12/2026 : 4 comptés pour 2 branchés après un redémarrage du relais)."""
        log.warning("liaison au relais perdue (%d téléphone(s) branché(s))", sum(1 for p in self.people.values() if p))
        self.people.clear()

    async def on_relay(self, data: dict) -> None:
        event = data.get("event")
        if event == "join":
            cid = data.get("cid")
            self.people.setdefault(cid, None)
            await self.to_phone(cid, self.phone_state())
            if self.people[cid] is None:
                await self.to_phone(cid, {"t": "who"})
            return
        if event == "leave":
            gone = self.people.pop(data.get("cid"), None)
            if gone:
                log.info("téléphone parti : %s (%d branché(s))", gone["name"], len(self.people))
            return
        if event == "open":
            if self.tunnel is not None:
                self.spawn(self.tunnel.serve(data))
            return
        if event == "paired":
            await self.on_paired(data)
            return
        cid, m = data.get("from"), data.get("msg")
        if not isinstance(cid, str) or not isinstance(m, dict):
            return
        slow = {"search": self.on_search, "suggest": self.on_suggest, "amp": self.on_amp,
                "catalog": self.on_catalog}.get(m.get("t"))
        if slow:
            # Ce qui attend une réponse du dehors (sites de vidéos, Deezer, ampli, lecture du cache) ne retient
            # pas les messages des autres téléphones : une recherche de 5 s faisait attendre d'autant l'ajout
            # du voisin.
            self.spawn(slow(cid, m))
            return
        handler = {"hello": self.on_hello, "add": self.on_add, "remove": self.on_remove,
                   "skip": self.on_skip, "ctl": self.on_ctl, "tvs": self.on_tvs, "tv_link": self.on_tv_link,
                   "tv_unlink": self.on_tv_unlink}.get(m.get("t"))
        if handler:
            await handler(cid, m)

    def spawn(self, coro) -> None:
        async def run() -> None:
            try:
                await coro
            except Exception:
                log.exception("demande d'un téléphone mal traitée")

        task = asyncio.create_task(run())
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    async def latest(self, box: dict[str, str], cid: str, q: str, work) -> None:
        """Une demande à la fois par téléphone : si une autre arrive pendant le travail, elle seule compte
        ensuite (une saisie qui continue, un deuxième appui sur « Chercher »)."""
        waiting = cid in box
        box[cid] = q
        if waiting:
            return
        try:
            while True:
                q = box[cid]
                await work(cid, q)
                if box.get(cid) == q:
                    return
        finally:
            box.pop(cid, None)

    async def on_hello(self, cid: str, m: dict) -> None:
        name = text(m.get("name"), 24) or "Anonyme"
        uid = text(m.get("uid"), 40)
        if self.people.get(cid) != {"name": name, "uid": uid}:
            # une ligne par connexion (un téléphone qui sort de veille se reconnecte) : qui est là, et depuis quand
            log.info("téléphone branché : %s (%s, %d branché(s))", name, uid[-6:] or "sans identifiant",
                     len(self.people) + (cid not in self.people))
        self.people[cid] = {"name": name, "uid": uid}
        await self.to_phone(cid, self.phone_state())

    async def on_search(self, cid: str, m: dict) -> None:
        q = text(m.get("q"), SEARCH_MAX)
        if q:
            await self.latest(self.search_q, cid, q, self.search)

    async def search(self, cid: str, q: str) -> None:
        """Les vidéos pour ce qu'un téléphone a tapé — ou la vidéo du lien qu'il a collé (sources.link_target :
        YouTube, Rutube, VK, Dzen, OK.ru), seule. Une recherche ne lit que les 100 premiers caractères, et la
        réponse n'en répète pas plus : la page des téléphones reconnaît ainsi la sienne."""
        loop, link = asyncio.get_running_loop(), sources.link_target(q)
        who = (self.people.get(cid) or {}).get("name", "?")
        try:
            if link is not None:   # sans attendre le tour des recherches : une requête légère, à un seul site
                items = [await loop.run_in_executor(None, sources.link_item, *link, self.can_embed())]
                log.info("lien collé par %s : %s (%s, %s)", who, items[0]["title"], items[0]["src"], items[0]["id"])
            else:
                async with self.search_lock:
                    if self.search_q.get(cid) != q:
                        return  # remplacée pendant l'attente
                    items = await loop.run_in_executor(None, sources.search_all, q[:100], self.can_embed())
        except sources.LinkRefused as e:   # la raison reste affichée sur le téléphone jusqu'à ce qu'il la ferme
            log.info("lien collé par %s, non pris : %s", who, e)
            await self.to_phone(cid, {"t": "notice", "level": "error", "text": str(e)})
            items = []
        except Exception as e:  # ni YouTube ni Rutube n'ont répondu, ou le site du lien
            log.warning("recherche « %s » : %s", q[:100], e)
            await self.to_phone(cid, {"t": "toast", "text": "La recherche a échoué, réessaie."})
            items = []
        if self.search_q.get(cid) == q:
            await self.to_phone(cid, {"t": "results", "q": q[:100], "items": items})

    async def on_suggest(self, cid: str, m: dict) -> None:
        """Aide à la saisie : des « artiste — titre » pour ce que le téléphone a commencé à taper. Rien pour un
        lien collé : ce n'est pas un titre à compléter."""
        q = text(m.get("q"), 60)
        if len(q) >= 2 and sources.link_target(q) is None:
            await self.latest(self.suggest_q, cid, q, self.suggest)

    async def suggest(self, cid: str, q: str) -> None:
        items = await asyncio.get_running_loop().run_in_executor(None, deezer.suggest, q)
        if self.suggest_q.get(cid) == q:
            await self.to_phone(cid, {"t": "suggestions", "q": q, "items": items})

    # ---------- ampli ----------
    async def on_amp(self, cid: str, m: dict) -> None:
        """Volume de l'ampli depuis un téléphone : un cran de plus, de moins, ou le silence. Jamais au-delà du
        plafond (heos.Amp.set_level), et quatre commandes par seconde au plus par téléphone."""
        amp, person = self.amp, self.people.get(cid)
        if amp is None or not amp.connected:
            await self.to_phone(cid, {"t": "amp", "amp": None})
            return
        if person is None:
            await self.to_phone(cid, {"t": "who"})
            return
        do, now = m.get("do"), time.monotonic()
        if do not in ("up", "down", "mute") or now - self.amp_at.get(cid, 0.0) < 0.25:
            return
        self.amp_at[cid] = now
        self.amp_by = (person["name"], now)
        before = amp.level
        ok = await (amp.set_mute(not amp.mute) if do == "mute" else amp.nudge(do == "up"))
        log.info("ampli : %s demandé par %s (volume %s)%s", do, person["name"], before, "" if ok else " : refusé")
        if not ok:
            capped = do == "up" and amp.connected and amp.level is not None and amp.level >= amp.max_level
            await self.to_phone(cid, {"t": "amp", "amp": self.amp_state(), "note":
                                      f"Volume au maximum prévu pour les téléphones ({amp.max_level})." if capped
                                      else "L'ampli n'a pas répondu."})

    async def on_amp_change(self, kind: str) -> None:
        """Appelée par heos.Amp à chaque changement : liaison, volume, morceau, lecture ou pause, position."""
        amp = self.amp
        if amp is None:
            return
        if kind != "seek":
            await self.to_phone("*", {"t": "amp", "amp": self.amp_state()})
        if kind == "volume" and self.amp_by and time.monotonic() - self.amp_by[1] < 3:
            await self.to_tvs({"t": "toast", "text": ("🔇 Ampli muet" if amp.mute else f"🔊 Volume {amp.level}")
                               + f" ({self.amp_by[0]})"})
        if kind != "volume":
            await self.listen_sync(kind)

    async def listen_sync(self, kind: str = "") -> None:
        """Tient le mode écoute à jour avec ce que l'ampli joue, et le dit aux écrans si le karaoké se tait."""
        amp = self.amp
        song = amp.song() if amp is not None and amp.state in ("play", "pause") else None
        key = None if song is None else hashlib.md5(
            "|".join(str(song.get(k) or "") for k in ("mid", "artist", "song")).encode()).hexdigest()[:10]
        old = self.listen
        if key != (old or {}).get("key"):
            if old and old.get("task"):
                old["task"].cancel()
            self.listen = None
            if song is not None:
                cover = song.get("image_url")
                self.listen = L = {"key": key, "title": text(song.get("song"), 150), "artist": text(song.get("artist"), 100),
                                   "album": text(song.get("album"), 100), "lyrics": None, "task": None,
                                   "cover": cover if isinstance(cover, str) and COVER_URL.match(cover) else None}
                L["task"] = asyncio.create_task(self.listen_lookup(L))
                log.info("l'ampli joue : %s — %s", L["artist"], L["title"])
            if self.now is None:
                await self.state_to_tvs()
        elif key is not None and self.now is None and kind in ("seek", "state"):
            pos = amp.position()
            await self.to_tvs({"t": "listen", "id": key, "pos": None if pos is None else round(pos, 2),
                               "playing": amp.playing, "duration": amp.duration})

    async def listen_lookup(self, L: dict) -> None:
        """Paroles du morceau que l'ampli joue : sur LRCLIB d'après l'artiste, le titre et la durée, comme pour
        un clip joué avec sa voix (pas de voix isolée, donc pas de calage : les temps sont ceux de la fiche).
        Gardées dans le cache : un morceau réécouté ne coûte plus de requête."""
        amp, path = self.amp, LISTEN / f"{L['key']}.lyrics.json"
        try:
            for _ in range(65):  # la durée n'arrive qu'avec un relevé de position : toutes les 5 s sur le vrai ampli
                if amp.duration:
                    break
                await asyncio.sleep(0.1)
            info = {"artist": L["artist"], "track": L["title"], "title": f"{L['artist']} - {L['title']}",
                    "duration": amp.duration, "channel": ""}
            lyrics = None
            if path.exists():
                lyrics = json.loads(path.read_text(encoding="utf-8"))
                if not lyrics.get("found") and time.time() - path.stat().st_mtime > 24 * 3600:
                    lyrics = None  # introuvables hier : la fiche a pu être ajoutée depuis
            if lyrics is None:
                LISTEN.mkdir(exist_ok=True)
                lyrics = await asyncio.get_running_loop().run_in_executor(None, processing.attach_lyrics, info, None, path)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("paroles du morceau de l'ampli (%s) : %s", L["title"], e)
            lyrics = {"found": False}
        if self.listen is not L:
            return  # l'ampli est passé à autre chose entre-temps
        if lyrics.get("found") and lyrics.get("length") and amp.duration and abs(lyrics["length"] - amp.duration) > 4:
            # fiche d'une version d'une autre durée : ses temps ne valent pas pour celle-ci, feuille à l'estime
            lyrics = {**lyrics, "loose": True}
        L["lyrics"], L["task"] = (lyrics if lyrics.get("found") else {"found": False}), None
        log.info("paroles du morceau de l'ampli : %s", "introuvables" if not lyrics.get("found") else
                 "texte seul ou autre version, feuille à l'estime" if lyrics.get("loose") else "synchronisées")
        if self.now is None:
            await self.state_to_tvs()

    async def on_add(self, cid: str, m: dict) -> None:
        person = self.people.get(cid)
        if person is None:
            await self.to_phone(cid, {"t": "who"})
            return
        vid = m.get("id")
        if not isinstance(vid, str) or not VIDEO_ID.match(vid):
            return
        same = next((it for it in self.queue if it["id"] == vid), None)
        if same and same["uid"] == person["uid"]:
            # renvoi automatique après une reconnexion : le premier envoi était bien arrivé
            await self.to_phone(cid, {"t": "notice", "level": "ok",
                                      "text": f"« {same['title']} » est bien dans la file, position {self.queue.index(same) + 1}."})
            return
        if same or (self.now and self.now["id"] == vid):
            await self.to_phone(cid, {"t": "notice", "level": "error", "text": "Cette chanson est déjà dans la file."})
            return
        # Pas de plafond par personne : il y en avait un (3 chansons en attente), retiré le 2026-12-21 à la
        # demande, un seul téléphone ajoutant souvent les chansons de toute la tablée.
        duration = m.get("duration") if isinstance(m.get("duration"), (int, float)) else None
        if duration and duration > MAX_DURATION:
            await self.to_phone(cid, {"t": "notice", "level": "error", "text": "Trop longue (12 min maximum)."})
            return
        title = text(m.get("title"), 150) or vid
        keep_voice = m.get("keep_voice") is True
        mode = "asis" if keep_voice or processing.looks_karaoke(title) else "kara"
        # « Pour qui ? » : un téléphone ajoute souvent les chansons de toute la tablée. `for` est le prénom de
        # qui chantera, affiché à la place de celui du téléphone ; la chanson reste celle du téléphone (uid) :
        # c'est lui qui peut la retirer, et lui qui reçoit ses messages.
        singer = text(m.get("for"), 24)
        if singer.casefold() == person["name"].casefold():
            singer = ""
        item = {"qid": self.next_qid, "id": vid, "title": title, "mode": mode,
                "duration": duration, "by": singer or person["name"], "uid": person["uid"], "cid": cid,
                "status": "preparing", "stage": "download", "step": "téléchargement"}
        # Chanson choisie dans l'aide à la saisie avant la recherche : des noms propres pour chercher les
        # paroles, à condition que la vidéo retenue soit bien cette chanson-là (son titre doit le dire).
        artist, track = text(m.get("artist"), 80), text(m.get("track"), 120)
        track = re.sub(r"\s*[\(\[].*?[\)\]]", "", track).strip() or track  # sans « (feat. …) », « (Live) »
        if artist and track and processing.title_match(track, title):
            item["hint"] = {"artist": artist, "track": track}
        self.next_qid += 1
        self.queue.append(item)
        log.info("ajout : %s par %s%s", item["title"], person["name"], f" pour {singer}" if singer else "")
        ready_soon = (CACHE / f"{vid}{'.kara' if mode == 'kara' else ''}.mp4").exists()
        if ready_soon:
            wait = "déjà prête"
        elif (not (CACHE / f"{vid}.mp4").exists() and sources.origin(vid)[0] == "youtube"
              and sources.youtube_blocked() and self.can_embed() and sources.direct_available()):
            wait = "YouTube bloque les téléchargements, elle passera en lecture directe si la vidéo l'autorise"
        else:
            wait = "téléchargement puis retrait de la voix (~3 min)" if mode == "kara" else "téléchargement"
        # Rien ne démarrera tant qu'aucun écran n'est ouvert : le dire à qui ajoute (le 2026-12-21, des chansons
        # « prêtes » ont attendu trois quarts d'heure, l'appli de la TV fermée, sans que rien ne le dise).
        no_screen = (" Aucun écran n'est ouvert pour l'instant : elle attendra."
                     if self.screen_for_phones() is None else "")
        await self.to_phone(cid, {"t": "notice", "level": "ok", "text":
                                  f"« {title} » ajoutée{' pour ' + singer if singer else ''} en position "
                                  f"{len(self.queue)} : {wait}.{no_screen}"})
        await self.to_tvs({"t": "toast", "text": f"🎤 {person['name']} a ajouté « {title} »"
                                                 + (f" pour {singer}" if singer else "")})
        await self.broadcast()
        self.wake_downloader.set()

    async def on_remove(self, cid: str, m: dict) -> None:
        person = self.people.get(cid)
        qid = m.get("qid")
        for it in self.queue:
            if it["qid"] == qid and person and it["uid"] == person["uid"]:
                self.queue.remove(it)
                await self.broadcast()
                await self.maybe_start()
                return

    async def on_skip(self, cid: str, m: dict) -> None:
        if self.now is None:
            return
        who = (self.people.get(cid) or {}).get("name", "quelqu'un")
        await self.to_tvs({"t": "toast", "text": f"⏭ Passée par {who}"})
        await self.advance(self.now["qid"])

    async def on_ctl(self, cid: str, m: dict) -> None:
        """Réglage de la chanson en cours depuis un téléphone : pause, niveau de voix (dir = 1 : plus de voix),
        décalage des paroles (dir = 1 : plus tard). Transmis tel quel à l'écran qui a la main, qui l'applique
        comme ses propres touches et l'affiche ; cinq par seconde au plus par téléphone."""
        person, now = self.people.get(cid), time.monotonic()
        if person is None:
            await self.to_phone(cid, {"t": "who"})
            return
        do, way = m.get("do"), m.get("dir")
        if (self.now is None or do not in ("pause", "voice", "lyrics") or (do != "pause" and way not in (1, -1))
                or now - self.ctl_at.get(cid, 0.0) < 0.2):
            return
        self.ctl_at[cid] = now
        if self.screen is None or self.screen not in self.ctl_tvs:
            await self.to_phone(cid, {"t": "toast", "text": "Cet écran ne prend pas les réglages du téléphone."})
            return
        await self.to_tvs({"t": "ctl", "do": do, "dir": 0 if do == "pause" else way, "qid": self.now["qid"],
                           "by": person["name"]})

    # ---------- TV éloignées ----------
    async def to_relay(self, msg: dict) -> None:
        ws = self.relay_ws
        if ws is not None and not ws.closed:
            try:
                await ws.send_str(json.dumps(msg))
            except (ConnectionResetError, RuntimeError):
                pass

    async def on_tvs(self, cid: str, m: dict, note: str = "") -> None:
        await self.to_phone(cid, {"t": "tvs", "items": self.links.public(), "note": note})

    async def on_tv_link(self, cid: str, m: dict) -> None:
        """Le code affiché par une TV, tapé sur un téléphone : on propose une clé au relais, qui la remet à la TV
        si ce code est bien affiché quelque part (on_paired). Dix codes refusés en dix minutes, et on attend."""
        person, code, now = self.people.get(cid), re.sub(r"\s", "", str(m.get("code") or "")[:12]), time.monotonic()
        if person is None:
            await self.to_phone(cid, {"t": "who"})
            return
        self.pair_misses = [t for t in self.pair_misses if now - t < 600]
        if len(self.pair_misses) >= 10:
            await self.on_tvs(cid, m, "Trop de codes refusés. Réessaie dans dix minutes.")
        elif not re.fullmatch(r"[0-9]{6}", code):
            await self.on_tvs(cid, m, "Le code affiché sur la TV a six chiffres.")
        elif code not in self.pairing:
            self.pairing[code] = (secrets.token_urlsafe(24), cid, person["name"])
            await self.to_relay({"pair": code, "key": self.pairing[code][0]})

    async def on_paired(self, data: dict) -> None:
        key, cid, name = self.pairing.pop(str(data.get("code")), ("", "", ""))
        if not key:
            return
        if data.get("ok") is not True:
            self.pair_misses.append(time.monotonic())
            await self.on_tvs(cid, {}, "Aucune TV n'affiche ce code. Vérifie-le sur l'écran.")
            return
        self.links.add(key, name)
        log.info("TV éloignée reliée par %s (%d en tout)", name, len(self.links.items))
        await self.to_relay({"tvs": self.links.hashes()})
        await self.on_tvs(cid, {}, "TV reliée : l'écran s'ouvre dans quelques secondes.")

    async def on_tv_unlink(self, cid: str, m: dict) -> None:
        person = self.people.get(cid)
        if person is None:
            await self.to_phone(cid, {"t": "who"})
            return
        if self.links.remove(m.get("id")):
            log.info("TV éloignée retirée par %s (%d restante(s))", person["name"], len(self.links.items))
            await self.to_relay({"tvs": self.links.hashes()})   # le relais ferme aussitôt ce qu'elle avait d'ouvert
        await self.on_tvs(cid, m, "TV retirée.")

    # ---------- chansons déjà prêtes ----------
    async def refresh_catalog(self) -> None:
        """Relit dans le cache la liste des chansons prêtes sans attente, hors de la boucle, et annonce leur
        nombre aux téléphones s'il a changé."""
        items = await asyncio.get_running_loop().run_in_executor(None, build_catalog)
        self.catalog = items
        if len(items) != self.ready_n:
            self.ready_n = len(items)
            await self.to_phone("*", self.phone_state())

    def catalog_changed(self) -> None:
        """Une chanson vient d'entrer dans le cache, ou d'y être traitée : la liste est à refaire."""
        self.catalog = None
        self.spawn(self.refresh_catalog())

    async def on_catalog(self, cid: str, m: dict) -> None:
        """Les chansons du cache qui démarrent sans attente, pour le téléphone qui les demande. `queued` : déjà
        dans la file ou en train de jouer."""
        if self.catalog is None:
            await self.refresh_catalog()
        busy = {it["id"] for it in self.queue} | ({self.now["id"]} if self.now else set())
        await self.to_phone(cid, {"t": "catalog", "items": [{**it, "queued": it["id"] in busy}
                                                              for it in self.catalog or []]})

    # ---------- préparation à l'avance ----------
    # Demandé le 2026-12-21 (« préparer une playlist la veille ») : la page http://127.0.0.1:8765/preparer, sur
    # ce poste, reçoit une liste de chansons ; l'appli les télécharge, en retire la voix et cale leurs paroles
    # quand rien ne presse, pour qu'à la soirée elles démarrent sans attente (les téléphones les trouvent dans
    # leurs « chansons déjà prêtes »). Elles passent par les mêmes tâches que les chansons de la file
    # (downloader, separator), après elles, et gardent la priorité basse de l'appli (tune_priority).
    def prep_next(self, stage: str) -> dict | None:
        """La chanson de la liste de préparation à faire passer par l'étape `stage` (« download » ou
        « separate »), ou None : rien à faire, liste suspendue, ou ce n'est pas le moment. Aucune n'est prise
        tant qu'une chanson de la soirée se prépare ; une fois prise, elle va au bout de son étape : une
        chanson ajoutée à ce moment-là attend donc la fin d'un retrait de voix (20 à 35 s par le serveur de
        calcul, 1 à 3 min sur ce poste)."""
        if self.prep_paused or any(it.get("status") == "preparing" for it in self.queue):
            return None
        if stage == "separate":
            if self.refiner_on and self.next_to_refine() is not None:
                return None   # des paroles d'une chanson de la soirée attendent l'alignement mot à mot : elles d'abord
            return next((it for it in self.prep if it["stage"] == "separate"), None)
        # Téléchargement : une seule chanson d'avance sur le retrait de la voix, et pas de rafale sur YouTube.
        if any(it["stage"] == "separate" and not it.get("separating") for it in self.prep):
            return None
        now, blocked = time.monotonic(), sources.youtube_blocked()
        for it in self.prep:
            if it["stage"] != "download" or now < it.get("retry_at", 0.0):
                continue
            if not (CACHE / f"{it['id']}.mp4").exists() and sources.origin(it["id"])[0] == "youtube":
                if blocked:
                    it["step"] = "en attente : YouTube bloque les téléchargements"
                    continue
                if now - self.prep_yt_at < PREP_YT_GAP:
                    continue
            return it
        return None

    def prep_coming(self) -> bool:
        """La liste de préparation a-t-elle une chanson en route, ou qui s'y mettra d'elle-même : en plein
        retrait de sa voix, en attente de ce retrait, en téléchargement ou à son tour d'être téléchargée ? Le
        contrôle à l'oreille des fiches du cache (hearer) lui laisse alors le serveur de calcul : un retrait de
        voix qui le trouve pris se fait sur ce poste, en une à trois minutes au lieu de vingt secondes.
        Non : liste finie, suspendue, ou dont tout ce qui reste attend que YouTube laisse de nouveau
        télécharger. Comme prep_next, sans rien modifier ; appelée aussi depuis le thread d'un contrôle."""
        items = [it for it in list(self.prep) if it.get("status") == "preparing"]
        if any(it.get("separating") for it in items):
            return True   # un retrait de voix en cours va au bout, liste suspendue ou non
        if self.prep_paused or not items:
            return False
        now, blocked = time.monotonic(), None
        for it in items:
            if it.get("stage") == "separate":
                return True
            if now < it.get("retry_at", 0.0):
                continue
            if not (CACHE / f"{it['id']}.mp4").exists() and sources.origin(it["id"])[0] == "youtube":
                if blocked is None:
                    blocked = sources.youtube_blocked()
                if blocked:
                    continue
            return True
        return False

    def next_to_refine(self) -> str | None:
        """La chanson de la soirée (dans la file, ou en cours) dont les paroles attendent l'alignement mot à
        mot, ou y passent."""
        return next((it["id"] for it in [*self.queue, self.now] if it and it.get("status") == "ready"
                     and it["id"] not in self.refined and refinable(it["id"], it.get("lyrics"))), None)

    def prep_add(self, songs) -> str:
        """Ajoute à la liste de préparation les chansons choisies sur la page : pour chacune `id`, `title`,
        `duration`, et `artist` / `track` (la ligne tapée) pour chercher les paroles. Rend une phrase pour
        la page."""
        added = ready = known = refused = 0
        for s in songs if isinstance(songs, list) else []:
            vid = s.get("id") if isinstance(s, dict) else None
            if not isinstance(vid, str) or not VIDEO_ID.match(vid):
                refused += 1
                continue
            duration = s.get("duration") if isinstance(s.get("duration"), (int, float)) else None
            title = text(s.get("title"), 150) or vid
            mode = "asis" if processing.looks_karaoke(title) else "kara"
            old = next((it for it in self.prep if it["id"] == vid), None)
            if song_ready(vid, mode):
                ready += 1
            elif old is not None and old["status"] != "error":
                known += 1
            elif (duration and duration > MAX_DURATION) or (old is None and len(self.prep) >= PREP_MAX):
                refused += 1
            else:
                if old is not None:
                    self.prep.remove(old)   # un échec d'avant : on repart d'une ligne neuve
                item = {"pid": self.next_pid, "id": vid, "title": title, "mode": mode, "duration": duration,
                        "prep": True, "status": "preparing", "stage": "download", "step": "en attente"}
                artist, track = text(s.get("artist"), 80), text(s.get("track"), 120)
                track = re.sub(r"\s*[\(\[].*?[\)\]]", "", track).strip() or track   # comme on_add
                if artist and track and processing.title_match(track, title):
                    item["hint"] = {"artist": artist, "track": track}
                self.next_pid += 1
                self.prep.append(item)
                added += 1
        if added:
            log.info("liste de préparation : %d chanson(s) ajoutée(s), %d en tout", added, len(self.prep))
        said = [f"{added} chanson{'s' if added > 1 else ''} ajoutée{'s' if added > 1 else ''} à la liste"]
        if ready:
            said.append(f"{ready} déjà prête{'s' if ready > 1 else ''}")
        if known:
            said.append(f"{known} déjà dans la liste")
        if refused:
            said.append(f"{refused} refusée{'s' if refused > 1 else ''} (trop longue, ou liste pleine)")
        return ", ".join(said) + "."

    def prep_state(self) -> dict:
        """La liste de préparation pour la page : chaque chanson et où elle en est, le temps qu'il reste à
        l'estime, et ce qui la retient (liste suspendue, chanson de la soirée en préparation, YouTube)."""
        remote, now, items, left = processing.remote_ready(), time.time(), [], 0.0
        for it in self.prep:
            eta = it.get("eta") if it["status"] == "preparing" and it.get("step") != "en attente" else None
            eta_in = max(0, round(eta - now)) if eta and eta > now else None
            if it["status"] == "preparing":
                dur = it.get("duration") or 240
                whole = (0 if (CACHE / f"{it['id']}.mp4").exists() else 15) + (
                    prep_step("préparation du son", dur, remote)[1] if it["mode"] == "kara" else 5)
                left += min(whole, eta_in) if eta_in is not None and it.get("separating") else whole
            items.append({"pid": it["pid"], "id": it["id"], "title": it["title"], "duration": it.get("duration"),
                          "mode": it["mode"], "status": it["status"], "step": it.get("step"), "eta_in": eta_in,
                          "src": sources.origin(it["id"])[0], "took": it.get("took")})
        return {"items": items, "paused": self.prep_paused, "left_s": round(left),
                "party": any(it.get("status") == "preparing" for it in self.queue),
                "youtube_blocked": sources.youtube_blocked(), "remote": remote}

    def save_prep(self) -> None:
        """Enregistre la liste de préparation : un redémarrage de l'appli la reprend où elle en était."""
        data = {"next_pid": self.next_pid, "paused": self.prep_paused,
                "items": [{k: it.get(k) for k in PREP_SAVED} for it in self.prep]}
        try:
            tmp = self.prep_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.prep_file)
        except OSError as e:
            log.warning("liste de préparation non enregistrée : %s", e)

    def restore_prep(self) -> None:
        """Reprend la liste de préparation enregistrée, sans limite d'âge (elle se prépare la veille). Une
        chanson dont la préparation a été interrompue repart du téléchargement, immédiat si le fichier est là."""
        try:
            data = json.loads(self.prep_file.read_text(encoding="utf-8"))
            for saved in data.get("items") or []:
                if not (isinstance(saved.get("pid"), int) and VIDEO_ID.match(saved.get("id") or "")
                        and saved.get("mode") in ("kara", "asis")):
                    continue
                it = {k: saved.get(k) for k in PREP_SAVED}
                it["prep"], it["title"] = True, text(it.get("title"), 150) or it["id"]
                if it.get("status") in ("ready", "error"):
                    it["stage"] = it["status"]
                else:
                    it.update(status="preparing", stage="download", step="en attente")
                self.prep.append(it)
            self.next_pid = max([int(data.get("next_pid") or 1)] + [it["pid"] + 1 for it in self.prep])
            self.prep_paused = data.get("paused") is True
        except Exception as e:  # fichier absent, abîmé ou d'un autre format : on repart d'une liste vide
            if not isinstance(e, FileNotFoundError):
                log.warning("liste de préparation enregistrée illisible : %s", e)
            self.prep.clear()
            return
        todo = sum(1 for it in self.prep if it["status"] == "preparing")
        if todo:
            log.info("liste de préparation reprise : %d chanson(s) à préparer%s", todo,
                     " (suspendue)" if self.prep_paused else "")
            self.wake_downloader.set()


# ---------- vidéos ----------
INFO_KEYS = ("title", "duration", "artist", "track", "channel")


def build_catalog() -> list[dict]:
    """Les chansons du cache qui démarrent sans attente, pour les téléphones, par ordre alphabétique. `kind` :
    « kara » (clip traité : voix retirée et paroles), « asis » (vidéo karaoké, jouée telle quelle) ou « voice »
    (clip resté avec sa voix d'origine : le retirer demanderait un passage de Demucs, il est donc proposé avec
    sa voix). Une vidéo du cache sans fiche {id}.info.json n'a pas de titre à montrer : elle n'y est pas."""
    import unicodedata
    out = []
    for meta in CACHE.glob("*.info.json"):
        vid = meta.name[:-len(".info.json")]
        video = CACHE / f"{vid}.mp4"
        try:
            if not VIDEO_ID.match(vid) or not video.exists():
                continue
            info = json.loads(meta.read_text(encoding="utf-8"))
            title = text(info.get("title"), 150)
            if not title:
                continue
            lyr, found = CACHE / f"{vid}.lyrics.json", False
            kara = (CACHE / f"{vid}.kara.mp4").exists() and lyr.exists()
            if lyr.exists():
                found = bool(json.loads(lyr.read_text(encoding="utf-8")).get("found"))
            dur = info.get("duration")
            out.append({"id": vid, "title": title, "duration": dur if isinstance(dur, (int, float)) else None,
                        "kind": "kara" if kara else "asis" if processing.looks_karaoke(title) else "voice",
                        "lyrics": found, "src": sources.origin(vid)[0],
                        "at": int(meta.stat().st_mtime)})   # date du téléchargement : la fiche n'est écrite qu'alors
        except (OSError, ValueError, AttributeError):
            continue   # fiche illisible, ou fichier remplacé pendant la lecture : la chanson manquera à la liste
    out.sort(key=lambda it: unicodedata.normalize("NFKD", it["title"]).casefold())
    return out


class Unplayable(Exception):
    """La vidéo existe, mais l'appli ne la joue pas (trop longue, en direct). Le message est fait pour qui l'a demandée."""


def download_video(vid: str) -> dict:
    """Met la vidéo en cache (en H.264) et renvoie ses métadonnées. La recherche et le téléchargement
    eux-mêmes sont dans sources.py (YouTube ou Rutube selon l'identifiant).

    Une vidéo déjà en cache ne coûte aucune requête au site : ses métadonnées sont dans {id}.info.json
    (ou, pour les plus anciennes, réduites à la durée lue par ffprobe ; le titre vient alors du téléphone)."""
    target, meta = CACHE / f"{vid}.mp4", CACHE / f"{vid}.info.json"
    if target.exists():
        ensure_tv_video(vid)
        ensure_audio_extras(vid)
        if meta.exists():
            return json.loads(meta.read_text(encoding="utf-8"))
        return {"duration": media_duration(target)}
    info = sources.fetch(vid)
    if not target.exists():
        # yt-dlp a écarté la vidéo (sources.too_long) : la recherche le disait d'avance, mais pas un lien collé
        # vers YouTube, dont la durée n'est connue qu'ici.
        seen = info if isinstance(info, dict) else {}
        if seen.get("is_live") or seen.get("live_status") in ("is_live", "is_upcoming"):
            raise Unplayable("C'est un direct : il ne peut pas être joué ici.")
        if isinstance(seen.get("duration"), (int, float)) and seen["duration"] > MAX_DURATION:
            raise Unplayable("Trop longue (12 min maximum).")
        raise RuntimeError("vidéo trop longue ou indisponible")
    ensure_tv_video(vid)
    ensure_audio_extras(vid)
    data = {k: info.get(k) for k in INFO_KEYS}
    data["channel"] = data["channel"] or info.get("uploader")
    meta.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def media_duration(path: Path) -> float | None:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True).stdout.strip()
    try:
        return round(float(out), 1)
    except ValueError:
        return None


def video_format(path: Path) -> str:
    """« codec largeur hauteur », par exemple « h264 1280 720 »."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=codec_name,width,height", "-of", "csv=p=0:s=x", str(path)],
                         capture_output=True, text=True)
    return out.stdout.strip().replace("x", " ")


def tv_ready(path: Path) -> bool:
    return video_format(path) == f"h264 {TV_W} {TV_H}"


def ensure_tv_video(vid: str) -> None:
    """Met l'image au format de la TV (H.264 1280x720, bandes noires si besoin), sur place et sans YouTube.
    La version sans voix récupère la nouvelle image et garde sa bande son (pas de nouveau passage de Demucs)."""
    src, kara = CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4"
    if not tv_ready(src):
        log.info("%s (%s) : réencodage au format TV", src.name, video_format(src) or "?")
        tmp = src.with_suffix(".tv.tmp.mp4")
        vf = (f"scale={TV_W}:{TV_H}:force_original_aspect_ratio=decrease,"
              f"pad={TV_W}:{TV_H}:(ow-iw)/2:(oh-ih)/2,setsar=1")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
                        "-vf", vf, "-fpsmax", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                        "-maxrate", "3M", "-bufsize", "6M", "-g", "60", "-profile:v", "high", "-level", "3.1",
                        "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(tmp)],
                       capture_output=True, check=True)
        tmp.replace(src)  # l'ancien fichier n'est remplacé qu'une fois le nouveau complet
    if kara.exists() and not tv_ready(kara):
        remux_kara(src, kara)


def ensure_audio_extras(vid: str) -> None:
    """Les fichiers annexes d'une chanson (_audio_extras), jamais pendant qu'une mise à niveau sonore remplace
    des fichiers (processing.level_song) : les dates comparées seraient celles d'un état intermédiaire, et la
    voix seule serait refaite à partir d'un clip et d'une version karaoké qui ne vont pas ensemble."""
    with processing._level_lock:
        _audio_extras(vid)


def _audio_extras(vid: str) -> None:
    """Son seul ({id}.m4a, {id}.kara.m4a) et image fixe ({id}.jpg) pour l'écran de la TV. Rapide : le son
    est copié tel quel, sans réencodage. Refait si la vidéo source est plus récente.

    Pour un clip dont la voix a été retirée, aussi les deux fichiers du réglage du niveau de voix (3 à 20 s de
    calcul selon la durée) : la voix seule ({id}.voice.m4a), que l'écran Chrome mélange en direct, et le clip
    avec la voix à 35 % ({id}.v35.mp4, 13 à 77 Mo), que la TV joue quand on lui demande la « voix moyenne »."""
    src, kara = CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4"
    for video in (src, kara):
        audio = video.with_suffix(".m4a")
        if video.exists() and (not audio.exists() or audio.stat().st_mtime < video.stat().st_mtime):
            tmp = audio.with_suffix(".tmp.m4a")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vn", "-map", "0:a:0", "-c:a", "copy",
                            "-movflags", "+faststart", str(tmp)], capture_output=True, check=True)
            tmp.replace(audio)
    if kara.exists():
        newest = max(src.stat().st_mtime, kara.stat().st_mtime)
        voice, mid = CACHE / f"{vid}.voice.m4a", CACHE / f"{vid}.v{MID_PCT}.mp4"
        todo = [p for p in (voice, mid) if not p.exists() or p.stat().st_mtime < newest]
        if todo:
            try:
                processing.voice_extras(src, kara, voice if voice in todo else None, mid if mid in todo else None)
            except Exception as e:  # la chanson se joue très bien sans : seul le réglage de la voix manquera
                log.warning("fichiers du réglage de la voix de %s non fabriqués : %s", vid, str(e)[:200])
    poster = CACHE / f"{vid}.jpg"
    if not poster.exists():
        at = (media_duration(src) or 60) * 0.3  # au tiers du clip : plus parlant que l'écran noir du début
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.1f}", "-i", str(src), "-frames:v", "1",
                        "-q:v", "3", str(poster)], capture_output=True, check=True)


def level_song(vid: str, party: "Party | None" = None, on_start=lambda: None, redo: bool = False) -> str:
    """Amène la chanson au niveau sonore commun (processing.level_song : un gain par chanson, mesuré sur le
    fichier joué par défaut, appliqué à tous ses fichiers ; rien à faire quand c'est déjà fait). Demandé le
    2026-12-21 (« une normalisation du volume entre les chansons »). Ne coûte jamais la chanson : au pire elle
    garde son niveau. La chanson qui joue n'est pas touchée. Rend ce qui a été fait (« échec » si rien n'a pu
    l'être). `redo` : refaire aussi une chanson réencodée avec un ancien réglage de l'encodeur."""
    try:
        done = processing.level_song(CACHE, vid, lambda: bool(party and (
            (party.now and party.now.get("id") == vid) or party.resumed == vid)), on_start, redo)
        if done not in ("déjà fait", "coupé"):
            log.info("niveau sonore de %s : %s", vid, done)
        return done
    except Exception as e:
        log.warning("niveau sonore de %s non réglé : %s", vid, str(e)[:300])
        return "échec"


async def level_restored(party: Party) -> None:
    """Au démarrage : les chansons déjà prêtes d'une file reprise passent elles aussi au niveau commun (celles
    qui se préparent encore y passent en fin de préparation)."""
    loop = asyncio.get_running_loop()
    for it in list(party.queue):
        if it.get("status") == "ready" and it.get("mode") != "embed" and it in party.queue:
            await loop.run_in_executor(None, level_song, it["id"], party)


LEVEL_START = 20   # secondes laissées au démarrage (file reprise, écran, relais) avant de s'occuper du cache
LEVEL_RETRY = 30   # attente avant de revenir à une chanson qui jouait, quand il ne reste qu'elle


def unlevelled_cache() -> list[str]:
    """Chansons du cache qui ne sont pas encore au niveau sonore commun : pas de marque {id}.niveau.json, marque
    d'un autre niveau visé, ou fichiers réencodés restés en attente ; et celles qui gagnent à être refaites
    (processing.level_stale : réencodées avec un ancien réglage de l'encodeur, fichiers d'avant gardés).
    Vide si la mise à niveau est coupée."""
    target = processing.tuning().get("niveau", processing.LEVEL_TARGET)
    if not target:
        return []
    target = min(-8.0, max(-30.0, target))
    out = []
    for vid in sorted({p.name.split(".")[0] for p in CACHE.glob("*.mp4")}):
        if not VIDEO_ID.match(vid):
            continue
        try:
            state = json.loads((CACHE / f"{vid}.niveau.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if (state.get("pending") or "ref" not in state or abs(state.get("target", 0.0) - target) >= 0.3
                or processing.level_stale(CACHE, vid, state)):
            out.append(vid)
    return out


async def leveller(party: Party) -> None:
    """Met au niveau sonore commun les chansons du cache qui n'y sont pas encore, une à la fois, quand aucune
    chanson ne se prépare. Demandé le 2026-12-21 (« vas y », à ma proposition de passer tout le cache d'un
    coup) : sans cela une chanson du cache n'y passe qu'à son prochain ajout, avec 15 à 25 s d'attente. La
    chanson qui joue est laissée de côté et reprise ensuite ; après un redémarrage de l'appli, on reprend où
    on en était (les marques disent ce qui est fait). C'est aussi ici, et pas à l'ajout d'une chanson, qu'une
    chanson réencodée avec un ancien réglage de l'encodeur est refaite à partir de ses fichiers d'avant."""
    loop = asyncio.get_running_loop()
    await asyncio.sleep(LEVEL_START)
    todo = await loop.run_in_executor(None, unlevelled_cache)
    if not todo:
        return
    log.info("niveau sonore : %d chanson(s) du cache à mettre à niveau quand rien ne se prépare", len(todo))
    t0, total, tries, left = time.monotonic(), len(todo), {}, []
    while todo:
        vid = todo.pop(0)
        while any(it.get("status") == "preparing" for it in list(party.queue)):
            await asyncio.sleep(5)  # une chanson attendue passe avant le cache
        said = await loop.run_in_executor(None, level_song, vid, party, lambda: None, True)
        if said == "coupé":
            return
        later = "plus tard" in said or "pas encore" in said  # elle joue, ou un lecteur tient ses fichiers
        if later or said == "échec":
            tries[vid] = tries.get(vid, 0) + 1
            if tries[vid] < (12 if later else 2):
                todo.append(vid)
                await asyncio.sleep(LEVEL_RETRY if len(todo) == 1 else 1)
            else:
                left.append(vid)
    log.info("niveau sonore : cache passé en %.0f s, %d chanson(s) sur %d%s", time.monotonic() - t0,
             total - len(left), total, f" ; restent {', '.join(left)}" if left else "")


def remux_kara(src: Path, kara: Path) -> None:
    tmp = kara.with_suffix(".tv.tmp.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-i", str(kara), "-map", "0:v:0", "-map", "1:a:0",
                    "-c", "copy", "-shortest", "-movflags", "+faststart", str(tmp)], capture_output=True, check=True)
    tmp.replace(kara)


def video_codec(path: Path) -> str:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return out.stdout.strip()


def mark_ready(item: dict, step: str | None = None) -> None:
    item["stage"], item["status"], item["step"] = "ready", "ready", step
    if item.get("prep"):   # préparée à l'avance : tout est dans le cache, la liste n'en garde que la ligne
        item.pop("lyrics", None)
        item.pop("info", None)


def song_ready(vid: str, mode: str) -> bool:
    """La chanson démarrerait-elle sans attente ? « kara » : clip traité (voix retirée, paroles cherchées) ;
    « asis » (vidéo jouée telle quelle) : téléchargée."""
    if mode == "kara":
        return (CACHE / f"{vid}.kara.mp4").exists() and (CACHE / f"{vid}.lyrics.json").exists()
    return (CACHE / f"{vid}.mp4").exists()


async def idle(event: asyncio.Event, more: bool = False) -> None:
    """Attend d'être réveillée ; POLL secondes au plus quand du travail de fond (liste de préparation) attend
    son heure."""
    event.clear()
    try:
        await asyncio.wait_for(event.wait(), POLL if more else None)
    except asyncio.TimeoutError:
        pass


async def plain_lyrics(party: Party, item: dict, info: dict) -> None:
    """Paroles d'une chanson jouée avec sa voix (pas de Demucs, donc pas de calage sur le chant) : elles sont
    affichées aux temps de LRCLIB, que les flèches ↑/↓ de l'écran permettent de décaler."""
    item["step"] = "paroles"
    await party.broadcast()
    lyr = CACHE / f"{item['id']}.lyrics.json"
    try:
        if lyr.exists():
            item["lyrics"] = json.loads(lyr.read_text(encoding="utf-8"))
        else:
            item["lyrics"] = await asyncio.get_running_loop().run_in_executor(
                None, processing.attach_lyrics, {**info, "title": item["title"]}, None, lyr)
    except Exception as e:
        log.warning("paroles de %s : %s", item["id"], e)


async def play_direct(party: Party, item: dict) -> None:
    """YouTube refuse le téléchargement : la chanson passera par le lecteur YouTube intégré de l'écran Chrome,
    avec sa voix d'origine, si le propriétaire de la vidéo autorise ce lecteur."""
    vid = item["id"]
    if not party.can_embed():
        await party.drop(item, "YouTube bloque les téléchargements pour l'instant. Prends un résultat marqué "
                               "« Rutube » ou « ✓ disponible ».")
        return
    if not sources.direct_available():  # le lecteur intégré vient de refuser des vidéos qu'il aurait dû jouer
        await party.drop(item, "YouTube bloque les téléchargements et refuse aussi la lecture directe pour l'instant. "
                               "Prends un résultat marqué « Rutube » ou « ✓ disponible ».")
        return
    ok = False if sources.player_refused(vid) else (
        await asyncio.get_running_loop().run_in_executor(None, sources.embeddable, vid))
    if ok is False:
        await party.drop(item, "YouTube bloque les téléchargements, et cette vidéo interdit la lecture directe. "
                               "Prends une autre version, ou un résultat marqué « Rutube ».")
        return
    wanted_kara = item["mode"] == "kara"
    item["mode"] = "embed"
    if not processing.looks_karaoke(item["title"]):
        await plain_lyrics(party, item, {"duration": item.get("duration"), "channel": ""})
    mark_ready(item, "lecture directe")
    log.info("lecture directe (YouTube bloque le téléchargement) : %s", item["title"])
    await party.to_singer(item, {"t": "notice", "level": "ok", "text":
                                 f"« {item['title']} » passera en lecture directe depuis YouTube"
                                 + (", avec la voix d'origine : YouTube bloque les téléchargements, la voix ne "
                                    "peut pas être retirée." if wanted_kara else ".")})


def load_cached_kara(item: dict) -> bool:
    """Le clip a-t-il déjà été traité lors d'une soirée précédente ?"""
    lyr = CACHE / f"{item['id']}.lyrics.json"
    if (CACHE / f"{item['id']}.kara.mp4").exists() and lyr.exists():
        item["lyrics"] = json.loads(lyr.read_text(encoding="utf-8"))
        return True
    return False


def download_wait(src: str, dur: float | None) -> float:
    """Secondes annoncées pour le téléchargement d'une vidéo qui n'est pas encore sur le PC, mise au format de la
    TV comprise. `dur` : sa durée, quand le téléphone la connaît.

    Rutube : 3 à 4 s de téléchargement, jusqu'à 14 s quand il faut réencoder (mesuré le 2026-12-20 sur 14
    chansons). YouTube : une vingtaine de secondes. VK, Dzen, OK.ru (lien collé), mesurés le 2026-12-22 par
    essais/essai_lien_reel.py sur six vidéos, de la demande à la vidéo prête. VK bride chaque connexion, et le
    temps y suit la durée : 22 s pour 60 s de vidéo en 720p, 34 s pour 154 s ; 22 s pour 195 s en 240p, réencodage
    compris. Dzen : 9 s pour 243 s. OK.ru : 11 s pour 100 s, 21 s pour 132 s d'une image à réencoder. Les durées
    annoncées sont un peu au-dessus. `dur` vient du téléphone : bornée, et ignorée si ce n'est pas un nombre."""
    if src == "vk" and isinstance(dur, (int, float)) and dur > 0:
        return 15 + 0.15 * min(dur, MAX_DURATION)
    return {"rutube": 15, "youtube": 20, "dzen": 20, "ok": 25}.get(src, 45)


async def downloader(party: Party) -> None:
    loop = asyncio.get_running_loop()
    while True:
        # les chansons de la soirée d'abord, puis celles de la liste de préparation (Party.prep_next)
        item = next((it for it in party.queue if it["stage"] == "download"), None) or party.prep_next("download")
        if item is None:
            await idle(party.wake_downloader, any(it["stage"] == "download" for it in party.prep))
            continue
        t0, prep = time.monotonic(), bool(item.get("prep"))
        cached = (CACHE / f"{item['id']}.mp4").exists()
        if prep and not cached and sources.origin(item["id"])[0] == "youtube":
            party.prep_yt_at = t0
        item["step"] = "vérification" if cached else "téléchargement"
        item["eta"] = time.time() + (3 if cached else download_wait(sources.origin(item["id"])[0], item.get("duration")))
        await party.broadcast()
        try:
            info = await loop.run_in_executor(None, download_video, item["id"])
            item["title"] = text(info.get("title"), 150) or item["title"]
            item["duration"] = info.get("duration") or item["duration"]
            hint = item.get("hint")
            if hint and not (info.get("artist") and info.get("track")):
                info = {**info, "artist": hint["artist"], "track": hint["track"]}  # voir on_add
            item["info"] = info
            log.info("téléchargée en %.0f s : %s", time.monotonic() - t0, item["title"])
            if not cached:
                party.catalog_changed()   # une vidéo de plus dans le cache
            if item["mode"] == "asis" or (CACHE / f"{item['id']}.kara.mp4").exists():
                # La chanson va être prête sans passer par Demucs : niveau sonore commun d'abord (les autres
                # y passent après le retrait de la voix, voir separator).
                def on_level(item=item) -> None:
                    item["step"], item["eta"] = "mise à niveau du son", time.time() + 20
                    asyncio.run_coroutine_threadsafe(party.broadcast(), loop)
                await loop.run_in_executor(None, level_song, item["id"], party, on_level)
            if item["mode"] == "asis" and not processing.looks_karaoke(item["title"]):
                # Clip joué avec sa voix (case cochée) : les paroles quand même.
                await plain_lyrics(party, item, info)
                mark_ready(item, None if (item.get("lyrics") or {}).get("found") else "sans paroles")
            elif item["mode"] == "asis":
                mark_ready(item)
            elif load_cached_kara(item):
                mark_ready(item)
                party.wake_refiner.set()  # traitée avant l'alignement mot à mot : il a peut-être à faire
                party.wake_hearer.set()   # restée sans paroles : le serveur de calcul sait peut-être les transcrire
            else:
                item["stage"], item["step"] = "separate", "en attente du retrait de la voix"
                item["eta"] = None
                party.wake_separator.set()
        except YoutubeBlocked as e:
            log.warning("YouTube refuse le téléchargement de %s : %s", item["id"], str(e)[:120])
            if prep:   # elle attendra que YouTube laisse de nouveau télécharger
                item["step"], item["eta"] = "en attente : YouTube bloque les téléchargements", None
                item["retry_at"] = time.monotonic() + PREP_RETRY
            else:
                await play_direct(party, item)
        except Unplayable as e:
            log.warning("%s n'est pas téléchargée : %s", item["id"], e)
            await party.drop(item, str(e))
        except Exception as e:
            log.warning("échec du téléchargement de %s : %s", item["id"], e)
            await party.drop(item, "Vidéo indisponible ou protégée : essaie une autre version.")
        if prep:
            party.save_prep()
        await party.broadcast()
        await party.maybe_start()


def prep_step(step: str, dur: float, remote: bool) -> tuple[str, float | None]:
    """Une étape de la préparation d'une chanson : (texte montré aux téléphones et à l'écran, secondes annoncées
    avant qu'elle soit prête — None : l'annonce d'avant tient toujours). `remote` : le retrait de la voix est
    confié au serveur de calcul (processing.remote_ready).

    Mesuré le 2026-12-21. Retrait de la voix par Demucs sur ce poste : ~0,85 s de calcul par seconde de musique ;
    par le serveur de calcul : 17 s pour 3 min de musique, 35 s quand il a rendu son modèle. Paroles + mixage :
    ~15 s. Fichiers du réglage de la voix (voix seule, clip à 35 %) : 3 à 20 s selon la durée, soit ~0,05 s par
    seconde de musique (sur 12 chansons)."""
    if step == "préparation du son":
        return step, (0.05 * dur + 50 if remote else 0.9 * dur + 30)
    if step == "retrait de la voix":
        return step, (0.05 * dur + 40 if remote else 0.9 * dur + 20)
    if step == "retrait de la voix, sur ce poste":   # le serveur de calcul, sollicité, vient de refuser ou d'échouer
        return "retrait de la voix", 0.9 * dur + 20
    if step == "paroles":
        return step, 0.05 * dur + 15
    if step == "paroles à l'oreille":                # pas de fiche : le serveur de calcul transcrit la voix, 15 à 21 s
        return step, 0.05 * dur + 25                 # (mesuré le 2026-12-22 sur trois chansons de 3 à 4 min)
    if step == "recalage des paroles":               # le modèle d'alignement écoute tout le morceau
        return step, 0.5 * dur + 5
    return step, None


async def separator(party: Party) -> None:
    """Retire la voix et cale les paroles, une chanson à la fois (Demucs occupe la moitié des cœurs)."""
    loop = asyncio.get_running_loop()
    while True:
        # les chansons de la soirée d'abord, puis celles de la liste de préparation (Party.prep_next)
        item = next((it for it in party.queue if it["stage"] == "separate"), None) or party.prep_next("separate")
        if item is None:
            await idle(party.wake_separator, any(it["stage"] == "separate" for it in party.prep))
            continue
        prep = bool(item.get("prep"))
        if prep and load_cached_kara(item):   # traitée entre-temps, pour la soirée
            mark_ready(item)
            party.save_prep()
            party.wake_downloader.set()
            continue

        dur = item.get("duration") or 240

        def on_step(step: str, item=item) -> None:
            item["step"], wait = prep_step(step, dur, processing.remote_ready())
            if wait is not None:
                item["eta"] = time.time() + wait
            asyncio.run_coroutine_threadsafe(party.broadcast(), loop)

        item["separating"] = True
        item["step"], wait = prep_step("préparation du son", dur, processing.remote_ready())
        item["eta"] = time.time() + wait
        await party.broadcast()
        vid = item["id"]
        t0 = time.monotonic()
        try:
            item["lyrics"] = await loop.run_in_executor(
                None, processing.process_clip, CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4",
                CACHE / f"{vid}.lyrics.json", {**item["info"], "title": item["title"]}, DEMUCS_THREADS, on_step)
            await loop.run_in_executor(None, ensure_audio_extras, vid)  # son seul, voix seule, clip à 35 % de voix
            await loop.run_in_executor(None, level_song, vid, party)   # niveau sonore commun (une dizaine de secondes)
            if (item["lyrics"].get("sure") is False or item["lyrics"].get("check")) and processing.word_model_ready():
                # Calage douteux (clip remonté), ou fiche plus longue que le clip (`check` : autre version) :
                # les paroles peuvent être à des dizaines de secondes de la voix. Le modèle d'alignement les
                # replace avant le premier passage, au prix de la moitié de la durée du morceau ; pour les
                # autres chansons il passe après coup.
                on_step("recalage des paroles")
                try:
                    item["lyrics"] = await loop.run_in_executor(
                        None, processing.word_align, CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4",
                        CACHE / f"{vid}.lyrics.json", DEMUCS_THREADS) or item["lyrics"]
                    party.refined.add(vid)
                except Exception:
                    log.exception("recalage des paroles de %s abandonné", vid)
            found = item["lyrics"]["found"]
            log.info("%s en %.0f s : %s (paroles %s)", "préparée à l'avance" if prep else "traitée",
                     time.monotonic() - t0, item["title"], "trouvées" if found else "introuvables")
            mark_ready(item, None if found else "sans paroles")
            party.catalog_changed()   # un clip traité de plus : il démarrera sans attente la prochaine fois
        except Exception:
            if prep:
                log.exception("échec du retrait de la voix pour %s (liste de préparation)", vid)
                await party.drop(item, "Le retrait de la voix a échoué.")
            else:
                log.exception("échec du retrait de la voix pour %s, elle sera jouée telle quelle", vid)
                item["mode"] = "asis"
                mark_ready(item, "voix d'origine")
        if prep:
            item["took"] = round(time.monotonic() - t0)
            party.rescan = True           # ses paroles sont à affiner mot à mot, comme celles du reste du cache
            party.recheck = True          # et sa fiche à contrôler à l'oreille, comme celles du reste du cache
            party.save_prep()
            party.wake_downloader.set()   # la suivante de la liste peut venir
        await party.broadcast()
        await party.maybe_start()
        party.wake_refiner.set()


def refinable(vid: str, lyrics: dict | None) -> bool:
    """L'alignement mot à mot a-t-il quelque chose à faire pour cette chanson ? Il lui faut des paroles, pas
    encore affinées, et la voix isolée, donc le clip et sa version karaoké."""
    return bool(lyrics and lyrics.get("found") and "words" not in lyrics
                and (CACHE / f"{vid}.kara.mp4").exists() and (CACHE / f"{vid}.mp4").exists())


def unrefined_cache() -> list[str]:
    """Chansons du cache, traitées lors d'une soirée précédente, dont les paroles ne sont pas encore affinées."""
    out = []
    for lyr in sorted(CACHE.glob("*.lyrics.json")):
        vid = lyr.name[:-len(".lyrics.json")]
        try:
            if refinable(vid, json.loads(lyr.read_text(encoding="utf-8"))):
                out.append(vid)
        except (OSError, ValueError):
            pass
    return out


async def refiner(party: Party) -> None:
    """Affine mot à mot les paroles des chansons prêtes (processing.word_align) : d'abord celles qui attendent
    leur tour, puis celle qui joue, puis celles du cache. Le modèle prend la moitié de la durée du morceau :
    il passe après Demucs, et lui laisse la place dès qu'une chanson attend le retrait de sa voix. Les paroles
    affinées remplacent les autres dans la file ; l'écran qui joue la chanson les reçoit en cours de route."""
    loop = asyncio.get_running_loop()
    if not await loop.run_in_executor(None, processing.word_model_ready):
        log.info("pas d'alignement mot à mot : il manque torchaudio ou %s", processing.WORD_MODEL)
        return
    party.refiner_on = True
    backlog = await loop.run_in_executor(None, unrefined_cache)
    if backlog:
        log.info("alignement mot à mot : %d chanson(s) du cache à affiner quand rien ne presse", len(backlog))

    def prep_wants() -> bool:  # une chanson de la liste de préparation attend Demucs (ou y passe)
        return not party.prep_paused and any(it.get("stage") == "separate" for it in list(party.prep))

    def busy() -> bool:  # une chanson attend Demucs (ou y passe) : appelé aussi depuis le thread du modèle
        # Ordre des travaux lourds : voix des chansons de la soirée, leurs paroles, voix de la liste de
        # préparation, paroles du cache. Une chanson du cache laisse donc aussi la place à la liste.
        return (any(it.get("stage") == "separate" for it in list(party.queue))
                or (party.refining_bg and prep_wants()))

    while True:
        party.refining_bg = False
        if busy():
            await asyncio.sleep(POLL)
            continue
        vid = party.next_to_refine()
        from_cache = vid is None
        if from_cache:
            if prep_wants():
                await asyncio.sleep(POLL)
                continue
            if party.rescan:   # des chansons préparées à l'avance sont entrées dans le cache
                party.rescan = False
                backlog = await loop.run_in_executor(None, unrefined_cache)
            backlog = [v for v in backlog if v not in party.refined]
            vid = backlog[0] if backlog else None
        if vid is None:
            party.wake_refiner.clear()
            await party.wake_refiner.wait()
            continue
        party.refining, party.refining_bg, t0, lyrics = vid, from_cache, time.monotonic(), None
        party.tune_priority()   # paroles d'une chanson de la soirée : priorité normale ; du cache : basse
        try:
            lyrics = await loop.run_in_executor(
                None, processing.word_align, CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4",
                CACHE / f"{vid}.lyrics.json", DEMUCS_THREADS, busy)
        except Exception:
            log.exception("alignement mot à mot de %s abandonné", vid)
        finally:
            party.refining = None
            party.tune_priority()
        if lyrics is None and busy():
            continue  # interrompu pour laisser passer Demucs : on y reviendra
        party.refined.add(vid)
        if lyrics is None:
            continue
        log.info("paroles de %s affinées mot à mot en %.0f s", vid, time.monotonic() - t0)
        for it in [party.now, *party.queue]:
            if it and it["id"] == vid and (it.get("lyrics") or {}).get("found"):
                it["lyrics"] = lyrics
        party.save()
        party.recheck = True      # paroles affinées : leur fiche peut être contrôlée à l'oreille, qu'elle soit
        party.wake_hearer.set()   # d'une chanson de la soirée ou du cache (hearer relit alors le cache)
        if party.now and party.now["id"] == vid:
            await party.to_tvs({"t": "lyrics", "qid": party.now["qid"], "lyrics": lyrics})
            if lyrics.get("rescue"):  # calage douteux rattrapé : les paroles viennent de sauter à l'écran
                await party.to_tvs({"t": "toast", "text": "Paroles recalées sur la voix"})


HEAR_EVERY = 60.0   # secondes entre deux demandes de transcription remises à plus tard (hearer)
CACHE_SCAN = 600.0  # secondes entre deux lectures du cache à la recherche de fiches à contrôler, une fois tout contrôlé


def heard_note(lyrics: dict) -> str:
    """Le mot d'avertissement des écrans pour des paroles transcrites à l'oreille (processing.hear_lyrics)."""
    return "Paroles transcrites à l'oreille : " + (
        "il en manque, et elles peuvent se tromper" if lyrics.get("partial") else "elles peuvent se tromper")


def unheard(item: dict | None) -> bool:
    """Chanson de la soirée, prête, voix retirée, restée sans paroles, et dont la transcription reste à
    demander : le serveur de calcul était pris ou éteint quand elle a été préparée, ou elle l'a été avant qu'il
    sache transcrire (processing.hear_again). Il y faut sa voix isolée, donc le clip et sa version karaoké."""
    if not item or item.get("mode") != "kara" or item.get("status") != "ready":
        return False
    lyrics = item.get("lyrics") or {}
    return (not lyrics.get("found") and not lyrics.get("error") and "heard" not in lyrics
            and (CACHE / f"{item['id']}.kara.mp4").exists() and (CACHE / f"{item['id']}.mp4").exists())


def checkable(vid: str, lyrics: dict | None, refiner_on: bool) -> bool:
    """Ces paroles sont-elles une fiche qui attend le contrôle à l'oreille (processing.ear_verify) ? Il y faut
    la voix isolée, donc le clip et sa version karaoké. L'alignement mot à mot passe d'abord, quand ce poste le
    fait : le contrôle juge les paroles telles qu'elles s'affichent, et les deux n'écrivent pas le même fichier
    en même temps. Des paroles transcrites à l'oreille n'ont pas de fiche à contrôler."""
    return (isinstance(lyrics, dict) and bool(lyrics.get("found")) and bool(lyrics.get("lines"))
            and not lyrics.get("heard") and "ear" not in lyrics and ("words" in lyrics or not refiner_on)
            and (CACHE / f"{vid}.kara.mp4").exists() and (CACHE / f"{vid}.mp4").exists())


def unchecked(item: dict | None, refiner_on: bool) -> bool:
    """Chanson de la soirée, prête, voix retirée, dont la fiche de paroles n'a pas encore été contrôlée à
    l'oreille (checkable)."""
    if not item or item.get("mode") != "kara" or item.get("status") != "ready":
        return False
    return checkable(item["id"], item.get("lyrics"), refiner_on)


def cached_sheet(vid: str, refiner_on: bool) -> dict | None:
    """Les paroles de la chanson `vid` du cache si c'est une fiche qui attend le contrôle à l'oreille, sinon
    None (pas de fiche, déjà contrôlée, pas encore affinée, fichier illisible ou parti)."""
    try:
        lyrics = json.loads((CACHE / f"{vid}.lyrics.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return lyrics if checkable(vid, lyrics, refiner_on) else None


def unchecked_cache(refiner_on: bool, first: tuple[str, ...] = ()) -> list[str]:
    """Les chansons du cache dont la fiche de paroles attend le contrôle à l'oreille : celles de `first`
    d'abord, dans son ordre (la liste de préparation : c'est elle qu'on chantera bientôt), puis les autres."""
    rank = {vid: k for k, vid in enumerate(first)}
    out = [lyr.name[:-len(".lyrics.json")] for lyr in sorted(CACHE.glob("*.lyrics.json"))]
    out = [vid for vid in out if VIDEO_ID.match(vid) and cached_sheet(vid, refiner_on) is not None]
    return sorted(out, key=lambda vid: rank.get(vid, len(rank)))   # tri stable : les autres gardent leur ordre


def ear_note(lyrics: dict) -> str | None:
    """Le mot des écrans quand le contrôle à l'oreille vient de changer les paroles de la chanson en cours."""
    ear = lyrics.get("ear") or {}
    if lyrics.get("heard"):
        return "La fiche de paroles n'était pas celle de cette chanson. " + heard_note(lyrics)
    if ear.get("moved") and ear.get("added"):
        return "Paroles recalées et complétées à l'oreille"
    if ear.get("moved"):
        return "Paroles recalées à l'oreille"
    if ear.get("added"):
        return "Paroles complétées à l'oreille : ces passages peuvent se tromper"
    return None


async def hearer(party: Party) -> None:
    """Ce que le serveur de calcul entend dans la voix des chansons de la soirée, hors de leur préparation.

    Paroles à l'oreille remises à plus tard : une chanson sans fiche de paroles reçoit celles que le serveur
    entend dans sa voix (processing.hear_lyrics) ; s'il était pris ou éteint à ce moment-là, elle est prête
    sans paroles, et la demande est refaite ici, une fois par minute, tant que la chanson attend son tour ou
    qu'elle joue. De même pour une chanson du cache traitée avant que le serveur sache transcrire : la demande
    part dès qu'elle entre dans la file (`wake_hearer`). Les paroles arrivées remplacent « sans paroles » dans
    la file ; l'écran qui joue la chanson les reçoit en cours de route, puis l'alignement mot à mot passe
    derrière.

    Contrôle à l'oreille des fiches de paroles (processing.ear_verify), ensuite : une chanson qui a une fiche
    est transcrite de la même façon, une fois ses paroles affinées, et la fiche comparée à ce qui est chanté.
    Confirmée, rien ne change à l'écran ; un passage entendu ailleurs est déplacé, un passage chanté hors
    fiche ajouté, une fiche qui n'est pas celle de la chanson remplacée par la transcription : l'écran qui
    joue la chanson reçoit les nouvelles paroles et un mot qui le dit.

    Tant que le serveur est pris, une seule question par minute (sa santé), et rien d'envoyé ; aucune requête
    sans chanson à écouter, sans serveur déclaré, ou transcription coupée dans calcul.txt. Le retrait de la
    voix passe avant : rien n'est demandé pendant qu'une chanson de la soirée l'attend. Une chanson qui y
    arrive pendant la transcription d'une chanson sans paroles (quinze à vingt secondes) attend son tour
    derrière elle chez le serveur, ou se fait sur ce poste si l'attente annoncée dépasse son délai. Un contrôle
    de fiche, lui, peut attendre : il ne part pas tant qu'une chanson de la soirée se télécharge, et celui qui
    est en cours est abandonné dès qu'une chanson arrive (`song_coming` ; le serveur rend sa carte dans la
    seconde qui suit l'annulation, d'après la session qui le tient).
    Trois demandes restées sans réponse pour une chanson (serveur en retard, réponse fausse) : on ne lui en
    redemande plus de la soirée.

    Les fiches du cache, enfin (demandé le 2026-12-22 : « contrôle le cache ») : une chanson prête qui n'est pas
    dans la file — traitée lors d'une soirée passée, ou préparée à l'avance — est contrôlée de la même façon
    quand rien ne presse, pour qu'elle le soit déjà le jour où on la chante : contrôlée seulement une fois dans
    la file, elle l'était parfois pendant qu'elle jouait, et ses paroles sautaient à l'écran. Une à la fois, les
    chansons de la liste de préparation d'abord ; les chansons de la soirée passent toujours avant (tant que
    l'une d'elles attend une transcription, un contrôle, l'alignement mot à mot de ses paroles, se télécharge
    ou attend le retrait de sa voix, rien ne part pour le cache), et la liste de préparation aussi tant qu'elle
    a une chanson en route (Party.prep_coming). La question est posée deux fois, avant de lire le cache et
    d'interroger le serveur, puis juste avant d'envoyer : une chanson a pu arriver entre les deux. Un contrôle du
    cache en cours est abandonné dès qu'une chanson arrive, de la soirée ou de la liste. Une chanson qui entre
    dans la file pendant son contrôle reçoit ses paroles contrôlées comme les autres. Le cache est relu quand il
    a reçu des fiches (`recheck`), sinon toutes les CACHE_SCAN secondes une fois tout contrôlé."""
    loop = asyncio.get_running_loop()
    fails: dict[str, int] = {}   # demandes qui ont planté ou sont restées sans réponse, par chanson : trois, pas plus
    backlog: list[str] = []      # chansons du cache dont la fiche attend le contrôle (unchecked_cache)
    scan_at, done = 0.0, 0       # horloge monotone de la prochaine lecture du cache ; fiches du cache contrôlées

    def voice_wanted() -> bool:  # une chanson de la soirée attend le retrait de sa voix (ou y passe)
        return any(it.get("stage") == "separate" for it in list(party.queue))

    def song_coming() -> bool:
        """Une chanson de la soirée se télécharge, attend le retrait de sa voix ou y passe : le serveur de calcul
        doit être libre quand elle y arrive. Un contrôle de fiche peut attendre : il ne part pas, et celui qui
        est en cours est abandonné dans la demi-seconde (il sera redemandé, sans que cela compte contre lui)."""
        return any(it.get("stage") in ("download", "separate") for it in list(party.queue))

    def anyone_coming() -> bool:
        """De même pour un contrôle du cache, qui laisse aussi la place à la liste de préparation."""
        return song_coming() or party.prep_coming()

    def evening_first() -> bool:
        """Rien ne part pour le cache : une chanson arrive, ou une chanson de la soirée attend l'alignement mot à
        mot de ses paroles et sera à contrôler aussitôt après. Le serveur est pour elle."""
        return anyone_coming() or (party.refiner_on and party.next_to_refine() is not None)

    def missed(vid: str, before: int) -> None:
        """Rien n'est revenu pour cette chanson : c'est compté si la demande est partie pour rien (délai
        dépassé, réponse fausse), pas si elle n'est pas partie (serveur repris entre-temps)."""
        if processing.hear_missed() != before:
            fails[vid] = fails.get(vid, 0) + 1
            if fails[vid] >= 3:
                log.info("écoute de %s : trois demandes restées sans réponse, on ne redemande plus", vid)

    async def checked(vid: str, lyrics: dict, rev) -> None:
        """La fiche de `vid` vient d'être contrôlée (`rev` : la version de ses paroles d'avant) : les chansons de
        la soirée qui la portent reçoivent ses paroles, et l'écran qui la joue aussi si elles ont changé."""
        for it in [party.now, *party.queue]:
            if it and it["id"] == vid:
                it["lyrics"] = lyrics
        party.save()
        if lyrics.get("heard"):
            # La fiche a été remplacée par la transcription : à affiner mot à mot, même si la fiche l'avait
            # déjà été depuis le lancement, et où que soit la chanson (file, ou cache : `rescan`).
            party.refined.discard(vid)
            party.rescan = True
            party.wake_refiner.set()
        if lyrics.get("rev") != rev and party.now and party.now["id"] == vid:
            await party.to_tvs({"t": "lyrics", "qid": party.now["qid"], "lyrics": lyrics})
            note = ear_note(lyrics)
            if note:
                await party.to_tvs({"t": "toast", "text": note})

    async def from_cache() -> None:
        """Contrôle une fiche du cache, hors soirée, si rien ne presse ; puis se réveille pour la suivante."""
        nonlocal backlog, scan_at, done
        if evening_first() or not await loop.run_in_executor(None, processing.can_check):
            return
        if party.recheck or (not backlog and time.monotonic() >= scan_at):
            party.recheck = False
            had = len(backlog)
            first = tuple(it["id"] for it in list(party.prep))
            found = await loop.run_in_executor(None, unchecked_cache, party.refiner_on, first)
            backlog = [vid for vid in found if fails.get(vid, 0) < 3]
            scan_at = time.monotonic() + CACHE_SCAN
            if len(backlog) > had:
                log.info("contrôle à l'oreille : %d fiche(s) du cache à contrôler quand rien ne presse", len(backlog))
        evening = {it["id"] for it in [party.now, *party.queue] if it}
        vid = sheet = None
        for cand in list(backlog):
            if cand in evening or party.refining == cand:
                continue   # la soirée s'en charge, ou l'alignement mot à mot y est : plus tard
            sheet = await loop.run_in_executor(None, cached_sheet, cand, party.refiner_on)
            if sheet is not None:
                vid = cand
                break
            backlog.remove(cand)   # réglée entre-temps : contrôlée pour une soirée, fichier parti
        party.to_check = len(backlog)
        if vid is None or not await loop.run_in_executor(None, processing.hear_ready):
            return   # serveur pris ou éteint : la question est reposée à la minute suivante, rien d'envoyé
        if evening_first() or party.refining == vid or any(it and it["id"] == vid for it in [party.now, *party.queue]):
            # Ce qui précède a pris du temps (lecture du cache, question au serveur) : une chanson est arrivée
            # entre-temps, ou celle-ci est entrée dans la file. Vu au banc le 2026-12-22 : sans cette seconde
            # question, la demande partait quand même, pour être annulée dans la demi-seconde.
            return
        before, party.checking = processing.hear_missed(), vid
        try:
            lyrics = await loop.run_in_executor(
                None, processing.ear_verify, {}, CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4",
                CACHE / f"{vid}.lyrics.json", anyone_coming)
        except Exception:
            fails[vid] = fails.get(vid, 0) + 1
            log.exception("contrôle à l'oreille de %s (cache) abandonné (essai %d sur 3)", vid, fails[vid])
            lyrics = None
        else:
            if lyrics is None:
                missed(vid, before)   # serveur repris entre-temps, en retard, ou chanson arrivée : on redemandera
        finally:
            party.checking = None
        backlog.remove(vid)
        if lyrics is None:
            if fails.get(vid, 0) < 3:
                backlog.append(vid)   # celle qui a manqué passe après les autres ; la suite au tour suivant
            party.to_check = len(backlog)
            return
        done += 1
        party.to_check = len(backlog)
        await checked(vid, lyrics, sheet.get("rev"))
        if backlog:
            party.wake_hearer.set()   # la suivante sans attendre la minute : le serveur vient de répondre
        else:
            log.info("contrôle à l'oreille : plus de fiche à contrôler dans le cache (%d contrôlée(s) depuis le "
                     "lancement)", done)

    while True:
        try:
            await asyncio.wait_for(party.wake_hearer.wait(), HEAR_EVERY)
        except asyncio.TimeoutError:
            pass
        party.wake_hearer.clear()
        try:
            # la chanson en cours d'abord, puis la file dans l'ordre ; celles qui ont déjà manqué passent après
            songs = sorted((it for it in [party.now, *party.queue] if it and fails.get(it["id"], 0) < 3),
                           key=lambda it: fails.get(it["id"], 0))
            todo = [it for it in songs if unheard(it)]
            checks = [it for it in songs if unchecked(it, party.refiner_on)]
            if not (todo or checks):
                await from_cache()   # rien à demander pour la soirée : le cache
                continue
            if checks and (song_coming() or not await loop.run_in_executor(None, processing.can_check)):
                checks = []
            if not (todo or checks) or voice_wanted() or not await loop.run_in_executor(None, processing.hear_ready):
                continue
            asked: set[str] = set()

            for item in todo:
                vid = item["id"]
                if vid in asked or voice_wanted():
                    continue
                asked.add(vid)
                before = processing.hear_missed()
                try:
                    lyrics = await loop.run_in_executor(
                        None, processing.hear_again, {**(item.get("info") or {}), "title": item["title"]},
                        CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4", CACHE / f"{vid}.lyrics.json")
                except Exception:
                    fails[vid] = fails.get(vid, 0) + 1
                    log.exception("paroles à l'oreille de %s : demande abandonnée (essai %d sur 3)", vid, fails[vid])
                    continue
                if lyrics is None:
                    missed(vid, before)   # serveur repris entre-temps, ou en retard : on redemandera
                    continue
                found = bool(lyrics.get("found"))
                for it in [party.now, *party.queue]:
                    if it and it["id"] == vid:
                        it["lyrics"] = lyrics   # sans paroles et `heard` faux : écouté, rien à en tirer, on n'y revient pas
                        if found and it.get("step") == "sans paroles":
                            it["step"] = None
                if not found:
                    continue
                log.info("paroles de %s transcrites après coup : %d lignes", item["title"], len(lyrics["lines"]))
                party.save()
                party.catalog_changed()   # la liste des chansons prêtes dit lesquelles ont des paroles
                if party.now and party.now["id"] == vid:
                    await party.to_tvs({"t": "lyrics", "qid": party.now["qid"], "lyrics": lyrics})
                    if lyrics.get("heard"):
                        await party.to_tvs({"t": "toast", "text": heard_note(lyrics)})
                await party.broadcast()
                party.wake_refiner.set()
            for item in checks:
                vid = item["id"]
                if vid in asked or not unchecked(item, party.refiner_on):   # réglé pour un autre passage de la chanson
                    continue
                if song_coming() or party.refining == vid:
                    break
                asked.add(vid)
                rev, before = (item.get("lyrics") or {}).get("rev"), processing.hear_missed()
                party.checking = vid
                try:
                    lyrics = await loop.run_in_executor(
                        None, processing.ear_verify, {**(item.get("info") or {}), "title": item["title"]},
                        CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4", CACHE / f"{vid}.lyrics.json", song_coming)
                except Exception:
                    fails[vid] = fails.get(vid, 0) + 1
                    log.exception("contrôle à l'oreille de %s abandonné (essai %d sur 3)", vid, fails[vid])
                    continue
                finally:
                    party.checking = None
                if lyrics is None:
                    missed(vid, before)
                    break   # serveur repris entre-temps, ou en retard : le reste attendra le tour suivant
                await checked(vid, lyrics, rev)
            if not any(unheard(it) or unchecked(it, party.refiner_on) for it in [party.now, *party.queue]):
                party.wake_hearer.set()   # la soirée n'attend plus rien : au tour du cache, sans attendre la minute
        except Exception:  # ne doit jamais arrêter la soirée
            log.exception("écoute des chansons de la soirée : tour abandonné")


async def youtube_watch() -> None:
    """Pendant un blocage de YouTube, revérifie s'il laisse de nouveau télécharger : toutes les 5 min, ou dans
    la minute qui suit une nouvelle session dans Firefox. Sans blocage, ne fait aucune requête."""
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(60)
        try:
            if await loop.run_in_executor(None, sources.probe_due):
                await loop.run_in_executor(None, sources.probe_youtube)
        except Exception as e:  # ne doit jamais arrêter la soirée
            log.warning("surveillance de YouTube : %s", e)


async def relay_client(party: Party, token: str) -> None:
    url = party.relay_url
    backoff = 1
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                async with session.ws_connect(url, headers={"Authorization": f"Bearer {token}"}, heartbeat=25) as ws:
                    party.relay_ws = ws
                    backoff = 1
                    log.info("relais connecté : les téléphones peuvent rejoindre %s", party.join_url)
                    # Où trouver ce PC sur le réseau de la maison, pour l'appli d'une TV (relay.py, /tv/pc) :
                    # l'adresse de la carte réseau qui vient de joindre le relais.
                    here = ws.get_extra_info("sockname")
                    if here:
                        await ws.send_json({"lan": here[0]})
                    party.tunnel = tunnel.Tunnel(session, ws, url.partition("/ws/host")[0] + "/ws/pipe", token, party.tv_base)
                    await ws.send_json({"tvs": party.links.hashes()})
                    await party.state_to_tvs()
                    async for msg in ws:
                        if msg.type == WSMsgType.TEXT:
                            try:
                                data = json.loads(msg.data)
                            except ValueError:
                                continue
                            try:
                                await party.on_relay(data)
                            except Exception:
                                log.exception("message du relais mal traité : %s", msg.data[:200])
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                log.warning("relais injoignable (%s), nouvel essai dans %d s", e, backoff)
            finally:
                if party.relay_ws is not None:
                    party.relay_ws = party.tunnel = None
                    party.pairing.clear()
                    party.relay_lost()
                    await party.state_to_tvs()
            await asyncio.sleep(backoff)
            backoff = min(30, backoff * 2)


# ---------- serveur local (écran TV) ----------
async def ws_tv(request: web.Request) -> web.WebSocketResponse:
    party: Party = request.app["party"]
    # heartbeat : un écran disparu sans prévenir (TV éteinte, wifi perdu) est débranché en 30 s au plus, et
    # ne garde donc pas la main. Le relais du port 80 recopie les octets : c'est la TV elle-même qui répond.
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    t0 = time.monotonic()
    try:
        # embed=1 : écran Chrome (tv.html), qui sait jouer une vidéo YouTube en direct ; sans cela, l'appli de
        # la TV. fresh=1 : page Chrome ouverte à l'instant, et non reconnectée. Voir Party.pick_screen.
        # ctl=1 : l'écran applique les réglages demandés par les téléphones (message `ctl`).
        await party.screen_joined(ws, request.query.get("embed") == "1", request.query.get("fresh") == "1",
                                  request.query.get("ctl") == "1")
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
            except ValueError:
                continue
            if not isinstance(m, dict) or ws is not party.screen:
                continue  # écran en veille : seul celui qui a la main fait avancer la file
            if m.get("t") in ("ended", "error", "skip"):
                now = party.now
                if m.get("t") == "error" and now is not None and now["qid"] == m.get("qid"):
                    why = text(m.get("why"), 80)
                    log.warning("l'écran n'a pas pu lire %s (%s) : %s", now["id"], now["mode"], why)
                    if now["mode"] != "embed":
                        tail = "."
                    elif sources.direct_failed(now["id"], why):
                        tail = (" : YouTube refuse aussi la lecture directe pour l'instant. Prends un résultat "
                                "marqué « Rutube » ou « ✓ disponible ».")
                    else:
                        tail = (" : YouTube a refusé la lecture directe. Essaie une autre version, ou un résultat "
                                "marqué « Rutube ».")
                    await party.to_singer(now, {"t": "notice", "level": "error", "text":
                                                f"« {now['title']} » n'a pas pu être lue sur l'écran" + tail})
                elif (m.get("t") == "ended" and now is not None and now["qid"] == m.get("qid")
                      and now["mode"] == "embed"):
                    sources.direct_played()  # allée au bout : le lecteur intégré fonctionne
                await party.advance(m.get("qid"))
    finally:
        # Comment la liaison s'est fermée, pour le journal : 1000 ou 1001, la page a été fermée ou rechargée ;
        # 1006, coupure sans prévenir (appli de la TV quittée, wifi, ou pas de réponse au battement de 20 s).
        log.info("liaison de l'écran fermée après %.0f s (code %s%s)", time.monotonic() - t0, ws.close_code,
                 f", {ws.exception()!r}" if ws.exception() else "")
        party.screen_left(ws)
    return ws


async def media(request: web.Request) -> web.StreamResponse:
    name = request.match_info["name"]
    if not MEDIA_NAME.match(name) or not (CACHE / name).exists():
        raise web.HTTPNotFound()
    return web.FileResponse(CACHE / name, headers={"Content-Type": MEDIA_TYPES[Path(name).suffix]})


async def qr_svg(request: web.Request) -> web.Response:
    buf = io.BytesIO()
    segno.make(request.app["party"].join_url, error="m").save(buf, kind="svg", scale=10, border=2,
                                                            dark="#14101f", light="#ffffff")
    return web.Response(body=buf.getvalue(), content_type="image/svg+xml")


async def tv_page(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "tv.html", headers={"Cache-Control": "no-cache"})


async def healthz(request: web.Request) -> web.Response:
    party: Party = request.app["party"]
    # screens : combien d'écrans sont branchés ; screen : lequel a la main, « tv » (appli de la TV), « pc »
    # (Chrome) ou null (aucun, ou on attend le retour de l'appli de la TV) ; direct : sait-il faire la lecture
    # directe ;
    # youtube_blocked : YouTube a-t-il refusé un téléchargement il y a moins de 20 min ;
    # direct_down : le lecteur intégré vient-il de refuser des vidéos (lecture directe mise de côté 10 min) ;
    # llm : le tri des résultats par Gemini est-il en service (clé visible de l'appli, fichier d'arrêt absent) ;
    # refining : chanson dont les paroles sont en cours d'alignement mot à mot ; refined : combien l'ont été
    # (ou ont été tentées) depuis le lancement ; checking : chanson dont la fiche de paroles est en cours de
    # contrôle à l'oreille ; to_check : combien de fiches du cache, hors soirée, attendent ce contrôle (à la
    # dernière lecture du cache) ; amp : l'ampli est-il relié ; listening : les écrans sont-ils
    # en mode écoute (paroles du morceau que l'ampli joue) ; remote : le retrait de la voix est-il confié au
    # serveur de calcul (déclaré dans voxtral.txt, et pas laissé de côté après un échec).
    return web.json_response({"ok": True, "room": party.room, "relay": party.relay_ws is not None,
                              "screens": len(party.tvs), "screen": party.screen_kind(), "direct": party.can_embed(),
                              "youtube_blocked": sources.youtube_blocked(),
                              "direct_down": not sources.direct_available(), "llm": sources.llm_enabled(),
                              "playing": party.now is not None, "queue": len(party.queue),
                              "refining": party.refining, "refined": len(party.refined),
                              "checking": party.checking, "to_check": party.to_check,
                              "amp": bool(party.amp is not None and party.amp.connected),
                              "listening": party.listen_state() is not None,
                              "remote": processing.remote_ready(),
                              # ready : chansons du cache prêtes sans attente (celles que les téléphones peuvent
                              # parcourir) ; phones : téléphones branchés qui ont dit leur prénom ; prep : chansons
                              # de la liste de préparation qui restent à préparer
                              "ready": party.ready_n, "phones": sum(1 for p in party.people.values() if p),
                              "prep": sum(1 for it in party.prep if it["status"] == "preparing")})


# ---------- page de préparation ----------
# http://127.0.0.1:8765/preparer : la liste de préparation (Party.prep_next) se remplit depuis ce poste. L'appli
# n'écoute que sur 127.0.0.1, et le relais de l'appli de la TV ne transmet pas ces adresses ; restent les pages
# web ouvertes dans un navigateur de ce poste, qui peuvent viser 127.0.0.1 : `local_only` les écarte.
def local_only(request: web.Request, write: bool = False) -> None:
    """Refuse ce qui ne vient pas de la page elle-même : nom d'hôte autre que ce poste (une page d'ailleurs qui
    se ferait passer pour lui par le DNS), origine étrangère et, pour une demande qui change quelque chose,
    origine absente ou corps qui n'est pas du JSON (ce qu'un formulaire d'une autre page ne sait pas envoyer)."""
    host = request.headers.get("Host", "")
    if host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
        raise web.HTTPForbidden(text="page réservée à ce poste")
    origin, mine = request.headers.get("Origin"), f"http://{host}"
    if origin not in ((mine,) if write else (mine, None)) or (write and request.content_type != "application/json"):
        raise web.HTTPForbidden(text="demande refusée")


async def prep_body(request: web.Request) -> dict:
    local_only(request, write=True)
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="JSON attendu")
    return data


def prep_names(line: str) -> tuple[str, str]:
    """« artiste - titre » → (artiste, titre) ; ("", "") quand la ligne n'a pas cette forme."""
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", line, maxsplit=1)]
    return (parts[0][:80], parts[1][:120]) if len(parts) == 2 and all(parts) else ("", "")


async def prep_page(request: web.Request) -> web.FileResponse:
    local_only(request)
    return web.FileResponse(STATIC / "preparer.html", headers={"Cache-Control": "no-cache"})


async def prep_status(request: web.Request) -> web.Response:
    local_only(request)
    return web.json_response(request.app["party"].prep_state())


async def prep_search(request: web.Request) -> web.Response:
    """Les vidéos trouvées pour une ligne de la liste, comme pour une recherche de téléphone (même tri), les
    six premières : la page propose la première dont le titre porte celui de la chanson, à défaut la première.
    Une ligne qui porte le lien d'une vidéo donne cette vidéo-là, seule (sources.link_target) ; écrite « artiste -
    titre <lien> », elle garde ces noms, qui serviront à chercher les paroles.
    `ready` : déjà prête dans le cache ; `listed` : déjà dans la liste ; `match` : son titre porte celui de la
    ligne ; `wait` : YouTube bloque pour l'instant, elle attendra dans la liste."""
    party: Party = request.app["party"]
    data = await prep_body(request)
    q = text(data.get("q"), SEARCH_MAX)
    if not q:
        raise web.HTTPBadRequest(text="ligne vide")
    loop, link = asyncio.get_running_loop(), sources.link_target(q)
    # « artiste - titre <lien> » : la vidéo du lien, et les noms pour chercher ses paroles ; jamais un bout d'adresse
    artist, track = prep_names(sources.link_rest(q) if link else q)
    try:
        if link is not None:   # une ligne qui est un lien : cette vidéo-là (comme Party.search)
            found = [await loop.run_in_executor(None, sources.link_item, *link, False)]
        else:
            async with party.search_lock:   # une recherche de vidéos à la fois, téléphones compris
                found = await loop.run_in_executor(None, sources.search_all, q[:100], False)
    except sources.LinkRefused as e:
        return web.json_response({"q": q, "items": [], "error": str(e)})
    except Exception as e:  # ni YouTube ni Rutube n'ont répondu, ou le site du lien
        log.warning("recherche « %s » (liste de préparation) : %s", q[:100], e)
        return web.json_response({"q": q, "items": [], "error": "La recherche a échoué."})
    listed, items = {it["id"] for it in party.prep if it["status"] != "error"}, []
    for it in found:
        dur = it.get("duration")
        if isinstance(dur, (int, float)) and dur > MAX_DURATION:
            if link is not None:   # la seule vidéo de la ligne : dire pourquoi elle n'est pas proposée
                return web.json_response({"q": q, "items": [], "error": "Trop longue (12 min maximum)."})
            continue
        title = text(it.get("title"), 150) or it["id"]
        mode = "asis" if processing.looks_karaoke(title) else "kara"
        items.append({"id": it["id"], "title": title, "duration": dur if isinstance(dur, (int, float)) else None,
                      "src": it.get("src"), "channel": text(it.get("channel"), 60), "mode": mode,
                      "ready": song_ready(it["id"], mode), "listed": it["id"] in listed,
                      "match": bool(track and processing.title_match(track, title)),
                      "wait": bool(it.get("blocked"))})
        if len(items) == 6:
            break
    return web.json_response({"q": q, "items": items, "artist": artist, "track": track})


async def prep_deezer(request: web.Request) -> web.Response:
    """Les chansons d'une playlist ou d'un album publics de Deezer, pour remplir la liste (deezer.playlist)."""
    data = await prep_body(request)
    try:
        got = await asyncio.get_running_loop().run_in_executor(None, deezer.playlist, text(data.get("url"), 300))
    except ValueError as e:
        return web.json_response({"error": str(e)})
    return web.json_response(got)


async def prep_change(request: web.Request) -> web.Response:
    """Ce que la page change dans la liste de préparation : `do` = add (songs), remove (pid), retry (pid : une
    chanson en échec repart), clear (retire les chansons prêtes) ou pause (on). Rend la liste, et `note`."""
    party: Party = request.app["party"]
    data = await prep_body(request)
    do, note = data.get("do"), ""
    it = next((it for it in party.prep if it["pid"] == data.get("pid")), None)
    if do == "add":
        note = party.prep_add(data.get("songs"))
    elif do == "remove" and it is not None:
        party.prep.remove(it)   # si elle est en cours, son étape va au bout : le fichier reste dans le cache
    elif do == "retry" and it is not None and it["status"] == "error":
        it.update(status="preparing", stage="download", step="en attente")
        it.pop("separating", None)
        it.pop("retry_at", None)
    elif do == "clear":
        party.prep = [it for it in party.prep if it["status"] != "ready"]
    elif do == "pause":
        party.prep_paused = data.get("on") is True
        log.info("liste de préparation %s", "suspendue" if party.prep_paused else "reprise")
    elif do not in ("remove", "retry"):
        raise web.HTTPBadRequest(text="action inconnue")
    party.save_prep()
    party.wake_downloader.set()
    party.wake_separator.set()
    return web.json_response({**party.prep_state(), "note": note})


def pick_room(forced: str | None) -> str:
    """Garde le même code 12 h, pour qu'un redémarrage de l'appli ne casse pas les téléphones."""
    f = CACHE / "room.txt"
    if forced:
        room = forced.upper()
    elif f.exists() and time.time() - f.stat().st_mtime < 12 * 3600:
        room = f.read_text().strip()
    else:
        room = "".join(random.choice(ROOM_LETTERS) for _ in range(4))
    if not re.match(r"^[A-Z]{4}$", room):
        raise SystemExit("code de salle : 4 lettres")
    if not forced:  # un code imposé (essais, soirée à thème) ne remplace pas le code gardé
        f.write_text(room)
    return room


def main() -> None:
    ap = argparse.ArgumentParser(description="Appli karaoké du PC de la TV")
    ap.add_argument("--room", help="code de salle (4 lettres) ; par défaut, aléatoire et gardé 12 h")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--relay", default=RELAY, help="relais des téléphones ; pour les essais, un relais de ce "
                                                   "poste (127.0.0.1:port), joint sans chiffrement")
    ap.add_argument("--token-file", type=Path, default=TOKEN_FILE, help="fichier du secret partagé avec le relais")
    ap.add_argument("--amp", default="auto", help="ampli HEOS : auto (le chercher sur le réseau), non, ou "
                                                  "hôte[:port] pour les essais")
    ap.add_argument("--journal", default=str(LOG_DIR), help="dossier du journal (un fichier par jour) ; « non » "
                                                            "pour n'écrire que dans la fenêtre")
    args = ap.parse_args()
    setup_logging(None if args.journal == "non" else Path(args.journal))
    log.info("démarrage : processus %d, port %d, Python %s, code du %s", os.getpid(), args.port,
             sys.version.split()[0], time.strftime("%Y-%m-%d %H:%M", time.localtime(max(
                 p.stat().st_mtime for p in (*APP_DIR.glob("*.py"), STATIC / "tv.html") if p.exists()))))

    CACHE.mkdir(exist_ok=True)
    token = args.token_file.read_text().strip()
    set_priority("basse")   # « inférieure à la normale » ; remontée le temps de préparer une chanson (tune_priority)
    party = Party(pick_room(args.room), args.relay)
    party.restore()
    party.restore_prep()

    app = web.Application()
    app["party"] = party
    async def home(request):
        raise web.HTTPFound("/tv")

    app.router.add_get("/", home)
    app.router.add_get("/tv", tv_page)
    app.router.add_get("/ws/tv", ws_tv)
    app.router.add_get("/qr.svg", qr_svg)
    app.router.add_get("/media/{name}", media)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/preparer", prep_page)
    app.router.add_get("/preparer/etat", prep_status)
    app.router.add_post("/preparer/chercher", prep_search)
    app.router.add_post("/preparer/deezer", prep_deezer)
    app.router.add_post("/preparer/liste", prep_change)

    async def background(app):
        party.repick()   # file reprise alors que l'appli de la TV avait la main : arme la fin de son attente
        tasks = [asyncio.create_task(relay_client(party, token)), asyncio.create_task(downloader(party)),
                 asyncio.create_task(separator(party)), asyncio.create_task(refiner(party)),
                 asyncio.create_task(hearer(party)),
                 asyncio.create_task(youtube_watch()), asyncio.create_task(level_restored(party)),
                 asyncio.create_task(leveller(party)), asyncio.create_task(party.refresh_catalog())]
        if args.amp != "non" and not AMP_OFF_FILE.exists():
            host, _, port = ("", "", "") if args.amp == "auto" else args.amp.partition(":")
            party.amp = heos.Amp(None if host else AMP_MEMO, party.on_amp_change, max_level=amp_max(), step=AMP_STEP,
                                 host=host or None, port=int(port or heos.PORT))
            tasks.append(asyncio.create_task(party.amp.run()))
        yield
        for t in tasks:
            t.cancel()

    app.cleanup_ctx.append(background)
    log.info("salle %s — écran TV : http://127.0.0.1:%d/tv — téléphones : %s", party.room, args.port, party.join_url)
    web.run_app(app, host="127.0.0.1", port=args.port, access_log=None, print=None)


if __name__ == "__main__":
    main()
