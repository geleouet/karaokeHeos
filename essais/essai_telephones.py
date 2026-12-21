"""Ce que les téléphones demandent à l'appli : chansons déjà prêtes, « pour qui ? », réglages de la chanson en cours, « aucun écran ouvert ».

Et, avec eux, le journal dans un fichier et la priorité que l'appli se donne. Vraie `Party` (salle d'essai),
vrai `ws_tv` pour les écrans, faux relais (les messages vers les téléphones sont gardés en mémoire) et cache
d'essai fabriqué sur place.
"""
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c  # noqa: E402

CLASSE = "rapide"

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

K = c.appli("karaoke")
GRACE = 1.2
check = c.verifier


class Relay:
    """Faux relais : garde ce que l'appli envoie aux téléphones."""
    closed = False

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []

    async def send_str(self, payload: str) -> None:
        data = json.loads(payload)
        self.sent.append((data["to"], data["msg"]))

    def to(self, cid: str, kind: str | None = None) -> list[dict]:
        return [m for to, m in self.sent if to in (cid, "*") and (kind is None or m.get("t") == kind)]

    def last(self, cid: str, kind: str) -> dict:
        return self.to(cid, kind)[-1]

    def clear(self) -> None:
        self.sent.clear()


class Screen:
    """Faux écran, branché sur le vrai ws_tv."""

    def __init__(self):
        self.got, self.ws, self.task = [], None, None

    async def open(self, session, port: int, query: str = "") -> "Screen":
        self.ws = await session.ws_connect(f"http://127.0.0.1:{port}/ws/tv{query}")
        self.task = asyncio.create_task(self._read())
        await asyncio.sleep(0.15)
        return self

    async def _read(self):
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                self.got.append(json.loads(msg.data))

    async def close(self):
        await self.ws.close()
        await asyncio.sleep(0.15)

    def kind(self, t: str) -> list[dict]:
        return [m for m in self.got if m.get("t") == t]


async def serve(party) -> tuple[web.AppRunner, int]:
    app = web.Application()
    app["party"] = party
    app.router.add_get("/ws/tv", K.ws_tv)
    app.router.add_get("/healthz", K.healthz)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, site._server.sockets[0].getsockname()[1]


def fake_cache(cache: Path) -> None:
    """Six vidéos d'essai : deux clips traités, une vidéo karaoké, un clip resté avec sa voix, une vidéo sans
    fiche et une fiche sans vidéo (ces deux-là ne doivent pas apparaître)."""
    def song(vid, title, dur, kara=False, lyrics=None, video=True, age=0):
        if video:
            (cache / f"{vid}.mp4").write_bytes(b"x")
        if title is not None:
            meta = cache / f"{vid}.info.json"
            meta.write_text(json.dumps({"title": title, "duration": dur}, ensure_ascii=False), encoding="utf-8")
            os.utime(meta, (time.time() - age, time.time() - age))
        if kara:
            (cache / f"{vid}.kara.mp4").write_bytes(b"x")
        if lyrics is not None:
            (cache / f"{vid}.lyrics.json").write_text(json.dumps({"found": lyrics, "lines": []}), encoding="utf-8")

    song("abcdefghi01", "Zoé - La dernière valse", 181, kara=True, lyrics=True, age=300)
    song("abcdefghi02", "Élan - Chanson d'essai", 200.5, kara=True, lyrics=False, age=200)
    song("abcdefghi03", "Orchestre d'essai - Mélodie (караоке)", 150, age=100)
    song("abcdefghi04", "Brume - Clip gardé avec sa voix", 240, age=50)
    song("abcdefghi05", None, 0)                              # vidéo sans fiche : pas de titre à montrer
    song("abcdefghi06", "Fiche sans vidéo", 100, video=False)


async def phones(session) -> None:
    K.SCREEN_GRACE = GRACE
    fake_cache(K.CACHE)
    party = K.Party(c.SALLE, c.RELAIS)
    relay = party.relay_ws = Relay()
    runner, port = await serve(party)

    async def say(cid: str, **m) -> None:
        await party.on_relay({"from": cid, "msg": m})
        await asyncio.sleep(0.12)

    c.titre("1. Chansons déjà prêtes")
    await party.refresh_catalog()
    await party.on_relay({"event": "join", "cid": "a"})
    await say("a", t="hello", name="Ana", uid="u-a")
    st = relay.last("a", "state")
    check(st.get("ready") == 4, "l'état des téléphones annonce 4 chansons prêtes", str(st.get("ready")))
    check(st.get("screen") is None and st.get("ctl") is False, "sans écran : screen nul, pas de réglages",
          f"{st.get('screen')} {st.get('ctl')}")
    await say("a", t="catalog")
    cat = relay.last("a", "catalog")["items"]
    check([it["id"][-2:] for it in cat] == ["04", "02", "03", "01"], "liste par ordre alphabétique, accents ignorés",
          str([it["title"] for it in cat]))
    kinds = {it["id"][-2:]: it["kind"] for it in cat}
    check(kinds == {"01": "kara", "02": "kara", "03": "asis", "04": "voice"}, "genre de chaque chanson", str(kinds))
    check([it["lyrics"] for it in cat if it["kind"] == "kara"] == [False, True], "paroles trouvées ou non")
    check(all(it["queued"] is False for it in cat), "aucune n'est dans la file")
    check(sorted(cat, key=lambda it: -it["at"])[0]["id"].endswith("04"), "date d'ajout : la plus récente d'abord")

    c.titre("2. « Pour qui ? »")
    relay.clear()
    await say("a", t="add", id="abcdefghi01", title="Zoé - La dernière valse", duration=181, **{"for": "  Léa  "})
    it = party.queue[-1]
    check(it["by"] == "Léa" and it["uid"] == "u-a", "la chanson porte le prénom donné, et reste au téléphone",
          f"{it['by']} {it['uid']}")
    note = relay.last("a", "notice")
    check("pour Léa" in note["text"] and note["level"] == "ok", "le téléphone lit « ajoutée pour Léa »", note["text"])
    check("Aucun écran" in note["text"], "et qu'aucun écran n'est ouvert", note["text"])
    await say("a", t="add", id="abcdefghi02", title="Élan - Chanson d'essai", duration=200, **{"for": "ana"})
    check(party.queue[-1]["by"] == "Ana" and "pour" not in relay.last("a", "notice")["text"].split(":")[0],
          "son propre prénom : une chanson comme les autres", relay.last("a", "notice")["text"])
    await say("a", t="add", id="abcdefghi03", title="x" * 10, duration=150, **{"for": 42})
    check(party.queue[-1]["by"] == "Ana", "un « pour » qui n'est pas un texte est ignoré")
    await say("a", t="catalog")
    queued = {it["id"][-2:] for it in relay.last("a", "catalog")["items"] if it["queued"]}
    check(queued == {"01", "02", "03"}, "la liste marque celles qui sont dans la file", str(queued))
    st = relay.last("a", "state")
    check(all("id" in q for q in st["queue"]), "l'état porte l'identifiant des chansons de la file")
    await say("a", t="remove", qid=party.queue[0]["qid"])
    check(len(party.queue) == 2, "le téléphone qui a ajouté pour quelqu'un peut retirer la chanson")

    c.titre("3. Écran et réglages de la chanson en cours")
    for q in party.queue:
        K.mark_ready(q)
    relay.clear()
    chrome = await Screen().open(session, port, "?embed=1&fresh=1&ctl=1")
    st = relay.last("a", "state")
    check(st["screen"] == "pc" and st["ctl"] is True, "écran Chrome branché : screen « pc », réglages possibles",
          f"{st['screen']} {st['ctl']}")
    check(party.now is not None, "la chanson prête démarre à l'arrivée de l'écran")
    qid = party.now["qid"]
    await say("a", t="ctl", do="pause", dir=0)
    await asyncio.sleep(0.25)
    await say("a", t="ctl", do="voice", dir=1)
    await asyncio.sleep(0.25)
    await say("a", t="ctl", do="lyrics", dir=-1)
    got = chrome.kind("ctl")
    check([(m["do"], m["dir"], m["qid"], m["by"]) for m in got] ==
          [("pause", 0, qid, "Ana"), ("voice", 1, qid, "Ana"), ("lyrics", -1, qid, "Ana")],
          "pause, voix et paroles arrivent à l'écran, avec le prénom", str(got))
    chrome.got.clear()
    await asyncio.sleep(0.25)
    for bad in ({"do": "volume", "dir": 1}, {"do": "voice", "dir": 2}, {"do": "lyrics"}, {"do": "voice", "dir": "1"}):
        await say("a", t="ctl", **bad)
        await asyncio.sleep(0.22)
    check(not chrome.kind("ctl"), "réglage inconnu ou mal formé : rien n'est transmis", str(chrome.kind("ctl")))
    await say("a", t="ctl", do="pause", dir=0)
    await party.on_relay({"from": "a", "msg": {"t": "ctl", "do": "pause", "dir": 0}})
    await party.on_relay({"from": "a", "msg": {"t": "ctl", "do": "pause", "dir": 0}})
    await asyncio.sleep(0.15)
    check(len(chrome.kind("ctl")) == 1, "trois demandes coup sur coup : une seule passe", str(len(chrome.kind("ctl"))))
    await party.on_relay({"event": "join", "cid": "b"})
    await say("b", t="ctl", do="pause", dir=0)
    check(relay.to("b", "who") and len(chrome.kind("ctl")) == 1, "téléphone sans prénom : on le lui demande d'abord")
    await chrome.close()

    old = await Screen().open(session, port, "?embed=1&fresh=1")      # page d'écran d'avant : pas de ctl=1
    relay.clear()
    await asyncio.sleep(0.25)
    await say("a", t="ctl", do="pause", dir=0)
    check(relay.last("a", "state")["ctl"] is False if relay.to("a", "state") else party.phone_state()["ctl"] is False,
          "écran qui ne prend pas les réglages : ctl faux dans l'état")
    check(not old.kind("ctl") and relay.to("a", "toast"), "et la demande est refusée avec un mot au téléphone")
    await old.close()

    c.titre("4. « Aucun écran ouvert »")
    relay.clear()
    tv = await Screen().open(session, port, "?ctl=1")
    check(relay.last("a", "state")["screen"] == "tv", "appli de la TV branchée : screen « tv »")
    relay.clear()
    await tv.close()
    await asyncio.sleep(0.1)
    check(relay.last("a", "state")["screen"] == "attente", "elle se débranche : « attente » pendant le délai",
          str(relay.last("a", "state")["screen"]))
    await asyncio.sleep(GRACE + 0.3)
    check(relay.last("a", "state")["screen"] is None, "puis screen nul, annoncé sans attendre un autre événement",
          str(relay.last("a", "state")["screen"]))
    relay.clear()
    party.now = None
    await say("a", t="add", id="abcdefghi04", title="Brume - Clip gardé avec sa voix", duration=240, keep_voice=True)
    check("Aucun écran" in relay.last("a", "notice")["text"], "un ajout sans écran le dit")
    await runner.cleanup()

    c.titre("5. File reprise alors que l'appli de la TV avait la main, sans qu'elle revienne")
    party2 = K.Party(c.SALLE, c.RELAIS)
    party2.restore()
    relay2 = party2.relay_ws = Relay()
    check(party2.tv_had and party2.screen_for_phones() == "attente", "au redémarrage : « attente »",
          str(party2.screen_for_phones()))
    party2.repick()          # ce que fait le démarrage de l'appli
    await asyncio.sleep(GRACE + 0.3)
    check(relay2.to("*", "state") and relay2.to("*", "state")[-1]["screen"] is None,
          "fin du délai : les téléphones apprennent qu'aucun écran n'est ouvert")


def journal(work: Path) -> None:
    """Le journal de l'appli, dans un dossier d'essai. Ce que l'appli écrit dans sa fenêtre pendant l'essai est
    retenu en mémoire, et l'état de `logging` est remis comme avant."""
    import contextlib
    import faulthandler
    import io

    c.titre("6. Journal dans un fichier")
    folder = work / "journal"
    root = logging.getLogger()
    before, level, hook, window = list(root.handlers), root.level, sys.excepthook, io.StringIO()

    def startup() -> None:   # comme au démarrage de l'appli : aucun journal n'est encore branché
        for h in before:
            root.removeHandler(h)

    def undo() -> None:
        faulthandler.disable()
        sys.excepthook = hook
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)
                h.close()
        for h in before:
            if h not in root.handlers:
                root.addHandler(h)
        root.setLevel(level)
        if K._crash_file is not None:
            K._crash_file.close()
            K._crash_file = None

    startup()
    try:
        with contextlib.redirect_stderr(window):
            K.setup_logging(folder)
            K.log.info("ligne d'essai %d", 1)
            files = sorted(folder.glob("karaoke-*.log"))
            check(len(files) == 1 and files[0].name == f"karaoke-{time.strftime('%Y-%m-%d')}.log",
                  "un fichier au nom du jour", str([f.name for f in files]))
            text = files[0].read_text(encoding="utf-8")
            check("ligne d'essai 1" in text and text.startswith(time.strftime("%Y-%m-%d ")),
                  "la ligne y est, datée du jour, écrite tout de suite", text[:80])
            check("ligne d'essai 1" in window.getvalue(), "et elle reste affichée dans la fenêtre de lancement")
            handler = next(h for h in root.handlers if isinstance(h, K.DailyLog))
            rec = logging.LogRecord("karaoke", logging.INFO, __file__, 1, "ligne du lendemain", None, None)
            rec.created += 86400
            handler.handle(rec)
            names = sorted(f.name for f in folder.glob("karaoke-*.log"))
            check(len(names) == 2 and "ligne du lendemain" in (folder / names[-1]).read_text(encoding="utf-8"),
                  "au changement de jour : un nouveau fichier", str(names))
            handler.keep = 3
            for d in range(1, 9):
                (folder / f"karaoke-2020-01-0{d}.log").write_text("vieux\n", encoding="utf-8")
            handler.open(time.strftime("%Y-%m-%d"))
            left = sorted(f.name for f in folder.glob("karaoke-*.log"))
            check(left == ["karaoke-2020-01-08.log"] + names,
                  "seuls les journaux les plus récents sont gardés (ici trois)", str(left))
            check((folder / "plantage.log").exists() and faulthandler.is_enabled(), "trace des arrêts brutaux armée")
            try:
                raise ValueError("erreur d'essai")
            except ValueError:
                sys.excepthook(*sys.exc_info())
            check("arrêt de l'appli sur une erreur" in files[0].read_text(encoding="utf-8")
                  and "ValueError: erreur d'essai" in files[0].read_text(encoding="utf-8"),
                  "une erreur qui arrête l'appli y est notée, avec sa trace")
    finally:
        undo()
    blocked = work / "fichier"
    blocked.write_text("x", encoding="utf-8")
    startup()
    try:
        with contextlib.redirect_stderr(window):
            K.setup_logging(blocked / "journal")     # dossier impossible à créer
        check("pas de journal dans un fichier" in window.getvalue() and sys.excepthook is hook,
              "un dossier de journal impossible à écrire : l'appli le dit et démarre quand même")
    finally:
        undo()


def priorite(work: Path) -> None:
    """La priorité que l'appli se donne selon ce qu'on attend d'elle ; celle de l'essai est remise à la fin."""
    c.titre("7. Priorité de l'appli")
    if sys.platform != "win32":
        c.note("hors Windows : sans objet")
        return
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetPriorityClass.argtypes, k32.GetPriorityClass.restype = [wintypes.HANDLE], wintypes.DWORD
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    def lue() -> str:
        return {0x20: "normale", 0x4000: "basse"}.get(k32.GetPriorityClass(k32.GetCurrentProcess()), "autre")

    avant, reglages = k32.GetPriorityClass(k32.GetCurrentProcess()), K.processing.TUNING_FILE
    K.processing.TUNING_FILE = work / "calcul.txt"
    party = K.Party(c.SALLE, c.RELAIS)
    song = {"qid": 1, "id": "abcdefghi01", "title": "Essai", "mode": "kara", "status": "preparing", "stage": "separate"}
    try:
        party.tune_priority()
        check(lue() == "basse", "rien ne se prépare : priorité basse", lue())
        party.queue.append(song)
        party.tune_priority()
        check(lue() == "normale", "une chanson se prépare et ce poste n'affiche rien : priorité normale", lue())
        party.screen = object()
        party.now = {"qid": 2, "id": "abcdefghi02", "title": "Autre", "mode": "kara", "status": "ready"}
        party.tune_priority()
        check(lue() == "normale", "l'appli de la TV joue une chanson : toujours normale", lue())
        party.embed_tvs.add(party.screen)
        party.tune_priority()
        check(lue() == "normale", "c'est Chrome, sur ce poste, qui joue la vidéo : normale aussi, comme depuis le début",
              lue())
        party.now = None
        K.processing.TUNING_FILE.write_text("priorite = 0\n", encoding="utf-8")
        party.tune_priority()
        check(lue() == "basse", "« priorite = 0 » dans calcul.txt : basse en toutes circonstances", lue())
        K.processing.TUNING_FILE.unlink()
        song["status"] = "ready"
        party.tune_priority()
        check(lue() == "basse", "la chanson est prête : retour à la priorité basse", lue())
        party.refining, party.refining_bg = song["id"], False
        party.tune_priority()
        check(lue() == "normale", "les paroles d'une chanson de la soirée s'affinent : priorité normale", lue())
        party.refining_bg = True
        party.tune_priority()
        check(lue() == "basse", "les paroles d'une chanson du cache s'affinent : priorité basse", lue())
        party.refining = None
        party.prep.append({"pid": 1, "id": "abcdefghi03", "title": "Liste", "mode": "kara", "status": "preparing",
                           "stage": "separate", "prep": True})
        party.tune_priority()
        check(lue() == "basse", "une chanson de la liste de préparation se prépare : priorité basse", lue())
        party.queue.append({**song, "qid": 3, "status": "preparing"})
        party.tune_priority()
        check(lue() == "normale", "une chanson de la soirée arrive pendant ce temps : priorité normale", lue())
    finally:
        K.processing.TUNING_FILE = reglages
        k32.SetPriorityClass(k32.GetCurrentProcess(), avant)
        K._priority = None


async def main() -> None:
    async with aiohttp.ClientSession() as session:
        await phones(session)
    journal(c.TRAVAIL)
    priorite(c.TRAVAIL)


asyncio.run(main())
c.bilan()
