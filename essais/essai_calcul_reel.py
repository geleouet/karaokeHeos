"""Le vrai serveur de calcul, joint depuis ce poste par le code de l'appli : retrait de la voix, puis préparation d'une chanson.

Classe « reseau » : sur demande, quand le serveur est allumé et que personne ne s'en sert. Son adresse est celle
de voxtral.txt, à côté du dossier de l'appli (avec son jeton s'il en a un : lu par l'appli, jamais affiché), ou
celle de la variable KARAOKE_CALCUL (aucun jeton n'est alors envoyé) ; essai sauté sans l'une ni l'autre, ou si
le serveur ne répond pas ou se dit occupé. Rien d'autre n'est joint, le réseau n'étant rouvert que vers ce
serveur : ni LRCLIB, ni YouTube, ni l'appli en service. Le son envoyé est fabriqué (20 s de synthèse) ou tiré
du fichier donné par --clip, qui est lu et jamais copié.

  1. un son : ce qui revient (deux pistes de la forme du son envoyé, calées sur lui), le détail des temps ;
  2. la préparation d'une chanson par les vrais downloader et separator : voix retirée par le serveur, attente
     annoncée aux téléphones, fichiers d'une chanson traitée, temps noté ; et, la recherche de paroles étant
     coupée, la transcription de la voix si le serveur la propose (seuls des comptes sont affichés) ;
  3. --annulation : délai ramené à 2 s sur un son de 4 min ; le serveur doit accepter l'abandon ;
  4. --local : 20 s du son calculées aussi par Demucs sur ce poste, au même réglage, et l'écart. Calcul lourd
     (une à deux minutes de processeur) : un seul à la fois sur le poste, jamais pendant que l'appli prépare
     une chanson. Les poids de Demucs doivent déjà être sur ce poste : rien n'est téléchargé.

    python -I -X utf8 essais/tout.py calcul_reel -- --annulation --clip D:/musique/morceau.mp4
"""

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "reseau"

import numpy as np  # noqa: E402

ap = argparse.ArgumentParser(description="Essai du vrai serveur de calcul")
ap.add_argument("--clip", type=Path, help="un clip ou un morceau à envoyer à la place du son fabriqué")
ap.add_argument("--annulation", action="store_true", help="essaie aussi l'abandon d'un calcul")
ap.add_argument("--local", action="store_true", help="compare aussi au calcul de ce poste (lourd)")
args = ap.parse_args()

os.environ.setdefault("HF_HUB_OFFLINE", "1")   # --local : les poids de Demucs sont déjà là ou l'étape est sautée
c.exiger_ffmpeg()
K = c.appli("karaoke")
P = c.appli("processing")
FILS = K.DEMUCS_THREADS

# ---------- l'adresse du serveur : celle que l'appli lirait, recopiée dans le dossier de travail ----------
declare = c.origine("processing", "REMOTE_FILE")
if (os.environ.get("KARAOKE_CALCUL") or "").strip():
    P.REMOTE_FILE.write_text(os.environ["KARAOKE_CALCUL"].strip() + "\n", encoding="utf-8")
    source = "donné par la variable KARAOKE_CALCUL"
elif declare is not None and declare.is_file():
    P.REMOTE_FILE.write_text(declare.read_text(encoding="utf-8-sig"), encoding="utf-8")
    source = "déclaré dans voxtral.txt"
    jeton = c.origine("processing", "REMOTE_TOKEN_FILE")
    if jeton is not None and jeton.is_file():
        P.REMOTE_TOKEN_FILE = jeton   # lu par l'appli pour ce seul serveur ; jamais affiché ni recopié
BASE = P.remote_base()
if BASE is None:
    c.sauter("pas de serveur de calcul déclaré : ni voxtral.txt à côté du dossier de l'appli, ni variable KARAOKE_CALCUL")
c.reseau(urllib.parse.urlsplit(BASE).hostname or "")


class Repli(Exception):
    pass


# L'appli telle qu'elle est écrite, mais chaque échange avec le serveur est chronométré, et le calcul sur ce
# poste n'a lieu que s'il est demandé (--local).
vrai_ici, vrai_appel, vrai_flac, vrai_unflac = P.separate_here, P._remote_call, P._flac, P._unflac
appels, etapes, depart = [], {}, [0.0]


def pas_ici(wav, threads):
    raise Repli("le serveur n'a pas servi : l'appli aurait calculé sur ce poste")


def appel(base, method, path, body=None, kind=None, timeout=10.0):
    t = time.monotonic()
    code, data = vrai_appel(base, method, path, body, kind, timeout)
    appels.append({"t0": t - depart[0], "t1": time.monotonic() - depart[0], "m": method, "p": path.split("?")[0],
                   "envoi": len(body or b""), "retour": len(data), "code": code, "corps": data if len(data) < 4000 else b""})
    return code, data


def chronometre(nom, fonction):
    def interne(*a, **k):
        t = time.monotonic()
        try:
            return fonction(*a, **k)
        finally:
            etapes[nom] = etapes.get(nom, 0.0) + time.monotonic() - t
    return interne


P.separate_here, P._remote_call = pas_ici, appel
P._flac, P._unflac = chronometre("flac", vrai_flac), chronometre("unflac", vrai_unflac)


def sante() -> dict:
    try:
        code, corps = vrai_appel(BASE, "GET", "/karaoke/health", timeout=3.0)
    except OSError as e:
        return {"erreur": type(e).__name__}
    return P._json(corps) if code == 200 else {"erreur": f"réponse {code}"}


def energie(x: np.ndarray) -> float:
    return float((x.astype(np.float64) ** 2).sum())


def fidelite(ref: np.ndarray, ecart: np.ndarray) -> float:
    """Rapport (dB) entre un son et un écart : plus c'est haut, plus l'écart est petit."""
    return 10 * np.log10(max(energie(ref), 1e-20) / max(energie(ecart), 1e-20))


def temps_notes() -> list[str]:
    try:
        return [ln for ln in P.TIMES_FILE.read_text(encoding="utf-8").splitlines() if "ailleurs" in ln]
    except OSError:
        return []


def passage(son: np.ndarray, nom: str) -> dict | None:
    """Un passage par processing.separate, comme le fait l'appli pour une chanson ; None si le serveur n'a pas servi."""
    appels.clear()
    etapes.clear()
    musique = son.shape[1] / P.SR
    depart[0] = t = time.monotonic()
    try:
        v, a = P.separate(son, FILS)
    except Repli as e:
        c.verifier(False, f"{nom} : {e}", [ln for ln in c.journal if "serveur de calcul" in ln][-2:])
        return None
    pris = time.monotonic() - t
    envoi = next((x for x in appels if x["m"] == "POST"), None)
    retour = max(appels, key=lambda x: x["retour"], default=None)
    suivis = [x for x in appels if x["m"] == "GET" and "/jobs/" in x["p"] and x is not retour]
    if envoi is None or retour is None or retour is envoi:
        c.verifier(False, f"{nom} : les échanges attendus avec le serveur ont eu lieu", [(x["m"], x["p"], x["code"]) for x in appels])
        return None
    dit = (P._json(suivis[-1]["corps"]) if suivis else P._json(envoi["corps"])).get("result") or {}
    detail = {"mise en FLAC": etapes.get("flac", 0.0), "envoi": envoi["t1"] - envoi["t0"], "attente du calcul": retour["t0"] - envoi["t1"],
              "retour": retour["t1"] - retour["t0"], "décodage": etapes.get("unflac", 0.0)}
    c.note(f"{nom} : {pris:.1f} s de bout en bout pour {musique:.0f} s de musique ({pris / musique:.2f} s par seconde) ; "
           + " ; ".join(f"{k} {x:.1f} s" for k, x in detail.items())
           + f" ; envoi {envoi['envoi'] / 1e6:.1f} Mo, retour {retour['retour'] / 1e6:.1f} Mo, {len(suivis)} suivis")
    c.note("dit par le serveur : " + json.dumps({k: dit.get(k) for k in ("compute_s", "seconds", "model", "scale", "vram_peak_mb") if k in dit},
                                              ensure_ascii=False))
    forme = (v.shape == son.shape and a.shape == son.shape and v.dtype == np.float32 and a.dtype == np.float32
             and bool(np.isfinite(v).all()) and bool(np.isfinite(a).all()) and v.flags.c_contiguous and a.flags.c_contiguous)
    c.verifier(forme, f"{nom} : deux pistes de la forme du son envoyé ({son.shape[1]} échantillons), en float32, sans valeur aberrante, "
                      "rangées comme celles du calcul local", (v.shape, a.shape, v.dtype, a.dtype))
    c.note(f"{nom} : voix + accompagnement redonnent le son envoyé à {fidelite(son, son - (v + a)):.0f} dB près ; "
           f"la voix porte {100 * energie(v) / max(energie(son), 1e-20):.0f} % de l'énergie")
    return {"v": v, "a": a, "pris": pris}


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

    def attentes(self, etape: str) -> list[int]:
        return [w for _, e, w in self.vus if e == etape and w is not None]


async def preparer(vid: str, duree: float) -> tuple[Salle, dict, float]:
    """La chanson `vid`, dont le clip est déjà dans le cache d'essai, préparée par l'appli comme à la soirée."""
    salle = Salle()
    item = {"qid": 1, "id": vid, "title": "Chanson d'essai", "by": "essai", "uid": "u", "mode": "kara", "status": "preparing",
            "stage": "download", "step": None, "duration": duree}
    salle.queue.append(item)
    taches = [asyncio.create_task(K.downloader(salle)), asyncio.create_task(K.separator(salle))]
    salle.wake_downloader.set()
    t0 = time.monotonic()
    await c.jusqu_a(lambda: item["status"] == "ready" or salle.ecartees, 600, 0.1)
    await salle.broadcast()
    for t in taches:
        t.cancel()
    await asyncio.gather(*taches, return_exceptions=True)
    return salle, item, time.monotonic() - t0


def sans_paroles(info, active, out, on_step=lambda s: None, env=None):
    """À la place de la recherche des paroles : cet essai ne joint que le serveur de calcul."""
    on_step("paroles")
    out.write_text(json.dumps({"found": False, "lines": [], "offset": 0.0}), encoding="utf-8")
    return {"found": False, "lines": [], "offset": 0.0}


# ---------- le serveur est-il là ? ----------
etat = sante()
if "erreur" in etat:
    c.sauter(f"le serveur de calcul {source} ne répond pas ({etat['erreur']}) : rien n'a été essayé")
if not etat.get("accepting"):
    c.sauter(f"le serveur de calcul se dit occupé ({str(etat.get('busy') or etat.get('status') or '')[:80]}) : rien n'a été essayé")
c.note(f"serveur de calcul {source} : " + json.dumps({k: etat.get(k) for k in ("status", "accepting", "busy", "queue", "align") if k in etat},
                                                     ensure_ascii=False))

if args.clip:
    son = P.decode_audio(args.clip)
    c.note(f"son tiré du fichier donné : {son.shape[1] / P.SR:.0f} s")
else:
    son = c.accompagnement(20.0, 0.3) + c.voix(20.0, niveau=0.35)
musique = son.shape[1] / P.SR

c.titre("1. un son : le retrait de la voix par le serveur")
premier = passage(son, "passage")
notes = temps_notes()
c.verifier(premier is not None and len(notes) == 1, "le temps du calcul est noté dans calcul-temps.txt (« ailleurs »)", notes[-1:])

c.titre("2. la préparation d'une chanson, voix retirée par le serveur")
VID = "essaiCalc01"
c.clip(K.CACHE / f"{VID}.mp4", son)
P.attach_lyrics, P.word_model_ready = sans_paroles, (lambda: False)
P._remote_off_until = 0.0
salle, item, pris = asyncio.run(preparer(VID, musique))
duree = item.get("duration") or musique
c.verifier(item["status"] == "ready" and item["mode"] == "kara" and not salle.ecartees,
           f"la chanson est prête en version karaoké en {pris:.0f} s, voix retirée par le serveur (aucun calcul de voix sur ce poste)",
           (item.get("status"), item.get("mode"), item.get("step"), [ln for ln in c.journal if "retrait de la voix" in ln][-2:]))
w = salle.attentes("retrait de la voix")
c.verifier(len(w) == 1 and abs(w[0] - (0.05 * duree + 40)) <= 2,
           f"attente annoncée au retrait de la voix : celle du serveur ({0.05 * duree + 40:.0f} s ; ce poste aurait annoncé {0.9 * duree + 20:.0f} s)", w)
noms = sorted(f.name[len(VID):] for f in K.CACHE.glob(f"{VID}*"))
voulus = (".mp4", ".kara.mp4", f".v{K.MID_PCT}.mp4", ".m4a", ".kara.m4a", ".voice.m4a", ".lyrics.activity.npy", ".lyrics.env.npy", ".niveau.json")
c.verifier(all(n in noms for n in voulus) and not [n for n in noms if ".tmp" in n],
           "tous les fichiers d'une chanson traitée sont là, aucun fichier de travail", noms)
c.verifier(len(temps_notes()) == 2, "ce second calcul est noté lui aussi", temps_notes()[-1:])
if (K.CACHE / f"{VID}.v{K.MID_PCT}.mp4").exists():
    c.note(f"niveau sonore du fichier joué par défaut : {P.loudness(K.CACHE / f'{VID}.v{K.MID_PCT}.mp4')[0]:.1f} LUFS "
           f"pour {P.tuning().get('niveau', P.LEVEL_TARGET):g} visés")
# Pas de fiche de paroles (la recherche est remplacée plus haut) : si le serveur sait transcrire, la chaîne lui
# demande ce qu'il entend dans la voix. Du texte rendu, seuls des comptes sont affichés.
paroles = item.get("lyrics") or {}
if etat.get("transcribe") is True and P.can_hear():
    demande = any(x["m"] == "POST" and x["p"] == "/karaoke/transcribe" for x in appels)
    if "heard" not in paroles:
        c.note("transcription non faite (serveur pris entre-temps, ou sans réponse à temps) : la chanson est prête sans "
               "paroles, et l'appli redemanderait tant qu'elle attend son tour (karaoke.hearer)")
    else:
        c.verifier(demande and "paroles à l'oreille" in [e for _, e, _ in salle.vus],
                   "sans fiche de paroles, la chaîne demande la transcription au serveur, et l'étape est annoncée aux téléphones",
                   (demande, [e for _, e, _ in salle.vus]))
        if paroles.get("found"):
            lignes = paroles.get("lines") or []
            c.note(f"paroles transcrites à l'oreille : {len(lignes)} lignes, {sum(len(ln.get('w') or []) for ln in lignes)} mots, "
                   f"langue {paroles.get('language')}, chant couvert à {100 * (paroles.get('confidence') or 0):.0f} %"
                   + (" (annoncées incomplètes)" if paroles.get("partial") else ""))
            c.verifier(paroles.get("heard") is True and (K.CACHE / f"{VID}.lyrics.voice.npy").exists()
                       and json.loads((K.CACHE / f"{VID}.lyrics.json").read_text(encoding="utf-8")).get("heard") is True,
                       "elles sont écrites dans le fichier de paroles, et la voix seule reste gardée pour la passe mot à mot")
        else:
            c.note("le serveur a écouté la voix sans y trouver de quoi faire des paroles (son fabriqué, ou morceau sans chant) : "
                   "la chanson est prête sans paroles, et on ne redemandera pas")

if args.annulation:
    c.titre("3. un calcul abandonné : délai de 2 s sur 4 min de musique")
    long = np.tile(son, (1, max(1, int(np.ceil(240 * P.SR / son.shape[1])))))
    appels.clear()
    attente = P.REMOTE_WAIT
    P._remote_off_until, P.REMOTE_WAIT = 0.0, 2.0 - long.shape[1] / P.SR / 4
    depart[0] = t = time.monotonic()
    rendu = P.remote_separate(long)
    pris = time.monotonic() - t
    mis_de_cote = P._remote_off_until > time.monotonic()
    P.REMOTE_WAIT, P._remote_off_until = attente, 0.0
    envoi = next((x for x in appels if x["m"] == "POST"), None)
    abandon = next((x for x in appels if x["m"] == "DELETE"), None)
    job = P._json(envoi["corps"]).get("id") if envoi else None
    ensuite = P._json(vrai_appel(BASE, "GET", f"/karaoke/jobs/{job}", timeout=5.0)[1]) if job else {}
    c.verifier(rendu is None and abandon is not None and abandon["code"] == 200 and str(ensuite.get("status")).upper() == "CANCELLED",
               f"délai dépassé : l'appli reprend la main après {pris:.0f} s (envoi compris) et le serveur accepte l'abandon",
               (rendu is None, abandon and abandon["code"], ensuite.get("status")))
    c.note(f"l'appli laisse ensuite ce serveur de côté {P.REMOTE_PAUSE / 60:.0f} min" if mis_de_cote else
           "l'appli ne met pas le serveur de côté : il avait annoncé d'emblée une attente plus longue que le délai")
    time.sleep(4)
    c.note("serveur 4 s après : " + json.dumps({k: v for k, v in sante().items() if k in ("status", "accepting", "busy", "queue", "erreur")},
                                               ensure_ascii=False))

if args.local:
    c.titre("4. le même calcul sur ce poste (Demucs, même réglage)")
    import torch
    poids = (list((Path(torch.hub.get_dir()) / "checkpoints").glob("955717e8-*.th"))
             + list((Path.home() / ".cache" / "huggingface" / "hub").glob("models--adefossez--HTDemucs/snapshots/*/955717e8.safetensors")))
    if not poids:
        c.note("non fait : les poids de htdemucs ne sont pas sur ce poste, et rien n'est téléchargé")
    else:
        n, debut = int(20 * P.SR), min(int(60 * P.SR), son.shape[1] // 3)
        extrait = son if son.shape[1] <= n else np.ascontiguousarray(son[:, debut:debut + n])
        P._remote_off_until = 0.0
        loin = premier if extrait is son else passage(extrait, "extrait de 20 s")
        if loin is None:
            c.verifier(False, "le serveur a rendu l'extrait à comparer")
        else:
            crete = max(1.0, float(np.abs(extrait).max()))
            entendu = np.ascontiguousarray(vrai_unflac(vrai_flac(extrait / crete if crete > 1.0 else extrait), 2)) * np.float32(crete)
            P.TUNING_FILE.write_text("recouvrement = 0.25\nouvriers = 0\n", encoding="utf-8")   # le réglage demandé au serveur
            t = time.monotonic()
            voix_ici, accomp_ici = vrai_ici(entendu, FILS)
            pris = time.monotonic() - t
            c.note(f"extrait calculé ici en {pris:.1f} s, chargement du modèle compris ; par le serveur : {loin['pris']:.1f} s de bout en bout")
            pire = 999.0
            for nom, a_loin, a_ici in (("voix", loin["v"], voix_ici), ("accompagnement", loin["a"], accomp_ici)):
                ecart = a_loin.astype(np.float64) - a_ici
                pire = min(pire, fidelite(entendu, ecart))
                c.note(f"{nom} : écart d'au plus {float(np.abs(ecart).max()):.5f} (pleine échelle = 1 ; un pas de 16 bits = 0.00003), "
                       f"soit {fidelite(entendu, ecart):.0f} dB sous le son envoyé")
            c.verifier(pire > 35, f"le serveur rend le même calcul que ce poste au même réglage (écart à {pire:.0f} dB sous le son, au pire)")

c.bilan()
