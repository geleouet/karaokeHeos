"""L'appli d'une TV trouve le PC par le relais : l'adresse dite par le PC, donnée à la seule maison du PC.

Le vrai relais (relay/relay.py, avec un jeton d'essai) lancé sur ce poste, et la vraie liaison de l'appli vers lui
(relay_client). L'adresse publique de chacun est ce que nginx écrit dans X-Forwarded-For : les demandes de l'essai
portent des adresses de documentation (203.0.113.x, 198.51.100.x). L'appli, elle, joint le relais sans nginx : le
relais retient alors l'adresse de la connexion, 127.0.0.1.
"""

import asyncio
import importlib.util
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
BASE = f"http://127.0.0.1:{PORT}"
JETON = "jeton-d-essai-" + secrets.token_hex(12)   # inventé pour l'essai : le vrai n'est jamais lu
MAISON, AILLEURS = "203.0.113.7", "198.51.100.9"


async def essai() -> None:
    runner = web.AppRunner(R.make_app(JETON), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    liaison = None
    try:
        async with aiohttp.ClientSession() as http:
            async def demander(origine: str | None = None):
                async with http.get(BASE + "/tv/pc", headers={"X-Forwarded-For": origine} if origine else {}) as r:
                    return (await r.json())["pc"] if r.status == 200 else r.status

            async def pc(salle: str, origine: str):
                return await http.ws_connect(f"{BASE}/ws/host?room={salle}", headers={
                    "Authorization": f"Bearer {JETON}", "X-Forwarded-For": origine})

            async def dire(ws, salle: str, lan) -> None:
                await ws.send_json({"lan": lan})
                await ws.send_json({"to": "*", "msg": {}})   # le relais lit dans l'ordre : la suite prouve la lecture
                await asyncio.sleep(0.1)

            c.titre("1. qui reçoit l'adresse")
            c.verifier(await demander(MAISON) is None, "aucun PC relié : pas d'adresse")
            a = await pc("AAAA", MAISON)
            c.verifier(await demander(MAISON) is None, "un PC qui n'a pas dit son adresse (appli plus ancienne) : rien")
            await dire(a, "AAAA", "192.168.1.20")
            c.verifier(await demander(MAISON) == "192.168.1.20", "un appareil de la même maison la reçoit", await demander(MAISON))
            c.verifier(await demander(AILLEURS) is None, "un appareil d'ailleurs ne la reçoit pas", await demander(AILLEURS))

            c.titre("2. ce que le relais accepte comme adresse")
            for mauvaise in ("8.8.8.8", "karaoke.example.org", "192.168.1.20/x", "", None, 5, ["192.168.1.20"], "fe80::1"):
                await dire(a, "AAAA", mauvaise)
                c.verifier(await demander(MAISON) is None, f"refusée : {mauvaise!r}", await demander(MAISON))

            c.titre("3. plusieurs PC, départs")
            await dire(a, "AAAA", "192.168.1.20")
            b = await pc("BBBB", MAISON)
            await dire(b, "BBBB", "192.168.1.30")
            c.verifier(await demander(MAISON) == "192.168.1.30", "deux PC dans la maison : le dernier arrivé", await demander(MAISON))
            await b.close()
            await c.jusqu_a(lambda: R.rooms["BBBB"].host is None)
            c.verifier(await demander(MAISON) == "192.168.1.20", "il s'en va : l'autre", await demander(MAISON))
            a2 = await pc("AAAA", AILLEURS)   # le même PC, emmené sur un autre réseau
            await dire(a2, "AAAA", "10.0.0.5")
            c.verifier(await demander(MAISON) is None and await demander(AILLEURS) == "10.0.0.5",
                       "le PC change de maison : seule la nouvelle le trouve", (await demander(MAISON), await demander(AILLEURS)))
            await a.close()
            await a2.close()

            c.titre("4. la vraie appli")
            party = K.Party(c.SALLE, f"127.0.0.1:{PORT}")
            liaison = asyncio.create_task(K.relay_client(party, JETON))
            c.verifier(await c.jusqu_a(lambda: c.SALLE in R.rooms and R.rooms[c.SALLE].lan, 8),
                       "elle dit son adresse en se reliant au relais")
            c.verifier(await demander() == "127.0.0.1", "c'est celle de la carte qui a joint le relais", await demander())
            c.verifier(not [ln for ln in c.journal if ln.startswith("ERROR")], "aucune erreur au journal",
                       [ln for ln in c.journal if ln.startswith("ERROR")][:3])
    finally:
        if liaison is not None:
            liaison.cancel()
            await asyncio.gather(liaison, return_exceptions=True)
        for salle in list(R.rooms.values()):
            if salle.host is not None and not salle.host.closed:
                await salle.host.close()
        await runner.cleanup()


asyncio.run(essai())
c.bilan()
