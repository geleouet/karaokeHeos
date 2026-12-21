"""Ce que tous les essais partagent.

- Le code essayé : le dossier de l'appli, pris dans la variable d'environnement KARAOKE_APP, sinon `app/` du
  dépôt (à côté de ce dossier).
- L'isolement : un dossier de travail neuf sous essais/tmp/travail/, et tous les chemins que l'appli calcule
  à l'import (cache, réglages, jetons, fichiers d'état) détournés vers lui AVANT tout usage (`appli`). Un essai
  ne lit ni n'écrit jamais le vrai cache, la vraie file d'attente ou un vrai jeton.
- Le réseau : coupé. Toute connexion vers autre chose que ce poste est refusée et comptée comme un échec ;
  seuls les essais des classes « reseau » et « materiel » le rouvrent (`reseau`).
- Des sons et des clips fabriqués (numpy, ffmpeg) : aucune chanson dans le dépôt.
- Le compte des vérifications et le code de sortie (0 : conforme, 1 : échec, 77 : essai sauté).

Un essai commence par :

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
    import _commun as c

et finit par c.bilan().
"""

import importlib
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

for _flux in (sys.stdout, sys.stderr):   # mêmes lettres accentuées quel que soit le terminal
    try:
        _flux.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ESSAIS = Path(__file__).resolve().parent
DEPOT = ESSAIS.parent
APP = Path(os.environ.get("KARAOKE_APP") or DEPOT / "app").resolve()
if not (APP / "karaoke.py").is_file():
    print(f"dossier de l'appli introuvable : {APP} (variable KARAOKE_APP)", flush=True)
    sys.exit(2)

SALLE = "ZZZZ"                 # salle d'essai : jamais celle d'une soirée
RELAIS = "127.0.0.1:1"         # un relais qui n'existe pas, sur ce poste : personne n'y est jamais joint
PORTS = range(8790, 8800)      # ports des serveurs d'essai ; l'appli en service est ailleurs (8765)
SR = 44100
SAUTE = 77

NOM = Path(sys.argv[0]).stem or "essai"
TRAVAIL = ESSAIS / "tmp" / "travail" / f"{NOM}-{time.strftime('%H%M%S')}-{os.getpid()}"
RACINE = TRAVAIL / "karaoke"   # tient lieu du dossier qui contient l'appli : cache, réglages, jetons
CACHE = RACINE / "cache"
CACHE.mkdir(parents=True)


# ---------- journal de l'appli ----------
class _Journal(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            ligne = f"{record.levelname} {record.name} : {record.getMessage()}"
        except Exception:
            ligne = f"{record.levelname} {record.name} : {record.msg!r}"
        journal.append(ligne)
        if _BAVARD:
            print("        | " + ligne, flush=True)


journal: list[str] = []        # tout ce que l'appli a journalisé pendant l'essai
_BAVARD = bool(os.environ.get("KARAOKE_ESSAI_JOURNAL"))   # =1 : le journal de l'appli s'affiche au fil de l'essai
logging.getLogger().addHandler(_Journal())
logging.getLogger().setLevel(logging.INFO)


# ---------- réseau coupé ----------
appels_refuses: list[str] = []
_reseau_ouvert = False
_hotes_ouverts: set[str] = set()   # les seuls hôtes joignables quand le réseau n'est rouvert que vers eux


def _hote(hote) -> str:
    if isinstance(hote, bytes):
        hote = hote.decode("ascii", "replace")
    return str(hote or "").strip("[]").lower()


def _local(hote) -> bool:
    h = _hote(hote)
    return h in ("", "localhost", "::1", "::", "0.0.0.0") or h.startswith("127.")


def _garde(adresse, quoi: str) -> None:
    hote = adresse[0] if isinstance(adresse, tuple) and adresse else adresse
    if _reseau_ouvert or _local(hote) or _hote(hote) in _hotes_ouverts:
        return
    appels_refuses.append(f"{quoi} vers {hote}")
    raise ConnectionRefusedError(f"essai hors ligne : {quoi} vers {hote} refusée")


def _couper_le_reseau() -> None:
    def garder(fonction, quoi: str, rang: int):
        def gardee(*args, **kwargs):
            _garde(args[rang] if len(args) > rang else None, quoi)
            return fonction(*args, **kwargs)
        return gardee

    resoudre = socket.getaddrinfo

    def getaddrinfo(hote, *args, **kwargs):
        _garde(hote, "résolution de nom")
        trouve = resoudre(hote, *args, **kwargs)
        if _hote(hote) in _hotes_ouverts:   # un hôte permis par son nom l'est aussi par ses adresses
            _hotes_ouverts.update(_hote(r[4][0]) for r in trouve)
        return trouve

    socket.getaddrinfo = getaddrinfo
    socket.gethostbyname = garder(socket.gethostbyname, "résolution de nom", 0)
    socket.socket.connect = garder(socket.socket.connect, "connexion", 1)
    socket.socket.connect_ex = garder(socket.socket.connect_ex, "connexion", 1)
    envoyer = socket.socket.sendto

    def sendto(self, *args):   # sendto(données, adresse) ou sendto(données, drapeaux, adresse)
        _garde(args[-1] if args else None, "envoi")
        return envoyer(self, *args)

    socket.socket.sendto = sendto
    try:   # sous Windows, asyncio se connecte sans passer par socket.connect
        from asyncio import windows_events
        windows_events.IocpProactor.connect = garder(windows_events.IocpProactor.connect, "connexion", 2)
    except (ImportError, AttributeError):
        pass


_couper_le_reseau()


def reseau(*hotes: str) -> None:
    """Rouvre le réseau : réservé aux essais des classes « reseau » et « materiel », lancés sur demande. Avec
    des noms ou des adresses d'hôtes, il n'est rouvert que vers eux ; sans rien, vers tout."""
    global _reseau_ouvert
    if hotes:
        _hotes_ouverts.update(_hote(h) for h in hotes)
    else:
        _reseau_ouvert = True


# ---------- le code essayé, chemins détournés ----------
ORIGINE: dict[tuple[str, str], Path] = {}   # (module, nom) -> chemin calculé à l'import, avant détournement
_detournes: set[str] = set()


def _detourner() -> None:
    """Tout chemin qu'un module de l'appli a calculé à l'import et qui sort du dossier de l'appli (cache,
    calcul.txt, jetons, fichiers d'état…) est remplacé par le même chemin sous RACINE. La règle est générale :
    un chemin ajouté demain à l'appli est détourné sans qu'il faille le connaître ici."""
    for nom, mod in list(sys.modules.items()):
        fichier = getattr(mod, "__file__", None)
        if nom in _detournes or not fichier:
            continue
        try:
            if Path(fichier).resolve().parent != APP:
                continue
        except OSError:
            continue
        _detournes.add(nom)
        for attr, val in list(vars(mod).items()):
            if not isinstance(val, Path) or val == APP or APP in val.parents:
                continue   # le code lui-même (static/…) : lu, jamais écrit
            try:
                rel = val.relative_to(APP.parent)
            except ValueError:
                continue
            ORIGINE[(nom, attr)] = val
            setattr(mod, attr, RACINE / rel)
        if nom == "sources":
            mod.LLM_KEY = ""   # jamais la vraie clé du tri des résultats : un essai qui en veut une en invente une


def appli(nom: str):
    """Le module `nom` de l'appli (karaoke, processing, sources, heos, deezer), chemins détournés."""
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    mod = importlib.import_module(nom)
    _detourner()
    return mod


def origine(module: str, nom: str) -> Path | None:
    """Le chemin que le module avait calculé à l'import, avant détournement (None s'il n'en a pas de ce nom)."""
    return ORIGINE.get((module, nom))


# ---------- vérifications ----------
echecs: list[str] = []
_faites = 0


def titre(texte: str) -> None:
    print(f"\n{texte}", flush=True)


def note(texte: str) -> None:
    print(f"  note  {texte}", flush=True)


def verifier(ok, texte: str, detail="") -> bool:
    """Une vérification : une ligne « ok » ou « ÉCHEC ». `detail` (ce qui a été trouvé) n'est montré qu'en cas d'échec."""
    global _faites
    _faites += 1
    print(("  ok    " if ok else "  ÉCHEC ") + texte + (f"   [{str(detail)[:400]}]" if not ok and detail != "" else ""), flush=True)
    if not ok:
        echecs.append(texte)
    return bool(ok)


def _menage(garder: bool) -> None:
    logging.shutdown()
    if garder or os.environ.get("KARAOKE_ESSAI_GARDER"):
        print(f"dossier de travail gardé : {TRAVAIL.relative_to(DEPOT)}", flush=True)
    else:
        shutil.rmtree(TRAVAIL, ignore_errors=True)


def sauter(raison: str) -> None:
    """L'essai ne peut pas se faire ici (outil absent, serveur non déclaré…) : ce n'est pas un échec."""
    print(f"SAUTÉ : {raison}", flush=True)
    _menage(False)
    sys.exit(SAUTE)


def bilan() -> None:
    """Dernière ligne de l'essai : le compte, puis le code de sortie."""
    for appel in sorted(set(appels_refuses)):
        verifier(False, f"essai hors ligne, mais le code a tenté : {appel}")
    if echecs:
        print(f"\n{len(echecs)} ÉCHEC(S) sur {_faites} vérifications", flush=True)
    else:
        print(f"\nCONFORME : {_faites} vérifications", flush=True)
    _menage(bool(echecs))
    sys.exit(1 if echecs else 0)


# ---------- outils ----------
_ports_pris: set[int] = set()


def port() -> int:
    """Un port libre de ce poste parmi ceux des essais."""
    for p in PORTS:
        if p in _ports_pris:
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
            except OSError:
                continue
        _ports_pris.add(p)
        return p
    raise SystemExit(f"aucun port libre de {PORTS[0]} à {PORTS[-1]} : un autre essai tourne ?")


async def jusqu_a(condition, delai: float = 3.0, pas: float = 0.02) -> bool:
    """Attend que `condition()` soit vraie, `delai` secondes au plus. Rend ce qu'elle vaut à la fin."""
    import asyncio
    fin = time.monotonic() + delai
    while time.monotonic() < fin:
        if condition():
            return True
        await asyncio.sleep(pas)
    return bool(condition())


def exiger_ffmpeg() -> None:
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        sauter("ffmpeg et ffprobe ne sont pas dans le PATH")


# ---------- sons et clips fabriqués ----------
def accompagnement(duree: float, niveau: float = 0.2, graine: int = 1):
    """Un « accompagnement » stéréo (2, n) en float32 : trois notes tenues qui battent, un peu de souffle."""
    import numpy as np
    n = int(duree * SR)
    t = np.arange(n) / SR
    rng = np.random.default_rng(graine)
    g = sum(np.sin(2 * np.pi * f * t + p) for f, p in ((110.0, 0.0), (164.8, 1.0), (220.0, 2.0)))
    d = sum(np.sin(2 * np.pi * f * t + p) for f, p in ((110.0, 0.5), (196.0, 1.5), (246.9, 2.5)))
    battement = 0.75 + 0.25 * np.sin(2 * np.pi * 2.0 * t)
    son = np.stack([g, d]) / 3 * battement + 0.02 * rng.standard_normal((2, n))
    return (niveau * son).astype(np.float32)


def voix(duree: float, phrases: list[tuple[float, float]] | None = None, niveau: float = 0.25, hauteur: float = 440.0):
    """Une « voix » stéréo (2, n) en float32 : une note riche en harmoniques, qui vibre, présente pendant les
    `phrases` [(début, fin) en secondes] et muette ailleurs (par défaut : une phrase de 1,5 s toutes les 2,5 s)."""
    import numpy as np
    n = int(duree * SR)
    t = np.arange(n) / SR
    if phrases is None:
        phrases = [(a, min(a + 1.5, duree)) for a in np.arange(0.5, duree - 0.5, 2.5)]
    vibrato = 1 + 0.01 * np.sin(2 * np.pi * 5.5 * t)
    phase = 2 * np.pi * hauteur * np.cumsum(vibrato) / SR
    ton = sum(np.sin(k * phase) / k for k in (1, 2, 3, 4))
    forme = np.zeros(n)
    for a, b in phrases:
        i, j = max(0, int(a * SR)), min(n, int(b * SR))
        if j > i:
            bord = min(int(0.03 * SR), (j - i) // 2)
            env = np.ones(j - i)
            env[:bord], env[-bord:] = np.linspace(0, 1, bord), np.linspace(1, 0, bord)
            forme[i:j] = env
    mono = (niveau * ton / 2 * forme).astype(np.float32)
    return np.stack([mono, mono])


def clip(chemin: Path, son, images_par_seconde: int = 10) -> None:
    """Un clip au format du cache de l'appli (H.264 1280x720, AAC) : une mire animée et le son donné, (2, n)
    en float32. Quelques dixièmes de seconde de ffmpeg pour une dizaine de secondes de clip."""
    import numpy as np
    duree = son.shape[1] / SR
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate={images_par_seconde}:duration={duree:.3f}",
           "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
           "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-g", str(2 * images_par_seconde), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(chemin)]
    fait = subprocess.run(cmd, input=np.ascontiguousarray(np.clip(son, -1, 1).T, np.float32).tobytes(), capture_output=True)
    if fait.returncode:
        raise RuntimeError("ffmpeg (clip d'essai) : " + fait.stderr.decode("utf-8", "replace").strip()[-300:])


def chanson(vid: str, duree: float = 8.0, niveau: float = 0.2, traitee: bool = True, cache: Path | None = None,
            fond=None, chant=None) -> None:
    """Une chanson d'essai dans le cache détourné, comme l'appli la laisse : le clip {vid}.mp4 (accompagnement
    + voix) et, si `traitee`, sa version karaoké {vid}.kara.mp4 (accompagnement + fond de voix), fabriquée par
    le mixage de l'appli elle-même (processing.mux). `fond` et `chant`, (2, n) en float32, remplacent
    l'accompagnement et la voix fabriqués par défaut ; `vid` : 11 caractères, comme un identifiant de vidéo."""
    P = appli("processing")
    cache = cache or CACHE
    fond = accompagnement(duree, niveau) if fond is None else fond
    chant = voix(duree, niveau=1.25 * niveau) if chant is None else chant
    clip(cache / f"{vid}.mp4", fond + chant)
    if traitee:
        P.mux(cache / f"{vid}.mp4", fond + P.GUIDE_VOICE * chant, cache / f"{vid}.kara.mp4")
