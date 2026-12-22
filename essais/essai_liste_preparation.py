"""La liste de préparation : des chansons préparées à l'avance, après celles de la soirée.

Les vraies tâches de karaoke.py (downloader, separator, refiner), une vraie `Party` (salle d'essai, relais
absent) et les vraies routes de la page /preparer ; le téléchargement, le retrait de la voix, l'alignement, la
recherche de vidéos et Deezer sont des bouchons qui notent l'heure de chaque travail. Vérifie : les gardes de la
page (ce poste seulement), la recherche et l'ajout, l'ordre des travaux (une chanson de la soirée passe devant,
une seule chanson téléchargée d'avance, YouTube ménagé, les paroles du cache après la liste), les échecs et
leur reprise, la suspension, et la reprise de la liste après un redémarrage de l'appli.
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
PORT = c.port()
BASE = f"http://127.0.0.1:{PORT}"
MOI = {"Origin": BASE}          # ce que le navigateur envoie quand c'est la page elle-même qui demande
check = c.verifier

K.POLL = 0.03                    # les tâches qui attendent leur tour regardent 30 fois par seconde (5 s en service)
K.PREP_YT_GAP = 0.0              # réglé par les parties qui l'essaient
DL, SEP = 0.08, 0.25             # durées des faux téléchargements et des faux retraits de voix

faits: list[tuple[str, str, float, bool]] = []   # (travail, chanson, heure, une chanson de la soirée se préparait-elle)
refus: dict[str, list] = {}      # chanson -> erreurs à lever aux prochains essais (téléchargement ou retrait)
etat = {"bloque": False}
party = None


def note(quoi: str, vid: str) -> None:
    pressee = any(it.get("status") == "preparing" for it in party.queue)
    faits.append((quoi, vid, time.monotonic(), pressee))


departs_yt: dict[str, float] = {}   # chanson -> l'heure de son départ à l'horloge de l'appli (Party.prep_yt_at), lue à son téléchargement


def faux_telechargement(vid: str) -> dict:
    note("dl", vid)
    departs_yt[vid] = party.prep_yt_at
    time.sleep(DL)
    if refus.get("dl:" + vid):
        raise refus["dl:" + vid].pop(0)
    (K.CACHE / f"{vid}.mp4").write_bytes(b"clip")
    return {"title": f"Titre {vid}", "duration": 200.0, "artist": None, "track": None, "channel": "essai"}


def faux_retrait(video, out_video, out_lyrics, info, threads, on_step) -> dict:
    vid = Path(video).name.split(".")[0]
    note("sep", vid)
    on_step("retrait de la voix")
    time.sleep(SEP)
    if refus.get("sep:" + vid):
        raise refus["sep:" + vid].pop(0)
    paroles = {"found": True, "sure": True, "lines": [{"t": 1.0, "end": 2.0, "text": "la la"}]}
    Path(out_video).write_bytes(b"kara")
    Path(out_lyrics).write_text(json.dumps(paroles), encoding="utf-8")
    note("sep-fin", vid)
    return paroles


def faux_alignement(video, kara, lyrics_path, threads, stop=None):
    vid = Path(video).name.split(".")[0]
    note("mots", vid)
    for _ in range(10):
        if stop is not None and stop():
            note("mots-coupe", vid)
            return None
        time.sleep(0.03)
    paroles = json.loads(Path(lyrics_path).read_text(encoding="utf-8"))
    paroles["words"] = True
    Path(lyrics_path).write_text(json.dumps(paroles), encoding="utf-8")
    note("mots-fin", vid)
    return paroles


K.download_video = faux_telechargement
K.ensure_audio_extras = lambda vid: None
K.level_song = lambda *a, **k: "déjà fait"
K.processing.process_clip = faux_retrait
K.processing.word_model_ready = lambda: True
K.processing.word_align = faux_alignement
K.processing.remote_ready = lambda: False
K.sources.origin = lambda vid: ("rutube" if vid.startswith("RU") else "youtube", "https://exemple.test/")
K.sources.youtube_blocked = lambda: etat["bloque"]


def quand(quoi: str, vid: str, rang: int = 0) -> float:
    return [t for q, v, t, _ in faits if q == quoi and v == vid][rang]


def ligne(vid: str) -> dict | None:
    return next((it for it in party.prep if it["id"] == vid), None)


def prete(*vids: str) -> bool:
    return all((ligne(v) or {}).get("status") == "ready" for v in vids)


def chanson_de_soiree(qid: int, vid: str, **plus) -> dict:
    return {"qid": qid, "id": vid, "title": f"Soirée {vid}", "mode": "kara", "duration": 200.0, "by": "Essai",
            "uid": "u1", "cid": "c1", "status": "preparing", "stage": "download", "step": "téléchargement", **plus}


async def demander(session, do: str, **corps) -> dict:
    async with session.post(BASE + "/preparer/liste", json={"do": do, **corps}, headers=MOI) as r:
        assert r.status == 200, r.status
        return await r.json()


async def gardes(session) -> None:
    c.titre("1. la page ne répond qu'à ce poste, et qu'à elle-même")
    async with session.get(BASE + "/preparer") as r:
        page = await r.text()
        check(r.status == 200 and "préparer une soirée" in page, "la page est servie à 127.0.0.1", r.status)
    async with session.get(BASE + "/preparer", headers={"Host": "karaoke.exemple.test"}) as r:
        check(r.status == 403, "refusée sous un autre nom d'hôte (une page d'ailleurs qui se ferait passer pour ce poste)", r.status)
    async with session.get(BASE + "/preparer/etat", headers={"Origin": "https://ailleurs.exemple.test"}) as r:
        check(r.status == 403, "la liste n'est pas lue depuis une autre page", r.status)
    async with session.get(BASE + "/preparer/etat") as r:
        vide = await r.json()
        check(r.status == 200 and vide["items"] == [] and vide["paused"] is False, "la liste, vide au départ", vide)
    essais = (("sans origine", {}, None), ("depuis une autre page", {"Origin": "https://ailleurs.exemple.test"}, None),
              ("depuis un autre port de ce poste", {"Origin": "http://127.0.0.1:1"}, None),
              ("envoyé comme un formulaire", MOI, "text/plain"))
    for quoi, entetes, genre in essais:
        corps = json.dumps({"do": "add", "songs": [{"id": "RUpiege0001", "title": "Piège"}]})
        async with session.post(BASE + "/preparer/liste", data=corps,
                                headers={**entetes, "Content-Type": genre or "application/json"}) as r:
            check(r.status == 403 and not party.prep, f"un ajout {quoi} est refusé", (r.status, party.prep))
    async with session.post(BASE + "/preparer/liste", data="pas du json", headers={**MOI, "Content-Type": "application/json"}) as r:
        check(r.status == 400, "un corps illisible est refusé", r.status)
    async with session.post(BASE + "/preparer/liste", json={"do": "tout casser"}, headers=MOI) as r:
        check(r.status == 400, "une action inconnue est refusée", r.status)


async def recherche(session) -> None:
    c.titre("2. recherche des vidéos d'une ligne, lecture d'une playlist")
    check(K.prep_names("Zoé Clauzure - Ma place") == ("Zoé Clauzure", "Ma place") and K.prep_names("AC/DC — T.N.T") == ("AC/DC", "T.N.T")
          and K.prep_names("sans tiret") == ("", "") and K.prep_names("Jean-Jacques Goldman - Là-bas") == ("Jean-Jacques Goldman", "Là-bas"),
          "« artiste - titre » est séparé au tiret entouré d'espaces, pas aux traits d'union")
    (K.CACHE / "RUpret00001.mp4").write_bytes(b"clip")
    (K.CACHE / "RUpret00001.kara.mp4").write_bytes(b"kara")
    (K.CACHE / "RUpret00001.lyrics.json").write_text('{"found": true, "words": true}', encoding="utf-8")
    (K.CACHE / "ytKARAOKE01.mp4").write_bytes(b"clip")
    vues = []

    def fausse_recherche(q, direct_ok=False):
        vues.append((q, direct_ok))
        if "panne" in q:
            raise RuntimeError("aucune source ne répond")
        return [{"id": "RUlive00001", "src": "rutube", "title": "Artiste - Autre chose (live)", "duration": 250, "channel": "c", "cached": False},
                {"id": "RUpret00001", "src": "rutube", "title": "Artiste - Ma chanson", "duration": 200, "channel": "c", "cached": True},
                {"id": "ytlong00001", "src": "youtube", "title": "Artiste - Ma chanson (1 heure)", "duration": 3600, "channel": "c", "cached": False},
                {"id": "ytKARAOKE01", "src": "youtube", "title": "Ma chanson - karaoké", "duration": 205, "channel": "c", "cached": True},
                {"id": "ytbloque001", "src": "youtube", "title": "Artiste - Ma chanson (clip)", "duration": None, "channel": None, "cached": False, "blocked": True},
                *[{"id": f"ytreste{i:04d}", "src": "youtube", "title": f"Reste {i}", "duration": 100, "channel": "c", "cached": False} for i in range(6)]]

    K.sources.search_all = fausse_recherche
    async with session.post(BASE + "/preparer/chercher", json={"q": "  Artiste - Ma chanson  "}, headers=MOI) as r:
        got = await r.json()
    par = {it["id"]: it for it in got["items"]}
    check(vues == [("Artiste - Ma chanson", False)] and got["artist"] == "Artiste" and got["track"] == "Ma chanson",
          "la ligne part telle quelle à la recherche des téléphones, sans lecture directe", (vues, got.get("artist")))
    check(len(got["items"]) == 6 and "ytlong00001" not in par, "six vidéos au plus, sans celle qui dépasse 12 min", list(par))
    check(par["RUpret00001"]["ready"] and par["RUpret00001"]["match"] and par["RUpret00001"]["mode"] == "kara",
          "clip déjà traité : annoncé prêt, et son titre porte celui de la ligne", par["RUpret00001"])
    check(not par["RUlive00001"]["ready"] and not par["RUlive00001"]["match"], "autre chanson du même artiste : titre signalé différent")
    check(par["ytKARAOKE01"]["mode"] == "asis" and par["ytKARAOKE01"]["ready"], "vidéo karaoké déjà téléchargée : prête telle quelle", par["ytKARAOKE01"])
    check(par["ytbloque001"]["wait"] and par["ytbloque001"]["duration"] is None, "vidéo que YouTube retient pour l'instant : proposée, signalée", par["ytbloque001"])
    async with session.post(BASE + "/preparer/chercher", json={"q": "panne"}, headers=MOI) as r:
        got = await r.json()
        check(r.status == 200 and got["items"] == [] and got["error"], "recherche en panne : une phrase, pas une erreur", got)
    async with session.post(BASE + "/preparer/chercher", json={"q": "   "}, headers=MOI) as r:
        check(r.status == 400, "ligne vide refusée", r.status)

    lus = []

    def fausse_playlist(lien):
        lus.append(lien)
        if "privee" in lien:
            raise ValueError("Deezer ne donne pas cette liste.")
        return {"title": "Soirée", "tracks": [{"artist": "A", "title": "T", "duration": 180}], "total": 1}

    K.deezer.playlist = fausse_playlist
    async with session.post(BASE + "/preparer/deezer", json={"url": " https://www.deezer.com/fr/playlist/12 "}, headers=MOI) as r:
        got = await r.json()
        check(got.get("title") == "Soirée" and len(got["tracks"]) == 1 and lus == ["https://www.deezer.com/fr/playlist/12"], "playlist lue", got)
    async with session.post(BASE + "/preparer/deezer", json={"url": "https://www.deezer.com/fr/playlist/privee"}, headers=MOI) as r:
        got = await r.json()
        check(r.status == 200 and got == {"error": "Deezer ne donne pas cette liste."}, "playlist privée : la phrase de refus", got)


async def ajout(session) -> None:
    c.titre("3. ajout à la liste")
    party.prep_paused = True   # rien ne part pendant qu'on regarde la liste
    got = await demander(session, "add", songs=[
        {"id": "RUaaaa00001", "title": "Artiste - Première (clip officiel)", "duration": 200, "artist": "Artiste", "track": "Première (Live)"},
        {"id": "RUaaaa00001", "title": "Artiste - Première", "duration": 200},
        {"id": "RUpret00001", "title": "Artiste - Ma chanson", "duration": 200},
        {"id": "ytKARAOKE02", "title": "Deuxième - karaoké", "duration": 180, "artist": "Artiste", "track": "Autre titre"},
        {"id": "RUlong00001", "title": "Trop longue", "duration": 3600},
        {"id": "pas un identifiant", "title": "x"}, "n'importe quoi"])
    a, k = ligne("RUaaaa00001"), ligne("ytKARAOKE02")
    check(len(party.prep) == 2 and got["note"] == "2 chansons ajoutées à la liste, 1 déjà prête, 1 déjà dans la liste, 3 refusées (trop longue, ou liste pleine).",
          "deux chansons ajoutées, les autres comptées : déjà prête, en double, refusées", got["note"])
    check(a["mode"] == "kara" and a["hint"] == {"artist": "Artiste", "track": "Première"} and a["status"] == "preparing" and a["step"] == "en attente",
          "clip : voix à retirer, noms gardés pour chercher les paroles (sans « (Live) »)", a)
    check(k["mode"] == "asis" and "hint" not in k, "vidéo karaoké : jouée telle quelle ; noms écartés quand le titre ne les porte pas", k)
    vu = {it["id"]: it for it in got["items"]}
    check(vu["RUaaaa00001"]["src"] == "rutube" and vu["ytKARAOKE02"]["src"] == "youtube" and got["paused"] and got["left_s"] > 200,
          "la page reçoit la liste, la source de chaque chanson et le temps qu'il reste", got)
    saved = json.loads(party.prep_file.read_text(encoding="utf-8"))
    check([it["id"] for it in saved["items"]] == ["RUaaaa00001", "ytKARAOKE02"] and saved["paused"] is True, "liste enregistrée", saved)
    await asyncio.sleep(0.3)
    check(not faits, "liste suspendue : rien ne part", faits)
    got = await demander(session, "remove", pid=k["pid"])
    check([it["id"] for it in party.prep] == ["RUaaaa00001"], "une ligne retirée")
    plein = [{"id": f"RUplein{i:04d}", "title": f"Pleine {i}", "duration": 100} for i in range(K.PREP_MAX + 5)]
    got = await demander(session, "add", songs=plein)
    check(len(party.prep) == K.PREP_MAX and "6 refusées" in got["note"], f"pas plus de {K.PREP_MAX} chansons dans la liste", got["note"])
    party.prep = [it for it in party.prep if not it["id"].startswith("RUplein")]
    party.save_prep()


async def ordre(session) -> None:
    c.titre("4. ordre des travaux")
    await demander(session, "add", songs=[{"id": "RUbbbb00002", "title": "Deuxième", "duration": 200},
                                          {"id": "RUcccc00003", "title": "Troisième", "duration": 200}])
    await demander(session, "pause", on=False)
    ok = await c.jusqu_a(lambda: prete("RUaaaa00001", "RUbbbb00002", "RUcccc00003"), 6)
    check(ok, "les trois chansons de la liste sont prêtes", [(it["id"], it["status"], it.get("step")) for it in party.prep])
    check([v for q, v, _, _ in faits if q == "sep"] == ["RUaaaa00001", "RUbbbb00002", "RUcccc00003"], "voix retirées dans l'ordre de la liste")
    check(quand("dl", "RUbbbb00002") >= quand("sep", "RUaaaa00001") and quand("dl", "RUcccc00003") >= quand("sep", "RUbbbb00002")
          and quand("dl", "RUbbbb00002") < quand("sep-fin", "RUaaaa00001"),
          "une seule chanson téléchargée d'avance : la suivante arrive pendant le retrait de la voix, pas avant")
    check(all((K.CACHE / f"{v}.kara.mp4").exists() for v in ("RUaaaa00001", "RUbbbb00002", "RUcccc00003"))
          and "lyrics" not in ligne("RUaaaa00001") and "info" not in ligne("RUaaaa00001") and ligne("RUaaaa00001")["took"] >= 0,
          "fichiers dans le cache ; la liste ne garde de la chanson que sa ligne", ligne("RUaaaa00001"))
    check(K._priority != "normale", "le travail de la liste ne remonte pas la priorité de l'appli", K._priority)
    async with session.get(BASE + "/preparer/etat") as r:
        got = await r.json()
        check([it["status"] for it in got["items"]] == ["ready"] * 3 and got["left_s"] == 0, "la page les voit prêtes", got)

    faits.clear()
    await demander(session, "add", songs=[{"id": f"RUdddd{i:05d}", "title": f"Suite {i}", "duration": 200} for i in (4, 5, 6)])
    await c.jusqu_a(lambda: any(q == "sep" and v == "RUdddd00004" for q, v, _, _ in faits), 3)
    party.queue.append(chanson_de_soiree(1, "RUsoiree001"))   # quelqu'un ajoute une chanson pendant ce retrait de voix
    party.wake_downloader.set()
    await asyncio.sleep(0)
    async with session.get(BASE + "/preparer/etat") as r:
        check((await r.json())["party"] is True, "la page dit qu'une chanson de la soirée se prépare")
    ok = await c.jusqu_a(lambda: prete("RUdddd00004", "RUdddd00005", "RUdddd00006") and party.queue[0]["status"] == "ready", 8)
    check(ok, "la chanson de la soirée et les trois de la liste sont prêtes", [(it["id"], it["status"]) for it in [*party.queue, *party.prep]])
    check(quand("sep", "RUsoiree001") < quand("sep", "RUdddd00005") and quand("sep", "RUsoiree001") >= quand("sep-fin", "RUdddd00004"),
          "elle passe juste après le retrait en cours, avant le reste de la liste")
    pris = [(q, v) for q, v, _, pressee in faits if pressee and v.startswith("RUdddd") and q in ("dl", "sep")]
    check(not pris, "aucun travail de la liste n'est commencé pendant qu'une chanson de la soirée se prépare", pris)
    check(party.queue[0].get("lyrics", {}).get("found") is True, "la chanson de la soirée garde ses paroles dans la file")
    party.queue.clear()


async def youtube(session) -> None:
    c.titre("5. égards pour YouTube")
    faits.clear()
    K.PREP_YT_GAP = 0.9
    party.prep_yt_at = -100.0
    await demander(session, "add", songs=[{"id": "ytaaaa00001", "title": "YouTube un", "duration": 200},
                                          {"id": "ytbbbb00002", "title": "YouTube deux", "duration": 200},
                                          {"id": "RUeeee00007", "title": "Rutube", "duration": 200}])
    ok = await c.jusqu_a(lambda: prete("ytaaaa00001", "ytbbbb00002", "RUeeee00007"), 8)
    # L'appli compte d'un départ à l'autre, à sa propre horloge (Party.prep_yt_at) : c'est là que les 0,9 s sont
    # dues. Entre ce départ et l'appel du faux téléchargement passent quelques millisecondes, pas les mêmes d'une
    # chanson à l'autre : vu d'ici, l'écart peut tomber juste sous 0,9 s sans que rien soit faux (0,898 s le
    # 2026-12-22, poste à court de mémoire). On vérifie donc l'écart de l'appli au plus juste, et le nôtre de loin.
    compte = departs_yt.get("ytbbbb00002", 0.0) - departs_yt.get("ytaaaa00001", 0.0)
    ecart = quand("dl", "ytbbbb00002") - quand("dl", "ytaaaa00001")
    check(ok and compte >= 0.9 and ecart >= 0.6,
          f"deux téléchargements YouTube de la liste espacés d'au moins 0,9 s ({compte:.3f} s à l'horloge de l'appli, {ecart:.3f} s vus d'ici)",
          (compte, ecart))
    check(quand("dl", "RUeeee00007") < quand("dl", "ytbbbb00002"), "la chanson de Rutube n'attend pas : elle passe pendant ce temps")
    K.PREP_YT_GAP = 0.0

    faits.clear()
    etat["bloque"] = True
    await demander(session, "add", songs=[{"id": "ytcccc00003", "title": "YouTube trois", "duration": 200},
                                          {"id": "RUffff00008", "title": "Rutube deux", "duration": 200}])
    ok = await c.jusqu_a(lambda: prete("RUffff00008"), 5)
    y = ligne("ytcccc00003")
    check(ok and y["status"] == "preparing" and y["step"] == "en attente : YouTube bloque les téléchargements"
          and not [1 for q, v, _, _ in faits if v == "ytcccc00003"],
          "YouTube bloque : sa chanson attend sans rien demander, celle de Rutube passe", y)
    async with session.get(BASE + "/preparer/etat") as r:
        check((await r.json())["youtube_blocked"] is True, "la page le dit")
    etat["bloque"] = False
    check(await c.jusqu_a(lambda: prete("ytcccc00003"), 5), "le blocage levé, elle se prépare")

    faits.clear()
    K.PREP_RETRY = 0.5
    refus["dl:ytdddd00004"] = [K.YoutubeBlocked("refus d'essai")]
    await demander(session, "add", songs=[{"id": "ytdddd00004", "title": "YouTube quatre", "duration": 200}])
    await c.jusqu_a(lambda: any("YouTube refuse" in ln for ln in c.journal), 3)
    y = ligne("ytdddd00004")
    check(y["status"] == "preparing" and y["step"] == "en attente : YouTube bloque les téléchargements" and y in party.prep,
          "YouTube refuse en plein téléchargement : la chanson reste dans la liste, en attente", y)
    ok = await c.jusqu_a(lambda: prete("ytdddd00004"), 5)
    check(ok and quand("dl", "ytdddd00004", 1) - quand("dl", "ytdddd00004", 0) >= 0.5, "retentée après le délai, pas avant")


async def echecs(session) -> None:
    c.titre("6. échecs, reprise, chanson traitée entre-temps")
    faits.clear()
    refus["dl:RUgggg00009"] = [RuntimeError("vidéo retirée")]
    refus["sep:RUhhhh00010"] = [RuntimeError("mémoire épuisée")]
    await demander(session, "add", songs=[{"id": "RUgggg00009", "title": "Introuvable", "duration": 200},
                                          {"id": "RUhhhh00010", "title": "Récalcitrante", "duration": 200},
                                          {"id": "RUiiii00011", "title": "Sans histoire", "duration": 200}])
    ok = await c.jusqu_a(lambda: prete("RUiiii00011") and ligne("RUhhhh00010")["status"] == "error", 6)
    g, h = ligne("RUgggg00009"), ligne("RUhhhh00010")
    check(ok and g["status"] == "error" and g["step"] == "Vidéo indisponible ou protégée : essaie une autre version.",
          "téléchargement impossible : la ligne reste, avec la raison ; la liste continue", g)
    check(h["status"] == "error" and h["step"] == "Le retrait de la voix a échoué." and h["mode"] == "kara",
          "retrait de la voix en échec : signalé, la chanson n'est pas déclarée prête avec sa voix", h)
    got = await demander(session, "retry", pid=h["pid"])
    check(await c.jusqu_a(lambda: prete("RUhhhh00010"), 5), "« Réessayer » la remet dans la liste, et elle passe")
    got = await demander(session, "retry", pid=ligne("RUiiii00011")["pid"])
    check(ligne("RUiiii00011")["status"] == "ready", "« Réessayer » ne touche pas une chanson prête")
    got = await demander(session, "add", songs=[{"id": "RUgggg00009", "title": "Introuvable", "duration": 200}])
    check(await c.jusqu_a(lambda: prete("RUgggg00009"), 5) and sum(1 for it in party.prep if it["id"] == "RUgggg00009") == 1,
          "rajoutée après un échec : une ligne neuve à la place de l'ancienne")

    faits.clear()
    party.prep_paused = True
    await demander(session, "add", songs=[{"id": "RUjjjj00012", "title": "Traitée entre-temps", "duration": 200}])
    j = ligne("RUjjjj00012")
    (K.CACHE / "RUjjjj00012.mp4").write_bytes(b"clip")
    j["stage"], j["info"] = "separate", {"duration": 200.0}
    (K.CACHE / "RUjjjj00012.kara.mp4").write_bytes(b"kara")       # la soirée l'a demandée et traitée entre-temps
    (K.CACHE / "RUjjjj00012.lyrics.json").write_text('{"found": true, "words": true}', encoding="utf-8")
    await demander(session, "pause", on=False)
    check(await c.jusqu_a(lambda: prete("RUjjjj00012"), 3) and not [1 for q, v, _, _ in faits if q == "sep"],
          "chanson traitée entre-temps pour la soirée : prête sans second retrait de voix", faits)
    got = await demander(session, "clear")
    check(got["items"] == [] and party.prep == [], "« Retirer les prêtes » vide la liste", got["items"])


async def paroles(session) -> None:
    c.titre("7. alignement mot à mot : la soirée, puis la liste, puis le cache")
    faits.clear()
    for vid in ("RUcache0001", "RUsoiree002"):
        (K.CACHE / f"{vid}.mp4").write_bytes(b"clip")
        (K.CACHE / f"{vid}.kara.mp4").write_bytes(b"kara")
        (K.CACHE / f"{vid}.lyrics.json").write_text('{"found": true, "lines": []}', encoding="utf-8")
    party.rescan = True
    party.wake_refiner.set()
    await c.jusqu_a(lambda: any(q == "mots" for q, _, _, _ in faits), 3)
    await demander(session, "add", songs=[{"id": "RUkkkk00013", "title": "Liste un", "duration": 200},
                                          {"id": "RUllll00014", "title": "Liste deux", "duration": 200}])
    ok = await c.jusqu_a(lambda: prete("RUkkkk00013", "RUllll00014") and sum(1 for q, _, _, _ in faits if q == "mots-fin") >= 2, 10)
    finis = [(v, t) for q, v, t, _ in faits if q == "mots-fin"]
    debut, fin = quand("sep", "RUkkkk00013"), quand("sep-fin", "RUllll00014")
    check(ok and not [v for v, t in finis if debut <= t <= fin],
          "aucun alignement du cache n'aboutit pendant que la liste retire ses voix", [(v, round(t - debut, 2)) for v, t in finis])
    check(any(q == "mots-coupe" for q, _, _, _ in faits) or quand("mots-fin", finis[0][0]) < debut,
          "l'alignement en cours à l'arrivée de la liste lui laisse la place")
    tous = {"RUcache0001", "RUsoiree002", "RUkkkk00013", "RUllll00014"}
    ok = await c.jusqu_a(lambda: {v for q, v, _, _ in faits if q == "mots-fin"} >= tous and party.refining is None, 8)
    check(ok, "la liste finie, ses chansons sont affinées elles aussi, avec le reste du cache", sorted({v for q, v, _, _ in faits if q == "mots-fin"}))

    # Une chanson du cache s'affine ; une chanson de la soirée, prête, attend son tour ; la liste arrive.
    faits.clear()
    party.prep_paused = True
    await demander(session, "clear")
    for vid in ("RUcache0002", "RUsoiree003"):
        (K.CACHE / f"{vid}.mp4").write_bytes(b"clip")
        (K.CACHE / f"{vid}.kara.mp4").write_bytes(b"kara")
        (K.CACHE / f"{vid}.lyrics.json").write_text('{"found": true, "lines": []}', encoding="utf-8")
    party.refined.add("RUsoiree003")      # pas encore de la soirée : le cache ne la prend pas
    party.rescan = True
    party.wake_refiner.set()
    await c.jusqu_a(lambda: party.refining == "RUcache0002", 3)
    party.refined.discard("RUsoiree003")
    party.queue.append(chanson_de_soiree(3, "RUsoiree003", status="ready", stage="ready", step=None, lyrics={"found": True, "lines": []}))
    await demander(session, "add", songs=[{"id": "RUmmmm00015", "title": "Liste trois", "duration": 200}])
    await demander(session, "pause", on=False)
    ok = await c.jusqu_a(lambda: prete("RUmmmm00015") and any(q == "mots-fin" and v == "RUsoiree003" for q, v, _, _ in faits), 8)
    ordre_vu = [(q, v) for q, v, _, _ in faits if q in ("sep", "mots-fin", "mots-coupe")]
    check(ok and quand("sep", "RUmmmm00015") >= quand("mots-fin", "RUsoiree003") and ("mots-coupe", "RUsoiree003") not in ordre_vu,
          "des paroles de la soirée attendent l'alignement : elles passent avant la voix de la liste, sans être interrompues", ordre_vu)
    party.queue.clear()

    sans = K.Party(c.SALLE, c.RELAIS)     # poste sans modèle d'alignement : la tâche n'a jamais démarré
    sans.queue.append(chanson_de_soiree(4, "RUsoiree003", status="ready", stage="ready", step=None, lyrics={"found": True, "lines": []}))
    sans.prep.append({"pid": 1, "id": "RUrrrr00020", "title": "Liste", "mode": "kara", "prep": True, "status": "preparing", "stage": "separate"})
    (K.CACHE / "RUsoiree003.lyrics.json").write_text('{"found": true, "lines": []}', encoding="utf-8")
    check(sans.next_to_refine() == "RUsoiree003" and sans.prep_next("separate") is sans.prep[0],
          "sans alignement mot à mot sur ce poste, la liste n'attend pas des paroles qui ne seront jamais affinées")


async def reprise(session) -> None:
    c.titre("8. redémarrage de l'appli")
    global party
    party.prep_paused = True
    await demander(session, "clear")
    await demander(session, "add", songs=[{"id": "RUnnnn00016", "title": "Prête", "duration": 200}, {"id": "RUoooo00017", "title": "En échec", "duration": 200},
                                          {"id": "RUpppp00018", "title": "En cours", "duration": 200, "artist": "En", "track": "cours"},
                                          {"id": "RUqqqq00019", "title": "En attente", "duration": 200}])
    n, o, p = ligne("RUnnnn00016"), ligne("RUoooo00017"), ligne("RUpppp00018")
    K.mark_ready(n)
    o.update(status="error", stage="error", step="Vidéo indisponible ou protégée : essaie une autre version.")
    p.update(stage="separate", step="retrait de la voix", separating=True, eta=time.time() + 60, info={"duration": 200.0})
    party.save_prep()
    async with session.get(BASE + "/healthz") as r:
        check((await r.json())["prep"] == 2, "/healthz compte ce qui reste à préparer")
    suivante = K.Party(c.SALLE, c.RELAIS)
    suivante.restore_prep()
    vu = {it["id"]: it for it in suivante.prep}
    check([it["id"] for it in suivante.prep] == ["RUnnnn00016", "RUoooo00017", "RUpppp00018", "RUqqqq00019"] and suivante.prep_paused
          and suivante.next_pid == party.next_pid and all(it["prep"] for it in suivante.prep), "liste reprise, dans l'ordre, toujours suspendue")
    check(vu["RUnnnn00016"]["status"] == "ready" and vu["RUoooo00017"]["status"] == "error" and vu["RUoooo00017"]["step"].startswith("Vidéo indisponible"),
          "une chanson prête le reste, un échec garde sa raison")
    check(vu["RUpppp00018"]["stage"] == "download" and vu["RUpppp00018"]["step"] == "en attente" and "separating" not in vu["RUpppp00018"]
          and vu["RUpppp00018"]["hint"] == {"artist": "En", "track": "cours"} and suivante.wake_downloader.is_set(),
          "la chanson interrompue repart du téléchargement, avec ses noms pour les paroles", vu["RUpppp00018"])
    party.prep_file.write_text("{ abîmé", encoding="utf-8")
    cassee = K.Party(c.SALLE, c.RELAIS)
    cassee.restore_prep()
    check(cassee.prep == [] and any("liste de préparation enregistrée illisible" in ln for ln in c.journal), "fichier abîmé : liste vide, et le journal le dit")


async def main() -> None:
    global party
    party = K.Party(c.SALLE, c.RELAIS)
    party.restore_prep()
    app = web.Application()
    app["party"] = party
    app.router.add_get("/healthz", K.healthz)
    app.router.add_get("/preparer", K.prep_page)
    app.router.add_get("/preparer/etat", K.prep_status)
    app.router.add_post("/preparer/chercher", K.prep_search)
    app.router.add_post("/preparer/deezer", K.prep_deezer)
    app.router.add_post("/preparer/liste", K.prep_change)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    taches = [asyncio.create_task(f(party)) for f in (K.downloader, K.separator, K.refiner)]
    try:
        async with aiohttp.ClientSession() as session:
            for partie in (gardes, recherche, ajout, ordre, youtube, echecs, paroles, reprise):
                await partie(session)
    finally:
        for t in taches:
            t.cancel()
        await asyncio.gather(*taches, return_exceptions=True)
        morts = [t for t in taches if not t.cancelled() and t.exception()]
        check(not morts, "aucune tâche de l'appli ne s'est arrêtée sur une erreur", [repr(t.exception()) for t in morts])
        await runner.cleanup()


asyncio.run(main())
c.bilan()
