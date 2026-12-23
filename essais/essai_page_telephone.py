"""La page des téléphones (remote.html) dans un vrai Chrome sans fenêtre, derrière le vrai relais lancé sur ce poste.

Le vrai relais (relay/relay.py, avec un jeton d'essai), la vraie liaison de l'appli vers lui (relay_client), une
vraie Party (salle d'essai) ; la recherche de vidéos, l'aide à la saisie et les sites des liens sont des bouchons.
Vérifie le chemin d'un invité, de bout en bout : la page s'ouvre et demande un prénom ; un lien collé part tout
seul, une seule fois, et donne sa vidéo avec le nom de sa source ; elle s'ajoute à la file ; un lien refusé dit
pourquoi ; un lien tapé à la main n'appelle ni recherche ni aide à la saisie avant « Chercher » ; une recherche
ordinaire et son aide à la saisie marchent comme avant ; une vidéo trop longue est signalée avant le clic ; la
chanson en cours tient dans la barre du bas, ses réglages s'ouvrent d'un appui et « Passer » en demande deux ;
les titres perdent leurs mentions d'éditeur, et rien d'autre.

Chrome (à défaut Edge) est lancé avec un profil neuf dans le dossier de travail, à la taille d'un téléphone, sans
réseau (toute résolution de nom y échoue). Essai sauté s'il n'y en a pas : la variable KARAOKE_CHROME dit où il
est. Une dizaine de secondes. Avec --garder, une capture de la page reste dans le dossier de travail.
"""

import asyncio
import importlib.util
import json
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c
import _navigateur as nav

CLASSE = "navigateur"

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

CHROME = nav.navigateur()
if CHROME is None:
    c.sauter("pas de Chrome sur ce poste (la variable KARAOKE_CHROME dit où il est)")
K = c.appli("karaoke")
S = K.sources
_spec = importlib.util.spec_from_file_location("relais_essai", c.DEPOT / "relay" / "relay.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)
PORT, PORT_CHROME = c.port(), c.port()
JETON = "jeton-d-essai-" + secrets.token_hex(12)   # inventé pour l'essai : le vrai n'est jamais lu

VK, YT = "https://vkvideo.ru/video-123456_456239017", "abcDEF_-123"
FICHES = {   # ce que les sites diraient de la vidéo d'un lien (sources._link_meta)
    VK: {"title": "Песня из ВК (караоке)", "channel": "Группа", "duration": 187, "thumb": None},
    YT: {"title": "Groupe Essai - La Chanson du banc", "channel": "Chaîne d'essai", "duration": None, "thumb": None},
    "https://ok.ru/video/1234567890123": {"title": "Концерт целиком", "channel": None, "duration": 1983, "thumb": None},
}
recherches, fiches, aides, recus = [], [], [], []


def fausse_recherche(q, direct_ok=False):
    recherches.append(q)
    return [{"id": "RUtrouve001", "src": "rutube", "title": "Zoé Essai - La chanson (караоке)", "duration": 200, "channel": "c", "cached": False, "thumb": None},
            {"id": "ytTrouve002", "src": "youtube", "title": "Zoé Essai - La chanson", "duration": 215, "channel": "c", "cached": True, "thumb": None},
            {"id": "ytTrouve003", "src": "youtube", "title": "Zoé Essai - Le concert entier", "duration": 5400, "channel": "c", "cached": False, "thumb": None}]


def fausse_fiche(site, ref, vid):
    fiches.append((site, ref))
    return dict(FICHES[ref])


S.search_all = fausse_recherche
S._link_meta = fausse_fiche
S.youtube_blocked = lambda: False
K.deezer.suggest = lambda q: aides.append(q) or [{"artist": "Zoé Essai", "title": "La chanson"}]

# Ce que la page montre, en un coup d'œil.
VU = r"""
(() => {
  const $ = (i) => document.getElementById(i);
  const rows = [...document.querySelectorAll('#results li')].map((li) => ({
    cls: li.className, t: (li.querySelector('.t') || li).textContent, s: (li.querySelector('.s') || {}).textContent || '',
    badges: [...li.querySelectorAll('.badge')].map((b) => b.textContent), btn: (li.querySelector('button') || {}).textContent || '' }));
  return JSON.stringify({
    dlg: $('nameDlg').open, banner: $('banner').hidden ? '' : $('banner').textContent, who: $('whoami').textContent, rows,
    notices: [...document.querySelectorAll('#notices .notice')].map((n) => [n.className, n.querySelector('span').textContent]),
    file: [...document.querySelectorAll('#queue li.item')].map((li) => ({ mienne: li.classList.contains('me'), t: li.querySelector('.t').textContent,
      par: li.querySelector('.s b').textContent, etat: li.querySelector('.st').textContent, retirer: !!li.querySelector('button') })),
    barre: $('dock').hidden ? null : { par: $('nowBy').textContent, titre: $('nowTitle').textContent, haut: $('dock').getBoundingClientRect().top,
      ouverte: $('skip').offsetHeight > 0, passer: $('skip').textContent, volume: $('amp').offsetHeight > 0 ? $('ampName').textContent : null },
    cherche: $('searchForm').getBoundingClientRect().bottom, marge: parseFloat(getComputedStyle(document.body).paddingBottom),
    aide: $('suggest').hidden ? null : [...$('suggest').children].map((li) => li.textContent),
    invite: $('q').placeholder, largeur: document.documentElement.scrollWidth - window.innerWidth,
  });
})()
"""


async def vu(tab) -> dict:
    return json.loads(await tab.js(VU))


async def saisir(tab, texte: str, *evenements: str) -> None:
    """Met `texte` dans la case de recherche, puis envoie les événements donnés : « paste », ou le type d'une
    saisie (« insertFromPaste », « insertText »)."""
    envois = "".join("q.dispatchEvent(new Event('paste'));" if e == "paste" else
                     f"q.dispatchEvent(new InputEvent('input', {{inputType: '{e}', bubbles: true}}));" for e in evenements)
    await tab.js(f"(() => {{ const q = document.getElementById('q'); q.focus(); q.value = {json.dumps(texte)}; {envois} return 1; }})()")


def demandes(genre: str) -> list[dict]:
    return [m for m in recus if m.get("t") == genre]


async def scenario(tab, party) -> None:
    c.titre("1. la page s'ouvre sur un téléphone et demande un prénom")
    await tab.appel("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
    await tab.appel("Page.navigate", url=f"http://127.0.0.1:{PORT}/{c.SALLE.lower()}")
    await c.jusqu_a(lambda: len(party.people) == 1, 15, 0.05)
    await asyncio.sleep(0.4)
    v = await vu(tab)
    if not c.verifier(len(party.people) == 1 and v["dlg"] and not v["banner"],
                      "elle se charge, joint l'appli par le relais et demande le prénom", (len(party.people), v["dlg"], v["banner"])):
        return
    c.verifier("lien" in v["invite"] and v["largeur"] <= 0, "la case de recherche annonce qu'un lien est pris ; rien ne déborde de l'écran", (v["invite"], v["largeur"]))
    await tab.js("(() => { document.getElementById('nameInput').value = 'Essai'; document.querySelector('#nameForm button').click(); return 1; })()")
    await c.jusqu_a(lambda: any(p and p.get("name") == "Essai" for p in party.people.values()), 5)
    v = await vu(tab)
    c.verifier(not v["dlg"] and v["who"] == "Essai" and any(p and p.get("name") == "Essai" for p in party.people.values()),
               "prénom donné : l'appli le connaît", (v["dlg"], v["who"]))

    c.titre("2. un lien collé part tout seul, une seule fois")
    await saisir(tab, VK, "paste", "insertFromPaste")   # les deux façons dont un navigateur annonce un collage
    await c.jusqu_a(lambda: bool(demandes("search")), 5)
    await asyncio.sleep(0.6)
    v = await vu(tab)
    c.verifier([m["q"] for m in demandes("search")] == [VK] and fiches == [("vk", VK)] and not recherches,
               "une seule demande part, sans appui sur « Chercher », et l'appli y voit le lien (pas une recherche)", (demandes("search"), fiches, recherches))
    c.verifier(len(v["rows"]) == 1 and v["rows"][0]["t"] == FICHES[VK]["title"] and v["rows"][0]["badges"] == ["VK"]
               and "3:07" in v["rows"][0]["s"] and v["rows"][0]["btn"] == "＋",
               "la vidéo du lien s'affiche, seule, avec le nom de sa source, sa durée et son bouton d'ajout", v["rows"])
    c.verifier(not demandes("suggest") and v["aide"] is None, "aucune aide à la saisie n'a été demandée pour un lien")

    c.titre("3. elle s'ajoute à la file")
    await tab.js("(() => { document.querySelector('#results li.item button').click(); return 1; })()")
    await c.jusqu_a(lambda: len(party.queue) == 1, 5)
    await asyncio.sleep(0.5)
    v = await vu(tab)
    locale = S.LINK_SITES["vk"][0] + S.hashlib.sha256(VK.encode()).hexdigest()[:9]
    c.verifier(len(party.queue) == 1 and party.queue[0]["id"] == locale and party.queue[0]["by"] == "Essai" and party.queue[0]["mode"] == "asis"
               and S.origin(locale) == ("vk", VK), "l'appli la met dans la file sous son identifiant local, qui mène à l'adresse du lien",
               party.queue[:1])
    c.verifier(len(v["file"]) == 1 and v["file"][0]["mienne"] and v["file"][0]["retirer"] and v["file"][0]["par"] == "Essai"
               and v["file"][0]["t"] == FICHES[VK]["title"] and any("ajoutée" in t for cls, t in v["notices"] if "ok" in cls),
               "la page le confirme et la montre dans la file, marquée comme la mienne, avec de quoi la retirer", (v["file"], v["notices"]))

    c.titre("4. un lien qui n'est pas pris")
    await saisir(tab, "https://vimeo.com/123456789", "paste")
    await c.jusqu_a(lambda: len(demandes("search")) == 2, 5)
    await asyncio.sleep(0.6)
    v = await vu(tab)
    c.verifier(any("error" in cls and t == S.LINK_OTHER for cls, t in v["notices"]) and [r["t"] for r in v["rows"]] == ["Aucun résultat."],
               "la raison reste affichée, et la liste dit « Aucun résultat. »", (v["notices"], v["rows"]))

    c.titre("5. un lien tapé à la main")
    n = len(recus)
    await saisir(tab, f"youtu.be/{YT}", "insertText")
    await asyncio.sleep(1.0)
    c.verifier(len(recus) == n, "rien ne part pendant la frappe : ni recherche, ni aide à la saisie", recus[n:])
    await tab.js("(() => { document.getElementById('searchForm').requestSubmit(); return 1; })()")
    await c.jusqu_a(lambda: len(demandes("search")) == 3, 5)
    await asyncio.sleep(0.6)
    v = await vu(tab)
    c.verifier(fiches[-1] == ("youtube", YT) and len(v["rows"]) == 1 and v["rows"][0]["t"] == FICHES[YT]["title"] and v["rows"][0]["badges"] == []
               and v["rows"][0]["btn"] == "＋", "« Chercher » donne sa vidéo ; durée inconnue (YouTube ne la dit pas d'avance) : rien d'affiché à sa place", v["rows"])

    c.titre("6. une recherche ordinaire, comme avant")
    await saisir(tab, "zoé ess", "insertText")
    await c.jusqu_a(lambda: bool(demandes("suggest")), 5)
    await asyncio.sleep(0.5)
    v = await vu(tab)
    c.verifier(aides == ["zoé ess"] and v["aide"] and "Zoé Essai" in v["aide"][0], "l'aide à la saisie propose des chansons pendant la frappe", (aides, v["aide"]))
    await tab.js("(() => { document.getElementById('searchForm').requestSubmit(); return 1; })()")
    await c.jusqu_a(lambda: bool(recherches), 5)
    await asyncio.sleep(0.6)
    v = await vu(tab)
    c.verifier(recherches == ["zoé ess"] and len(v["rows"]) == 3 and v["rows"][0]["badges"] == ["Rutube"] and "✓ disponible" in v["rows"][1]["badges"],
               "les résultats s'affichent : source de Rutube nommée, vidéo déjà sur le PC signalée", v["rows"])
    c.verifier("toolong" in v["rows"][2]["cls"] and "trop longue" in v["rows"][2]["badges"] and v["rows"][2]["btn"] == "✕",
               "une vidéo de plus de 12 min est signalée avant le clic", v["rows"][2])

    c.titre("7. le lien d'une vidéo trop longue")
    await saisir(tab, "https://ok.ru/video/1234567890123", "paste")
    await c.jusqu_a(lambda: len(demandes("search")) == 5, 5)
    await asyncio.sleep(0.6)
    v = await vu(tab)
    c.verifier(len(v["rows"]) == 1 and "toolong" in v["rows"][0]["cls"] and v["rows"][0]["badges"][0] == "trop longue" and v["rows"][0]["btn"] == "✕",
               "elle s'affiche, marquée trop longue, sans bouton d'ajout", v["rows"])
    await tab.photo("page-telephone.png")

    c.titre("8. la chanson en cours, dans la barre du bas")
    c.verifier(v["barre"] is None, "rien ne joue et aucun ampli : pas de barre", v["barre"])
    envoyes = []

    async def on_skip(cid, m) -> None:
        envoyes.append(m)

    async def etat(**champs) -> dict:
        """Ce que la page montre une fois reçu cet état (à la place de celui de l'appli)."""
        base = {"t": "state", "now": None, "queue": [], "line": "", "amp": None, "screen": "pc", "ready": 0, "ctl": True}
        for cid in party.people:
            await party.to_phone(cid, {**base, **champs})
        await asyncio.sleep(0.4)
        return await vu(tab)

    uid = next(p["uid"] for p in party.people.values() if p)
    joue = {"qid": 90, "id": "essaiBarre1", "title": "Groupe Essai - La Chanson du banc (Clip officiel HD)", "by": "Zoé", "uid": "autre", "mode": "kara"}
    suite = [{"qid": 91, "id": "essaiBarre2", "title": "Песня (Премьера клипа, 2020)", "by": "Essai", "uid": uid, "status": "ready", "mode": "kara"},
             {"qid": 92, "id": "essaiBarre3", "title": "Autre (Live 2019)", "by": "Max", "uid": "autre", "status": "preparing", "step": "retrait de la voix", "eta_in": 130}]
    ampli = {"name": "Ampli", "level": 29, "mute": False, "max": 45, "song": None}
    vrai_skip, party.on_skip = party.on_skip, on_skip
    v = await etat(now=joue, queue=suite, amp=ampli)
    b = v["barre"] or {}
    c.verifier(b.get("par") == "Zoé" and b.get("titre") == "Groupe Essai - La Chanson du banc" and not b.get("ouverte") and b.get("volume") is None,
               "fermée, elle dit qui chante et quoi, sans la mention d'éditeur", b)
    c.verifier(v["cherche"] < 200 and v["marge"] >= 844 - b.get("haut", 0), "la recherche reste en haut de l'écran, et la page peut défiler jusqu'au-dessus de la barre", (v["cherche"], v["marge"], b))
    c.verifier([(x["t"], x["mienne"], x["etat"]) for x in v["file"]] == [("Песня", True, "prête, c'est la prochaine"), ("Autre (Live 2019)", False, "retrait de la voix, encore 3 min")],
               "la file dit où en est chaque chanson, et garde « (Live 2019) »", v["file"])
    await tab.js("(() => { document.getElementById('more').click(); return 1; })()")
    b = (await vu(tab))["barre"]
    c.verifier(b["ouverte"] and b["volume"] == "Volume 29", "un appui ouvre les réglages, avec le volume de l'ampli", b)
    await tab.photo("page-telephone-barre.png")
    await tab.js("(() => { document.getElementById('skip').click(); return 1; })()")
    await asyncio.sleep(0.4)
    b = (await vu(tab))["barre"]
    c.verifier(not demandes("skip") and "encore" in b["passer"], "un seul appui sur « Passer » ne passe rien, et le dit", (demandes("skip"), b["passer"]))
    v = await etat(now={**joue, "qid": 93, "by": "Essai", "uid": uid}, queue=[], amp=ampli)
    await tab.js("(() => { document.getElementById('skip').click(); return 1; })()")
    await asyncio.sleep(0.4)
    c.verifier(v["barre"]["par"] == "C'est ton tour !" and not demandes("skip"), "la chanson change entre les deux appuis : la suivante n'est pas passée ; mon tour est annoncé", (v["barre"], demandes("skip")))
    await tab.js("(() => { document.getElementById('skip').click(); return 1; })()")
    await c.jusqu_a(lambda: bool(demandes("skip")), 3)
    c.verifier(len(demandes("skip")) == 1, "le second appui passe la chanson, une seule fois", demandes("skip"))
    v = await etat(amp=ampli)
    c.verifier(v["barre"] is not None and not v["barre"]["ouverte"] and v["barre"]["volume"] == "Volume 29", "plus rien ne joue : il ne reste que le volume de l'ampli", v["barre"])
    party.on_skip = vrai_skip

    c.titre("9. relier une TV éloignée")
    async def tv(chemin: str):
        async with aiohttp.ClientSession() as h, h.get(f"http://127.0.0.1:{PORT}{chemin}") as r:
            return await r.json()

    async def taper(code: str) -> None:
        await tab.js(f"(() => {{ document.getElementById('tvCode').value = {json.dumps(code)}; document.getElementById('tvForm').requestSubmit(); return 1; }})()")

    LISTE = "JSON.stringify([...document.querySelectorAll('#tvList li .t')].map((x) => x.textContent))"
    await tab.js("(() => { document.getElementById('tvBtn').click(); return 1; })()")
    await taper("12 34")
    await asyncio.sleep(0.4)
    v = await vu(tab)
    c.verifier(any("error" in cls and "six chiffres" in t for cls, t in v["notices"]), "un code trop court est refusé, avec la raison", v["notices"])
    code = await tv("/tv/lier")
    await taper(code["code"][:3] + " " + code["code"][3:])
    await c.jusqu_a(lambda: len(party.links.items) == 1, 3)
    await asyncio.sleep(0.4)
    v = await vu(tab)
    c.verifier(json.loads(await tab.js(LISTE)) == ["Reliée par Essai"] and any("ok" in cls and "reliée" in t for cls, t in v["notices"]),
               "le code affiché par la TV, tapé avec son espace, la relie : la page le dit et la montre", v["notices"])
    c.verifier(bool((await tv("/tv/lier?wait=" + code["wait"]))["key"]), "la TV reçoit sa clé")
    await tab.js("(() => { document.querySelector('#tvList button').click(); return 1; })()")
    await c.jusqu_a(lambda: not party.links.items, 3)
    await asyncio.sleep(0.3)
    c.verifier(not party.links.items and json.loads(await tab.js(LISTE)) == [], "« Retirer » la retire", party.links.items)

    c.titre("10. la page elle-même")
    v = await vu(tab)
    c.verifier(not tab.erreurs and not v["banner"], "aucune erreur JavaScript du début à la fin", (tab.erreurs[:3], v["banner"]))


async def essai() -> None:
    party = K.Party(c.SALLE, f"127.0.0.1:{PORT}")
    vrai = party.on_relay

    async def on_relay(data: dict) -> None:   # ce que la page envoie, tel que l'appli le reçoit du relais
        if isinstance(data.get("msg"), dict):
            recus.append(data["msg"])
        await vrai(data)

    party.on_relay = on_relay
    runner = web.AppRunner(R.make_app(JETON), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    liaison = asyncio.create_task(K.relay_client(party, JETON))
    c.note(f"navigateur : {CHROME.name}")
    try:
        if not c.verifier(await c.jusqu_a(lambda: party.relay_ws is not None, 8), "l'appli se relie au relais lancé pour l'essai"):
            return
        async with aiohttp.ClientSession() as http, nav.onglet(CHROME, PORT_CHROME, http, taille=(390, 844)) as tab:
            if not c.verifier(tab is not None, "le Chrome d'essai répond sur son port de mise au point"):
                return
            try:
                await scenario(tab, party)
            except Exception as e:   # page muette, onglet fermé… : un échec de l'essai, avec son bilan
                c.verifier(False, f"essai interrompu : {type(e).__name__} : {str(e)[:300]}")
    finally:
        liaison.cancel()
        await asyncio.gather(liaison, return_exceptions=True)
        await runner.cleanup()


asyncio.run(essai())
c.bilan()
