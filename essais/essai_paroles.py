"""Les paroles : lecture des fiches, translittération, et calage ligne à ligne sur une voix fabriquée.

Vérifie, sans réseau (LRCLIB simulé) et avec des paroles inventées : parse_lrc, parse_plain, spread_lines,
crammed, transliterate, title_match, guess_artist_track ; le calage d'une fiche sur la voix (fit_lyrics : un
clip qui ajoute une intro), couplet par couplet (block_offsets, refine_blocks : une pause raccourcie), le choix
entre plusieurs fiches (choose_lyrics) ; puis toute la chaîne attach_lyrics : fiches écartées, fiche retenue,
calage douteux, fiche d'une version plus longue, texte seul, rien trouvé, LRCLIB en panne, chanson gardée avec
sa voix, paroles russes translittérées.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import numpy as np  # noqa: E402

P = c.appli("processing")


def temps(lines) -> list[tuple]:
    return [(ln["t"], ln["end"], ln["text"]) for ln in lines]


# ---------- 1 : les fiches et leur texte ----------
c.titre("1. lecture des fiches")
LRC = ("\ufeff[00:01.50]premiere ligne inventee\n[00:05.00] deuxieme ligne \n[00:07:25]troisieme ligne\n[00:20.00]\n"
       "[00:30.00][00:10.00]refrain repete\n[ar:Artiste]\nligne sans temps\n[00:40.00]oh\n[00:40.30]ah\n")
lues = P.parse_lrc(LRC)
c.verifier(temps(lues) == [(1.5, 5.0, "premiere ligne inventee"), (5.0, 7.25, "deuxieme ligne"), (7.25, 10.0, "troisieme ligne"),
                           (10.0, 13.04, "refrain repete"), (30.0, 33.04, "refrain repete"), (40.0, 40.8, "oh"), (40.3, 42.02, "ah")],
           "fiche synchronisée : temps en centièmes (point ou deux-points), ligne répétée, lignes dans l'ordre, repères sans texte "
           "et lignes sans temps ignorés ; une ligne finit avec la suivante, ou quand son texte est chanté, jamais avant 0,8 s", temps(lues))
c.verifier(P.crammed(lues) == 1 and P.crammed(lues[:5]) == 0, "lignes entassées (moins de 0,5 s avant la suivante) : comptées")
TEXTE = ("\u200b[Couplet 1]\nPremiere ligne   inventee\n\n(x2)\nRefrain :\nDeuxieme ligne\nПрипев:\n  Troisieme ligne  \n(Refrain)\nbis\n"
         "Quatrieme (bis) ligne\nPont de pierre sur la riviere tranquille\n" + "la " * 90)
lues = P.parse_plain(TEXTE)
c.verifier(lues == ["Premiere ligne inventee", "Deuxieme ligne", "Troisieme ligne", "Quatrieme (bis) ligne",
                    "Pont de pierre sur la riviere tranquille", ("la " * 90).strip()[:200]],
           "texte seul : repères de structure (« [Couplet 1] », « (x2) », « Refrain : », « Припев: », « bis ») et lignes vides "
           "retirés, espaces resserrés, ligne trop longue coupée à 200 caractères", lues)
c.verifier(len(P.parse_plain("\n".join(f"ligne {i}" for i in range(400)))) == 300, "texte seul : 300 lignes au plus")
estime = P.spread_lines(["aaaa", "bbbbbbbbbbbb", "cc"], 100)
c.verifier([(ln["t"], ln["end"]) for ln in estime] == [(8.0, 9.94), (32.57, 35.39), (73.52, 75.24)],
           "temps à l'estime sans voix isolée : de 8 % à 94 % de la durée, au prorata de la longueur des lignes", estime)
c.verifier(P.spread_lines(["aaaa", "bb"], None)[0]["t"] == 15.0, "… durée inconnue : 3 min 30, intro de 15 s au plus")
chant = np.zeros(700, bool)
chant[200:300] = chant[500:600] = True
estime = P.spread_lines(["aaaa", "bbbbbbbbbbbb", "cc"], 100, chant)
c.verifier(all(abs(ln["t"] - t) <= 0.1 for ln, t in zip(estime, (20.0, 25.7, 55.2))) and estime[-1]["end"] <= 60.0,
           "temps à l'estime avec voix isolée : les lignes se partagent le temps chanté, pas les silences", estime)

c.titre("2. translittération, titres")
for russe, attendu in (("Его друг ест хлеб", "Iévo drouk iést khlép"), ("учиться", "outchitsa"), ("Боится", "Boitsa"),
                       ("нового", "novovo"), ("много", "mnogo"), ("синего", "sinévo"), ("моего", "moiévo"), ("пьеса", "piésa"),
                       ("что", "chto"), ("Привет, friend! В лесу дождь.", "Privét, friend! V lésou dojt.")):
    c.verifier(P.transliterate(russe) == attendu, f"« {russe} » se lit « {attendu} »", P.transliterate(russe))
c.verifier(P.transliterate("Only latin text, 123") is None, "une ligne sans cyrillique n'a pas de translittération")
c.verifier(P.title_match("La Chanson du banc [du film Essai]", "Groupe Essai - La chanson du banc (clip)")
           and P.title_match("Зелёная лампа", "Песня о зелёной лампе")
           and not P.title_match("Autre morceau", "Groupe Essai - La chanson du banc") and not P.title_match("12 !", "12"),
           "le titre de la fiche doit se retrouver dans celui de la vidéo (début des mots : déclinaisons russes admises)")
info = {"artist": "Groupe Essai, Invité", "track": " La Chanson du banc ", "channel": "Groupe Essai - Topic",
        "title": "Groupe Essai - La Chanson du banc (Official Video) [HD] 4K"}
pistes = P.guess_artist_track(info)
c.verifier(pistes == [("Groupe Essai", "La Chanson du banc"), ("Groupe Essai", "La Chanson du banc"), ("La Chanson du banc", "Groupe Essai"),
                      ("", "La Chanson du banc"), ("", "Groupe Essai"), ("Groupe Essai", "Groupe Essai - La Chanson du banc"),
                      ("", "Groupe Essai - La Chanson du banc")],
           "artiste et titre à chercher, du plus sûr au moins sûr : métadonnées, titre de la vidéo nettoyé dans les deux sens, chaîne", pistes)
pistes = P.guess_artist_track({"title": "Bonjour la pluie! Le film du banc"})
c.verifier(pistes == [("", "Bonjour la pluie! Le film du banc"), ("", "Bonjour la pluie"), ("", "Le film du banc")],
           "… et chaque morceau de phrase d'un titre composé", pistes)
c.verifier(P.looks_karaoke("Chanson d'essai (Karaoké)") and P.looks_karaoke("Песня (минус)") and P.looks_karaoke("Instrumental version")
           and not P.looks_karaoke("Chanson d'essai (clip officiel)") and not P.looks_karaoke(None),
           "un titre qui s'annonce karaoké ou instrumental est reconnu (pas de recherche de paroles pour lui)")
c.verifier(P.same_script("[00:01.00]строка номер один", "Группа Проба - Песня") and not P.same_script("[00:01.00]line number one", "Группа Проба - Песня")
           and P.same_script("[00:01.00]line number one", "Groupe Essai - Chanson"),
           "titre en cyrillique : seules des paroles en cyrillique conviennent (reprises traduites écartées)")

# ---------- 2 : calage ligne à ligne sur une voix fabriquée ----------
DUREE = 62.0
DEBUTS = [8.0, 13.0, 18.0, 23.0, 28.0, 42.0, 47.0, 52.0, 57.0]   # où la voix reprend dans le clip : deux couplets
TEXTES = ["le banc est vert", "la table est mise", "le chat dort bien", "la porte est close", "un train passe loin",
          "le banc est vide", "la table est prete", "le chat part vite", "la porte est verte"]
INTRO = 7.3   # le clip commence 7,3 s avant la version dont la fiche porte les temps


def voix_fabriquee() -> np.ndarray:
    """Une note tenue pendant 3,2 s à chaque reprise, le silence ailleurs : (2, n) en float32."""
    n = int(DUREE * P.SR)
    son = (0.3 * np.sin(2 * np.pi * 220.0 * np.arange(n, dtype=np.float32) / P.SR)).astype(np.float32)
    forme = np.zeros(n, np.float32)
    for d in DEBUTS:
        forme[int(d * P.SR): int((d + 3.2) * P.SR)] = 1
    son *= forme
    return np.stack([son, son])


def fiche(debuts, textes=TEXTES) -> str:
    return "\n".join(f"[{int(t // 60):02d}:{t % 60:05.2f}]{x}" for t, x in zip(debuts, textes))


BONNE = fiche([d - INTRO for d in DEBUTS])
TEMPO = fiche([0.7 + 4.0 * i for i in range(9)])                                   # une reprise à un autre tempo
PAUSE = fiche([d - INTRO + (6.0 if d > 30 else 0.0) for d in DEBUTS])               # version à la pause plus longue de 6 s
ENTASSEE = fiche([0.7, 5.7, 10.7, 15.7, 20.7, 34.7, 34.9, 35.1, 35.3])              # fin entassée en moins d'une seconde

c.titre("3. calage d'une fiche sur la voix isolée (voix fabriquée, deux couplets)")
voix = voix_fabriquee()
active, env = P.vocal_activity(voix), P.voice_envelope(voix)
del voix
edges, restarts = P.voice_edges(env), P.voice_restarts(active)
c.verifier(len(active) == int(DUREE / P.HOP) and int(active.sum()) == 9 * 32 and len(env) == int(DUREE / P.ENV_STEP),
           "masque « quelqu'un chante » : 3,2 s par phrase, au dixième de seconde", (len(active), int(active.sum()), len(env)))
c.verifier(len(restarts) == 9 and np.allclose(restarts, DEBUTS, atol=0.001), "reprises de la voix après un silence : les neuf débuts de phrase", restarts)
c.verifier(all(P._edge_near(edges, d) > 1.5 for d in DEBUTS) and P._edge_near(edges, 9.5) < 0.3 and P._edge_near(edges, 11.2) < 0,
           "attaque de la voix : forte à chaque reprise, nulle en plein chant, négative là où la voix s'arrête")
lignes = P.parse_lrc(BONNE)
brut = P.fit_lyrics(lignes, active)
c.verifier(abs(brut["offset"] - INTRO) <= 0.15 and brut["accord"] is None and brut["covered"] >= 0.9,
           f"sans enveloppe de la voix : décalage retrouvé au dixième près ({brut['offset']:+.2f} s pour {INTRO:+.2f})", brut)
fin = P.fit_lyrics(lignes, active, edges, restarts)
c.verifier(abs(fin["offset"] - INTRO) <= 0.011 and fin["accord"] > 1.0 and fin["covered"] >= 0.9,
           f"avec l'enveloppe et les reprises : décalage exact ({fin['offset']:+.2f} s), toutes les lignes sur de la voix", fin)
c.verifier(P.anchors(np.array([ln["t"] for ln in lignes]) + fin["offset"], lignes[-1]["end"] + fin["offset"], restarts) == (9, 9),
           "les neuf reprises de la voix tombent sur un début de ligne")
c.verifier(P.fit_lyrics(lignes, np.zeros(620, bool)) == {"offset": 0.0, "covered": 0.0, "score": 0.0, "accord": None}
           and P.fit_lyrics([], active)["offset"] == 0.0, "pas de voix, ou pas de lignes : les temps de la fiche sont gardés")
pause = P.parse_lrc(PAUSE)
glob = P.fit_lyrics(pause, active, edges, restarts)
par_couplet = P.block_offsets(pause, active, glob["offset"])
c.verifier(abs(glob["offset"] - INTRO) <= 0.011 and par_couplet[:5] == [INTRO] * 5 and all(abs(o - (INTRO - 6.0)) <= 0.11 for o in par_couplet[5:]),
           "pause instrumentale raccourcie de 6 s dans le clip : le 1er couplet garde le décalage global, le 2e trouve le sien", (glob, par_couplet))
affine = P.refine_blocks(pause, [INTRO] * 5 + [INTRO - 6.0 + 0.3] * 4, INTRO, edges)
c.verifier(affine[:5] == [INTRO] * 5 and all(abs(o - (INTRO - 6.0)) <= 0.021 for o in affine[5:]),
           "couplet déplacé posé 0,3 s trop tard : ramené sur les attaques de la voix", affine)
c.verifier(P.split_blocks(pause) == [[0, 1, 2, 3, 4], [5, 6, 7, 8]], "couplets : une pause de plus de 8 s entre deux lignes coupe")

c.titre("4. choix entre plusieurs fiches")
F_TEMPO = {"id": 11, "trackName": "La Chanson du banc", "artistName": "Groupe Essai", "duration": 62, "syncedLyrics": TEMPO}
F_BONNE = {"id": 12, "trackName": "La chanson du banc (version album)", "artistName": "Groupe Essai", "duration": 55, "syncedLyrics": BONNE}
F_ENTASSEE = {"id": 17, "trackName": "La Chanson du banc", "artistName": "Groupe Essai", "duration": 62, "syncedLyrics": ENTASSEE}
choix = P.choose_lyrics([F_TEMPO, F_BONNE], active, edges, restarts)
c.verifier(choix is not None and choix[0] is F_BONNE and abs(choix[2]["offset"] - INTRO) <= 0.011,
           "voix isolée : la fiche dont les lignes tombent sur les reprises de la voix l'emporte sur celle de même durée que le clip")
choix = P.choose_lyrics([F_ENTASSEE, F_TEMPO, F_BONNE], None)
c.verifier(choix is not None and choix[0] is F_TEMPO and choix[2] is None,
           "sans voix isolée : la durée la plus proche parmi les fiches sans lignes entassées, et pas de calage")
c.verifier(P.choose_lyrics([{"id": 18, "syncedLyrics": "pas de temps ici"}], active) is None and P.choose_lyrics([], active) is None,
           "aucune fiche lisible : pas de choix")

# ---------- 3 : la chaîne complète, LRCLIB simulé ----------
c.titre("5. attach_lyrics : de la recherche au fichier de paroles (LRCLIB simulé)")
INFO = {"title": "Groupe Essai - La Chanson du banc (clip)", "duration": DUREE, "channel": "Groupe Essai"}
demandes, etapes = [], []
sortie = c.TRAVAIL / "paroles"
sortie.mkdir()


def chercher(reponse, info=INFO, voix_isolee=True, nom="essai"):
    """attach_lyrics avec un LRCLIB qui rend `reponse` (une liste de fiches, ou une erreur à lever)."""
    def faux_get(url):
        demandes.append(url)
        if isinstance(reponse, Exception):
            raise reponse
        return [dict(r) for r in reponse]

    demandes.clear()
    etapes.clear()
    P._get = faux_get
    out = sortie / f"{nom}.lyrics.json"
    rendu = P.attach_lyrics(info, active if voix_isolee else None, out, etapes.append, env if voix_isolee else None)
    return rendu, json.loads(out.read_text(encoding="utf-8"))


RECOPIE = {**F_BONNE, "id": 13, "duration": 57}
r, ecrit = chercher([F_TEMPO, F_BONNE, RECOPIE,
                     {**F_BONNE, "id": 14, "trackName": "Autre morceau", "duration": 62},
                     {**F_BONNE, "id": 15, "trackName": "La Chanson du banc", "instrumental": True, "duration": 62},
                     {"id": 16, "trackName": "La Chanson du banc", "duration": 62, "syncedLyrics": None, "plainLyrics": "texte seul"}])
c.verifier(len(demandes) == 1 and demandes[0].startswith(P.LRCLIB + "/search?") and "track_name=La+Chanson+du+banc" in demandes[0]
           and "artist_name=Groupe+Essai" in demandes[0] and etapes == ["paroles"],
           "une seule demande à LRCLIB quand la première ramène des fiches synchronisées ; l'étape « paroles » est annoncée", demandes)
c.verifier(r == ecrit and r["found"] is True and r["lrclib"] == 13 and r["length"] == 57 and r["artist"] == "Groupe Essai",
           "fiche retenue : la bonne, dans sa recopie de durée la plus proche (titre étranger et instrumental écartés) ; "
           "le fichier écrit est ce qui est rendu", {k: r.get(k) for k in ("found", "lrclib", "length", "artist")})
c.verifier(abs(r["offset"] - INTRO) <= 0.011 and np.allclose([ln["t"] for ln in r["lines"]], DEBUTS, atol=0.011)
           and [ln["text"] for ln in r["lines"]] == TEXTES and all(ln["end"] > ln["t"] + 0.8 and "tr" not in ln for ln in r["lines"]),
           "lignes posées sur la voix : chaque début à 0,01 s d'une reprise", [ln["t"] for ln in r["lines"]])
c.verifier(r["anchors"] == [9, 9] and r["sure"] is True and r["confidence"] >= 0.9 and r["accord"] > 1.0 and "check" not in r
           and len(r["rev"]) == 8 and not any("DOUTEUX" in ln for ln in c.journal),
           "calage sûr : 9 reprises sur 9, pas d'alerte", {k: r.get(k) for k in ("anchors", "sure", "confidence", "accord", "rev")})
r2, _ = chercher([F_TEMPO, F_BONNE], voix_isolee=False)
c.verifier(r2["lrclib"] == 11 and r2["offset"] == 0.0 and r2["sure"] is None and r2["anchors"] is None and r2["confidence"] is None
           and temps(r2["lines"]) == temps(P.parse_lrc(TEMPO)),
           "chanson gardée avec sa voix (pas de voix isolée) : la fiche de durée la plus proche, à ses temps, sans calage")
r3, _ = chercher([{**F_BONNE, "id": 21, "duration": 80}])
c.verifier(r3["check"] is True and r3["sure"] is True and r3["rev"] == r["rev"],
           "fiche d'une version plus longue que le clip de plus de 10 s : à vérifier par le modèle d'alignement avant le premier passage")
r4, _ = chercher([F_TEMPO])
c.verifier(r4["found"] is True and r4["sure"] is False and r4["anchors"][0] < 0.7 * r4["anchors"][1] and any("DOUTEUX" in ln for ln in c.journal),
           "seule fiche : celle d'une reprise à un autre tempo. Calage annoncé douteux", r4.get("anchors"))
r5, _ = chercher([{"id": 31, "trackName": "La Chanson du banc", "artistName": "Groupe Essai", "duration": 60,
                   "plainLyrics": "[Couplet]\n" + "\n".join(TEXTES)},
                  {"id": 32, "trackName": "La Chanson du banc", "duration": 60, "plainLyrics": "trop\ncourt"}])
c.verifier(r5["found"] is True and r5["untimed"] is True and r5["loose"] is True and r5["sure"] is False and r5["lrclib"] == 31
           and [ln["text"] for ln in r5["lines"]] == TEXTES and r5["lines"][0]["t"] == DEBUTS[0]
           and all(a["t"] < b["t"] for a, b in zip(r5["lines"], r5["lines"][1:])) and r5["lines"][-1]["end"] <= 60.2,
           "texte seul, sans fiche synchronisée : lignes à l'estime sur le temps chanté, dès la première note, marquées comme telles",
           [(float(ln["t"]), float(ln["end"])) for ln in r5.get("lines", [])])
c.verifier(len(demandes) == len(set(P.guess_artist_track(INFO))) > 1, "… après avoir essayé toutes les façons de chercher", len(demandes))
r6, ecrit = chercher([])
c.verifier(r6 == ecrit == {"found": False, "lines": [], "offset": 0.0}, "rien sur LRCLIB : chanson sans paroles, et c'est écrit")
r7, _ = chercher(OSError("panne simulée"))
c.verifier(r7 == {"found": False, "lines": [], "offset": 0.0} and sum("LRCLIB : panne simulée" in ln for ln in c.journal) == len(demandes) > 1,
           "LRCLIB en panne : chanson sans paroles, sans erreur, et c'est noté au journal")
RUSSES = ["скамейка стоит в саду", "на столе лежит хлеб", "кот спит у окна", "дверь закрыта на ключ", "поезд идёт далеко",
          "скамейка пуста", "стол уже накрыт", "кот быстро убежал", "дверь зелёного цвета"]
r8, _ = chercher([{"id": 42, "trackName": "Песня про скамейку", "artistName": "Группа Проба", "duration": 62, "syncedLyrics": BONNE},
                  {"id": 41, "trackName": "Песня про скамейку", "artistName": "Группа Проба", "duration": 55,
                   "syncedLyrics": fiche([d - INTRO for d in DEBUTS], RUSSES)}],
                 info={"title": "Группа Проба - Песня про скамейку", "duration": DUREE})
c.verifier(r8["lrclib"] == 41 and all("tr" in ln for ln in r8["lines"]) and r8["lines"][-1]["tr"] == "dvér zélionovo tsvéta"
           and r8["sure"] is True and "track_name=" in demandes[0],
           "titre en cyrillique : la fiche en cyrillique est retenue (pas la reprise traduite), chaque ligne a sa translittération",
           (r8.get("lrclib"), r8["lines"][-1] if r8.get("lines") else None))

c.bilan()
