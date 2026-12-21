"""L'écoute du modèle d'alignement confiée au serveur de calcul (remote_emissions), contre un faux serveur local.

Le faux serveur suit le contrat convenu avec le vrai : il annonce `align` dans sa santé, reçoit la voix seule en
FLAC mono 16 kHz, rend un tableau .npy (tranches, lettres) de log-probabilités. Aucun modèle n'est chargé : le
calcul sur ce poste est un bouchon. Vérifie le cas normal (ce qui part, ce qui revient, le passage sans paroles
remis à « rien »), et tout ce qui doit ramener au calcul sur ce poste : pas de serveur, serveur qui ne propose
pas ce calcul (sans un mot au journal), occupé, réponse fausse (serveur laissé de côté dix minutes).
"""

import asyncio
import io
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
LETTRES = len(P.WORD_LABELS)


def tableau(tranches: int, graine: int = 3) -> np.ndarray:
    """Des émissions plausibles : pour chaque tranche, les log-probabilités des lettres (leur somme fait 1)."""
    x = np.random.default_rng(graine).standard_normal((tranches, LETTRES)) * 2
    x -= np.log(np.exp(x).sum(1, keepdims=True))
    return x.astype(np.float16)


class Faux:
    """Le faux serveur : /karaoke/health, /karaoke/align, /karaoke/jobs/{id}, /karaoke/jobs/{id}/file."""

    def __init__(self):
        self.mode, self.hits, self.jobs, self.asked, self.rendu = "ok", [], {}, [], None

    async def health(self, req):
        self.hits.append(f"{req.method} {req.path}")
        data = {"status": "ok", "accepting": self.mode != "occupe", "busy": "carte prise" if self.mode == "occupe" else None}
        if self.mode != "sans":
            data["align"] = self.mode != "refuse"
        return web.json_response(data)

    async def align(self, req):
        self.hits.append(f"{req.method} {req.path}")
        body = await req.read()
        info = {"type": req.headers.get("Content-Type"), "magic": body[:4],
                "rate": (body[18] << 12) | (body[19] << 4) | (body[20] >> 4), "channels": ((body[20] >> 1) & 7) + 1,
                "bits": (((body[20] & 1) << 4) | (body[21] >> 4)) + 1,
                "frames": ((body[21] & 15) << 32) | int.from_bytes(body[22:26], "big"), "body": body}
        self.asked.append(info)
        if self.mode == "503":
            return web.json_response({"code": "GPU_BUSY", "message": "carte prise"}, status=503)
        total = (info["frames"] - P.WORD_WIN) // P.WORD_STRIDE + 1
        out = tableau(total)
        self.rendu = out
        buf = io.BytesIO()
        if self.mode == "court":
            np.save(buf, out[:-1])
        elif self.mode == "infini":
            bad = out.copy()
            bad[5, 3] = np.nan
            np.save(buf, bad)
        elif self.mode == "positif":
            np.save(buf, (out.astype(np.float32) + 3).astype(np.float16))
        elif self.mode == "masse":
            np.save(buf, (out.astype(np.float32) - 2).astype(np.float16))    # des nombres négatifs, pas des probabilités
        elif self.mode == "entier":
            np.save(buf, np.zeros((total, LETTRES), np.int16))
        elif self.mode == "objet":
            np.save(buf, np.array([{"piège": 1}] * 3, dtype=object), allow_pickle=True)
        elif self.mode == "bruit":
            buf.write(b"ceci n'est pas un tableau")
        else:
            np.save(buf, out)
        job = f"a{len(self.jobs) + 1}"
        self.jobs[job] = buf.getvalue()
        return web.json_response({"id": job, "status": "QUEUED", "eta_s": 1}, status=202)

    async def job(self, req):
        self.hits.append(f"{req.method} {req.path}")
        jid = req.match_info["id"]
        return web.json_response({"id": jid, "status": "DONE", "result": {"url": f"/karaoke/jobs/{jid}/file", "compute_s": 0.2}})

    async def file(self, req):
        self.hits.append(f"{req.method} {req.path}")
        return web.Response(body=self.jobs[req.match_info["id"]], content_type="application/octet-stream")


fake, PORT, pret = Faux(), c.port(), threading.Event()


def serve():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    site_app = web.Application(client_max_size=100 << 20)
    site_app.add_routes([web.get("/karaoke/health", fake.health), web.post("/karaoke/align", fake.align),
                         web.get("/karaoke/jobs/{id}", fake.job), web.get("/karaoke/jobs/{id}/file", fake.file)])
    runner = web.AppRunner(site_app, access_log=None)   # le journal ne doit porter que ce que l'appli dit
    loop.run_until_complete(runner.setup())
    loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", PORT).start())
    pret.set()
    loop.run_forever()


threading.Thread(target=serve, daemon=True).start()
if not pret.wait(10):
    raise SystemExit("le faux serveur n'a pas démarré")

DUREE = 40.0
voix = c.voix(DUREE, niveau=0.3)[0][:: 1]                       # une « voix » fabriquée…
voix = np.interp(np.arange(int(DUREE * P.WORD_SR)) * (c.SR / P.WORD_SR), np.arange(len(voix)), voix).astype(np.float32)
TOTAL = (len(voix) - P.WORD_WIN) // P.WORD_STRIDE + 1           # …en mono 16 kHz, comme le modèle l'attend


def run(mode, span=None):
    fake.mode = mode
    n0, j0 = len(fake.hits), len(c.journal)
    out = P.remote_emissions(voix, span)
    return out, fake.hits[n0:], c.journal[j0:]


c.titre("1. pas de serveur déclaré, puis un serveur qui ne propose pas l'alignement")
out, hits, dit = run("ok")
c.verifier(out is None and not hits, "sans voxtral.txt : aucune requête")
P.REMOTE_FILE.write_text(f"http://127.0.0.1:{PORT}\n", encoding="utf-8")
for mode, quoi in (("sans", "santé sans champ « align » (le serveur d'aujourd'hui)"), ("refuse", "« align » faux")):
    out, hits, dit = run(mode)
    c.verifier(out is None and hits == ["GET /karaoke/health"] and not dit and P._align_off_until == 0.0,
               f"{quoi} : calcul sur ce poste, une seule question, pas un mot au journal", (hits, dit))

c.titre("2. cas normal")
out, hits, dit = run("ok")
c.verifier(out is not None and out.shape == (TOTAL, LETTRES) and out.dtype == np.float16, "tableau rendu : une ligne par tranche de 20 ms, une colonne par lettre")
c.verifier(out is not None and np.array_equal(out, np.minimum(fake.rendu, 0)), "c'est celui du serveur, tel quel")
c.verifier(hits == ["GET /karaoke/health", "POST /karaoke/align", "GET /karaoke/jobs/a1/file"] or
           hits == ["GET /karaoke/health", "POST /karaoke/align", "GET /karaoke/jobs/a1", "GET /karaoke/jobs/a1/file"],
           "échanges : santé, demande, suivi, fichier", hits)
sent = fake.asked[-1]
c.verifier(sent["type"] == "audio/flac" and sent["magic"] == b"fLaC" and sent["rate"] == P.WORD_SR and sent["channels"] == 1
           and sent["bits"] == 16 and sent["frames"] == len(voix), "voix envoyée : FLAC mono 16 kHz 16 bits, tous ses échantillons",
           {k: v for k, v in sent.items() if k != "body"})
import subprocess  # noqa: E402

recu = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-f", "flac", "-i", "-", "-f", "f32le", "-"], input=sent["body"],
                                    capture_output=True, check=True).stdout, np.float32)
c.verifier(abs(float(np.abs(recu).max()) - 0.9) < 0.01 and abs(float(np.corrcoef(recu, voix)[0, 1])) > 0.999,
           "ramenée à une crête de 0,9, sans autre changement", float(np.abs(recu).max()))
c.verifier(any("alignement ailleurs" in ligne for ligne in dit) and "alignement ailleurs" in P.TIMES_FILE.read_text(encoding="utf-8"),
           "passage noté au journal et dans calcul-temps.txt", dit)

c.titre("3. passage sans paroles remis à « rien »")
out, hits, dit = run("ok", (10.0, 20.0))
lo, hi = int(10.0 * P.WORD_RATE), int(20.0 * P.WORD_RATE) + 1
dehors = np.concatenate([out[:lo], out[hi:]])
c.verifier(np.array_equal(out[lo:hi], fake.rendu[lo:hi]) and (dehors[:, 0] == 0).all() and (dehors[:, 1:] == -30).all(),
           "hors du passage demandé : « rien », à coup sûr, comme le calcul sur ce poste")

c.titre("4. serveur occupé : calcul sur ce poste, et on redemande à la chanson suivante")
for mode, quoi in (("occupe", "carte prise (accepting faux)"), ("503", "carte prise entre-temps (503)")):
    out, hits, dit = run(mode)
    c.verifier(out is None and P._align_off_until == 0.0 and any("alignement sur ce poste" in ligne for ligne in dit),
               f"{quoi} : rien de rendu, le journal le dit, le serveur n'est pas laissé de côté", (hits, dit))
out, hits, dit = run("ok")
c.verifier(out is not None, "la chanson suivante repasse par le serveur")

c.titre("5. réponses fausses : calcul sur ce poste, serveur laissé de côté dix minutes")
for mode, quoi in (("court", "une tranche de moins"), ("infini", "une valeur qui n'est pas un nombre"), ("positif", "des valeurs positives"),
                   ("masse", "des nombres qui ne sont pas des probabilités"), ("entier", "un tableau d'entiers"),
                   ("objet", "un tableau d'objets Python (refusé sans être reconstruit)"), ("bruit", "autre chose qu'un tableau")):
    P._align_off_until = 0.0
    out, hits, dit = run(mode)
    cote = P._align_off_until > time.monotonic() + 500
    out2, hits2, dit2 = run("ok")
    c.verifier(out is None and cote and out2 is None and not hits2 and any("a échoué" in ligne for ligne in dit),
               f"{quoi} : refusé, serveur laissé de côté (aucune requête ensuite)", (hits, dit))
c.verifier(P._remote_off_until == 0.0 and P.remote_ready(), "le retrait de la voix, lui, passe toujours par le serveur")
P._align_off_until = 0.0

c.titre("6. dans la passe mot à mot (word_align)")
vid = "essaiALIGNE"
paroles = c.CACHE / f"{vid}.lyrics.json"
lignes = [{"t": 2.0 + 3.0 * i, "end": 4.5 + 3.0 * i, "text": texte} for i, texte in
          enumerate(("la la la la", "une chanson d'essai", "que personne ne chante", "sinon une note tenue"))]


def poser() -> None:
    paroles.write_text(json.dumps({"found": True, "lines": lignes, "sure": True}, ensure_ascii=False), encoding="utf-8")
    np.save(paroles.with_suffix(".voice.npy"), voix.astype(np.float16))
    paroles.with_suffix(".emis.npy").unlink(missing_ok=True)


ici = []
P.word_emissions = lambda wav, threads, stop=None, span=None: None if stop is not None and stop() else (   # bouchon : pas de modèle
    ici.append(span) or tableau((len(wav) - P.WORD_WIN) // P.WORD_STRIDE + 1, 9))
poser()
fake.mode = "ok"
n0 = len(fake.hits)
rendu = P.word_align(c.CACHE / f"{vid}.mp4", c.CACHE / f"{vid}.kara.mp4", paroles, 2)
c.verifier(rendu is not None and not ici and "POST /karaoke/align" in fake.hits[n0:], "le serveur écoute, ce poste ne charge pas le modèle", fake.hits[n0:])
gardees = np.load(paroles.with_suffix(".emis.npy"))
c.verifier(gardees.shape == (TOTAL, LETTRES) and not paroles.with_suffix(".voice.npy").exists() and "words" in rendu,
           "ce qu'il a entendu est gardé, la voix gardée est effacée, les paroles sont écrites", rendu.get("words"))
poser()
fake.mode = "sans"
rendu = P.word_align(c.CACHE / f"{vid}.mp4", c.CACHE / f"{vid}.kara.mp4", paroles, 2)
c.verifier(rendu is not None and len(ici) == 1, "serveur qui ne le propose pas : le modèle de ce poste écoute, comme avant")
poser()
fake.mode = "ok"
n0 = len(fake.hits)
rendu = P.word_align(c.CACHE / f"{vid}.mp4", c.CACHE / f"{vid}.kara.mp4", paroles, 2, stop=lambda: True)
c.verifier(rendu is None and not fake.hits[n0:], "une chanson attend le retrait de sa voix : rien n'est demandé, l'alignement attendra")

c.bilan()
