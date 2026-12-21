"""Le retrait de la voix confié au serveur de calcul (processing.remote_separate), contre un faux serveur local.

Le faux serveur suit le contrat du vrai (santé, demande, suivi, fichier, annulation) et « sépare » en rendant
25 % et 75 % du son ; le calcul sur ce poste est un bouchon : aucun Demucs. Vérifie le cas normal (ce qui est
envoyé, ce qui revient, l'ordre et le niveau des pistes) et tout ce qui doit ramener au calcul sur ce poste :
pas de serveur déclaré, serveur occupé (on redemande à la chanson suivante), échec ou réponse fausse (serveur
laissé de côté dix minutes), calcul trop lent, jeton, serveur éteint.
"""

import asyncio
import subprocess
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
JETON = "jeton-d-essai"


def snr(ref, got):
    return 10 * np.log10(float((ref.astype(np.float64) ** 2).sum()) / max(float(((got - ref).astype(np.float64) ** 2).sum()), 1e-20))


class Faux:
    """Le faux serveur : /karaoke/health, /karaoke/separate, /karaoke/jobs/{id}, /karaoke/jobs/{id}/file."""

    def __init__(self):
        self.mode, self.token, self.hits, self.jobs, self.deleted, self.asked = "ok", None, [], {}, [], []

    def guard(self, req):
        self.hits.append(f"{req.method} {req.path}")
        if self.token and req.headers.get("Authorization") != f"Bearer {self.token}":
            raise web.HTTPUnauthorized()

    async def health(self, req):
        self.guard(req)
        busy = self.mode == "busy-health"
        return web.json_response({"status": "ok", "installed": True, "accepting": not busy, "busy": "carte prise par un autre calcul" if busy else None,
                                  "queue": 0, "running": 0, "model_loaded": True, "eta_s": 240 if busy else 0, "rate": 20.0})

    async def separate(self, req):
        self.guard(req)
        body = await req.read()
        info = {"query": dict(req.query), "type": req.headers.get("Content-Type"), "magic": body[:4],
                "rate": (body[18] << 12) | (body[19] << 4) | (body[20] >> 4), "channels": ((body[20] >> 1) & 7) + 1,
                "bits": (((body[20] & 1) << 4) | (body[21] >> 4)) + 1, "frames": ((body[21] & 15) << 32) | int.from_bytes(body[22:26], "big")}
        self.asked.append(info)
        if self.mode == "busy-503":
            return web.json_response({"code": "GPU_BUSY", "message": "carte prise par un autre calcul", "busy": True, "eta_s": 300}, status=503)
        if self.mode == "bad-400":
            return web.json_response({"code": "BAD_AUDIO", "message": "FLAC stéréo 44 100 Hz attendu"}, status=400)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "flac", "-i", "-", "-f", "f32le", "-"], input=body, capture_output=True, check=True).stdout
        mix = np.frombuffer(raw, np.float32).reshape(-1, 2)
        stems = np.concatenate([0.25 * mix, 0.75 * mix], axis=1)          # (n, 4) : voix G D, accompagnement G D
        scale = 1.0
        if self.mode == "scale":
            scale = 0.5
            stems = stems * 0.5
        if self.mode == "quiet":
            stems = stems * 0.3                                           # échelle non annoncée
        if self.mode == "short":
            stems = stems[:-100]
        if self.mode == "shift":
            stems = np.concatenate([np.zeros((3, 4), np.float32), stems[:-3]])
        out = c.TRAVAIL / "faux.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(P.SR), "-ac", "4", "-i", "-", "-c:a", "flac",
                        "-sample_fmt", "s16", str(out)], input=np.ascontiguousarray(stems, np.float32).tobytes(), capture_output=True, check=True)
        job = f"j{len(self.jobs) + 1}"
        self.jobs[job] = {"flac": out.read_bytes(), "polls": 0, "scale": scale, "frames": len(stems)}
        return web.json_response({"id": job, "status": "QUEUED", "position": 2 if self.mode == "queue-long" else 0,
                                  "eta_s": 600 if self.mode == "queue-long" else 3, "audio_seconds": len(mix) / P.SR}, status=202)

    async def job(self, req):
        self.guard(req)
        jid = req.match_info["id"]
        j = self.jobs[jid]
        j["polls"] += 1
        if self.mode == "error":
            return web.json_response({"id": jid, "status": "ERROR", "error": "mémoire de la carte épuisée (faux)"})
        if self.mode == "cancelled":
            return web.json_response({"id": jid, "status": "CANCELLED"})
        if self.mode == "slow" or (jid == "j1" and j["polls"] < 3):   # le premier calcul se fait attendre trois questions
            return web.json_response({"id": jid, "status": "RUNNING", "eta_s": 2})
        return web.json_response({"id": jid, "status": "DONE", "result": {
            "url": f"/karaoke/jobs/{jid}/file", "frames": j["frames"], "sr": P.SR, "scale": j["scale"], "seconds": 0.6, "compute_s": 0.4,
            "total_s": 0.6, "server_s": 0.6, "vram_peak_mb": 3100, "model": "htdemucs"}})

    async def cancel(self, req):
        self.guard(req)
        self.deleted.append(req.match_info["id"])
        return web.json_response({"id": req.match_info["id"], "status": "CANCELLED"})

    async def file(self, req):
        self.guard(req)
        return web.Response(body=self.jobs[req.match_info["id"]]["flac"], content_type="audio/flac")


fake, PORT, pret = Faux(), c.port(), threading.Event()


def serve():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    site_app = web.Application(client_max_size=300 << 20)
    site_app.add_routes([web.get("/karaoke/health", fake.health), web.post("/karaoke/separate", fake.separate),
                         web.get("/karaoke/jobs/{id}", fake.job), web.delete("/karaoke/jobs/{id}", fake.cancel),
                         web.get("/karaoke/jobs/{id}/file", fake.file)])
    runner = web.AppRunner(site_app)
    loop.run_until_complete(runner.setup())
    loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", PORT).start())
    pret.set()
    loop.run_forever()


threading.Thread(target=serve, daemon=True).start()
if not pret.wait(10):
    raise SystemExit("le faux serveur n'a pas démarré")

wav = c.accompagnement(25.0, niveau=0.4) + c.voix(25.0, niveau=0.4)          # 25 s de son fabriqué
local_calls = []
P.separate_here = lambda w, threads: (local_calls.append(w.shape) or (np.zeros_like(w), np.ones_like(w)))   # bouchon : pas de Demucs
told = []   # « le serveur, sollicité, n'a pas servi » : ce que l'appli apprend pour corriger l'attente annoncée


def run(mode, sound=wav):
    fake.mode = mode
    n0, d0, t0 = len(fake.hits), len(local_calls), time.time()
    told.clear()
    v, a = P.separate(sound, 4, lambda: told.append(1))
    return v, a, fake.hits[n0:], len(local_calls) - d0, time.time() - t0


c.titre("1. pas de serveur déclaré")
c.verifier(not P.remote_ready(), "sans voxtral.txt : pas de serveur de calcul attendu")
v, a, hits, local, took = run("ok")
c.verifier(local == 1 and not hits and took < 0.5 and not told, f"sans voxtral.txt : calcul sur ce poste, aucune requête ({took:.2f} s)")

c.titre("2. cas normal")
P.REMOTE_FILE.write_text(f"# serveur de calcul d'essai\nhttp://127.0.0.1:{PORT}/   # commentaire\n", encoding="utf-8")
c.verifier(P.remote_ready() and P.remote_base() == f"http://127.0.0.1:{PORT}", "avec voxtral.txt : serveur de calcul attendu, adresse lue sans barre finale")
v, a, hits, local, took = run("ok")
c.verifier(local == 0 and v.shape == wav.shape and a.shape == wav.shape and v.dtype == np.float32 and not told and v.flags.c_contiguous and a.flags.c_contiguous,
           f"résultat du serveur en {took:.1f} s, même forme que le son envoyé")
c.verifier(snr(0.25 * wav, v) > 50 and snr(0.75 * wav, a) > 50,
           f"pistes rendues dans le bon ordre et au bon niveau (fidélité {snr(0.25 * wav, v):.0f} et {snr(0.75 * wav, a):.0f} dB)")
c.verifier(hits == ["GET /karaoke/health", "POST /karaoke/separate"] + ["GET /karaoke/jobs/j1"] * 3 + ["GET /karaoke/jobs/j1/file"],
           "échanges : santé, demande, suivi jusqu'à la fin du calcul, fichier", hits)
sent = fake.asked[-1]
c.verifier(sent["query"] == {"overlap": "0.25", "shifts": "0", "model": "htdemucs"} and sent["type"] == "audio/flac",
           "demande : recouvrement, modèle, corps en FLAC", sent)
c.verifier(sent["magic"] == b"fLaC" and sent["rate"] == P.SR and sent["channels"] == 2 and sent["bits"] == 16 and sent["frames"] == wav.shape[1],
           f"son envoyé : FLAC 2 canaux, {P.SR} Hz, 16 bits, nombre d'échantillons annoncé dans l'en-tête", sent)
line = P.TIMES_FILE.read_text(encoding="utf-8").strip().splitlines()[-1] if P.TIMES_FILE.exists() else ""
c.verifier("ailleurs" in line and "pour 25 s de musique" in line, "passage noté dans calcul-temps.txt", line)

c.titre("3. son qui dépasse la pleine échelle, échelle annoncée par le serveur")
loud = (wav * (1.3 / float(np.abs(wav).max()))).astype(np.float32)
v, a, hits, local, took = run("ok", loud)
c.verifier(local == 0 and snr(0.25 * loud, v) > 50 and snr(0.75 * loud, a) > 50 and float(np.abs(a).max()) > 0.9,
           f"son au-delà de ±1 (crête {float(np.abs(loud).max()):.2f}) : rien d'écrêté (fidélité {snr(0.25 * loud, v):.0f} et {snr(0.75 * loud, a):.0f} dB)")
v, a, hits, local, took = run("scale")
c.verifier(local == 0 and snr(0.25 * wav, v) > 45 and snr(0.75 * wav, a) > 45,
           f"échelle annoncée par le serveur défaite (fidélité {snr(0.25 * wav, v):.0f} et {snr(0.75 * wav, a):.0f} dB)")

c.titre("4. serveur occupé : calcul sur ce poste tout de suite, et on redemande à la chanson suivante")
v, a, hits, local, took = run("busy-health")
c.verifier(local == 1 and hits == ["GET /karaoke/health"] and took < 1.5 and told == [1] and P.remote_ready(),
           f"carte prise (accepting faux) : calcul sur ce poste en {took:.2f} s, rien d'envoyé, l'appli prévenue que l'attente change")
v, a, hits, local, took = run("busy-503")
c.verifier(local == 1 and hits[-1] == "POST /karaoke/separate" and took < 3, f"carte prise entre-temps (503 à la demande) : calcul sur ce poste en {took:.2f} s")
n_del = len(fake.deleted)
v, a, hits, local, took = run("queue-long")
c.verifier(local == 1 and len(fake.deleted) == n_del + 1 and took < 3 and P._remote_off_until < time.monotonic(),
           f"file d'attente plus longue que le délai : job annulé, calcul sur ce poste en {took:.2f} s")
v, a, hits, local, took = run("ok")
c.verifier(local == 0, "après ces trois refus pour occupation, la chanson suivante repasse par le serveur")

c.titre("5. échecs : calcul sur ce poste, serveur laissé de côté")
for mode, why in (("error", "erreur du calcul"), ("cancelled", "job annulé par le serveur"), ("bad-400", "demande refusée (400)"), ("short", "100 échantillons de moins"),
                  ("shift", "3 échantillons de décalage"), ("quiet", "niveau faux, échelle non annoncée")):
    P._remote_off_until = 0.0
    v, a, hits, local, took = run(mode)
    off, warned = P._remote_off_until > time.monotonic() + 500, list(told)
    v2, a2, hits2, local2, took2 = run("ok")
    c.verifier(local == 1 and off and local2 == 1 and not hits2 and warned == [1] and not told and not P.remote_ready(),
               f"{why} : calcul sur ce poste ({took:.1f} s), serveur laissé de côté 10 min (aucune requête ensuite)")
P._remote_off_until = 0.0
P.REMOTE_WAIT = 1.0
n_del = len(fake.deleted)
court = np.ascontiguousarray(wav[:, : 12 * P.SR])
v, a, hits, local, took = run("slow", court)
c.verifier(local == 1 and 3.5 < took < 8 and len(fake.deleted) == n_del + 1 and P._remote_off_until > time.monotonic() and told == [1],
           f"calcul trop lent : abandon après {took:.1f} s (délai 1 s + un quart des 12 s de musique), job annulé, calcul sur ce poste")
P.REMOTE_WAIT, P._remote_off_until = 20.0, 0.0

c.titre("6. jeton")
fake.token = JETON
v, a, hits, local, took = run("ok")
c.verifier(local == 1 and hits == ["GET /karaoke/health"], "serveur à jeton, pas de jeton ici : refusé, calcul sur ce poste")
P.REMOTE_TOKEN_FILE.write_text(JETON + "\n", encoding="utf-8")
P._remote_off_until = 0.0
v, a, hits, local, took = run("ok")
c.verifier(local == 0, "avec le jeton dans voxtral-token.txt : accepté")
c.verifier(not [ln for ln in c.journal if JETON in ln], "le jeton n'apparaît nulle part dans le journal de l'appli")
fake.token = None
P.REMOTE_TOKEN_FILE.unlink()

c.titre("7. serveur éteint, fichier sans adresse")
P.REMOTE_FILE.write_text("http://127.0.0.1:9/\n", encoding="utf-8")
v, a, hits, local, took = run("ok")
c.verifier(local == 1 and took < 3.5 and P._remote_off_until < time.monotonic(), f"serveur injoignable : calcul sur ce poste après {took:.1f} s, redemandé à la chanson suivante")
P.REMOTE_FILE.write_text("# pas d'adresse\n", encoding="utf-8")
v, a, hits, local, took = run("ok")
c.verifier(local == 1 and took < 0.5, "fichier sans adresse : comme sans fichier")

c.bilan()
