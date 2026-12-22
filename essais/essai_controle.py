"""Le contrôle à l'oreille des fiches de paroles (ear_check, ear_settle, ear_verify, karaoke.hearer), sans modèle
ni serveur : ce que le modèle d'alignement « entend » est fabriqué, la transcription aussi, les paroles sont
inventées.

Une chanson d'essai de quatre couplets de quatre lignes. Vérifie ce que le contrôle fait d'une fiche juste
(confirmée, un calage qui se disait douteux ne l'est plus), de la fiche d'une autre chanson (remplacée par la
transcription si le modèle d'alignement ne la suit pas non plus, laissée sinon), d'un couplet affiché 9 s trop
tard (déplacé, sauf si le modèle d'alignement y perd des lignes : le calage est alors annoncé douteux), d'un
chant que l'oreille date trop tôt (l'avance est mesurée et retranchée), d'un clip plus court que la version de
la fiche (lignes retirées), d'un couplet chanté absent de la fiche (ajouté, sauf si le modèle d'alignement ne
l'entend pas : une transcription invente parfois), d'une fin de fiche qui est celle d'une autre version
(remplacée par ce qui s'entend), d'un final décalé dont l'oreille n'entend que des bribes (déplacé d'un bloc),
d'une suite entière décalée dans une chanson qui se répète (déplacée quand même, sauf par-dessus des lignes que
le modèle d'alignement suit), des lignes d'un passage déplacé que l'oreille n'a pas entendues (les reprises de la
voix les posent quand quatre s'accordent), de lignes que le modèle d'alignement suivait par hasard là où le
passage s'affichait (elles ne retiennent pas son déplacement), d'une transcription qui ne déclare aucune
correction de ses temps, et tout ce qui doit ne rien changer : paroles à l'estime, trop peu de mots entendus,
contrôle coupé dans calcul.txt, serveur pris. Puis la suite de la chaîne : l'alignement mot à mot ne défait pas
ce que l'oreille a réglé, ni ce que l'alignement libre avait réglé avant elle ; dans l'appli, chaque chanson de
la soirée est contrôlée une fois, celle qui joue reçoit ses paroles corrigées avec un mot, et une chanson que le
serveur ne rend pas n'est pas redemandée sans fin. Enfin les fiches du cache, hors soirée : contrôlées quand rien
ne presse (la soirée d'abord, puis les chansons de la liste de préparation, puis le reste), jamais pendant qu'une
chanson se télécharge, attend le retrait de sa voix ou son alignement mot à mot, abandonnées dès qu'une chanson
arrive, rendues à la chanson qui entre dans la file pendant son contrôle, et le cache relu quand il a changé.
"""

import asyncio
import copy
import json
import sys
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import numpy as np  # noqa: E402

P = c.appli("processing")
K = c.appli("karaoke")

DUREE = 130.0
# Paroles inventées pour l'essai : quatre couplets de quatre lignes, une ligne toutes les 5 s.
TEXTES = ["le banc est vert", "la table est mise", "le chat dort bien", "la porte est close",
          "un train passe loin", "le vent tourne vite", "la lampe brille fort", "le pain sent bon",
          "mon velo roule seul", "ta montre sonne midi", "son chien court devant", "nos voisins chantent faux",
          "ce soir on danse", "demain on range tout", "la nuit sera longue", "le jour viendra tard"]
DEBUTS = [8.0 + 32 * (i // 4) + 5 * (i % 4) for i in range(16)]
# le texte d'une AUTRE chanson : aucun mot, presque aucune lettre en commun
AUTRES = [" ".join(["fgj", "kqw", "xyz"][(i + k) % 3] + "fgjkqwxyz"[i % 9] + "jqx"[i // 9] for k in range(3)) for i in range(16)]
LETTRE, RIEN, ENTRE_MOTS = 3, 1, 10   # en tranches de 20 ms, comme dans essai_mots
SUR = 0.95


def chante(lignes) -> tuple[np.ndarray, dict[int, dict]]:
    """Ce qu'un modèle d'alignement sans défaut entendrait si ces lignes — {numéro: instant du début} ou une liste
    de numéros, chantés alors à DEBUTS — l'étaient : (émissions, vérité par ligne : début de chaque mot, dernière
    lettre)."""
    quand = lignes if isinstance(lignes, dict) else {i: DEBUTS[i] for i in lignes}
    e = np.full((int(DUREE * P.WORD_RATE), len(P.WORD_LABELS)), np.log(0.10 / 27), np.float32)
    e[:, 0] = np.log(0.90)
    vrai = {}
    for i, debut in quand.items():
        g = int(round(debut * P.WORD_RATE))
        mots = []
        for mot in TEXTES[i].split():
            mots.append(round(g / P.WORD_RATE, 2))
            for lettre in P.romanize(mot):
                e[g:g + LETTRE] = np.log(0.02 / 26)
                e[g:g + LETTRE, 0] = np.log(0.03)
                e[g:g + LETTRE, P.WORD_INDEX[lettre]] = np.log(SUR)
                g += LETTRE + RIEN
            g += ENTRE_MOTS - RIEN
        vrai[i] = {"w": mots, "last": round((g - ENTRE_MOTS - 1) / P.WORD_RATE, 2)}
    return e.astype(np.float16), vrai


EMIS, VRAI = chante(range(16))


def entendu(lignes=range(16), mots: int | dict = 4, en_plus=(), vrai: dict | None = None, avance: float = 0.0,
            brut: bool = False) -> dict:
    """La transcription que rendrait le serveur de calcul : un segment par ligne chantée, ses mots datés.
    `mots` : nombre de mots entendus dans les lignes des deux derniers couplets (des bribes), ou {ligne: nombre
    de mots entendus} (0 : la ligne n'est pas entendue du tout) ; `en_plus` : (instant, texte) que la
    transcription « entend » sans que personne le chante ; `vrai` : où chaque ligne est chantée (celle de
    chante(), par défaut la chanson telle que la fiche juste la donne) ; `avance` : ce dont cette transcription
    date le chant trop tôt (une voix aux attaques douces). Comme le serveur d'aujourd'hui, elle dit avoir déjà
    retardé ses mots (`word_shift`) ; `brut` : celle d'un serveur plus ancien, qui date tous les mots HEARD_EARLY
    trop tôt sans rien en dire — à heard_lines de le corriger."""
    segments = []
    vrai = vrai or VRAI
    tot = avance + (P.HEARD_EARLY if brut else 0.0)
    for i in lignes:
        w, texte = [round(x - tot, 2) for x in vrai[i]["w"]], TEXTES[i].split()
        n = mots.get(i, 4) if isinstance(mots, dict) else 4 if i < 8 else mots
        if not n:
            continue
        fins = w[1:] + [round(vrai[i]["last"] + 0.06 - tot, 2)]
        segments.append({"start": w[0], "end": fins[n - 1], "text": " " + " ".join(texte[:n]),
                         "words": [{"word": " " + texte[k], "start": w[k], "end": fins[k], "probability": 0.9} for k in range(n)]})
    for t, texte in en_plus:
        mots_ = texte.split()
        segments.append({"start": t, "end": t + 1.6, "text": " " + texte,
                         "words": [{"word": " " + m, "start": t + 0.4 * k, "end": t + 0.4 * k + 0.3, "probability": 0.9}
                                   for k, m in enumerate(mots_)]})
    return {"language": "fr", "language_probability": 0.98, "duration": DUREE, "model": "essai",
            "segments": sorted(segments, key=lambda s: s["start"]), **({} if brut else {"word_shift": P.HEARD_EARLY})}


def masque(lignes=range(16), en_plus=(), vrai: dict | None = None) -> np.ndarray:
    """Le masque « quelqu'un chante » : vrai pendant chaque ligne chantée (et là où la transcription invente, ou
    là où chante un chœur que ni elle ni le modèle d'alignement ne suivent : `en_plus`, (instant, …)). La voix y
    reprend à la tranche du début de la ligne, comme dans un vrai masque (mesuré : 0,06 s avant, en médiane)."""
    vrai = vrai or VRAI
    m = np.zeros(int(DUREE / P.HOP), bool)
    for a, b in [(vrai[i]["w"][0], vrai[i]["last"]) for i in lignes] + [(t, t + 1.6) for t, _ in en_plus]:
        m[int(a / P.HOP + 1e-6): int((b + 0.5) / P.HOP)] = True
    return m


def affinee(i: int) -> dict:
    """Une ligne de la fiche telle que l'alignement mot à mot l'a laissée : sur la voix, avec ses temps de mots."""
    return {"t": VRAI[i]["w"][0], "end": round(VRAI[i]["last"] + 0.3, 2), "text": TEXTES[i], "w": list(VRAI[i]["w"]), "p": SUR}


def brute(i: int, decalage: float = 0.0, texte: str | None = None) -> dict:
    """Une ligne que l'alignement mot à mot n'a pas suivie : au temps de la fiche, sans temps de mots."""
    t = round(DEBUTS[i] + decalage, 2)
    return {"t": t, "end": round(t + 3.0, 2), "text": texte or TEXTES[i]}


def fiche(lines: list[dict], **champs) -> dict:
    suivies = sum("p" in ln for ln in lines)
    return {"found": True, "artist": "Groupe Essai", "track": "La Chanson du banc", "lrclib": 7, "offset": 0.0, "sure": True,
            "rev": "avant", "words": [suivies, len(lines)], "base": [[ln["t"], ln["end"]] for ln in lines],
            "lines": copy.deepcopy(lines), **champs}


def debuts(lyrics: dict) -> list[float]:
    return [float(ln["t"]) for ln in lyrics["lines"]]


JUSTE = [affinee(i) for i in range(16)]
ROWS = P.heard_lines(entendu(), masque())

c.titre("1. les mots comparés, la plus longue suite commune")
c.verifier(P._ear_words("J'ai dormi, Ёжик — l'ÉTÉ !") == ["j", "ai", "dormi", "ежик", "l", "ete"],
           "mots en minuscules, sans accents ni ponctuation, apostrophe coupée", P._ear_words("J'ai dormi, Ёжик — l'ÉTÉ !"))
flux = P._ear_stream([brute(0), affinee(1)])
c.verifier([x[0] for x in flux] == "le banc est vert la table est mise".split() and flux[0][1] == 8.0 and 8.0 < flux[1][1] < flux[3][1] < 11.0
           and [x[1] for x in flux[4:]] == VRAI[1]["w"] and [x[2] for x in flux] == [0] * 4 + [1] * 4,
           "instant de chaque mot : celui de l'alignement quand il est connu, sinon au prorata des lettres de la ligne", flux)
paires = [(0, 0), (1, 2), (2, 1), (3, 3), (1, 0)]
suite = P._ear_chain(paires)
c.verifier(len(suite) == 3 and set(suite) <= set(paires) and all(a[0] < b[0] and a[1] < b[1] for a, b in zip(suite, suite[1:]))
           and P._ear_chain([]) == [] and P._ear_chain([(5, 5), (5, 6), (6, 5)]) in ([(5, 5)], [(5, 6)], [(6, 5)]),
           "la plus longue suite qui avance dans les deux textes à la fois (un mot ne sert qu'une fois)", suite)

c.titre("2. ear_check : ce que l'oreille dit d'une fiche")
v = P.ear_check(JUSTE, ROWS, masque())
c.verifier(v["said"] == 64 and v["words"] == 64 and v["solid"] == 64 and all(v["placed"]) and all(v["inside"])
           and not v["gaps"] and not v["extra"] and not v["lost"] and v["left"] == 0 and v["mute"] == 0 == v["voiced"],
           "fiche juste : tous les mots entendus s'y retrouvent, les seize lignes sont à leur place, rien d'autre à dire",
           {k: v[k] for k in ("said", "solid", "gaps", "extra", "lost", "left")})
v = P.ear_check([brute(i, texte=AUTRES[i]) for i in range(16)], ROWS, masque())
c.verifier(v["solid"] == 0 and not any(v["placed"]) and not v["gaps"], "fiche d'une autre chanson : rien ne s'y retrouve, aucune ligne à sa place",
           (v["solid"], sum(v["placed"])))
tard = JUSTE[:8] + [brute(i, 9.0) for i in range(8, 12)] + JUSTE[12:]
v = P.ear_check(tard, ROWS, masque())
c.verifier(sum(v["placed"]) == 12 and sorted(v["gaps"]) == [8, 9, 10, 11] and all(-10.5 < g < -8.5 for g in v["gaps"].values())
           and P._ear_moves(tard, v)[0][:2] == (8, 11) and len(P._ear_moves(tard, v)) == 1,
           "3e couplet affiché 9 s trop tard : ses quatre lignes sont entendues ailleurs, 9 s plus tôt, et le passage est à déplacer",
           (v["gaps"], P._ear_moves(tard, v)))
sans = JUSTE[:8] + JUSTE[12:]
v = P.ear_check(sans, ROWS, masque())
c.verifier(v["extra"] == [[8, 9, 10, 11]] and all(v["placed"]) and v["left"] == 16,
           "3e couplet absent de la fiche : un passage de quatre lignes chanté hors fiche, entre deux de ses lignes", v["extra"])
longue = JUSTE + [brute(3, 140.0), brute(7, 150.0)]   # la fiche d'une version plus longue : deux lignes après la fin du clip
v = P.ear_check(longue, ROWS, masque())
c.verifier(v["inside"] == [True] * 16 + [False] * 2 and sum(v["placed"]) == 16 and v["mute"] == 0,
           "fiche plus longue que le clip : les lignes d'après la fin ne s'afficheront pas, elles ne comptent pas", v["inside"][-3:])
ailleurs = JUSTE[:8] + [brute(i, texte=AUTRES[i]) for i in range(8, 16)]
v = P.ear_check(ailleurs, ROWS, masque())
c.verifier(len(v["lost"]) == 1 and (v["lost"][0]["a"], v["lost"][0]["z"]) == (8, 15) and v["lost"][0]["rows"] == list(range(8, 16))
           and v["lost"][0]["said"] == 32 and v["lost"][0]["agree"] == 0.0 and v["solid"] == 32,
           "fin de fiche d'une autre version : un passage de huit lignes que rien ne suit, où l'on entend 32 mots qui n'y sont pas",
           v["lost"])
v = P.ear_check(JUSTE, ROWS, None)
c.verifier(all(v["placed"]) and all(v["inside"]), "sans masque « quelqu'un chante » (vieille chanson du cache) : le contrôle se fait quand même")

# ---------- ear_verify : un fichier de paroles, la transcription donnée par l'essai ----------
c.titre("3. ear_verify : la fiche juste")
dossier = c.TRAVAIL / "controle"
dossier.mkdir()
P.REMOTE_FILE.write_text("http://127.0.0.1:9\n", encoding="utf-8")   # un serveur déclaré ; il n'est jamais joint
serveur = {"rend": entendu(), "appels": []}


def transcrire(wav, language="auto", stop=None):
    """Tient lieu du serveur de calcul : rend la transcription choisie par l'essai (None : serveur pris)."""
    serveur["appels"].append({"langue": language, "stop": stop, "secondes": len(wav) / P.WORD_SR, "chanson": int(round(float(wav[0]) * 100))})
    rendu = serveur["rend"]
    if isinstance(rendu, dict) and "segments" not in rendu:   # une transcription par chanson (karaoke.hearer)
        rendu = rendu.get(serveur["appels"][-1]["chanson"])
    return copy.deepcopy(rendu)


P.remote_transcribe = transcrire


def poser(nom: str, lyrics: dict, emis=EMIS, actif=None, dans: Path = dossier, voix: int = 0) -> Path:
    lyr = dans / f"{nom}.lyrics.json"
    lyr.write_text(json.dumps(lyrics, ensure_ascii=False), encoding="utf-8")
    if emis is not None:
        np.save(lyr.with_suffix(".emis.npy"), emis)
    np.save(lyr.with_suffix(".activity.npy"), masque() if actif is None else actif)
    np.save(lyr.with_suffix(".voice.npy"), np.full(2 * P.WORD_SR, voix / 100, np.float16))   # la voix gardée de la chanson
    return lyr


def controler(lyr: Path, stop=None):
    n0, j0 = len(serveur["appels"]), len(c.journal)
    r = P.ear_verify({"title": "Chanson d'essai"}, lyr.with_name("absent.mp4"), lyr.with_name("absent.kara.mp4"), lyr, stop)
    return r, serveur["appels"][n0:], c.journal[j0:]


def lu(lyr: Path) -> dict:
    """Le fichier de paroles, relu. L'appli le remplace d'un coup pendant que l'essai le relit en boucle : sous
    Windows, l'ouverture peut être refusée l'espace de ce remplacement. On y revient, comme l'appli le fait."""
    for attente in (0.02, 0.05, 0.1, 0.2, None):
        try:
            return json.loads(lyr.read_text(encoding="utf-8"))
        except PermissionError:
            if attente is None:
                raise
            time.sleep(attente)


lyr = poser("juste", fiche(JUSTE, sure=False))
r, appels, dit = controler(lyr)
c.verifier(r is not None and r == lu(lyr) and r["ear"] == {"said": 64, "text": 1.0, "placed": [16, 16]} and r["sure"] is True
           and r["rev"] == "avant" and r["lines"] == JUSTE,
           "fiche juste, calage qui se disait douteux : confirmée (`ear`), le calage devient sûr, rien d'autre ne change", r and r.get("ear"))
c.verifier(len(appels) == 1 and appels[0]["langue"] == "auto" and appels[0]["secondes"] == 2.0 and any("16 ligne(s) sur 16 à leur place" in x for x in dit),
           "une seule transcription demandée, sur la voix gardée de la chanson ; le journal donne le verdict", (appels, dit))
r2, appels, dit = controler(lyr)
c.verifier(r2 == r and not appels, "déjà contrôlée : rendue telle quelle, plus aucune demande")
cyr = fiche([{**ln, "text": "Сегодня вечером мы поём"} for ln in JUSTE])
r, appels, dit = controler(poser("russe", cyr))
c.verifier(appels and appels[0]["langue"] == "ru", "fiche en cyrillique : la transcription est demandée en russe", appels)

c.titre("4. la fiche d'une autre chanson")
faux = [brute(i, texte=AUTRES[i]) for i in range(16)]
lyr = poser("autre", fiche(faux))
r, appels, dit = controler(lyr)
cote = lyr.with_suffix(".fiche.json")
c.verifier(r is not None and r == lu(lyr) and r.get("heard") is True and len(r["lines"]) == 16 and debuts(r) == [VRAI[i]["w"][0] for i in range(16)]
           and r["ear"]["instead"] == {"lrclib": 7, "artist": "Groupe Essai", "track": "La Chanson du banc"} and r["ear"]["text"] == 0.0,
           "ni l'oreille ni le modèle d'alignement ne la retrouvent dans la voix : remplacée par les paroles transcrites",
           r and {k: x for k, x in r.items() if k != "lines"})
c.verifier(cote.exists() and lu(cote)["lines"] == faux and lu(cote)["ear"] == {"aside": True} and lu(cote)["track"] == "La Chanson du banc"
           and any("n'est pas ce qui est chanté" in x for x in dit),
           "la fiche écartée reste à côté ({id}.lyrics.fiche.json), marquée pour ne pas être contrôlée de nouveau si on la remet ; "
           "le journal dit laquelle", cote.exists() and lu(cote).get("ear"))
lyr = poser("autre-suivie", {**fiche(faux), "words": [14, 16]})
r, appels, dit = controler(lyr)
c.verifier(r is not None and "heard" not in r and r["ear"].get("other") is True and r["sure"] is True and r["lines"] == faux
           and not lyr.with_suffix(".fiche.json").exists() and any("reste telle quelle" in x for x in dit),
           "l'oreille ne la retrouve pas mais le modèle d'alignement la suit (transcription ratée ?) : la fiche reste, rien n'est changé",
           r and r.get("ear"))
sans_modele = fiche(faux)
del sans_modele["words"]
r, appels, dit = controler(poser("autre-seule", sans_modele, emis=None))
c.verifier(r is not None and "heard" not in r and r["ear"].get("other") is True and r["sure"] is False,
           "sans modèle d'alignement pour en juger : la fiche reste, mais son calage est annoncé douteux", r and r.get("ear"))

c.titre("5. un couplet affiché 9 s trop tard")
lyr = poser("tard", fiche(tard))
r, appels, dit = controler(lyr)
c.verifier(r is not None and r == lu(lyr) and r["ear"].get("moved", [0])[0] == 4 and -10.5 < r["ear"]["moved"][1] <= r["ear"]["moved"][2] < -8.5
           and debuts(r) == [VRAI[i]["w"][0] for i in range(16)] and r["words"] == [16, 16] and r["sure"] is True and r["rev"] != "avant",
           "ses quatre lignes sont déplacées, puis l'alignement mot à mot les pose sur la voix : les seize lignes sont justes",
           r and (r.get("ear"), debuts(r)[8:12]))
c.verifier(r is not None and r["ear"]["placed"] == [16, 16] and all("w" in ln and "p" in ln for ln in r["lines"]) and "h" not in r["lines"][8]
           and all(abs(b[0] - (DEBUTS[i] + 9)) > 5 for i, b in enumerate(r["base"]) if 8 <= i < 12) and any("4 déplacée(s)" in x for x in dit),
           "chaque ligne a ses temps de mots ; `base` repart des temps déplacés ; le journal le dit", r and r["base"][8:12])
cote = lyr.with_suffix(".fiche.json")
c.verifier(cote.exists() and lu(cote)["lines"] == tard and lu(cote)["ear"] == {"aside": True} and lu(cote)["rev"] == "avant"
           and not (dossier / "juste.lyrics.fiche.json").exists(),
           "la fiche d'avant le contrôle reste à côté dès qu'il y change des lignes (rien à côté d'une fiche confirmée)")
emis_tard, _ = chante({**{i: DEBUTS[i] for i in range(16)}, **{i: DEBUTS[i] + 9 for i in range(8, 12)}})
suivies = copy.deepcopy(tard)
P.apply_words(suivies, P.align_words(emis_tard.astype(np.float32), [dict(ln) for ln in suivies]))
lyr = poser("tard-refuse", fiche(suivies), emis=emis_tard)
r, appels, dit = controler(lyr)
c.verifier(r is not None and "moved" not in r["ear"] and debuts(r) == debuts({"lines": suivies}) and r["rev"] == "avant"
           and r["ear"]["placed"] == [12, 16] and any("laissé(s) en place" in x for x in dit),
           "l'oreille l'entend 9 s plus tôt, mais le modèle d'alignement suit les lignes là où elles sont : rien n'est déplacé",
           r and r.get("ear"))
c.verifier(r is not None and r["ear"].get("far") == 4 and r["sure"] is False
           and any("4 ligne(s) entendue(s) à plus de 3 s de là où elles s'affichent, laissée(s) en place : calage DOUTEUX" in x for x in dit),
           "les deux témoins se contredisent sur un quart de la chanson : le calage est annoncé douteux (`far`), le journal dit pourquoi",
           (r and r.get("ear"), r and r.get("sure")))

# le même couplet revient à la fin de la fiche (version plus longue que le clip) : ce qui s'entend 9 s avant le
# couplet affiché est ce couplet-là, pas sa reprise affichée une minute plus tard
reprise = [{"t": 140.0 + 5 * k, "end": 143.0 + 5 * k, "text": TEXTES[8 + k]} for k in range(4)]
v = P.ear_check(tard + reprise, ROWS, masque())
c.verifier(sorted(v["gaps"]) == [8, 9, 10, 11] and v["inside"][16:] == [False] * 4 and P._ear_moves(tard + reprise, v)[0][:2] == (8, 11),
           "couplet repris plus loin dans la fiche : ce qui s'entend revient à la ligne affichée le plus près", v["gaps"])
r, appels, dit = controler(poser("tard-reprise", fiche(tard + reprise)))
c.verifier(r is not None and r["ear"].get("moved", [0])[0] == 4 and debuts(r)[:16] == [VRAI[i]["w"][0] for i in range(16)]
           and debuts(r)[16:] == [140.0, 145.0, 150.0, 155.0] and r["ear"]["placed"] == [16, 16] and r["words"] == [16, 16],
           "le couplet affiché trop tard est déplacé, sa reprise d'après la fin du clip ne bouge pas", r and (r.get("ear"), r.get("words")))
# l'oreille n'entend bien que deux lignes du couplet en retard, la moitié de la troisième, rien de la quatrième
serveur["rend"] = entendu(mots={10: 2, 11: 0})
v = P.ear_check(tard, P.heard_lines(serveur["rend"], masque()), masque())
c.verifier(sorted(v["gaps"]) == [8, 9] and P._ear_moves(tard, v) and P._ear_moves(tard, v)[0][:2] == (8, 11),
           "deux lignes entendues 9 s plus tôt, une troisième qui le serait à moitié une fois déplacée d'autant : le couplet entier est à déplacer",
           (v["gaps"], P._ear_moves(tard, v)))
r, appels, dit = controler(poser("tard-bribes", fiche(tard)))
c.verifier(r is not None and r["ear"].get("moved", [0])[0] == 4 and debuts(r) == [VRAI[i]["w"][0] for i in range(16)] and r["words"] == [16, 16],
           "il est déplacé, et l'alignement mot à mot pose ses quatre lignes sur la voix", r and (r.get("ear"), debuts(r)[8:12]))
serveur["rend"] = entendu(mots={9: 2, 10: 0, 11: 0})
v = P.ear_check(tard, P.heard_lines(serveur["rend"], masque()), masque())
r, appels, dit = controler(poser("tard-trop-peu", fiche(tard)))
c.verifier(sorted(v["gaps"]) == [8] and not P._ear_moves(tard, v) and r is not None and "moved" not in r["ear"] and r["lines"] == tard,
           "une seule ligne entendue ailleurs, une autre à moitié : pas assez pour déplacer quoi que ce soit", (v["gaps"], r and r.get("ear")))
c.verifier(r is not None and r["ear"].get("far") == 1 and r["sure"] is True and r["ear"]["placed"] == [12, 16],
           "ni pour annoncer le calage douteux : une ligne entendue ailleurs sur seize, c'est noté (`far`), sans plus", r and r.get("ear"))
serveur["rend"] = entendu()
# L'oreille date tout le chant de cette chanson 0,6 s trop tôt (attaques douces, un souffle avant chaque ligne que
# le masque « quelqu'un chante » prend pour du chant) : là où la fiche est confirmée, elle mesure cette avance,
# et la retranche de l'écart du couplet à déplacer — qui se pose à 9 s de là, pas à 9,6 s. (Sans modèle
# d'alignement ici : les lignes déplacées gardent l'instant que l'oreille leur donne, c'est lui qu'on vérifie.)
souffle = np.zeros(int(DUREE / P.HOP), bool)
for i in range(16):
    souffle[int((VRAI[i]["w"][0] - 0.9) / P.HOP): int((VRAI[i]["last"] + 0.5) / P.HOP)] = True
serveur["rend"] = entendu(avance=0.6)
v = P.ear_check(tard, P.heard_lines(serveur["rend"], souffle), souffle)
bloc = P._ear_moves(tard, v, souffle)
c.verifier(abs(v["early"] + 0.6) < 0.05 and sorted(v["gaps"]) == [8, 9, 10, 11] and all(-9.8 < g < -9.4 for g in v["heads"].values())
           and len(bloc) == 1 and bloc[0][:2] == (8, 11) and abs(bloc[0][2] + 9.0) < 0.1,
           "chant daté 0,6 s trop tôt par l'oreille : l'avance se lit sur les lignes confirmées (`early`), le couplet entendu "
           "9,6 s plus tôt est à déplacer de 9 s", (v["early"], v["heads"], bloc))
r, appels, dit = controler(poser("tard-avance", fiche(tard), emis=None, actif=souffle))
c.verifier(r is not None and r["ear"].get("moved", [0])[0] == 4 and all(abs(debuts(r)[i] - VRAI[i]["w"][0]) <= 0.1 for i in range(8, 12))
           and debuts(r)[:8] + debuts(r)[12:] == [VRAI[i]["w"][0] for i in (*range(8), *range(12, 16))] and r["ear"]["placed"] == [16, 16],
           "les quatre lignes se posent là où elles sont chantées, à 0,1 s près", r and (r.get("ear"), debuts(r)[8:12]))
serveur["rend"] = entendu()
# 2 s de retard seulement : l'oreille ne date pas assez finement pour en juger (EAR_FAR), rien ne bouge
peu_tard = JUSTE[:8] + [brute(i, 2.0) for i in range(8, 12)] + JUSTE[12:]
v = P.ear_check(peu_tard, ROWS, masque())
r, appels, dit = controler(poser("tard-de-peu", fiche(peu_tard)))
c.verifier(sorted(v["gaps"]) == [8, 9, 10, 11] and all(-3 < g < -1.5 for g in v["gaps"].values()) and not P._ear_moves(peu_tard, v, masque())
           and r is not None and "moved" not in r["ear"] and r["lines"] == peu_tard and r["ear"]["placed"] == [12, 16] and r["sure"] is True
           and not (dossier / "tard-de-peu.lyrics.fiche.json").exists(),
           "couplet affiché 2 s trop tard : entendu ailleurs, mais de trop peu pour que l'oreille en décide ; la fiche reste telle quelle",
           (v["gaps"], r and r.get("ear")))

c.titre("5 bis. le clip est plus court que la version de la fiche")
# Le clip n'a pas le 3e couplet : le 4e s'y chante 32 s plus tôt, là où la fiche affiche le 3e.
ici = [*range(8), *range(12, 16)]
emis_court, vrai_court = chante({**{i: DEBUTS[i] for i in range(8)}, **{i: DEBUTS[i] - 32 for i in range(12, 16)}})
court = JUSTE[:8] + [brute(i) for i in range(8, 16)]
serveur["rend"] = entendu(ici, vrai=vrai_court)
actif = masque(ici, vrai=vrai_court)
v = P.ear_check(court, P.heard_lines(serveur["rend"], actif), actif)
c.verifier(len(v["lost"]) == 1 and (v["lost"][0]["a"], v["lost"][0]["z"], v["lost"][0]["first"]) == (8, 15, 12) and v["lost"][0]["agree"] == 1.0
           and -32.5 < v["lost"][0]["gap"] < -31.5 and P._ear_moves(court, v, actif) == [(12, 15, v["lost"][0]["gap"], [8, 9, 10, 11])],
           "un couplet de la fiche n'est pas chanté, le suivant s'entend à sa place : celui-ci est à déplacer, celui-là à retirer",
           (v["lost"], P._ear_moves(court, v, actif)))
lyr = poser("court", fiche(court), emis=emis_court, actif=actif)
r, appels, dit = controler(lyr)
c.verifier(r is not None and r == lu(lyr) and r["ear"].get("moved") == [4, -32.0, -32.0] and r["ear"].get("dropped") == 4 and len(r["lines"]) == 12
           and [ln["text"] for ln in r["lines"]] == [TEXTES[i] for i in ici] and debuts(r) == [vrai_court[i]["w"][0] for i in ici]
           and r["words"] == [12, 12] and r["ear"]["placed"] == [12, 12] and r["sure"] is True,
           "les quatre lignes que le clip ne chante pas sont retirées, le couplet suivant prend leur place et l'alignement mot à mot le pose sur la voix",
           r and (r.get("ear"), r.get("words"), debuts(r)[8:]))
c.verifier(lu(lyr.with_suffix(".fiche.json"))["lines"] == court and any("4 ligne(s) de la fiche que ce clip ne chante pas, retirée(s)" in x for x in dit),
           "la fiche entière reste à côté, le journal dit ce qui a été retiré", dit)
# Même transcription sur la fiche juste, que le modèle d'alignement suit de bout en bout : le 3e couplet est donc
# bien chanté là où il s'affiche, quoi qu'en dise l'oreille. Rien n'est posé par-dessus, rien n'est retiré.
v = P.ear_check(JUSTE, P.heard_lines(serveur["rend"], masque()), masque())
r, appels, dit = controler(poser("court-suivi", fiche(JUSTE)))
c.verifier(sorted(v["gaps"]) == [12, 13, 14, 15] and not v["lost"] and not P._ear_moves(JUSTE, v, masque()) and r is not None
           and "moved" not in r["ear"] and "dropped" not in r["ear"] and r["lines"] == JUSTE and r["ear"]["placed"] == [8, 16],
           "l'oreille entend le dernier couplet là où s'affiche le 3e, mais le modèle d'alignement suit celui-ci : rien n'est posé par-dessus",
           (v["gaps"], P._ear_moves(JUSTE, v, masque()), r and r.get("ear")))
# Une ligne de la fiche que le clip ne chante pas, et le couplet qui la suit affiché 5 s trop tard.
serveur["rend"] = entendu()
intruse = {"t": 72.0, "end": 75.0, "text": AUTRES[0]}
avec = JUSTE[:8] + [intruse] + [brute(i, 5.0) for i in range(8, 12)] + JUSTE[12:]
v = P.ear_check(avec, ROWS, masque())
c.verifier(sorted(v["gaps"]) == [9, 10, 11, 12] and not v["lost"] and P._ear_moves(avec, v, masque()) == [(9, 12, -5.0, [8])],
           "une ligne de trop devant un couplet affiché 5 s trop tard : le couplet est à déplacer, la ligne sur laquelle il vient se poser à retirer",
           (v["gaps"], P._ear_moves(avec, v, masque())))
r, appels, dit = controler(poser("intruse", fiche(avec)))
c.verifier(r is not None and r["ear"].get("moved") == [4, -5.0, -5.0] and r["ear"].get("dropped") == 1 and [ln["text"] for ln in r["lines"]] == TEXTES
           and debuts(r) == [VRAI[i]["w"][0] for i in range(16)] and r["words"] == [16, 16] and r["ear"]["placed"] == [16, 16],
           "la ligne de trop est retirée, le couplet déplacé : les seize lignes de la chanson, toutes à leur place", r and (r.get("ear"), r.get("words")))
# Un refrain repris trois fois dans la fiche, deux fois dans le clip (un chœur : ni l'oreille ni le modèle d'alignement
# ne le suivent, mais on y chante), puis le dernier couplet, chanté 20 s plus tôt que la fiche ne l'affiche.
ici = [0, 1, 2, 3, 12, 13, 14, 15]
emis_refrain, vrai_refrain = chante({**{i: DEBUTS[i] for i in range(4)}, **{12 + k: 80.0 + 5 * k for k in range(4)}})
refrains = [{"t": t0 + 5.0 * k, "end": t0 + 5.0 * k + 3.0, "text": TEXTES[4 + k]} for t0 in (40.0, 60.0, 80.0) for k in range(4)]
fiche_refrains = JUSTE[:4] + refrains + [{"t": 100.0 + 5 * k, "end": 103.0 + 5 * k, "text": TEXTES[12 + k]} for k in range(4)]
choeur = [(t0 + 5.0 * k, "") for t0 in (40.0, 60.0) for k in range(4)]   # le chœur chante le refrain deux fois
serveur["rend"] = entendu(ici, vrai=vrai_refrain)
actif = masque(ici, choeur, vrai_refrain)
v = P.ear_check(fiche_refrains, P.heard_lines(serveur["rend"], actif), actif)
bloc = P._ear_moves(fiche_refrains, v, actif)
c.verifier(len(v["lost"]) == 1 and (v["lost"][0]["a"], v["lost"][0]["z"], v["lost"][0]["first"]) == (4, 19, 16)
           and len(bloc) == 1 and bloc[0][:2] == (8, 19) and -20.5 < bloc[0][2] < -19.5 and bloc[0][3] == [4, 5, 6, 7],
           "un refrain de moins dans le clip : les reprises du refrain suivent le dernier couplet tant qu'on chante là où elles arrivent, "
           "celle qui tomberait dans le silence est à retirer", (v["lost"], bloc))
lyr = poser("refrain", fiche(fiche_refrains), emis=emis_refrain, actif=actif)
r, appels, dit = controler(lyr)
c.verifier(r is not None and r["ear"].get("moved") == [12, -20.0, -20.0] and r["ear"].get("dropped") == 4 and len(r["lines"]) == 16
           and [ln["text"] for ln in r["lines"]] == TEXTES[:8] + TEXTES[4:8] + TEXTES[12:]
           and debuts(r) == DEBUTS[:4] + [40.0, 45.0, 50.0, 55.0, 60.0, 65.0, 70.0, 75.0, 80.0, 85.0, 90.0, 95.0],
           "une reprise du refrain est retirée, les deux autres se posent là où le chœur chante, le dernier couplet là où il est chanté",
           r and (r.get("ear"), debuts(r)[4:]))
c.verifier(r is not None and r["words"] == [8, 16] and r["ear"]["placed"] == [8, 16] and r["sure"] is True and "lost" not in r["ear"]
           and all("p" in ln for ln in r["lines"][12:]) and not any("p" in ln for ln in r["lines"][4:12]),
           "le modèle d'alignement suit le couplet déplacé ; le chœur, que personne ne suit, ne rend pas le calage douteux",
           r and (r.get("words"), r.get("ear"), r.get("sure")))
# La fiche d'une version longue, dont chaque ligne du dernier couplet porte sa phrase deux fois (la voix, puis le
# chœur) : après le 2e couplet, six lignes que le clip ne chante pas, puis ce dernier couplet — affiché après la
# fin du clip (100 s), chanté une fois par ligne là où s'affichent les six lignes. Aucune de ses lignes n'est
# assez entendue pour être retrouvée seule, et le texte des six lignes n'est pas celui qu'on entend à cet
# endroit : c'est la suite de la fiche qu'il faut y reconnaître (_ear_vote), pas « un autre texte ».
ici = [*range(8), *range(12, 16)]
fin = 100.0
double = [{"t": DEBUTS[i], "end": DEBUTS[i] + 4.5, "text": TEXTES[i] + " " + TEXTES[i]} for i in range(12, 16)]
saut = (JUSTE[:8] + [brute(i) for i in range(8, 12)]
        + [{"t": 92.0, "end": 95.0, "text": AUTRES[0]}, {"t": 96.0, "end": 98.5, "text": AUTRES[1]}] + double)
serveur["rend"] = entendu(ici, vrai=vrai_court)
actif = masque(ici, vrai=vrai_court)[: int(fin / P.HOP)]
emis_saut = emis_court[: int(fin * P.WORD_RATE)]
v = P.ear_check(saut, P.heard_lines(serveur["rend"], actif), actif)
perdu = v["lost"][0] if v["lost"] else {}
c.verifier(v["inside"] == [True] * 14 + [False] * 4 and not v["gaps"] and len(v["lost"]) == 1 and (perdu["a"], perdu["z"]) == (8, 13)
           and perdu["same"] == 0.0 and perdu["agree"] == 1.0 and perdu["tight"] == 1.0 and perdu["match"] == 16 and perdu["first"] == 14
           and -32.5 < perdu["gap"] < -31.5,
           "passage perdu dont le texte n'est pas celui qu'on entend : les mots entendus votent pour la suite de la fiche, 32 s plus tôt",
           (v["gaps"], {k: x for k, x in perdu.items() if k != "rows"}))
c.verifier(P._ear_moves(saut, v, actif) == [(14, 17, perdu.get("gap"), [8, 9, 10, 11, 12, 13])],
           "la fin de la fiche est à déplacer, les six lignes que le clip saute à retirer", P._ear_moves(saut, v, actif))
lyr = poser("saut", fiche(saut), emis=emis_saut, actif=actif)
r, appels, dit = controler(lyr)
c.verifier(r is not None and r["ear"].get("moved") == [4, -32.0, -32.0] and r["ear"].get("dropped") == 6 and "added" not in r["ear"]
           and [ln["text"] for ln in r["lines"]] == TEXTES[:8] + [ln["text"] for ln in double] and not any(ln.get("h") for ln in r["lines"])
           and debuts(r)[:8] == DEBUTS[:8] and all(abs(x - y) <= 0.3 for x, y in zip(debuts(r)[8:], (72.0, 77.0, 82.0, 87.0)))
           and r["ear"]["placed"] == [12, 12] and r["sure"] is True,
           "les lignes de la fiche sont gardées, posées là où elles sont chantées — rien n'est remplacé par la transcription",
           r and (r.get("ear"), debuts(r)[8:], r.get("sure")))
c.verifier(lu(lyr.with_suffix(".fiche.json"))["lines"] == saut and any("6 ligne(s) de la fiche que ce clip ne chante pas, retirée(s)" in x for x in dit),
           "la fiche de la version longue reste à côté ; le journal dit ce qui a été retiré", dit)
serveur["rend"] = entendu()

c.titre("6. un couplet chanté absent de la fiche")
lyr = poser("sans", fiche(sans))
r, appels, dit = controler(lyr)
ajoutees = [ln for ln in (r or {}).get("lines", []) if ln.get("h")]
c.verifier(r is not None and r == lu(lyr) and r["ear"].get("added") == 4 and len(r["lines"]) == 16 and len(ajoutees) == 4
           and [ln["text"].lower() for ln in r["lines"]] == TEXTES and debuts(r) == [VRAI[i]["w"][0] for i in range(16)],
           "les quatre lignes entendues sont ajoutées à leur place, entre celles de la fiche", r and r.get("ear"))
c.verifier(r is not None and r["words"] == [16, 16] and all(ln["w"] == VRAI[8 + k]["w"] and "p" in ln and len(ln["hw"]) == 4 for k, ln in enumerate(ajoutees))
           and r["ear"]["placed"] == [12, 12] and not any("try" in ln for ln in r["lines"]) and any("le modèle d'alignement en suit 4 : retenu" in x for x in dit),
           "le modèle d'alignement les suit lui aussi : elles reçoivent ses temps de mots ; le verdict ne compte que les lignes de la fiche",
           r and (r["words"], r["ear"]))
invente = [(72.0, "mon velo roule seul"), (77.0, "ta montre sonne midi")]
emis_sans, _ = chante([i for i in range(16) if not 8 <= i < 12])
serveur["rend"] = entendu([i for i in range(16) if not 8 <= i < 12], en_plus=invente)
lyr = poser("invente", fiche(sans), emis=emis_sans, actif=masque([i for i in range(16) if not 8 <= i < 12], invente))
r, appels, dit = controler(lyr)
c.verifier(r is not None and "added" not in r["ear"] and r["lines"] == sans and r["rev"] == "avant" and r["ear"]["placed"] == [12, 12]
           and any("le modèle d'alignement en suit 0 : écarté" in x for x in dit),
           "la transcription « entend » deux lignes que le modèle d'alignement n'entend pas (un solo, un générique) : rien n'est ajouté",
           r and r.get("ear"))
serveur["rend"] = entendu()
sans_emis = fiche(sans)
r, appels, dit = controler(poser("sans-temoin", sans_emis, emis=None))
c.verifier(r is not None and "added" not in r["ear"] and r["lines"] == sans,
           "sans ce que le modèle d'alignement a entendu (pas de second témoin) : rien n'est ajouté sur la foi de l'oreille seule")
# deux lignes chantées hors fiche, dont le modèle d'alignement ne suit qu'une : une ligne sur deux, c'est ce qu'il
# « suit » aussi d'un texte qui n'est pas chanté là — pas assez pour afficher des paroles
sans_deux = JUSTE[:8] + JUSTE[10:]
emis_une, _ = chante([i for i in range(16) if i != 9])
r, appels, dit = controler(poser("sans-deux", fiche(sans_deux), emis=emis_une))
c.verifier(r is not None and "added" not in r["ear"] and r["lines"] == sans_deux and r["rev"] == "avant"
           and any("(2 lignes), le modèle d'alignement en suit 1 : écarté" in x for x in dit),
           "deux lignes entendues hors fiche, une seule suivie par le modèle d'alignement : trop peu, rien n'est ajouté", (r and r.get("ear"), dit))

c.titre("7. la fin de la fiche est celle d'une autre version")
lyr = poser("ailleurs", fiche(ailleurs))
r, appels, dit = controler(lyr)
c.verifier(r is not None and r == lu(lyr) and r["ear"].get("dropped") == 8 and r["ear"].get("added") == 8 and len(r["lines"]) == 16
           and [ln["text"].lower() for ln in r["lines"]] == TEXTES and [bool(ln.get("h")) for ln in r["lines"]] == [False] * 8 + [True] * 8,
           "les huit lignes qu'on ne chante pas laissent la place aux huit lignes entendues", r and r.get("ear"))
c.verifier(r is not None and r["words"] == [16, 16] and r["ear"]["placed"] == [8, 8] and r["sure"] is True and r["ear"]["text"] == 0.5
           and any("à la place de 8 lignes de la fiche dont il suivait 0), le modèle d'alignement en suit 8 : retenu" in x for x in dit),
           "le modèle d'alignement suit ces lignes-là, et ne suivait pas celles de la fiche ; le reste de la fiche est confirmé",
           r and (r["words"], r["ear"], dit))
emis_debut, _ = chante(range(8))   # le modèle d'alignement n'entend rien après le 2e couplet
lyr = poser("ailleurs-seul", fiche(ailleurs), emis=emis_debut)
r, appels, dit = controler(lyr)
c.verifier(r is not None and "dropped" not in r["ear"] and r["lines"] == ailleurs and r["ear"].get("lost") == 8 and r["sure"] is False
           and any("8 lignes de suite que rien ne suit : calage DOUTEUX" in x for x in dit),
           "même fiche, mais le modèle d'alignement ne suit pas non plus ce que l'oreille entend : la fiche reste, annoncée douteuse",
           r and r.get("ear"))
part, P.EAR_ASTRAY = P.EAR_ASTRAY, 0.6   # comme si ces huit lignes n'étaient qu'un passage d'une longue chanson
r, appels, dit = controler(poser("ailleurs-peu", fiche(ailleurs), emis=emis_debut))
P.EAR_ASTRAY = part
c.verifier(r is not None and r["ear"].get("lost") == 8 and r["sure"] is True and r["lines"] == ailleurs
           and any("8 lignes de suite que rien ne suit" in x for x in dit) and not any("DOUTEUX" in x for x in dit),
           "un passage perdu qui ne pèse pas assez dans la chanson : noté (`lost`), mais le calage n'est pas annoncé douteux pour autant",
           (r and r.get("ear"), r and r.get("sure")))

c.titre("8. un final décalé dont l'oreille n'entend que des bribes")
final = JUSTE[:8] + [brute(i, 12.0) for i in range(8, 16)]
serveur["rend"] = entendu(mots=2)   # deux mots par ligne dans les deux derniers couplets
v = P.ear_check(final, P.heard_lines(serveur["rend"], masque()), masque())
# (la dernière ligne, affichée 12 s trop tard, tombe après la fin du clip : le passage perdu compte sept lignes)
c.verifier(not v["gaps"] and len(v["lost"]) == 1 and (v["lost"][0]["a"], v["lost"][0]["z"]) == (8, 14) and v["lost"][0]["agree"] == 0.875
           and v["lost"][0]["match"] == 14 and -13 < v["lost"][0]["gap"] < -11.5 and v["lost"][0]["tight"] == 1.0
           and P._ear_moves(final, v)[0][:2] == (8, 15),
           "aucune ligne n'est assez entendue pour être retrouvée seule, mais le passage entier s'entend 12 s plus tôt : à déplacer jusqu'au bout de la fiche",
           (v["lost"], P._ear_moves(final, v)))
lyr = poser("final", fiche(final))
r, appels, dit = controler(lyr)
c.verifier(r is not None and r["ear"].get("moved", [0])[0] == 8 and -13 < r["ear"]["moved"][1] < -11.5 and debuts(r) == [VRAI[i]["w"][0] for i in range(16)]
           and r["words"] == [16, 16] and r["sure"] is True and "lost" not in r["ear"],
           "le final est déplacé d'un bloc, et l'alignement mot à mot pose ses huit lignes sur la voix", r and (r.get("ear"), debuts(r)[8:]))
serveur["rend"] = entendu()

c.titre("8 bis. à partir d'un endroit, toute la suite est décalée")
# Le cas le plus courant d'une autre version : les deux derniers couplets s'affichent 8 s trop tard (le clip a un
# pont plus court). Et la chanson se répète : trois lignes de la suite décalée se trouvent « à leur place » par
# coïncidence, leurs mots s'entendent aussi là où la fiche les affiche (des chœurs les reprennent en écho). De
# proche en proche on ne déplacerait que le dernier couplet, en laissant le 3e de travers. Ce sont tous les mots
# entendus après le 2e couplet qui votent : ils disent 8 s plus tôt, deux fois plus nombreux que ceux des trois
# lignes en place, et la suite entière est déplacée, ces trois lignes comprises.
suite = JUSTE[:8] + [brute(i, 8.0) for i in range(8, 16)]
echos = [(DEBUTS[i] + 8.0, TEXTES[i]) for i in (9, 10, 11)]
serveur["rend"] = entendu(en_plus=echos)
actif = masque(en_plus=echos)
v = P.ear_check(suite, P.heard_lines(serveur["rend"], actif), actif)
bloc = P._ear_moves(suite, v, actif)
c.verifier([i for i, p in enumerate(v["placed"]) if p] == [*range(8), 9, 10, 11] and sorted(v["gaps"]) == [8, 12, 13, 14, 15] and not v["lost"]
           and len(bloc) == 1 and bloc[0][:2] == (8, 15) and abs(bloc[0][2] + 8.0) < 0.3 and bloc[0][3] == [],
           "trois lignes de la suite décalée entendues là où elles s'affichent (la chanson se répète) : toute la suite est à déplacer, elles comprises",
           (sorted(v["gaps"]), [i for i, p in enumerate(v["placed"]) if p][8:], bloc))
r, appels, dit = controler(poser("suite", fiche(suite), actif=actif))
c.verifier(r is not None and r["ear"].get("moved", [0])[0] == 8 and -8.3 < r["ear"]["moved"][1] <= r["ear"]["moved"][2] < -7.7
           and debuts(r) == [VRAI[i]["w"][0] for i in range(16)] and r["words"] == [16, 16] and r["ear"]["placed"] == [16, 16]
           and "added" not in r["ear"] and "dropped" not in r["ear"] and r["sure"] is True and any("8 déplacée(s)" in x for x in dit),
           "les huit lignes sont déplacées d'un bloc et l'alignement mot à mot les pose sur la voix ; rien n'est ajouté ni retiré",
           r and (r.get("ear"), r.get("words"), debuts(r)[8:]))
# Quand ce n'est pas toute la suite — deux couplets affichés 9 s trop tard, le dernier à sa place —, le passage se
# forme de proche en proche, et une ligne « à sa place » par coïncidence au milieu ne le coupe pas en deux : entre
# deux lignes décalées d'autant, ce qui est chanté l'est aussi.
milieu = JUSTE[:4] + [brute(i, 9.0) for i in range(4, 12)] + JUSTE[12:]
echo = [(DEBUTS[7] + 9.0, TEXTES[7])]
serveur["rend"] = entendu(en_plus=echo)
actif = masque(en_plus=echo)
v = P.ear_check(milieu, P.heard_lines(serveur["rend"], actif), actif)
bloc = P._ear_moves(milieu, v, actif)
c.verifier(v["placed"][7] and sorted(v["gaps"]) == [4, 5, 6, 8, 9, 10, 11] and len(bloc) == 1 and bloc[0][:2] == (4, 11)
           and abs(bloc[0][2] + 9.0) < 0.3 and bloc[0][3] == [],
           "deux couplets décalés, une ligne entendue là où elle s'affiche entre les deux : un seul passage à déplacer, elle comprise",
           (sorted(v["gaps"]), bloc))
r, appels, dit = controler(poser("milieu", fiche(milieu), actif=actif))
c.verifier(r is not None and r["ear"].get("moved", [0])[0] == 8 and debuts(r) == [VRAI[i]["w"][0] for i in range(16)] and r["words"] == [16, 16]
           and r["ear"]["placed"] == [16, 16] and "added" not in r["ear"] and "dropped" not in r["ear"],
           "les huit lignes sont déplacées ensemble et posées sur la voix ; le dernier couplet n'a pas bougé", r and (r.get("ear"), debuts(r)[4:12]))
# La première ligne du passage n'est pas entendue, et le modèle d'alignement la « suit » là où elle s'affiche — par
# hasard : cela lui arrive pour une ligne sur huit d'un texte qui n'est pas chanté là. Une seule ligne suivie ne
# retient pas le bloc : elle part avec lui (c'est le modèle d'alignement, rejoué sur les lignes déplacées, qui
# dira dans ear_settle s'il y perd).
hasard = JUSTE[:8] + [{**brute(8, 8.0), "w": [round(x + 8.0, 2) for x in VRAI[8]["w"]], "p": 0.55}] + [brute(i, 8.0) for i in range(9, 16)]
serveur["rend"] = entendu(mots={8: 0})
v = P.ear_check(hasard, P.heard_lines(serveur["rend"], masque()), masque())
bloc = P._ear_moves(hasard, v, masque())
c.verifier(8 not in v["gaps"] and not v["placed"][8] and len(bloc) == 1 and bloc[0][:2] == (8, 15) and abs(bloc[0][2] + 8.0) < 0.3 and bloc[0][3] == [],
           "première ligne du passage ni entendue ni à sa place, mais « suivie » par le modèle là où elle s'affiche : une seule ne retient pas le bloc",
           (sorted(v["gaps"]), bloc))
r, appels, dit = controler(poser("suite-hasard", fiche(hasard)))
c.verifier(r is not None and r["ear"].get("moved", [0])[0] == 8 and debuts(r) == [VRAI[i]["w"][0] for i in range(16)] and r["words"] == [16, 16]
           and "dropped" not in r["ear"] and r["sure"] is True,
           "la suite est déplacée avec elle, et l'alignement mot à mot pose les huit lignes sur la voix", r and (r.get("ear"), debuts(r)[8:]))
# Deux lignes de tête que le modèle suit là où elles s'affichent, ce n'est plus un hasard : elles y sont chantées.
# La suite, entendue 12 s plus tôt, viendrait se poser sur elles : elle n'a pas sa place, rien n'est déplacé, et
# le calage est annoncé douteux (l'oreille entend ce texte, mais pas à ces instants).
tenues = (JUSTE[:8] + [{**brute(i, 12.0), "w": [round(x + 12.0, 2) for x in VRAI[i]["w"]], "p": 0.8} for i in (8, 9)]
          + [brute(i, 12.0) for i in range(10, 16)])
v = P.ear_check(tenues, P.heard_lines(entendu(mots={8: 0, 9: 0}), masque()), masque())
serveur["rend"] = entendu(mots={8: 0, 9: 0})
r, appels, dit = controler(poser("suite-tenues", fiche(tenues)))
c.verifier({10, 11, 12, 13, 14} <= set(v["gaps"]) and P._ear_moves(tenues, v, masque()) == [] and r is not None and "moved" not in r["ear"]
           and r["lines"] == tenues and r["ear"].get("far") == 5 and r["sure"] is False,
           "deux lignes de tête suivies par le modèle là où elles s'affichent : le bloc qui se poserait sur elles est refusé, le calage annoncé douteux",
           (sorted(v["gaps"]), P._ear_moves(tenues, v, masque()), r and r.get("ear")))
# La dernière ligne d'avant le passage a sa fin étirée jusqu'à lui — c'est ce que donne une fiche dont la suite
# s'affiche trop tard. Elle ne retient pas pour autant la première ligne du passage, que l'oreille n'entend pas :
# on chante là où cette ligne arriverait, elle part avec le bloc au lieu d'être retirée.
etiree = JUSTE[:7] + [{**JUSTE[7], "end": round(DEBUTS[8] + 8.0 - 0.2, 2)}] + [brute(i, 8.0) for i in range(8, 16)]
serveur["rend"] = entendu(mots={8: 0})
v = P.ear_check(etiree, P.heard_lines(serveur["rend"], masque()), masque())
bloc = P._ear_moves(etiree, v, masque())
r, appels, dit = controler(poser("suite-etiree", fiche(etiree)))
c.verifier(v["placed"][7] and 8 not in v["gaps"] and len(bloc) == 1 and bloc[0][:2] == (8, 15) and bloc[0][3] == [] and r is not None
           and r["ear"].get("moved", [0])[0] == 8 and "dropped" not in r["ear"] and debuts(r) == [VRAI[i]["w"][0] for i in range(16)],
           "ligne d'avant à la fin étirée jusqu'au passage : la première ligne du passage, non entendue, le suit quand même (rien n'est retiré)",
           (bloc, r and r.get("ear")))

c.titre("8 ter. dans un passage déplacé, les lignes que l'oreille n'a pas entendues se posent sur les reprises de la voix")
# Le cas d'une vraie chanson du cache : la suite s'affiche 8 s trop tard, l'oreille n'entend rien de son premier
# couplet et situe le second à 7,6 s (pas à 8 : les deux moitiés d'un passage ne sont pas toujours décalées
# d'autant). Le bloc est déplacé de 7,6 s, l'écart de l'oreille : les quatre lignes qu'elle a entendues y sont à
# leur place, mais les quatre de tête, emmenées sans avoir été entendues, n'ont que cet écart-là, et arrivent
# 0,4 s après la voix. Or la voix reprend après un silence au début de chacune : ces quatre reprises s'accordent,
# ce sont elles qui posent ces lignes-là. (Sans modèle d'alignement dans l'essai de bout en bout : les lignes
# déplacées gardent leur position, c'est elle qu'on vérifie.)
flou = {**VRAI, **{i: {"w": [round(x + 0.4, 2) for x in VRAI[i]["w"]], "last": round(VRAI[i]["last"] + 0.4, 2)} for i in range(12, 16)}}
bribes = entendu(mots={8: 0, 9: 0, 10: 0, 11: 0}, vrai=flou)
serveur["rend"] = bribes
v = P.ear_check(suite, P.heard_lines(bribes, masque()), masque())
bloc = P._ear_moves(suite, v, masque())
c.verifier(sorted(v["gaps"]) == [12, 13, 14, 15] and all(abs(g + 7.6) < 0.05 for g in v["heads"].values()) and abs(v["early"]) < 0.05
           and len(bloc) == 1 and bloc[0][:2] == (8, 15) and abs(bloc[0][2] + 7.6) < 0.05 and bloc[0][3] == [],
           "premier couplet de la suite non entendu, le second entendu à 7,6 s : toute la suite est à déplacer de l'écart de l'oreille",
           (v["heads"], bloc))


def pose(nom: str, lignes: list[dict], actif=None):
    """Le contrôle de bout en bout sans modèle d'alignement : (paroles rendues, écart de chaque ligne de la suite à
    l'instant où elle est chantée, ce que le journal dit des reprises de la voix)."""
    r, _, dit = controler(poser(nom, fiche(lignes), emis=None, actif=actif))
    suite_ = [ln for ln in (r or {}).get("lines", []) if ln["text"] in TEXTES[8:]]
    return r, [round(ln["t"] - VRAI[TEXTES.index(ln["text"])]["w"][0], 2) for ln in suite_], [x for x in dit if "reprises de la voix" in x]


r, ecarts, dit = pose("reprises", suite)
c.verifier(r is not None and r["ear"].get("moved") == [8, -7.6, -7.6] and len(ecarts) == 8 and all(abs(e) <= 0.05 for e in ecarts[:4])
           and all(abs(e - 0.4) <= 0.05 for e in ecarts[4:]) and debuts(r)[:8] == [VRAI[i]["w"][0] for i in range(8)]
           and any("dont 4 posée(s) sur les reprises de la voix" in x for x in dit),
           "les quatre lignes de tête se posent sur les reprises de la voix, à 0,05 s ; les quatre entendues gardent l'écart de l'oreille ; le journal le dit",
           (r and r.get("ear"), ecarts, dit))
# La voix ne reprend nulle part sous ces lignes (les deux couplets chantés d'une traite, jusqu'à la fin) : rien ne
# les pose, elles gardent l'écart du bloc. De même avec trois reprises seulement : pas assez pour en décider
# (EAR_PIN).
traite = masque()
traite[int(70 / P.HOP): int(124 / P.HOP)] = True
trois = masque()
trois[int(86 / P.HOP): int(124 / P.HOP)] = True
gardes = [pose("reprises-" + nom, suite, m) for nom, m in (("traite", traite), ("trois", trois))]
c.verifier(all(r is not None and r["ear"].get("moved") == [8, -7.6, -7.6] and len(e) == 8 and all(abs(x - 0.4) <= 0.05 for x in e) and not dit
               for r, e, dit in gardes),
           "aucune reprise de la voix sous les lignes de tête, puis trois seulement : elles gardent l'écart du bloc", [(e, dit) for _, e, dit in gardes])
# Une ligne de trop reste affichée 1,2 s devant le bloc. Poser les lignes de tête sur les reprises la serrerait à
# 0,8 s : elles restent où le bloc les a mises (les reprises affinent une position, elles ne coupent pas une ligne).
voisine = JUSTE[:8] + [{"t": 71.2, "end": 73.0, "text": AUTRES[0]}] + [brute(i, 8.0) for i in range(8, 16)]
r, ecarts, dit = pose("reprises-voisine", voisine)
c.verifier(r is not None and len(r["lines"]) == 17 and r["lines"][8]["t"] == 71.2 and "dropped" not in r["ear"] and len(ecarts) == 8
           and all(abs(x - 0.4) <= 0.05 for x in ecarts) and not dit,
           "poser les lignes de tête sur les reprises ne laisserait pas une seconde à la ligne d'avant : elles gardent l'écart du bloc",
           (r and r.get("ear"), ecarts, dit))
# Et quand l'oreille situe le bloc au bon endroit, les reprises n'ont rien à y redire : rien n'est annoncé.
serveur["rend"] = entendu(mots={8: 0, 9: 0, 10: 0, 11: 0})
r, ecarts, dit = pose("reprises-juste", suite)
c.verifier(r is not None and r["ear"].get("moved") == [8, -8.0, -8.0] and len(ecarts) == 8 and all(abs(x) <= 0.02 for x in ecarts) and not dit,
           "bloc déjà posé sur les reprises de la voix : rien ne bouge, le journal n'en dit rien", (r and r.get("ear"), ecarts, dit))

c.titre("8 quater. le modèle d'alignement, second témoin d'un déplacement : à ce qu'il suit par hasard près")
# Un final que le modèle d'alignement ne suit pas (un chœur), affiché 8 s trop tard. Là où la fiche l'affiche, il
# en « suit » une ligne — par hasard, cela lui arrive pour une ligne sur huit d'un texte qui n'est pas chanté là —
# et plus aucune une fois le passage déplacé. Une ligne perdue sur huit ne retient pas le bloc.
emis_choeur, _ = chante({**{i: DEBUTS[i] for i in range(8)}, 8: DEBUTS[8] + 8.0})
serveur["rend"] = entendu(mots={8: 0})
r, appels, dit = controler(poser("choeur", fiche(hasard), emis=emis_choeur))
c.verifier(r is not None and r["ear"].get("moved") == [8, -8.0, -8.0] and r["words"] == [8, 16] and r["ear"]["placed"] == [15, 16]
           and all(abs(debuts(r)[i] - VRAI[i]["w"][0]) <= 0.05 for i in range(8, 16)) and r["sure"] is True
           and not any("laissé(s) en place" in x for x in dit),
           "final en chœur que le modèle ne suit pas, une ligne « suivie » par hasard là où il s'affichait : le passage est déplacé quand même",
           r and (r.get("ear"), r.get("words"), debuts(r)[8:]))
# Deux lignes sur huit qu'il suit là où elles s'affichent (12 s trop tôt, cette fois), et qu'il perdrait : ce n'est plus du hasard. Les deux
# témoins se contredisent, rien n'est déplacé, et le calage est annoncé douteux.
deux = JUSTE[:8] + [{**brute(i, -12.0), **({"w": [round(x - 12.0, 2) for x in VRAI[i]["w"]], "p": 0.8} if i in (8, 9) else {})} for i in range(8, 16)]
emis_deux, _ = chante({**{i: DEBUTS[i] for i in range(8)}, 8: DEBUTS[8] - 12.0, 9: DEBUTS[9] - 12.0})
serveur["rend"] = entendu()
v = P.ear_check(deux, P.heard_lines(serveur["rend"], masque()), masque())
bloc = P._ear_moves(deux, v, masque())
r, appels, dit = controler(poser("choeur-deux", fiche(deux), emis=emis_deux))
c.verifier(len(bloc) == 1 and bloc[0][:2] == (8, 15) and r is not None and "moved" not in r["ear"] and r["lines"] == deux
           and r["ear"].get("far", 0) >= 7 and r["sure"] is False and any("laissé(s) en place" in x for x in dit),
           "deux lignes sur huit suivies là où elles s'affichent et perdues par le déplacement : il est refusé, le calage annoncé douteux",
           (bloc, r and r.get("ear")))
# Un serveur plus ancien, qui date les mots 0,2 s trop tôt sans le dire : ce qui reste d'avance ou de retard sur le
# premier mot des lignes se mesure là où la fiche est confirmée, et le couplet se pose au même endroit.
v = P.ear_check(tard, P.heard_lines(entendu(brut=True), masque()), masque())
bloc = P._ear_moves(tard, v, masque())
c.verifier("word_shift" not in entendu(brut=True) and entendu()["word_shift"] == P.HEARD_EARLY and sorted(v["gaps"]) == [8, 9, 10, 11]
           and len(bloc) == 1 and bloc[0][:2] == (8, 11) and abs(bloc[0][2] + 9.0) < 0.1,
           "transcription d'un serveur qui ne déclare aucune correction : le couplet affiché 9 s trop tard est à déplacer de 9 s, à 0,1 s près",
           (v.get("early"), bloc))
serveur["rend"] = entendu()
c.titre("9. ce qui ne change rien")
estime = fiche([brute(i, 20.0) for i in range(16)], loose=True, untimed=True, sure=False)
lyr = poser("estime", estime)
r, appels, dit = controler(lyr)
c.verifier(r is not None and r["ear"] == {"said": 64, "text": 1.0, "placed": [0, 13]} and r["lines"] == estime["lines"] and r["sure"] is False
           and r["loose"] is True, "paroles sans repères de temps (ici 20 s à côté) : le texte est confirmé, rien n'est déplacé ni jugé", r and r.get("ear"))
serveur["rend"] = entendu([0])
lyr = poser("peu", fiche(tard))
r, appels, dit = controler(lyr)
c.verifier(r is not None and r["ear"]["said"] == 4 and r["lines"] == tard and r["sure"] is True and any("trop peu pour juger" in x for x in dit),
           "quatre mots entendus : trop peu pour juger, la fiche reste telle quelle (et on n'y revient pas)", r and r.get("ear"))
serveur["rend"] = None
lyr = poser("pris", fiche(tard))
avant = lyr.read_text(encoding="utf-8")
r, appels, dit = controler(lyr)
c.verifier(r is None and len(appels) == 1 and lyr.read_text(encoding="utf-8") == avant, "serveur pris : rien de rendu, rien d'écrit, on pourra redemander")
serveur["rend"] = entendu()
temoin = object()
r, appels, dit = controler(poser("stop", fiche(JUSTE)), lambda: temoin)
c.verifier(appels and callable(appels[0]["stop"]) and appels[0]["stop"]() is temoin, "la fonction « laisse la place » est passée à la transcription")
P.TUNING_FILE.write_text("verification = 0\n", encoding="utf-8")
lyr = poser("coupe", fiche(tard))
r, appels, dit = controler(lyr)
c.verifier(r is None and not appels and not P.can_check() and P.can_hear(), "« verification = 0 » dans calcul.txt : aucune demande ; la transcription des chansons sans fiche reste en service")
P.TUNING_FILE.write_text("transcription = 0\n", encoding="utf-8")
c.verifier(not P.can_check(), "« transcription = 0 » : le contrôle est coupé avec elle")
P.TUNING_FILE.unlink()
for nom, contenu in (("sans-paroles", {"found": False, "lines": []}), ("transcrites", {"found": True, "heard": True, "lines": JUSTE})):
    r, appels, dit = controler(poser(nom, contenu))
    c.verifier(r == contenu and not appels, f"{'chanson sans paroles' if nom == 'sans-paroles' else 'paroles déjà transcrites à l’oreille'} : pas de fiche à contrôler, aucune demande")
lyr = poser("niveau", fiche(tard))
lyr.with_suffix(".voice.npy").unlink()
lyr.with_name("niveau.niveau.json").write_text(json.dumps({"ref": ".kara.mp4", "pending": [".mp4"]}), encoding="utf-8")
r, appels, dit = controler(lyr)
c.verifier(r is None and not appels, "voix non gardée et son du clip en cours de mise à niveau : on attend, aucune demande")

c.titre("10. l'alignement mot à mot ne défait pas ce que l'oreille a réglé")
lyr = poser("apres", fiche(sans))
r, _, _ = controler(lyr)
np.save(lyr.with_suffix(".emis.npy"), emis_sans)   # rejoué avec un modèle qui n'entend pas le couplet ajouté
appele = []
vrai_choix = P.rescue_choice
P.rescue_choice = lambda *a, **k: appele.append("rescue_choice")
r2 = P.word_align(lyr.with_name("absent.mp4"), lyr.with_name("absent.kara.mp4"), lyr, 2)
P.rescue_choice = vrai_choix
ajoutees = [ln for ln in (r2 or {}).get("lines", []) if ln.get("h")]
c.verifier(r2 is not None and not appele and r2["ear"] == r["ear"] and r2["sure"] is True and r2["words"] == [12, 16] and len(ajoutees) == 4,
           "paroles contrôlées à l'oreille : l'alignement libre ne les déplace plus, le verdict reste", r2 and (r2.get("words"), appele))
c.verifier(all(ln.get("w") == ln["hw"] and "p" not in ln for ln in ajoutees),
           "une ligne ajoutée que le modèle ne suit pas retrouve les temps de mots de sa transcription", [ln.get("w") for ln in ajoutees][:1])

# Une fiche que l'alignement libre avait déplacée (`rescue`) : son `base` est celui d'AVANT ce déplacement, ici
# 20 s plus tard que ce qui s'affiche. Contrôlée, l'alignement mot à mot n'y refait plus l'alignement libre : il
# doit donc repartir des temps que l'oreille a jugés, pas de ce `base`-là. De même pour un texte sans temps que
# le modèle avait posé sur la voix (`untimed`), et pour une fiche que l'oreille n'a pas su juger.
loin = [[round(ln["t"] + 20.0, 2), round(ln["end"] + 20.0, 2)] for ln in JUSTE]


def rejouer(nom: str, lyrics: dict, rend: dict | None = None):
    """Le contrôle puis l'alignement mot à mot rejoué derrière, sans alignement libre ni pose de texte : (les
    paroles après le contrôle, après le rejeu, ce qui a été appelé à tort)."""
    serveur["rend"] = rend or entendu()
    lyr = poser(nom, lyrics)
    r, _, _ = controler(lyr)
    serveur["rend"] = entendu()
    a_tort = []
    vrais = P.rescue_choice, P.place_text
    P.rescue_choice = lambda *a, **k: a_tort.append("rescue_choice")
    P.place_text = lambda *a, **k: a_tort.append("place_text")
    try:
        r2 = P.word_align(lyr.with_name("absent.mp4"), lyr.with_name("absent.kara.mp4"), lyr, 2)
    finally:
        P.rescue_choice, P.place_text = vrais
    return r, r2, a_tort


r, r2, a_tort = rejouer("rattrapee", {**fiche(JUSTE), "base": loin, "rescue": [-20.0, -20.0]})
c.verifier(r is not None and r["lines"] == JUSTE and r["rev"] == "avant" and r["ear"]["placed"] == [16, 16]
           and r["base"] == [[ln["t"], ln["end"]] for ln in JUSTE],
           "fiche déplacée par l'alignement libre, confirmée par l'oreille : rien ne change à l'écran, `base` devient les temps jugés",
           r and r["base"][:2])
c.verifier(r2 is not None and not a_tort and r2["words"] == [16, 16] and debuts(r2) == debuts(r) and r2["rescue"] == [-20.0, -20.0]
           and r2["ear"] == r["ear"] and r2["base"] == r["base"],
           "l'alignement mot à mot rejoué derrière la laisse où elle est : seize lignes suivies, aux mêmes instants",
           r2 and (r2.get("words"), debuts(r2)[:3], a_tort))
r, r2, a_tort = rejouer("posee", {**fiche(JUSTE), "base": loin, "untimed": True})
c.verifier(r is not None and r2 is not None and not a_tort and r2["words"] == [16, 16] and debuts(r2) == debuts(r) == debuts({"lines": JUSTE}),
           "texte sans temps que le modèle avait posé sur la voix : de même, il n'est pas reposé de zéro et reste où il est",
           r2 and (r2.get("words"), debuts(r2)[:3], a_tort))
r, r2, a_tort = rejouer("peu-rattrapee", {**fiche(JUSTE), "base": loin, "rescue": [-20.0, -20.0]}, entendu([0]))
c.verifier(r is not None and r["ear"]["said"] == 4 and r2 is not None and not a_tort and r2["words"] == [16, 16] and debuts(r2) == debuts({"lines": JUSTE}),
           "fiche déplacée par l'alignement libre que l'oreille n'a pas su juger (quatre mots entendus) : le rejeu ne la renvoie pas d'où elle venait",
           r2 and (r2.get("words"), debuts(r2)[:3]))
tard_loin = {**fiche(tard), "base": [[round(ln["t"] + 20.0, 2), round(ln["end"] + 20.0, 2)] for ln in tard], "rescue": [-20.0, -20.0]}
r, r2, a_tort = rejouer("tard-rattrapee", tard_loin)
cote = dossier / "tard-rattrapee.lyrics.fiche.json"
c.verifier(r is not None and r["ear"].get("moved", [0])[0] == 4 and r2 is not None and not a_tort and r2["words"] == [16, 16]
           and debuts(r2) == [VRAI[i]["w"][0] for i in range(16)] and cote.exists() and lu(cote)["lines"] == tard
           and lu(cote)["base"] == [[ln["t"], ln["end"]] for ln in tard],
           "la même, avec un couplet que l'oreille déplace : le rejeu garde le couplet déplacé ; la fiche gardée à côté repartirait, elle, "
           "des temps qu'elle affichait", r2 and (r2.get("words"), debuts(r2)[8:12]))

# ---------- dans l'appli ----------
X, Y, Z, W = "essaiCtrl0X", "essaiCtrl0Y", "essaiCtrl0Z", "essaiCtrl0W"


def chanson(vid: str, lyrics: dict, voix: int, **plus) -> dict:
    for suffixe in (".mp4", ".kara.mp4"):
        (K.CACHE / f"{vid}{suffixe}").write_bytes(b"")
    poser(vid, lyrics, dans=K.CACHE, voix=voix, **plus)
    return json.loads((K.CACHE / f"{vid}.lyrics.json").read_text(encoding="utf-8"))


def element(qid: int, vid: str, lyrics: dict, **plus) -> dict:
    return {"qid": qid, "id": vid, "title": f"Chanson d'essai {qid}", "mode": "kara", "duration": DUREE, "by": "Essai", "uid": "u-essai",
            "status": "ready", "stage": "ready", "step": None, "info": {}, "lyrics": lyrics, **plus}


async def soiree() -> None:
    c.titre("11. dans l'appli (karaoke.hearer) : chaque chanson de la soirée est contrôlée une fois")
    K.CACHE.mkdir(parents=True, exist_ok=True)
    K.HEAR_EVERY = 0.05   # une minute en service
    P.hear_ready = lambda: True
    party = K.Party(c.SALLE, c.RELAIS)
    party.refiner_on = True
    envois: list[dict] = []

    async def to_tvs(m: dict) -> None:
        envois.append(m)

    party.to_tvs = to_tvs
    x = element(1, X, chanson(X, fiche(JUSTE, sure=False), 1))
    y = element(2, Y, chanson(Y, fiche(sans), 2))
    z = element(3, Z, chanson(Z, fiche(tard), 3))
    brut = fiche(JUSTE)
    del brut["words"]
    w = element(4, W, chanson(W, brut, 4))
    c.verifier(K.unchecked(x, True) and not K.unchecked(w, True) and K.unchecked(w, False)
               and not K.unchecked({**x, "status": "preparing"}, True) and not K.unchecked({**x, "mode": "asis"}, True)
               and not K.unchecked({**x, "lyrics": {**x["lyrics"], "ear": {}}}, True) and not K.unchecked({**x, "lyrics": {"found": True, "heard": True}}, True),
               "à contrôler : une chanson prête, voix retirée, qui a une fiche déjà affinée mot à mot et pas encore contrôlée")
    serveur["rend"], serveur["appels"] = {1: entendu(), 2: entendu(), 3: entendu(), 4: entendu()}, []
    attente = element(9, "essaiCtrl0A", {"found": False}, status="preparing", stage="download")
    party.queue, party.now = [x, y, w, attente], z
    tache = asyncio.create_task(K.hearer(party))
    await asyncio.sleep(0.4)
    c.verifier(not serveur["appels"], "une chanson de la soirée se télécharge : le serveur doit être libre quand elle arrivera, aucun contrôle ne part")
    attente["stage"] = "separate"
    party.wake_hearer.set()
    await asyncio.sleep(0.4)
    c.verifier(not serveur["appels"], "elle attend le retrait de sa voix : la carte du serveur est pour elle, toujours aucun contrôle")
    party.queue.remove(attente)
    fini = await c.jusqu_a(lambda: all("ear" in it["lyrics"] for it in (x, y, z)), 30, 0.05)
    await asyncio.sleep(0.4)
    ordre = [a["chanson"] for a in serveur["appels"]]
    c.verifier(fini and ordre == [3, 1, 2], "une demande par chanson, celle qui joue d'abord, puis la file dans l'ordre ; rien de plus ensuite", ordre)
    c.verifier(x["lyrics"]["sure"] is True and x["lyrics"]["ear"]["placed"] == [16, 16] and y["lyrics"]["ear"].get("added") == 4 and len(y["lyrics"]["lines"]) == 16
               and z["lyrics"]["ear"].get("moved", [0])[0] == 4, "les chansons de la file portent leurs paroles contrôlées",
               [it["lyrics"].get("ear") for it in (x, y, z)])
    c.verifier(envois == [{"t": "lyrics", "qid": 3, "lyrics": z["lyrics"]}, {"t": "toast", "text": "Paroles recalées à l'oreille"}],
               "la chanson qui joue : ses paroles corrigées partent à l'écran, avec un mot ; rien pour une fiche confirmée, ni pour une chanson qui attend",
               [(m.get("t"), m.get("qid"), m.get("text")) for m in envois])
    c.verifier("ear" not in w["lyrics"] and all(a["stop"] is not None for a in serveur["appels"]),
               "une chanson pas encore affinée mot à mot attend son tour (l'alignement passe d'abord) ; chaque contrôle sait laisser la place")
    enregistre = json.loads(party.queue_file.read_text(encoding="utf-8")) if party.queue_file.exists() else {}
    c.verifier("ear" in ((enregistre.get("now") or {}).get("lyrics") or {}) and all("ear" in q["lyrics"] for q in enregistre.get("queue", [])[:2]),
               "la file enregistrée porte les verdicts (un redémarrage ne redemande rien)")
    party.refiner_on = False   # pas de modèle d'alignement sur ce poste : le contrôle n'attend pas après lui
    party.wake_hearer.set()
    fini = await c.jusqu_a(lambda: "ear" in w["lyrics"], 15, 0.05)
    c.verifier(fini and [a["chanson"] for a in serveur["appels"]] == [3, 1, 2, 4], "sans alignement mot à mot sur ce poste : elle est contrôlée quand même")
    tache.cancel()
    await asyncio.gather(tache, return_exceptions=True)

    c.titre("12. le serveur ne rend rien : pris, on redemande ; en retard trois fois, on n'y revient plus")
    for it in (x, y):
        it["lyrics"].pop("ear")
        chanson(it["id"], it["lyrics"], it["qid"])
    party.queue, party.now = [x, y], None
    serveur["rend"], serveur["appels"] = None, []
    tache = asyncio.create_task(K.hearer(party))
    await c.jusqu_a(lambda: len(serveur["appels"]) >= 6, 15, 0.05)
    c.verifier(len(serveur["appels"]) >= 6 and {a["chanson"] for a in serveur["appels"]} == {1},
               "serveur repris entre-temps (rien n'est parti pour rien) : la demande est refaite à chaque tour, le reste de la file attend",
               [a["chanson"] for a in serveur["appels"]])
    tache.cancel()
    await asyncio.gather(tache, return_exceptions=True)

    def en_retard(wav, language="auto", stop=None):
        transcrire(wav, language, stop)
        P._transcribe_missed += 1   # comme un délai dépassé : la demande est partie pour rien
        return None

    P.remote_transcribe = en_retard
    serveur["appels"], j0 = [], len(c.journal)
    tache = asyncio.create_task(K.hearer(party))
    await c.jusqu_a(lambda: len(serveur["appels"]) >= 6, 15, 0.05)
    await asyncio.sleep(0.5)
    ordre = [a["chanson"] for a in serveur["appels"]]
    c.verifier(sorted(ordre) == [1, 1, 1, 2, 2, 2] and ordre[:2] == [1, 2],
               "serveur en retard : trois demandes par chanson, pas une de plus, et celle qui a manqué passe après les autres", ordre)
    c.verifier(sum("trois demandes restées sans réponse" in x for x in c.journal[j0:]) == 2 and "ear" not in x["lyrics"], "le journal dit qu'on n'y revient plus")
    tache.cancel()
    await asyncio.gather(tache, return_exceptions=True)
    P.remote_transcribe = transcrire

    c.titre("13. le mot des écrans")
    c.verifier(K.ear_note({"ear": {"moved": [4, -9.0, -9.0]}}) == "Paroles recalées à l'oreille"
               and K.ear_note({"ear": {"added": 4}}) == "Paroles complétées à l'oreille : ces passages peuvent se tromper"
               and K.ear_note({"ear": {"moved": [4, -9.0, -9.0], "added": 2}}) == "Paroles recalées et complétées à l'oreille"
               and K.ear_note({"ear": {"placed": [16, 16]}}) is None
               and K.ear_note({"heard": True, "ear": {"instead": {}}}).startswith("La fiche de paroles n'était pas celle de cette chanson."),
               "en cours de chanson : recalées, complétées, fiche écartée ; rien pour une fiche confirmée")
    envois.clear()
    party.screen, party.now, party.queue = "tv", None, [element(7, Y, y["lyrics"] | {"ear": {"added": 4, "placed": [12, 12]}})]
    await party.maybe_start()
    c.verifier(party.now is not None and party.now["qid"] == 7
               and [m["text"] for m in envois if m.get("t") == "toast"] == ["Paroles complétées à l'oreille par endroits : ces passages peuvent se tromper"],
               "au début d'une chanson dont la fiche a été complétée à l'oreille : l'écran prévient", [m.get("text") for m in envois if m.get("t") == "toast"])
    envois.clear()
    party.now, party.queue = None, [element(8, X, {**x["lyrics"], "ear": {"placed": [16, 16]}})]
    await party.maybe_start()
    c.verifier(not [m for m in envois if m.get("t") == "toast"], "fiche confirmée : aucun mot à l'écran")

    c.titre("14. les fiches du cache, hors soirée : contrôlées quand rien ne presse")
    for vieux in list(K.CACHE.glob("*.lyrics*.json")):   # le cache de cette partie : rien des chansons d'avant
        vieux.unlink()
    A, B, C, D, E, F, G, H, I, J, L, M, N, Q = (f"essaiCach{n:02d}" for n in range(1, 15))

    def au_cache(vid: str) -> dict:
        return lu(K.CACHE / f"{vid}.lyrics.json")

    def appels() -> list[int]:
        return [a["chanson"] for a in serveur["appels"]]

    def preparee(pid: int, vid: str, **plus) -> dict:
        return {"pid": pid, "id": vid, "title": f"Chanson préparée {pid}", "mode": "kara", "duration": DUREE, "prep": True,
                "status": "ready", "stage": "ready", "step": None, **plus}

    p = K.Party(c.SALLE, c.RELAIS)
    p.refiner_on = True
    p.to_tvs = to_tvs
    envois.clear()
    chanson(A, fiche(tard), 1)                                   # un couplet affiché 9 s trop tard
    chanson(B, fiche(JUSTE, sure=False), 2)                      # juste ; elle est dans la liste de préparation
    chanson(C, brut, 3)                                          # pas encore affinée mot à mot
    chanson(D, {**fiche(JUSTE), "ear": {"placed": [16, 16]}}, 4)  # déjà contrôlée
    chanson(E, {**fiche(JUSTE), "heard": True}, 5)               # paroles transcrites : pas de fiche à contrôler
    poser(F, fiche(JUSTE), dans=K.CACHE, voix=6)                 # une fiche dont le clip n'a pas été traité
    (K.CACHE / f"{F}.mp4").write_bytes(b"")
    c.verifier(K.unchecked_cache(True) == [A, B] and K.unchecked_cache(True, (B, "absente0000")) == [B, A]
               and K.unchecked_cache(False) == [A, B, C] and K.cached_sheet(D, True) is None and K.cached_sheet("absente0000", True) is None,
               "à contrôler dans le cache : les fiches affinées, pas encore contrôlées, dont le clip est traité ; celles de la liste "
               "de préparation d'abord", (K.unchecked_cache(True), K.unchecked_cache(True, (B,)), K.unchecked_cache(False)))
    q = element(31, Q, chanson(Q, fiche(JUSTE), 15))
    p.queue, p.prep = [q], [preparee(1, B)]
    serveur["rend"], serveur["appels"], j0 = {n: entendu() for n in range(1, 17)}, [], len(c.journal)
    tache = asyncio.create_task(K.hearer(p))
    fini = await c.jusqu_a(lambda: "ear" in au_cache(A) and "ear" in au_cache(B), 30, 0.05)
    await asyncio.sleep(0.4)
    c.verifier(fini and appels() == [15, 2, 1] and all(a["stop"] is not None for a in serveur["appels"]),
               "la chanson de la soirée d'abord, puis celle de la liste de préparation, puis le reste du cache ; une demande "
               "chacune, qui sait laisser la place, et rien pour les autres", appels())
    a, b = au_cache(A), au_cache(B)
    c.verifier(a["ear"].get("moved", [0])[0] == 4 and debuts(a) == [VRAI[i]["w"][0] for i in range(16)]
               and (K.CACHE / f"{A}.lyrics.fiche.json").exists() and b["ear"]["placed"] == [16, 16] and b["sure"] is True
               and "ear" not in au_cache(C) and au_cache(E).get("ear") is None and "ear" not in au_cache(F),
               "leurs fichiers de paroles portent le verdict : couplet déplacé (la fiche d'avant gardée à côté), fiche confirmée",
               (a.get("ear"), b.get("ear")))
    dit = c.journal[j0:]
    c.verifier(envois == [] and p.to_check == 0 and p.checking is None
               and sum("2 fiche(s) du cache à contrôler quand rien ne presse" in x for x in dit) == 1
               and sum("plus de fiche à contrôler dans le cache (2 contrôlée(s)" in x for x in dit) == 1,
               "rien ne part aux écrans pour une chanson qui ne joue pas ; le journal dit combien de fiches attendaient, et quand "
               "il n'en reste plus", (envois, p.to_check, [x for x in dit if "cache" in x]))

    c.titre("15. le cache attend : la soirée et la liste de préparation passent avant")
    p.queue = [attente]
    attente["stage"] = "download"
    await asyncio.sleep(0.2)   # le tour commencé quand rien ne pressait encore s'achève avant que la fiche arrive
    g = chanson(G, fiche(JUSTE), 7)
    n0 = len(serveur["appels"])

    async def rien_ne_part(texte: str) -> None:
        p.recheck = True
        p.wake_hearer.set()
        await asyncio.sleep(0.4)
        c.verifier(len(serveur["appels"]) == n0, texte, appels()[n0:])

    questions: list[int] = []
    P.hear_ready = lambda: questions.append(1) or True   # chaque « es-tu libre ? » posé au serveur
    await rien_ne_part("une chanson de la soirée se télécharge : aucun contrôle du cache ne part")
    p.queue, p.prep = [], [preparee(1, B), preparee(2, "essaiPrep01", status="preparing", stage="download", step="en attente")]
    await rien_ne_part("la liste de préparation a une chanson à télécharger : le serveur est pour elle")
    p.prep[1].update(stage="separate", step="en attente du retrait de la voix")
    await rien_ne_part("elle attend le retrait de sa voix : toujours rien")
    p.prep = [preparee(1, B)]
    p.queue = [element(32, C, au_cache(C))]
    await rien_ne_part("une chanson de la soirée attend l'alignement mot à mot de ses paroles : elle sera contrôlée d'abord")
    p.queue = [element(33, G, g, mode="asis")]
    await rien_ne_part("la chanson est dans la file, jouée avec sa voix : sa fiche ne change pas pendant la soirée")
    p.queue, p.refining = [], G
    await rien_ne_part("l'alignement mot à mot est sur cette chanson : le contrôle n'écrit pas le même fichier en même temps")
    P.can_check, vrai_can = (lambda: False), P.can_check
    p.refining = None
    await rien_ne_part("contrôle coupé dans calcul.txt (« verification = 0 ») : rien pour le cache non plus")
    P.can_check = vrai_can
    c.verifier(not questions, "tant que le cache attend, le serveur n'est même pas interrogé", len(questions))

    async def entre_temps(change, texte: str) -> None:
        """Rien ne pressait, l'appli demande au serveur s'il est libre ; pendant qu'il répond, `change` arrive."""
        def libre() -> bool:
            change()
            return True

        P.hear_ready = libre
        await rien_ne_part(texte)
        P.hear_ready = lambda: True
        p.queue, p.refining = [], None

    await entre_temps(lambda: setattr(p, "queue", [attente]),
                      "une chanson arrive pendant que l'appli demande au serveur s'il est libre : le contrôle ne part pas")
    await entre_temps(lambda: setattr(p, "refining", G), "l'alignement mot à mot prend la chanson pendant cette question : de même")
    await entre_temps(lambda: setattr(p, "queue", [element(34, G, g, mode="asis")]),
                      "la chanson entre dans la file pendant cette question : de même, la soirée s'en charge")
    p.recheck = True
    p.wake_hearer.set()
    fini = await c.jusqu_a(lambda: "ear" in au_cache(G), 15, 0.05)
    c.verifier(fini and appels()[n0:] == [7], "plus rien ne presse : la fiche est contrôlée", appels()[n0:])
    stop = serveur["appels"][-1]["stop"]
    libre = stop()
    p.queue = [attente]
    soiree_arrive = stop()
    p.queue, p.prep = [], [preparee(2, "essaiPrep01", status="preparing", stage="separate", step="en attente du retrait de la voix")]
    liste_arrive = stop()
    p.prep = [preparee(1, B)]
    c.verifier(libre is False and soiree_arrive is True and liste_arrive is True,
               "un contrôle du cache en cours est abandonné dès qu'une chanson arrive, de la soirée ou de la liste de préparation",
               (libre, soiree_arrive, liste_arrive))
    # la liste de préparation « en route » (Party.prep_coming), sans rien toucher
    def liste(*items, pause: bool = False) -> bool:
        p.prep, p.prep_paused = list(items), pause
        vu = p.prep_coming()
        p.prep, p.prep_paused = [preparee(1, B)], False
        return vu

    attend = preparee(3, "essaiPrep02", status="preparing", stage="download", step="en attente")
    bloque, vrai_bloque = {"oui": True}, K.sources.youtube_blocked
    K.sources.youtube_blocked = lambda: bloque["oui"]
    c.verifier(liste() is False and liste(preparee(1, B)) is False and liste(attend) is False
               and liste({**attend, "retry_at": 0.0}) is False and liste({**attend, "id": B}) is True
               and liste(attend, {**attend, "id": B, "retry_at": K.time.monotonic() + 60}) is False
               and liste(attend, pause=True) is False and liste({**attend, "stage": "separate"}, pause=True) is False
               and liste({**attend, "stage": "separate", "separating": True}, pause=True) is True,
               "liste de préparation : finie, suspendue, ou dont le reste attend YouTube (bloqué, ou nouvel essai plus tard), elle "
               "ne retient pas le cache ; un retrait de voix en cours, si, même liste suspendue")
    bloque["oui"] = False
    c.verifier(liste(attend) is True and liste({**attend, "stage": "separate"}) is True
               and liste({**attend, "status": "error", "stage": "error"}) is False,
               "YouTube laisse télécharger : la chanson qui attend son tour retient le cache ; une chanson en échec, non")
    K.sources.youtube_blocked = vrai_bloque

    c.titre("16. le cache et la soirée se croisent ; le serveur ne rend rien ; fiche remplacée")
    chanson(H, fiche(tard), 8)
    envois.clear()

    async def sante() -> dict:   # ce que /healthz dit de la salle
        return json.loads((await K.healthz(types.SimpleNamespace(app={"party": p}))).text)

    def choisie_pendant(wav, language="auto", stop=None):
        p.now = element(41, H, au_cache(H))   # prise dans les chansons prêtes pendant son contrôle : elle démarre
        time.sleep(0.4)                       # le serveur transcrit : le temps de lire /healthz pendant le contrôle
        return transcrire(wav, language, stop)

    P.remote_transcribe = choisie_pendant
    p.recheck = True
    p.wake_hearer.set()
    await c.jusqu_a(lambda: p.checking == H, 5, 0.02)
    pendant = await sante()
    fini = await c.jusqu_a(lambda: "ear" in au_cache(H) and len(envois) >= 2, 15, 0.05)
    await asyncio.sleep(0.3)
    P.remote_transcribe = transcrire
    apres = await sante()
    c.verifier((pendant.get("checking"), pendant.get("to_check")) == (H, 1) and (apres.get("checking"), apres.get("to_check")) == (None, 0),
               "/healthz dit quelle fiche est en cours de contrôle et combien attendent ; plus rien une fois le contrôle fini",
               [(s.get("checking"), s.get("to_check")) for s in (pendant, apres)])
    c.verifier(fini and p.now is not None and p.now["lyrics"] == au_cache(H) and p.now["lyrics"]["ear"].get("moved", [0])[0] == 4
               and envois == [{"t": "lyrics", "qid": 41, "lyrics": p.now["lyrics"]}, {"t": "toast", "text": "Paroles recalées à l'oreille"}]
               and appels().count(8) == 1,
               "une chanson entrée dans la file pendant son contrôle : elle reçoit ses paroles contrôlées, l'écran qui la joue "
               "aussi, avec un mot ; une seule demande", ([(m.get("t"), m.get("qid"), m.get("text")) for m in envois], appels()[-3:]))
    p.now = None
    chanson(I, fiche(JUSTE), 9)
    chanson(J, fiche(JUSTE), 10)

    def en_retard_pour_une(wav, language="auto", stop=None):
        rendu = transcrire(wav, language, stop)
        if serveur["appels"][-1]["chanson"] != 9:
            return rendu
        P._transcribe_missed += 1   # comme un délai dépassé : la demande est partie pour rien
        return None

    P.remote_transcribe = en_retard_pour_une
    n0, j0 = len(serveur["appels"]), len(c.journal)
    p.recheck = True
    p.wake_hearer.set()
    await c.jusqu_a(lambda: appels()[n0:].count(9) >= 3 and "ear" in au_cache(J), 15, 0.05)
    p.recheck = True
    p.wake_hearer.set()
    await asyncio.sleep(0.5)
    P.remote_transcribe = transcrire
    c.verifier(appels()[n0:] == [9, 10, 9, 9] and "ear" not in au_cache(I) and p.to_check == 0
               and sum("trois demandes restées sans réponse" in x for x in c.journal[j0:]) == 1,
               "serveur en retard pour une fiche du cache : la suivante passe, elle est redemandée après, trois fois en tout, puis "
               "plus de la soirée (même quand le cache est relu)", appels()[n0:])
    (K.CACHE / f"{I}.lyrics.json").unlink()
    chanson(L, {**fiche(faux), "words": [0, 16]}, 11)   # la fiche d'une autre chanson, que le modèle d'alignement ne suit pas
    p.refined.add(L)
    p.rescan = False
    p.wake_refiner.clear()
    p.recheck = True
    p.wake_hearer.set()
    fini = await c.jusqu_a(lambda: "ear" in au_cache(L), 15, 0.05)
    await asyncio.sleep(0.2)
    c.verifier(fini and au_cache(L).get("heard") is True and "words" not in au_cache(L) and L not in p.refined and p.rescan is True
               and p.wake_refiner.is_set() and (K.CACHE / f"{L}.lyrics.fiche.json").exists(),
               "fiche du cache remplacée par la transcription : ses nouvelles paroles repassent par l'alignement mot à mot, même "
               "si la fiche y était déjà passée depuis le lancement", (au_cache(L).get("heard"), L in p.refined, p.rescan))

    c.titre("17. le cache est relu quand il reçoit des fiches, sinon de loin en loin")
    chanson(M, fiche(JUSTE), 12)
    n0 = len(serveur["appels"])
    p.wake_hearer.set()
    await asyncio.sleep(0.5)
    c.verifier(len(serveur["appels"]) == n0, "tout est contrôlé, une fiche arrive sans rien dire : le cache n'est pas relu à chaque tour",
               appels()[n0:])
    K.CACHE_SCAN = 0.3   # dix minutes en service
    p.recheck = True     # ce que font l'alignement mot à mot et la préparation à l'avance quand ils laissent une fiche
    p.wake_hearer.set()
    fini = await c.jusqu_a(lambda: "ear" in au_cache(M), 15, 0.05)
    c.verifier(fini and appels()[n0:] == [12], "le cache a reçu des fiches (`recheck`) : relu tout de suite, la fiche est contrôlée",
               appels()[n0:])
    chanson(N, fiche(JUSTE), 13)
    fini = await c.jusqu_a(lambda: "ear" in au_cache(N), 15, 0.05)
    c.verifier(fini and appels()[n0:] == [12, 13], "sans rien dire : elle est trouvée à la lecture suivante du cache (CACHE_SCAN)",
               appels()[n0:])

    c.titre("18. de la soirée au cache, d'une fiche à la suivante : sans attendre la minute")
    K.CACHE_SCAN, K.HEAR_EVERY = 600.0, 30.0   # comme en service : entre deux tours, seuls les réveils font avancer
    await asyncio.sleep(0.3)                    # le tour en cours s'achève ; le suivant n'aura lieu qu'à un réveil
    R, S, T = "essaiCach15", "essaiCach16", "essaiCach17"
    serveur["rend"][17] = entendu()
    r = element(51, R, chanson(R, fiche(JUSTE), 14))
    chanson(S, fiche(JUSTE), 16)
    chanson(T, fiche(JUSTE), 17)
    p.queue, n0 = [r], len(serveur["appels"])
    p.recheck = True
    p.wake_hearer.set()
    fini = await c.jusqu_a(lambda: all("ear" in au_cache(v) for v in (R, S, T)), 8, 0.05)
    c.verifier(fini and appels()[n0:] == [14, 16, 17],
               "un seul réveil : la chanson de la soirée, puis les deux fiches du cache, l'une derrière l'autre", appels()[n0:])
    K.HEAR_EVERY = 0.05
    tache.cancel()
    await asyncio.gather(tache, return_exceptions=True)


asyncio.run(soiree())
c.bilan()
