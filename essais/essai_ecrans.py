"""Un seul écran a la main quand l'appli de la TV et Chrome sont branchés tous les deux.

Les vrais `ws_tv` et `healthz` de karaoke.py, une vraie `Party` (salle d'essai, relais absent) et de faux
écrans : « chrome » se branche comme tv.html (?embed=1, et fresh=1 pour une page neuve), « tv » comme l'appli
de la TV (sans paramètre). Vérifie : qui a la main (la TV d'abord, sinon le dernier branché), que lui seul
reçoit la chanson et fait avancer la file, l'attente du retour de la TV, les redémarrages de l'appli à partir
de la file enregistrée, et le retrait d'une lecture directe quand la TV prend la main.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

K = c.appli("karaoke")
GRACE = 1.2          # attente du retour de la TV, raccourcie pour l'essai (12 s en service)
PORT = c.port()


check = c.verifier


def song(qid: int, title: str, mode: str = "kara") -> dict:
    return {"qid": qid, "id": "abcdefghi%02d" % qid, "title": title, "mode": mode, "duration": 180, "by": "Essai",
            "uid": "u1", "status": "ready", "stage": "ready", "step": None}


class Screen:
    """Un faux écran : garde tous les messages reçus."""

    def __init__(self, name: str):
        self.name, self.got, self.ws, self.task = name, [], None, None

    async def open(self, session, query: str = "") -> "Screen":
        self.ws = await session.ws_connect(f"http://127.0.0.1:{PORT}/ws/tv{query}")
        self.task = asyncio.create_task(self._read())
        return self

    async def _read(self):
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                self.got.append(json.loads(msg.data))

    async def close(self):
        await self.ws.close()
        await asyncio.sleep(0.15)

    def states(self) -> list[dict]:
        return [m for m in self.got if m.get("t") == "state"]

    def last(self) -> dict:
        return self.states()[-1]

    def qid(self):
        now = self.last().get("now")
        return now["qid"] if now else None

    def clear(self):
        self.got.clear()

    async def say(self, **m):
        await self.ws.send_str(json.dumps(m))
        await asyncio.sleep(0.15)


async def serve(party) -> web.AppRunner:
    app = web.Application()
    app["party"] = party
    app.router.add_get("/ws/tv", K.ws_tv)
    app.router.add_get("/healthz", K.healthz)
    runner = web.AppRunner(app)
    await runner.setup()
    for essai in range(20):   # le port vient d'être rendu par le serveur précédent
        try:
            await web.TCPSite(runner, "127.0.0.1", PORT).start()
            break
        except OSError:
            if essai == 19:
                raise
            await asyncio.sleep(0.1)
    return runner


async def health(session) -> dict:
    async with session.get(f"http://127.0.0.1:{PORT}/healthz") as r:
        return await r.json()


def new_party():
    return K.Party(c.SALLE, c.RELAIS)


async def part_one(session) -> None:
    c.titre("1. Chrome seul, puis l'appli de la TV arrive pendant une chanson")
    party = new_party()
    runner = await serve(party)
    chrome = await Screen("chrome").open(session, "?embed=1&fresh=1")
    await asyncio.sleep(0.15)
    h = await health(session)
    check(len(chrome.states()) == 1 and "standby" not in chrome.last() and chrome.last()["now"] is None,
          "Chrome seul : un état, complet, rien ne joue", str(chrome.got))
    check(h["screens"] == 1 and h["screen"] == "pc" and h["direct"] is True and h["room"] == c.SALLE,
          "healthz : 1 écran, la main à « pc », lecture directe possible", str(h))

    party.queue += [song(1, "Première"), song(2, "Deuxième"), song(3, "Troisième")]
    await party.maybe_start()
    await asyncio.sleep(0.15)
    check(chrome.qid() == 1 and chrome.last()["now"].get("src"), "la chanson 1 part sur Chrome", str(chrome.last().get("now")))

    chrome.clear()
    tv = await Screen("tv").open(session)
    await asyncio.sleep(0.2)
    first = tv.states()[0] if tv.states() else {}
    check(bool(first.get("now")) and first["now"]["qid"] == 1 and "standby" not in first,
          "l'appli de la TV se branche : son PREMIER état porte la chanson 1, elle a la main", str(first)[:200])
    check(chrome.last()["now"] is None and chrome.last().get("standby") == "tv" and chrome.last()["listen"] is None,
          "Chrome passe en veille : plus de chanson, standby = « tv »", str(chrome.last())[:200])
    check(chrome.last()["queue"] == tv.last()["queue"] and len(tv.last()["queue"]) == 2, "les deux écrans voient la même file")
    h = await health(session)
    check(h["screens"] == 2 and h["screen"] == "tv" and h["direct"] is False and h["playing"] is True,
          "healthz : 2 écrans, la main à « tv », pas de lecture directe, la chanson continue", str(h))

    c.titre("2. Seul l'écran qui a la main fait avancer la file")
    await chrome.say(t="ended", qid=1)
    await chrome.say(t="error", qid=1, why="vidéo illisible")
    await chrome.say(t="skip", qid=1)
    check(party.now is not None and party.now["qid"] == 1, "fin, erreur et « passer » venus de Chrome en veille : ignorés, la chanson 1 continue")
    await tv.say(t="ended", qid=1)
    check(party.now is not None and party.now["qid"] == 2 and tv.qid() == 2, "fin signalée par la TV : la chanson 2 part sur la TV", str(tv.last().get("now")))
    check(chrome.last()["now"] is None and chrome.last().get("standby") == "tv", "Chrome reste en veille")
    await tv.say(t="ended", qid=1)
    check(party.now["qid"] == 2, "une fin en double de la chanson 1 ne fait pas sauter la 2")

    chrome.clear()
    tv.clear()
    await party.to_tvs({"t": "toast", "text": "essai"})
    await asyncio.sleep(0.15)
    check([m for m in tv.got if m.get("t") == "toast"] and not [m for m in chrome.got if m.get("t") == "toast"],
          "un message à l'écran ne va qu'à celui qui a la main")
    party.listen_state = lambda: {"id": "x", "title": "Morceau"}
    await party.state_to_tvs()
    await asyncio.sleep(0.15)
    check(tv.last()["listen"] == {"id": "x", "title": "Morceau"} and chrome.last()["listen"] is None,
          "mode écoute : pour l'écran qui a la main seulement")
    del party.listen_state

    c.titre("3. L'appli de la TV se débranche et revient (coupure du wifi)")
    chrome.clear()
    t0 = time.monotonic()
    await tv.close()
    check(party.screen is None and party.now["qid"] == 2, "TV débranchée : plus personne n'a la main, la chanson 2 reste en cours")
    check(chrome.last()["now"] is None and chrome.last().get("standby") == "attente", "Chrome : standby = « attente », toujours sans chanson", str(chrome.last())[:160])
    h = await health(session)
    check(h["screen"] is None and h["screens"] == 1 and h["direct"] is False, "healthz : personne n'a la main", str(h))
    tv = await Screen("tv").open(session)
    await asyncio.sleep(0.2)
    back = time.monotonic() - t0
    first = tv.states()[0] if tv.states() else {}
    check(back < GRACE and bool(first.get("now")) and first["now"]["qid"] == 2,
          f"TV revenue en {back:.1f} s : son premier état porte la chanson 2", str(first)[:200])
    check(chrome.last().get("standby") == "tv" and not any(s.get("now") for s in chrome.states()),
          "Chrome n'a jamais reçu la chanson pendant la coupure")

    c.titre("4. L'appli de la TV se débranche pour de bon : Chrome prend le relais après le délai")
    chrome.clear()
    t0 = time.monotonic()
    await tv.close()
    await asyncio.sleep(GRACE * 0.6)
    check(not any(s.get("now") for s in chrome.states()), f"à {time.monotonic() - t0:.1f} s : Chrome attend encore")
    await asyncio.sleep(GRACE * 0.6 + 0.2)
    check(chrome.qid() == 2 and "standby" not in chrome.last(), f"à {time.monotonic() - t0:.1f} s : Chrome a la main et reçoit la chanson 2", str(chrome.last())[:160])
    h = await health(session)
    check(h["screen"] == "pc" and h["direct"] is True, "healthz : la main à « pc »", str(h))
    await chrome.say(t="skip", qid=2)
    check(party.now["qid"] == 3 and chrome.qid() == 3, "« passer » venu de Chrome, qui a la main : chanson 3")

    c.titre("5. Deux écrans Chrome, deux connexions de la TV")
    chrome2 = await Screen("chrome2").open(session, "?embed=1")
    await asyncio.sleep(0.2)
    check(chrome2.qid() == 3 and chrome.last()["now"] is None and chrome.last().get("standby") == "pc",
          "deuxième écran Chrome : le dernier branché a la main, l'autre est en veille (standby = « pc »)")
    await chrome2.close()
    await asyncio.sleep(0.1)
    check(chrome.qid() == 3 and "standby" not in chrome.last(), "il se ferme : le premier reprend la main aussitôt, sans délai")
    tv1 = await Screen("tv1").open(session)
    await asyncio.sleep(0.15)
    tv2 = await Screen("tv2").open(session)
    await asyncio.sleep(0.15)
    check(tv2.qid() == 3 and tv1.last()["now"] is None and tv1.last().get("standby") == "tv",
          "la TV rebranchée avant que son ancienne connexion soit tombée : la nouvelle a la main")
    await tv1.close()
    await asyncio.sleep(0.1)
    check(party.screen is not None and party.screen_kind() == "tv" and tv2.qid() == 3 and party.tv_hold < time.monotonic(),
          "l'ancienne connexion tombe : rien ne change, pas de délai d'attente")
    saved = json.loads(party.queue_file.read_text(encoding="utf-8"))
    check(saved.get("screen") == "tv" and saved["now"]["qid"] == 3 and saved["room"] == c.SALLE,
          "fichier de la file : la TV a la main, chanson 3 en cours", str(saved)[:200])
    for s in (tv2, chrome):
        await s.close()
    await runner.cleanup()


async def part_two(session) -> None:
    c.titre("6. Redémarrage de l'appli pendant que la TV joue (fichier de la partie 5)")
    party = new_party()
    party.restore()
    check(party.tv_had and party.tv_hold > time.monotonic() and party.resumed == "abcdefghi03" and party.now is None,
          "reprise : la TV avait la main, on l'attend ; la chanson 3 est revenue en tête de file")
    runner = await serve(party)
    chrome = await Screen("chrome").open(session, "?embed=1")      # reconnexion : pas de fresh
    await asyncio.sleep(0.2)
    check(chrome.last()["now"] is None and chrome.last().get("standby") == "attente" and party.now is None,
          "Chrome se rebranche le premier : en veille, la chanson n'est pas relancée", str(chrome.last())[:160])
    tv = await Screen("tv").open(session)
    await asyncio.sleep(0.2)
    first = tv.states()[0] if tv.states() else {}
    check(bool(first.get("now")) and first["now"]["qid"] == 3, "la TV se rebranche : son premier état porte la chanson 3, même numéro", str(first)[:200])
    check(not any(s.get("now") for s in chrome.states()) and chrome.last().get("standby") == "tv", "Chrome n'a rien joué")
    for s in (tv, chrome):
        await s.close()
    await runner.cleanup()

    c.titre("7. Même redémarrage, la TV se rebranche la première")
    party = new_party()
    party.restore()
    runner = await serve(party)
    tv = await Screen("tv").open(session)
    await asyncio.sleep(0.2)
    chrome = await Screen("chrome").open(session, "?embed=1")
    await asyncio.sleep(0.2)
    check(tv.states()[0]["now"]["qid"] == 3 and chrome.last().get("standby") == "tv" and len(chrome.states()) == 1,
          "la TV reçoit la chanson 3 d'emblée ; Chrome, arrivé ensuite, reçoit un seul état, en veille")
    for s in (tv, chrome):
        await s.close()
    await runner.cleanup()

    c.titre("8. Même redémarrage, mais l'appli de la TV ne revient pas")
    party = new_party()
    party.restore()
    runner = await serve(party)
    chrome = await Screen("chrome").open(session, "?embed=1")
    await asyncio.sleep(GRACE + 0.4)
    check(chrome.qid() == 3 and "standby" not in chrome.last(), "après le délai, Chrome prend la main et joue la chanson 3", str(chrome.last())[:160])
    await chrome.close()
    await runner.cleanup()

    c.titre("9. Redémarrage pendant que Chrome joue")
    party = new_party()
    party.restore()   # le fichier dit maintenant « pc »
    check(not party.tv_had and party.tv_hold == 0.0, "reprise : Chrome avait la main, aucun délai")
    runner = await serve(party)
    chrome = await Screen("chrome").open(session, "?embed=1")
    await asyncio.sleep(0.2)
    first = chrome.states()[0]
    check(bool(first.get("now")) and first["now"]["qid"] == 3 and "standby" not in first, "Chrome se rebranche : premier état avec la chanson 3, il continue")

    c.titre("10. Écran Chrome ouvert à l'instant pendant l'attente de la TV")
    tv = await Screen("tv").open(session)
    await asyncio.sleep(0.2)
    await chrome.close()
    await tv.close()                       # l'appli de la TV est fermée : attente de son retour
    check(party.screen is None and party.tv_hold > time.monotonic(), "TV fermée : attente en cours")
    t0 = time.monotonic()
    fresh = await Screen("chrome").open(session, "?embed=1&fresh=1")
    await asyncio.sleep(0.2)
    check(fresh.qid() == 3 and "standby" not in fresh.states()[0] and time.monotonic() - t0 < GRACE,
          "page Chrome neuve : elle a la main tout de suite, sans attendre le délai", str(fresh.last())[:160])

    c.titre("11. Lecture directe (YouTube) et appli de la TV")
    party.queue.append(song(4, "En direct", "embed"))
    await fresh.say(t="skip", qid=3)
    check(party.now["qid"] == 4 and fresh.last()["now"].get("embed") == "abcdefghi04" and party.can_embed(),
          "chanson en lecture directe : elle part sur Chrome, qui a la main")
    party.queue.append(song(5, "Suivante"))
    tv = await Screen("tv").open(session)
    await asyncio.sleep(0.3)
    check(party.now is not None and party.now["qid"] == 5 and tv.qid() == 5 and not party.can_embed(),
          "la TV prend la main : la lecture directe, qu'elle ne sait pas faire, est retirée, la suivante démarre", str(tv.last().get("now"))[:160])
    check(any(m.get("t") == "toast" and "indisponible" in m.get("text", "") for m in tv.got), "et c'est dit à l'écran", str([m for m in tv.got if m.get("t") != "state"]))
    party.queue.append(song(6, "Encore en direct", "embed"))
    await tv.say(t="ended", qid=5)
    check(party.now is None and not party.queue, "une lecture directe en file est retirée à son tour quand la TV a la main")
    for s in (tv, fresh):
        await s.close()
    await runner.cleanup()


async def main() -> None:
    K.SCREEN_GRACE = GRACE
    K.sources.direct_failed = lambda *a: False
    K.sources.direct_played = lambda *a: None
    async with aiohttp.ClientSession() as session:
        await part_one(session)
        await part_two(session)


asyncio.run(main())
c.bilan()
