"""Aide à la saisie sur le téléphone : pendant qu'on tape, la recherche publique de Deezer propose des
« artiste — titre ». La recherche de vidéos part ensuite d'un titre propre, et la recherche de paroles aussi.

Seul l'annuaire public est interrogé (api.deezer.com/search, sans compte ni clé) : ni écoute, ni paroles
(Deezer ne les sert plus sans compte, vérifié le 2026-12-21). Mesuré le même jour : la bonne chanson arrive
en tête pour 4 saisies vagues sur 5 (« le coach », « papaoutai », « кукушка », « tribu de dana »), pas pour
un titre russe tapé en lettres latines (« groupa krovi »).
"""

import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger("karaoke.deezer")

API = "https://api.deezer.com/search"
USER_AGENT = "karaoke-maison/0.1 (usage personnel)"
COVER = re.compile(r"^https://[a-z0-9-]+(\.[a-z0-9-]+)*\.dzcdn\.net/images/[A-Za-z0-9/_.-]{1,200}$")
KEEP_SEC = 3600        # une même saisie n'est pas redemandée dans l'heure
MAX_PER_5S = 20        # Deezer accepte 50 requêtes par 5 s et par adresse : on reste loin dessous

_lock = threading.Lock()
_cache: dict[str, tuple[float, list[dict]]] = {}
_recent: list[float] = []


def suggest(q: str, limit: int = 6) -> list[dict]:
    """Chansons que Deezer propose pour ce début de saisie : [{"artist", "title", "duration", "cover"}], de la
    plus probable à la moins probable, sans doublon. Liste vide si rien, ou si Deezer ne répond pas.
    Bloquant (une requête, 5 s au plus) : à lancer hors de la boucle asyncio."""
    key = " ".join(q.lower().split())
    if len(key) < 2:
        return []
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < KEEP_SEC:
            return hit[1]
        _recent[:] = [t for t in _recent if now - t < 5]
        if len(_recent) >= MAX_PER_5S:
            return []
        _recent.append(now)
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode({"q": key, "limit": 20}),
                                 headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.load(r)
    except Exception as e:  # réseau, réponse illisible : la saisie se passe très bien de suggestions
        log.warning("suggestions Deezer : %s", str(e)[:120])
        return []
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):  # quota dépassé ou erreur : {"error": {...}}, à ne pas garder en mémoire
        return []
    out, seen = [], set()
    for row in rows:
        try:
            artist = str(row["artist"]["name"]).strip()[:80]
            title = str(row.get("title_short") or row["title"]).strip()[:120]
        except (KeyError, TypeError):
            continue
        if not artist or not title or (artist.lower(), title.lower()) in seen:
            continue
        seen.add((artist.lower(), title.lower()))
        cover = (row.get("album") or {}).get("cover_small") if isinstance(row.get("album"), dict) else None
        duration = row.get("duration")
        out.append({"artist": artist, "title": title,
                    "duration": duration if isinstance(duration, int) and duration > 0 else None,
                    "cover": cover if isinstance(cover, str) and COVER.match(cover) else None})
        if len(out) >= limit:
            break
    with _lock:
        if len(_cache) >= 500:
            _cache.clear()
        _cache[key] = (now, out)
    return out
