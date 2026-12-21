"""L'appli se charge, range ses fichiers où il faut et ne touche à rien tant qu'on ne lui demande rien.

Vérifie : les cinq modules se chargent depuis le dossier essayé ; les chemins calculés à l'import (cache,
réglages, jetons) sont bien à côté du dossier de l'appli, le même cache pour tous ; charger l'appli n'écrit
rien ; sur un cache vide elle ne trouve rien à faire ; la route des fichiers ne sert que des médias ; le code
de salle ; le plafond de volume ; les paquets de requirements.txt sont installés.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

K = c.appli("karaoke")
P, S, H, D = (c.appli(n) for n in ("processing", "sources", "heos", "deezer"))
parent = c.APP.parent

c.titre("chargement")
c.verifier(all(Path(m.__file__).resolve().parent == c.APP for m in (K, P, S, H, D)),
           "karaoke, processing, sources, heos et deezer viennent du dossier essayé")
c.verifier(c.origine("karaoke", "CACHE") == parent / "cache" and c.origine("sources", "CACHE") == parent / "cache",
           "le cache est le dossier cache/ à côté de l'appli, le même pour karaoke et pour sources")
c.verifier(c.origine("processing", "TUNING_FILE") == parent / "calcul.txt"
           and c.origine("processing", "TIMES_FILE") == parent / "calcul-temps.txt",
           "réglages du calcul : calcul.txt et calcul-temps.txt à côté de l'appli")
c.verifier(c.origine("processing", "REMOTE_FILE") == parent / "voxtral.txt"
           and c.origine("processing", "REMOTE_TOKEN_FILE") == parent / "voxtral-token.txt",
           "serveur de calcul : voxtral.txt et voxtral-token.txt à côté de l'appli")
c.verifier(c.origine("karaoke", "TOKEN_FILE") == parent / "host-token.txt"
           and c.origine("sources", "YT_COOKIES") == parent / "yt-cookies.txt",
           "les secrets (jeton du relais, session YouTube) sont hors du cache, donc hors de ce que l'écran peut demander")
hors_appli = [f"{m}.{n}" for (m, n), p in c.ORIGINE.items() if getattr(sys.modules[m], n) != c.RACINE / p.relative_to(parent)]
c.verifier(not hors_appli and K.CACHE == c.CACHE and S.CACHE == c.CACHE,
           f"{len(c.ORIGINE)} chemins détournés vers le dossier de travail pour les essais", hors_appli)
c.verifier(K.STATIC == c.APP / "static" and (K.STATIC / "tv.html").is_file(), "la page de l'écran est dans static/ de l'appli")
restes = sorted(str(p.relative_to(c.RACINE)) for p in c.RACINE.rglob("*") if p != c.CACHE)
c.verifier(not restes, "charger l'appli n'a rien écrit", restes)

c.titre("cache vide, aucun réglage")
c.verifier(K.unlevelled_cache() == [] and K.unrefined_cache() == [], "rien à mettre à niveau, rien à affiner")
c.verifier(P.tuning() == {} and P.tuned_threads(6) == 6, "sans calcul.txt : aucun réglage, le nombre de fils demandé est gardé")
c.verifier(P.remote_base() is None and P.remote_ready() is False, "sans voxtral.txt : pas de serveur de calcul")
c.verifier(S.youtube_blocked() is False and S.llm_enabled() is False and S.direct_available() is True,
           "ni blocage de YouTube noté, ni tri par Gemini sans clé, lecture directe proposée")
c.verifier(S.origin("abcdefghi01") == ("youtube", "https://www.youtube.com/watch?v=abcdefghi01"),
           "un identifiant inconnu est tenu pour une vidéo YouTube")
c.verifier(K.amp_max() == K.AMP_MAX, f"sans ampli-max.txt : plafond de volume par défaut ({K.AMP_MAX})")
for contenu, attendu in (("30", 30), ("130", 100), ("-4", 0), ("fort", K.AMP_MAX)):
    K.AMP_MAX_FILE.write_text(contenu, encoding="utf-8")
    c.verifier(K.amp_max() == attendu, f"ampli-max.txt « {contenu} » : plafond {K.amp_max()}")
K.AMP_MAX_FILE.unlink()

c.titre("fichiers servis à l'écran")
vid = "abcdefghi01"
servis = [f"{vid}.mp4", f"{vid}.kara.mp4", f"{vid}.v{K.MID_PCT}.mp4", f"{vid}.m4a", f"{vid}.kara.m4a", f"{vid}.voice.m4a", f"{vid}.jpg"]
refuses = [f"{vid}.lyrics.json", f"{vid}.niveau.json", f"{vid}.info.json", f"file-attente.{c.SALLE}.json", "room.txt",
           "sources.json", "ampli.json", f"../{vid}.mp4", f"..\\{vid}.mp4", f"{vid}.mp4/..", "host-token.txt",
           f"{vid}.kara.niv.tmp.mp4", f"{vid}.tmp.mp4", "abc.mp4"]
c.verifier(all(K.MEDIA_NAME.match(n) for n in servis), f"les {len(servis)} fichiers d'une chanson sont servis")
c.verifier(not [n for n in refuses if K.MEDIA_NAME.match(n)],
           "rien d'autre ne l'est : paroles, file d'attente, états, chemins qui sortent du cache",
           [n for n in refuses if K.MEDIA_NAME.match(n)])
c.verifier(all(Path(n).suffix in K.MEDIA_TYPES for n in servis), "chacun a son type de contenu")

c.titre("code de salle")
c.verifier(K.pick_room(c.SALLE.lower()) == c.SALLE and not (c.CACHE / "room.txt").exists(),
           "un code imposé est mis en capitales et ne remplace pas le code gardé")
premier = K.pick_room(None)
c.verifier(len(premier) == 4 and set(premier) <= set(K.ROOM_LETTERS) and (c.CACHE / "room.txt").read_text() == premier,
           "sans code imposé : quatre lettres sans I ni O, gardées dans le cache")
c.verifier(K.pick_room(None) == premier, "le même code au lancement suivant")
try:
    K.pick_room("ZZ9Z")
    refuse = False
except SystemExit:
    refuse = True
c.verifier(refuse, "un code qui n'est pas fait de quatre lettres est refusé")

c.titre("paquets")
exigences = c.APP / "requirements.txt"
if exigences.is_file():
    import re
    from importlib import metadata
    manquants, autres = [], []
    for ligne in exigences.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^\s#]+)", ligne.strip())
        if not m:
            continue
        try:
            installe = metadata.version(m.group(1))
        except metadata.PackageNotFoundError:
            manquants.append(m.group(1))
            continue
        if installe.split("+")[0] != m.group(2):
            autres.append(f"{m.group(1)} {installe} (requirements.txt : {m.group(2)})")
    c.verifier(not manquants, "les paquets de requirements.txt sont installés", manquants)
    if autres:
        c.note("versions installées autres que celles de requirements.txt : " + ", ".join(autres))
else:
    c.note("pas de requirements.txt dans le dossier essayé : paquets non vérifiés")

c.bilan()
