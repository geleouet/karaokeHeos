"""Les paroles transcrites à l'oreille pour une chanson sans fiche de paroles (remote_transcribe, heard_lines,
hear_lyrics), contre un faux serveur local.

Le faux serveur suit le contrat convenu avec le vrai : il annonce `transcribe` dans sa santé, reçoit la voix
seule en FLAC mono 16 kHz et la langue demandée, rend un JSON de segments et de mots datés. Aucun modèle n'est
chargé, et les paroles de l'essai sont inventées. Vérifie le cas normal (ce qui part, ce qui revient), tout ce
qui doit laisser la chanson sans paroles comme avant (pas de serveur, serveur qui ne transcrit pas, occupé,
réponse fausse, trop peu de texte, transcription coupée dans calcul.txt), le découpage en lignes, ce qui est
écarté (génériques de sous-titres, texte « entendu » là où personne ne chante), et la suite de la chaîne : un
recalage ne les efface pas, la passe mot à mot garde leurs temps de mots, process_clip les demande. Puis le cas
courant d'un serveur pris au moment de la préparation : la chanson est prête sans paroles, sa voix reste
gardée, et la demande est refaite plus tard (hear_ready, hear_again), par l'appli tant que la chanson attend
son tour ou qu'elle joue (karaoke.hearer).
"""

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import numpy as np  # noqa: E402
from aiohttp import web  # noqa: E402

c.exiger_ffmpeg()
P = c.appli("processing")

# Paroles inventées pour l'essai : une phrase par reprise de la « voix » de _commun.voix (1,5 s toutes les 2,5 s).
PHRASES = ("Ce soir on chante", "Les voisins écoutent", "La lampe du salon", "Clignote en rythme",
           "Encore un refrain", "Personne ne dort", "On recommence", "Jusqu'au matin")
RUSSE = ("Сегодня вечером поём", "Соседи тоже слушают", "Лампа в гостиной", "Мигает в такт",
         "Ещё один припев", "Никто не спит", "Начинаем снова", "До самого утра")


def segment(texte: str, debut: float, duree: float = 1.5, proba: float = 0.9) -> dict:
    """Un segment comme le serveur les rend : le texte, et ses mots répartis également sur sa durée."""
    mots = texte.split()
    return {"start": debut, "end": debut + duree, "text": " " + texte,
            "words": [{"word": " " + m, "start": round(debut + duree * k / len(mots), 3),
                       "end": round(debut + duree * (k + 1) / len(mots), 3), "probability": proba}
                      for k, m in enumerate(mots)]}


def segments(textes) -> list[dict]:
    return [segment(texte, 0.5 + 2.5 * i) for i, texte in enumerate(textes)]


class Faux:
    """Le faux serveur : /karaoke/health, /karaoke/transcribe, /karaoke/jobs/{id}, /karaoke/jobs/{id}/file."""

    def __init__(self):
        self.mode, self.hits, self.jobs, self.asked, self.textes, self.langue = "ok", [], {}, [], PHRASES, "fr"
        self.plus: dict = {}   # ce que le serveur déclare en plus dans sa réponse (word_shift, onset)

    async def health(self, req):
        self.hits.append(f"{req.method} {req.path}")
        data = {"status": "ok", "accepting": self.mode != "occupe", "busy": "carte prise" if self.mode == "occupe" else None,
                "align": False}
        if self.mode != "sans":
            data["transcribe"] = self.mode != "refuse"
        return web.json_response(data)

    async def transcribe(self, req):
        self.hits.append(f"{req.method} {req.path}")
        body = await req.read()
        self.asked.append({"type": req.headers.get("Content-Type"), "langue": req.query.get("language"), "magic": body[:4],
                           "rate": (body[18] << 12) | (body[19] << 4) | (body[20] >> 4), "channels": ((body[20] >> 1) & 7) + 1,
                           "bits": (((body[20] & 1) << 4) | (body[21] >> 4)) + 1,
                           "frames": ((body[21] & 15) << 32) | int.from_bytes(body[22:26], "big")})
        if self.mode == "503":
            return web.json_response({"code": "GPU_BUSY", "message": "carte prise"}, status=503)
        if self.mode == "bruit":
            rendu = b"ceci n'est pas du JSON"
        elif self.mode == "liste":
            rendu = b"[]"
        elif self.mode == "vide":
            rendu = json.dumps({"language": "fr"}).encode()
        else:
            textes = self.textes[:2] if self.mode == "peu" else self.textes
            rendu = json.dumps({"language": self.langue, "language_probability": 0.98, "duration": 20.0, "model": "essai",
                                "segments": segments(textes), **self.plus}, ensure_ascii=False).encode()
        job = f"t{len(self.jobs) + 1}"
        self.jobs[job] = rendu
        return web.json_response({"id": job, "kind": "transcribe", "status": "QUEUED", "eta_s": 1}, status=202)

    async def job(self, req):
        self.hits.append(f"{req.method} {req.path}")
        jid = req.match_info["id"]
        if self.mode == "lent":   # le calcul n'en finit pas
            return web.json_response({"id": jid, "kind": "transcribe", "status": "RUNNING", "eta_s": 60})
        return web.json_response({"id": jid, "kind": "transcribe", "status": "DONE",
                                  "result": {"url": f"/karaoke/jobs/{jid}/file", "compute_s": 0.2}})

    async def cancel(self, req):
        self.hits.append(f"{req.method} {req.path}")
        return web.json_response({"id": req.match_info["id"], "kind": "transcribe", "status": "CANCELLED"})

    async def file(self, req):
        self.hits.append(f"{req.method} {req.path}")
        return web.Response(body=self.jobs[req.match_info["id"]], content_type="application/json")


fake, PORT, pret = Faux(), c.port(), threading.Event()


def serve():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    site_app = web.Application(client_max_size=100 << 20)
    site_app.add_routes([web.get("/karaoke/health", fake.health), web.post("/karaoke/transcribe", fake.transcribe),
                         web.get("/karaoke/jobs/{id}", fake.job), web.get("/karaoke/jobs/{id}/file", fake.file),
                         web.delete("/karaoke/jobs/{id}", fake.cancel)])
    runner = web.AppRunner(site_app, access_log=None)   # le journal ne doit porter que ce que l'appli dit
    loop.run_until_complete(runner.setup())
    loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", PORT).start())
    pret.set()
    loop.run_forever()


threading.Thread(target=serve, daemon=True).start()
if not pret.wait(10):
    raise SystemExit("le faux serveur n'a pas démarré")

DUREE = 20.0
chant = c.voix(DUREE, niveau=0.25)                               # une « voix » fabriquée, 8 phrases…
voix = np.interp(np.arange(int(DUREE * P.WORD_SR)) * (c.SR / P.WORD_SR), np.arange(chant.shape[1]), chant[0]).astype(np.float32)
ACTIF = P.vocal_activity(chant)                                  # …et le masque « quelqu'un chante » de l'appli


def run(mode, langue="auto"):
    fake.mode = mode
    n0, j0 = len(fake.hits), len(c.journal)
    out = P.remote_transcribe(voix, langue)
    return out, fake.hits[n0:], c.journal[j0:]


c.titre("1. pas de serveur déclaré, puis un serveur qui ne transcrit pas")
out, hits, dit = run("ok")
c.verifier(out is None and not hits and not P.can_hear(), "sans voxtral.txt : aucune requête")
P.REMOTE_FILE.write_text(f"http://127.0.0.1:{PORT}\n", encoding="utf-8")
for mode, quoi in (("sans", "santé sans champ « transcribe »"), ("refuse", "« transcribe » faux")):
    out, hits, dit = run(mode)
    c.verifier(out is None and hits == ["GET /karaoke/health"] and not dit and P._transcribe_off_until == 0.0,
               f"{quoi} : pas de transcription, une seule question, pas un mot au journal", (hits, dit))

c.titre("2. cas normal")
out, hits, dit = run("ok", "ru")
c.verifier(isinstance(out, dict) and len(out.get("segments") or []) == len(PHRASES), "transcription rendue : un segment par phrase")
c.verifier(hits[:2] == ["GET /karaoke/health", "POST /karaoke/transcribe"] and hits[-1].endswith("/file"),
           "échanges : santé, demande, suivi, fichier", hits)
sent = fake.asked[-1]
c.verifier(sent["type"] == "audio/flac" and sent["magic"] == b"fLaC" and sent["rate"] == P.WORD_SR and sent["channels"] == 1
           and sent["bits"] == 16 and sent["frames"] == len(voix), "voix envoyée : FLAC mono 16 kHz 16 bits, tous ses échantillons", sent)
c.verifier(sent["langue"] == "ru", "la langue demandée est transmise", sent["langue"])
c.verifier(any("voix transcrite" in ligne for ligne in dit) and not any("à la source" in ligne for ligne in dit),
           "passage noté au journal (rien sur des corrections que le serveur ne déclare pas)", dit)
# le serveur peut corriger lui-même ses temps : il le déclare, et le journal le garde (c'est ce qui dit, après coup,
# avec quels temps une fiche a été faite)
fake.plus = {"word_shift": 0.2, "onset": "duration2+attack0.3"}
out, hits, dit = run("ok")
c.verifier(out is not None and out.get("onset") == "duration2+attack0.3"
           and any("à la source : mots retardés de 0.20 s, reprises recalées (duration2+attack0.3)" in ligne for ligne in dit),
           "serveur qui déclare ses corrections (word_shift, onset) : le journal les donne", dit)
fake.plus = {"word_shift": "beaucoup", "onset": "x" * 200 + "\nfausse ligne de journal"}
out, hits, dit = run("ok")
c.verifier(out is not None and any("voix transcrite" in ligne for ligne in dit)
           and not any("à la source" in ligne or "fausse ligne" in ligne for ligne in dit),
           "déclarations mal formées : la transcription est prise, rien d'elles ne passe au journal", dit)
fake.plus = {}
out, hits, dit = run("ok", "klingon")
c.verifier(out is not None and fake.asked[-1]["langue"] == "auto", "langue que le serveur ne connaît pas : « auto »", fake.asked[-1]["langue"])

c.titre("3. serveur occupé, réponses fausses")
for mode, quoi in (("occupe", "carte prise (accepting faux)"), ("503", "carte prise entre-temps (503)")):
    out, hits, dit = run(mode)
    c.verifier(out is None and P._transcribe_off_until == 0.0 and any("pas de transcription" in ligne for ligne in dit),
               f"{quoi} : rien de rendu, le journal le dit, le serveur n'est pas laissé de côté", (hits, dit))
for mode, quoi in (("bruit", "autre chose que du JSON"), ("liste", "une liste"), ("vide", "un objet sans segments")):
    P._transcribe_off_until = 0.0
    out, hits, dit = run(mode)
    cote = P._transcribe_off_until > time.monotonic() + 500
    out2, hits2, dit2 = run("ok")
    c.verifier(out is None and cote and out2 is None and not hits2 and any("a échoué" in ligne for ligne in dit),
               f"{quoi} : refusé, transcription laissée de côté dix minutes (aucune requête ensuite)", (hits, dit))
c.verifier(P._remote_off_until == 0.0 and P._align_off_until == 0.0 and P.remote_ready(),
           "le retrait de la voix et l'alignement, eux, passent toujours par le serveur")
P._transcribe_off_until = 0.0
# un calcul de fond qui doit laisser la place (contrôle d'une fiche quand une chanson attend le retrait de sa voix),
# puis un serveur en retard : la demande est comptée comme partie pour rien (hear_missed)
court, comptees = voix[: 2 * P.WORD_SR], P.hear_missed()
fake.mode, tours, n0 = "lent", [], len(fake.hits)
out = P.remote_transcribe(court, "auto", lambda: tours.append(1) or len(tours) >= 2)
c.verifier(out is None and any(h.startswith("DELETE /karaoke/jobs/") for h in fake.hits[n0:]) and P.hear_missed() == comptees
           and P._transcribe_off_until == 0.0,
           "« laisse la place » pendant le calcul : il est annulé chez le serveur, et rien n'est retenu contre lui", fake.hits[n0:])
delai, P.REMOTE_WAIT, n0 = P.REMOTE_WAIT, 1.5, len(fake.hits)   # deux secondes de voix : 2 s de délai en tout
out = P.remote_transcribe(court)
P.REMOTE_WAIT = delai
c.verifier(out is None and any(h.startswith("DELETE /karaoke/jobs/") for h in fake.hits[n0:]) and P.hear_missed() == comptees + 1
           and P._transcribe_off_until > time.monotonic() + 500,
           "serveur en retard : calcul annulé, demande comptée comme partie pour rien, transcription laissée de côté dix minutes", fake.hits[n0:])
P._transcribe_off_until = 0.0
fake.mode = "ok"

c.titre("4. des segments aux lignes affichées (heard_lines)")
lignes = P.heard_lines({"segments": segments(PHRASES)})
c.verifier([ln["text"] for ln in lignes] == list(PHRASES), "une ligne par phrase, le texte tel quel", [ln["text"] for ln in lignes])
c.verifier(all(len(ln["w"]) == len(ln["text"].split()) and ln["w"][0] == ln["t"] and ln["w"] == sorted(ln["w"]) and ln["end"] > ln["t"]
               for ln in lignes) and all(b["t"] >= a["end"] for a, b in zip(lignes, lignes[1:])),
           "un temps par mot, croissants ; des lignes qui se suivent sans se chevaucher", lignes[:2])
longue = "On laisse tourner le même disque encore une fois, pendant que la pluie tombe doucement sur les toits de la ville"
lignes = P.heard_lines({"segments": [segment(longue, 1.0, 9.0)]})
textes = [ln["text"] for ln in lignes]
c.verifier(len(lignes) == 3 and max(map(len, textes)) <= P.HEARD_LINE + 10
           and " ".join(textes).lower().replace(",", "") == longue.lower().replace(",", ""),
           "phrase de 112 caractères : trois lignes, aucune trop longue, pas un mot perdu", textes)
c.verifier(textes[0].endswith("fois") and all(t[0].isupper() for t in textes) and not any(t.endswith(",") for t in textes),
           "coupée après la virgule ; majuscule en tête de ligne, pas de virgule en fin", textes)
c.verifier(all(len(ln["w"]) == len(ln["text"].split()) for ln in lignes) and lignes[1]["t"] > lignes[0]["w"][-1],
           "chaque ligne garde les temps de ses mots", [ln["w"] for ln in lignes])
lignes = P.heard_lines({"segments": [segment("Reste encore un peu. La nuit est longue", 1.0, 4.0)]})
c.verifier([ln["text"] for ln in lignes] == ["Reste encore un peu", "La nuit est longue"], "fin de phrase : on passe à la ligne",
           [ln["text"] for ln in lignes])
tenue = {"start": 1.0, "end": 5.0, "text": " Oh je reviens", "words": [
    {"word": " Oh", "start": 1.0, "end": 1.4, "probability": 0.9}, {"word": " je", "start": 4.0, "end": 4.2, "probability": 0.9},
    {"word": " reviens", "start": 4.2, "end": 5.0, "probability": 0.9}]}
lignes = P.heard_lines({"segments": [tenue]})
TOT = P.HEARD_EARLY   # la transcription date les mots un peu tôt : chaque début est retardé d'autant
c.verifier([(ln["text"], ln["t"]) for ln in lignes] == [("Oh", round(1.0 + TOT, 2)), ("Je reviens", round(4.0 + TOT, 2))],
           "silence de plus de 2 s dans une phrase : deux lignes (débuts retardés de l'avance connue de la transcription)",
           [(ln["text"], ln["t"]) for ln in lignes])
tenue["words"][1]["start"], tenue["words"][1]["end"] = 2.6, 2.9
lignes = P.heard_lines({"segments": [tenue]})
c.verifier([ln["text"] for ln in lignes] == ["Oh je reviens"], "note tenue (1,2 s entre deux mots) : la phrase reste entière",
           [ln["text"] for ln in lignes])
masque = np.zeros(200, bool)
masque[:100] = True   # quelqu'un chante pendant les dix premières secondes seulement
melange = [segment(PHRASES[0], 0.5), segment("Sous-titres réalisés par la communauté d'Amara.org", 3.0),
           segment(PHRASES[1], 5.5, proba=0.1), segment(PHRASES[2], 14.0), segment(PHRASES[3], 8.0),
           "pas un segment", {"start": 9.5, "end": 9.9, "text": " abîmé", "words": [{"word": None}, "x", {"start": 1}]}]
lignes = P.heard_lines({"segments": melange}, masque)
c.verifier([ln["text"] for ln in lignes] == [PHRASES[0], PHRASES[3]],
           "écartés : générique de sous-titres, segment dont le modèle doute, texte placé dans un silence, champs abîmés",
           [ln["text"] for ln in lignes])
colle = {"start": 1.0, "end": 3.0, "text": " Tiens ! voilà", "words": [
    {"word": " Tiens", "start": 1.0, "end": 1.5, "probability": 0.9}, {"word": " !", "start": 1.5, "end": 1.6, "probability": 0.9},
    {"word": " voilà  l'été", "start": 2.0, "end": 3.0, "probability": 0.9}]}
lignes = P.heard_lines({"segments": [colle]})
c.verifier([ln["text"] for ln in lignes] == ["Tiens!", "Voilà l'été"] and lignes[1]["w"] == [round(2.0 + TOT, 2), round(2.5 + TOT, 2)],
           "ponctuation seule collée au mot d'avant ; « mot » fait de deux : un temps chacun", [(ln["text"], ln["w"]) for ln in lignes])
# un mot qui suit un silence est daté dans ce silence : il revient au premier instant où quelqu'un chante
chante = np.zeros(100, bool)
chante[30:60] = True   # on chante de 3 à 6 s
reprise = {"start": 1.8, "end": 5.0, "text": " Reste encore un peu", "words": [
    {"word": " Reste", "start": 1.8, "end": 3.4, "probability": 0.9}, {"word": " encore", "start": 3.4, "end": 4.0, "probability": 0.9},
    {"word": " un", "start": 4.0, "end": 4.3, "probability": 0.9}, {"word": " peu", "start": 4.3, "end": 5.0, "probability": 0.9}]}
lignes = P.heard_lines({"segments": [reprise]}, chante)
c.verifier(len(lignes) == 1 and lignes[0]["t"] == round(3.0 + TOT, 2) and lignes[0]["w"] == [round(x + TOT, 2) for x in (3.0, 3.4, 4.0, 4.3)],
           "premier mot daté 1,2 s avant que la voix reprenne : ramené à la reprise ; les mots suivants gardent leur instant",
           lignes and (lignes[0]["t"], lignes[0]["w"]))
lignes = P.heard_lines({"segments": [reprise]})
c.verifier(len(lignes) == 1 and lignes[0]["t"] == round(1.8 + TOT, 2), "sans masque « quelqu'un chante » : l'instant de la transcription, à l'avance près",
           lignes and lignes[0]["t"])
court = {"start": 1.8, "end": 5.0, "text": " Reste encore", "words": [
    {"word": " Reste", "start": 1.8, "end": 2.4, "probability": 0.9}, {"word": " encore", "start": 2.4, "end": 5.0, "probability": 0.9}]}
lignes = P.heard_lines({"segments": [court]}, np.concatenate([np.zeros(24, bool), np.ones(36, bool)]))   # on chante à partir de 2,4 s
c.verifier(len(lignes) == 1 and lignes[0]["w"] == [round(2.3 + TOT, 2), round(2.4 + TOT, 2)],
           "mot daté tout entier dans un silence : il est chanté juste avant le suivant", lignes and lignes[0]["w"])
# le serveur peut retarder lui-même les mots : il le déclare (`word_shift`), et l'appli n'ajoute alors plus rien
lignes = P.heard_lines({"segments": [reprise], "word_shift": 0.2}, chante)
c.verifier(len(lignes) == 1 and lignes[0]["t"] == 3.0 and lignes[0]["w"] == [3.0, 3.4, 4.0, 4.3] and lignes[0]["end"] == 5.0,
           "réponse qui déclare son décalage (word_shift) : aucun retard ajouté ici, le premier mot revient toujours à la reprise de la voix",
           lignes and (lignes[0]["t"], lignes[0]["w"], lignes[0]["end"]))
lignes = P.heard_lines({"segments": [reprise], "word_shift": "beaucoup"}, chante)
c.verifier(len(lignes) == 1 and lignes[0]["t"] == round(3.0 + TOT, 2), "word_shift qui n'est pas un nombre : ignoré, le retard d'ici s'applique",
           lignes and lignes[0]["t"])

c.titre("5. hear_lyrics : le fichier de paroles")
paroles = c.CACHE / "essaiOREILLE.lyrics.json"
c.CACHE.mkdir(parents=True, exist_ok=True)
fake.mode, fake.textes, fake.langue = "ok", PHRASES, "fr"
etapes: list[str] = []
j0 = len(c.journal)
rendu = P.hear_lyrics({"title": "Chanson d'essai"}, voix, ACTIF, paroles, etapes.append)
ecrit = json.loads(paroles.read_text(encoding="utf-8")) if paroles.exists() else {}
c.verifier(rendu is not None and rendu == ecrit and ecrit.get("found") is True and ecrit.get("heard") is True and ecrit.get("sure") is True
           and ecrit.get("language") == "fr" and len(ecrit.get("lines") or []) == len(PHRASES) and "partial" not in ecrit and ecrit.get("rev"),
           "écrit et rendu : trouvées, transcrites à l'oreille (`heard`), langue reconnue, toutes les lignes",
           {k: v for k, v in ecrit.items() if k != "lines"})
c.verifier(etapes == ["paroles à l'oreille"] and fake.asked[-1]["langue"] == "auto" and ecrit.get("confidence", 0) > 0.9,
           "étape annoncée ; titre en caractères latins : langue « auto » ; tout le chant est couvert", (etapes, ecrit.get("confidence")))
c.verifier(any("paroles transcrites à l'oreille : 8 lignes" in ligne for ligne in c.journal[j0:]), "le journal le dit", c.journal[j0:])
fake.textes = PHRASES[:4]
rendu = P.hear_lyrics({"title": "Chanson d'essai"}, voix, ACTIF, paroles)
c.verifier(rendu is not None and rendu.get("partial") is True and 0.4 < rendu["confidence"] < 0.6,
           "la moitié du chant sans paroles : `partial`", rendu and rendu.get("confidence"))
fake.textes, fake.langue = RUSSE, "ru"
rendu = P.hear_lyrics({"title": "Песня для проверки"}, voix, ACTIF, paroles)
c.verifier(rendu is not None and fake.asked[-1]["langue"] == "ru" and all(ln.get("tr") for ln in rendu["lines"]) and rendu["language"] == "ru",
           "titre en cyrillique : russe demandé, et chaque ligne reçoit sa phonétique", rendu and rendu["lines"][:1])
peu = c.CACHE / "essaiPEU.lyrics.json"
j0 = len(c.journal)
fake.mode = "peu"
rendu = P.hear_lyrics({"title": "Chanson d'essai"}, voix, ACTIF, peu)
ecrit = json.loads(peu.read_text(encoding="utf-8")) if peu.exists() else None
c.verifier(rendu == ecrit and rendu is not None and rendu.get("found") is False and rendu.get("heard") is False
           and any("transcription écartée" in ligne for ligne in c.journal[j0:]),
           "deux lignes seulement : pas de quoi faire des paroles ; le fichier dit « écouté, rien » (`heard` faux), le journal aussi", ecrit)
fake.mode = "ok"
ailleurs = c.CACHE / "essaiCOUPE.lyrics.json"
P.TUNING_FILE.write_text("transcription = 0\n", encoding="utf-8")
n0 = len(fake.hits)
rendu = P.hear_lyrics({"title": "Chanson d'essai"}, voix, ACTIF, ailleurs)
c.verifier(rendu is None and not fake.hits[n0:] and not P.can_hear() and not ailleurs.exists(),
           "« transcription = 0 » dans calcul.txt : aucune requête, rien d'écrit")
P.TUNING_FILE.unlink()

c.titre("6. un recalage ne les efface pas (attach_lyrics sans fiche)")
P.search_lyrics = lambda info: ([], [])   # LRCLIB ne connaît pas la chanson
avant = paroles.read_text(encoding="utf-8")
rendu = P.attach_lyrics({"title": "Песня для проверки"}, ACTIF, paroles)
c.verifier(rendu.get("heard") is True and paroles.read_text(encoding="utf-8") == avant, "toujours pas de fiche : les paroles transcrites restent en place")
neuf = c.CACHE / "essaiSANSRIEN.lyrics.json"
rendu = P.attach_lyrics({"title": "Chanson d'essai"}, ACTIF, neuf)
c.verifier(rendu.get("found") is False and json.loads(neuf.read_text(encoding="utf-8")).get("found") is False,
           "chanson sans fiche ni transcription : « introuvables », comme avant")

c.titre("7. la passe mot à mot garde les temps de mots de la transcription")
fake.textes, fake.langue = PHRASES, "fr"
entendu = P.hear_lyrics({"title": "Chanson d'essai"}, voix, ACTIF, paroles)
temps = [ln["w"] for ln in entendu["lines"]]
np.save(paroles.with_suffix(".voice.npy"), voix.astype(np.float16))
paroles.with_suffix(".emis.npy").unlink(missing_ok=True)


def bouchon(wav, threads, stop=None, span=None):   # le modèle de ce poste : n'importe quoi, il ne suivra aucune ligne
    x = np.random.default_rng(9).standard_normal(((len(wav) - P.WORD_WIN) // P.WORD_STRIDE + 1, len(P.WORD_LABELS))) * 2
    return (x - np.log(np.exp(x).sum(1, keepdims=True))).astype(np.float16)


P.word_emissions = bouchon
rendu = P.word_align(c.CACHE / "essaiOREILLE.mp4", c.CACHE / "essaiOREILLE.kara.mp4", paroles, 2)
c.verifier(rendu is not None and rendu.get("heard_w") == temps and rendu.get("words") is not None, "la passe tourne ; les temps de la transcription sont gardés à part",
           rendu and rendu.get("words"))
suivies = rendu["words"][0] if rendu else -1
c.verifier(rendu is not None and all("w" in ln and len(ln["w"]) == len(ln["text"].split()) for ln in rendu["lines"])
           and sum(ln["w"] == w for ln, w in zip(rendu["lines"], temps)) >= len(temps) - suivies,
           "une ligne que le modèle ne suit pas retrouve ses temps de mots", (suivies, [ln.get("w") for ln in rendu["lines"]][:2]) if rendu else "")

c.titre("8. chaîne complète (process_clip), séparation donnée par l'essai")


def matiere(vid: str):
    fond = c.accompagnement(DUREE, 0.2)
    c.clip(c.CACHE / f"{vid}.mp4", fond + chant)
    wav = P.decode_audio(c.CACHE / f"{vid}.mp4")
    n = min(wav.shape[1], fond.shape[1])
    vocals, accomp = np.zeros_like(wav), np.zeros_like(wav)
    vocals[:, :n], accomp[:, :n] = chant[:, :n], fond[:, :n]
    P.separate = lambda w, threads, on_local=lambda: None: (vocals.copy(), accomp.copy())


vid = "essaiCHAINE"
matiere(vid)
fake.mode = "ok"
etapes = []
rendu = P.process_clip(c.CACHE / f"{vid}.mp4", c.CACHE / f"{vid}.kara.mp4", c.CACHE / f"{vid}.lyrics.json", {"title": "Chanson d'essai"}, 2, etapes.append)
c.verifier(rendu.get("heard") is True and len(rendu.get("lines") or []) == len(PHRASES) and "paroles à l'oreille" in etapes,
           "chanson sans fiche : la chaîne demande la transcription et rend ses paroles", etapes)
c.verifier(abs(fake.asked[-1]["frames"] - DUREE * P.WORD_SR) < 0.02 * DUREE * P.WORD_SR and fake.asked[-1]["channels"] == 1,
           "c'est la voix seule du clip qui est partie", fake.asked[-1])
c.verifier((c.CACHE / f"{vid}.lyrics.voice.npy").exists() and json.loads((c.CACHE / f"{vid}.lyrics.json").read_text(encoding="utf-8")).get("heard") is True,
           "paroles écrites ; la voix reste gardée pour la passe mot à mot")
c.titre("9. serveur pris à la préparation : la chanson est prête sans paroles, la demande est refaite plus tard (hear_again)")
vid = "essaiCHAINE2"
matiere(vid)
fichiers = (c.CACHE / f"{vid}.mp4", c.CACHE / f"{vid}.kara.mp4", c.CACHE / f"{vid}.lyrics.json")
fake.mode = "occupe"
rendu = P.process_clip(*fichiers, {"title": "Chanson d'essai"}, 2, etapes.append)
c.verifier(rendu.get("found") is False and "heard" not in rendu and fichiers[1].exists() and (c.CACHE / f"{vid}.lyrics.voice.npy").exists(),
           "serveur pris : la chanson passe sans paroles, comme avant ; sa voix reste gardée pour redemander", rendu)
n0 = len(fake.hits)
c.verifier(P.hear_ready() is False and fake.hits[n0:] == ["GET /karaoke/health"],
           "« peut-on demander maintenant ? » : non, une seule question au serveur", fake.hits[n0:])
n0 = len(fake.hits)
c.verifier(P.hear_again({"title": "Chanson d'essai"}, *fichiers) is None and fake.hits[n0:] == ["GET /karaoke/health"]
           and "heard" not in json.loads(fichiers[2].read_text(encoding="utf-8")),
           "demande faite quand même : rien d'envoyé, rien de changé, on pourra redemander", fake.hits[n0:])
for mode, quoi in (("refuse", "serveur qui ne transcrit pas"), ("ok", "serveur libre")):
    fake.mode = mode
    c.verifier(P.hear_ready() is (mode == "ok"), f"{quoi} : « peut-on demander maintenant ? » dit {'oui' if mode == 'ok' else 'non'}")
P.TUNING_FILE.write_text("transcription = 0\n", encoding="utf-8")
n0 = len(fake.hits)
c.verifier(P.hear_ready() is False and P.hear_again({"title": "Chanson d'essai"}, *fichiers) is None and not fake.hits[n0:],
           "transcription coupée dans calcul.txt : non, sans aucune requête")
P.TUNING_FILE.unlink()
rendu = P.hear_again({"title": "Chanson d'essai"}, *fichiers)
c.verifier(rendu is not None and rendu.get("heard") is True and len(rendu["lines"]) == len(PHRASES)
           and json.loads(fichiers[2].read_text(encoding="utf-8")) == rendu and (c.CACHE / f"{vid}.lyrics.voice.npy").exists(),
           "serveur libre : les paroles arrivent et sont écrites ; la voix reste pour la passe mot à mot")
n0 = len(fake.hits)
c.verifier(P.hear_again({"title": "Chanson d'essai"}, *fichiers) == rendu and not fake.hits[n0:],
           "paroles en place : elles sont rendues telles quelles, plus aucune requête")
(c.CACHE / f"{vid}.lyrics.voice.npy").unlink()
fichiers[2].write_text(json.dumps({"found": False, "lines": [], "offset": 0.0}), encoding="utf-8")
(c.CACHE / f"{vid}.niveau.json").write_text(json.dumps({"ref": ".kara.mp4", "pending": [".mp4"]}), encoding="utf-8")
n0 = len(fake.hits)
c.verifier(P.hear_again({"title": "Chanson d'essai"}, *fichiers) is None and not fake.hits[n0:],
           "voix non gardée et son du clip en cours de mise à niveau : on attend, aucune requête")
(c.CACHE / f"{vid}.niveau.json").unlink()
rendu = P.hear_again({"title": "Chanson d'essai"}, *fichiers)
c.verifier(rendu is not None and rendu.get("heard") is True and len(rendu["lines"]) == len(PHRASES)
           and abs(fake.asked[-1]["frames"] - DUREE * P.WORD_SR) < 0.02 * DUREE * P.WORD_SR,
           "voix non gardée (chanson d'une soirée passée) : c'est le clip moins sa version karaoké qui part", fake.asked[-1])
vid = "essaiCHAINE3"
matiere(vid)
fichiers = (c.CACHE / f"{vid}.mp4", c.CACHE / f"{vid}.kara.mp4", c.CACHE / f"{vid}.lyrics.json")
fake.mode = "peu"
rendu = P.process_clip(*fichiers, {"title": "Chanson d'essai"}, 2, etapes.append)
n0 = len(fake.hits)
c.verifier(rendu.get("found") is False and rendu.get("heard") is False and not (c.CACHE / f"{vid}.lyrics.voice.npy").exists()
           and P.hear_again({"title": "Chanson d'essai"}, *fichiers) == rendu and not fake.hits[n0:],
           "écouté, rien à en tirer : sans paroles, voix effacée, et on ne redemande pas", rendu)

c.titre("10. dans l'appli (karaoke.hearer) : la demande refaite tant que la chanson attend son tour ou qu'elle joue")
K = c.appli("karaoke")
K.HEAR_EVERY = 0.05   # une demande par minute en service
vid = "essaiCHAINE2"
fichiers = (c.CACHE / f"{vid}.mp4", c.CACHE / f"{vid}.kara.mp4", c.CACHE / f"{vid}.lyrics.json")
SANS = {"found": False, "lines": [], "offset": 0.0}


def article(qid: int) -> dict:
    fichiers[2].write_text(json.dumps(SANS), encoding="utf-8")   # comme à la sortie d'une préparation, serveur pris
    return {"qid": qid, "id": vid, "title": "Chanson d'essai", "mode": "kara", "duration": 20, "by": "Essai", "uid": "u-essai",
            "status": "ready", "stage": "ready", "step": "sans paroles", "info": {}, "lyrics": dict(SANS)}


async def tour() -> None:
    party = K.Party(c.SALLE, c.RELAIS)
    envoyes: list[dict] = []

    async def to_tvs(m: dict) -> None:
        envoyes.append(m)

    def aux_ecrans() -> list[str]:
        return [m["t"] for m in envoyes if m.get("t") in ("lyrics", "toast")]

    party.to_tvs = to_tvs
    item = article(1)
    attente = {**article(2), "id": "essaiATTEND", "status": "queued", "stage": "separate"}
    party.queue += [item, attente]
    fake.mode = "ok"
    n0 = len(fake.hits)
    tache = asyncio.create_task(K.hearer(party))
    await asyncio.sleep(0.5)
    c.verifier(not fake.hits[n0:] and not item["lyrics"].get("found"),
               "une chanson attend le retrait de sa voix : la carte du serveur est pour elle, aucune requête", fake.hits[n0:])
    fake.mode = "occupe"
    party.queue.remove(attente)
    await asyncio.sleep(0.6)
    pris = fake.hits[n0:]
    c.verifier(not item["lyrics"].get("found") and len(pris) >= 2 and set(pris) == {"GET /karaoke/health"},
               "serveur pris : la chanson reste sans paroles, la question est reposée à chaque tour", pris[:4])
    fake.mode = "ok"
    arrive = await c.jusqu_a(lambda: item["lyrics"].get("found"), 15)
    c.verifier(arrive and item["lyrics"].get("heard") is True and item["step"] is None and not aux_ecrans(),
               "serveur libre : les paroles arrivent dans la file, « sans paroles » disparaît, rien ne part aux écrans (elle ne joue pas)",
               (item["step"], aux_ecrans()))
    c.verifier(party.wake_refiner.is_set(), "l'alignement mot à mot est réveillé pour passer derrière")
    party.queue.clear()
    item = article(3)
    party.now = item
    arrive = await c.jusqu_a(lambda: item["lyrics"].get("found"), 15)
    recu = [m for m in envoyes if m.get("t") == "lyrics"]
    c.verifier(arrive and aux_ecrans() == ["lyrics", "toast"] and recu[0]["qid"] == 3 and recu[0]["lyrics"].get("heard") is True,
               "chanson en cours : l'écran reçoit les paroles en route, avec un mot d'avertissement", aux_ecrans())
    tache.cancel()
    # une chanson du cache qui entre dans la file : le téléchargeur réveille la tâche, sans attendre son tour
    K.HEAR_EVERY = 60.0
    party.now = None
    item = article(4)
    party.queue.append(item)
    tache = asyncio.create_task(K.hearer(party))
    await asyncio.sleep(0.5)
    n0 = len(fake.hits)
    c.verifier(not item["lyrics"].get("found") and not fake.hits[n0:], "sans réveil : rien avant le tour d'une minute")
    party.wake_hearer.set()
    arrive = await c.jusqu_a(lambda: item["lyrics"].get("found"), 15)
    c.verifier(arrive and item["lyrics"].get("heard") is True and not party.wake_hearer.is_set(),
               "réveillée à l'entrée d'une chanson du cache : les paroles arrivent sans attendre la minute")
    tache.cancel()
    c.verifier(K.prep_step("paroles à l'oreille", 200, True) == ("paroles à l'oreille", 0.05 * 200 + 25),
               "l'étape « paroles à l'oreille » annonce son attente aux téléphones")


asyncio.run(tour())

c.bilan()
