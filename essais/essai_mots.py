"""L'alignement mot à mot des paroles, sans le modèle : ce qu'il « entend » est fabriqué, les paroles sont inventées.

Vérifie : romanize ; align_words et apply_words (lignes ramenées sur la voix, ligne que le modèle n'entend
pas, mot non entendu replacé entre ses voisins) ; word_align de bout en bout sur un fichier de paroles (calage
juste, fiche d'une version plus longue rattrapée, calage douteux confirmé, texte seul posé sur la voix, texte
d'une autre chanson laissé à l'estime) ; puis karaoke.refiner : l'ordre de passage (file, chanson qui joue,
cache), les paroles affinées envoyées à l'écran en cours de chanson, la place laissée au retrait de la voix.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import numpy as np  # noqa: E402

P = c.appli("processing")
K = c.appli("karaoke")

DUREE = 62.0
DEBUTS = [8.0, 13.0, 18.0, 23.0, 28.0, 42.0, 47.0, 52.0, 57.0]   # où chaque ligne est vraiment chantée : deux couplets
TEXTES = ["le banc est vert", "la table est mise", "le chat dort bien", "la porte est close", "un train passe loin",
          "le banc est vide", "la table est prete", "le chat part vite", "la porte est verte"]
ETRANGER = [" ".join(["fgj", "kqw", "xyz"][(i + k) % 3] + "fgjkqwxyz"[i] for k in range(3)) for i in range(9)]   # aucune lettre commune
LETTRE, RIEN, ENTRE_MOTS = 3, 1, 10   # en tranches de 20 ms : une lettre, le « rien » qui la suit, le silence entre deux mots
SUR = 0.95                            # probabilité que le modèle fabriqué donne à une lettre qu'il entend


def entendu(sourdes=(), mots_sourds=()):
    """Ce qu'un modèle sans défaut entendrait de TEXTES chantés à DEBUTS : (émissions, vérité par ligne —
    début de chaque mot et instant de la dernière lettre). `sourdes` : lignes qu'il n'entend pas (un chœur) ;
    `mots_sourds` : (ligne, mot) qu'il n'entend pas."""
    # Hors des lettres : « rien » à 0,90. Sur une lettre : elle à SUR (0,95), les autres au plus bas. Une lettre
    # que le modèle n'entend pas se pose ainsi dans un silence, pas sur le son d'une voisine (avec un « rien »
    # plus probable que les lettres chantées, l'alignement lui donnait une tranche de la ligne d'à côté).
    T = int(DUREE * P.WORD_RATE)
    e = np.full((T, len(P.WORD_LABELS)), np.log(0.10 / 27), np.float32)
    e[:, 0] = np.log(0.90)
    vrai = []
    for i, (texte, debut) in enumerate(zip(TEXTES, DEBUTS)):
        g = int(round(debut * P.WORD_RATE))
        mots = []
        for k, mot in enumerate(texte.split()):
            mots.append(round(g / P.WORD_RATE, 2))
            for lettre in P.romanize(mot):
                if i not in sourdes and (i, k) not in mots_sourds:
                    e[g:g + LETTRE] = np.log(0.02 / 26)
                    e[g:g + LETTRE, 0] = np.log(0.03)
                    e[g:g + LETTRE, P.WORD_INDEX[lettre]] = np.log(SUR)
                g += LETTRE + RIEN
            g += ENTRE_MOTS - RIEN
        vrai.append({"w": mots, "last": round((g - ENTRE_MOTS - 1) / P.WORD_RATE, 2)})
    return e.astype(np.float16), vrai


def lignes(decalage=0.0, textes=TEXTES, decalage_2=None) -> list[dict]:
    """Les lignes d'une fiche : à `decalage` s de la voix (`decalage_2` pour le 2e couplet)."""
    out = []
    for i, (texte, d) in enumerate(zip(textes, DEBUTS)):
        t = round(d + (decalage if i < 5 or decalage_2 is None else decalage_2), 2)
        out.append({"t": t, "end": round(t + 3.0, 2), "text": texte})
    return out


def debuts(lines) -> list[float]:
    return [float(ln["t"]) for ln in lines]


EMIS, VRAI = entendu()

c.titre("1. l'alphabet du modèle (romanize)")
for mot, attendu in (("L'été", "l'ete"), ("Ёжик", "yozhik"), ("cœur", "coeur"), ("«Привет!»", "privet"), ("’aujourd’hui’", "aujourd'hui"),
                     ("123", ""), ("щи", "shchi")):
    c.verifier(P.romanize(mot) == attendu, f"« {mot} » s'épelle « {attendu} »", P.romanize(mot))

c.titre("2. align_words et apply_words (émissions fabriquées)")
fiche = lignes(0.4)
al = P.align_words(EMIS.astype(np.float32), [dict(ln) for ln in fiche])
c.verifier(al is not None and [a["w"] for a in al] == [v["w"] for v in VRAI] and [a["last"] for a in al] == [v["last"] for v in VRAI],
           "fiche en retard de 0,4 s : le début de chaque mot et la dernière lettre de chaque ligne sont retrouvés à la tranche près",
           al and [a["w"] for a in al][:2])
c.verifier(all(abs(a["p"] - SUR) < 0.01 and a["x"] == 1.0 and a["peaks"] == LETTRE * len(t.replace(" ", "")) for a, t in zip(al, TEXTES)),
           "confiance de chaque ligne : celle que le modèle donne à ses lettres ; tout ce qu'il entend est expliqué par le texte")
n = P.apply_words(fiche, al)
c.verifier(n == 9 and debuts(fiche) == DEBUTS and [ln["w"] for ln in fiche] == [v["w"] for v in VRAI] and all(ln["p"] == SUR for ln in fiche),
           "les neuf lignes sont ramenées sur la voix, chacune avec le début de ses mots", debuts(fiche))
c.verifier([ln["end"] for ln in fiche] == [round(v["last"] + 0.3, 2) for v in VRAI],
           "une ligne finit 0,3 s après sa dernière lettre : le balayage s'arrête quand le texte est chanté", [ln["end"] for ln in fiche])
sourd, _ = entendu(sourdes={2})
fiche = lignes(0.4)
al = P.align_words(sourd.astype(np.float32), [dict(ln) for ln in fiche])
n = P.apply_words(fiche, al)
c.verifier(n == 8 and al[2]["p"] < 0.01 and fiche[2]["t"] == 18.4 and "w" not in fiche[2] and fiche[2]["end"] == 21.4
           and debuts(fiche[:2] + fiche[3:]) == DEBUTS[:2] + DEBUTS[3:],
           "ligne que le modèle n'entend pas (chœur) : elle garde le temps de la fiche, ses voisines sont suivies", (n, al[2]["p"], fiche[2]))
sourd, _ = entendu(mots_sourds={(4, 1)})
fiche = lignes(-0.3)
al = P.align_words(sourd.astype(np.float32), [dict(ln) for ln in fiche])
n = P.apply_words(fiche, al)
c.verifier(n == 9 and al[4]["wp"][1] < P.WORD_HEARD and fiche[4]["w"] == [28.0, 28.31, 28.92, 29.5] and VRAI[4]["w"] == [28.0, 28.34, 28.92, 29.5],
           "mot non entendu dans une ligne suivie : replacé entre ses voisins au prorata du texte (28,31 s ; chanté à 28,34 s)", (al[4]["wp"], fiche[4].get("w")))
c.verifier(P.align_words(EMIS.astype(np.float32), [{"t": 1.0, "end": 2.0, "text": "123 !"}]) is None
           and P.align_words(EMIS[:1].astype(np.float32), lignes()) is None, "rien à épeler, ou pas de son : pas d'alignement")
serrees = [{"t": 0.0, "end": 1.0, "text": t} for t in TEXTES * 4]
c.verifier(P.align_words(EMIS.astype(np.float32), serrees) is None,
           "36 lignes entassées au même instant, impossibles à faire tenir même en desserrant leurs fenêtres : renoncement")

# ---------- word_align : un fichier de paroles, les émissions gardées à côté ----------
c.titre("3. word_align de bout en bout (émissions gardées : ni modèle ni son)")
dossier = c.TRAVAIL / "mots"
dossier.mkdir()


def poser(nom: str, lines: list[dict], emis=EMIS, dans: Path = dossier, **champs) -> Path:
    lyr = dans / f"{nom}.lyrics.json"
    lyr.write_text(json.dumps({"found": True, "artist": "Groupe Essai", "track": "La Chanson du banc", "offset": 0.0, "sure": True,
                               "rev": "avant", "lines": lines, **champs}, ensure_ascii=False), encoding="utf-8")
    if emis is not None:
        np.save(lyr.with_suffix(".emis.npy"), emis)
    return lyr


def aligner(lyr: Path) -> dict:
    return P.word_align(lyr.with_name("absent.mp4"), lyr.with_name("absent.kara.mp4"), lyr, 2)


lyr = poser("juste", lignes(0.4))
r = aligner(lyr)
c.verifier(r == json.loads(lyr.read_text(encoding="utf-8")) and r["words"] == [9, 9] and debuts(r["lines"]) == DEBUTS
           and r["base"] == [[ln["t"], ln["end"]] for ln in lignes(0.4)] and r["rev"] not in ("avant", None) and "rescue" not in r and r["sure"] is True,
           "calage juste à 0,4 s près : neuf lignes affinées sur neuf, les temps d'avant gardés dans `base`, `rev` changé, fichier réécrit",
           {k: r.get(k) for k in ("words", "rev", "rescue", "sure")})
r2 = aligner(lyr)
c.verifier(r2 == r, "rejoué : même résultat (on repart des temps de `base`)")
lyr = poser("longue", lignes(0.0, decalage_2=20.0))
r = aligner(lyr)
c.verifier(r["rescue"] == [-20.0, 0.0] and debuts(r["lines"]) == DEBUTS and r["words"] == [9, 9] and r["sure"] is True
           and any("calage faux rattrapé" in ln for ln in c.journal),
           "fiche d'une version plus longue (2e couplet 20 s trop tard, calage qui se disait sûr) : lignes déplacées là où le modèle les entend",
           {k: r.get(k) for k in ("rescue", "words", "sure")})
lyr = poser("douteux", lignes(0.4), sure=False, check=True)
r = aligner(lyr)
c.verifier(r["sure"] is True and r["words"] == [9, 9] and debuts(r["lines"]) == DEBUTS and "check" not in r and r["rescue"] == [-0.4, -0.4],
           "calage annoncé douteux, que le modèle confirme : il devient sûr, et la vérification demandée est faite",
           {k: r.get(k) for k in ("rescue", "words", "sure", "check")})
estime = [{"t": 5.0 + 6.0 * i, "end": 9.0 + 6.0 * i, "text": t} for i, t in enumerate(TEXTES)]
lyr = poser("texte-seul", [dict(ln) for ln in estime], sure=False, untimed=True, loose=True)
r = aligner(lyr)
c.verifier(debuts(r["lines"]) == DEBUTS and "loose" not in r and r["untimed"] is True and r["sure"] is True and r["words"] == [9, 9]
           and all("w" in ln for ln in r["lines"]),
           "texte seul, posé à l'estime : le modèle le pose sur la voix, la feuille qui défile n'a plus lieu d'être",
           {k: r.get(k) for k in ("loose", "untimed", "sure", "words")})
autre = [{**ln, "text": t} for ln, t in zip(estime, ETRANGER)]
lyr = poser("texte-etranger", [dict(ln) for ln in autre], sure=False, untimed=True, loose=True)
r = aligner(lyr)
c.verifier(r["loose"] is True and r["sure"] is False and r["words"] == [0, 9] and [(ln["t"], ln["end"]) for ln in r["lines"]]
           == [(ln["t"], ln["end"]) for ln in autre] and not any("w" in ln for ln in r["lines"]),
           "texte d'une autre chanson : le modèle ne le reconnaît pas, les lignes restent à l'estime, et on n'y revient pas",
           {k: r.get(k) for k in ("loose", "sure", "words")})
lyr = poser("sans-paroles", [], found=False)
c.verifier(aligner(lyr) is None and json.loads(lyr.read_text(encoding="utf-8"))["rev"] == "avant", "chanson sans paroles : rien n'est fait, rien n'est écrit")

# ---------- karaoke.refiner ----------
X, Y, Z, W, V = "essaiMots0X", "essaiMots0Y", "essaiMots0Z", "essaiMots0W", "essaiMots0V"
modele = []


def chanson_du_cache(vid: str, lines: list[dict], **champs) -> dict:
    for suffixe in (".mp4", ".kara.mp4"):
        (K.CACHE / f"{vid}{suffixe}").write_bytes(b"")
    return json.loads(poser(vid, lines, dans=K.CACHE, **champs).read_text(encoding="utf-8"))


def element(qid: int, vid: str, lyrics: dict, **plus) -> dict:
    return {"qid": qid, "id": vid, "title": f"Chanson d'essai {qid}", "mode": "kara", "duration": DUREE, "by": "Essai", "uid": "u-essai",
            "status": "ready", "stage": "ready", "step": None, "info": {}, "lyrics": lyrics, **plus}


async def affinage() -> None:
    c.titre("4. dans l'appli : karaoke.refiner (vraie salle d'essai, faux écran, modèle jamais appelé)")
    P.word_emissions = lambda *a, **k: modele.append("word_emissions")
    P.vocals_16k = lambda *a, **k: modele.append("vocals_16k")
    party = K.Party(c.SALLE, c.RELAIS)
    P.word_model_ready = lambda: False
    await asyncio.wait_for(K.refiner(party), 5)
    c.verifier(any("pas d'alignement mot à mot" in ln for ln in c.journal), "sans le modèle sur ce poste : l'affinage se retire, en le disant")

    P.word_model_ready = lambda: True
    envois = []

    async def to_tvs(msg: dict) -> None:
        envois.append(msg)

    party.to_tvs = to_tvs
    x = element(1, X, chanson_du_cache(X, lignes(0.4)))
    y = element(2, Y, chanson_du_cache(Y, lignes(0.0, decalage_2=20.0)))
    chanson_du_cache(Z, lignes(-0.3))
    chanson_du_cache(W, [], found=False)
    party.queue, party.now = [x], y
    c.verifier(K.unrefined_cache() == [X, Y, Z] and K.refinable(X, x["lyrics"]) and not K.refinable(W, {"found": False}),
               "chansons du cache à affiner : celles qui ont des paroles, un clip et sa version karaoké", K.unrefined_cache())
    tache = asyncio.create_task(K.refiner(party))
    fini = await c.jusqu_a(lambda: {X, Y, Z} <= party.refined and party.refining is None and len(envois) >= 2, 30, 0.05)
    ordre = [ln.split("paroles de ")[1].split(" ")[0] for ln in c.journal if "affinées mot à mot en" in ln]
    c.verifier(fini and ordre == [X, Y, Z], "ordre de passage : la chanson qui attend son tour, celle qui joue, puis le cache", ordre)
    c.verifier(x["lyrics"].get("words") == [9, 9] and debuts(x["lyrics"]["lines"]) == DEBUTS,
               "la chanson de la file porte ses paroles affinées", x["lyrics"].get("words"))
    c.verifier(len(envois) == 2 and envois[0] == {"t": "lyrics", "qid": 2, "lyrics": y["lyrics"]} and y["lyrics"].get("rescue") == [-20.0, 0.0]
               and envois[1] == {"t": "toast", "text": "Paroles recalées sur la voix"},
               "la chanson qui joue : ses paroles affinées partent à l'écran, avec un mot quand elles viennent de sauter (calage faux rattrapé)",
               [m.get("t") for m in envois])
    enregistre = json.loads(party.queue_file.read_text(encoding="utf-8")) if party.queue_file.exists() else {}
    c.verifier((enregistre.get("now") or {}).get("lyrics", {}).get("words") == [9, 9] and enregistre.get("room") == c.SALLE,
               "la file enregistrée porte les paroles affinées (un redémarrage ne les perd pas)")
    c.verifier(json.loads((K.CACHE / f"{Z}.lyrics.json").read_text(encoding="utf-8")).get("words") == [9, 9] and W not in party.refined
               and K.unrefined_cache() == [] and modele == [],
               "la chanson du cache est affinée sur place ; celle sans paroles est laissée ; le modèle n'a jamais été appelé", modele)
    v = element(3, V, chanson_du_cache(V, lignes(0.4)))
    party.queue += [v, element(4, W, {"found": False}, status="preparing", stage="separate")]
    party.wake_refiner.set()
    await asyncio.sleep(0.5)
    c.verifier(V not in party.refined and party.refining is None and "words" not in v["lyrics"],
               "une chanson attend le retrait de sa voix : l'affinage lui laisse la place")
    tache.cancel()
    await asyncio.gather(tache, return_exceptions=True)


asyncio.run(affinage())
c.bilan()
