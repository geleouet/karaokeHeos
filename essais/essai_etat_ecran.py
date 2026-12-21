"""L'état envoyé aux écrans et aux téléphones (Party.tv_state, phone_state), et la file enregistrée puis reprise.

Vérifie, sur des fichiers vides posés dans un cache d'essai : le fichier sur lequel une chanson démarre (voix
moyenne pour une chanson traitée, voix d'origine pour une chanson gardée telle quelle, version karaoké quand
le fichier à 35 % manque), les trois niveaux de voix de la TV, le réglage de voix de l'écran Chrome, le son
seul et l'image fixe, la lecture directe ; que tout fichier annoncé est de ceux que l'appli sert ; la ligne
d'état et le compte à rebours des téléphones ; la file enregistrée et sa reprise au redémarrage.
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

K = c.appli("karaoke")
P = c.appli("processing")
MID = K.MID_PCT
T, G, N, E = "essaiEtat0T", "essaiEtat0G", "essaiEtat0N", "essaiEtat0E"   # traitée ; sans fichier à 35 % ; nue ; lecture directe


def poser(vid: str, *suffixes: str) -> None:
    for s in suffixes:
        (K.CACHE / f"{vid}{s}").write_bytes(b"")


def chanson(qid: int, vid: str, mode: str, **plus) -> dict:
    return {"qid": qid, "id": vid, "title": f"Chanson d'essai {qid}", "mode": mode, "duration": 200, "by": "Essai", "uid": "u-essai",
            "status": "ready", "stage": "ready", "step": None, "info": {}, "lyrics": {"found": False, "lines": [], "offset": 0.0}, **plus}


def medias(etat) -> list[str]:
    """Tous les fichiers /media/… cités dans un état."""
    if isinstance(etat, dict):
        return [m for v in etat.values() for m in medias(v)]
    if isinstance(etat, list):
        return [m for v in etat for m in medias(v)]
    return [etat] if isinstance(etat, str) and etat.startswith("/media/") else []


poser(T, ".mp4", ".kara.mp4", f".v{MID}.mp4", ".m4a", ".kara.m4a", ".voice.m4a", ".jpg")
poser(G, ".mp4", ".kara.mp4", ".kara.m4a", ".voice.m4a")
poser(N, ".mp4")
party = K.Party(c.SALLE, c.RELAIS)
cites = []


def joue(vid: str, mode: str) -> dict:
    party.now = chanson(1, vid, mode)
    etat = party.tv_state()
    cites.extend(medias(etat))
    return etat["now"]


c.titre("1. le fichier sur lequel la chanson démarre")
n = joue(T, "kara")
c.verifier(n["src"] == f"/media/{T}.v{MID}.mp4", "chanson traitée : démarre sur le fichier à 35 % de voix (la touche verte de la TV)", n["src"])
c.verifier([(v["pct"], v["src"]) for v in n.get("voices", [])]
           == [(round(P.GUIDE_VOICE * 100), f"/media/{T}.kara.mp4"), (MID, f"/media/{T}.v{MID}.mp4"), (100, f"/media/{T}.mp4")],
           "… qui est le 2e des trois niveaux de voix de la TV, du plus faible au plus fort", n.get("voices"))
c.verifier(n.get("voice") == {"kara": f"/media/{T}.kara.m4a", "only": f"/media/{T}.voice.m4a", "guide": P.GUIDE_VOICE, "level": 0,
                              "start": P.MID_VOICE}, "… et l'écran Chrome part du même niveau, en mélangeant version karaoké et voix seule", n.get("voice"))
c.verifier(n.get("audio") == f"/media/{T}.kara.m4a" and n.get("poster") == f"/media/{T}.jpg", "son seul et image fixe annoncés (pour la TV)", n)
c.verifier(n["lyrics"] == {"found": False, "lines": [], "offset": 0.0} and n["qid"] == 1 and n["mode"] == "kara", "paroles et numéro de la chanson joints")
n = joue(T, "asis")
c.verifier(n["src"] == f"/media/{T}.mp4" and n["voice"]["start"] == 1 and n["voice"]["level"] == 1 and n.get("audio") == f"/media/{T}.m4a",
           "chanson gardée avec sa voix : démarre sur le clip, voix d'origine", n)
n = joue(G, "kara")
c.verifier(n["src"] == f"/media/{G}.kara.mp4" and "voices" not in n and n["voice"]["start"] == P.GUIDE_VOICE and "poster" not in n,
           "chanson traitée sans fichier à 35 % : démarre sur la version karaoké, pas de niveaux de voix pour la TV", n)
n = joue(N, "kara")
c.verifier(n["src"] == f"/media/{N}.kara.mp4" and not {"audio", "poster", "voice", "voices"} & set(n), "sans fichiers annexes : rien d'autre n'est annoncé", n)
party.now = chanson(1, E, "embed", lyrics={"found": True, "lines": []})
etat = party.tv_state()
n = etat["now"]
c.verifier(n.get("embed") == E and "src" not in n and n["lyrics"] == {"found": True, "lines": []} and medias(etat) == [],
           "lecture directe : l'identifiant de la vidéo, aucun fichier", n)
refuses = [m for m in cites if not K.MEDIA_NAME.match(m[len("/media/"):])]
c.verifier(len(cites) >= 12 and not refuses, f"les {len(cites)} fichiers annoncés sont tous de ceux que l'appli sert", refuses)
page = K.STATIC / "tv.html"
c.verifier(etat["t"] == "state" and etat["room"] == c.SALLE and etat["url"] == f"http://{c.RELAIS}/{c.SALLE}" and etat["relay"] is False
           and etat["ver"] == int(page.stat().st_mtime) and etat["listen"] is None,
           "le reste de l'état : salle, adresse à rejoindre, relais non joint, version de la page, pas de mode écoute",
           {k: etat[k] for k in ("t", "room", "url", "relay", "ver", "listen")})

c.titre("2. la file vue des téléphones")
party.now = None
vide = party.phone_state()
socle = ("t", "now", "queue", "line", "amp")
plus = {k: v for k, v in vide.items() if k not in socle}
c.verifier(party.status_line() == "" and {k: vide.get(k, "absent") for k in socle} == {"t": "state", "now": None, "queue": [],
                                                                                         "line": "", "amp": None},
           "file vide : rien à dire, pas d'ampli", vide)
# L'appli qui prend les réglages depuis le téléphone annonce aussi l'écran qui a la main, le nombre de chansons
# prêtes et si l'écran prend ces réglages (essai telephones) ; celle d'avant n'a que le socle.
c.verifier(plus in ({}, {"screen": None, "ready": 0, "ctl": False}), "… et rien d'autre que ce qui est prévu", plus)
a = chanson(2, T, "kara", status="preparing", stage="download", step="téléchargement", eta=time.time() + 130)
b = chanson(3, G, "kara", status="preparing", stage="separate", step="en attente du retrait de la voix", by="Autre")
d = chanson(4, N, "kara", status="preparing", stage="separate", step="en attente du retrait de la voix")
e = chanson(5, T, "asis", title="Prête", by="Tiers")
party.queue = [a, b, d, e]
ia, ib, id_, ie = (party._item(x) for x in party.queue)
c.verifier(set(ia) - {"id"} == {"qid", "title", "by", "uid", "status", "step", "mode", "duration", "eta_in"} and 125 <= ia["eta_in"] <= 130
           and ia.get("id", a["id"]) == a["id"],
           "une chanson de la file : ses champs (dont l'identifiant de la vidéo, quand l'appli le donne), et le temps restant annoncé", ia)
c.verifier(ib["step"] == "en attente du retrait de la voix" and id_["step"] == "en attente du retrait de la voix (1 avant)"
           and ib["eta_in"] is None and ie["eta_in"] is None, "attente du retrait de la voix : le rang dans cette attente", (ib, id_))
c.verifier(party.status_line() == "En préparation : Chanson d'essai 2 pour Essai : téléchargement, prête dans ~2 min (+2 en préparation)",
           "ligne d'état : ce qui se prépare, pour qui, dans combien de temps", party.status_line())
a["eta"] = time.time() + 20
c.verifier(party.status_line() == "En préparation : Chanson d'essai 2 pour Essai : téléchargement, presque prête (+2 en préparation)",
           "moins d'une minute : « presque prête »", party.status_line())
b["separating"] = True
b["step"] = "retrait de la voix"
c.verifier(party._item(b)["step"] == "retrait de la voix" and party._item(d)["step"] == "en attente du retrait de la voix (1 avant)",
           "la chanson dont la voix est en cours de retrait montre son étape, la suivante la compte toujours devant elle",
           (party._item(b)["step"], party._item(d)["step"]))
party.queue = [e]
c.verifier(party.status_line() == "Ensuite : Prête (Tiers)", "rien ne se prépare : la prochaine chanson prête", party.status_line())
party.now = chanson(1, T, "kara")
ph = party.phone_state()
c.verifier(ph["now"]["qid"] == 1 and [q["qid"] for q in ph["queue"]] == [5] and "src" not in ph["now"] and "lyrics" not in ph["now"],
           "les téléphones reçoivent la chanson en cours et la file, sans fichiers ni paroles", ph)

c.titre("3. file enregistrée, puis reprise au redémarrage")
party.now = chanson(1, T, "kara", lyrics={"found": True, "lines": [{"t": 1.0, "end": 2.0, "text": "ligne inventee"}], "offset": 0.0})
party.queue = [chanson(5, G, "kara"), chanson(6, N, "kara", status="preparing", stage="separate", step="retrait de la voix", eta=1.0, separating=True),
               chanson(7, E, "embed", status="preparing", stage="download"), chanson(8, T, "asis", hint={"artist": "A", "track": "B"})]
party.next_qid = 9
party.tv_had = True
party.save()
fichier = K.CACHE / f"file-attente.{c.SALLE}.json"
data = json.loads(fichier.read_text(encoding="utf-8"))
c.verifier(party.queue_file == fichier and data["room"] == c.SALLE and data["screen"] == "tv" and data["next_qid"] == 9
           and data["now"]["id"] == T and [q["qid"] for q in data["queue"]] == [5, 6, 7, 8]
           and all(set(q) == set(K.SAVED) for q in [data["now"], *data["queue"]]),
           "enregistrée dans le cache : salle, écran qui avait la main, chanson en cours, file ; ni échéance ni état passager", data)
p2 = K.Party(c.SALLE, c.RELAIS)
p2.restore()
c.verifier([(q["qid"], q["id"], q["status"], q["stage"]) for q in p2.queue]
           == [(1, T, "ready", "ready"), (5, G, "ready", "ready"), (6, N, "preparing", "download"), (7, E, "preparing", "download"), (8, T, "ready", "ready")],
           "reprise : la chanson qui jouait revient en tête, les chansons prêtes le restent, les préparations repartent du téléchargement",
           [(q["qid"], q["id"], q["status"], q["stage"]) for q in p2.queue])
c.verifier(p2.resumed == T and p2.now is None and p2.next_qid == 9 and p2.wake_downloader.is_set() and p2.queue[0]["lyrics"]["found"] is True,
           "… la chanson reprise est signalée (ses fichiers ne seront pas remplacés), les numéros continuent, les paroles sont gardées")
c.verifier(p2.queue[2]["step"] == "reprise" and p2.queue[3]["mode"] == "asis" and p2.queue[4]["hint"] == {"artist": "A", "track": "B"},
           "… une lecture directe pas encore prête redevient un téléchargement ; l'indication d'artiste et de titre est gardée")
c.verifier(p2.tv_had and p2.tv_hold > time.monotonic(), "… et l'appli de la TV, qui avait la main, est attendue avant de la donner à un autre écran")
data["screen"] = "pc"
data["queue"] += [{"qid": "9", "id": T, "uid": "u", "mode": "kara"}, {"qid": 10, "id": "../secret", "uid": "u", "mode": "kara"},
                  {"qid": 11, "id": T, "uid": "", "mode": "kara"}, {"qid": 12, "id": T, "uid": "u", "mode": "autre"},
                  {"qid": 13, "id": T, "uid": "u", "mode": "kara", "title": 5, "by": None, "status": "ready"}]
fichier.write_text(json.dumps(data), encoding="utf-8")
p3 = K.Party(c.SALLE, c.RELAIS)
p3.restore()
c.verifier([q["qid"] for q in p3.queue] == [1, 5, 6, 7, 8, 13] and p3.queue[-1]["title"] == T and p3.queue[-1]["by"] == "?" and p3.next_qid == 14
           and not p3.tv_had and p3.tv_hold == 0.0,
           "fichier retouché : les entrées invalides (numéro, identifiant, personne, mode) sont écartées, titre et nom manquants remplacés",
           [(q["qid"], q.get("title"), q.get("by")) for q in p3.queue])
for quoi, contenu in (("d'une autre salle", {**data, "room": "YYYY"}), ("vieux de plus de 3 h", {**data, "at": time.time() - 3 * 3600 - 60})):
    fichier.write_text(json.dumps(contenu), encoding="utf-8")
    p4 = K.Party(c.SALLE, c.RELAIS)
    p4.restore()
    c.verifier(p4.queue == [] and p4.resumed is None and not p4.wake_downloader.is_set(), f"fichier {quoi} : rien n'est repris")
fichier.write_text("{ ceci n'est pas du JSON", encoding="utf-8")
p5 = K.Party(c.SALLE, c.RELAIS)
p5.restore()
fichier.unlink()
p6 = K.Party(c.SALLE, c.RELAIS)
p6.restore()
c.verifier(p5.queue == [] and p6.queue == [] and sum("illisible" in ln for ln in c.journal) == 1,
           "fichier abîmé : file vide, et c'est noté au journal ; fichier absent : file vide, sans un mot")

c.bilan()
