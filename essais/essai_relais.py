"""La liaison de l'appli avec le relais quand elle tombe : les téléphones d'avant ne restent pas comptés.

Le vrai relais (relay/relay.py, avec un jeton d'essai) lancé sur ce poste, la vraie liaison de l'appli vers lui
(relay_client), une vraie Party (salle d'essai). Les téléphones sont de simples liaisons WebSocket qui font ce
que fait la page d'un invité : dire leur prénom à l'ouverture, et quand l'appli le demande.

Deux coupures : le relais redémarre (il a tout oublié, et les téléphones qui reviennent ont d'autres identifiants
de connexion) ; le PC perd le relais un moment, sans que celui-ci s'arrête, et un téléphone s'en va pendant ce
temps (le relais ne garde pas ce départ pour un PC absent). Dans les deux cas l'appli ne doit plus compter que
les téléphones réellement branchés, et un nouvel essai de liaison manqué ne doit pas passer pour une coupure de
plus. Avant le 22/12/2026, les téléphones d'avant la coupure restaient comptés tant que l'appli tournait.

Pour la seconde coupure, le relais d'essai refuse l'appli tant que la « porte » est fermée : elle retente à son
rythme (1 s, puis 2 s), ce qui fait l'essentiel des sept secondes de l'essai.
"""

import asyncio
import importlib.util
import json
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c  # noqa: E402

CLASSE = "rapide"

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

K = c.appli("karaoke")
_spec = importlib.util.spec_from_file_location("relais_essai", c.DEPOT / "relay" / "relay.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)
PORT = c.port()
JETON = "jeton-d-essai-" + secrets.token_hex(12)   # inventé pour l'essai : le vrai n'est jamais lu


class Telephone:
    """La page d'un invité, réduite à ce qui compte ici : elle dit son prénom à l'ouverture et quand on le lui demande."""

    def __init__(self, nom: str):
        self.nom, self.uid = nom, "uid-" + nom.lower()
        self.recus: list[dict] = []
        self.ws = self.ecoute = None

    async def brancher(self, http: aiohttp.ClientSession) -> None:
        self.ws = await http.ws_connect(f"http://127.0.0.1:{PORT}/ws/room/{c.SALLE}")
        self.ecoute = asyncio.create_task(self.ecouter())
        await self.dire()

    async def dire(self) -> None:
        await self.ws.send_json({"t": "hello", "name": self.nom, "uid": self.uid})

    async def ecouter(self) -> None:
        async for msg in self.ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            m = json.loads(msg.data)
            self.recus.append(m)
            if m.get("t") == "who":
                await self.dire()

    async def partir(self) -> None:
        if self.ws is not None and not self.ws.closed:
            await self.ws.close()
        if self.ecoute is not None:
            await asyncio.gather(self.ecoute, return_exceptions=True)


porte = {"fermee": False}   # fermée : le relais ne répond plus à l'appli, comme si le PC ne le joignait plus


@web.middleware
async def portier(request: web.Request, handler):
    if porte["fermee"] and request.path == "/ws/host":
        raise web.HTTPServiceUnavailable()
    return await handler(request)


async def lancer() -> web.AppRunner:
    app = R.make_app(JETON)
    app.middlewares.append(portier)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    for essai in range(20):   # le port vient d'être rendu par le relais d'avant : Windows peut le retenir un instant
        try:
            await web.TCPSite(runner, "127.0.0.1", PORT).start()
            return runner
        except OSError:
            if essai == 19:
                raise
            await asyncio.sleep(0.05)
    return runner


async def arreter(runner: web.AppRunner) -> None:
    """Le relais s'arrête comme un service qu'on redémarre : liaisons coupées, salles oubliées."""
    for salle in list(R.rooms.values()):
        for ws in [salle.host, *salle.clients.values()]:
            if ws is not None and not ws.closed:
                await ws.close()
    await runner.cleanup()
    R.rooms.clear()


def coupures() -> list[str]:
    return [ln for ln in c.journal if "liaison au relais perdue" in ln]


def refus() -> int:   # les essais de liaison que le relais n'a pas pris
    return sum("relais injoignable" in ln for ln in c.journal)


async def essai() -> None:
    party = K.Party(c.SALLE, f"127.0.0.1:{PORT}")

    def comptes() -> int:   # le compte que donne /healthz
        return sum(1 for p in party.people.values() if p)

    def prenoms() -> list[str]:
        return sorted(p["name"] for p in party.people.values() if p)

    def dernier_branche() -> str:
        return next((ln for ln in reversed(c.journal) if "téléphone branché" in ln), "")

    runner = await lancer()
    liaison = asyncio.create_task(K.relay_client(party, JETON))
    ada, bob, cy = Telephone("Ada"), Telephone("Bob"), Telephone("Cy")
    try:
        async with aiohttp.ClientSession() as http:
            c.titre("1. deux téléphones derrière le relais")
            if not c.verifier(await c.jusqu_a(lambda: party.relay_ws is not None, 8), "l'appli se relie au relais lancé pour l'essai"):
                return
            await ada.brancher(http)
            await c.jusqu_a(lambda: prenoms() == ["Ada"], 5)
            await bob.brancher(http)
            await c.jusqu_a(lambda: prenoms() == ["Ada", "Bob"], 5)
            c.verifier(prenoms() == ["Ada", "Bob"] and len(party.people) == 2 and "2 branché(s)" in dernier_branche(),
                       "les deux sont connus de l'appli, par leur prénom", (prenoms(), len(party.people), dernier_branche()))

            c.titre("2. le relais redémarre : il a tout oublié")
            await arreter(runner)
            await c.jusqu_a(lambda: party.relay_ws is None, 5)
            c.verifier(party.relay_ws is None and party.people == {} and comptes() == 0,
                       "liaison tombée : l'appli ne compte plus aucun téléphone", (party.relay_ws is None, party.people))
            c.verifier(len(coupures()) == 1 and "(2 téléphone(s) branché(s))" in coupures()[-1],
                       "la coupure est au journal, avec le nombre de téléphones qu'elle a coupés",
                       [ln for ln in c.journal if "relais" in ln][-3:])
            runner = await lancer()
            if not c.verifier(await c.jusqu_a(lambda: party.relay_ws is not None, 12), "l'appli retrouve le relais toute seule"):
                return
            await ada.partir()   # sa liaison d'avant est morte avec le relais ; elle revient, Bob non
            ada = Telephone("Ada")
            await ada.brancher(http)
            await c.jusqu_a(lambda: prenoms() == ["Ada"], 5)
            await asyncio.sleep(0.3)   # le temps qu'un téléphone d'avant, s'il était resté compté, se voie
            c.verifier(prenoms() == ["Ada"] and len(party.people) == 1 and comptes() == 1,
                       "un seul téléphone compté : celui qui est revenu", (prenoms(), len(party.people)))
            c.verifier("Ada" in dernier_branche() and "1 branché(s)" in dernier_branche(),
                       "le journal le dit branché, seul", dernier_branche())

            c.titre("3. le PC perd le relais un moment, et un téléphone s'en va pendant la coupure")
            await cy.brancher(http)
            await c.jusqu_a(lambda: prenoms() == ["Ada", "Cy"], 5)
            c.verifier(prenoms() == ["Ada", "Cy"], "deux téléphones avant la coupure", prenoms())
            avant, deja = len(ada.recus), refus()
            porte["fermee"] = True                # le relais reste debout, avec sa salle et ses téléphones
            await R.rooms[c.SALLE].host.close()
            await c.jusqu_a(lambda: party.relay_ws is None, 5)
            await cy.partir()
            await c.jusqu_a(lambda: len(R.rooms[c.SALLE].clients) == 1, 2)
            await c.jusqu_a(lambda: refus() > deja, 5)
            c.verifier(refus() > deja and party.relay_ws is None,
                       "l'appli retente, le relais ne lui répond pas", (refus() - deja, party.relay_ws is None))
            c.verifier(len(R.rooms[c.SALLE].clients) == 1 and party.people == {},
                       "Cy est parti pendant que l'appli n'était pas là : le relais n'a pu le dire à personne",
                       (len(R.rooms[c.SALLE].clients), party.people))
            await c.jusqu_a(lambda: any(m.get("t") == "host_offline" for m in ada.recus[avant:]), 2)
            c.verifier(any(m.get("t") == "host_offline" for m in ada.recus[avant:]),
                       "le téléphone resté a su que l'appli n'était plus jointe", ada.recus[avant:])
            porte["fermee"] = False
            if not c.verifier(await c.jusqu_a(lambda: party.relay_ws is not None, 12), "l'appli retrouve le relais toute seule"):
                return
            await c.jusqu_a(lambda: prenoms() == ["Ada"], 5)
            await asyncio.sleep(0.3)
            apres = [m.get("t") for m in ada.recus[avant:]]
            c.verifier(prenoms() == ["Ada"] and len(party.people) == 1 and comptes() == 1,
                       "un seul téléphone compté : celui qui est resté, retrouvé par son prénom", (prenoms(), len(party.people)))
            c.verifier("who" in apres and "state" in apres[apres.index("who"):],
                       "l'appli lui a redemandé son prénom, puis rendu l'état de la soirée", apres)
            c.verifier(len(coupures()) == 2 and "(2 téléphone(s) branché(s))" in coupures()[-1],
                       "cette coupure aussi est au journal, une seule fois : un essai de liaison manqué n'en est pas une",
                       [ln for ln in c.journal if "relais" in ln][-4:])

            c.titre("4. rien de travers")
            c.verifier(not [ln for ln in c.journal if ln.startswith("ERROR") or "mal traité" in ln],
                       "aucune erreur au journal", [ln for ln in c.journal if ln.startswith("ERROR") or "mal traité" in ln][:3])
    finally:
        for t in (ada, bob, cy):
            await t.partir()
        liaison.cancel()
        await asyncio.gather(liaison, return_exceptions=True)
        await arreter(runner)


asyncio.run(essai())
c.bilan()
