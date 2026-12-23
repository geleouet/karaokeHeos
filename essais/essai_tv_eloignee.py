"""Une TV éloignée, servie par le relais : mise en relation par un code, écran, vidéos, et tout ce qui lui est refusé.

Le vrai relais (relay/relay.py, avec un jeton d'essai), la vraie liaison de l'appli (relay_client, tunnel.py), une
vraie Party. À la place du serveur local de la TV (tv-orsay/sync_server.py), un petit serveur qui sert un fichier
fabriqué, avec les tranches (Range) que demande un lecteur vidéo, et une liaison d'écran qui répète ce qu'on lui dit.
"""

import asyncio
import hashlib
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
PORT, PORT_TV = c.port(), c.port()
BASE = f"http://127.0.0.1:{PORT}"
JETON = "jeton-d-essai-" + secrets.token_hex(12)   # inventé pour l'essai : le vrai n'est jamais lu
VIDEO = secrets.token_bytes(1024 * 1024) * 12      # 12 Mo : bien plus que ce qu'un message ou une file peut contenir
servis: list[str] = []
ecrans: list[web.WebSocketResponse] = []


async def faux_serveur() -> web.AppRunner:
    fichier = c.TRAVAIL / "video.mp4"
    fichier.write_bytes(VIDEO)

    async def tout(request: web.Request) -> web.StreamResponse:
        servis.append(request.path_qs)
        if request.path == "/ping":
            return web.Response(text="pong")
        if request.path == "/tv/gros.js":
            return web.Response(body=b"x" * (700 * 1024))
        if request.path == "/tv/boot.js":
            return web.Response(text="// écran", content_type="application/javascript")
        if request.path == "/media/essai.mp4":
            return web.FileResponse(fichier)
        if request.path == "/ws/tv":
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            ecrans.append(ws)
            await ws.send_str(json.dumps({"t": "state", "q": request.query_string}))
            async for m in ws:
                await ws.send_str("écho " + m.data)
            return ws
        raise web.HTTPNotFound()

    app = web.Application()
    app.router.add_get("/{tout:.*}", tout)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT_TV).start()
    return runner


async def essai() -> None:
    relais = web.AppRunner(R.make_app(JETON), access_log=None)
    await relais.setup()
    await web.TCPSite(relais, "127.0.0.1", PORT).start()
    local = await faux_serveur()
    party = K.Party(c.SALLE, f"127.0.0.1:{PORT}")
    party.tv_base = f"http://127.0.0.1:{PORT_TV}"
    recus: list[dict] = []
    vers = party.to_phone

    async def to_phone(cid, msg) -> None:
        recus.append(msg)
        await vers(cid, msg)

    party.to_phone = to_phone
    party.people["ada"] = {"name": "Ada", "uid": "u"}
    liaison = asyncio.create_task(K.relay_client(party, JETON))

    def note() -> str:
        return next((m["note"] for m in reversed(recus) if m.get("t") == "tvs"), "")

    try:
        async with aiohttp.ClientSession() as http:
            async def lire(chemin: str, **entetes):
                async with http.get(BASE + chemin, headers=entetes) as r:
                    return r.status, await r.read(), r.headers

            async def relier() -> tuple[str, dict]:
                """(clé, ce que le relais avait donné à la TV), par le même chemin qu'une vraie TV et un vrai téléphone."""
                p = json.loads((await lire("/tv/lier"))[1])
                n = len(party.links.items)
                await party.on_tv_link("ada", {"code": p["code"]})
                await c.jusqu_a(lambda: len(party.links.items) > n)
                return json.loads((await lire("/tv/lier?wait=" + p["wait"]))[1])["key"], p

            c.verifier(await c.jusqu_a(lambda: party.relay_ws is not None and party.tunnel is not None, 8), "l'appli se relie au relais")

            c.titre("1. la mise en relation")
            p = json.loads((await lire("/tv/lier"))[1])
            c.verifier(len(p["code"]) == 6 and p["code"].isdigit() and len(p["wait"]) >= 24, "la TV reçoit un code de six chiffres", p)
            attente = json.loads((await lire("/tv/lier?wait=" + p["wait"]))[1])
            c.verifier(attente == {"key": None}, "tant que personne ne l'a tapé, pas de clé", attente)
            await party.on_tv_link("inconnu", {"code": p["code"]})
            await party.on_tv_link("ada", {"code": "12ab"})
            c.verifier(not party.links.items and "six chiffres" in note(), "un téléphone sans prénom, ou un code mal formé, ne relie rien", note())
            autre = f"{(int(p['code']) + 1) % 10 ** 6:06d}"
            await party.on_tv_link("ada", {"code": autre})
            await c.jusqu_a(lambda: "Aucune TV" in note())
            c.verifier("Aucune TV" in note() and not party.links.items, "un code qu'aucune TV n'affiche est refusé", note())
            await party.on_tv_link("ada", {"code": p["code"]})
            await c.jusqu_a(lambda: len(party.links.items) == 1)
            cle = json.loads((await lire("/tv/lier?wait=" + p["wait"]))[1])["key"]
            c.verifier(isinstance(cle, str) and len(cle) >= 24, "le bon code tapé, la TV reçoit sa clé")
            c.verifier((await lire("/tv/lier?wait=" + p["wait"]))[0] == 404, "la clé n'est donnée qu'une fois")
            garde = (K.CACHE / "tv-reliees.json").read_text(encoding="utf-8")
            c.verifier(cle not in garde and hashlib.sha256(cle.encode()).hexdigest() in garde, "le PC n'en garde que l'empreinte")
            for _ in range(9):
                await lire("/tv/lier")
            c.verifier(len(R.pairs) == R.PAIRS_PER_ORIGIN, "une même box ne peut pas accumuler les codes", len(R.pairs))

            c.titre("2. ce que la TV reliée obtient")
            e = "/e/" + cle
            c.verifier((await lire(e + "/ping"))[:2] == (200, b"pong"), "/ping répond")
            etat, corps, h = await lire(e + "/tv/boot.js?t=5")
            c.verifier(etat == 200 and corps.decode() == "// écran" and "javascript" in h["Content-Type"] and servis[-1] == "/tv/boot.js?t=5",
                       "l'écran, avec son type et les paramètres de l'adresse", (etat, h.get("Content-Type"), servis[-1]))
            etat, corps, h = await lire(e + "/media/essai.mp4")
            c.verifier(etat == 200 and corps == VIDEO and int(h["Content-Length"]) == len(VIDEO), "une vidéo entière, à l'octet près", (etat, len(corps)))
            etat, corps, h = await lire(e + "/media/essai.mp4", Range="bytes=5000000-9000000")
            c.verifier(etat == 206 and corps == VIDEO[5000000:9000001] and h["Content-Range"] == f"bytes 5000000-9000000/{len(VIDEO)}",
                       "une tranche de vidéo (saut dans la chanson)", (etat, len(corps), h.get("Content-Range")))
            quatre = await asyncio.gather(*(lire(e + "/media/essai.mp4", Range=f"bytes={i}-") for i in (0, 10, 20, 30)))
            c.verifier(all(q[1] == VIDEO[i:] for q, i in zip(quatre, (0, 10, 20, 30))), "quatre lectures à la fois ne se mélangent pas")
            async with http.get(BASE + e + "/media/essai.mp4") as r:   # le lecteur s'en va au milieu
                await r.content.read(100000)
                r.close()
            salle = R.rooms[c.SALLE]
            c.verifier(await c.jusqu_a(lambda: not salle.pipes, 5), "un lecteur qui s'en va au milieu ne laisse pas de tuyau ouvert", len(salle.pipes))

            billet = json.loads((await lire(e + "/billet"))[1])["media"]
            etat, corps, h = await lire(f"/m/{billet}/essai.mp4", Range="bytes=100-5000000")
            c.verifier(etat == 206 and corps == VIDEO[100:5000001] and cle not in billet,
                       "la même vidéo par son billet (le lecteur de la TV refuse le HTTPS), sans la clé dans l'adresse", (etat, len(corps)))
            etats = [(await lire(x))[0] for x in (f"/e/{billet}/ping", f"/m/{cle}/essai.mp4", f"/m/{billet}/..%2Fping", f"/m/{'0' * 64}/essai.mp4")]
            c.verifier(all(x in (403, 404) for x in etats), "le billet n'ouvre que les vidéos, et ne s'invente pas", etats)

            c.titre("3. la liaison de l'écran")
            ws = await http.ws_connect(BASE + e + "/ws/tv?ctl=1")
            premier = json.loads((await ws.receive(timeout=5)).data)
            await ws.send_str("fini")
            c.verifier(premier == {"t": "state", "q": "ctl=1"} and (await ws.receive(timeout=5)).data == "écho fini",
                       "les messages passent dans les deux sens", premier)
            await ws.close()
            c.verifier(await c.jusqu_a(lambda: ecrans[-1].closed, 5), "la TV s'éteint : l'appli voit l'écran partir")

            c.titre("4. ce qui est refusé")
            n = len(servis)
            for chemin in ("/preparer", "/widgetlist.xml", "/Widget/Karaoke.zip", "/tv/..%2Fsync.log", "/tv/a%2Fb", "/media/", "/ws", "/ping%0A"):
                etat = (await lire(e + chemin))[0]
                c.verifier(etat in (403, 404), f"hors de ce qu'une TV demande : {chemin}", etat)
            c.verifier(len(servis) == n, "rien de tout cela n'est arrivé au serveur local", servis[n:])
            c.verifier((await lire("/e/" + "x" * 32 + "/ping"))[0] == 403, "une clé inventée")
            c.verifier((await lire(e + "/tv/gros.js"))[0] == 502, "une réponse trop grosse pour la liaison du PC : refusée, sans la couper")
            c.verifier((await lire("/ws/pipe?id=1"))[0] == 401, "ouvrir un tuyau sans le secret du PC")
            c.verifier(party.relay_ws is not None and (await lire(e + "/ping"))[0] == 200, "la liaison du PC a tenu")

            c.titre("5. deux TV, et une qu'on retire")
            cle2, _ = await relier()
            ws1 = await http.ws_connect(BASE + e + "/ws/tv")
            ws2 = await http.ws_connect(BASE + f"/e/{cle2}/ws/tv")
            await ws1.receive(timeout=5)
            await ws2.receive(timeout=5)
            await party.on_tv_unlink("ada", {"id": party.links.items[0]["id"]})
            fin = await ws1.receive(timeout=12)
            c.verifier(fin.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING),
                       "retirée, son écran se ferme aussitôt", fin.type)
            await ws2.send_str("là")
            c.verifier((await ws2.receive(timeout=5)).data == "écho là", "l'autre continue")
            c.verifier((await lire(e + "/ping"))[0] == 403 and (await lire(f"/e/{cle2}/ping"))[0] == 200, "sa clé ne vaut plus rien, celle de l'autre oui")
            c.verifier((await lire(f"/m/{billet}/essai.mp4"))[0] == 403, "son billet non plus")

            c.titre("6. le PC perd le relais")
            await R.rooms[c.SALLE].host.close()
            fin = await ws2.receive(timeout=12)
            c.verifier(fin.type != aiohttp.WSMsgType.TEXT, "l'écran de la TV éloignée est fermé avec lui", fin.type)
            c.verifier(await c.jusqu_a(lambda: party.tunnel is not None and c.SALLE in R.rooms and bool(R.rooms[c.SALLE].tvs), 8)
                       and (await lire(f"/e/{cle2}/ping"))[0] == 200, "il revient : la TV est servie de nouveau, sans nouveau code")
            relu = K.Party(c.SALLE, f"127.0.0.1:{PORT}")
            c.verifier(relu.links.hashes() == party.links.hashes() and len(relu.links.items) == 1, "l'appli relancée connaît encore la TV")

            c.titre("7. trop de codes au hasard")
            party.people["ada"] = {"name": "Ada", "uid": "u"}   # la coupure a fait oublier les téléphones
            party.pair_misses = [K.time.monotonic()] * 10
            p = json.loads((await lire("/tv/lier"))[1])
            await party.on_tv_link("ada", {"code": p["code"]})
            c.verifier("Trop de codes" in note() and len(party.links.items) == 1, "au bout de dix refus, même un bon code attend", note())
            c.verifier(not [ln for ln in c.journal if ln.startswith("ERROR")], "aucune erreur au journal", [ln for ln in c.journal if ln.startswith("ERROR")][:3])
    finally:
        liaison.cancel()
        await asyncio.gather(liaison, return_exceptions=True)
        await relais.cleanup()
        await local.cleanup()


asyncio.run(asyncio.wait_for(essai(), 120))
c.bilan()
