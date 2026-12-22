"""La préparation d'une chanson, de son arrivée dans la file à « prête » : vrais downloader et separator, Demucs remplacé.

Un clip fabriqué (14 s) est déjà dans le cache d'essai, comme après un téléchargement ; le retrait de la voix
est un bouchon qui rend la voix et l'accompagnement dont le clip est fait ; LRCLIB est simulé. Vérifie : les
étapes et les attentes annoncées aux téléphones, les fichiers d'une chanson traitée, son niveau sonore, sa
version karaoké, ses paroles calées ; puis le serveur de calcul qui refuse (même texte, attente de ce poste),
Demucs qui échoue (chanson jouée telle quelle), le calage douteux recalé avant le premier passage, et une
chanson gardée avec sa voix.
"""

import asyncio
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import numpy as np  # noqa: E402

c.exiger_ffmpeg()
K = c.appli("karaoke")
P = c.appli("processing")
D = 14.0
PHRASES = [(1.6, 3.2), (4.8, 6.4), (8.0, 9.6), (11.2, 12.8)]     # où la « voix » chante dans le clip
TEXTES = ["le banc est vert", "la table est mise", "le chat dort bien", "la porte est close"]
AVANCE = 1.0                                                      # la fiche porte des temps en avance de 1 s sur le clip
FICHE = {"id": 7, "trackName": "La Chanson du banc", "artistName": "Groupe Essai", "duration": 13,
         "syncedLyrics": "\n".join(f"[00:{a - AVANCE:05.2f}]{t}" for (a, _), t in zip(PHRASES, TEXTES))}
TITRE = "Groupe Essai - La Chanson du banc"
MODELE = c.TRAVAIL / "clip-modele.mp4"
fond, chant = c.accompagnement(D, 0.2), c.voix(D, PHRASES, niveau=0.25)
c.clip(MODELE, fond + chant)
demandes = []


def lrclib(url: str) -> list[dict]:
    demandes.append(url)
    return [dict(FICHE)]


def retrait(wav: np.ndarray, threads: int):
    """Le bouchon de Demucs : la voix et l'accompagnement dont le clip est fait, à la longueur du son reçu."""
    n = min(wav.shape[1], fond.shape[1])
    vocals, accomp = np.zeros_like(wav), np.zeros_like(wav)
    vocals[:, :n], accomp[:, :n] = chant[:, :n], fond[:, :n]
    return vocals, accomp


def fit(a, b):
    """(gain en dB de b par rapport à a, rapport signal sur écart en dB)."""
    n = min(a.shape[-1], b.shape[-1])
    a, b = a[..., :n].astype(np.float64), b[..., :n].astype(np.float64)
    g = float((a * b).sum() / max((a * a).sum(), 1e-12))
    return 20 * np.log10(max(abs(g), 1e-9)), 10 * np.log10(((g * a) ** 2).sum() / max(float(((b - g * a) ** 2).sum()), 1e-12))


class Salle:
    """Ce que le downloader et le separator demandent à la salle, sans écran ni relais ; garde ce que les
    téléphones verraient : (état, étape, attente annoncée en secondes) à chaque changement."""

    def __init__(self):
        self.queue, self.now, self.resumed, self.refined = [], None, None, set()
        self.wake_downloader, self.wake_separator, self.wake_refiner = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.wake_hearer = asyncio.Event()   # paroles à l'oreille remises à plus tard (karaoke.hearer)
        self.vus, self.ecartees, self.dernier = [], [], None
        self.prep, self.rescan, self.prep_yt_at = [], False, 0.0   # liste de préparation : vide (essai liste_preparation)

    def prep_next(self, stage):   # rien à préparer à l'avance
        return None

    def save_prep(self):
        pass

    def catalog_changed(self):    # le nombre de chansons prêtes, annoncé aux téléphones (essai telephones)
        pass

    async def broadcast(self):
        for it in self.queue:
            eta = it.get("eta")
            cle = (it.get("status"), it.get("step"), None if eta is None else round(eta))
            if cle != self.dernier:
                self.dernier = cle
                self.vus.append((it.get("status"), it.get("step"), None if eta is None else round(eta - time.time())))

    async def maybe_start(self):
        pass

    async def to_singer(self, item, msg):
        pass

    async def drop(self, item, why, *more):
        self.ecartees.append((item["id"], why))
        self.queue.remove(item)

    def etapes(self) -> list[str]:
        out = []
        for _, etape, _ in self.vus:
            if etape and (not out or out[-1] != etape):
                out.append(etape)
        return out

    def attentes(self, etape: str) -> list[int]:
        return [w for _, e, w in self.vus if e == etape and w is not None]


async def preparer(vid: str, mode: str = "kara", titre: str = TITRE) -> tuple[Salle, dict, float]:
    """Pose le clip dans le cache, ajoute la chanson à la file et laisse l'appli la préparer."""
    shutil.copy2(MODELE, K.CACHE / f"{vid}.mp4")
    salle = Salle()
    item = {"qid": 1, "id": vid, "title": titre, "by": "essai", "uid": "u", "mode": mode, "status": "preparing",
            "stage": "download", "step": None, "duration": D}
    salle.queue.append(item)
    taches = [asyncio.create_task(K.downloader(salle)), asyncio.create_task(K.separator(salle))]
    salle.wake_downloader.set()
    t0 = time.monotonic()
    await c.jusqu_a(lambda: item["status"] == "ready" or salle.ecartees, 120, 0.05)
    await salle.broadcast()
    for t in taches:
        t.cancel()
    await asyncio.gather(*taches, return_exceptions=True)
    return salle, item, time.monotonic() - t0


def suite(voulues: list[str], vues: list[str]) -> bool:
    """`voulues` se retrouvent-elles dans `vues`, dans cet ordre (d'autres étapes peuvent s'intercaler) ?"""
    reste = iter(vues)
    return all(v in reste for v in voulues)


async def essai() -> None:
    P._get = lrclib
    P.separate_here = retrait
    P.word_model_ready = lambda: False
    dur = None

    c.titre("1. chanson neuve, sans serveur de calcul : du clip à « prête »")
    A = "essaiPrep0A"
    salle, item, pris = await preparer(A)
    dur = item["duration"]
    c.verifier(item["status"] == "ready" and item["mode"] == "kara" and item["step"] is None and not salle.ecartees and salle.wake_refiner.is_set(),
               f"la chanson est prête en version karaoké en {pris:.0f} s, rien n'est écarté", (item.get("status"), item.get("step"), salle.ecartees))
    c.verifier(suite(["vérification", "en attente du retrait de la voix", "préparation du son", "retrait de la voix", "paroles"], salle.etapes()),
               "étapes montrées aux téléphones, dans l'ordre : vérification, attente, préparation du son, retrait de la voix, paroles", salle.etapes())
    w1, w2 = salle.attentes("préparation du son"), salle.attentes("retrait de la voix")
    c.verifier(len(w1) == 1 and abs(w1[0] - (0.9 * dur + 30)) <= 2 and len(w2) == 1 and abs(w2[0] - (0.9 * dur + 20)) <= 2
               and not any("sur ce poste" in e for e in salle.etapes()),
               f"attente annoncée : celle du calcul sur ce poste ({0.9 * dur + 30:.0f} s puis {0.9 * dur + 20:.0f} s pour {dur:.0f} s de musique)", (w1, w2))
    noms = sorted(f.name[len(A):] for f in K.CACHE.glob(f"{A}*"))
    voulus = (".mp4", ".kara.mp4", f".v{K.MID_PCT}.mp4", ".m4a", ".kara.m4a", ".voice.m4a", ".jpg", ".lyrics.json", ".lyrics.activity.npy",
              ".lyrics.env.npy", ".niveau.json")
    c.verifier(all(n in noms for n in voulus) and not [n for n in noms if ".tmp" in n],
               "tous les fichiers d'une chanson traitée sont là, aucun fichier de travail", noms)
    vise = P.tuning().get("niveau", P.LEVEL_TARGET)
    niveau = P.loudness(K.CACHE / f"{A}.v{K.MID_PCT}.mp4")[0]
    marque = json.loads((K.CACHE / f"{A}.niveau.json").read_text(encoding="utf-8"))
    c.verifier(abs(niveau - vise) <= 0.75 and "pending" not in marque,
               f"fichier joué par défaut au niveau sonore commun : {niveau:.1f} LUFS pour {vise:g} visés", marque)
    g, s = fit(fond + P.GUIDE_VOICE * chant, P.decode_audio(K.CACHE / f"{A}.kara.mp4"))
    c.verifier(s >= 20 and abs(g - marque.get("total", 0.0)) <= 0.75,
               f"version karaoké = accompagnement + {P.GUIDE_VOICE:.0%} de voix, au gain de la mise à niveau près ({g:+.1f} dB, fidélité {s:.0f} dB)",
               (g, s, marque.get("total")))
    g, s = fit(chant, P.decode_audio(K.CACHE / f"{A}.voice.m4a"))
    c.verifier(s >= 15 and abs(g - (marque.get("total", 0.0) + 20 * np.log10(1 - P.GUIDE_VOICE))) <= 0.75,
               f"voix seule = ce que le clip a de plus que sa version karaoké ({g:+.1f} dB, fidélité {s:.0f} dB)")
    lyr = item.get("lyrics") or {}
    c.verifier(lyr == json.loads((K.CACHE / f"{A}.lyrics.json").read_text(encoding="utf-8")) and lyr.get("found") is True
               and lyr.get("lrclib") == FICHE["id"] and [ln["text"] for ln in lyr["lines"]] == TEXTES and len(demandes) == 1,
               "paroles trouvées (une demande à LRCLIB, simulé), jointes à la chanson et écrites dans le cache", {k: v for k, v in lyr.items() if k != "lines"})
    c.verifier(lyr.get("sure") is True and abs(lyr.get("offset", 0) - AVANCE) <= 0.11 and lyr.get("anchors") == [4, 4]
               and all(abs(ln["t"] - a) <= 0.11 for ln, (a, _) in zip(lyr.get("lines", []), PHRASES)),
               f"… et calées sur la voix : décalage {lyr.get('offset')} s pour {AVANCE} s, chaque ligne sur sa phrase",
               [ln["t"] for ln in lyr.get("lines", [])])

    c.titre("2. la même, ajoutée de nouveau")
    avant = {f.name: f.stat().st_mtime for f in K.CACHE.glob(f"{A}*")}
    salle = Salle()
    encore = {"qid": 2, "id": A, "title": TITRE, "by": "essai", "uid": "u", "mode": "kara", "status": "preparing", "stage": "download",
              "step": None, "duration": D}
    salle.queue.append(encore)
    tache = asyncio.create_task(K.downloader(salle))
    salle.wake_downloader.set()
    await c.jusqu_a(lambda: encore["status"] == "ready", 30, 0.05)
    tache.cancel()
    await asyncio.gather(tache, return_exceptions=True)
    c.verifier(encore["status"] == "ready" and encore["stage"] == "ready" and encore.get("lyrics") == lyr and salle.wake_refiner.is_set()
               and {f.name: f.stat().st_mtime for f in K.CACHE.glob(f"{A}*")} == avant and len(demandes) == 1,
               "déjà traitée : prête sans retrait de voix, avec ses paroles, sans rien refaire ni redemander")
    c.verifier(salle.wake_hearer.is_set(), "… et la tâche des paroles à l'oreille est réveillée, pour le cas où elle n'en aurait pas")

    c.titre("3. serveur de calcul déclaré, qui refuse (simulé) : le calcul revient à ce poste")
    vraies = (K.ensure_audio_extras, K.level_song, P.attach_lyrics, P.remote_separate)

    def sans_paroles(info, active, out, on_step=lambda s: None, env=None):
        on_step("paroles")
        out.write_text(json.dumps({"found": False, "lines": [], "offset": 0.0}), encoding="utf-8")
        return {"found": False, "lines": [], "offset": 0.0}

    K.ensure_audio_extras, K.level_song, P.attach_lyrics = (lambda vid: None), (lambda *a, **k: "bouchon"), sans_paroles
    P.REMOTE_FILE.write_text("http://127.0.0.1:9\n", encoding="utf-8")   # jamais joint : la demande elle-même est remplacée
    P.remote_separate = lambda wav, overlap=0.25: None
    salle, item, _ = await preparer("essaiPrep0B")
    w = salle.attentes("retrait de la voix")
    c.verifier(item["status"] == "ready" and item["step"] == "sans paroles" and len(w) == 2 and abs(w[0] - (0.05 * dur + 40)) <= 2
               and abs(w[1] - (0.9 * dur + 20)) <= 2 and not any("sur ce poste" in e for e in salle.etapes()),
               f"l'attente annoncée passe de celle du serveur ({0.05 * dur + 40:.0f} s) à celle de ce poste ({0.9 * dur + 20:.0f} s) sous le même "
               "texte ; la chanson est prête, « sans paroles »", (salle.vus, item.get("step")))
    w = salle.attentes("préparation du son")
    c.verifier(len(w) == 1 and abs(w[0] - (0.05 * dur + 50)) <= 2, "… et l'attente annoncée d'abord était celle du serveur", w)
    P.REMOTE_FILE.unlink()
    P.remote_separate = vraies[3]

    c.titre("4. le retrait de la voix échoue")

    def panne(wav, threads):
        raise RuntimeError("panne simulée")

    P.separate_here = panne
    salle, item, _ = await preparer("essaiPrep0C")
    c.verifier(item["status"] == "ready" and item["mode"] == "asis" and item["step"] == "voix d'origine" and not salle.ecartees
               and any("échec du retrait de la voix" in ln for ln in c.journal) and not (K.CACHE / "essaiPrep0C.kara.mp4").exists(),
               "la chanson n'est pas perdue : elle sera jouée telle quelle, « voix d'origine », et c'est noté au journal", (item.get("mode"), item.get("step")))
    P.separate_here = retrait

    c.titre("5. calage douteux : le modèle d'alignement passe avant le premier passage (modèle remplacé)")
    douteuses = {"found": True, "sure": False, "offset": 0.0, "lines": [{"t": 1.0, "end": 2.0, "text": "ligne inventee"}]}
    recalees = {**douteuses, "sure": True, "words": [1, 1]}
    appels = []

    def calage_douteux(info, active, out, on_step=lambda s: None, env=None):
        on_step("paroles")
        out.write_text(json.dumps(douteuses), encoding="utf-8")
        return dict(douteuses)

    def faux_alignement(original, kara, lyrics_path, threads, stop=None):
        appels.append((original.name, kara.name, lyrics_path.name))
        return dict(recalees)

    P.attach_lyrics, P.word_align, P.word_model_ready = calage_douteux, faux_alignement, (lambda: True)
    salle, item, _ = await preparer("essaiPrep0D")
    w = salle.attentes("recalage des paroles")
    c.verifier(item["status"] == "ready" and item["step"] is None and item.get("lyrics") == recalees and "essaiPrep0D" in salle.refined
               and appels == [("essaiPrep0D.mp4", "essaiPrep0D.kara.mp4", "essaiPrep0D.lyrics.json")]
               and suite(["paroles", "recalage des paroles"], salle.etapes()) and len(w) == 1 and abs(w[0] - (0.5 * dur + 5)) <= 2,
               "étape « recalage des paroles » annoncée, la chanson part avec ses paroles recalées et ne repassera pas par l'affinage",
               (salle.etapes(), w, appels))
    P.word_model_ready = lambda: False
    appels.clear()
    salle, item, _ = await preparer("essaiPrep0E")
    c.verifier(item["status"] == "ready" and item.get("lyrics") == douteuses and not appels and "recalage des paroles" not in salle.etapes(),
               "sans le modèle sur ce poste : la chanson part avec son calage douteux, sans attendre")
    K.ensure_audio_extras, K.level_song, P.attach_lyrics = vraies[:3]

    c.titre("6. chanson gardée avec sa voix")
    demandes.clear()
    salle, item, _ = await preparer("essaiPrep0F", mode="asis")
    lyr = item.get("lyrics") or {}
    marque = json.loads((K.CACHE / "essaiPrep0F.niveau.json").read_text(encoding="utf-8")) if (K.CACHE / "essaiPrep0F.niveau.json").exists() else {}
    c.verifier(item["status"] == "ready" and item["mode"] == "asis" and item["step"] is None and not (K.CACHE / "essaiPrep0F.kara.mp4").exists()
               and suite(["vérification", "mise à niveau du son", "paroles"], salle.etapes()) and "retrait de la voix" not in salle.etapes(),
               "pas de retrait de voix : vérification, mise à niveau du son, paroles", salle.etapes())
    c.verifier(lyr.get("found") is True and lyr.get("sure") is None and lyr.get("offset") == 0.0 and marque.get("ref") == ".mp4"
               and [ln["t"] for ln in lyr.get("lines", [])] == [round(a - AVANCE, 2) for a, _ in PHRASES] and len(demandes) == 1,
               "paroles aux temps de la fiche, sans calage (pas de voix isolée) ; niveau sonore réglé sur le clip", (lyr.get("sure"), marque.get("ref")))
    demandes.clear()
    salle, item, _ = await preparer("essaiPrep0G", mode="asis", titre="Chanson d'essai (Karaoké)")
    c.verifier(item["status"] == "ready" and item["step"] is None and "lyrics" not in item and not demandes and "paroles" not in salle.etapes(),
               "vidéo qui s'annonce karaoké : ses paroles sont déjà à l'image, aucune recherche")
    P._get = lambda url: []
    salle, item, _ = await preparer("essaiPrep0H", mode="asis")
    c.verifier(item["status"] == "ready" and item["step"] == "sans paroles" and item.get("lyrics") == {"found": False, "lines": [], "offset": 0.0},
               "aucune fiche sur LRCLIB : prête quand même, « sans paroles »", item.get("step"))


asyncio.run(essai())
c.bilan()
