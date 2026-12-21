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


# ---------- une playlist entière, pour préparer ses chansons à l'avance ----------
LIST_LINK = re.compile(r"^https?://(?:www\.)?deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?(playlist|album)/(\d{1,20})(?:[/?#].*)?$",
                       re.I)
SHORT_HOSTS = ("link.deezer.com", "deezer.page.link", "dzr.page.link")   # liens courts du bouton « Partager »
LIST_MAX = 200   # chansons lues au plus


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None   # la redirection n'est pas suivie : c'est `_long_link` qui décide où il accepte d'aller


def _long_link(link: str) -> str:
    """L'adresse longue d'un lien court de partage : au plus trois redirections, sans quitter Deezer."""
    import urllib.error
    opener = urllib.request.build_opener(_NoRedirect)
    for _ in range(3):
        parts = urllib.parse.urlsplit(link)
        if parts.scheme != "https" or (parts.hostname or "").lower() not in SHORT_HOSTS:
            break
        try:
            with opener.open(urllib.request.Request(link, headers={"User-Agent": USER_AGENT}), timeout=8):
                break   # une page, pas une redirection : rien à en tirer
        except urllib.error.HTTPError as e:
            target = e.headers.get("Location") if e.code in (301, 302, 303, 307, 308) else None
            if not target:
                break
            link = urllib.parse.urljoin(link, target)
    return link


def _get(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=8) as r:
        data = json.load(r)
    return data if isinstance(data, dict) else {}


def playlist(link: str) -> dict:
    """Les chansons d'une playlist ou d'un album publics de Deezer, par son adresse (celle de la barre d'adresse
    ou du bouton « Partager ») : {"title", "tracks": [{"artist", "title", "duration"}], "total"}, LIST_MAX
    chansons au plus. L'annuaire public seulement, sans compte : une playlist privée n'y est pas.
    ValueError, avec une phrase à montrer telle quelle, quand il n'y a rien à lire. Bloquant."""
    link = link.strip()
    try:
        if (urllib.parse.urlsplit(link).hostname or "").lower() in SHORT_HOSTS:
            link = _long_link(link)
    except (OSError, ValueError) as e:
        log.warning("lien court Deezer : %s", str(e)[:120])
    m = LIST_LINK.match(link)
    if not m:
        raise ValueError("Lien non reconnu : il faut l'adresse d'une playlist ou d'un album de Deezer, de la forme "
                         "https://www.deezer.com/fr/playlist/123456.")
    kind, ref = m.group(1).lower(), m.group(2)
    try:
        head = _get(f"https://api.deezer.com/{kind}/{ref}")
        if "error" in head or not isinstance(head.get("tracks"), dict):
            raise ValueError("Deezer ne donne pas cette liste : elle est privée, ou elle n'existe plus. Rends-la "
                             "publique dans Deezer, ou colle les titres à la main.")
        rows = list(head["tracks"].get("data") or [])
        total = head.get("nb_tracks") if isinstance(head.get("nb_tracks"), int) else len(rows)
        while len(rows) < min(total, LIST_MAX):   # la fiche ne porte que le début d'une longue liste
            more = _get(f"https://api.deezer.com/{kind}/{ref}/tracks?index={len(rows)}&limit=100").get("data")
            if not isinstance(more, list) or not more:
                break
            rows += more
    except ValueError:
        raise
    except Exception as e:   # réseau, réponse illisible
        log.warning("playlist Deezer : %s", str(e)[:120])
        raise ValueError("Deezer ne répond pas : réessaie, ou colle les titres à la main.") from None
    album_artist = (head.get("artist") or {}).get("name") if isinstance(head.get("artist"), dict) else None
    tracks, seen = [], set()
    for row in rows[:LIST_MAX]:
        if not isinstance(row, dict):
            continue
        by = row.get("artist") if isinstance(row.get("artist"), dict) else {}
        artist = str(by.get("name") or album_artist or "").strip()[:80]
        title = str(row.get("title_short") or row.get("title") or "").strip()[:120]
        if not artist or not title or (artist.lower(), title.lower()) in seen:
            continue
        seen.add((artist.lower(), title.lower()))
        duration = row.get("duration")
        tracks.append({"artist": artist, "title": title,
                       "duration": duration if isinstance(duration, int) and duration > 0 else None})
    if not tracks:
        raise ValueError("Cette liste ne contient aucune chanson lisible.")
    return {"title": str(head.get("title") or "").strip()[:120], "tracks": tracks, "total": max(total, len(tracks))}
