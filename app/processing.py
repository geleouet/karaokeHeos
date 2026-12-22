"""Traitement d'un clip original : retrait de la voix (Demucs), paroles (LRCLIB), calage ligne à ligne sur la
voix, translittération, puis alignement mot à mot (modèle MMS_FA, si torchaudio et le modèle sont là).

Tout ici est bloquant : karaoke.py l'appelle dans un thread.
"""

import bisect
import difflib
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger("karaoke.processing")

SR = 44100
HOP = 0.1                 # résolution du masque « quelqu'un chante », en secondes
ENV_STEP = 0.01           # résolution de l'enveloppe de la voix, qui cale les lignes sur ses attaques
GUIDE_VOICE = 0.12        # part de la voix d'origine laissée en fond, pour se repérer
MID_VOICE = 0.35          # niveau « voix moyenne » du fichier {id}.v35.mp4 (touche verte de la TV)
LRCLIB = "https://lrclib.net/api"
USER_AGENT = "karaoke-maison/0.1 (usage personnel)"

KARAOKE_WORDS = re.compile(r"karaok|караоке|минус|instrumental|инструментал|backing track|sing ?along|off ?vocal", re.I)


def looks_karaoke(title: str) -> bool:
    return bool(KARAOKE_WORDS.search(title or ""))


# ---------- audio ----------
def decode_audio(path: Path) -> np.ndarray:
    """Audio du fichier en float32 stéréo 44,1 kHz, forme (2, n)."""
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).T.copy()


_model = None
_model_lock = threading.Lock()
_files_lock = threading.Lock()   # tenu le temps de lire ensemble deux fichiers d'une chanson, ou de les remplacer

# Réglages du calcul, relus à chaque chanson (sans relancer l'appli) : karaoke\calcul.txt, une ligne
# « nom = valeur » par réglage, « # » pour un commentaire. Sans ce fichier, rien ne change.
#   fils = 16            fils d'exécution de Demucs et du modèle d'alignement (défaut : DEMUCS_THREADS de karaoke.py,
#                        la moitié des fils du processeur, choisie quand ce poste décodait aussi la vidéo)
#   recouvrement = 0.1   recouvrement entre les tranches de 7,8 s de Demucs (défaut 0.25 ; à 0.1, 17 % de tranches
#                        en moins, la documentation de Demucs le donne pour sans effet audible)
#   ouvriers = 2         tranches de Demucs calculées en même temps, les fils partagés entre elles (défaut 0 : une)
#   niveau = -16         niveau sonore commun des chansons, en LUFS (défaut LEVEL_TARGET ; 0 : pas de mise à niveau)
#   priorite = 1         1 (défaut) : priorité normale le temps de préparer une chanson de la soirée, basse pour le
#                        travail de fond ; 0 : toujours en priorité basse (karaoke.Party.tune_priority)
#   transcription = 1    1 (défaut) : une chanson sans fiche de paroles reçoit celles que le serveur de calcul entend
#                        dans la voix (hear_lyrics) ; 0 : elle reste sans paroles, et aucune fiche n'est contrôlée
#   verification = 1     1 (défaut) : la fiche de paroles d'une chanson est contrôlée à l'oreille, par la même
#                        transcription (ear_verify) ; 0 : les fiches sont prises telles quelles
# Chaque retrait de voix ajoute une ligne à karaoke\calcul-temps.txt (secondes de calcul par seconde de musique et
# réglages du moment) : de quoi comparer deux réglages sur de vraies chansons, en changeant le fichier entre deux.
TUNING_FILE = Path(__file__).resolve().parent.parent / "calcul.txt"
TIMES_FILE = TUNING_FILE.with_name("calcul-temps.txt")


def tuning() -> dict[str, float]:
    """Les réglages de karaoke\\calcul.txt (dictionnaire vide sans fichier ; une ligne illisible est ignorée)."""
    out = {}
    try:
        for raw in TUNING_FILE.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = raw.split("#")[0].partition("=")
            try:
                out[name.strip().lower()] = float(value.strip().replace(",", "."))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def tuned_threads(threads: int) -> int:
    """Le nombre de fils d'exécution à donner au calcul : celui de calcul.txt s'il y en a un, sinon `threads`."""
    return int(min(64, max(1, tuning().get("fils", threads))))


# ---------- retrait de la voix sur une autre machine ----------
# Un serveur de calcul de la maison, avec une carte graphique, peut faire le passage de Demucs à la place de ce
# poste. Mesuré le 2026-12-21 depuis ce poste, pour 3 min de musique : 17 s de bout en bout (dont 4,5 s de
# transfert en Wi-Fi), 35 s quand le serveur a rendu son modèle (10 min sans chanson), au lieu de 80 à 127 s ici ;
# même résultat que ce poste au même réglage (écart de 0,003 au plus, pleine échelle = 1). karaoke\voxtral.txt donne
# son adresse : une ligne « http://machine:port », « # » pour un commentaire ; SANS CE FICHIER, RIEN NE CHANGE.
# karaoke\voxtral-token.txt porte le jeton s'il en demande un (secret : jamais affiché ni journalisé). Les deux
# sont relus à chaque chanson. Tout ce qui ne va pas — serveur absent, occupé, en retard, réponse qui n'a pas
# le bon nombre d'échantillons ou qui n'est pas calée sur le son envoyé — ramène au calcul sur ce poste : rien ne
# dépend du serveur. Ce serveur (« Voxtral », sur asusblack : RTX 4070 portable) fait aussi de la vidéo, de la
# musique et des images : il refuse dès que sa carte est prise, ce qui arrive souvent. Le contrat (routes,
# champs) tient tout entier dans _remote_job.
REMOTE_FILE = TUNING_FILE.with_name("voxtral.txt")
REMOTE_TOKEN_FILE = TUNING_FILE.with_name("voxtral-token.txt")
REMOTE_PAUSE = 600.0      # après un échec en cours de calcul, on ne redemande rien au serveur avant (s)
REMOTE_WAIT = 20.0        # délai accordé au calcul, en plus du quart de la durée du morceau (s)
_remote_off_until = 0.0


def remote_base() -> str | None:
    """L'adresse du serveur de calcul (karaoke\\voxtral.txt), sans barre finale ; None s'il n'y en a pas."""
    try:
        for raw in REMOTE_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = raw.split("#")[0].strip()
            if line.startswith(("http://", "https://")):
                return line.rstrip("/")
    except OSError:
        pass
    return None


def remote_ready() -> bool:
    """Le retrait de la voix sera-t-il demandé au serveur de calcul ? Il faut qu'il soit déclaré, et qu'il ne soit
    pas laissé de côté après un échec. Il peut encore refuser (sa carte est prise) : voir separate."""
    return remote_base() is not None and time.monotonic() >= _remote_off_until


def _remote_call(base: str, method: str, path: str, body: bytes | None = None, kind: str | None = None,
                 timeout: float = 10.0) -> tuple[int, bytes]:
    """Un échange avec le serveur de calcul : (code HTTP, corps). Sans passer par un proxy du poste."""
    import urllib.error
    headers = {"User-Agent": USER_AGENT}
    if kind:
        headers["Content-Type"] = kind
    try:
        token = REMOTE_TOKEN_FILE.read_text(encoding="utf-8-sig").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
    except OSError:
        pass
    url = path if path.startswith(("http://", "https://")) else base + path
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, data=body, method=method, headers=headers), timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _flac(wav: np.ndarray, rate: int = SR) -> bytes:
    """Le son (c, n) à `rate` Hz en FLAC 16 bits. Écrit dans un fichier, pas dans un tube : l'en-tête porte alors
    le nombre d'échantillons, que certains lecteurs exigent."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="karaoke-") as tmp:
        out = Path(tmp) / "son.flac"
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(rate), "-ac", str(wav.shape[0]), "-i", "-",
               "-c:a", "flac", "-sample_fmt", "s16", str(out)]
        subprocess.run(cmd, input=np.ascontiguousarray(wav.T, np.float32).tobytes(), capture_output=True, check=True)
        return out.read_bytes()


def _unflac(data: bytes, channels: int) -> np.ndarray:
    """Le son d'un FLAC à `channels` canaux et SR Hz, en float32 de forme (canaux, n) ; erreur s'il est autre."""
    if data[:4] != b"fLaC" or len(data) < 42:
        raise ValueError("la réponse n'est pas un FLAC")
    rate = (data[18] << 12) | (data[19] << 4) | (data[20] >> 4)   # en-tête STREAMINFO
    have = ((data[20] >> 1) & 7) + 1
    if rate != SR or have != channels:
        raise ValueError(f"FLAC à {have} canaux et {rate} Hz, attendu {channels} canaux et {SR} Hz")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "flac", "-i", "-", "-f", "f32le", "-"], input=data,
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, channels).T


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class _NotOffered(ConnectionError):
    """Le serveur de calcul n'annonce pas le calcul demandé : ce n'est ni une panne ni une occupation."""


def remote_offers(need: str) -> bool:
    """Le serveur de calcul est-il joignable, libre, et annonce-t-il ce calcul (`align`, `transcribe`) ? Une
    seule question (sa santé), rien n'est envoyé. Il peut encore refuser ensuite : sa carte a pu être prise."""
    base = remote_base()
    if base is None:
        return False
    try:
        code, body = _remote_call(base, "GET", "/karaoke/health", timeout=2.0)
    except OSError:
        return False
    health = _json(body) if code == 200 else {}
    return bool(health.get("accepting")) and health.get(need) is True


def _remote_job(base: str, flac, music: float, route: str, need: str | None = None, stop=None) -> tuple[bytes, dict]:
    """Le contrat avec le serveur (celui que la session du serveur Voxtral a donné le 2026-12-21) : demande un
    calcul en envoyant le son à `route`, attend, rend (le fichier du résultat, le résultat du job).
      GET  /karaoke/health                       → {accepting, busy, queue, eta_s, align…} ; `accepting` faux : calcul ici
      POST /karaoke/separate?overlap=&shifts=&model=   corps = le FLAC → 202 {id, status, eta_s} ; 503 : GPU pris
      POST /karaoke/align                        corps = la voix seule, FLAC mono 16 kHz → 202, 503 de même ; le
                                                 serveur ne le fait que si sa santé dit `align` vrai (`need`)
      POST /karaoke/transcribe?language=         de même (santé : `transcribe`) ; langue : auto, fr, en, ru…
      GET  /karaoke/jobs/{id}                    → {status: QUEUED|RUNNING|DONE|ERROR|CANCELLED, eta_s, result}
      GET  /karaoke/jobs/{id}/file               → séparation : FLAC 16 bits à 4 canaux, voix G D, accompagnement
                                                 G D ; alignement : tableau .npy des émissions (remote_emissions) ;
                                                 transcription : JSON, segments et mots datés (remote_transcribe)
      DELETE /karaoke/jobs/{id}                  → annule
    ConnectionError quand le serveur est injoignable, occupé, ou que sa file est trop longue : rien n'est perdu, on
    redemandera à la chanson suivante (_NotOffered : il ne fait pas ce calcul). Toute autre erreur est un échec
    du serveur. `stop` : fonction qui dit, pendant l'attente, que ce calcul doit laisser la place (un contrôle
    de fond, quand une chanson de la soirée attend le retrait de sa voix) : il est annulé, ConnectionError."""
    try:
        code, body = _remote_call(base, "GET", "/karaoke/health", timeout=2.0)
    except OSError as e:
        raise ConnectionError(f"injoignable ({e})") from None
    health = _json(body) if code == 200 else {}
    if code == 200 and need and health.get(need) is not True:
        raise _NotOffered(f"le serveur n'annonce pas « {need} »")
    if code != 200 or not health.get("accepting"):
        raise ConnectionError(f"indisponible (santé {code} : {str(health.get('busy') or health.get('status') or '')[:80]})")
    budget = REMOTE_WAIT + music / 4
    # `flac` peut être une fonction qui rend le son : il n'est alors encodé qu'une fois le serveur reconnu libre
    code, body = _remote_call(base, "POST", route, flac() if callable(flac) else flac, "audio/flac", timeout=60.0)
    state = _json(body)
    if code == 503:
        raise ConnectionError(f"occupé ({str(state.get('message') or '')[:80]})")
    if code not in (200, 202) or "id" not in state:
        raise RuntimeError(f"demande refusée ({code}) : {str(state.get('message') or '')[:200]}")
    job, deadline = state["id"], time.monotonic() + budget

    def cancel() -> None:
        try:
            _remote_call(base, "DELETE", f"/karaoke/jobs/{job}", timeout=3.0)
        except OSError:
            pass

    while True:
        status = str(state.get("status") or "").upper()
        if status == "DONE":
            break
        if status in ("ERROR", "CANCELLED"):
            raise RuntimeError(f"calcul {status.lower()} : {str(state.get('error') or '')[:200]}")
        left = deadline - time.monotonic()
        try:
            eta = float(state.get("eta_s") or 0.0)
        except (TypeError, ValueError):
            eta = 0.0
        if status == "QUEUED" and eta > max(left, 0.0):   # d'autres chansons devant : inutile d'attendre pour rien
            cancel()
            raise ConnectionError(f"file d'attente trop longue (attente annoncée {eta:.0f} s)")
        if left < 0:
            cancel()
            raise TimeoutError(f"pas de résultat en {budget:.0f} s")
        if stop is not None and stop():
            cancel()
            raise ConnectionError("calcul annulé pour laisser la place")
        time.sleep(0.5)
        code, body = _remote_call(base, "GET", f"/karaoke/jobs/{job}", timeout=5.0)
        if code != 200:
            raise RuntimeError(f"suivi du calcul refusé ({code})")
        state = _json(body)
    result = state.get("result") if isinstance(state.get("result"), dict) else {}
    code, data = _remote_call(base, "GET", result.get("url") or f"/karaoke/jobs/{job}/file", timeout=60.0)
    if code != 200:
        raise RuntimeError(f"résultat illisible ({code})")
    return data, result


def _same_start(a: np.ndarray, b: np.ndarray) -> bool:
    """Les deux sons (mono, même longueur) sont-ils le même morceau, au même niveau, calés à l'échantillon près ?
    Sur 20 s du milieu : ressemblance forte, plus forte sans décalage qu'avec 1 à 8 échantillons d'écart, et
    niveaux à 3 dB l'un de l'autre (un facteur d'échelle mal annoncé fausserait les niveaux de voix)."""
    n = min(len(a), 20 * SR)
    lo = max(8, (len(a) - n) // 2)
    x = a[lo: lo + n - 16].astype(np.float64)
    if len(x) < SR or not x.any():
        return True   # trop court ou muet pour en juger
    scores = {lag: float(np.dot(x, b[lo + lag: lo + lag + len(x)])) for lag in range(-8, 9)}
    y = b[lo: lo + len(x)].astype(np.float64)
    ex, ey = float(np.dot(x, x)), float(np.dot(y, y))
    return (scores[0] == max(scores.values()) and scores[0] > 0.8 * float(np.sqrt(ex * ey))
            and 0.5 < ey / ex < 2.0)


def remote_separate(wav: np.ndarray, overlap: float = 0.25) -> tuple[np.ndarray, np.ndarray] | None:
    """(voix, accompagnement) calculés par le serveur de la maison, ou None : pas de serveur déclaré, serveur
    occupé ou en panne, réponse qui ne convient pas. L'appelant calcule alors sur ce poste."""
    global _remote_off_until
    base = remote_base()
    if base is None or time.monotonic() < _remote_off_until:
        return None
    music, t0 = wav.shape[1] / SR, time.monotonic()
    try:
        # Demucs ramène lui-même son entrée à un niveau fixe : diviser le son pour qu'il tienne dans ±1 (un
        # fichier 16 bits écrête au-delà) puis remultiplier le résultat ne change rien à ce qu'il rend.
        peak = max(1.0, float(np.abs(wav).max()))
        flac = _flac(wav / peak if peak > 1.0 else wav)
        data, result = _remote_job(base, flac, music, f"/karaoke/separate?overlap={overlap:g}&shifts=0&model=htdemucs")
        stems = _unflac(data, 4)
        if stems.shape[1] != wav.shape[1]:
            raise ValueError(f"{stems.shape[1]} échantillons rendus pour {wav.shape[1]} envoyés")
        gain = peak / float(result.get("scale") or 1.0)
        # rangées en mémoire comme celles du calcul local (une piste après l'autre), pas comme dans le fichier
        vocals, accomp = np.ascontiguousarray(stems[:2] * gain), np.ascontiguousarray(stems[2:] * gain)
        if not _same_start(wav.mean(0), (vocals + accomp).mean(0)):
            raise ValueError("le son rendu n'est pas calé sur le son envoyé")
    except ConnectionError as e:   # rien n'a été calculé : on redemandera à la chanson suivante
        log.info("retrait de la voix sur ce poste, serveur de calcul : %s", e)
        return None
    except Exception as e:
        _remote_off_until = time.monotonic() + REMOTE_PAUSE
        log.warning("retrait de la voix sur ce poste, le serveur de calcul a échoué (laissé de côté %d min) : %s",
                    REMOTE_PAUSE // 60, str(e)[:300])
        return None
    took = time.monotonic() - t0
    try:
        server = float(result.get("compute_s") or result.get("seconds") or 0.0)
    except (TypeError, ValueError):
        server = 0.0
    note = (f"ailleurs {took:.0f} s pour {music:.0f} s de musique ({took / max(music, 1.0):.2f} s par seconde) "
            f"calcul={server:.0f}s envoi={len(flac) / 1e6:.0f}Mo retour={len(data) / 1e6:.0f}Mo recouvrement={overlap:g}")
    log.info(note)
    try:
        with TIMES_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {note}\n")
    except OSError:
        pass
    return vocals, accomp


def separate(wav: np.ndarray, threads: int, on_local=lambda: None) -> tuple[np.ndarray, np.ndarray]:
    """Renvoie (voix, accompagnement), chacun de forme (2, n) : par le serveur de calcul de la maison s'il y en
    a un qui répond (remote_separate), sinon par ce poste. `on_local` est appelé quand le serveur, sollicité,
    n'a pas servi : le calcul qui commence ici est bien plus long que celui qu'on avait annoncé."""
    if remote_ready():
        remote = remote_separate(wav)
        if remote is not None:
            return remote
        on_local()
    return separate_here(wav, threads)


def separate_here(wav: np.ndarray, threads: int) -> tuple[np.ndarray, np.ndarray]:
    """(voix, accompagnement), chacun de forme (2, n), par Demucs sur le processeur de ce poste."""
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    global _model
    with _model_lock:
        if _model is None:
            _model = get_model("htdemucs")
            _model.eval()
        model = _model
        tune = tuning()
        threads = tuned_threads(threads)
        overlap = float(min(0.5, max(0.05, tune.get("recouvrement", 0.25))))
        workers = int(min(8, max(0, tune.get("ouvriers", 0))))
        # des tranches calculées en même temps se partagent les fils, au lieu d'en demander chacune autant
        torch.set_num_threads(max(1, threads // workers) if workers else threads)
        x = torch.from_numpy(wav)
        ref = x.mean(0)
        mean, std = ref.mean(), ref.std() + 1e-8
        t0 = time.monotonic()
        with torch.no_grad():
            out = apply_model(model, ((x - mean) / std)[None], device="cpu", shifts=0, split=True,
                              overlap=overlap, progress=False, num_workers=workers)[0]
        took, music = time.monotonic() - t0, wav.shape[1] / SR
        out = out * std + mean
        v = model.sources.index("vocals")
        vocals = out[v].numpy()
        accomp = (out.sum(0) - out[v]).numpy()
    note = (f"demucs {took:.0f} s pour {music:.0f} s de musique ({took / max(music, 1.0):.2f} s par seconde) "
            f"fils={threads} recouvrement={overlap:g} ouvriers={workers}")
    log.info(note)
    try:
        with TIMES_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {note}\n")
    except OSError:
        pass
    return vocals, accomp


# L'encodage du son, le même partout. Sans « substitution de bruit » (PNS) : avec elle, l'encodeur AAC de ffmpeg
# laisse de courtes pointes parasites dans une chanson dense. Mesuré le 2026-12-21 sur « Звезда по имени
# Солнце » en karaoké, son décodé comparé au son donné à l'encodeur : 44 tranches de 5 ms à plus de 0,2
# d'écart (pleine échelle = 1) et une crête passée de -4,2 à +0,1 dBFS avec PNS ; aucune tranche et une crête à
# -3,7 dBFS sans, pour un fichier de même taille. Le débit reste celui que la TV joue depuis le début : 256k
# fait mieux (fidélité de 28,6 dB contre 22,6 sur cette chanson) mais la TV n'en a encore jamais joué.
AAC = ["-c:a", "aac", "-b:a", "192k", "-aac_pns", "0"]


def mux(video_in: Path, audio: np.ndarray, out: Path, chain: str | None = None) -> None:
    """Remplace la piste son de la vidéo par `audio` (AAC), sans réencoder l'image. `chain` : filtres de son
    appliqués avant l'encodage (le gain de la mise à niveau, voir level_first)."""
    tmp = out.with_suffix(".tmp.mp4")
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(video_in),
           "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
           "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", *AAC, *(["-af", chain] if chain else []),
           "-shortest", "-movflags", "+faststart", str(tmp)]
    pcm = np.clip(audio, -1, 1).T.astype(np.float32).tobytes()
    subprocess.run(cmd, input=pcm, capture_output=True, check=True)
    tmp.replace(out)


def voice_diff(original: Path, kara: Path) -> tuple[np.ndarray, np.ndarray]:
    """(voix seule, version karaoké) décodées, de même longueur. La voix seule est ce que le clip d'origine a
    de plus que sa version karaoké : la voix, moins le fond qui en est resté dans la version karaoké.

    Les deux fichiers sont alignés à l'échantillon près (mesuré sur les 10 versions du cache, le 2026-12-21) :
    karaoké + g × voix seule donne donc tout niveau de voix sans repasser par Demucs. g = 0 est la version
    karaoké, g = 1 le clip d'origine, g = -GUIDE_VOICE / (1 - GUIDE_VOICE) efface le fond de voix."""
    with _files_lock:  # pas entre deux fichiers qu'une mise à niveau (level_song) est en train de remplacer
        o, k = decode_audio(original), decode_audio(kara)
    n = min(o.shape[1], k.shape[1])
    d, k = o[:, :n], k[:, :n]  # calcul sur place : une chanson de 12 min pèse 250 Mo par piste décodée
    d -= k
    return d, k


def voice_extras(original: Path, kara: Path, voice_out: Path | None = None, mid_out: Path | None = None,
                 level: float = MID_VOICE) -> None:
    """Les deux fichiers du réglage du niveau de voix, tirés du clip et de sa version karaoké :
    - `voice_out` : la voix seule (son), que l'écran Chrome mélange en direct à la version karaoké ; même
      encodage que la piste karaoké, pour que les deux se décodent avec le même retard ;
    - `mid_out` : le clip avec la voix à `level` de son niveau d'origine (image recopiée), pour la TV, qui
      ne joue qu'un fichier à la fois et change donc de fichier pour changer de niveau."""
    d, k = voice_diff(original, kara)
    if mid_out is not None:
        mux(original, k + (level - GUIDE_VOICE) / (1 - GUIDE_VOICE) * d, mid_out)
    del k
    if voice_out is not None:
        np.clip(d, -1, 1, out=d)
        tmp = voice_out.with_name(voice_out.stem + ".tmp.m4a")
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
               *AAC, "-movflags", "+faststart", str(tmp)]
        subprocess.run(cmd, input=d.T.tobytes(), capture_output=True, check=True)
        tmp.replace(voice_out)


# ---------- niveau sonore ----------
# Les chansons arrivent à des niveaux très différents : le fichier joué par défaut va de -26 à -5,5 LUFS sur
# les 54 chansons du cache (mesuré le 2026-12-21 : médiane -14,5, 20 dB entre les extrêmes). Chaque chanson
# reçoit donc UN gain, celui qui amène à LEVEL_TARGET le fichier que les écrans jouent par défaut (le clip à
# 35 % de voix s'il existe, sinon la version karaoké, sinon le clip), appliqué à tous ses fichiers : le clip,
# sa version karaoké et la voix seule gardent leur rapport (voice_diff), et les touches de niveau de voix
# gardent leur sens. Le son est réencodé (une génération d'AAC de plus), l'image est recopiée telle quelle.
LEVEL_TARGET = -16.0      # sonie visée (LUFS, EBU R128) ; « niveau = … » dans calcul.txt la change, 0 coupe tout
LEVEL_STEP = 0.7          # en deçà de cet écart (dB), la chanson est laissée telle quelle
LEVEL_UP, LEVEL_DOWN = 12.0, 15.0   # gain maximal dans chaque sens (dB)
LEVEL_CEIL = 0.84         # plafond des crêtes d'une chanson remontée (-1,5 dBFS), tenu par un limiteur
LEVEL_ENC = " ".join(AAC)  # réglage de l'encodeur, noté dans la marque de chaque chanson réencodée
# Les fichiers du cache tels qu'ils étaient avant le passage de tout le cache au niveau commun (2026-12-21).
# Une chanson qui s'y trouve repart d'eux chaque fois qu'elle est remise à niveau (autre niveau visé, autre
# réglage de l'encodeur) : un seul réencodage entre le fichier d'origine et celui qui est joué. Le dossier peut
# être supprimé : les chansons gardent alors leurs fichiers, et une remise à niveau repart de ceux-là.
LEVEL_SOURCES = TUNING_FILE.with_name("sauvegardes") / "cache-avant-niveau-20261221"
_level_lock = threading.Lock()   # une mise à niveau à la fois


def loudness(path: Path) -> tuple[float, float] | None:
    """(sonie intégrée en LUFS, crête vraie en dBFS) de la piste son du fichier ; None si elle ne se mesure
    pas (fichier illisible, silence). Un ffmpeg d'une seconde, qui décode le son sans rien écrire."""
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-map", "0:a:0",
                          "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    return _ebur128(err)


def _ebur128(err: str) -> tuple[float, float] | None:
    """(sonie intégrée, crête vraie) lues dans le résumé que le filtre ebur128 de ffmpeg écrit à la fin."""
    tail = err[err.rfind("Summary:"):] if "Summary:" in err else ""
    i = re.search(r"\bI:\s+(-?[\d.]+) LUFS", tail)
    p = re.search(r"\bPeak:\s+(-?[\d.]+) dBFS", tail)
    if not i or float(i.group(1)) < -60:
        return None
    return float(i.group(1)), float(p.group(1)) if p else 0.0


def loudness_pcm(audio: np.ndarray) -> tuple[float, float] | None:
    """Comme loudness, pour un son en mémoire (stéréo 44,1 kHz, forme (2, n)) : la mesure se fait avant
    d'écrire le moindre fichier, et le gain qui en découle part dans le premier encodage (level_first)."""
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                          "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
                         input=np.clip(audio, -1, 1).T.astype(np.float32).tobytes(), capture_output=True).stderr
    return _ebur128(err.decode("utf-8", errors="replace"))


def _free(path: Path) -> bool:
    """Personne n'a-t-il ce fichier ouvert ? Sous Windows, un fichier qu'un lecteur tient ne se remplace pas."""
    if os.name != "nt" or not path.exists():
        return True
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # instance à part : rien n'est changé pour les autres
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)  # lecture, sans aucun partage, fichier existant
    if h is None or h == wintypes.HANDLE(-1).value:
        return False
    k32.CloseHandle(h)
    return True


def _level_tmp(cache: Path, vid: str, part: str) -> Path:
    return cache / f"{vid}{part[:-4]}.niv.tmp{part[-4:]}"   # ….kara.mp4 → ….kara.niv.tmp.mp4


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    for wait in (0.05, 0.1, 0.2, 0.4, None):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            # Windows refuse le remplacement tant qu'un autre processus tient le fichier d'arrivée ouvert : un
            # antivirus qui lit un fichier écrit à l'instant (vu le 2026-12-22, fichier réécrit 20 ms après sa
            # création). Cela dure quelques dizaines de millisecondes : on y revient, puis on renonce.
            if wait is None:
                raise
            time.sleep(wait)


def _level_swap(cache: Path, vid: str, parts: list[str], in_use) -> list[str]:
    """Met en place les fichiers réencodés ; rend ceux qui n'ont pas pu l'être (chanson en cours de lecture,
    fichier tenu par un lecteur) : ils restent notés dans {id}.niveau.json et un appel suivant finit."""
    todo = [(p, _level_tmp(cache, vid, p), cache / f"{vid}{p}") for p in parts]
    todo = [t for t in todo if t[1].exists()]  # plus de fichier réencodé : mis en place avant une interruption
    left = []
    with _files_lock:
        for _ in range(10):  # un antivirus regarde volontiers un fichier qui vient d'être écrit : on patiente 3 s
            if in_use() or all(_free(f) for _, _, f in todo):
                break
            time.sleep(0.3)
        if in_use() or not all(_free(f) for _, _, f in todo):
            return [p for p, _, _ in todo]
        for p, tmp, f in todo:
            for _ in range(6):
                if in_use():
                    break
                try:
                    tmp.replace(f)
                    break
                except OSError:
                    time.sleep(0.3)
            if tmp.exists():
                left.append(p)
        # Même date pour tous les fichiers de la chanson : karaoke.ensure_audio_extras refait la voix seule et
        # le clip à 35 % dès qu'ils sont plus anciens que le clip ou sa version karaoké.
        now = time.time()
        for p in parts:
            try:
                os.utime(cache / f"{vid}{p}", (now, now))
            except OSError:
                pass
    return left


def _keep_voice(cache: Path, vid: str, audio: Path | None = None) -> None:
    """Avant qu'une mise à niveau réencode le son : garde la voix seule telle que le modèle d'alignement
    l'aurait entendue ({id}.lyrics.voice.npy, 16 kHz, ~8 Mo), quand l'alignement mot à mot reste à faire ;
    word_align s'en sert puis l'efface. Le clip et sa version karaoké réencodés redonnent cette voix avec plus
    de bruit de codage (voix d'après comparée à celle d'avant, le 2026-12-21 : fidélité de 30 dB sur une
    chanson calme, 13 dB sur une chanson forte et dense), et ce que le modèle entend est gardé pour de bon.
    `audio` : le dossier où prendre le clip et sa version karaoké, s'ils ne sont pas pris dans le cache."""
    lyr = cache / f"{vid}.lyrics.json"
    orig, kara = (audio or cache) / f"{vid}.mp4", (audio or cache) / f"{vid}.kara.mp4"
    keep = lyr.with_suffix(".voice.npy")
    if keep.exists() or lyr.with_suffix(".emis.npy").exists() or not (lyr.exists() and orig.exists() and kara.exists()):
        return
    try:
        if not json.loads(lyr.read_text(encoding="utf-8")).get("found"):
            return
        tmp = keep.with_name(keep.stem + ".tmp.npy")
        np.save(tmp, vocals_16k(orig, kara).astype(np.float16))
        tmp.replace(keep)
    except Exception as e:  # l'alignement écoutera alors les fichiers réencodés
        log.warning("voix de %s non gardée avant la mise à niveau : %s", vid, str(e)[:200])


def level_parts(cache: Path, vid: str) -> tuple[list[str], str | None]:
    """(les fichiers de la chanson qui portent du son, celui d'entre eux que les écrans jouent par défaut)."""
    mid = f".v{round(MID_VOICE * 100)}.mp4"
    parts = [p for p in (mid, ".kara.mp4", ".mp4", ".kara.m4a", ".voice.m4a", ".m4a") if (cache / f"{vid}{p}").exists()]
    return parts, next((p for p in (mid, ".kara.mp4", ".mp4") if p in parts), None)


def level_sources(cache: Path, vid: str, state: dict) -> Path | None:
    """Le dossier où sont gardés les fichiers de la chanson tels qu'ils étaient avant sa mise à niveau
    (LEVEL_SOURCES) : si elle a été réencodée (`total`), qu'ils y sont tous, et qu'une mesure ne les a pas
    déjà récusés (`origine`). None sinon : la chanson n'a alors que ses fichiers du cache."""
    if not state.get("total") or state.get("origine"):
        return None
    parts, _ = level_parts(cache, vid)
    return LEVEL_SOURCES if parts and all((LEVEL_SOURCES / f"{vid}{p}").exists() for p in parts) else None


def level_stale(cache: Path, vid: str, state: dict) -> bool:
    """La chanson a-t-elle été réencodée avec un autre réglage de l'encodeur que celui d'aujourd'hui, ses
    fichiers d'avant étant gardés ? Elle gagne alors à être refaite à partir d'eux."""
    return state.get("enc") != LEVEL_ENC and level_sources(cache, vid, state) is not None


def level_song(cache: Path, vid: str, in_use=lambda: False, on_start=lambda: None, redo: bool = False) -> str:
    """Amène la chanson `vid` du dossier `cache` au niveau sonore commun, une fois pour toutes, et dit en
    quelques mots ce qui a été fait. À appeler avant que la chanson soit « prête » : ses fichiers sont remplacés.

    {id}.niveau.json garde ce qui a été mesuré et appliqué : `ref` (le fichier mesuré), `target`, `lufs` et
    `peak` mesurés avant, `gain` appliqué (dB), `total` (somme des gains depuis le fichier d'origine : 0 tant
    que les fichiers du cache sont ceux d'origine), `enc` (réglage de l'encodeur du dernier réencodage). On n'y
    revient que si le fichier joué par défaut n'est plus le même (chanson gardée avec sa voix, puis traitée)
    ou si le niveau visé a changé. `pending` : fichiers réencodés qui n'ont pas pu être mis en place.

    Une chanson déjà réencodée dont les fichiers d'avant sont gardés (level_sources) repart d'eux, pas de ses
    fichiers du cache : un seul réencodage la sépare de son fichier d'origine. `origine` note qu'ils ont été
    récusés (leur sonie n'est pas celle mesurée avant la mise à niveau : ce ne sont pas les bons).

    `in_use()` : la chanson est-elle en train de jouer ? Ses fichiers ne sont alors pas touchés.
    `on_start()` : appelé quand un réencodage commence vraiment (une dizaine de secondes).
    `redo` : refaire aussi une chanson réencodée avec un autre réglage de l'encodeur (level_stale). Pas à
    l'ajout d'une chanson, que cela ferait attendre : au passage du cache, quand rien ne presse."""
    target = tuning().get("niveau", LEVEL_TARGET)
    if not target:
        return "coupé"
    target = float(min(-8.0, max(-30.0, target)))
    parts, ref = level_parts(cache, vid)
    if ref is None:
        return "pas de fichier"
    marker = cache / f"{vid}.niveau.json"
    with _level_lock:
        try:
            state = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if state.get("pending"):
            left = _level_swap(cache, vid, state["pending"], in_use)
            if left:
                _write_json(marker, {**state, "pending": left})
                return "fichiers réencodés pas encore mis en place"
            state.pop("pending")
            _write_json(marker, state)
        same = state.get("ref") == ref and abs(state.get("target", 0.0) - target) < 0.3
        if same and not (redo and level_stale(cache, vid, state)):
            return "déjà fait"
        if in_use():
            return "en cours de lecture, remis à plus tard"
        src = level_sources(cache, vid, state)
        measured = loudness(src / f"{vid}{ref}") if src else None
        if src and (measured is None or abs(measured[0] - state.get("lufs", 99.0)) > 0.3):
            state["origine"] = "non reconnue"   # pas les fichiers dont la chanson est partie : on ne s'en sert pas
            _write_json(marker, state)
            if same:
                return "fichiers d'avant non reconnus, laissée telle quelle"
            src = None
        if not src:
            measured = loudness(cache / f"{vid}{ref}")
        if measured is None:
            return "son illisible"
        lufs, peak = measured
        gain = round(min(LEVEL_UP, max(-LEVEL_DOWN, target - lufs)), 1)
        before = 0.0 if src else state.get("total", 0.0)   # gain déjà porté par les fichiers dont on part
        state = {**{k: state[k] for k in ("enc", "origine") if k in state},
                 "ref": ref, "target": target, "lufs": lufs, "peak": peak, "gain": 0.0,
                 "total": before, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        if abs(gain) < LEVEL_STEP and not src:
            _write_json(marker, state)
            return f"déjà au niveau ({lufs:.1f} LUFS)"
        # Le niveau visé est celui des fichiers d'avant : ils sont remis tels quels, sans réencodage.
        restore = bool(src) and abs(gain) < LEVEL_STEP
        if restore:
            gain = 0.0
        on_start()
        _keep_voice(cache, vid, src)
        # Une chanson remontée passe par un limiteur, qui tient ses crêtes sous le plafond sans décaler le son
        # (latency) ; les mêmes filtres pour tous ses fichiers, qui restent ainsi alignés à l'échantillon près.
        chain = f"volume={gain}dB" + (f",alimiter=limit={LEVEL_CEIL}:level=false:latency=true" if gain > 0 else "")
        sound = ["-c:a", "copy"] if restore else [*AAC, "-af", chain]
        cmd = ["ffmpeg", "-v", "error", "-y"]
        for p in parts:
            cmd += ["-i", str((src or cache) / f"{vid}{p}")]
        for n, p in enumerate(parts):
            cmd += (["-map", f"{n}:v:0?", "-c:v", "copy"] if p.endswith(".mp4") else []) + [
                "-map", f"{n}:a:0", *sound, "-movflags", "+faststart", str(_level_tmp(cache, vid, p))]
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode:
            for p in parts:
                _level_tmp(cache, vid, p).unlink(missing_ok=True)
            raise RuntimeError(f"ffmpeg : {done.stderr.strip()[-300:]}")
        state.update(gain=gain, total=round(before + gain, 1), enc=LEVEL_ENC, pending=parts)
        if restore:
            state.pop("enc")
        _write_json(marker, state)
        how = " remis tels qu'avant" if restore else ", refaits depuis ceux d'avant" if src else ""
        left = _level_swap(cache, vid, parts, in_use)
        if left:
            _write_json(marker, {**state, "pending": left})
            return f"{gain:+.1f} dB calculés ({lufs:.1f} LUFS), fichiers pas encore mis en place"
        state.pop("pending")
        _write_json(marker, state)
        return f"{gain:+.1f} dB ({lufs:.1f} → {lufs + gain:.1f} LUFS, {len(parts)} fichiers{how})"


def _keep_voice_pcm(lyrics_path: Path, voice: np.ndarray) -> None:
    """Comme _keep_voice, à partir de la voix seule encore en mémoire (clip moins version karaoké, stéréo
    44,1 kHz) : ce que le modèle d'alignement entendra, sans aucun bruit de codage. Ramenée en mono 16 kHz par
    ffmpeg, comme vocals_16k le fait depuis les fichiers."""
    keep = lyrics_path.with_suffix(".voice.npy")
    try:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-",
                              "-ar", str(WORD_SR), "-f", "f32le", "-"],
                             input=voice.mean(0).astype(np.float32).tobytes(), capture_output=True, check=True).stdout
        tmp = keep.with_name(keep.stem + ".tmp.npy")
        np.save(tmp, (np.frombuffer(raw, np.float32) / (1 - GUIDE_VOICE)).astype(np.float16))
        tmp.replace(keep)
    except Exception as e:  # l'alignement écoutera alors les fichiers encodés
        log.warning("voix de %s non gardée pour l'alignement : %s", lyrics_path.name, str(e)[:200])


def level_first(video: Path, wav: np.ndarray, kara: np.ndarray, out_video: Path,
                keep_voice: Path | None = None) -> str | None:
    """Écrit d'emblée au niveau sonore commun la version karaoké d'un clip qui vient d'être traité, et avec elle
    le clip à 35 % de voix et la voix seule, puis met le clip lui-même à ce niveau. `wav` est le son du clip,
    `kara` sa version karaoké, tous deux en mémoire. Rend ce qui a été fait ; None si rien ne l'a été (mise à
    niveau coupée, son muet, fichiers nommés autrement que dans le cache) : l'appelant écrit alors la version
    karaoké telle quelle, et level_song fera le reste comme avant. Rien n'est laissé à moitié fait : les
    fichiers ne sont mis en place qu'une fois tous écrits.

    Avant (jusqu'au 2026-12-21), la version karaoké était encodée une première fois, le clip à 35 % et la voix
    seule étaient tirés du clip et de cette version déjà encodés puis encodés à leur tour, et level_song
    réencodait le tout pour appliquer le gain : deux encodages pour la version karaoké, trois pertes pour le
    clip à 35 % et la voix seule. Ici la sonie est mesurée en mémoire sur ce que sera le fichier joué par
    défaut (le clip à 35 % de voix), et le gain part dans l'encodage : un seul pour chacun des trois. Le clip
    d'origine garde un réencodage, de fichier à fichier comme dans level_song : son son vient déjà encodé du
    site. Même mesure, même gain, mêmes filtres et même marque {id}.niveau.json que level_song, qui ne trouve
    ensuite plus rien à faire.

    `keep_voice` : fichier des paroles de la chanson ; la voix seule y est gardée pour l'alignement mot à mot
    (_keep_voice_pcm). Seul le clip peut rester à mettre en place (`pending` dans la marque), si un lecteur le
    tient : level_song s'en charge à son prochain passage."""
    target = tuning().get("niveau", LEVEL_TARGET)
    cache, vid = out_video.parent, out_video.name[:-len(".kara.mp4")]
    if not target or out_video.name != f"{vid}.kara.mp4" or video != cache / f"{vid}.mp4":
        return None
    target = float(min(-8.0, max(-30.0, target)))
    mid_part = f".v{round(MID_VOICE * 100)}.mp4"
    new = [mid_part, ".kara.mp4", ".voice.m4a"]            # écrits ici pour la première fois
    tmp = {p: _level_tmp(cache, vid, p) for p in [*new, ".mp4"]}
    n = min(wav.shape[1], kara.shape[1])
    wav, kara = wav[:, :n], kara[:, :n]
    part = (MID_VOICE - GUIDE_VOICE) / (1 - GUIDE_VOICE)   # voir voice_extras : karaoké + part × (clip − karaoké)
    with _level_lock:
        mix = kara * (1 - part)
        mix += part * wav
        measured = loudness_pcm(mix)
        if measured is None:
            return None
        lufs, peak = measured
        gain = round(min(LEVEL_UP, max(-LEVEL_DOWN, target - lufs)), 1)
        if abs(gain) < LEVEL_STEP:
            gain = 0.0
        chain = None if not gain else f"volume={gain}dB" + (
            f",alimiter=limit={LEVEL_CEIL}:level=false:latency=true" if gain > 0 else "")
        placed = []
        try:
            mux(video, mix, tmp[mid_part], chain)
            mux(video, kara, tmp[".kara.mp4"], chain)
            np.subtract(wav, kara, out=mix)   # la voix seule : ce que le clip a de plus que sa version karaoké
            if keep_voice is not None:
                _keep_voice_pcm(keep_voice, mix)
            np.clip(mix, -1, 1, out=mix)
            done = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                                   *AAC, *(["-af", chain] if chain else []), "-movflags", "+faststart",
                                   str(tmp[".voice.m4a"])], input=mix.T.tobytes(), capture_output=True)
            if done.returncode:
                raise RuntimeError(f"ffmpeg : {done.stderr.decode('utf-8', errors='replace').strip()[-300:]}")
            del mix
            if gain:   # le clip lui-même, de fichier à fichier comme level_song
                done = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-map", "0:v:0?", "-c:v", "copy",
                                       "-map", "0:a:0", *AAC, "-af", chain, "-movflags", "+faststart", str(tmp[".mp4"])],
                                      capture_output=True, text=True, encoding="utf-8", errors="replace")
                if done.returncode:
                    raise RuntimeError(f"ffmpeg : {done.stderr.strip()[-300:]}")
            for p in new:   # des fichiers neufs, que personne ne lit encore ; un antivirus peut les tenir un instant
                for attempt in range(10):
                    try:
                        tmp[p].replace(cache / f"{vid}{p}")
                        placed.append(p)
                        break
                    except OSError:
                        if attempt == 9:
                            raise
                        time.sleep(0.3)
        except BaseException:
            for p in tmp.values():
                p.unlink(missing_ok=True)
            for p in placed:
                (cache / f"{vid}{p}").unlink(missing_ok=True)
            if keep_voice is not None:
                keep_voice.with_suffix(".voice.npy").unlink(missing_ok=True)
            raise
        marker = cache / f"{vid}.niveau.json"
        state = {"ref": mid_part, "target": target, "lufs": lufs, "peak": peak, "gain": gain, "total": gain,
                 "at": time.strftime("%Y-%m-%d %H:%M:%S"), "first": True}   # first : écrite au premier encodage
        left = []
        if gain:
            state["enc"] = LEVEL_ENC
            _write_json(marker, {**state, "pending": [".mp4"]})
            left = _level_swap(cache, vid, [".mp4"], lambda: False)
        # Même date pour les fichiers écrits ici (et pour le clip s'il vient d'être remplacé), comme _level_swap :
        # karaoke.ensure_audio_extras refait la voix seule et le clip à 35 % dès qu'ils sont plus anciens que le
        # clip ou sa version karaoké, et ce serait un encodage de plus.
        now = time.time()
        for p in [*new, *([".mp4"] if gain and not left else [])]:
            try:
                os.utime(cache / f"{vid}{p}", (now, now))
            except OSError:
                pass
        if left:
            return f"{gain:+.1f} dB ({lufs:.1f} LUFS) dès le premier encodage ; le clip d'origine reste à mettre en place"
        _write_json(marker, state)
        if not gain:
            return f"déjà au niveau ({lufs:.1f} LUFS), un seul encodage"
        return f"{gain:+.1f} dB ({lufs:.1f} → {lufs + gain:.1f} LUFS) dès le premier encodage"


def vocal_activity(vocals: np.ndarray) -> np.ndarray:
    """Masque « quelqu'un chante » par tranches de HOP secondes."""
    mono = vocals.mean(0)
    hop = int(SR * HOP)
    n = len(mono) // hop
    rms = np.sqrt((mono[: n * hop].reshape(n, hop) ** 2).mean(1) + 1e-12)
    db = 20 * np.log10(rms)
    loud = np.percentile(db, 95)
    return db > max(loud - 18, -45)


def voice_envelope(vocals: np.ndarray) -> np.ndarray:
    """Niveau de la voix (dB) par tranches de ENV_STEP secondes, lissé sur 30 ms."""
    mono = vocals.mean(0)
    hop = int(SR * ENV_STEP)
    n = len(mono) // hop
    rms = np.sqrt((mono[: n * hop].reshape(n, hop) ** 2).mean(1) + 1e-12)
    rms = np.convolve(rms, np.ones(3) / 3, mode="same")
    return (20 * np.log10(rms + 1e-9)).astype(np.float32)


def voice_edges(env: np.ndarray) -> np.ndarray:
    """Pour chaque tranche de l'enveloppe, à quel point la voix « attaque » à cet instant.

    C'est son niveau moyen dans les 250 ms qui suivent, compté deux fois, moins son niveau dans les 250 ms qui
    précèdent (une respiration suffit à le faire baisser) et moins son niveau dans les 750 ms d'avant (qui ne
    baisse qu'après un vrai silence). Le niveau va de 0 (30 dB sous les passages forts) à 1 : une pente
    douce, pour qu'un bruit de respiration ne compte pas comme une voix. Une reprise franche après un silence
    vaut donc près de 2, une ligne enchaînée après une respiration 0,3 à 0,6, une ligne posée en plein chant
    0, une ligne posée là où la voix s'arrête une valeur négative."""
    sung = env[env > env.max() - 60]
    top = float(np.percentile(sung if len(sung) else env, 95))
    a = np.clip((env - (top - 30)) / 30, 0, 1)
    cs = np.concatenate([[0.0], np.cumsum(a, dtype=np.float64)])
    n, i = len(a), np.arange(len(a))

    def mean(lo: int, hi: int) -> np.ndarray:
        i0, i1 = np.clip(i + lo, 0, n), np.clip(i + hi, 0, n)
        return (cs[i1] - cs[i0]) / np.maximum(1, i1 - i0)

    return (2 * mean(2, 25) - mean(-25, -2) - mean(-100, -25)).astype(np.float32)


def voice_restarts(active: np.ndarray, quiet: float = 1.5) -> np.ndarray:
    """Instants (s) où la voix reprend après au moins `quiet` s de silence, et tient (0,5 s dans la seconde qui
    suit). Ce sont les repères les plus sûrs d'un calage : une ligne des paroles doit commencer là.

    Pris sur le masque de vocal_activity (voix franchement là, à 18 dB sous ses passages forts), au pas de
    HOP. Les chercher plus tôt et plus finement sur l'enveloppe (à 24 dB dessous) accroche le bruit de la
    respiration qui précède la phrase : essayé le 2026-12-21, les lignes partaient 0,3 à 0,5 s trop tôt."""
    q, out = int(quiet / HOP), []
    for i in range(q, len(active) - 10):
        if active[i] and not active[i - q: i].any() and active[i: i + 10].sum() >= 5:
            out.append(i * HOP)
    return np.array(out)


# ---------- paroles ----------
def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


NOISE = re.compile(r"(?i)\b(official\s*(music\s*)?video|official\s*audio|music\s*video|lyrics?(\s*video)?|"
                   r"video\s*clip|клип|премьера\s*клипа|премьера|hd|hq|4k|remaster(ed)?|live|текст(\s*песни)?)\b")


def guess_artist_track(info: dict) -> list[tuple[str, str]]:
    """Couples (artiste, titre) plausibles, du plus sûr au moins sûr."""
    out = []
    if info.get("artist") and info.get("track"):
        out.append((info["artist"].split(",")[0].strip(), info["track"].strip()))
    t = re.sub(r"[\(\[【].*?[\)\]】]", " ", info.get("title") or "")
    t = NOISE.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" -–—|«»\"'")
    parts = re.split(r"\s+[-–—|]\s+|\s*[«\"]\s*", t, maxsplit=1)
    if len(parts) == 2 and parts[0] and parts[1]:
        a, b = parts[0].strip(" «»\"'"), parts[1].strip(" «»\"'")
        out += [(a, b), (b, a), ("", b), ("", a)]  # l'« artiste » d'un titre YouTube est souvent le film
    channel = re.sub(r"(?i)\s*(- topic|official|vevo)\s*$", "", info.get("channel") or "").strip()
    if channel:
        out.append((channel, t))
    out.append(("", t))
    # « Ничего на свете лучше нету! Бременские музыканты » : chaque morceau de phrase seul
    for seg in re.split(r"\s*[!?.;]+\s*", t):
        if seg != t and len(seg.split()) >= 2:
            out.append(("", seg))
    return out


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"\w+", s.lower().replace("ё", "е")) if len(w) >= 3 and not w.isdigit()}


def title_match(track: str, title: str) -> bool:
    """Le titre LRCLIB doit se retrouver dans le titre de la vidéo : sans ce garde-fou, une recherche
    floue (« Бременские музыканты ») ramenait une autre chanson du même disque (« Песенка разбойников »).
    On compare le début des mots (5 lettres) pour tolérer les déclinaisons russes."""
    stem = lambda ws: {w[:5] for w in ws}
    tr = stem(_words(re.sub(r"[\(\[].*?[\)\]]", " ", track)))  # sans « [Из м/ф …] »
    if not tr:
        return False
    return len(tr & stem(_words(title))) / len(tr) >= 0.5


def _cyr_ratio(s: str) -> float:
    letters = [c for c in s if c.isalpha()]
    return sum("а" <= c.lower() <= "я" or c in "ёЁ" for c in letters) / len(letters) if letters else 0.0


def same_script(lyrics: str, title: str) -> bool:
    """Titre en cyrillique → paroles en cyrillique (écarte les reprises traduites, lituaniennes, etc.)."""
    return _cyr_ratio(title) < 0.5 or _cyr_ratio(LRC_TIME.sub("", lyrics)) >= 0.8


def search_lyrics(info: dict) -> tuple[list[dict], list[dict]]:
    """Cherche les paroles sur LRCLIB. Renvoie (fiches synchronisées, fiches au texte seul).

    Fiches synchronisées : une par jeu de temps différent, de la durée la plus proche de celle de la vidéo à
    la plus éloignée ; le choix entre elles se fait dans choose_lyrics. Fiches au texte seul (`plainLyrics`
    sans `syncedLyrics`) : rendues seulement quand aucune recherche n'a donné de fiche synchronisée, trois au
    plus, celles de la recherche la plus sûre ; leur texte est posé sur la voix par place_text, ou affiché à
    l'estime (spread_lines)."""
    duration = info.get("duration") or 0
    title = info.get("title") or ""
    seen, plain = set(), []

    def distinct(rows: list[dict], key: str) -> list[dict]:
        rows = sorted(rows, key=lambda r: abs((r.get("duration") or 0) - duration))
        out, texts = [], set()
        for r in rows:  # beaucoup de fiches recopient le même contenu : une seule par contenu
            if r[key] not in texts:
                texts.add(r[key])
                out.append(r)
        return out

    for artist, track in guess_artist_track(info):
        if not track or (artist, track) in seen:
            continue
        seen.add((artist, track))
        params = {"track_name": track, "artist_name": artist} if artist else {"q": track}
        try:
            results = _get(f"{LRCLIB}/search?{urllib.parse.urlencode(params)}")
        except Exception as e:
            log.warning("LRCLIB : %s", e)
            continue
        fits = [r for r in results if not r.get("instrumental") and title_match(r.get("trackName") or "", title)]
        synced = [r for r in fits if r.get("syncedLyrics") and same_script(r["syncedLyrics"], title)]
        if synced:
            rows = distinct(synced, "syncedLyrics")
            log.info("paroles trouvées : %d fiche(s), %d jeu(x) de temps (recherche %r)", len(synced), len(rows), params)
            return rows, []
        if not plain:
            plain = distinct([r for r in fits if r.get("plainLyrics") and same_script(r["plainLyrics"], title)],
                             "plainLyrics")[:3]
            if plain:
                log.info("paroles sans temps trouvées : %d fiche(s) (recherche %r)", len(plain), params)
    return [], plain


def find_lyrics(info: dict) -> list[dict]:
    """Les fiches synchronisées de search_lyrics (liste vide si rien)."""
    return search_lyrics(info)[0]


PLAIN_TAG = re.compile(r"(?i)^\s*(\[[^\]]*\]|\(?\s*(x\s*\d+|\d+\s*x|bis|ter|refrain|chorus|verse|couplet|pont|bridge|intro|"
                       r"outro|припев|куплет|проигрыш)\b[^)]{0,20}\)?)\s*:?\s*$")


def parse_plain(text: str) -> list[str]:
    """Les lignes à chanter d'un texte de paroles sans temps : sans lignes vides ni repères de structure
    (« [Refrain] », « (x2) », « Припев: »)."""
    out = []
    for raw in INVISIBLE.sub("", text).splitlines():
        s = re.sub(r"\s+", " ", raw).strip()
        if s and not PLAIN_TAG.match(s):
            out.append(s[:200])
    return out[:300]


def _share(t0: float, t1: float, weights: list[float], active: np.ndarray | None) -> list[float]:
    """Débuts de lignes à répartir entre t0 et t1 au prorata de leur longueur : sur le temps chanté de
    l'intervalle quand la voix est connue (au moins une demi-seconde de chant par ligne), sinon sur sa durée."""
    cum = np.cumsum([0.0] + list(weights))[:-1] / max(float(sum(weights)), 1e-9)
    if active is not None:
        a, b = int(t0 / HOP), min(len(active), int(np.ceil(t1 / HOP)))
        voiced = active[a:b].astype(float)
        if b > a and voiced.sum() * HOP >= 0.5 * len(weights):
            acc = np.cumsum(voiced)
            return [t0 + float(np.searchsorted(acc, c * acc[-1], side="right")) * HOP for c in cum]
    return [t0 + (t1 - t0) * float(c) for c in cum]


def _timed(texts: list[str], starts: list[float], stop: float) -> list[dict]:
    """Lignes de paroles à partir de leurs débuts : la fin d'une ligne suit la règle de parse_lrc."""
    lines = []
    for i, (text, t) in enumerate(zip(texts, starts)):
        nxt = starts[i + 1] if i + 1 < len(starts) else stop
        lines.append({"t": round(t, 2), "end": round(max(min(nxt, t + 1.5 + 0.11 * len(text)), t + 0.8), 2), "text": text})
    return lines


def spread_lines(texts: list[str], duration: float | None, active: np.ndarray | None = None) -> list[dict]:
    """Temps À L'ESTIME pour des paroles dont on n'a que le texte : les lignes se partagent le temps chanté
    (masque de la voix isolée) ou, sans voix isolée, la durée du morceau moins une intro et une fin, au
    prorata de leur longueur. Ce n'est pas un calage : les écrans montrent alors une feuille de paroles qui
    défile (`loose` dans le fichier de paroles), pas une ligne à suivre au mot près."""
    weights = [len(t) + 8 for t in texts]
    if active is not None and active.any():
        idx = np.flatnonzero(active)
        t0, t1 = max(0.0, idx[0] * HOP - 0.2), (idx[-1] + 1) * HOP
    else:
        dur = float(duration or 210.0)
        t0, t1, active = min(15.0, 0.08 * dur), 0.94 * dur, None
    return _timed(texts, _share(t0, t1, weights, active), t1)


LRC_TIME = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
INVISIBLE = re.compile("[\ufeff\u200b-\u200f\u2060]")  # marque d'ordre des octets et espaces sans largeur


def parse_lrc(text: str) -> list[dict]:
    rows = []
    for raw in INVISIBLE.sub("", text).splitlines():
        stamps = LRC_TIME.findall(raw)
        if not stamps:
            continue
        words = LRC_TIME.sub("", raw).strip()
        for m, s in stamps:
            rows.append((int(m) * 60 + float(s.replace(":", ".")), words))
    rows.sort()
    lines = []
    for i, (t, words) in enumerate(rows):
        if not words:
            continue
        nxt = rows[i + 1][0] if i + 1 < len(rows) else t + 6
        # Fin du balayage : pas au-delà de la ligne suivante, ni bien plus long que le texte
        end = min(nxt, t + 1.5 + 0.11 * len(words))
        lines.append({"t": round(t, 2), "end": round(max(end, t + 0.8), 2), "text": words})
    return lines


LENGTH_SLACK = 10.0  # s : une fiche plus longue que le clip de plus que cela vient d'une autre version (attach_lyrics)


def crammed(lines: list[dict]) -> int:
    """Nombre de lignes impossibles à chanter : moins de 0,5 s avant la suivante. Plusieurs, c'est le signe
    d'une fiche mal synchronisée (« La Tribu de Dana » : les 6 dernières lignes entassées en 1,8 s, pour un
    final chanté pendant 30 s)."""
    return sum(1 for a, b in zip(lines, lines[1:]) if b["t"] - a["t"] < 0.5)


def _edge_at(edges: np.ndarray, times: np.ndarray) -> np.ndarray:
    """Attaque de la voix à chacun des instants donnés (0 hors du morceau)."""
    idx = np.round(np.asarray(times) / ENV_STEP).astype(int)
    ok = (idx >= 0) & (idx < len(edges))
    out = np.zeros(idx.shape, np.float32)
    out[ok] = edges[idx[ok]]
    return out


def _edge_near(edges: np.ndarray, t: float, tol: float = 0.15) -> float:
    """Plus forte attaque de la voix à ± `tol` s de l'instant t (0 hors du morceau)."""
    a, b = max(int(round((t - tol) / ENV_STEP)), 0), min(int(round((t + tol) / ENV_STEP)) + 1, len(edges))
    return float(edges[a:b].max()) if b > a else 0.0


def anchors(starts: np.ndarray, end: float, restarts: np.ndarray, tol: float = 0.5) -> tuple[int, int]:
    """(reprises de la voix qui tombent à ± `tol` s d'un début de ligne, reprises situées dans l'étendue des
    paroles). `starts` : débuts de ligne déjà calés ; `end` : fin de la dernière ligne."""
    if not len(starts) or not len(restarts):
        return 0, 0
    inside = restarts[(restarts >= starts[0] - 2) & (restarts <= end + 2)]
    return sum(1 for x in inside if np.abs(starts - x).min() <= tol), len(inside)


def choose_lyrics(entries: list[dict], active: np.ndarray | None, edges: np.ndarray | None = None,
                  restarts: np.ndarray | None = None) -> tuple[dict, list[dict], dict | None] | None:
    """Parmi les fiches de LRCLIB (rangées par durée la plus proche), celle qui colle le mieux à ce clip, ses
    lignes et son calage global (None si la voix n'a pas été isolée).

    Ni la durée annoncée ni la part de voix sous les lignes ne suffisent (mesuré sur 12 clips, le 2026-12-21) :
    - « La Tribu de Dana », clip de 289 s : onze fiches de 286 à 290 s portaient les temps de la version
      courte de 227 s, final entassé en 2 s ; la plus proche en durée était l'une d'elles ;
    - « Il suffira d'un signe » : la fiche de même durée que le clip suit un autre montage, 5 reprises de la
      voix sur 16 tombent sur un début de ligne, contre 16 sur 16 pour deux autres fiches ;
    - « Бременские музыканты » : la fiche qui couvre le plus de voix (23 lignes) est celle d'une reprise au
      tempo différent ; aucune de ses lignes ne tombe sur une reprise de la voix.
    On garde donc la fiche qui a le plus de preuves pour elle : une par reprise de la voix tombant sur un
    début de ligne, plus la moitié de l'attaque de la voix à chaque début de ligne (2 pour une reprise
    franche), mesurée avant que les reprises fixent la position (voir fit_lyrics). Sans voix isolée : la
    durée la plus proche parmi les fiches sans lignes entassées."""
    parsed = [(e, lines) for e, lines in ((e, parse_lrc(e["syncedLyrics"])) for e in entries) if lines]
    if not parsed:
        return None
    if active is None or not active.any():
        entry, lines = min(parsed, key=lambda p: crammed(p[1]) >= 3)  # min garde le premier en cas d'égalité
        fit = None
    else:
        if restarts is None:
            restarts = voice_restarts(active)
        scored = []
        for e, lines in parsed:
            fit = fit_lyrics(lines, active, edges, restarts)
            starts = np.array([ln["t"] for ln in lines]) + fit["offset"]
            hit, total = anchors(starts, lines[-1]["end"] + fit["offset"], restarts)
            # accord à None : aucun décalage ne pose les lignes sur de la voix, la fiche n'a que ses reprises
            proof = fit["score"] if edges is None else hit + 0.5 * len(lines) * (fit["accord"] or 0.0)
            scored.append((proof, hit, e, lines, fit, total))
        best = max(x[0] for x in scored)
        near = [x for x in scored if x[0] >= best - (0.01 if edges is None else 0.05) * abs(best)]
        # Dans l'ordre des durées : à preuves équivalentes, la durée la plus proche l'emporte ; entre fiches de
        # cette durée-là, celle qui a le plus de reprises de la voix sur un début de ligne (« Il changeait la
        # vie » : quatre fiches de 239 s à moins de 5 % l'une de l'autre, 8, 9, 10 et 8 reprises sur 10).
        same = [x for x in near if x[2].get("duration") == near[0][2].get("duration")]
        _, _, entry, lines, fit, _ = max(same, key=lambda x: (x[1], x[0]))  # max garde le premier en cas d'égalité
        if len(scored) > 1:
            log.info("choix des paroles : %s", ", ".join(
                f"n° {e.get('id')} ({e.get('duration')} s) {p:.1f} [{h}/{n} reprises]{' (retenue)' if e is entry else ''}"
                for p, h, e, _, _, n in scored))
    log.info("paroles retenues : %s — %s (%s s, fiche LRCLIB n° %s)", entry.get("artistName"), entry.get("trackName"),
             entry.get("duration"), entry.get("id"))
    return entry, lines, fit


def _coverage(lines: list[dict], active: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Score de recouvrement pour chaque décalage de -20 à +90 s (un clip ajoute souvent une intro, ou une
    scène de film, absente de la version album) : +1 par tranche de ligne posée sur de la voix, -0,6 par
    tranche posée sur du silence. Renvoie (décalages en tranches de HOP, scores, masque des lignes)."""
    n = len(active)
    span = int((lines[-1]["end"] + 1) / HOP)
    lyr = np.zeros(span)
    for ln in lines:
        lyr[int(ln["t"] / HOP): int(ln["end"] / HOP)] = 1
    act = np.where(active, 1.0, -0.6)
    ks = np.arange(int(-20 / HOP), int(90 / HOP) + 1)
    scores = np.full(len(ks), -np.inf)
    for idx, k in enumerate(ks):
        # paroles décalées de k tranches : lyr[j] tombe sur act[j + k]
        j0, j1 = max(0, -k), min(span, n - k)
        if j1 > j0:
            scores[idx] = float(lyr[j0:j1] @ act[j0 + k: j1 + k])
    return ks, scores, lyr


def fit_lyrics(lines: list[dict], active: np.ndarray, edges: np.ndarray | None = None,
               restarts: np.ndarray | None = None) -> dict:
    """Calage global des paroles sur la voix isolée : `offset` (s) à ajouter aux temps de la fiche, `covered`
    (part de voix sous les lignes), `score` (recouvrement) et `accord` (attaque moyenne de la voix aux débuts
    de ligne à l'issue du premier temps ci-dessous, None sans enveloppe).

    Le recouvrement seul dit où les lignes sont sur de la voix, pas où elles commencent : dans un passage
    chanté sans pause (rap, couplet suivi de « la la la »), des décalages distants de plusieurs secondes se
    valent, et il plaçait les lignes jusqu'à 1,4 s trop tôt (« Comme toi », « La Tribu de Dana ») ou 4,5 s
    trop tard (« Бременские музыканты »). Le calage se fait donc en deux temps :
    1. parmi les décalages qui gardent 90 % du meilleur recouvrement, celui où recouvrement (ramené à 1) +
       attaque moyenne de la voix aux débuts de ligne est le plus grand : le recouvrement écarte les faux amis
       (paroles décalées d'une ligne ou d'un couplet entier), l'attaque désigne le bon voisinage ;
    2. les reprises de la voix après un silence fixent la position : on retire l'écart médian entre elles et
       le début de ligne le plus proche, quand au moins trois reprises s'accordent. Les attaques seules
       suivent le temps fort que la personne a tapé, souvent après les premières syllabes de la ligne
       (0,5 s de retard sur « Бременские музыканты ») ; la reprise de la voix, elle, est la première syllabe.
    Une règle de départage « au plus proche de l'écart de durée » s'est révélée fausse sur un vrai clip
    (intro ET fin ajoutées). Limite connue : un clip où des passages sont coupés ne peut pas coller partout ;
    block_offsets en rattrape une partie, ↑/↓ sur l'écran le reste."""
    if not lines or not active.any():
        return {"offset": 0.0, "covered": 0.0, "score": 0.0, "accord": None}
    ks, scores, lyr = _coverage(lines, active)
    top = float(scores.max())
    # Score nul ou négatif : aucun décalage ne pose plus de lignes sur de la voix que sur du silence (voix à
    # peine isolée, paroles d'une autre chanson). Le « meilleur » serait alors le bord de la plage, +90 s, là
    # où le moins de lignes restent dans le morceau : on garde les temps de la fiche.
    offset, accord = float(ks[int(np.argmax(scores))]) * HOP if top > 0 else 0.0, None
    if edges is not None and top > 0:
        starts = np.array([ln["t"] for ln in lines])
        keep = scores >= 0.9 * top
        cand = ((ks[keep] * HOP)[:, None] + np.arange(-0.04, 0.0401, 0.02)[None, :]).ravel()
        cover = np.repeat(scores[keep] / top, 5)
        attack = _edge_at(edges, cand[:, None] + starts[None, :]).mean(axis=1)
        j = int(np.argmax(cover + attack))
        offset, accord = float(cand[j]), round(float(attack[j]), 3)
        if restarts is not None and len(restarts):
            gaps = np.array([(starts + offset)[np.argmin(np.abs(starts + offset - v))] - v for v in restarts])
            gaps = gaps[np.abs(gaps) <= 0.7]
            if len(gaps) >= 3 and (np.abs(gaps - np.median(gaps)) <= 0.3).mean() >= 0.5:
                offset -= float(np.median(gaps))
    k = int(round(offset / HOP))
    j0, j1 = max(0, -k), min(len(lyr), len(active) - k)
    covered = float(lyr[j0:j1] @ active[j0 + k: j1 + k]) / (lyr.sum() or 1) if j1 > j0 else 0.0
    return {"offset": round(offset, 2), "covered": round(covered, 3), "score": top, "accord": accord}


def split_blocks(lines: list[dict], gap: float = 8.0) -> list[list[int]]:
    """Indices des lignes regroupés en couplets : une pause de plus de `gap` s entre deux lignes coupe."""
    blocks, cur = [], []
    for i, ln in enumerate(lines):
        if cur and ln["t"] - lines[i - 1]["end"] > gap:
            blocks.append(cur)
            cur = []
        cur.append(i)
    if cur:
        blocks.append(cur)
    return blocks


def block_offsets(lines: list[dict], active: np.ndarray, base: float, reach: float = 25.0) -> list[float]:
    """Décalage de chaque ligne, couplet par couplet, autour du décalage global `base`.

    Un clip peut raccourcir ou déplacer une pause instrumentale de l'album (Кино, « Звезда по имени Солнце » :
    28 s de pause dans l'album, 8 s dans le clip, la musique reportée à la fin). Chaque couplet cherche donc
    son propre décalage dans ±`reach` s, sans jamais commencer avant la fin du couplet précédent. Un couplet
    de moins de 3 lignes manque d'indices : il suit le décalage du précédent."""
    n = len(active)
    act = np.where(active, 1.0, -0.6)
    smooth = np.convolve(active.astype(float), np.ones(7) / 7, mode="same") > 0.5
    offsets = [base] * len(lines)
    prev_off, prev_end = base, -1e9
    blocks = split_blocks(lines)
    EDGE = int(3 / HOP)  # 3 s de silence attendus avant et après un couplet : c'est ce qui l'épingle

    def silence(a: int, b: int) -> float:
        a, b = max(a, 0), min(b, n)
        return float((~smooth[a:b]).sum()) if b > a else 0.0

    def coverage(block: list[int], o: float) -> float:
        """Part des tranches sous les lignes du couplet où l'on entend une voix."""
        hit = tot = 0
        for i in block:
            a, b = int((lines[i]["t"] + o) / HOP), int((lines[i]["end"] + o) / HOP)
            tot += max(b - a, 0)
            a, b = max(a, 0), min(b, n)
            if b > a:
                hit += int(smooth[a:b].sum())
        return hit / tot if tot else 0.0

    for block in blocks:
        if len(block) < 3:
            off = prev_off
        else:
            best, off = -np.inf, prev_off
            for k in range(int((base - reach) / HOP), int((base + reach) / HOP) + 1):
                o = k * HOP
                if lines[block[0]]["t"] + o < prev_end - 0.5:
                    continue
                score = 0.0
                for i in block:
                    a, b = int((lines[i]["t"] + o) / HOP), int((lines[i]["end"] + o) / HOP)
                    a, b = max(a, 0), min(b, n)
                    if b > a:
                        score += float(act[a:b].sum())
                start = int((lines[block[0]]["t"] + o) / HOP)
                end = int((lines[block[-1]]["end"] + o) / HOP)
                score += 1.5 * (silence(start - EDGE, start) + silence(end, end + EDGE))
                score -= 2.0 * abs(o - prev_off)  # à égalité, rester près du couplet précédent
                if score > best:
                    best, off = score, o
            # Dans une longue zone chantée, un couplet peut glisser en gagnant un peu de score : on ne le
            # déplace que s'il y gagne nettement en voix sous ses lignes (Цой, « Группа крови », glissait de 15 s).
            stay = prev_off if lines[block[0]]["t"] + prev_off >= prev_end - 0.5 else off
            if off != stay and coverage(block, off) - coverage(block, stay) < 0.15:
                off = stay
        for i in block:
            offsets[i] = round(off, 2)
        prev_off, prev_end = off, lines[block[-1]]["end"] + off
    return offsets


def refine_blocks(lines: list[dict], offsets: list[float], base: float, edges: np.ndarray) -> list[float]:
    """Calage fin des couplets que block_offsets a déplacés : leur décalage vient du seul recouvrement, au pas
    de HOP. On cherche à ±1 s celui où la voix attaque le mieux aux débuts de leurs lignes, et on ne le garde
    que s'il y gagne nettement (0,15) sans faire commencer le couplet avant la fin du précédent."""
    out = list(offsets)
    shifts = np.arange(-1.0, 1.0001, 0.02)
    zero = int(np.argmin(np.abs(shifts)))
    prev_end = -1e9
    for block in split_blocks(lines):
        off = offsets[block[0]]
        if len(block) >= 3 and abs(off - base) >= 0.3:
            starts = np.array([lines[i]["t"] for i in block]) + off
            attack = _edge_at(edges, shifts[:, None] + starts[None, :]).mean(axis=1)
            j = int(np.argmax(attack))
            if attack[j] - attack[zero] >= 0.15 and starts[0] + shifts[j] >= prev_end - 0.5:
                off = round(off + float(shifts[j]), 2)
                for i in block:
                    out[i] = off
        prev_end = lines[block[-1]]["end"] + off
    return out


# ---------- translittération (à la française) ----------
TR = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "é", "ё": "io", "ж": "j", "з": "z", "и": "i",
      "й": "ï", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
      "у": "ou", "ф": "f", "х": "kh", "ц": "ts", "ч": "tch", "ш": "ch", "щ": "chtch", "ъ": "", "ы": "y",
      "ь": "", "э": "è", "ю": "iou", "я": "ia", "і": "i", "ї": "ïi", "є": "ié", "ґ": "g"}
VOWELS = set("аеёиоуыэюяіїє")
# Translittération « à lire à voix haute » pour un francophone, pas une norme savante.
# Sans dictionnaire des accents toniques, on ne rend pas le « о » inaccentué prononcé « a ».
EXCEPTIONS = {"его": "iévo", "ничего": "nitchévo", "сегодня": "sévodnia", "что": "chto", "чтобы": "chtoby",
              "конечно": "kanéchna", "скучно": "skouchna", "солнце": "sontsé", "здравствуй": "zdrastvouï"}
NOT_GENITIVE = {"много", "немного", "строго", "дорого", "недорого", "убого", "полого", "отлого"}
DEVOICE = {"б": "p", "в": "f", "г": "k", "д": "t", "ж": "ch", "з": "s"}
CYR = re.compile(r"[а-яёіїєґ]", re.I)
WORD = re.compile(r"[а-яёіїєґ]+", re.I)


def _tr_word(w: str) -> str:
    low = w.lower()
    if low in EXCEPTIONS:
        r = EXCEPTIONS[low]
    else:
        tail = ""
        if low.endswith(("ться", "тся")):
            low, tail = low[: -4 if low.endswith("ться") else -3], "tsa"
        elif len(low) >= 4 and low.endswith(("ого", "его")) and low not in NOT_GENITIVE:
            tail = "ovo" if low.endswith("ого") else ("iévo" if low[-4] in VOWELS else "évo")
            low = low[:-3]
        out = []
        for i, c in enumerate(low):
            prev = low[i - 1] if i else ""
            last = i == len(low) - 1 and not tail and len(low) > 1  # « в », « к », « с » : on laisse
            if c == "е" and (not prev or prev in VOWELS or prev in "ьъ"):
                out.append("ié")
            elif last and c in DEVOICE:
                out.append(DEVOICE[c])
            elif last and c in "ьъ" and i and low[i - 1] in DEVOICE:
                out[-1] = DEVOICE[low[i - 1]]
            else:
                out.append(TR.get(c, c))
        r = "".join(out) + tail
    if w[0].isupper():
        r = r[:1].upper() + r[1:]
    return r


def transliterate(line: str) -> str | None:
    if not CYR.search(line):
        return None
    return WORD.sub(lambda m: _tr_word(m.group(0)), line)


# ---------- chaîne complète ----------
def process_clip(video: Path, out_video: Path, out_lyrics: Path, info: dict, threads: int, on_step) -> dict:
    """Retire la voix et prépare les paroles. Renvoie le dict des paroles (lines peut être vide)."""
    on_step("retrait de la voix")
    wav = decode_audio(video)
    vocals, accomp = separate(wav, threads, lambda: on_step("retrait de la voix, sur ce poste"))
    kara = accomp               # la version karaoké : l'accompagnement et un fond de voix, calculée sur place
    kara += GUIDE_VOICE * vocals
    del accomp
    on_step("mixage")
    said = None
    try:
        # Tout de suite au niveau sonore commun, avec le clip à 35 % de voix et la voix seule : un seul encodage.
        # La voix seule est gardée pour qui l'écoutera : le modèle d'alignement de ce poste, ou le serveur de
        # calcul (alignement, transcription des chansons sans fiche de paroles).
        said = level_first(video, wav, kara, out_video,
                           out_lyrics if word_model_ready() or remote_base() is not None else None)
    except Exception as e:
        log.warning("%s : mise à niveau dès le premier encodage abandonnée, on écrit comme avant : %s",
                    out_video.name, str(e)[:300])
    if said is None:
        mux(video, kara, out_video)   # level_song et karaoke.ensure_audio_extras feront le reste, comme avant
    else:
        log.info("niveau sonore de %s : %s", out_video.name[:-len(".kara.mp4")], said)
    active = vocal_activity(vocals)
    env = voice_envelope(vocals)
    np.save(out_lyrics.with_suffix(".activity.npy"), active)
    np.save(out_lyrics.with_suffix(".env.npy"), env.astype(np.float16))  # pour recaler plus tard sans Demucs
    del wav, vocals, kara
    try:
        lyrics = attach_lyrics(info, active, out_lyrics, on_step, env)
    except Exception:
        # Un calage qui échoue ne doit pas coûter la version karaoké qui vient d'être fabriquée : la chanson
        # passe sans paroles, et « python -I recaler.py --ecrire <id> » les refera sans repasser par Demucs.
        log.exception("paroles de %s non préparées", out_lyrics.name)
        lyrics = {"found": False, "lines": [], "offset": 0.0, "error": True}
        out_lyrics.write_text(json.dumps(lyrics, ensure_ascii=False), encoding="utf-8")
    later = False
    if not lyrics.get("found") and not lyrics.get("error") and can_hear():
        # Aucune fiche de paroles : celles que le serveur de calcul entend dans la voix, s'il sait transcrire.
        try:
            keep = out_lyrics.with_suffix(".voice.npy")
            # sans voix gardée, le clip moins sa version karaoké, tant qu'ils sont au même niveau (said à None)
            voice = np.load(keep).astype(np.float32) if keep.exists() else vocals_16k(video, out_video) if said is None else None
            heard = None if voice is None else hear_lyrics(info, voice, active, out_lyrics, on_step)
            if heard is not None:
                lyrics = heard
            else:
                later = True   # serveur pris ou éteint : hear_again le redemandera, la voix reste gardée pour lui
        except Exception:   # la chanson passe sans paroles, comme avant
            log.exception("transcription de %s abandonnée", out_lyrics.name)
    if not lyrics.get("found") and not later:
        out_lyrics.with_suffix(".voice.npy").unlink(missing_ok=True)   # pas de paroles : rien à aligner
    return lyrics


def attach_lyrics(info: dict, active: np.ndarray | None, out_lyrics: Path, on_step=lambda s: None,
                  env: np.ndarray | None = None) -> dict:
    """Cherche les paroles, les cale sur la voix isolée et les écrit dans `out_lyrics`.

    `active` (vocal_activity) et `env` (voice_envelope) viennent de la voix isolée. `active` à None (voix
    gardée, donc pas de Demucs) : paroles aux temps de LRCLIB, sans calage ; les flèches de l'écran
    permettent de rattraper un décalage.
    Dans le résultat : `anchors` = [reprises de la voix qui tombent sur un début de ligne, reprises situées
    dans l'étendue des paroles] ; `sure` = False quand moins de 70 % des reprises tombent sur un début de
    ligne (clip remonté, fiche d'une autre version), ou quand les lignes ne se posent nulle part sur la voix
    (voix à peine isolée) : le calage est alors douteux, et annoncé comme tel sur l'écran ;
    `check` = True quand la fiche dure plus de LENGTH_SLACK s de plus que le clip : elle vient d'une version
    plus longue, et les reprises de la voix ne suffisent pas à dire que ses temps tiennent (voir
    rescue_choice). Comme pour un calage douteux, le modèle d'alignement vérifie alors les paroles AVANT le
    premier passage de la chanson ; `sure` garde le verdict des reprises ;
    `rev` change dès que les temps changent : les écrans y rattachent le décalage manuel qu'ils mémorisent,
    pour ne pas l'appliquer à des paroles recalées depuis.
    Sans fiche synchronisée mais avec un texte de paroles : `untimed` (les temps ne viennent d'aucune fiche)
    et `loose` (ils sont à l'estime, spread_lines : les écrans montrent une feuille qui défile) ; `sure` est
    faux. word_align retire `loose` s'il parvient à poser le texte sur la voix."""
    on_step("paroles")
    lyrics = {"found": False, "lines": [], "offset": 0.0}
    edges = None if env is None or active is None else voice_edges(env)
    restarts = None if active is None else voice_restarts(active)
    synced, plain = search_lyrics(info)
    chosen = choose_lyrics(synced, active, edges, restarts)
    if not chosen:
        # Pas de paroles synchronisées : le texte seul, s'il existe. Ses lignes sont posées à l'estime
        # (`untimed`, `loose`) ; quand la voix est isolée, word_align les cale ensuite sur ce que le modèle
        # entend. Mieux vaut des paroles approximatives que pas de paroles du tout.
        for entry in plain:
            texts = parse_plain(entry.get("plainLyrics") or "")
            if len(texts) < 4:
                continue
            lines = spread_lines(texts, info.get("duration"), active)
            for ln in lines:
                tr = transliterate(ln["text"])
                if tr:
                    ln["tr"] = tr
            rev = hashlib.md5(",".join(f"{ln['t']:.2f}" for ln in lines).encode()).hexdigest()[:8]
            lyrics = {"found": True, "artist": entry.get("artistName"), "track": entry.get("trackName"),
                      "lrclib": entry.get("id"), "length": entry.get("duration"), "offset": 0.0, "confidence": None,
                      "accord": None, "anchors": None, "sure": False, "untimed": True, "loose": True, "rev": rev,
                      "lines": lines}
            log.info("paroles sans temps retenues : %s — %s (fiche LRCLIB n° %s, %d lignes), posées à l'estime",
                     entry.get("artistName"), entry.get("trackName"), entry.get("id"), len(lines))
            break
    if chosen:
        entry, lines, fit = chosen
        hit = total = accord = sure = None
        if fit is None:
            offset, confidence, offsets = 0.0, None, [0.0] * len(lines)
        elif fit["score"] <= 0:  # les lignes ne se posent nulle part sur la voix : temps de la fiche, sans retouche
            offset, confidence, offsets = fit["offset"], fit["covered"], [fit["offset"]] * len(lines)
        else:
            offset, confidence = fit["offset"], fit["covered"]
            offsets = block_offsets(lines, active, offset)
            if edges is not None:
                offsets = refine_blocks(lines, offsets, offset, edges)
            # Un couplet déplacé doit rapprocher les lignes des reprises de la voix, pas les en éloigner
            # (« Puisque tu pars », clip raccourci : 5 reprises sur 11 sans déplacement, 1 avec).
            raw, end = np.array([ln["t"] for ln in lines]), lines[-1]["end"]
            if anchors(raw + np.array(offsets), end + offsets[-1], restarts)[0] < anchors(raw + offset, end + offset, restarts)[0]:
                offsets = [offset] * len(lines)
        moved = sorted({o for o in offsets if abs(o - offset) >= 0.5})
        for ln, off in zip(lines, offsets):
            ln["t"] = round(ln["t"] + off, 2)
            ln["end"] = round(ln["end"] + off, 2)
            tr = transliterate(ln["text"])
            if tr:
                ln["tr"] = tr
        if fit is not None:
            starts = np.array([ln["t"] for ln in lines])
            hit, total = anchors(starts, lines[-1]["end"], restarts)
            accord = fit["accord"]
            # peu de reprises (chant presque continu) : on se fie à l'attaque de la voix aux débuts de ligne
            sure = bool(fit["score"] > 0 and (hit >= 0.7 * total if total >= 3 else (accord is None or accord >= 0.3)))
            log.info("calage des paroles : %+.2f s, %.0f %% des lignes sur de la voix, %d reprise(s) de la voix sur %d "
                     "sur un début de ligne%s%s", offset, confidence * 100, hit, total,
                     f", couplets recalés à {', '.join(f'{o:+.2f}' for o in moved)} s" if moved else "",
                     "" if sure else " : calage DOUTEUX")
        rev = hashlib.md5(",".join(f"{ln['t']:.2f}" for ln in lines).encode()).hexdigest()[:8]
        lyrics = {"found": True, "artist": entry.get("artistName"), "track": entry.get("trackName"),
                  "lrclib": entry.get("id"), "length": entry.get("duration"), "offset": offset,
                  "confidence": confidence, "accord": accord,
                  "anchors": None if hit is None else [hit, total], "sure": sure, "rev": rev, "lines": lines}
        clip, length = info.get("duration") or (len(active) * HOP if fit is not None else None), entry.get("duration")
        if fit is not None and isinstance(clip, (int, float)) and isinstance(length, (int, float)) and length - clip > LENGTH_SLACK:
            lyrics["check"] = True
            log.info("fiche de %.0f s pour un clip de %.0f s : elle vient d'une version plus longue, le modèle "
                     "d'alignement vérifiera ses temps avant le premier passage", length, clip)
    if not lyrics["found"] and active is not None:
        # Toujours pas de fiche : des paroles transcrites à l'oreille pour ce clip (hear_lyrics) restent en
        # place, un recalage (recaler.py) ne doit pas les remplacer par « introuvables ».
        try:
            old = json.loads(out_lyrics.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict) and old.get("found") and old.get("heard") and old.get("lines"):
            return old
    out_lyrics.write_text(json.dumps(lyrics, ensure_ascii=False), encoding="utf-8")
    return lyrics


# ---------- paroles transcrites à l'oreille : quand aucune fiche de paroles n'existe ----------
# Sans fiche LRCLIB (ni synchronisée ni texte seul), une chanson passait sans paroles. Le serveur de calcul de
# la maison sait transcrire la voix isolée (Whisper large-v3, route /karaoke/transcribe, voir _remote_job) :
# quinze à vingt secondes pour une chanson. Mesuré le 2026-12-22 sur trois chansons dont les paroles sont
# connues : 93 % des mots retrouvés pour une chanson russe posée, 88 % pour une chanson anglaise, 71 % pour un
# morceau français au débit très rapide ; 88 à 97 % des mots affichés sont justes. (Le premier réglage du
# serveur filtrait les silences avant d'écouter, et le chant rapide passait pour du silence : 23 % des mots
# du morceau français, des couplets entiers manquaient.) Ce sont donc des paroles approximatives, annoncées
# comme telles à l'écran (`heard` dans le fichier de paroles), et `partial` quand elles laissent de côté une
# bonne part du chant. Leurs temps viennent du modèle (0,2 à 0,3 s d'avance en médiane) : l'alignement mot à
# mot repasse derrière, comme pour toute chanson, et remet plus de neuf mots sur dix à moins de 0,3 s de
# l'instant que leur donne la fiche connue, alignée de la même façon.
# Le serveur est souvent pris, sa carte sert à autre chose : la chanson est alors prête sans paroles, sa voix
# seule reste gardée, et la demande est refaite plus tard (hear_again, karaoke.hearer).
# « transcription = 0 » dans calcul.txt : jamais de transcription, une chanson sans fiche reste sans paroles.
HEARD_LANGS = ("fr", "en", "ru", "de", "es", "it", "pt", "uk")   # ce que le serveur accepte, en plus de « auto »
HEARD_LINE = 42      # longueur visée d'une ligne affichée, en caractères : au-delà, la phrase est coupée
HEARD_GAP = 2.0      # silence entre deux mots d'une même phrase qui fait passer à la ligne (s) ; à 0,9 s, une
#                      note tenue coupait la phrase : un quart de lignes d'un seul mot sur la chanson anglaise
HEARD_PARTIAL = 0.7  # part du chant couverte par les lignes en dessous de laquelle les paroles sont « partielles »
#                      (mesuré : 94 % pour la chanson russe, 90 % pour l'anglaise, 87 % pour la française ; 96, 62
#                      et 30 % avec le premier réglage du serveur, qui laissait de côté des passages entiers)
HEARD_EARLY = 0.20   # s : la transcription date le début des mots en avance sur le chant. Mesuré le 2026-12-22
#                      contre le modèle d'alignement, sur les lignes qu'il suit (44 chansons, 8 100 mots) : 0,20 s
#                      en médiane, et 0,50 s pour le premier mot d'une ligne, daté dans le silence qui le précède.
#                      Ce mot ramené au premier instant chanté et le tout retardé de cette valeur (_heard_starts) :
#                      87 % des mots à 0,3 s près au lieu de 71 %, 63 % des débuts de ligne au lieu de 30 %, et
#                      1 % des mots en retard de plus de 0,3 s (à 0,25 s : 88 % et 1,7 % ; un mot allumé un peu tôt
#                      ne gêne pas, un mot en retard se voit). Ce qui reste : un mot enchaîné sur une note tenue.
#                      Le serveur peut faire ce décalage lui-même : il le dit alors dans sa réponse (`word_shift`,
#                      en secondes), et rien n'est ajouté ici — ni deux fois, ni zéro. Il peut aussi recaler le
#                      début des mots qui suivent un silence (`onset`, le nom de sa règle). Mesuré sur les mêmes
#                      chansons avec sa règle du 2026-12-22 (durée du mot, attaque, 0,05 s d'avance) : 92 % des
#                      mots à 0,3 s près et 81 % des débuts de ligne avec ses temps seuls ; 93 % et 86 % — 92 %
#                      après un silence d'une demi-seconde — quand le premier instant chanté d'ici passe encore
#                      derrière, pour 1 % de mots en retard dans les deux cas. Ce recalage-là reste donc, quoi
#                      que le serveur déclare.
# ce qu'un modèle de transcription « entend » là où personne ne chante : des génériques de sous-titres
_HEARD_JUNK = re.compile(r"sous-?titr|amara\.org|merci d'avoir regard|thanks? for watching|subtitles? by|"
                         r"субтитр|продолжение следует", re.I)
_transcribe_off_until = 0.0   # après un échec du serveur sur une transcription, on ne lui en redemande pas avant
_transcribe_missed = 0        # transcriptions parties au serveur et restées sans réponse utilisable (hear_missed)


def hear_missed() -> int:
    """Nombre de transcriptions parties au serveur de calcul et restées sans réponse utilisable depuis le
    lancement (délai dépassé, réponse fausse). Qui en demande une sait ainsi, quand rien ne lui revient, si sa
    demande est partie pour rien ou n'est pas partie du tout (serveur pris, son du clip en cours de mise à
    niveau) : karaoke.hearer ne redemande pas sans fin une chanson que le serveur ne rend pas à temps."""
    return _transcribe_missed


def can_hear() -> bool:
    """Une transcription sera-t-elle demandée pour une chanson sans fiche de paroles ? Il faut un serveur de
    calcul déclaré, et que calcul.txt ne la coupe pas. Le serveur peut encore ne pas la proposer, ou refuser."""
    return bool(tuning().get("transcription", 1)) and remote_base() is not None


def hear_ready() -> bool:
    """Une transcription peut-elle être demandée tout de suite ? Pas coupée (calcul.txt), serveur déclaré, pas
    laissé de côté après un échec, libre, et qui transcrit : une question au serveur (sa santé), rien d'envoyé."""
    return can_hear() and time.monotonic() >= _transcribe_off_until and remote_offers("transcribe")


def remote_transcribe(wav: np.ndarray, language: str = "auto", stop=None) -> dict | None:
    """Ce que le serveur de calcul entend dans la voix seule (mono, WORD_SR) : {language, duration, model,
    segments: [{start, end, text, words: [{start, end, word, probability}]}]}, temps en secondes. None : pas de
    serveur déclaré, serveur qui n'annonce pas ce calcul (`transcribe` dans sa santé), occupé, en panne, ou
    réponse qui n'est pas une transcription. La chanson reste alors sans paroles : rien ne dépend du serveur.
    `stop` : fonction qui dit que la transcription doit laisser la place ; elle est alors annulée, None."""
    global _transcribe_off_until, _transcribe_missed
    base = remote_base()
    if base is None or len(wav) < WORD_SR or time.monotonic() < _transcribe_off_until:
        return None
    music, t0 = len(wav) / WORD_SR, time.monotonic()
    try:
        peak = float(np.abs(wav).max())
        if not peak > 0:
            return None
        lang = language if language in HEARD_LANGS else "auto"
        # la voix n'est encodée qu'une fois le serveur reconnu libre : hear_again repose la question chaque minute
        data, _ = _remote_job(base, lambda: _flac((wav * (0.9 / peak))[None], WORD_SR), music,
                              f"/karaoke/transcribe?language={lang}", "transcribe", stop)
        heard = json.loads(data)
        if not isinstance(heard, dict) or not isinstance(heard.get("segments"), list):
            raise ValueError("la réponse n'est pas une transcription")
    except _NotOffered:
        return None
    except ConnectionError as e:   # rien n'a été calculé : on redemandera à la chanson suivante
        log.info("pas de transcription, serveur de calcul : %s", e)
        return None
    except Exception as e:
        _transcribe_off_until = time.monotonic() + REMOTE_PAUSE
        _transcribe_missed += 1
        log.warning("pas de transcription, le serveur de calcul a échoué (laissé de côté %d min) : %s",
                    REMOTE_PAUSE // 60, str(e)[:300])
        return None
    log.info("voix transcrite par le serveur de calcul : %.0f s de chant en %.1f s%s", music, time.monotonic() - t0,
             _heard_declared(heard))
    return heard


def _heard_declared(heard: dict) -> str:
    """Pour le journal : ce que le serveur dit avoir déjà corrigé dans les temps qu'il rend — le retard ajouté à
    tous les mots (`word_shift`, en secondes : heard_lines n'ajoute alors pas le sien) et le recalage du début des
    mots qui suivent un silence (`onset`, le nom de sa règle ; rien ne change ici, le masque « quelqu'un chante »
    passe toujours derrière). Lu comme une donnée : un nombre de quelques secondes, un nom court sans espace."""
    said = []
    shift, onset = heard.get("word_shift"), heard.get("onset")
    if isinstance(shift, (int, float)) and not isinstance(shift, bool) and -5 < shift < 5:
        said.append(f"mots retardés de {shift:.2f} s")
    if isinstance(onset, str) and re.fullmatch(r"[A-Za-z0-9_.+-]{1,40}", onset):
        said.append(f"reprises recalées ({onset})")
    return " ; à la source : " + ", ".join(said) if said else ""


def _sung(active: np.ndarray, start: float, end: float) -> bool:
    """Quelqu'un chante-t-il entre ces deux instants (un quart du temps au moins, à 0,2 s près) ?"""
    lo, hi = max(0, int((start - 0.2) / HOP)), min(len(active), int((end + 0.2) / HOP) + 1)
    return hi > lo and float(active[lo:hi].mean()) >= 0.25


def _heard_split(words: list[tuple[str, float, float]]) -> list[list[tuple[str, float, float]]]:
    """Une phrase transcrite (mot, début, fin) coupée en lignes de longueurs voisines, d'à peu près HEARD_LINE
    caractères au plus (dix de plus s'il le faut pour couper après une virgule, ce qu'on préfère)."""
    size = sum(len(w[0]) + 1 for w in words) - 1
    parts = -(-size // HEARD_LINE)
    if parts <= 1 or len(words) < 2:
        return [words]
    cum, n = [], 0
    for tok, _, _ in words:
        n += len(tok) + 1
        cum.append(n - 1)          # longueur du texte jusqu'à ce mot compris
    rows, start, done = [], 0, 0   # done : caractères déjà rangés dans les lignes faites
    for k in range(1, parts):
        fits = [i for i in range(start, len(words) - 1) if cum[i] - done <= HEARD_LINE + 10]
        if not fits:
            if start >= len(words) - 1:
                break
            fits = [start]         # un mot plus long qu'une ligne : seul sur la sienne
        ideal = k * size / parts
        best = min(fits, key=lambda i: abs(cum[i] - ideal) - (12 if words[i][0][-1] in ",;:" else 0))
        rows.append(words[start: best + 1])
        start, done = best + 1, cum[best] + 1
    tail = words[start:]
    if sum(len(w[0]) + 1 for w in tail) - 1 > HEARD_LINE + 10:   # les coupes ont glissé vers le début : on recoupe
        return rows + _heard_split(tail)
    return rows + [tail] if tail else rows


def heard_lines(heard: dict, active: np.ndarray | None = None) -> list[dict]:
    """Les lignes à afficher tirées d'une transcription (remote_transcribe) : {t, end, text, w}, `w` étant le
    début de chaque mot. On passe à la ligne à la fin d'une phrase, à un silence de HEARD_GAP, et dans une
    phrase trop longue (_heard_split). Est écarté ce qui n'est pas du chant : un générique de sous-titres
    (_HEARD_JUNK), un segment dont le modèle doute fort, ou placé là où personne ne chante (`active`, le masque
    de vocal_activity). La réponse du serveur est lue comme une donnée : tout champ mal formé est ignoré."""
    rows: list[list[tuple[str, float, float]]] = []
    for seg in heard.get("segments") or []:
        if not isinstance(seg, dict) or _HEARD_JUNK.search(str(seg.get("text") or "")):
            continue
        words: list[tuple[str, float, float]] = []
        doubt: list[float] = []
        for w in seg.get("words") or []:
            try:
                tok, a, b = str(w["word"]).strip(), float(w["start"]), float(w["end"])
                doubt.append(float(w.get("probability", 1.0)))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            if not tok or not 0 <= a <= b < 36000:
                continue
            parts = tok.split()
            for k, part in enumerate(parts):   # un « mot » fait de plusieurs : les temps au prorata
                if any(ch.isalnum() for ch in part):
                    words.append((part[:60], a + (b - a) * k / len(parts), a + (b - a) * (k + 1) / len(parts)))
                elif words:                    # ponctuation seule : collée au mot d'avant
                    words[-1] = (words[-1][0] + part[:3], words[-1][1], words[-1][2])
        if not words or (doubt and float(np.mean(doubt)) < 0.3):
            continue
        if active is not None and not _sung(active, words[0][1], words[-1][2]):
            continue
        phrase: list[tuple[str, float, float]] = []
        for word in words:
            if phrase and (word[1] - phrase[-1][2] > HEARD_GAP or phrase[-1][0][-1] in ".!?…"):
                rows += _heard_split(phrase)
                phrase = []
            phrase.append(word)
        rows += _heard_split(phrase)
    rows.sort(key=lambda r: r[0][1])
    # l'avance connue de la transcription : corrigée ici, sauf si le serveur dit l'avoir déjà fait (`word_shift`)
    shift = heard.get("word_shift")
    early = 0.0 if isinstance(shift, (int, float)) and not isinstance(shift, bool) else HEARD_EARLY
    starts = [_heard_starts(row, active, early) for row in rows]
    lines = []
    for k, row in enumerate(rows):
        text = " ".join(w[0] for w in row).rstrip(" ,;:.")
        if not text:
            continue
        t, end = starts[k][0], row[-1][2] + early
        if k + 1 < len(rows):
            end = min(end, starts[k + 1][0])
        if lines and t < lines[-1]["t"] + 0.05:   # deux lignes au même instant : le modèle bégaie, on garde la première
            continue
        lines.append({"t": round(t, 2), "end": round(max(end, t + 0.2), 2), "text": text[:1].upper() + text[1:],
                      "w": [round(x, 2) for x in starts[k]]})
    return lines


def _heard_starts(row: list[tuple[str, float, float]], active: np.ndarray | None, early: float = 0.0) -> list[float]:
    """Le début de chaque mot d'une ligne transcrite, corrigé de ce que la transcription a de systématique : un
    mot qui suit un silence est daté dans ce silence (il est ramené au premier instant où quelqu'un chante, ou
    juste avant le mot suivant si personne ne chante d'ici là), et tous sont datés un peu tôt (`early` : ce
    qu'il reste à leur ajouter, HEARD_EARLY si le serveur ne l'a pas déjà fait)."""
    out = []
    for k, (_, a, b) in enumerate(row):
        t, limit = a, (row[k + 1][1] if k + 1 < len(row) else b) - 0.05
        if active is not None:
            h = int(a / HOP)
            while h < len(active) and h * HOP <= limit and not active[h]:
                h += 1
            # personne ne chante de tout le mot : il est chanté juste avant le suivant
            t = max(a, h * HOP if h < len(active) and h * HOP <= limit else limit - HOP / 2)
        out.append(t + early)
    return [float(x) for x in np.maximum.accumulate(out)]


def hear_lyrics(info: dict, voice: np.ndarray, active: np.ndarray | None, out_lyrics: Path,
                on_step=lambda s: None) -> dict | None:
    """Faute de fiche de paroles : celles que le serveur de calcul entend dans la voix isolée (`voice`, mono
    WORD_SR), écrites dans `out_lyrics` et rendues. None quand la transcription n'a pas pu se faire —
    coupée (calcul.txt), pas de serveur, serveur qui ne transcrit pas ou qui est pris — : rien n'est écrit,
    la chanson reste sans paroles comme avant, et hear_again pourra la redemander. Quand le serveur a
    écouté mais qu'il n'y a pas de quoi faire des paroles (morceau instrumental…), le fichier dit
    `found` faux et `heard` faux : on n'y reviendra pas.
    Dans des paroles transcrites : `heard` vrai (les écrans l'annoncent), `language` (celle que le modèle a
    reconnue), `partial` quand les lignes couvrent moins de HEARD_PARTIAL du temps chanté."""
    if not can_hear():
        return None
    on_step("paroles à l'oreille")
    named = " ".join(str(info.get(k) or "") for k in ("title", "artist", "track"))
    heard = remote_transcribe(voice, "ru" if CYR.search(named) else "auto")   # un titre en cyrillique : du russe
    if heard is None:
        return None
    lines = heard_lines(heard, active)
    words = sum(len(ln["w"]) for ln in lines)
    if len(lines) < 4 or words < 12:
        log.info("transcription écartée : %d ligne(s), %d mot(s), trop peu pour des paroles", len(lines), words)
        lyrics = {"found": False, "lines": [], "offset": 0.0, "heard": False}
        _write_json(out_lyrics, lyrics)
        return lyrics
    lyrics = _heard_sheet(heard, lines, active)
    _write_json(out_lyrics, lyrics)   # d'un coup : karaoke.hearer l'écrit pendant que l'appli lit le cache
    cover = lyrics["confidence"]
    log.info("paroles transcrites à l'oreille : %d lignes, %d mots, langue %s%s", len(lines), words,
             lyrics["language"] or "inconnue",
             "" if cover is None else f", {cover * 100:.0f} % du chant couvert" + (" : PARTIELLES" if cover < HEARD_PARTIAL else ""))
    return lyrics


def _heard_sheet(heard: dict, lines: list[dict], active: np.ndarray | None) -> dict:
    """Le fichier de paroles fait de lignes transcrites (heard_lines) : la part du chant qu'elles couvrent
    (`confidence`, et `partial` au-dessous de HEARD_PARTIAL), la phonétique des lignes en cyrillique."""
    cover = None
    if active is not None and active.any():
        shown = np.zeros(len(active), bool)
        for ln in lines:
            shown[max(0, int((ln["t"] - 0.3) / HOP)): int((ln["end"] + 0.3) / HOP) + 1] = True
        cover = float((active & shown).sum() / active.sum())
    for ln in lines:
        tr = transliterate(ln["text"])
        if tr:
            ln["tr"] = tr
    rev = hashlib.md5(",".join(f"{ln['t']:.2f}" for ln in lines).encode()).hexdigest()[:8]
    lyrics = {"found": True, "heard": True, "language": str(heard.get("language") or "")[:8] or None, "artist": None,
              "track": None, "lrclib": None, "length": None, "offset": 0.0, "confidence": cover, "accord": None,
              "anchors": None, "sure": True, "rev": rev, "lines": lines}
    if cover is not None and cover < HEARD_PARTIAL:
        lyrics["partial"] = True
    return lyrics


def hear_again(info: dict, original: Path, kara: Path, lyrics_path: Path) -> dict | None:
    """Paroles à l'oreille remises à plus tard, pour une chanson déjà traitée et restée sans paroles : sa
    transcription n'a pas pu se faire à la préparation (serveur de calcul pris ou éteint), ou la chanson a été
    traitée avant que le serveur sache transcrire. Rend les paroles telles qu'elles sont désormais dans le
    fichier quand la question est réglée : elles viennent d'être transcrites, le serveur a écouté sans rien
    en tirer (`heard` faux), ou il n'y avait rien à demander (paroles déjà là, serveur déjà entendu, recherche
    de fiche en échec). None quand il faudra redemander : transcription coupée, serveur pris, éteint ou qui
    ne transcrit pas, fichier de paroles illisible, son du clip en cours de mise à niveau.
    Qui appelle chaque minute pose d'abord la question à hear_ready : ici la voix est lue avant le serveur."""
    try:
        lyrics = json.loads(lyrics_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(lyrics, dict):
        return None
    if lyrics.get("found") or lyrics.get("error") or "heard" in lyrics:
        return lyrics
    if not can_hear():
        return None
    keep, act = lyrics_path.with_suffix(".voice.npy"), lyrics_path.with_suffix(".activity.npy")
    if keep.exists():
        voice = np.load(keep).astype(np.float32)
    else:
        # Voix non gardée (chanson d'une soirée passée) : le clip moins sa version karaoké, ce que l'alignement
        # mot à mot écoute aussi. Pas tant qu'une mise à niveau du son n'a mis en place qu'un des deux fichiers.
        try:
            marker = lyrics_path.with_name(lyrics_path.name[:-len(".lyrics.json")] + ".niveau.json")
            if json.loads(marker.read_text(encoding="utf-8")).get("pending"):
                return None
        except (OSError, ValueError, AttributeError):
            pass
        voice = vocals_16k(original, kara)
    heard = hear_lyrics(info, voice, np.load(act) if act.exists() else None, lyrics_path)
    if heard is not None and not heard.get("found"):
        keep.unlink(missing_ok=True)   # écouté, rien à en tirer : plus rien à aligner non plus
    return heard


# ---------- contrôle à l'oreille : la fiche de paroles est-elle celle de la version jouée ? ----------
# Une fiche de LRCLIB porte le texte et les temps d'UN enregistrement ; le clip peut en être un autre : version
# longue ou courte, montage, reprise. Le calage sur la voix rattrape les temps (fit_lyrics, rescue_choice), mais
# il ne sait pas ce qui se chante là où la fiche ne dit rien, ni si une ligne qu'il ne suit pas est mal placée
# ou seulement difficile à entendre. La transcription du serveur de calcul (remote_transcribe) dit, elle, quels
# mots sont chantés et quand, sans connaître la fiche : un second témoin, indépendant du modèle d'alignement.
# ear_check compare les deux ; ear_verify en tire les conséquences pour une chanson prête (ear_settle) :
#   - la fiche n'est pas le texte chanté (presque rien de ce qui est entendu ne s'y retrouve, et le modèle
#     d'alignement ne la suit pas non plus) : les paroles transcrites la remplacent, la fiche est gardée à côté ;
#   - un passage est entendu ailleurs qu'à l'instant où il s'affiche (un pont plus court ou plus long que dans
#     la version de la fiche) : il est déplacé d'un bloc — le plus souvent toute la suite de la fiche — et les
#     lignes que le clip ne chante pas sont retirées (_ear_moves), à condition que le modèle d'alignement n'y
#     perde pas de lignes, à celles qu'il suit par hasard près ; les lignes emmenées sans avoir été entendues
#     se posent sur les reprises de la voix quand quatre s'accordent (_ear_pin) ;
#   - à un endroit, la fiche n'est plus suivie et l'on chante autre chose (fin d'une autre version, couplets
#     dans un autre ordre) : les lignes entendues y prennent la place de celles de la fiche (`h` sur ces lignes) ;
#   - un passage chanté n'est pas dans la fiche (couplet d'une version longue, pont parlé) : les lignes
#     entendues sont ajoutées entre celles de la fiche (`h` de même) ;
#   - sinon la fiche est confirmée, et un calage qui se disait douteux ne l'est plus ; s'il reste un passage
#     que rien ne suit alors qu'on y chante, il devient douteux.
# Rien n'est ajouté ni remplacé sur la foi de l'oreille seule : une transcription invente parfois des mots sur
# un solo de guitare ou un générique. Chaque ligne entendue qu'on affiche doit être suivie aussi par le modèle
# d'alignement (EAR_BACKED) ; sans lui, rien n'est ajouté. Un déplacement, lui, repose sur le texte de la fiche
# retrouvé dans l'ordre à un même écart (neuf mots au moins) : il est accepté tant que le modèle d'alignement
# n'y perd pas plus de lignes qu'il n'en suit par hasard (EAR_HELD ; il peut ne pas trancher : un final en
# chœur, il ne le suit ni avant ni après). Quand les deux témoins se contredisent — l'oreille entend des lignes
# à plus de EAR_FAR de là où le modèle d'alignement les suit —, rien n'est touché et le calage est annoncé
# douteux (`far`). En deçà de EAR_FAR l'oreille ne dit rien : le calage ordinaire y est plus fin qu'elle.
# Mesuré le 2026-12-22 sur les 44 chansons du cache qui ont une fiche, avec les temps que le serveur rend ce
# jour-là (`word_shift`, `onset`) : 40 fiches laissées telles quelles, dont 5 que le calage donnait à tort pour
# douteuses ; 2 recalées d'un bloc (37 lignes de 14,7 s et 4 lignes que le clip ne chante pas retirées ; 39
# lignes de 81,9 s et 20 retirées) ; 2 complétées (20 et 3 lignes chantées hors fiche) ; 10 passages « entendus »
# que le modèle d'alignement ne suit pas, écartés. 1 224 fiches d'une AUTRE chanson essayées sur ces voix :
# 1 220 écartées sur le texte (EAR_OTHER), 3 annoncées douteuses, 1 dont toutes les lignes sont remplacées par
# ce qui s'entend. Défauts fabriqués sur les fiches confirmées — à partir d'un couplet, la suite affichée 8 s
# trop tard et six lignes ôtées : décalage rattrapé dans 32 chansons sur 34 (les deux autres : rien n'est
# signalé), écart estimé juste à 0,3 s près pour les 33 où il y en a un, lignes ôtées retrouvées dans 31 ; la
# suite affichée 8 s trop tôt : 15 sur 18, écart juste à 0,3 s près pour 14 sur 15. Avec les temps bruts d'un
# serveur plus ancien : 22 écarts sur 33 à 0,3 s près, 31 à 0,6 s.
# Le verdict est gardé dans le fichier de paroles (`ear`) : on n'y revient pas. « verification = 0 » dans
# calcul.txt : aucune fiche n'est contrôlée.
EAR_BAND = 1.5     # s : un mot de la fiche est entendu « à sa place » si le même mot l'est à moins de cela de son instant
EAR_MIN = 30       # mots entendus au-dessous desquels l'oreille ne juge pas une fiche (voix à peine isolée, chœurs)
EAR_OTHER = 0.15   # part des mots entendus que la fiche doit expliquer par suites de trois mots : au-dessous, et si le
#                    modèle d'alignement ne suit pas la fiche non plus, ce ne sont pas les paroles de ce clip
#                    (mesuré : 49 à 97 % pour la bonne fiche, 6 % au plus pour celle d'une autre chanson)
EAR_NEAR = 30.0    # s : une ligne entendue ailleurs est d'abord cherchée à moins de cela de l'instant où elle s'affiche
EAR_FAR = 3.0      # s : un passage n'est déplacé que si l'oreille l'entend à plus de cela de l'instant où il s'affiche.
#                    En dessous elle ne sait pas dire : elle date le début d'une ligne 0,3 s trop tôt en médiane, et
#                    une fois sur vingt plus de 1,2 s trop tôt. Mesuré le 2026-12-22 sur 1 002 lignes dont le début
#                    est connu (le modèle d'alignement les suit) : là où l'oreille et le calage ligne à ligne
#                    diffèrent de plus d'une seconde, c'est le calage qui a raison trois fois sur quatre. Une mesure
#                    de musique en plus ou en moins fait 2 à 3 s : c'est à partir de là qu'un clip est « une autre
#                    version ».
EAR_SHIFT = 3      # lignes d'un même couplet qui doivent s'accorder (à 1 s près) sur un écart pour qu'il soit déplacé
EAR_HELD = 0.2     # part des lignes qu'un passage déplacé emmène ou fait retirer sans que l'oreille les ait entendues
#                    que le modèle d'alignement peut suivre là où elles sont : au-delà (et au-delà d'une seule
#                    ligne), elles y sont bel et bien chantées. Il « suit » par hasard 12 % en médiane des lignes
#                    d'un texte qui n'est pas chanté là (une fois sur dix plus de 36 %). La même part des lignes
#                    d'un passage est ce que le modèle d'alignement peut perdre à son déplacement sans le faire
#                    refuser (ear_settle) : ce qu'il suivait là par hasard.
EAR_PIN = 4        # reprises de la voix qui doivent s'accorder (à 0,3 s près, et la moitié de celles qui tombent
#                    près de ces lignes) pour poser les lignes qu'un passage déplacé a emmenées sans que l'oreille
#                    les entende. Elle situe un passage à quelques dixièmes près, et ces lignes-là n'ont qu'elle ;
#                    une reprise de la voix après une seconde de silence, elle, est un début de ligne : à 0,15 s
#                    près pour 92 % des 293 reprises voisines d'une ligne dont le début est connu (28 chansons,
#                    2026-12-22). « Puisque tu pars » : dix lignes de tête avancées ainsi de 0,5 s ; six tombent
#                    alors à moins de 0,2 s d'une reprise (trois avant ; cinq s'affichaient 0,5 à 0,65 s après
#                    la leur), trois se retrouvent 0,3 à 0,4 s avant la leur — une ligne en avance gêne moins
#                    qu'une ligne en retard.
EAR_EXTRA = 5     # mots d'un passage chanté hors fiche à partir desquels ses lignes sont ajoutées aux paroles
EAR_BACKED = 0.5   # part des lignes entendues d'un passage que le modèle d'alignement doit suivre pour qu'il soit ajouté
#                    (mesuré sur 12 chansons : il suit 81 % en médiane des lignes entendues sur leur propre chanson,
#                    17 % de celles d'une AUTRE chanson posées aux mêmes instants, jamais plus de 49 %)
EAR_SWAPPED = 0.3  # la même part quand le passage prend la place de lignes de la fiche que le modèle ne suivait pas :
#                    il faut alors aussi qu'il en suive nettement plus (le double, et deux lignes de plus)
EAR_LOST = 6       # lignes de suite que ni l'oreille ni le modèle d'alignement ne suivent : la fiche est perdue là
EAR_ASTRAY = 0.15  # part des lignes affichées que ces passages doivent faire pour que le calage soit annoncé douteux :
#                    six lignes perdues sur quatre-vingt-dix (un passage de rap que personne ne suit) ne valent pas
#                    un « paroles peut-être décalées » à l'écran pour toute la chanson
EAR_SAME = 0.2     # part des mots entendus dans un tel passage qui se retrouvent dans ses lignes : au-dessous, on y
#                    chante autre chose que la fiche (mesuré : 14 % pour une fin de chanson d'une autre version,
#                    43 % pour un couplet très rapide que l'oreille suit mal, 88 % pour un final décalé de 14 s)


def can_check() -> bool:
    """Le contrôle à l'oreille des fiches de paroles sera-t-il demandé ? Il lui faut la transcription (can_hear),
    et que calcul.txt ne le coupe pas (« verification = 0 »)."""
    return bool(tuning().get("verification", 1)) and can_hear()


def _ear_words(text: str) -> list[str]:
    """Les mots d'un texte tels qu'on les compare : en minuscules, sans accents ni ponctuation (« J'ai » : j, ai)."""
    plain = unicodedata.normalize("NFKD", text.lower())
    return re.findall(r"[^\W_]+", "".join(ch for ch in plain if not unicodedata.combining(ch)))


def _ear_stream(lines: list[dict]) -> list[tuple[str, float, int]]:
    """(mot, instant, numéro de ligne) pour chaque mot de ces lignes : l'instant du mot quand il est connu (`w`),
    sinon au prorata des lettres entre le début et la fin de la ligne."""
    out = []
    for i, ln in enumerate(lines):
        toks = ln["text"].split()
        w = ln.get("w") if isinstance(ln.get("w"), list) and len(ln["w"]) == len(toks) else None
        size = np.cumsum([0] + [len(tok) + 1 for tok in toks])
        for k, tok in enumerate(toks):
            t = float(w[k]) if w else ln["t"] + (ln["end"] - ln["t"]) * float(size[k]) / max(1.0, float(size[-1]))
            out += [(x, t, i) for x in _ear_words(tok)]
    return out


def _ear_chain(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Parmi des paires (mot de la fiche, mot entendu), la plus longue suite qui avance dans les deux à la fois :
    le plus de mots mis en regard sans jamais revenir en arrière (tri par patience)."""
    pairs = sorted(set(pairs), key=lambda p: (p[0], -p[1]))   # à mot de fiche égal, un seul mot entendu possible
    tails: list[int] = []   # le plus petit mot entendu qui termine une suite de chaque longueur…
    at: list[int] = []      # …et la paire qui le porte
    prev = [-1] * len(pairs)
    for n, (_, j) in enumerate(pairs):
        k = bisect.bisect_left(tails, j)
        if k == len(tails):
            tails.append(j)
            at.append(n)
        else:
            tails[k], at[k] = j, n
        prev[n] = at[k - 1] if k else -1
    out, n = [], at[-1] if at else -1
    while n >= 0:
        out.append(pairs[n])
        n = prev[n]
    return out[::-1]


def _ear_centre(gaps: list[float], d: float, reach: float = 0.75) -> float:
    """Le centre du paquet d'écarts qui entoure `d` : la médiane de ceux qui sont à moins de `reach` de lui,
    reprise trois fois. Sans cela un écart choisi parmi plusieurs candidats à égalité penche du côté du premier."""
    for _ in range(3):
        close = [g for g in gaps if abs(g - d) <= reach]
        if len(close) < 3:
            break
        d = float(np.median(close))
    return d


def _ear_vote(sheet: list[tuple[str, float, int]], said: list[tuple[str, float, int]], si: list[int],
              sj: list[int]) -> tuple[float, int, int, int] | None:
    """Ces mots entendus (`sj`, des rangs dans `said`) sont-ils un passage de la fiche (`si`, des rangs dans
    `sheet`) chanté à un autre instant que celui où il s'affiche ? Chaque suite de deux mots commune vote pour
    un écart ; les candidats sont lus sur le premier mot des lignes, et celui qui explique de près le plus de
    mots entendus l'emporte. Rend (l'écart, les mots entendus qu'il explique à EAR_BAND près, ceux qu'un écart
    quelconque explique, la première ligne de la fiche concernée) ; None si rien ne vote.
    Contrairement à une mise en regard des deux textes, un vote ne se laisse pas égarer par un refrain que la
    fiche répète, ni par des lignes qui portent chaque phrase deux fois (la voix, puis le chœur)."""
    pos: dict[str, list[int]] = {}
    for j in sj:
        pos.setdefault(said[j][0], []).append(j)
    pairs = {(i, j) for i in si for j in pos.get(sheet[i][0], ())}
    votes = sorted((said[j][1] - sheet[i][1], i, j) for i, j in pairs if (i + 1, j + 1) in pairs or (i - 1, j - 1) in pairs)
    if not votes:
        return None
    # Les écarts candidats : ceux sur lesquels trois premiers mots de ligne s'accordent à 1 s près. Le début
    # d'une ligne est le seul instant que la fiche donne vraiment ; celui des autres mots n'est qu'une règle de
    # trois, et dans une ligne qui porte sa phrase deux fois la seconde moitié vote une demi-ligne à côté.
    heads = sorted(g for g, i, _ in votes if i == 0 or sheet[i - 1][2] != sheet[i][2])
    cands, lo = [], 0
    for hi, g in enumerate(heads):
        while g - heads[lo] > 1.0:
            lo += 1
        if hi - lo + 1 >= 3:
            cands.append(float(np.median(heads[lo: hi + 1])))
    if not cands:   # trop peu de débuts de ligne entendus : la fenêtre de 2 × EAR_BAND qui explique le plus de mots
        best, lo, inside = (0, 0, 0), 0, {}
        for hi, (g, _, j) in enumerate(votes):
            inside[j] = inside.get(j, 0) + 1
            while g - votes[lo][0] > 2 * EAR_BAND:
                j0 = votes[lo][2]
                inside[j0] -= 1
                if not inside[j0]:
                    del inside[j0]
                lo += 1
            if len(inside) > best[0]:
                best = (len(inside), lo, hi)
        cands = [float(np.median([g for g, _, _ in votes[best[1]: best[2] + 1]]))]
    # Le bon candidat est celui qui explique le plus de mots entendus DE PRÈS (0,6 s). À EAR_BAND près, le plus
    # « expliquant » serait celui qui se place à mi-chemin du paquet et de ses égarés ; et les débuts de ligne
    # seuls se laissent prendre par des lignes qui commencent pareil (l'une vote alors pour l'instant de sa
    # voisine, à une ligne de là) : tous les mots d'une ligne, eux, ne s'accordent que sur le vrai écart.
    def tight(x: float) -> int:
        return len({j for g, _, j in votes if abs(g - x) <= 0.6})

    d = max(cands, key=lambda x: (tight(x), sum(1 for g in heads if abs(g - x) <= 0.5)))
    d = _ear_centre(heads, d, 0.5)
    near = [(i, j) for g, i, j in votes if abs(g - d) <= EAR_BAND]
    if not near:
        return None
    return d, len({j for _, j in near}), len({j for _, _, j in votes}), min(sheet[i][2] for i, _ in near)


def ear_check(lines: list[dict], rows: list[dict], active: np.ndarray | None = None) -> dict:
    """Ce que l'oreille dit d'une fiche de paroles. `lines` : les lignes telles qu'elles s'affichent ; `rows` :
    celles que donne la transcription du même clip (heard_lines) ; `active` : le masque « quelqu'un chante ».
      said, words  nombre de mots entendus, nombre de mots de la fiche ;
      solid        mots entendus pris dans une suite de trois mots qui existe dans la fiche, où que ce soit :
                   est-ce ce texte-là qui est chanté ? (trois, pour ne pas compter les petits mots que deux
                   textes quelconques ont en commun ; sans regarder l'ordre ni les temps) ;
      placed       pour chaque ligne, vrai si la moitié de ses mots au moins sont entendus à leur place, à
                   EAR_BAND près ;
      gaps         {ligne: écart en s} pour les lignes entendues AILLEURS : trois mots au moins et les six
                   dixièmes de la ligne, retrouvés groupés entre les lignes confirmées qui l'entourent ;
      heads        le même écart, lu sur le premier mot de la ligne quand c'est lui qu'on entend : c'est le
                   seul instant de la ligne que quelqu'un a tapé, donc le seul écart précis ;
      early        l'avance de l'oreille sur cette chanson : l'écart médian entre l'instant où le premier mot
                   d'une ligne confirmée est entendu et celui où elle s'affiche (0 s'il y en a moins de cinq) ;
                   les écarts de gaps, heads et lost la contiennent ;
      extra        les passages chantés hors fiche : pour chacun, les numéros des lignes entendues (`rows`) que
                   la fiche n'explique pas, qui tombent entre deux de ses lignes et se suivent à moins de 8 s,
                   quand le passage fait EAR_EXTRA mots au moins ;
      left         mots entendus que la fiche n'explique pas, où qu'ils soient ;
      inside       pour chaque ligne, vrai si elle porte des mots et commence avant la fin du clip (une fiche
                   plus longue que le clip a des lignes qui ne s'afficheront jamais : elles ne comptent pas) ;
      voiced, mute lignes affichées et entendues nulle part : là où quelqu'un chante (chœurs, mots mal compris),
                   et là où personne ne chante (elles ne sont pas dans cette version) ;
      lost         les passages où la fiche n'est plus suivie : EAR_LOST lignes de suite au moins dont aucune
                   n'est entendue à sa place et que le modèle d'alignement ne suit pas non plus (une sur cinq au
                   plus porte ses temps de mots). Pour chacun : {a, z: première et dernière ligne ; rows: les
                   lignes entendues à cet endroit ; said: leurs mots ; words: ceux des lignes du passage ; match,
                   agree: mots entendus retrouvés dans le texte du passage par suites de deux, et leur part ;
                   gap: l'écart médian entre l'instant où ces mots sont entendus et celui où ils s'affichent ;
                   tight: la part d'entre eux à EAR_BAND de cet écart ; first: la première ligne dont des mots
                   sont retrouvés ; same: `agree` pour le texte des seules lignes du passage}. `same` bas : on
                   chante autre chose que ces lignes-là à cet endroit ; `agree` haut et `tight` haut : ce texte,
                   mais décalé de `gap`. Quand ce n'est pas le texte du passage et que rien n'est confirmé
                   ensuite, la suite de la fiche est essayée (_ear_vote) : un clip plus court que la version de
                   la fiche chante là les lignes d'après ; match, agree, gap, tight et first disent alors cela."""
    sheet, said = _ear_stream(lines), _ear_stream(rows)
    count = [0] * len(lines)
    for _, _, i in sheet:
        count[i] += 1
    stop = len(active) * HOP - 1 if active is not None else float("inf")
    inside = [count[i] > 0 and ln["t"] < stop for i, ln in enumerate(lines)]
    where: dict[str, list[int]] = {}
    for j, (w, _, _) in enumerate(said):
        where.setdefault(w, []).append(j)
    at = [t for _, t, _ in said]
    # 1. à sa place : le même mot, entendu à moins de EAR_BAND de l'instant où la fiche l'affiche
    near = _ear_chain([(i, j) for i, (w, t, _) in enumerate(sheet) for j in where.get(w, ()) if abs(at[j] - t) <= EAR_BAND])
    got = [0] * len(lines)
    for i, _ in near:
        got[sheet[i][2]] += 1
    placed = [count[i] > 0 and 2 * got[i] >= count[i] for i in range(len(lines))]
    # L'avance de l'oreille sur cette chanson : là où la fiche est confirmée, l'écart entre l'instant où le
    # premier mot d'une ligne est entendu et celui où la ligne s'affiche. La transcription date le chant un peu
    # tôt, plus ou moins selon la chanson (voix tenue, attaques douces) ; un passage entendu ailleurs l'est avec
    # la même avance, qu'il faut donc retrancher de son écart avant de le déplacer (_ear_moves).
    lead = [at[j] - sheet[i][1] for i, j in near if placed[sheet[i][2]] and (i == 0 or sheet[i - 1][2] != sheet[i][2])]
    early = _ear_centre(lead, float(np.median(lead))) if len(lead) >= 5 else 0.0
    # 2. ailleurs : les mots restants, cherchés entre les mots des lignes confirmées qui encadrent la ligne ;
    #    d'abord à moins de EAR_NEAR de l'instant affiché, puis n'importe où : quand un refrain revient plusieurs
    #    fois dans la fiche, ce qui s'entend revient à la ligne affichée le plus près
    taken_i, taken_j = {i for i, _ in near}, {j for _, j in near}
    fixed = [(i, j) for i, j in near if placed[sheet[i][2]]]
    fi, fj = [i for i, _ in fixed], [j for _, j in fixed]
    gaps: dict[int, float] = {}
    heads: dict[int, float] = {}   # le même écart, lu sur le premier mot de la ligne quand c'est lui qu'on entend
    owner = {j: sheet[i][2] for i, j in near}   # mot entendu → ligne de la fiche qui l'explique
    for reach in (EAR_NEAR, float("inf")):
        cand = []
        for i, (w, t, li) in enumerate(sheet):
            if i in taken_i or placed[li] or li in gaps:
                continue
            k = bisect.bisect_left(fi, i)
            lo, hi = (fj[k - 1] if k else -1), (fj[k] if k < len(fj) else len(said))
            cand += [(i, j) for j in where.get(w, ()) if lo < j < hi and j not in taken_j and abs(at[j] - t) <= reach]
        both = set(cand)   # deux mots de suite au moins : un petit mot isolé (« je », « la ») se retrouve n'importe où
        cand = [(i, j) for i, j in cand if (i + 1, j + 1) in both or (i - 1, j - 1) in both]
        far: dict[int, list[tuple[int, int]]] = {}
        for i, j in _ear_chain(cand):
            far.setdefault(sheet[i][2], []).append((i, j))
        for li, ps in far.items():
            ts = [at[j] for _, j in ps]
            if (len(ps) >= 3 and len(ps) + got[li] >= 0.6 * count[li]
                    and max(ts) - min(ts) <= 2 * (lines[li]["end"] - lines[li]["t"]) + 2):
                gap = float(np.median([at[j] - sheet[i][1] for i, j in ps]))
                taken_j.update(j for _, j in ps)
                owner.update((j, li) for _, j in ps)
                if abs(gap) > EAR_BAND:
                    gaps[li] = gap
                    i0, j0 = ps[0]
                    if i0 == 0 or sheet[i0 - 1][2] != li:
                        heads[li] = at[j0] - sheet[i0][1]
                else:
                    placed[li] = True   # retrouvée tout près : à sa place, à des mots près
    # 3. ce que la fiche n'explique pas : les lignes entendues dont presque rien ne s'y retrouve, entre ses lignes
    total, loose = [0] * len(rows), [0] * len(rows)
    for j, (_, _, r) in enumerate(said):
        total[r] += 1
        loose[r] += j not in taken_j
    starts = [ln["t"] for ln in lines]
    slots: dict[int, list[int]] = {}
    for r, row in enumerate(rows):
        if total[r] < 2 or loose[r] < 0.7 * total[r]:
            continue
        if any(min(row["end"], ln["end"]) - max(row["t"], ln["t"]) > 0.5 for ln in lines):
            continue   # elle recouvre une ligne de la fiche : des chœurs par-dessus, ou des mots mal compris
        slots.setdefault(bisect.bisect_left(starts, row["t"]), []).append(r)
    extra: list[list[int]] = []
    for _, rs in sorted(slots.items()):   # entre deux lignes de la fiche, un passage = des lignes entendues qui se
        group = [rs[0]]                   # suivent (deux mots ici, trois mots douze secondes plus loin n'en font pas un)
        for r in [*rs[1:], None]:
            if r is not None and rows[r]["t"] - rows[group[-1]]["end"] < 8.0:
                group.append(r)
                continue
            if sum(total[k] for k in group) >= EAR_EXTRA:
                extra.append(group)
            group = [r]
    mute = voiced = 0
    for i, ln in enumerate(lines):
        if placed[i] or i in gaps or not inside[i]:
            continue
        if active is not None and not _sung(active, ln["t"], ln["end"]):
            mute += 1
        else:
            voiced += 1
    # 4. les passages où la fiche n'est plus suivie, ni par l'oreille ni par le modèle d'alignement
    by_row: dict[int, list[int]] = {}
    for j, (_, _, r) in enumerate(said):
        by_row.setdefault(r, []).append(j)
    lost, i = [], 0
    while i < len(lines):
        if not inside[i] or placed[i]:
            i += 1
            continue
        a = i
        while i < len(lines) and not placed[i] and (inside[i] or not count[i]):
            i += 1
        z = i - 1
        mine = [k for k in range(a, z + 1) if inside[k]]
        if len(mine) < EAR_LOST or 5 * sum(1 for k in mine if "p" in lines[k]) > len(mine):
            continue
        # ce qui s'entend à cet endroit : de la fin de la dernière ligne confirmée au début de la suivante
        t0 = min(lines[a]["t"] - 0.5, lines[a - 1]["end"]) if a else 0.0
        t1 = lines[z + 1]["t"] if z + 1 < len(lines) and inside[z + 1] else float("inf")
        there = [r for r, row in enumerate(rows) if t0 <= (row["t"] + row["end"]) / 2 < t1 and total[r]
                 and 2 * sum(1 for j in by_row[r] if not a <= owner.get(j, a) <= z) < total[r]]
        sj = [j for r in there for j in by_row[r]]
        si = [k for k, (_, _, li) in enumerate(sheet) if a <= li <= z]
        local = difflib.SequenceMatcher(None, [sheet[k][0] for k in si], [said[j][0] for j in sj], autojunk=False)
        # le texte du passage est-il chanté là, à d'autres instants ? les mots retrouvés par suites de deux, et
        # l'écart entre l'instant où ils sont entendus et celui où la fiche les affiche
        hit = [(si[b.a + k], sj[b.b + k]) for b in local.get_matching_blocks() if b.size >= 2 for k in range(b.size)]
        off = [at[j] - sheet[i][1] for i, j in hit]
        # Cet écart se lit le mieux sur le premier mot des lignes : son instant est celui de la ligne, que
        # quelqu'un a tapé ; celui des mots suivants n'est qu'une règle de trois sur la durée de la ligne.
        head = [at[j] - sheet[i][1] for i, j in hit if i == 0 or sheet[i - 1][2] != sheet[i][2]]
        gap = float(np.median(head if len(head) >= 3 else off)) if off else 0.0
        same = len(off) / len(sj) if sj else 0.0
        found = {"a": a, "z": z, "rows": there, "said": len(sj), "words": len(si), "match": len(off),
                 "agree": same, "same": same, "gap": gap, "first": min((sheet[i][2] for i, _ in hit), default=a),
                 "tight": sum(1 for x in off if abs(x - gap) <= EAR_BAND) / len(off) if off else 0.0}
        if same < 0.5 and sj and not any(inside[k] and placed[k] for k in range(z + 1, len(lines))):
            # Ce n'est pas le texte de ces lignes-là — mais peut-être celui des suivantes, que le clip chante
            # plus tôt (il lui manque un couplet, un pont) et que la fiche n'affiche qu'après, jusqu'au-delà de
            # la fin du clip. Les suites de deux mots votent pour un écart (_ear_vote).
            mine = [r for r, row in enumerate(rows) if t0 <= (row["t"] + row["end"]) / 2 and total[r]
                    and 2 * sum(1 for j in by_row[r] if owner.get(j, a) < a) < total[r]]
            vj = [j for r in mine for j in by_row[r]]
            vote = _ear_vote(sheet, said, [k for k, (_, _, li) in enumerate(sheet) if li >= a], vj)
            if vote is not None and vote[1] >= 0.5 * len(vj) and vote[1] > len(off):
                found.update(gap=vote[0], match=vote[1], agree=vote[1] / len(vj), tight=vote[1] / vote[2], first=vote[3])
        lost.append(found)
    # est-ce ce texte-là qui est chanté ? les mots entendus pris dans une suite de trois mots qui existe dans la
    # fiche, où que ce soit : ni l'ordre des couplets, ni les refrains répétés, ni les temps n'y changent rien
    sw, hw = [w for w, _, _ in sheet], [w for w, _, _ in said]
    grams = {tuple(sw[k: k + 3]) for k in range(len(sw) - 2)}
    known = [False] * len(hw)
    for k in range(len(hw) - 2):
        if tuple(hw[k: k + 3]) in grams:
            known[k] = known[k + 1] = known[k + 2] = True
    return {"said": len(said), "words": len(sheet), "solid": sum(known), "early": early,
            "placed": placed, "count": count, "inside": inside, "gaps": gaps, "heads": heads, "extra": extra, "lost": lost,
            "left": sum(j not in taken_j for j in range(len(said))), "voiced": voiced, "mute": mute,
            "heard": [(w, t, owner.get(j)) for j, (w, t, _) in enumerate(said)]}


def _ear_moves(lines: list[dict], v: dict, active: np.ndarray | None = None) -> list[tuple[int, int, float, list[int]]]:
    """Les passages à déplacer d'après l'oreille (`v` : le verdict d'ear_check ; `active` : le masque « quelqu'un
    chante ») : (première ligne, dernière ligne, écart en s, lignes de la fiche à retirer), dans l'ordre, sans
    recouvrement. Trois cas, essayés dans cet ordre :
      - à partir d'un endroit, toute la suite de la fiche est décalée d'autant — le cas courant d'une autre
        version : un pont, un couplet, une reprise du refrain de plus ou de moins. Là où la fiche cesse d'être
        suivie, les mots entendus ensuite votent pour un écart (_ear_vote) ; il est retenu s'il en explique la
        moitié, et deux fois plus que les lignes de la suite restées « à leur place » ;
      - un passage où la fiche n'est plus suivie (`lost`) mais dont le texte est bien celui qu'on chante là (la
        moitié des mots entendus au moins), à un écart qui se tient (sept mots sur dix à EAR_BAND de l'écart
        médian, six mots au moins) : il est déplacé d'un bloc, à partir de sa première ligne entendue ;
      - ailleurs, des lignes entendues ailleurs qui s'accordent à 1 s près sur l'écart, de proche en proche
        (deux lignes contraires au plus entre deux d'entre elles) : EAR_SHIFT lignes au moins, en comptant les
        voisines qui seraient entendues à leur place une fois déplacées d'autant, et nettement plus nombreuses
        que celles qui disent autre chose à l'intérieur ; le passage s'étend encore aux voisines du même couplet
        que l'oreille n'a entendues nulle part, et à toute la fin de la fiche quand plus rien n'y est entendu.
    L'écart est lu sur le premier mot des lignes quand trois d'entre eux s'entendent, et l'avance de l'oreille
    sur cette chanson (`early`) en est retranchée. Rien n'est déplacé de moins de EAR_FAR : en dessous, l'oreille
    ne sait pas dire.
    Les lignes d'avant le bloc que l'oreille n'entend nulle part : elles le suivent si l'on chante là où elles
    arriveraient (`head`) ; sinon elles restent, et celles sur lesquelles le bloc vient se poser sont retirées —
    le clip est plus court que la version de la fiche, ces lignes-là n'y sont pas chantées. Un passage n'est
    jamais posé par-dessus la ligne confirmée qui le précède ni par-dessus une ligne entendue ailleurs ; et parmi
    les lignes qu'il emmène ou fait retirer sans les avoir entendues, le modèle d'alignement n'en suit qu'une, ou
    une sur cinq au plus (EAR_HELD) : au-delà, elles sont chantées là où elles sont, et le bloc se pose après
    elles s'il le peut."""
    placed, gaps, inside, heads = v["placed"], v["gaps"], v["inside"], v.get("heads") or {}
    early = v.get("early") or 0.0   # l'avance de l'oreille sur cette chanson : à retrancher de tout écart entendu
    last = len(lines) - 1
    out: list[tuple[int, int, float, list[int]]] = []
    taken: set[int] = set()

    def sung(k: int, d: float) -> bool:
        return active is None or _sung(active, lines[k]["t"] + d, lines[k]["end"] + d)

    def span(k: int) -> float:
        """Jusqu'où la ligne k est chantée, au plus tard : sa fin, sans dépasser la durée que parse_lrc donne à
        un texte de cette longueur. Devant un passage affiché trop tard, la fin d'une ligne s'étire jusqu'à lui."""
        return min(lines[k]["end"], lines[k]["t"] + 1.5 + 0.11 * len(lines[k]["text"]))

    def head(b: int, h: int, d: float, stay: int) -> tuple[int, list[int]] | None:
        """Où commence un bloc déplacé de d dont `h` est la première ligne entendue, et ce qu'il advient des lignes
        d'avant que l'oreille n'entend nulle part, jusqu'à `stay`, la dernière qu'elle retient à sa place (-1 :
        aucune). Celles que le bloc viendrait recouvrir — et, à partir de `b`, ses voisines de couplet — le suivent
        tant qu'on chante là où elles arriveraient ; les autres restent, ou sont retirées si le bloc se pose sur
        elles. Rend (première ligne du bloc, lignes à retirer) ; None si le bloc n'a pas sa place ici."""
        first = h
        if d > 0:      # plus tard : rien devant elles, il suffit qu'on y chante — une ligne que le modèle suit reste
            for k in range(h - 1, b - 1, -1):
                if "p" in lines[k] or not sung(k, d):
                    break
                first = k
            return first, []
        while True:
            floor = lines[stay]["t"] + 0.2 if stay >= 0 else float("-inf")
            if lines[h]["t"] + d < floor:
                return None
            # elles, on ne les a pas entendues : elles ne se posent pas par-dessus la ligne qui reste
            rest = max(floor, span(stay)) if stay >= 0 else float("-inf")
            # Chaque début possible du bloc retire les lignes restées en arrière qui n'auraient plus une seconde
            # avant lui. On prend celui qui dérange le moins de lignes que le modèle d'alignement suit, emmenées
            # ou retirées — et, à égalité, celui qui emmène le plus de lignes. Jamais une ligne entendue ailleurs.
            options: list[tuple[int, int, list[int]]] = []
            first, along = h, 0
            while True:
                start = lines[first]["t"] + d
                gone = [k for k in range(stay + 1, first) if lines[k]["t"] + 1.0 > start]
                if not any(k in gaps for k in gone):
                    options.append((along + sum(1 for k in gone if "p" in lines[k]), first, gone))
                k = first - 1
                if (k <= stay or lines[k]["t"] + d < rest or not sung(k, d)
                        or (k < b and lines[k]["t"] + 1.0 <= start)):   # ni recouverte ni du couplet : elle reste
                    break
                first = k
                along += "p" in lines[k]
            if not options:
                return None
            _, first, gone = min(options)
            # Les lignes entendues du bloc seront rejugées par le modèle d'alignement (ear_settle) ; celles-ci,
            # emmenées ou retirées sans avoir été entendues, non : s'il en suit trop là où elles sont (EAR_HELD,
            # et plus d'une : une seule, il la « suit » trop souvent par hasard), elles y sont bel et bien
            # chantées. La plus proche du bloc reste alors en place, et le bloc se pose après elle — s'il le peut.
            touched = [*gone, *range(first, h)]
            kept = [k for k in touched if "p" in lines[k]]
            if len(kept) <= max(1, EAR_HELD * len(touched)):
                return first, gone
            stay = max(kept)

    # 0. Le cas le plus courant d'une « autre version » : à partir d'un endroit, TOUTE la suite est décalée
    #    d'autant — il manque au clip un pont, un couplet, une reprise du refrain, ou il en a un de plus. On le
    #    cherche là où la fiche cesse d'être suivie : les mots entendus ensuite, que rien d'avant n'explique,
    #    votent pour un écart (_ear_vote) ; il est retenu s'il en explique la moitié, et deux fois plus que les
    #    lignes de la suite restées « à leur place » — dans un passage décalé il y en a toujours quelques-unes,
    #    par coïncidence : un refrain revient, et ses mots s'entendent aussi là où la fiche les affiche.
    sheet, said = _ear_stream(lines), v["heard"]
    starts, i = [], 0
    while i <= last:
        if placed[i]:
            i += 1
            continue
        g = i
        while i <= last and not placed[i]:
            i += 1
        if (any(k in gaps and abs(gaps[k]) >= EAR_FAR for k in range(g, i))
                or any(lo["a"] < i and lo["z"] >= g for lo in v["lost"])):
            starts.append(g)
    for a in starts:
        t0 = lines[a - 1]["t"] if a else float("-inf")
        sj = [j for j, (_, t, o) in enumerate(said) if t >= t0 and not (o is not None and o < a)]
        vote = _ear_vote(sheet, said, [k for k, (_, _, li) in enumerate(sheet) if li >= a], sj) if len(sj) >= EAR_MIN // 2 else None
        if vote is None:
            continue
        d, match, _, h = vote
        d -= early
        here = sum(1 for j in sj if said[j][2] is not None and placed[said[j][2]])
        if abs(d) < EAR_FAR or match < 0.5 * len(sj) or match < 2 * here:
            continue
        where = head(a, max(a, h), d, a - 1)
        if where is not None and last - where[0] + 1 >= EAR_SHIFT:
            out.append((where[0], last, d, where[1]))
            taken.update(range(where[0], last + 1))
            taken.update(where[1])
            break
    for lo in v["lost"]:
        d, a, z = lo["gap"] - early, lo["a"], lo["z"]
        if lo["agree"] < 0.5 or lo["tight"] < 0.7 or lo["match"] < 6 or abs(d) < EAR_FAR:
            continue
        if any(k in taken for k in range(a, z + 1)):
            continue
        if not any(inside[k] and placed[k] for k in range(z + 1, last + 1)):
            z = last   # rien de confirmé ensuite : la fin de la fiche suit (des lignes d'après la fin du clip)
        where = head(a, max(a, min(lo["first"], z)), d, a - 1)
        if where is None:
            continue
        first, gone = where
        while z >= first and z < last and lines[z]["t"] + d > lines[z + 1]["t"] - 0.2:
            z -= 1     # plus tard : jusqu'à la dernière qui ne passe pas derrière celle d'après
        if z - first + 1 >= EAR_SHIFT:
            out.append((first, z, d, gone))
            taken.update(range(first, z + 1))
            taken.update(gone)
    verse = {i: k for k, block in enumerate(split_blocks(lines)) for i in block}
    by_line: dict[int, list[tuple[str, float]]] = {}
    for w, t, i in _ear_stream(lines):
        by_line.setdefault(i, []).append((w, t))
    heard: dict[str, list[tuple[float, int | None]]] = {}
    for w, t, o in v["heard"]:
        heard.setdefault(w, []).append((t, o))

    def fits(k: int, d: float) -> bool:
        """La ligne k serait-elle entendue à sa place une fois déplacée de d ? La moitié de ses mots (deux au
        moins), parmi les mots entendus qu'aucune ligne restée à sa place n'explique déjà : un refrain qui revient
        toutes les |d| secondes ne compte pas."""
        ws = by_line.get(k, [])
        hit = sum(1 for w, t in ws
                  if any(abs(x - t - d) <= EAR_BAND and (o is None or not placed[o]) for x, o in heard.get(w, ())))
        return hit >= 2 and 2 * hit >= len(ws)

    def loose(k: int) -> bool:
        """L'oreille ne retient pas la ligne k à sa place : ni confirmée, ni entendue ailleurs, ni déjà déplacée."""
        return not placed[k] and k not in gaps and k not in taken

    def close(run: list[int]) -> None:
        if len(run) < 2:
            return
        d = float(np.median([gaps[k] for k in run]))
        a, z = run[0], run[-1]
        # Un bloc de la fiche est décalé : le passage s'étend aux lignes voisines qui vont avec lui — entendues
        # au même écart, ou qui le seraient une fois déplacées d'autant —, et celles d'entre deux suivent.
        backed = set(run)
        for step in (1, -1):
            k = (z if step > 0 else a) + step
            while 0 <= k <= last and k not in taken and not placed[k]:
                if (k in gaps and abs(gaps[k] - d) <= 1.0) or fits(k, d):
                    backed.add(k)
                    a, z = min(a, k), max(z, k)
                k += step
        # les lignes d'accord doivent l'emporter nettement sur celles qui disent autre chose à l'intérieur
        against = sum(1 for k in range(a, z + 1) if placed[k] or (k in gaps and k not in backed))
        if len(backed) < EAR_SHIFT or len(backed) <= 2 * against:
            return
        hs = [heads[k] for k in backed if k in heads]
        if len(hs) >= 3:
            d = float(np.median(hs))   # l'écart lu sur le premier mot des lignes (voir ear_check)
        d -= early
        if abs(d) < EAR_FAR:
            return
        b = a   # les voisines du même couplet que l'oreille n'a entendues nulle part : elles peuvent suivre (head)
        while b and loose(b - 1) and verse[b - 1] == verse[b]:
            b -= 1
        while z < last and loose(z + 1) and verse[z + 1] == verse[z]:
            z += 1
        if not any((inside[k] and placed[k]) or k in gaps or k in taken for k in range(z + 1, last + 1)):
            z = last   # ni ligne confirmée ni ligne entendue ailleurs ensuite : la fin de la fiche suit
        stay = b - 1   # la dernière ligne d'avant que l'oreille retient à sa place
        while stay >= 0 and loose(stay):
            stay -= 1
        where = head(b, a, d, stay)   # les lignes entre `stay` et `b` ne suivent que si le bloc les recouvre
        if where is None:
            return
        if z < last and lines[z]["t"] + d > lines[z + 1]["t"] - 0.2:
            return
        first, gone = where
        out.append((first, z, d, gone))
        taken.update(range(first, z + 1))
        taken.update(gone)

    # Les passages se forment de proche en proche : des lignes entendues ailleurs au même écart (à 1 s près).
    # Entre deux lignes décalées d'autant, ce qui est chanté l'est aussi : deux lignes contraires au plus —
    # confirmées par coïncidence (un refrain qui revient), ou entendues à un autre écart — n'arrêtent pas le
    # passage ; au-delà, c'en est un autre.
    pending = [i for i in sorted(gaps) if i not in taken]
    while pending:
        run = [pending[0]]
        for j in pending[1:]:
            d = float(np.median([gaps[k] for k in run]))
            between = range(run[-1] + 1, j)
            if any(k in taken for k in between) or sum(1 for k in between if placed[k] or (k in gaps and abs(gaps[k] - d) > 1.0)) > 2:
                break
            if abs(gaps[j] - d) <= 1.0:
                run.append(j)
        close(run)
        pending = [i for i in pending if i not in run and i not in taken]
    return sorted(out)


def _ear_pin(lines: list[dict], placed: list[bool], active: np.ndarray | None) -> tuple[list[dict], int] | None:
    """Dans les passages que l'oreille vient de faire déplacer (lignes marquées `blk`), les lignes qu'elle ne
    retrouve pas à leur nouvelle place (`placed`, le verdict d'ear_check sur les lignes déplacées) — emmenées
    avec le bloc sans avoir été entendues — n'ont pour position que l'écart du bloc, que l'oreille donne à
    quelques dixièmes près. Quand la voix reprend après un silence au début de ces lignes, ce sont ces reprises
    qui les posent, comme dans fit_lyrics : chaque suite de telles lignes est décalée de l'écart médian entre les
    reprises et le début de ligne le plus proche (à 0,7 s), si EAR_PIN reprises au moins s'accordent à 0,3 s, et
    la moitié d'entre elles. Les lignes entendues, elles, gardent l'écart de l'oreille : un bloc n'est pas
    toujours rigide (« Puisque tu pars » : neuf lignes de tête 0,5 s avant le reste). Une suite ne vient pas
    serrer ses voisines : la ligne d'avant garde une seconde d'affichage (ou sa durée), celle d'après 0,2 s.
    Rend (les lignes, le nombre de lignes ainsi posées), ou None s'il n'y a rien à faire."""
    restarts = voice_restarts(active, 1.0) if active is not None else np.zeros(0)
    if len(restarts) < EAR_PIN:
        return None
    out, done, k = [dict(ln) for ln in lines], 0, 0
    while k < len(lines):
        if "blk" not in lines[k] or placed[k]:
            k += 1
            continue
        i = k
        while k < len(lines) and lines[k].get("blk") == lines[i]["blk"] and not placed[k]:
            k += 1
        starts = np.array([ln["t"] for ln in lines[i:k]])
        near = np.array([starts[np.argmin(np.abs(starts - x))] - x for x in restarts])
        near = near[np.abs(near) <= 0.7]
        if len(near) < EAR_PIN:
            continue
        mid = float(np.median(near))
        same = int((np.abs(near - mid) <= 0.3).sum())
        if abs(mid) < HOP / 2 or same < EAR_PIN or 2 * same < len(near):   # (HOP / 2 : ce que le masque sait dire)
            continue
        before, after = (out[i - 1] if i else None), (lines[k] if k < len(lines) else None)
        if before is not None and starts[0] - mid < before["t"] + min(1.0, max(0.2, before["end"] - before["t"])):
            continue
        if starts[0] - mid < 0 or (after is not None and starts[-1] - mid > after["t"] - 0.2):
            continue
        for ln in out[i:k]:
            ln["t"], ln["end"] = round(ln["t"] - mid, 2), round(ln["end"] - mid, 2)
        done += k - i
    return (out, done) if done else None


def ear_verify(info: dict, original: Path, kara: Path, lyrics_path: Path, stop=None) -> dict | None:
    """Contrôle à l'oreille de la fiche de paroles d'une chanson prête : la transcription de sa voix par le
    serveur de calcul est comparée à la fiche, et le fichier de paroles est corrigé s'il le faut (ear_settle).
    Rend les paroles telles qu'elles sont désormais dans le fichier quand la question est réglée (`ear` y dit
    ce que l'oreille a trouvé), ou quand il n'y avait rien à contrôler : pas de fiche, paroles déjà
    transcrites, déjà contrôlées. None quand il faudra redemander : contrôle coupé, serveur pris, éteint, trop
    lent ou qui ne transcrit pas, fichier illisible, son du clip en cours de mise à niveau, ou `stop` qui a dit
    de laisser la place (une chanson de la soirée attend le retrait de sa voix)."""
    def read() -> dict | None:
        try:
            lyrics = json.loads(lyrics_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return lyrics if isinstance(lyrics, dict) else None

    def settled(lyrics: dict) -> bool:   # rien à contrôler, ou c'est déjà fait
        return not lyrics.get("found") or bool(lyrics.get("heard")) or "ear" in lyrics or not lyrics.get("lines")

    lyrics = read()
    if lyrics is None or settled(lyrics):
        return lyrics
    if not can_check():
        return None
    keep, act = lyrics_path.with_suffix(".voice.npy"), lyrics_path.with_suffix(".activity.npy")
    if keep.exists():
        voice = np.load(keep).astype(np.float32)
    else:
        try:   # comme hear_again : pas tant qu'une mise à niveau du son n'a mis en place qu'un des deux fichiers
            marker = lyrics_path.with_name(lyrics_path.name[:-len(".lyrics.json")] + ".niveau.json")
            if json.loads(marker.read_text(encoding="utf-8")).get("pending"):
                return None
        except (OSError, ValueError, AttributeError):
            pass
        voice = vocals_16k(original, kara)
    text = " ".join(ln["text"] for ln in lyrics["lines"])
    heard = remote_transcribe(voice, "ru" if _cyr_ratio(text) > 0.5 else "auto", stop)   # la fiche dit la langue
    del voice
    if heard is None:
        return None
    # La transcription a pris du temps : le fichier est relu, et tout se décide sur ce qu'il porte maintenant.
    lyrics = read()
    if lyrics is None or settled(lyrics):
        return lyrics
    emis_path = lyrics_path.with_suffix(".emis.npy")
    new, aside = ear_settle(lyrics, heard, np.load(act) if act.exists() else None,
                            np.load(emis_path).astype(np.float32) if emis_path.exists() else None,
                            lyrics_path.name[:-len(".lyrics.json")])
    if aside is not None:
        _write_json(lyrics_path.with_suffix(".fiche.json"), aside)   # la fiche écartée reste à côté
    _write_json(lyrics_path, new)
    return new


def ear_settle(lyrics: dict, heard: dict, active: np.ndarray | None, emis: np.ndarray | None,
               name: str = "") -> tuple[dict, dict | None]:
    """Ce que le contrôle à l'oreille fait des paroles d'une chanson. `lyrics` : son fichier de paroles (une
    fiche, modifiée sur place) ; `heard` : la transcription de sa voix ; `active` : le masque « quelqu'un
    chante » ; `emis` : ce que le modèle d'alignement a entendu, s'il est passé. Rend (les paroles à écrire, la
    fiche écartée à garder à côté ou None). Rien n'est écrit ici.
    `ear`, dans les paroles rendues, dit ce que l'oreille a trouvé : {said: mots entendus ; text: part de ces
    mots retrouvée dans la fiche ; placed: [lignes de la fiche entendues à leur place, lignes de la fiche qui
    s'affichent] ; moved: [lignes déplacées, plus petit écart, plus grand] ; dropped: lignes de la fiche qu'on
    ne chante pas là, retirées ; added: lignes entendues ajoutées ; lost: lignes d'un passage que rien ne suit,
    resté tel quel ; far: lignes entendues à plus de EAR_FAR de l'instant où elles s'affichent, et laissées en
    place (le modèle d'alignement les suit là, ou le passage n'avait pas où se poser) ; instead: la fiche
    écartée ; other: l'oreille ne retrouve pas la fiche, mais le modèle d'alignement la suit}.
    Le calage est annoncé douteux (`sure` faux) quand les lignes de `lost` et de `far` font EAR_ASTRAY des
    lignes affichées, ou que moins d'un quart d'entre elles sont entendues à leur place ; sûr quand la moitié
    le sont.
    Les paroles sans repères de temps (`loose`) sont contrôlées mais jamais déplacées ni complétées : leurs
    temps ne disent rien. Une fiche n'est jamais écartée sur la foi de l'oreille seule : il faut aussi que le
    modèle d'alignement ne la suive pas (moins de trois lignes sur dix).
    `base` (les temps dont l'alignement mot à mot repart) devient, dès le contrôle, ceux que l'oreille a
    jugés : ceux qui s'affichaient, puis ceux que le contrôle corrige."""
    lines = lyrics["lines"]
    # L'alignement mot à mot d'une fiche contrôlée ne refait ni l'alignement libre ni la pose d'un texte sans
    # temps (word_align) : il doit donc repartir des temps que l'oreille juge ici, ceux qui s'affichent. `base`,
    # lui, datait d'avant l'alignement libre. Mesuré le 2026-12-22 sur les 46 fiches affinées du cache, dont 20
    # que l'alignement libre avait déplacées : rejoué depuis l'ancien `base`, l'alignement ne redonnait les
    # mêmes lignes que pour 26 (5 lignes suivies au lieu de 34 pour « Puisque tu pars ») ; depuis les temps
    # affichés, pour 44, et une ligne sur 2 235 bouge de plus de 0,1 s.
    if isinstance(lyrics.get("base"), list) and len(lyrics["base"]) == len(lines):
        lyrics["base"] = [[ln["t"], ln["end"]] for ln in lines]
    # La fiche telle qu'elle était, gardée à côté si le contrôle y change des lignes ; sa marque `ear` fait
    # qu'elle n'est pas contrôlée de nouveau le jour où on la remet à la place du fichier de paroles.
    origin = {**json.loads(json.dumps(lyrics)), "ear": {"aside": True}}
    rows = heard_lines(heard, active)
    v = ear_check(lines, rows, active)
    said = v["said"]
    here, n = sum(1 for i, p in enumerate(v["placed"]) if p and v["inside"][i]), sum(v["inside"])
    ear: dict = {"said": said, "text": round(v["solid"] / said, 2) if said else None, "placed": [here, n]}
    lyrics["ear"] = ear
    if said < EAR_MIN:
        log.info("contrôle à l'oreille de %s : %d mot(s) entendu(s), trop peu pour juger la fiche", name, said)
        return lyrics, None
    words = lyrics.get("words")
    # le second témoin : la part des lignes que le modèle d'alignement suit (None : il n'est pas passé)
    followed = words[0] / max(1, words[1]) if isinstance(words, list) and len(words) == 2 else None
    if v["solid"] < EAR_OTHER * said:
        if followed is not None and followed < 0.3 and len(rows) >= 4:
            # Ce n'est pas le texte chanté : ni l'oreille ni le modèle d'alignement ne retrouvent la fiche dans la voix.
            new = _heard_sheet(heard, rows, active)
            new["ear"] = {**ear, "instead": {k: lyrics.get(k) for k in ("lrclib", "artist", "track")}}
            log.info("contrôle à l'oreille de %s : la fiche « %s — %s » n'est pas ce qui est chanté (%d mots entendus, "
                     "%.0f %% s'y retrouvent, %d ligne(s) sur %d suivies par le modèle) : remplacée par %d lignes "
                     "transcrites", name, lyrics.get("artist"), lyrics.get("track"), said, 100 * v["solid"] / said,
                     words[0], words[1], len(rows))
            return new, origin
        # Les deux témoins ne s'accordent pas : l'oreille ne retrouve pas la fiche, le modèle d'alignement la suit
        # (transcription ratée, sans doute : chant très rapide, voix trafiquée). La fiche reste telle quelle ; sans
        # modèle d'alignement pour en juger, elle est annoncée comme douteuse.
        ear["other"] = True
        if followed is None and not lyrics.get("loose"):
            lyrics["sure"] = False
        log.info("contrôle à l'oreille de %s : %d mots entendus, %.0f %% seulement retrouvés dans la fiche, %s : la fiche "
                 "reste telle quelle", name, said, 100 * v["solid"] / said,
                 "que le modèle d'alignement suit pourtant" if followed is not None else "et pas de modèle d'alignement pour en juger")
        return lyrics, None
    if lyrics.get("loose"):   # paroles à l'estime : leurs temps ne disent rien, le texte seul est confirmé
        log.info("contrôle à l'oreille de %s : %d mots entendus, %.0f %% retrouvés dans la fiche (paroles sans repères "
                 "de temps : rien d'autre n'est jugé)", name, said, 100 * v["solid"] / said)
        return lyrics, None
    # 1. les passages entendus ailleurs : déplacés un par un, si le modèle d'alignement n'y perd pas de lignes
    moves, refused, pinned = [], 0, 0

    def shown(some: list[dict]) -> list[dict]:
        return [ln for ln in some if not ln.get("gone")]

    for a, z, d, gone in _ear_moves(lines, v, active):
        moved = [dict(ln) for ln in lines]
        for k in gone:
            moved[k]["gone"] = 1   # le clip ne chante pas cette ligne-là : le bloc vient se poser à sa place
        for ln in moved[a: z + 1]:
            d1 = max(d, -ln["t"])
            ln["t"], ln["end"] = round(ln["t"] + d1, 2), round(ln["end"] + d1, 2)
            ln.pop("w", None)
            ln.pop("p", None)
            ln["blk"] = len(moves)   # (le temps du contrôle : _ear_pin)
        # la ligne d'avant garde une seconde d'affichage (ou sa durée) : le bloc ne vient pas la couper
        before = next((moved[k] for k in range(a - 1, -1, -1) if not moved[k].get("gone")), None)
        if before is not None:
            floor = round(before["t"] + min(1.0, max(0.2, before["end"] - before["t"])), 2)
            if moved[a]["t"] < floor and (a == z or floor < moved[a + 1]["t"] - 0.2):
                moved[a]["t"], moved[a]["end"] = floor, max(moved[a]["end"], round(floor + 0.2, 2))
        # Le second témoin : le modèle d'alignement ne doit pas y perdre — parmi les lignes qui restent (les lignes
        # retirées ont déjà été pesées par _ear_moves), il en suit autant qu'avant, à ce qu'il suit par hasard
        # près. D'un texte qui n'est pas chanté là il « suit » une ligne sur huit : un passage affiché au mauvais
        # endroit en a donc quelques-unes, qu'il perd quand on le déplace vers un final en chœur qu'il ne suit
        # pas. Sans cette marge (EAR_HELD, une ligne au moins), un tel recalage ne tenait qu'à la chance : les
        # deux du cache passaient à égalité, 21 lignes contre 21 et 34 contre 34.
        if emis is not None:
            was = _followed(emis, [ln for k, ln in enumerate(lines) if k not in gone and not ln.get("gone")])
            if was - _followed(emis, shown(moved)) > max(1, EAR_HELD * (z - a + 1)):
                refused += 1
                continue
        lines = moved
        moves.append((a, z, d))
    absent = sum(1 for ln in lines if ln.get("gone"))
    if absent:
        lines = shown(lines)
    if refused:
        log.info("contrôle à l'oreille de %s : %d passage(s) entendu(s) ailleurs, mais le modèle d'alignement y suit "
                 "moins de lignes : laissé(s) en place", name, refused)
    if moves:
        v = ear_check(lines, rows, active)   # la suite se juge sur les lignes déplacées
        fixed = _ear_pin(lines, v["placed"], active)   # celles que l'oreille n'y retrouve pas : sur les reprises de la voix
        if fixed is not None:
            lines, pinned = fixed
            v = ear_check(lines, rows, active)
        for ln in lines:
            ln.pop("blk", None)
    # 2. là où la fiche n'est plus suivie et où l'on chante autre chose : les lignes entendues prennent la place
    #    de celles de la fiche ; 3. les passages chantés entre deux lignes de la fiche s'y ajoutent
    #    Chaque passage est un essai : (lignes de la fiche retirées, lignes entendues mises à la place).
    swaps = [lo for lo in v["lost"] if lo["same"] < EAR_SAME and len(lo["rows"]) >= 3
             and lo["said"] >= max(2 * EAR_EXTRA, 0.5 * lo["words"])]
    swapped = {r for lo in swaps for r in lo["rows"]}
    tries = [(set(range(lo["a"], lo["z"] + 1)), lo["rows"]) for lo in swaps]
    tries += [(set(), rs) for rs in ([r for r in rs if r not in swapped] for rs in v["extra"]) if rs]

    def build(tries: list) -> list[dict]:
        out = [dict(ln) for i, ln in enumerate(lines) if not any(i in gone for gone, _ in tries)]
        for k, (_, rs) in enumerate(tries):
            for r in rs:
                row = rows[r]
                ln = {"t": row["t"], "end": row["end"], "text": row["text"], "w": list(row["w"]), "hw": list(row["w"]),
                      "h": 1, "try": k}
                tr = transliterate(ln["text"])
                if tr:
                    ln["tr"] = tr
                out.append(ln)
        out.sort(key=lambda ln: ln["t"])
        for ln, nxt in zip(out, out[1:]):
            if ln["end"] > nxt["t"]:
                ln["end"] = round(max(ln["t"] + 0.2, nxt["t"]), 2)
        return out

    def align(new: list[dict]) -> tuple[list, list] | None:
        """Refait l'alignement mot à mot de ces lignes sur ce que le modèle a entendu : (les temps de départ, [lignes
        affinées, lignes écoutées]). None sans modèle : les lignes gardent ce qu'elles ont."""
        if emis is None or "words" not in lyrics:
            return None
        base = [[ln["t"], ln["end"]] for ln in new]
        for ln in new:
            ln.pop("w", None)
            ln.pop("p", None)
        inside = [ln for ln in new if ln["t"] < len(emis) / WORD_RATE - 1]
        aligned = align_words(emis, inside) if inside else None
        return base, [apply_words(inside, aligned) if aligned else 0, len(inside)]

    undone = 0
    if tries and emis is None:
        tries = []   # pas de second témoin : rien n'est ajouté ni remplacé sur la foi de l'oreille seule
    new = fit = None
    if tries or moves:
        new = build(tries)
        fit = align(new)
        # Le second témoin : le modèle d'alignement, à qui l'on donne ces lignes entendues, doit les suivre lui
        # aussi (EAR_BACKED). Une transcription qui invente des mots sur un solo de guitare ne passe pas.
        kept = []
        for k, t in enumerate(tries):
            mine = [ln for ln in new if ln.get("try") == k]
            backed = sum(1 for ln in mine if "p" in ln)
            if t[0]:   # à la place de lignes de la fiche : il doit les suivre nettement mieux qu'il ne suivait celles-là
                before = sum(1 for i in t[0] if "p" in lines[i])
                good = backed >= EAR_SWAPPED * len(mine) and backed >= 2 * before + 2
            else:      # entre deux lignes de la fiche, où rien ne s'affichait : la moitié au moins, et deux lignes
                good = backed >= max(2, EAR_BACKED * len(mine))
            if good:
                kept.append(t)
            log.info("contrôle à l'oreille de %s : passage entendu de %.0f à %.0f s (%d lignes%s), le modèle d'alignement en "
                     "suit %d : %s", name, mine[0]["t"], mine[-1]["end"], len(mine),
                     f", à la place de {len(t[0])} lignes de la fiche dont il suivait {before}" if t[0] else "", backed,
                     "retenu" if good else "écarté")
        if len(kept) < len(tries):
            undone, tries = len(tries) - len(kept), kept
            new = fit = None
            if tries or moves:
                new = build(tries)
                fit = align(new)
    if undone:
        log.info("contrôle à l'oreille de %s : %d passage(s) entendu(s) que le modèle d'alignement ne suit pas : écarté(s)",
                 name, undone)
    drop, add = sum(len(gone) for gone, _ in tries), sum(len(rs) for _, rs in tries)
    if new is not None and (moves or tries):
        for ln in new:
            ln.pop("try", None)
        lines = lyrics["lines"] = new
        if fit is not None:
            lyrics["base"], lyrics["words"] = fit   # l'alignement mot à mot repartira de ces temps
        else:
            lyrics["base"] = [[ln["t"], ln["end"]] for ln in lines]
        _heard_words_back(lines)
        lyrics["rev"] = hashlib.md5(",".join(f"{ln['t']:.2f}" for ln in lines).encode()).hexdigest()[:8]
        v = ear_check(lines, rows, active)   # le verdict porte sur les paroles telles qu'elles s'affichent désormais
        if moves:
            ear["moved"] = [sum(z - a + 1 for a, z, _ in moves), round(min(d for _, _, d in moves), 1),
                            round(max(d for _, _, d in moves), 1)]
        if add:
            ear["added"] = add
        if drop or absent:
            ear["dropped"] = drop + absent
    # Le verdict sur le calage ne compte que les lignes de la fiche qui s'affichent : celles qu'on vient d'ajouter
    # sont à leur place, celles d'après la fin du clip ne se verront pas.
    own = [i for i, ln in enumerate(lines) if v["inside"][i] and not ln.get("h")]
    here, n = sum(1 for i in own if v["placed"][i]), len(own)
    off = {k for lo in v["lost"] if lo["said"] >= 0.5 * lo["words"] for k in range(lo["a"], lo["z"] + 1)}
    astray = len(off)
    far = {i for i in own if i in v["gaps"] and abs(v["gaps"][i]) >= EAR_FAR}   # entendues loin, restées en place
    doubt = len(off | far) >= max(1, EAR_ASTRAY * n) or here < 0.25 * n
    ear["placed"] = [here, n]
    if astray:
        ear["lost"] = astray       # un passage où l'on chante, où l'oreille entend, et où la fiche n'est pas suivie
    if far:
        ear["far"] = len(far)      # des lignes entendues à plus de EAR_FAR de là où elles s'affichent
    if doubt:
        lyrics["sure"] = False     # trop de lignes perdues, ou l'oreille entend ce texte mais pas à ces instants
    elif here >= 0.5 * n:
        lyrics["sure"] = True      # la moitié des lignes entendues à leur place : le calage tient
    log.info("contrôle à l'oreille de %s : %d mots entendus, %.0f %% retrouvés dans la fiche, %d ligne(s) sur %d à leur "
             "place%s%s%s%s%s%s%s%s", name, said, 100 * (ear["text"] or 0.0), here, n,
             f", {ear['moved'][0]} déplacée(s) de {ear['moved'][1]:+.1f} à {ear['moved'][2]:+.1f} s"
             + (f" (dont {pinned} posée(s) sur les reprises de la voix)" if pinned else "") if moves else "",
             f", {absent} ligne(s) de la fiche que ce clip ne chante pas, retirée(s)" if absent else "",
             f", {drop} ligne(s) de la fiche qu'on ne chante pas là, remplacée(s) par ce qui s'entend" if drop else "",
             f", {add} ligne(s) entendue(s) ajoutée(s)" if add else "",
             f", {v['mute']} ligne(s) de la fiche là où personne ne chante" if v["mute"] else "",
             f", {astray} lignes de suite que rien ne suit" if astray else "",
             f", {len(far)} ligne(s) entendue(s) à plus de {EAR_FAR:.0f} s de là où elles s'affichent, laissée(s) en place" if far else "",
             " : calage DOUTEUX" if doubt else "")
    return lyrics, origin if moves or drop or add else None


def _heard_words_back(lines: list[dict]) -> None:
    """Une ligne ajoutée à l'oreille (`h`) que le modèle d'alignement n'a pas suivie retrouve les temps de mots
    de sa transcription (`hw`) : un balayage juste à 0,3 s vaut mieux qu'un balayage régulier."""
    for ln in lines:
        hw = ln.get("hw")
        if "w" not in ln and isinstance(hw, list) and len(hw) == len(ln["text"].split()):
            ln["w"] = list(hw)


# ---------- alignement mot à mot : deuxième passe, après le calage ligne à ligne ----------
# Les temps de LRCLIB sont tapés à la main, ligne par ligne : calés au mieux sur la voix, ils gardent 0,3 à
# 0,6 s d'erreur d'une ligne à l'autre (mesuré le 2026-12-21 : dans les couplets de « La Tribu de Dana », les
# lignes arrivaient 0,35 s après la voix ; dans « Бременские музыканты », 0,2 à 0,5 s avant). Un modèle de
# reconnaissance (MMS_FA de Meta, 315 M de paramètres, chargé par torchaudio) écoute donc la voix isolée et
# dit, 50 fois par seconde, quelle lettre il entend ; connaissant les paroles, on en tire l'instant de chaque
# mot. Il suit très bien une voix seule, parlée ou chantée, en français comme en russe ; il ne suit ni un
# chœur ni un passage fredonné : chaque ligne reçoit une confiance, et celles où il n'est pas sûr gardent le
# temps du calage ligne à ligne. Il est lent (un quart à la moitié de la durée du morceau selon la charge du
# poste, 1,5 Go de mémoire et jusqu'à 3 Go en pointe) : karaoke.py le fait tourner une fois la chanson prête,
# sans faire attendre personne. Exception : quand le calage ligne à ligne est douteux, ou que la fiche est plus
# longue que le clip de plus de LENGTH_SLACK (`check` : elle vient d'une autre version), il passe avant, écoute
# tout le morceau et replace les paroles là où il les retrouve (rescue_shifts), si cela fait suivre plus de
# lignes (rescue_choice). Ce jugement-là est rendu pour toute chanson, que le calage se dise sûr ou non.
# Mesuré le 2026-12-21 sur 12 chansons : 298 lignes sur 442 suivies ; là où la voix reprend après un silence,
# 95 % des débuts de ligne suivis tombent à 0,15 s près.

WORD_MODEL = Path(__file__).resolve().parent.parent / "models" / "mms_fa.pt"
WORD_SR, WORD_STRIDE, WORD_WIN = 16000, 320, 400   # le modèle rend une tranche toutes les 320 mesures de son
WORD_RATE = WORD_SR // WORD_STRIDE                  # soit 50 tranches par seconde
WORD_LABELS = ("-", "a", "i", "e", "n", "o", "u", "t", "s", "r", "m", "k", "l", "d", "g", "h", "y", "b", "p", "w",
               "c", "v", "j", "z", "f", "'", "q", "x")   # colonnes des émissions ; la première est « rien »
WORD_INDEX = {c: i for i, c in enumerate(WORD_LABELS) if i}
WORD_SURE = 0.5      # confiance (probabilité moyenne des lettres de la ligne) à partir de laquelle on suit le modèle
WORD_FAIR = 0.3      # confiance à partir de laquelle on le suit encore, si le premier mot de la ligne est entendu
WORD_HEARD = 0.15    # confiance au-dessous de laquelle un mot n'est pas « entendu » : son temps vient de ses voisins
WORD_REACH = 1.0     # liberté laissée au début de chaque ligne autour de son temps du calage ligne à ligne (s)
EDGE_FRANK = 0.8     # attaque de la voix (voice_edges) qui vaut reprise franche : repères faibles de rescue_shifts
# Écriture des lettres cyrilliques attendue par le modèle (celle d'uroman, vérifiée sur ce qu'il entend dans
# « Ничего на свете лучше нету » : « nichego na svete luchshe netu », « druzyam », « strashny »).
WORD_CYR = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh", "з": "z", "и": "i",
            "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
            "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "",
            "э": "e", "ю": "yu", "я": "ya", "і": "i", "ї": "i", "є": "e", "ґ": "g"}


def word_model_ready() -> bool:
    """L'alignement mot à mot est-il possible sur ce poste ? Il lui faut torchaudio et le fichier du modèle
    (1,2 Go, https://dl.fbaipublicfiles.com/mms/torchaudio/ctc_alignment_mling_uroman/model.pt)."""
    import importlib.util
    return WORD_MODEL.exists() and importlib.util.find_spec("torchaudio") is not None


def vocals_16k(original: Path, kara: Path) -> np.ndarray:
    """Voix seule en mono 16 kHz, comme l'attend le modèle : le clip moins sa version karaoké (voir voice_diff),
    ramené au niveau d'origine. Deux secondes de décodage, sans repasser par Demucs."""
    def mono(path: Path) -> np.ndarray:
        cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(WORD_SR), "-f", "f32le", "-"]
        return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.float32)
    with _files_lock:  # voir voice_diff
        o, k = mono(original), mono(kara)
    n = min(len(o), len(k))
    return (o[:n] - k[:n]) / (1 - GUIDE_VOICE)


def word_emissions(wav: np.ndarray, threads: int, stop=None, span: tuple[float, float] | None = None) -> np.ndarray | None:
    """Ce que le modèle entend dans `wav` (voix seule, 16 kHz) : pour chaque tranche de 20 ms, la
    log-probabilité de chaque lettre de WORD_LABELS. La tranche g couvre le son de g / WORD_RATE secondes.

    `span` (début, fin en s) limite le calcul au passage qui porte des paroles ; ailleurs le résultat dit
    « rien », à coup sûr. `stop` est interrogé toutes les 30 s de son : s'il répond vrai (une chanson attend
    Demucs), le calcul s'arrête et rend None. Le modèle est chargé pour l'occasion puis rendu : 1,5 Go."""
    import gc

    import torch
    import torchaudio
    from torchaudio.pipelines._wav2vec2 import utils

    total = (len(wav) - WORD_WIN) // WORD_STRIDE + 1
    if total <= 0:
        return None
    bundle = torchaudio.pipelines.MMS_FA
    if tuple(bundle.get_labels(star=None)) != WORD_LABELS:
        raise RuntimeError("le modèle d'alignement n'a pas les lettres attendues")
    out = np.full((total, len(WORD_LABELS)), -30.0, np.float16)
    out[:, 0] = 0
    lo, hi = (0, total) if span is None else (max(0, int(span[0] * WORD_RATE)), min(total, int(span[1] * WORD_RATE) + 1))
    step, pad = 30 * WORD_RATE, 4 * WORD_RATE   # par morceaux de 30 s, avec 4 s de contexte de chaque côté
    with _model_lock:  # un seul calcul lourd à la fois : le même verrou que Demucs
        if stop is not None and stop():
            return None
        torch.set_num_threads(tuned_threads(threads))
        model = utils._get_model(bundle._model_type, bundle._params)
        # poids lus par projection du fichier en mémoire : pas de deuxième copie de 1,2 Go pendant le chargement
        state = torch.load(WORD_MODEL, map_location="cpu", weights_only=True, mmap=True)
        for key in ("aux.weight", "aux.bias"):  # comme torchaudio : sorties du dictionnaire d'origine qui ne servent pas
            state[key] = torch.stack([row for i, row in enumerate(state[key]) if i not in bundle._remove_aux_axis])
        model.load_state_dict(state)
        del state
        model.eval()
        try:
            with torch.inference_mode():
                for g0 in range(lo, hi, step):
                    if stop is not None and stop():
                        return None
                    g1 = min(hi, g0 + step)
                    a = max(0, (g0 - pad) * WORD_STRIDE)
                    b = min(len(wav), (g1 - 1 + pad) * WORD_STRIDE + WORD_WIN)
                    x = torch.from_numpy(wav[a:b].copy())[None]
                    if bundle._normalize_waveform:
                        x = torch.nn.functional.layer_norm(x, x.shape)
                    em = torch.log_softmax(model(x)[0][0], dim=-1)
                    skip = g0 - a // WORD_STRIDE
                    out[g0:g1] = em[skip: skip + g1 - g0].numpy()
        finally:
            del model
            gc.collect()
    return out


_align_off_until = 0.0   # après un échec du serveur de calcul sur un alignement, on ne lui en redemande pas avant


def remote_emissions(wav: np.ndarray, span: tuple[float, float] | None = None) -> np.ndarray | None:
    """Comme word_emissions, calculé par le serveur de calcul de la maison (sa carte graphique écoute un
    morceau en quelques secondes, contre la moitié de sa durée sur ce poste) ; None : pas de serveur déclaré,
    serveur qui n'annonce pas ce calcul (`align` dans sa santé), occupé, en panne, ou réponse qui ne convient
    pas. L'appelant calcule alors sur ce poste : rien ne dépend du serveur.

    La voix part en FLAC mono 16 kHz 16 bits, ramenée à une crête de 0,9 (le modèle ramène de toute façon
    chaque morceau à un niveau fixe). Le serveur écoute tout le morceau et rend un tableau .npy de forme
    (tranches, lettres) : mêmes tranches, mêmes lettres dans le même ordre, mêmes log-probabilités que
    word_emissions. Tout est vérifié à l'arrivée ; `span` est appliqué ici, comme le fait le calcul local."""
    global _align_off_until
    base = remote_base()
    total = (len(wav) - WORD_WIN) // WORD_STRIDE + 1
    if base is None or total <= 0 or time.monotonic() < _align_off_until:
        return None
    music, t0 = len(wav) / WORD_SR, time.monotonic()
    try:
        peak = float(np.abs(wav).max())
        if not peak > 0:
            return None
        flac = _flac((wav * (0.9 / peak))[None], WORD_SR)
        data, result = _remote_job(base, flac, music, "/karaoke/align", "align")
        import io
        emis = np.load(io.BytesIO(data), allow_pickle=False)   # un tableau, jamais d'objet Python à reconstruire
        if emis.shape != (total, len(WORD_LABELS)) or emis.dtype.kind != "f":
            raise ValueError(f"tableau {emis.dtype} de forme {emis.shape}, attendu {(total, len(WORD_LABELS))}")
        emis = emis.astype(np.float32)
        if not np.isfinite(emis).all() or emis.max() > 0.01:
            raise ValueError("le tableau rendu n'est pas fait de log-probabilités")
        mass = np.exp(emis[:: max(1, total // 500)].astype(np.float64)).sum(1)   # un sondage de 500 tranches
        if np.abs(mass - 1).max() > 0.05:
            raise ValueError("les probabilités d'une tranche ne font pas 1")
    except _NotOffered:
        return None
    except ConnectionError as e:   # rien n'a été calculé : on redemandera à la chanson suivante
        log.info("alignement sur ce poste, serveur de calcul : %s", e)
        return None
    except Exception as e:
        _align_off_until = time.monotonic() + REMOTE_PAUSE
        log.warning("alignement sur ce poste, le serveur de calcul a échoué (laissé de côté %d min) : %s",
                    REMOTE_PAUSE // 60, str(e)[:300])
        return None
    out = np.minimum(emis, 0).astype(np.float16)
    if span is not None:   # hors du passage qui porte des paroles : « rien », à coup sûr, comme word_emissions
        lo, hi = max(0, int(span[0] * WORD_RATE)), min(total, int(span[1] * WORD_RATE) + 1)
        keep = out[lo:hi].copy()
        out[:] = -30.0
        out[:, 0] = 0
        out[lo:hi] = keep
    took = time.monotonic() - t0
    try:
        server = float(result.get("compute_s") or result.get("seconds") or 0.0)
    except (TypeError, ValueError):
        server = 0.0
    note = (f"alignement ailleurs {took:.0f} s pour {music:.0f} s de musique ({took / max(music, 1.0):.2f} s par seconde) "
            f"calcul={server:.0f}s envoi={len(flac) / 1e6:.1f}Mo retour={len(data) / 1e6:.1f}Mo")
    log.info(note)
    try:
        with TIMES_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {note}\n")
    except OSError:
        pass
    return out


def romanize(word: str) -> str:
    """Le mot dans l'alphabet du modèle (a-z et apostrophe), sans accents ; chaîne vide si rien ne s'y écrit
    (chiffres, ponctuation seule)."""
    w = word.lower().replace("’", "'").replace("ʼ", "'").replace("`", "'").replace("œ", "oe").replace("æ", "ae")
    w = "".join(WORD_CYR.get(c, c) for c in w)
    w = "".join(c for c in unicodedata.normalize("NFD", w) if not unicodedata.combining(c))
    return "".join(c for c in w if c in WORD_INDEX).strip("'")


def align_words(emis: np.ndarray, lines: list[dict], reach: float = WORD_REACH) -> list[dict] | None:
    """Alignement forcé des paroles sur les émissions du modèle : pour chaque ligne, `w` (début de chaque mot
    en s, None pour un mot sans lettre), `wp` (confiance de chaque mot), `last` (instant de sa dernière lettre),
    `p` (confiance de la ligne : probabilité moyenne que le modèle donne à ses lettres, là où elles sont
    posées) et `x` (part de ce que le modèle entend nettement sous la ligne, `peaks` tranches, que la ligne
    explique : sert à place_text, quand aucune fenêtre ne retient les lignes). None si c'est infaisable.

    C'est le chemin le plus probable (Viterbi) qui épelle toutes les lignes à la suite, lettres séparées ou
    non par des « rien ». Le calage ligne à ligne sert de garde-fou : la première lettre d'une ligne commence
    à moins de `reach` s de son temps actuel. Sans cela un écho des chœurs passe pour le début de la ligne
    suivante (« Un matin… (un matin) / Un matin tout tranquille » : -1,8 s), un refrain répété glisse d'une
    répétition, et une ligne que le modèle n'entend pas entraîne ses voisines."""
    T = len(emis)
    words, tok, tok_line, heads = [], [], [], []
    for i, ln in enumerate(lines):
        row = []
        for w in ln["text"].split():
            r = romanize(w)
            if r and not any(x < y for x, y in row):
                heads.append(len(tok))
            row.append((len(tok), len(tok) + len(r)))
            tok += [WORD_INDEX[c] for c in r]
            tok_line += [i] * len(r)
        words.append(row)
    S = len(tok)
    if not S or T < 2:
        return None
    tok, tok_line = np.array(tok), np.array(tok_line)
    start = np.array([int(ln["t"] * WORD_RATE) for ln in lines])
    span = int(reach * WORD_RATE)
    # Tranches permises aux lettres d'une ligne : pas avant son temps - reach, et pas après le moment où la
    # ligne suivante doit avoir commencé. `enter` : dernier moment pour entamer la lettre (premières lettres).
    lo_line = np.maximum.accumulate(np.clip(start - span, 0, T - 1))
    hi_line = np.maximum.accumulate(np.clip(np.append(start[1:] + span, T - 1), 0, T - 1))
    in_line = np.maximum.accumulate(np.clip(start + span, 0, T - 1))
    # États du chemin : rien, lettre 1, rien, lettre 2, …, lettre S, rien.
    K = 2 * S + 1
    label = np.zeros(K, np.int64)
    label[1::2] = tok
    lo, hi = np.zeros(K, np.int64), np.full(K, T - 1, np.int64)
    lo[1::2], hi[1::2] = lo_line[tok_line], hi_line[tok_line]
    lo[2::2] = lo[1::2]            # le « rien » qui suit une lettre peut commencer avec elle…
    hi[2:-1:2] = hi[3::2]          # …et durer jusqu'à la fin de la fenêtre de la lettre suivante
    hi[0] = hi[1]
    enter = hi.copy()
    enter[2 * np.array(heads) + 1] = in_line[tok_line[heads]]
    skip = np.zeros(K, bool)
    skip[3::2] = tok[1:] != tok[:-1]   # entre deux lettres différentes, le « rien » peut être sauté
    kmin = np.searchsorted(hi, np.arange(T), side="left")
    kmax = np.searchsorted(lo, np.arange(T), side="right") - 1
    NEG = np.float32(-1e30)
    alpha = np.full(K, NEG, np.float32)
    back = np.zeros((T, K), np.int8)   # d'où vient le meilleur chemin : même état (0), précédent (1), celui d'avant (2)
    alpha[0] = emis[0, 0]
    if lo[1] == 0:
        alpha[1] = emis[0, label[1]]
    for t in range(1, T):
        a, b = int(kmin[t]), int(kmax[t]) + 1
        new = np.full(K, NEG, np.float32)
        if a < b:
            c0 = alpha[a:b]
            c1 = np.concatenate([[NEG], alpha[:b - 1]])[a:b] if a == 0 else alpha[a - 1:b - 1]
            c2 = np.concatenate([[NEG, NEG], alpha[:b - 2]])[a:b] if a < 2 else alpha[a - 2:b - 2]
            late = t > enter[a:b]
            c1 = np.where(late, NEG, c1)
            c2 = np.where(skip[a:b] & ~late, c2, NEG)
            best = np.maximum(np.maximum(c0, c1), c2)
            back[t, a:b] = np.where(best == c0, 0, np.where(best == c1, 1, 2))
            new[a:b] = best + emis[t, label[a:b]]
        alpha = new
    k = K - 1 if alpha[K - 1] >= alpha[K - 2] else K - 2
    if alpha[k] < -1e29:
        # lignes trop serrées pour tenir dans leurs fenêtres (temps entassés) : on desserre, puis on renonce
        return align_words(emis, lines, reach * 2) if reach < 4 * WORD_REACH else None
    path = np.zeros(T, np.int64)
    for t in range(T - 1, -1, -1):
        path[t] = k
        k -= int(back[t, k])
    on = np.flatnonzero(path % 2 == 1)     # tranches posées sur une lettre
    s_of = path[on] // 2
    first, last, prob = np.full(S, -1), np.full(S, -1), np.zeros(S, np.float32)
    first[s_of[::-1]] = on[::-1]           # à rebours : il reste la première tranche de chaque lettre
    last[s_of] = on
    np.maximum.at(prob, s_of, np.exp(emis[on, tok[s_of]]))
    # `x` : part de ce que le modèle entend nettement (une lettre à plus d'une chance sur deux) sous la ligne
    # que le chemin explique. `p` dit si le texte se retrouve dans le son, `x` si le son se retrouve dans le texte.
    heard = emis.argmax(axis=1)
    peak = (heard != 0) & (emis[np.arange(T), heard] >= np.log(0.5))
    agree = peak & (label[path] == heard)
    cpeak, cagree = np.concatenate([[0], np.cumsum(peak)]), np.concatenate([[0], np.cumsum(agree)])
    out = []
    for row in words:
        a, b = row[0][0] if row else 0, row[-1][1] if row else 0
        f, l = (int(first[a]), int(last[b - 1]) + 1) if b > a else (0, 0)
        out.append({"w": [round(first[x] / WORD_RATE, 2) if y > x else None for x, y in row],
                    "wp": [float(prob[x:y].mean()) if y > x else None for x, y in row],
                    "last": round(last[b - 1] / WORD_RATE, 2) if b > a else None,
                    "p": float(prob[a:b].mean()) if b > a else 0.0,
                    "x": float((cagree[l] - cagree[f]) / max(cpeak[l] - cpeak[f], 1)), "peaks": int(cpeak[l] - cpeak[f])})
    return out


def rescue_shifts(emis: np.ndarray, lines: list[dict], edges: np.ndarray | None = None) -> list[float] | None:
    """Pour une chanson au calage douteux (clip remonté, fiche d'une autre version) : le décalage à donner à
    chaque ligne, d'après un alignement LIBRE des paroles sur tout le morceau. None si le modèle ne les
    retrouve pas. `edges` : les attaques de la voix (voice_edges), si on les a.

    Sans fenêtre, le modèle place les lignes où il les entend : « Puisque tu pars », fiche de la version
    longue, se retrouve 77 s plus tôt (33 lignes sur 37 reconnues) ; « Группа крови », 2e couplet, 10 s plus
    tôt. Mais il se trompe aussi sans garde-fou (écho des chœurs, refrain répété) : on ne garde comme repères
    que les lignes sûres dont deux voisines sûres racontent la même chose, et les autres lignes suivent le
    repère le plus proche. La passe à fenêtre étroite se fait ensuite autour de ces nouveaux temps.

    Repères faibles. Un refrain à plusieurs voix, le modèle ne le reconnaît pas : ses lignes suivaient donc le
    dernier repère du couplet, et gardaient le retard propre à la fiche (« Группа крови », clip de Rutube :
    refrains affichés 1 à 2 s après la voix, le 2026-12-21). Or même sans reconnaître les mots, l'alignement
    libre pose le début d'une ligne là où la voix reprend. Une ligne mal reconnue devient donc un repère quand
    il la pose sur une attaque franche de la voix (EDGE_FRANK, à 0,15 s près) ET à 1,5 s au plus du décalage
    d'un des deux repères sûrs qui l'encadrent : elle affine un repère sûr, elle n'en invente pas. Mesuré le
    même jour en rejouant les 17 chansons du cache : 11 sortent à l'identique, les 6 déjà rattrapées bougent
    (de 0,05 s sur une ligne à 1,3 s sur 19), aucune décision de rescue_choice ne change, aucune ligne suivie
    en plus ou en moins ; et les deux clips de « Группа крови » (même enregistrement à 0,03 s près, deux
    fiches au découpage différent) se rejoignent : écart médian entre leurs 26 lignes de même texte 0,01 s au
    lieu de 0,55 s, 15 à 0,3 s près au lieu de 12. Limite : la fin de chaque refrain, sans attaque franche
    reconnue, suit encore le dernier repère et reste jusqu'à 1 s en retard. Deux pistes écartées, pour mémoire :
    recaler ensemble les lignes sans repère sur les attaques de la voix (éprouvé sur 326 suites de lignes au
    début connu : décalage retrouvé 6 fois sur 10 seulement, et 1 fois sur 10 il empire, surtout sur les
    chansons rapides) ; se fier aux lignes que la passe étroite suit ensuite pour juger les repères faibles
    (elle n'en suit presque aucune : même modèle, même voix)."""
    free = align_words(emis, lines, 1e6)
    if free is None:
        return None
    pts, weak = [], []
    for i, (ln, al) in enumerate(zip(lines, free)):
        heard = [(w, p) for w, p in zip(al["w"], al["wp"]) if w is not None]
        if not heard:
            continue
        d = heard[0][0] - ln["t"]
        if al["p"] >= WORD_SURE or (al["p"] >= WORD_FAIR and heard[0][1] >= WORD_FAIR):
            pts.append((i, d))
        elif edges is not None and _edge_near(edges, heard[0][0]) >= EDGE_FRANK:
            weak.append((i, d))
    keep = [(i, d) for j, (i, d) in enumerate(pts)
            if sum(abs(d - pts[k][1]) <= 1.5 for k in range(max(0, j - 2), min(len(pts), j + 3)) if k != j) >= 2]
    if len(keep) < 3:
        return None
    sure = [i for i, _ in keep]
    for i, d in weak:
        k = sum(j < i for j in sure)   # keep[k - 1] et keep[k] : les repères sûrs qui encadrent la ligne
        if any(abs(d - keep[j][1]) <= 1.5 for j in (k - 1, k) if 0 <= j < len(sure)):
            keep.append((i, d))        # ajouté en queue : les repères sûrs gardent leur rang pendant la boucle
    keep.sort()
    starts = [ln["t"] for ln in lines]
    out, k = [], 0
    for i, t in enumerate(starts):
        while k + 1 < len(keep) and keep[k + 1][0] <= i:
            k += 1
        (ia, da), (ib, db) = keep[k], keep[min(k + 1, len(keep) - 1)]
        if i <= ia or ib <= ia:
            d = da                      # avant le premier repère, sur un repère, ou après le dernier
        elif abs(da - db) <= 1.5:       # entre deux repères d'accord : le décalage glisse de l'un à l'autre
            d = da + (db - da) * (t - starts[ia]) / max(starts[ib] - starts[ia], 1e-3)
        else:                           # une coupe entre les deux : elle est dans la plus longue pause
            cut = max(range(ia + 1, ib + 1), key=lambda j: starts[j] - starts[j - 1])
            d = da if i < cut else db
        out.append(d)
    moved = np.maximum.accumulate(np.array(starts) + np.array(out))   # les lignes restent dans l'ordre
    return [round(float(m - t), 2) for m, t in zip(moved, starts)]


def _followed(emis: np.ndarray, lines: list[dict]) -> int:
    """Nombre de lignes que la passe à fenêtre étroite suivrait si les lignes avaient ces temps (rien n'est modifié)."""
    inside = [dict(ln) for ln in lines if ln["t"] < len(emis) / WORD_RATE - 1]
    aligned = align_words(emis, inside) if inside else None
    return apply_words(inside, aligned) if aligned else 0


def rescue_choice(emis: np.ndarray, lines: list[dict], trusted: bool = True,
                  edges: np.ndarray | None = None) -> list[float] | None:
    """Faut-il déplacer les lignes là où l'alignement libre les retrouve ? Rend les décalages de rescue_shifts
    si oui, None s'il vaut mieux les laisser où elles sont. `trusted` : le calage ligne à ligne se dit sûr ;
    `edges` : les attaques de la voix, pour les repères faibles de rescue_shifts.

    Le verdict du calage ligne à ligne (`sure`) ne suffit pas à en décider. « Группа крови », clip de 233 s,
    fiche d'une version de 287 s : 4 reprises de la voix sur 5 tombaient sur un début de ligne, le calage se
    disait sûr, et le 2e couplet s'affichait 12 s trop tard. Les lignes d'une chanson se suivent à intervalles
    réguliers : décalées d'un nombre entier de lignes, elles retombent sur les reprises de la voix.
    C'est donc le modèle qui départage, pour toute chanson : la passe à fenêtre étroite est essayée sur les
    temps en place, puis sur les temps déplacés, et les temps déplacés ne l'emportent que s'ils font suivre
    nettement plus de lignes (2 de plus au moins, et 10 % des lignes). Quand moins de trois lignes (ou de 10 %)
    seraient déplacées de plus de WORD_REACH, la question ne se pose pas : la fenêtre étroite y suffit.
    Un calage qui se disait déjà douteux n'a pas ce bénéfice du doute : les temps déplacés l'emportent dès
    qu'ils ne font pas suivre moins de lignes.
    Mesuré le 2026-12-21 sur les 13 chansons dont les émissions sont gardées : pour les 10 au calage juste,
    l'alignement libre ne propose aucun déplacement de plus de 1 s (−0,8 à +0,6 s) et rien ne change ; pour
    les 3 au calage faux, il fait suivre 13 lignes au lieu de 9 (sur 24), 32 au lieu de 4 (sur 41), 34 au
    lieu de 5 (sur 37 dans le clip, 58 une fois replacées). Et sur « Группа крови » de Rutube, en service le
    même jour : 11 lignes suivies au lieu de 7 (sur 29), 2e couplet avancé de 11 à 12 s, à 0,01 s en médiane
    des temps de l'autre clip du même enregistrement."""
    shifts = rescue_shifts(emis, lines, edges)
    if shifts is None or (trusted and sum(abs(d) > WORD_REACH for d in shifts) < max(3, 0.1 * len(lines))):
        return None
    moved = [{**ln, "t": ln["t"] + max(d, -ln["t"]), "end": ln["end"] + max(d, -ln["t"])} for ln, d in zip(lines, shifts)]
    here, there = _followed(emis, lines), _followed(emis, moved)
    inside = sum(ln["t"] < len(emis) / WORD_RATE - 1 for ln in lines)
    log.info("alignement libre : %d ligne(s) suivies une fois déplacées (de %+.1f à %+.1f s), %d en place",
             there, min(shifts), max(shifts), here)
    return shifts if there >= here + (max(2, 0.1 * inside) if trusted else 0) else None


TEXT_MIN = 0.25    # part des lignes que le modèle doit reconnaître pour qu'un texte sans temps soit dit « calé »
TEXT_OWN = 0.5     # part de ce que le modèle entend sous une ligne que cette ligne doit expliquer (`x` de align_words)
TEXT_RUSH = 15.0   # lettres par seconde au-delà desquelles une ligne non reconnue est « tassée » : placée au hasard


def place_text(emis: np.ndarray, lines: list[dict], active: np.ndarray | None = None) -> int | None:
    """Pose sur la voix des paroles dont on n'a que le texte (pas de fiche synchronisée) : alignement LIBRE du
    texte sur tout le morceau. Écrit `t` et `end` de chaque ligne et renvoie le nombre de lignes reconnues ;
    None, lignes intactes, si le modèle en reconnaît moins de TEXT_MIN (chanson à chœurs, texte d'une autre
    chanson) : mieux vaut alors la feuille à l'estime qu'un calage faux.

    Mesuré le 2026-12-21 sur 10 chansons du cache dont on oubliait les temps : 245 lignes sur 360 reconnues
    (même règle que apply_words), dont 99 % à 0,3 s de leur temps connu. Les 115 autres (chœurs, passages
    fredonnés) n'ont pas de bonne place : le temps brut du modèle est le moins mauvais (43 % à 1 s ; les
    répartir au prorata du texte, sur la durée ou sur le temps chanté, fait pire : 20 à 30 %). Seule
    exception, les lignes « tassées » par le chemin (plus de TEXT_RUSH lettres par seconde : jamais à leur
    place, 0 sur 18 au-delà de 25) : celles-là se partagent le temps chanté jusqu'à la ligne suivante.

    Garde-fou contre un texte qui n'est pas celui de la chanson : sans fenêtre, la règle de apply_words se
    laisse tromper, car n'importe quel texte retrouve ses lettres, dans l'ordre, quelque part dans trois
    minutes de chant (texte d'une autre chanson sur le rap de « La Tribu de Dana » : 14 lignes « sûres » sur
    15). Une ligne n'est donc reconnue que si, en plus, elle explique au moins TEXT_OWN de ce que le modèle
    entend nettement sous elle. Sur 12 bons textes et 36 textes étrangers : part du texte reconnue de 0,31 à
    0,93 pour les bons (0,16 pour « Il suffira d'un signe », presque tout en chœurs), 0,10 au plus pour les
    étrangers ; 5 lignes sûres sur 294 y perdent leur statut."""
    free = align_words(emis, [{"text": ln["text"], "t": 0.0} for ln in lines], 1e6)
    if free is None:
        return None
    n = len(lines)
    start, stop, fixed, known = [None] * n, [None] * n, [False] * n, 0
    for i, (ln, al) in enumerate(zip(lines, free)):
        heard = [(w, p) for w, p in zip(al["w"], al["wp"]) if w is not None]
        if not heard:
            continue
        start[i], stop[i] = heard[0][0], al["last"]
        sure = (al["p"] >= WORD_SURE or (al["p"] >= WORD_FAIR and heard[0][1] >= WORD_FAIR)) and al["x"] >= TEXT_OWN
        letters = sum(len(romanize(w)) for w in ln["text"].split())
        fixed[i] = bool(sure or letters / max(stop[i] - start[i], 0.02) <= TEXT_RUSH)
        known += bool(sure)
    if known < max(3, TEXT_MIN * n):
        return None
    song_end = len(emis) / WORD_RATE
    first_voice, last_voice = 0.0, song_end
    if active is not None and active.any():
        idx = np.flatnonzero(active)
        first_voice, last_voice = max(0.0, idx[0] * HOP - 0.2), min(song_end, (idx[-1] + 1) * HOP + 0.5)
    i = 0
    while i < n:
        if fixed[i]:
            i += 1
            continue
        j = i
        while j < n and not fixed[j]:
            j += 1
        t1 = start[j] if j < n else last_voice
        t0 = min(stop[i - 1] + 0.3 if i else first_voice, t1)
        for k, t in zip(range(i, j), _share(t0, t1, [len(lines[k]["text"]) + 8 for k in range(i, j)], active)):
            start[k] = t
        i = j
    starts = [float(x) for x in np.maximum.accumulate(np.array(start, float))]   # les lignes restent dans l'ordre
    for ln, new in zip(lines, _timed([ln["text"] for ln in lines], starts, song_end)):
        ln["t"], ln["end"] = new["t"], new["end"]
    return known


def apply_words(lines: list[dict], aligned: list[dict]) -> int:
    """Reporte l'alignement mot à mot dans les lignes que le modèle a su suivre : nouveau début `t`, débuts
    des mots `w` (un par mot de `text`), confiance `p`, et fin `end` peu après la dernière lettre (le
    balayage de couleur a fini quand le texte est chanté, même si la dernière note est tenue). Les autres
    lignes gardent leurs temps. Renvoie le nombre de lignes affinées.

    Une ligne est suivie si sa confiance atteint WORD_SURE ou, entre WORD_FAIR et WORD_SURE, si son premier
    mot est lui-même entendu : c'est lui qui donne le début. Mesuré sur 9 chansons, là où la voix reprend
    après un silence (début de ligne connu à 0,1 s près) : au-dessus de 0,5 de confiance, 97 % des débuts
    tombent à 0,15 s près ; de 0,3 à 0,5, 82 % (tous à 0,3 s) ; au-dessous, 71 %, pas mieux que sans modèle."""
    moved, start = [], {}
    for i, (ln, al) in enumerate(zip(lines, aligned)):
        ln.pop("w", None)
        ln.pop("p", None)
        heard = [(w, p) for w, p in zip(al["w"], al["wp"]) if w is not None]
        if heard and (al["p"] >= WORD_SURE or (al["p"] >= WORD_FAIR and heard[0][1] >= WORD_FAIR)):
            moved.append(i)
            start[i] = heard[0][0]
    # Une ligne affinée ne passe pas par-dessus une voisine qui ne l'est pas (lignes très courtes) : on y renonce.
    for _ in range(3):
        at = [start[i] if i in start else ln["t"] for i, ln in enumerate(lines)]
        bad = {i for i in moved if (i and at[i] < at[i - 1] + 0.2) or (i + 1 < len(at) and at[i] > at[i + 1] - 0.2)}
        if not bad:
            break
        moved = [i for i in moved if i not in bad]
        start = {i: start[i] for i in moved}
    for i in moved:
        ln, al = lines[i], aligned[i]
        n = len(al["w"])
        # Un mot que le modèle n'a pas entendu est posé au hasard entre ses voisins : on le replace entre les
        # mots entendus, au prorata de la longueur du texte (le balayage reste régulier).
        size = np.cumsum([0] + [len(x) + 1 for x in ln["text"].split()])
        head = next(k for k in range(n) if al["w"][k] is not None)
        sure = [k for k in range(n) if al["w"][k] is not None and (k == head or al["wp"][k] >= WORD_HEARD)]
        xs, ys = [size[k] for k in sure] + [size[n]], [al["w"][k] for k in sure] + [al["last"] + 0.3]
        w = np.maximum.accumulate(np.interp(size[:n], xs, ys))
        ln["t"], ln["w"], ln["p"] = start[i], [round(float(x), 2) for x in w], round(al["p"], 2)
    done = set(moved)
    for i, ln in enumerate(lines):
        nxt = lines[i + 1]["t"] if i + 1 < len(lines) else None
        if i in done:
            end = aligned[i]["last"] + 0.3
            ln["end"] = round(max(ln["t"] + 0.8, end if nxt is None else min(end, nxt)), 2)
        elif nxt is not None and ln["end"] > nxt:   # la ligne suivante a avancé
            ln["end"] = round(max(ln["t"] + 0.8, nxt), 2)
    return len(moved)


def word_align(original: Path, kara: Path, lyrics_path: Path, threads: int, stop=None) -> dict | None:
    """Deuxième passe du calage d'une chanson traitée : affine son fichier de paroles mot à mot, et rend les
    nouvelles paroles. None si rien n'a été fait : pas de paroles, ou calcul interrompu par `stop`.

    Ce que le modèle a entendu est gardé dans {id}.lyrics.emis.npy (un ou deux Mo) : refaire l'alignement,
    avec d'autres paroles ou d'autres réglages, ne demande plus le modèle. Dans le fichier de paroles : `base`
    garde les temps du calage ligne à ligne (on en repart à chaque fois), `words` = [lignes affinées, lignes
    que le modèle a pu écouter], et `rev` change, puisque les temps changent.

    Fiche d'une autre version, clip remonté : avant la passe mot à mot, l'alignement libre dit où le modèle
    retrouve les lignes, et elles y sont déplacées quand cela fait suivre nettement plus de lignes que les
    temps en place (rescue_choice), que le calage ligne à ligne se soit dit sûr ou non ; `rescue` garde alors
    [plus petit, plus grand décalage appliqué]. `sure` devient vrai si le modèle suit ensuite au moins la
    moitié des lignes ; il le devient aussi, sans déplacement, pour un calage douteux que le modèle confirme
    de la même façon. `check` (fiche plus longue que le clip, à vérifier avant le premier passage) disparaît :
    c'est fait.

    Paroles sans temps (`untimed`, texte seul de LRCLIB) : le modèle écoute tout le morceau et pose le texte
    sur la voix (place_text). S'il y parvient, `loose` disparaît et `sure` suit la même règle ; sinon les
    lignes gardent leurs temps à l'estime, `loose` reste, et `words` vaut [0, lignes] (on n'y revient pas)."""
    lyrics = json.loads(lyrics_path.read_text(encoding="utf-8"))
    lines = lyrics.get("lines") or []
    if not lyrics.get("found") or not lines:
        return None
    if "base" in lyrics and len(lyrics["base"]) == len(lines):
        for ln, (t, end) in zip(lines, lyrics["base"]):
            ln["t"], ln["end"] = t, end
    # Paroles transcrites à l'oreille (hear_lyrics) : leurs lignes portent déjà des temps de mots, ceux de la
    # transcription. Ils sont gardés à part (`heard_w`) : une ligne que le modèle d'alignement ne suit pas les
    # retrouve à la fin, au lieu de retomber sur un balayage régulier.
    heard_w = None
    if lyrics.get("heard"):
        heard_w = lyrics.get("heard_w")
        if not isinstance(heard_w, list) or len(heard_w) != len(lines):
            heard_w = lyrics["heard_w"] = [ln.get("w") for ln in lines]
    for ln in lines:
        ln.pop("w", None)
        ln.pop("p", None)
    untimed = bool(lyrics.get("untimed"))                          # texte seul, sans fiche synchronisée
    unsure = lyrics.get("sure") is False                           # calage ligne à ligne douteux
    rescued = "rescue" in lyrics                                   # lignes déjà déplacées par une passe précédente
    # dans ces cas le modèle écoute tout le morceau ; `check` : fiche d'une version plus longue que le clip
    doubtful = untimed or unsure or rescued or bool(lyrics.get("check"))
    emis_path = lyrics_path.with_suffix(".emis.npy")
    if emis_path.exists():
        emis = np.load(emis_path)
    else:
        keep = lyrics_path.with_suffix(".voice.npy")   # voix gardée d'avant une mise à niveau du son (_keep_voice)
        wav = np.load(keep).astype(np.float32) if keep.exists() else vocals_16k(original, kara)
        # calage sûr : le modèle n'écoute que le passage qui porte des paroles ; douteux : tout le morceau
        span = None if doubtful else (lines[0]["t"] - 10, min(lines[-1]["end"], len(wav) / WORD_SR) + 10)
        # par le serveur de calcul de la maison s'il le propose et qu'il répond, sinon par ce poste
        emis = None if stop is not None and stop() else remote_emissions(wav, span)
        if emis is None:
            emis = word_emissions(wav, threads, stop, span)
        del wav
        if emis is None:
            return None
        tmp = emis_path.with_name(emis_path.stem + ".tmp.npy")
        np.save(tmp, emis)
        tmp.replace(emis_path)
        keep.unlink(missing_ok=True)
    emis = emis.astype(np.float32)
    base = [[ln["t"], ln["end"]] for ln in lines]
    # Paroles contrôlées à l'oreille (ear_verify) : leurs temps de départ sont ceux que l'oreille a confirmés ou
    # corrigés. L'alignement libre ne les déplace plus, et un texte sans temps n'est pas reposé de zéro.
    eared = "ear" in lyrics and not lyrics.get("heard")   # (fiche remplacée par la transcription : comme toute transcription)
    if not eared:
        lyrics.pop("rescue", None)
    act = lyrics_path.with_suffix(".activity.npy")
    shifts = known = None
    if eared:
        pass
    elif untimed:
        # Paroles sans temps : le modèle les pose sur la voix s'il en reconnaît assez (place_text), sinon
        # elles restent à l'estime et les écrans gardent la feuille qui défile.
        known = place_text(emis, lines, np.load(act) if act.exists() else None)
        lyrics.pop("loose", None)
        if known is None:
            lyrics["loose"] = True
    else:
        # le calage se dit sûr ? le modèle en juge quand même (`rescued` : il avait déjà dû déplacer les lignes)
        env = lyrics_path.with_suffix(".env.npy")   # enveloppe de la voix, gardée par attach_lyrics
        shifts = rescue_choice(emis, lines, trusted=not (unsure or rescued),
                               edges=voice_edges(np.load(env)) if env.exists() else None)
    if shifts is not None:
        for ln, d in zip(lines, shifts):
            d = max(d, -ln["t"])
            ln["t"], ln["end"] = round(ln["t"] + d, 2), round(ln["end"] + d, 2)
        lyrics["rescue"] = [min(shifts), max(shifts)]
    inside = [ln for ln in lines if ln["t"] < len(emis) / WORD_RATE - 1]   # les lignes qui tombent dans le clip
    aligned = align_words(emis, inside) if inside and not lyrics.get("loose") else None
    done = apply_words(inside, aligned) if aligned else 0
    if heard_w and shifts is None:
        for ln, w in zip(lines, heard_w):   # ligne non suivie : elle garde les temps de mots de la transcription
            if "w" not in ln and isinstance(w, list) and len(w) == len(ln["text"].split()):
                ln["w"] = w
    _heard_words_back(lines)   # de même pour une ligne ajoutée à l'oreille dans une fiche
    if (shifts is not None or untimed or unsure) and not eared:   # contrôlées à l'oreille : `sure` est son verdict
        lyrics["sure"] = bool(inside and not lyrics.get("loose") and done >= 0.5 * len(inside))
        if act.exists() and (shifts is not None or untimed):
            lyrics["anchors"] = [int(x) for x in anchors(np.array([ln["t"] for ln in lines]), lines[-1]["end"],
                                                         voice_restarts(np.load(act)))]
    lyrics.pop("check", None)
    moves = [ln["t"] - b[0] for ln, b in zip(lines, base) if "w" in ln and not untimed]
    lyrics.update(base=base, words=[done, len(inside)],
                  rev=hashlib.md5(",".join(f"{ln['t']:.2f}" for ln in lines).encode()).hexdigest()[:8])
    tmp = lyrics_path.with_name(lyrics_path.stem + ".tmp.json")
    tmp.write_text(json.dumps(lyrics, ensure_ascii=False), encoding="utf-8")
    tmp.replace(lyrics_path)
    log.info("alignement mot à mot de %s : %d ligne(s) sur %d affinées%s%s", lyrics_path.name, done, len(inside),
             f", déplacées de {np.median(moves):+.2f} s en médiane ({min(moves):+.2f} à {max(moves):+.2f})" if moves else "",
             f" ; calage faux rattrapé, lignes décalées de {min(shifts):+.1f} à {max(shifts):+.1f} s" if shifts else
             " ; temps de départ : ceux du contrôle à l'oreille" if eared else
             "" if not untimed else f" ; paroles sans temps posées sur la voix, {known} ligne(s) reconnue(s) sur {len(lines)}"
             if known is not None else " ; paroles sans temps : le modèle ne les reconnaît pas, elles restent à l'estime")
    return lyrics
