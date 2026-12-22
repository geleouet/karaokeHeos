"""Où l'appli trouve les vidéos : YouTube et Rutube par la recherche ; VK, Dzen et OK.ru en plus par un lien collé.

YouTube refuse par périodes les téléchargements de la connexion de la maison (« Sign in to confirm you're
not a bot »), et la sortie par le VPS est refusée de la même façon. Pour que la soirée n'en dépende pas :

- deuxième source, Rutube : recherche par son API publique, téléchargement par le même yt-dlp. Très fourni
  en chansons russes, et rapide (essai du 2026-12-20 : 14 téléchargements sur 14, 3 à 4 s chacun). Ses
  résultats sont fusionnés avec ceux de YouTube, Rutube en premier à rang égal, et passent tous devant
  quand YouTube bloque (`search_all`). Gemini, s'il répond à temps, dit lesquels sont la chanson cherchée ;
- session YouTube propre à l'appli : les cookies youtube.com de Firefox sont copiés dans un fichier que
  seule l'appli utilise et que yt-dlp tient à jour. Lus en direct dans le navigateur à chaque
  téléchargement, ils étaient invalidés par YouTube au bout de quelques chansons (2026-12-20) ;
- lecture directe : quand le téléchargement est refusé, l'écran Chrome peut jouer la vidéo par le lecteur
  YouTube intégré, si son propriétaire l'autorise (`embeddable`). Ce lecteur peut être refusé lui aussi
  (constaté depuis une adresse que YouTube bloque durablement) : après deux refus inattendus, l'appli
  cesse de proposer la lecture directe pendant dix minutes (`direct_failed`) ;
- pas d'acharnement : pendant un blocage, un seul essai réel toutes les 3 minutes, et une vérification
  toutes les 5 minutes pour savoir quand YouTube laisse de nouveau passer (`probe_youtube`).

Les vidéos Rutube reçoivent un identifiant local de 11 caractères (« RU » + 9 chiffres hexadécimaux),
de la même forme qu'un identifiant YouTube : le cache, l'appli et l'écran de la TV n'y voient aucune
différence. La correspondance est gardée dans cache/sources.json.

Un lien collé à la place d'une recherche donne la vidéo de ce lien (`link_target`, `link_item`, plus bas) :
celles de VK, Dzen et OK.ru reçoivent de même un identifiant local (« VK », « DZ », « OK » + 9 chiffres
hexadécimaux).
"""

import hashlib
import http.cookiejar
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from pathlib import Path

import yt_dlp
from yt_dlp.cookies import YoutubeDLCookieJar

log = logging.getLogger("karaoke.sources")

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache"
YT_COOKIES = ROOT / "yt-cookies.txt"     # session YouTube de l'appli : secret, hors du dossier servi à la TV
YT_MARK = ROOT / "yt-cookies.mark"       # empreinte des cookies Firefox déjà copiés (pas un secret)
# Pour essayer les solutions de secours sans attendre un vrai refus : KARAOKE_ESSAI_YOUTUBE_BLOQUE=1 fait
# échouer tout téléchargement YouTube, dans un fichier d'état à part pour ne pas tromper l'appli de la soirée.
SIMULATED_BLOCK = bool(os.environ.get("KARAOKE_ESSAI_YOUTUBE_BLOQUE"))
YT_BLOCK = CACHE / ("youtube-bloque.essai.txt" if SIMULATED_BLOCK else "youtube-bloque.txt")  # heure du dernier refus
SOURCES = CACHE / "sources.json"         # identifiant local -> origine, pour ce qui ne vient pas de YouTube

YT_COMMON = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True, "js_runtimes": {"node": {}}}
# H.264 + AAC imposés : la TV Samsung de 2014 (appli Orsay) ne décode ni AV1 ni VP9.
# 720p suffit : la fenêtre de l'appli TV fait 960x540 ; ensure_tv_video normalise ensuite en 1280x720.
YT_FORMAT = ("bv*[height<=720][vcodec^=avc1]+ba[acodec^=mp4a]/b[vcodec^=avc1][acodec^=mp4a]"
             "/bv*[height<=1080][vcodec^=avc1]+ba/b[ext=mp4]")
RUTUBE_FORMAT = "b[height<=720]/b"  # Rutube : flux HLS image + son ensemble, en H.264/AAC
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
RUTUBE_REF = re.compile(r"^[0-9a-f]{32}$")
# Sites dont une vidéo ne vient que par un lien collé (voir « lien collé » plus bas) — source : (préfixe de son
# identifiant local, nom de l'extracteur de yt-dlp, forme exacte de l'adresse que l'appli garde).
LINK_SITES = {
    "vk": ("VK", "vk", re.compile(r"^https://vkvideo\.ru/video-?\d{1,15}_\d{1,15}(\?list=([\da-f]{1,64}|ln-[\da-zA-Z]{1,64}))?$")),
    "dzen": ("DZ", r"dzen\.ru", re.compile(r"^https://dzen\.ru/video/watch/[0-9a-f]{24}$")),
    "ok": ("OK", "odnoklassniki", re.compile(r"^https://ok\.ru/video/\d{5,20}(-\d{1,3})?$")),
}
# Image et son ensemble jusqu'à 720p, sinon séparés, sinon ce qu'il y a : ensure_tv_video met ensuite au format TV.
# Le flux HLS d'abord quand le site en a un : VK bride chaque connexion à ~2 Mbit/s, et son fichier d'un seul
# tenant (« url720 », que yt-dlp préfère de lui-même) arrive moins vite que la vidéo ne se joue. Mesuré le
# 2026-12-22 sur une vidéo de 154 s (40 Mo) : 175 s d'un seul tenant ; par le flux HLS, 54 s à 4 morceaux à la
# fois, 34 s à 8, 20 s à 16 — même image, même son (H.264 1280x720, AAC). Dzen et OK.ru donnaient déjà leur flux
# HLS. Pas de tri par définition (format_sort) à la place de ce premier choix : VK annonce pour ses fichiers d'un
# seul tenant une hauteur de convention (720 pour une image de 1280x640), qui les ferait passer devant le flux HLS
# de la même image.
LINK_FORMAT = "b[height<=720][protocol^=m3u8]/b[height<=720]/bv*[height<=720]+ba/b"
LINK_PARALLEL = 8         # morceaux d'un flux HLS téléchargés à la fois
LINK_RETRY = (2.0, 5.0)   # pauses avant de redemander une vidéo que son site vient de refuser (voir _again)
MAX_DURATION = 12 * 60
BLOCK_MEMORY = 20 * 60  # un refus de YouTube est tenu pour encore vrai 20 min, sauf preuve du contraire :
RETRY_EVERY = 3 * 60    # - une chanson demandée entre-temps ne donne lieu à un vrai essai que toutes les 3 min ;
PROBE_EVERY = 5 * 60    # - l'appli revérifie d'elle-même toutes les 5 min, et tout de suite si la session change
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0 Safari/537.36")


class YoutubeBlocked(Exception):
    """YouTube refuse le téléchargement (« confirm you're not a bot »)."""


def too_long(info, *, incomplete=False):
    """Ce que yt-dlp ne doit pas télécharger : une vidéo de plus de 12 min, et un direct (il ne finirait pas ;
    la recherche n'en propose pas, mais un lien collé peut y mener)."""
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        return "en direct"
    d = info.get("duration")
    return "trop longue" if d and d > MAX_DURATION else None


# ---------- origine des vidéos ----------
_lock = threading.Lock()        # la table en mémoire
_file_lock = threading.Lock()   # son fichier : une écriture à la fois
_sources: dict | None = None


def _known() -> dict:
    global _sources
    if _sources is None:
        try:
            _sources = json.loads(SOURCES.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _sources = {}
    return _sources


def _keep(new: dict[str, dict]) -> None:
    """Retient l'origine de vidéos (identifiant local -> origine), pour pouvoir les télécharger après un
    redémarrage. Un identifiant déjà connu garde l'origine qu'il a. Si le fichier ne peut pas être écrit, les
    origines restent en mémoire et partiront avec l'écriture suivante : une recherche n'échoue pas pour cela."""
    with _lock:
        known = _known()
        new = {vid: entry for vid, entry in new.items() if vid not in known}
        if not new:
            return
        known.update(new)
        for vid in list(known)[:-3000]:  # les plus anciennes d'abord ; une vidéo en cache n'en a plus besoin
            del known[vid]
    with _file_lock:   # hors de `_lock` : origin(), appelée de partout, n'attend jamais le disque
        with _lock:
            data = json.dumps(_known())   # l'état du moment : deux écritures qui se suivent ne se croisent pas
        tmp = SOURCES.with_suffix(".tmp")
        try:
            tmp.write_text(data, encoding="utf-8")
            for wait in (0.05, 0.1, 0.2, 0.4, None):
                try:
                    tmp.replace(SOURCES)
                    break
                except PermissionError:
                    # Windows refuse le remplacement tant qu'un autre processus tient le fichier d'arrivée ouvert :
                    # l'antivirus, qui lit un fichier écrit à l'instant (vu le 2026-12-22 : troisième écriture en
                    # quelques millisecondes refusée). Cela dure quelques dizaines de millisecondes.
                    if wait is None:
                        raise
                    time.sleep(wait)
        except OSError as e:
            log.warning("origines des vidéos non enregistrées (elles le seront à la prochaine écriture) : %s", e)


def _remember(pairs: list[tuple[str, str]]) -> None:
    """Retient (identifiant local, référence Rutube) des vidéos de Rutube."""
    _keep({vid: {"src": "rutube", "ref": ref} for vid, ref in pairs})


def origin(vid: str) -> tuple[str, str]:
    """(source, adresse) de la vidéo `vid`."""
    with _lock:
        s = _known().get(vid)
    if s and s.get("src") == "rutube" and RUTUBE_REF.match(s.get("ref") or ""):
        return "rutube", f"https://rutube.ru/video/{s['ref']}/"
    if s and s.get("src") in LINK_SITES and LINK_SITES[s["src"]][2].match(s.get("url") or ""):
        return s["src"], s["url"]   # venue par un lien collé : l'adresse gardée a la forme attendue, rien d'autre
    return "youtube", f"https://www.youtube.com/watch?v={vid}"


# ---------- recherche ----------
def search_youtube(q: str, n: int = 10) -> list[dict]:
    with yt_dlp.YoutubeDL({**YT_COMMON, "extract_flat": "in_playlist"}) as ydl:
        res = ydl.extract_info(f"ytsearch{n}:{q}", download=False)
    items = []
    for e in res.get("entries") or []:
        vid = e.get("id")
        if not vid or not VIDEO_ID.match(vid) or e.get("live_status") in ("is_live", "is_upcoming"):
            continue
        items.append({"id": vid, "src": "youtube", "title": e.get("title") or vid,
                      "channel": e.get("channel") or e.get("uploader"), "duration": e.get("duration"),
                      "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                      # déjà sur le PC : jouable même quand YouTube bloque les téléchargements
                      "cached": (CACHE / f"{vid}.mp4").exists()})
    return items


RUTUBE_SKIP = ("is_adult", "is_paid", "is_livestream", "is_on_air", "is_audio", "is_deleted", "is_hidden", "is_locked")


RUTUBE_LEAD = 5   # au plus autant de karaokés en tête des résultats Rutube ; les suivants restent à leur rang Rutube
RUTUBE_POOL = 30  # choisis parmi autant de résultats : la recherche de Rutube est moins fine que celle de YouTube
TWIN_SECONDS = 3  # même titre et durées à 3 s près : la même vidéo publiée sur YouTube et sur Rutube
_KARAOKE = re.compile(r"karaok|караоке|минус|instrumental|инструментал", re.I)  # comme processing.KARAOKE_WORDS
_LESSON = re.compile(r"tutorial|разбор|ноты|урок|аккорд|midi|как играть", re.I)  # leçon de piano étiquetée « караоке »


def _stems(s: str) -> set[str]:
    """Début (5 lettres) des mots marquants, sans casse ni accents : tolère les déclinaisons russes
    (« Бременских музыкантов ») et « celine » pour « Céline ». Le mot « karaoké » ne désigne pas la chanson."""
    s = "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))
    return {w[:5] for w in re.findall(r"\w+", s) if len(w) >= 3 and not w.isdigit() and not _KARAOKE.search(w)}


def on_topic(q: str, title: str) -> bool:
    """Le titre reprend-il plus de la moitié des mots de la recherche ?"""
    want = _stems(q)
    return bool(want) and 2 * len(want & _stems(title)) > len(want)


def search_rutube(q: str) -> tuple[list[dict], dict[str, str]]:
    """Les résultats valables de Rutube (RUTUBE_POOL au plus) sans jumelles, les plus utiles d'abord, et la
    référence Rutube de chacun (search_all ne retient que celles des résultats qu'il garde). Chaque résultat
    porte un `rank` que search_all retire :
    0 = version karaoké de la chanson cherchée ; 1 = autre vidéo de la chanson ; 2 = vidéo de la chanson qui
    n'est pas un karaoké alors que la recherche en demande un (remix, reprise, concert) ; 3 = le reste.
    Sans le mot « karaoké » dans la recherche, au plus RUTUBE_LEAD karaokés ont le rang 0, pour laisser de la
    place aux clips.

    Le tri est nécessaire : « Калинка караоке » ramène en tête huit karaokés d'autres chansons, et un titre de
    dessin animé ramène les épisodes entiers. Les vidéos de plus de 12 min ne sont jamais mises en avant."""
    wants_karaoke = bool(_KARAOKE.search(q))
    url = "https://rutube.ru/api/search/video/?" + urllib.parse.urlencode({"query": q})
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    pool, refs = [], {}
    for e in data.get("results") or []:
        ref, dur, title = e.get("id"), e.get("duration"), e.get("title")
        if not isinstance(ref, str) or not RUTUBE_REF.match(ref) or not isinstance(title, str) or not title.strip():
            continue
        if not isinstance(dur, (int, float)) or dur < 40 or any(e.get(k) for k in RUTUBE_SKIP):
            continue
        vid = "RU" + ref[:9]
        if vid in refs:
            continue
        thumb = e.get("thumbnail_url")
        author = e.get("author") if isinstance(e.get("author"), dict) else {}
        fits = dur <= MAX_DURATION and on_topic(q, title)
        karaoke = bool(_KARAOKE.search(title)) and not _LESSON.search(title)
        pool.append({"id": vid, "src": "rutube", "title": title.strip()[:150], "channel": author.get("name"),
                     "duration": dur, "thumb": thumb if isinstance(thumb, str) and thumb.startswith("https://") else None,
                     "cached": (CACHE / f"{vid}.mp4").exists(),
                     "rank": 3 if not fits else 0 if karaoke else 2 if wants_karaoke else 1})
        refs[vid] = ref
        if len(pool) == RUTUBE_POOL:
            break
    pool = _distinct(pool)  # la même vidéo envoyée par plusieurs comptes (« Караоке ЛЮБЭ - Конь » trois fois) : une seule
    if not wants_karaoke:
        for it in [it for it in pool if it["rank"] == 0][RUTUBE_LEAD:]:
            it["rank"] = 1
    return sorted(pool, key=lambda it: it["rank"]), refs  # tri stable : l'ordre de Rutube est gardé dans chaque rang


def _title_key(s: str) -> tuple[str, ...]:
    """Les mots du titre dans l'ordre, sans casse, accents ni ponctuation : « Земфира-Хочешь » = « Земфира - Хочешь »."""
    s = "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))
    return tuple(re.findall(r"\w+", s))


def _twins(a: dict, b: dict) -> bool:
    """La même vidéo publiée deux fois : même titre (`_title_key`) et durées à TWIN_SECONDS près."""
    key, da, db = _title_key(a["title"]), a.get("duration"), b.get("duration")
    return bool(key and da and db) and abs(da - db) <= TWIN_SECONDS and key == _title_key(b["title"])


def _distinct(items: list[dict]) -> list[dict]:
    """Sans les jumelles : la première de chaque vidéo garde sa place, remplacée par celle qui est déjà sur le PC."""
    kept: list[dict] = []
    for it in items:
        i = next((i for i, k in enumerate(kept) if _twins(k, it)), None)
        if i is None:
            kept.append(it)
        elif it["cached"] and not kept[i]["cached"]:
            kept[i] = it
    return kept


def _merge_twins(ru: list[dict], yt: list[dict]) -> tuple[list[dict], list[dict]]:
    """Une même vidéo publiée des deux côtés n'est proposée qu'une fois : celle de Rutube, sauf si seule
    celle de YouTube est déjà sur le PC."""
    drop = set()
    for y in yt:
        r = next((r for r in ru if r["id"] not in drop and _twins(r, y)), None)
        if r:
            drop.add(r["id"] if y["cached"] and not r["cached"] else y["id"])
    return [r for r in ru if r["id"] not in drop], [y for y in yt if y["id"] not in drop]


def _mix(a: list[dict], b: list[dict]) -> list[dict]:
    """`a` et `b` en alternance, rang par rang, `a` en premier."""
    return [it for pair in zip_longest(a, b) for it in pair if it is not None]


# ---------- tri par un modèle de langage ----------
# Les règles ci-dessus comparent des mots : elles ignorent que « le coach » est une chanson de Soprano et que
# « zemfira kukushka » désigne « Земфира - Кукушка ». Gemini le sait (essai du 2026-12-21 : 29 recherches de
# soirée, bruit écarté, 1,1 s par tri en médiane et 1,4 s au plus). Il ne reçoit que le texte de la recherche et,
# pour chaque vidéo candidate, sa source, son titre, sa chaîne et sa durée. Sans clé, ou si Gemini tarde, échoue
# ou comprend autre chose que YouTube, le tri par règles sert.
LLM_MODEL = "gemini-3.5-flash-lite"  # celui du projet homepcs, avec la même réflexion « low »
LLM_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{LLM_MODEL}:generateContent"
LLM_KEY = os.environ.get("KARAOKE_GEMINI_KEY") or os.environ.get("GEMINI_API_KEY") or ""  # secret : jamais journalisé
LLM_OFF = ROOT / "sans-tri-llm.txt"  # créer ce fichier coupe le tri par Gemini, sans redémarrer l'appli
LLM_TIMEOUT = 2.5     # au-delà, la liste part triée par règles ; la réponse tardive servira à la recherche suivante
LLM_PAUSE = 60        # après un échec, pas de nouvel appel pendant une minute
LLM_MEMORY = 30 * 60  # un tri est gardé 30 min pour la même recherche et les mêmes vidéos
LLM_POOL = 20         # résultats Rutube soumis au tri, en plus des 8 de YouTube
LLM_LEAD = 3          # versions d'origine montrées avant les premiers karaokés (recherche sans le mot « karaoké »)
LLM_KINDS = ("original", "karaoke", "live", "cover")
LLM_SYSTEM = """You sort video search results for a karaoke party app. A guest typed a search to find a song to sing.
You receive the search text and candidate videos (i, src, title, channel, sec = duration in seconds).
First decide what the guest wants: usually ONE song (the search may be partial, misspelled or transliterated, e.g.
Latin letters for a Russian title, or only the title without the artist); sometimes any song by an artist. If several
songs or artists fit the search, all of them are wanted.
"song" is "Artist - Title" of the wanted song, or "" if no single song is meant.
Then give a verdict "k" for EVERY candidate, in the order received:
- "original": a wanted song in the studio recording of the wanted artist (the artist named in the search, otherwise
  the best-known performer of the song): official clip, official audio, lyrics video, album track, re-upload, or
  another official video of that same recording (the artist's official dance or flashmob video). Assume this when the
  title is just the artist and the song and nothing suggests otherwise.
- "karaoke": a wanted song as karaoke, instrumental, minus-one or backing track, made for singing along.
- "live": a wanted song performed live (concert, TV show) by the wanted artist.
- "cover": a wanted song by other performers, or altered: cover, tribute, amateur vocal, street or flashmob
  performance by other musicians, dance class, remix, mashup, sped up, parody, tutorial, reaction.
- "other": not a wanted song: another song, a compilation, a full album, a full film or episode, a stream, a
  trailer, an unrelated video."""
LLM_SCHEMA = {"type": "OBJECT", "required": ["song", "videos"], "properties": {
    "song": {"type": "STRING"},
    "videos": {"type": "ARRAY", "items": {"type": "OBJECT", "required": ["i", "k"], "properties": {
        "i": {"type": "INTEGER"}, "k": {"type": "STRING", "enum": [*LLM_KINDS, "other"]}}}}}}
_llm_workers = ThreadPoolExecutor(2, thread_name_prefix="tri-llm")
_llm_cache: dict[tuple, tuple[float, dict]] = {}
_llm_down_until = 0.0


def llm_enabled() -> bool:
    return bool(LLM_KEY) and not LLM_OFF.exists()


def _llm_ask(q: str, cands: list[dict]) -> dict:
    """Demande le tri à Gemini. Renvoie {"song": chanson comprise, "kinds": {id: genre}} pour les seules vidéos
    qui répondent à la recherche (genre : l'un de LLM_KINDS) ; lève une exception si l'appel échoue."""
    payload = {"search": q, "candidates": [
        {"i": i, "src": c["src"], "title": c["title"][:110], "channel": (c.get("channel") or "")[:40],
         "sec": int(c.get("duration") or 0)} for i, c in enumerate(cands)]}
    body = {"systemInstruction": {"parts": [{"text": LLM_SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseSchema": LLM_SCHEMA,
                                 "thinkingConfig": {"thinkingLevel": "low"}}}
    req = urllib.request.Request(LLM_URL, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": LLM_KEY})
    with urllib.request.urlopen(req, timeout=10) as r:
        answer = json.loads(json.load(r)["candidates"][0]["content"]["parts"][0]["text"])
    kinds = {}
    for v in answer.get("videos") or []:
        i, kind = (v.get("i"), v.get("k")) if isinstance(v, dict) else (None, None)
        if type(i) is int and 0 <= i < len(cands) and kind in LLM_KINDS:
            kinds.setdefault(cands[i]["id"], kind)  # verdict donné deux fois : le premier compte
    return {"song": str(answer.get("song") or "")[:120], "kinds": kinds}


def llm_sort(q: str, cands: list[dict]) -> dict | None:
    """Le tri de Gemini pour cette recherche (voir `_llm_ask`), ou None : pas de clé, tri coupé, Gemini trop
    lent ou en échec. Après un échec, plus d'appel pendant LLM_PAUSE : la soirée ne doit pas attendre."""
    global _llm_down_until
    if not cands or not llm_enabled():
        return None
    key = (" ".join(q.lower().split()), tuple(c["id"] for c in cands))
    hit = _llm_cache.get(key)
    if hit and time.time() - hit[0] < LLM_MEMORY:
        return hit[1]
    if time.time() < _llm_down_until:
        return None

    def work() -> dict:
        res = _llm_ask(q, cands)
        while len(_llm_cache) >= 200:
            _llm_cache.pop(next(iter(_llm_cache)), None)
        _llm_cache[key] = (time.time(), res)
        return res

    t0 = time.time()
    try:
        res = _llm_workers.submit(work).result(timeout=LLM_TIMEOUT)
    except Exception as e:  # délai dépassé, quota, réseau, réponse illisible
        _llm_down_until = time.time() + LLM_PAUSE
        log.warning("tri Gemini « %s » : %s %s après %.1f s, tri par règles pendant %d s",
                    q, type(e).__name__, str(e)[:120], time.time() - t0, LLM_PAUSE)
        return None
    log.info("tri Gemini « %s » : %s, %d vidéos retenues sur %d en %.1f s",
             q, res["song"] or "pas de chanson précise", len(res["kinds"]), len(cands), time.time() - t0)
    return res


def _order_by_verdict(q: str, yt: list[dict], ru: list[dict], ranks: dict[str, int], kinds: dict,
                      blocked: bool) -> list[dict]:
    """Ordre quand Gemini a dit quelles vidéos répondent à la recherche, et de quel genre :
    - d'abord celles-là : ce qui est déjà sur le PC, puis par genre : versions d'origine, karaokés, concerts,
      reprises (karaokés en premier si la recherche en demande un). Dans chaque genre, Rutube et YouTube
      alternent, Rutube en premier (demande de l'utilisateur du 2026-12-21, qui cherchait « le coach » :
      « je pourrais avoir celle de Rutube d'abord ? »), chacun dans son ordre. Sans le mot « karaoké »,
      LLM_LEAD versions d'origine au plus précèdent les premiers karaokés, pour que ceux-ci, prêts en
      quelques secondes, restent sur le premier écran. 8 vidéos Rutube au plus ;
    - puis ce que Gemini a écarté : les autres résultats YouTube, puis au plus 3 de Rutube que les règles
      disaient de la chanson (filet si Gemini se trompe) ; le reste de Rutube, du bruit, n'est pas montré.
    Tant que YouTube bloque : tout Rutube retenu passe devant YouTube, et YouTube injouable ferme la liste."""
    kinds = dict(kinds)
    ru = [it for it in ru if it["duration"] <= MAX_DURATION]  # une vidéo trop longue n'est jamais mise en avant
    for y in yt:  # la même vidéo des deux côtés : même verdict, pour que `_merge_twins` garde celle de Rutube
        for r in ru:
            if (y["id"] in kinds) != (r["id"] in kinds) and _twins(r, y):
                kinds.setdefault(y["id"], kinds.get(r["id"]))
                kinds.setdefault(r["id"], kinds.get(y["id"]))
    wants_karaoke = bool(_KARAOKE.search(q))
    ours, yt = _merge_twins([it for it in ru if it["id"] in kinds], yt)
    theirs = [it for it in yt if it["id"] in kinds and not it.get("blocked")]

    def arrange(a: list[dict], b: list[dict] = ()) -> list[dict]:
        """Par genre ; dans chaque genre, `a` et `b` en alternance, `a` en premier."""
        g = {kind: _mix([it for it in a if kinds[it["id"]] == kind], [it for it in b if kinds[it["id"]] == kind])
             for kind in LLM_KINDS}
        if wants_karaoke:
            return g["karaoke"] + g["original"] + g["live"] + g["cover"]
        first, sing = g["original"], g["karaoke"]
        return first[:LLM_LEAD] + sing[:LLM_LEAD] + first[LLM_LEAD:] + sing[LLM_LEAD:] + g["live"] + g["cover"]

    def pc(items: list[dict], there: bool) -> list[dict]:
        return [it for it in items if it["cached"] == there]

    wanted = arrange(pc(ours, True), pc(theirs, True))  # déjà sur le PC
    wanted += arrange(pc(ours, False)) + arrange(pc(theirs, False)) if blocked else arrange(pc(ours, False), pc(theirs, False))
    kept = [it["id"] for it in wanted if it["src"] == "rutube"][:8]
    wanted = [it for it in wanted if it["src"] != "rutube" or it["id"] in kept]
    other_yt = [it for it in yt if it["id"] not in kinds and not it.get("blocked")]
    other_ru = [it for it in ru if it["id"] not in kinds and ranks[it["id"]] < 3][:min(3, 8 - len(kept))]
    return wanted + other_yt + other_ru + [it for it in yt if it.get("blocked")]


def search_all(q: str, direct_ok: bool = False) -> list[dict]:
    """YouTube et Rutube en même temps ; l'une des deux peut échouer sans priver de l'autre.

    Tant que YouTube refuse les téléchargements, chacun de ses résultats qui n'est pas déjà sur le PC porte :
    - `direct` s'il peut passer par le lecteur intégré (`direct_ok` : un écran Chrome est branché) ;
    - `blocked` sinon : il ne peut pas être joué pour l'instant.

    L'ordre vient de Gemini quand il répond à temps (`_order_by_verdict`), sinon des règles (`_order_by_rules`)."""
    with ThreadPoolExecutor(2) as pool:
        jobs = {"youtube": pool.submit(search_youtube, q), "rutube": pool.submit(search_rutube, q)}
    found = {}
    for name, job in jobs.items():
        try:
            found[name] = job.result()
        except Exception as e:  # yt-dlp et le réseau lèvent des erreurs variées
            log.warning("recherche %s « %s » : %s", name, q, str(e)[:200])
    if not found:
        raise RuntimeError("aucune source ne répond")
    yt = found.get("youtube", [])[:8]
    ru, refs = found.get("rutube", ([], {}))
    ranks = {it["id"]: it.pop("rank", 3) for it in ru}
    blocked = youtube_blocked()
    with ThreadPoolExecutor(1) as side:  # Gemini trie pendant que le lecteur intégré est vérifié
        sorting = side.submit(llm_sort, q, [it for it in ru if it["duration"] <= MAX_DURATION][:LLM_POOL] + yt)
        if blocked:
            todo = [it for it in yt if not it["cached"]]
            if direct_ok and direct_available() and todo:
                with ThreadPoolExecutor(8) as pool:
                    playable = list(pool.map(lambda it: False if player_refused(it["id"]) else embeddable(it["id"]), todo))
            else:
                playable = [False] * len(todo)
            for it, ok in zip(todo, playable):
                it["blocked" if ok is False else "direct"] = True  # dans le doute (None) : on essaiera
    kinds = (sorting.result() or {}).get("kinds")
    # Si Gemini ne retient aucun des résultats de YouTube, il a compris autre chose que YouTube (« soprano » :
    # la chorale « SOPRANO Турецкого » au lieu du rappeur) : dans le doute, tri par règles.
    if kinds and (not yt or any(it["id"] in kinds for it in yt)):
        items = _order_by_verdict(q, yt, ru, ranks, kinds, blocked)
    else:
        items = _order_by_rules(yt, ru[:8], ranks, blocked)
    _remember([(it["id"], refs[it["id"]]) for it in items if it["src"] == "rutube"])
    return items


def _order_by_rules(yt: list[dict], ru: list[dict], ranks: dict[str, int], blocked: bool) -> list[dict]:
    """Ordre sans Gemini (demandes de l'utilisateur : « privilégier Rutube » le 2026-12-20, qui ne bloque pas et
    télécharge en 3 à 4 s, puis « fusionner les résultats, Rutube prioritaire » le 2026-12-21) :
    - ce qui est déjà sur le PC ;
    - une seule liste où les deux sources alternent rang par rang, Rutube en premier : ses karaokés de la
      chanson cherchée puis ses autres vidéos de la chanson, face aux résultats de YouTube dans leur ordre ;
    - une vidéo présente des deux côtés (même titre, même durée à 3 s près) n'y figure qu'une fois, côté
      Rutube (`_merge_twins`) ; de même pour la même vidéo envoyée plusieurs fois sur Rutube (`_distinct`) ;
    - quand la recherche demande un karaoké, les vidéos Rutube de la chanson qui n'en sont pas un n'alternent
      pas : elles viennent après YouTube (sinon des remixes s'intercalent entre ses vrais karaokés) ;
    - les résultats Rutube hors sujet ou trop longs ferment la liste, même déjà téléchargés : sinon chaque
      chanson du cache remonterait en tête de recherches sans rapport (Rutube en ramène beaucoup).
    Tant que YouTube bloque, plus d'alternance : Rutube d'abord, puis YouTube par le lecteur intégré, le
    reste de Rutube, et YouTube injouable à la fin."""
    ours, yt = _merge_twins([it for it in ru if ranks[it["id"]] < 3], yt)
    song = [it for it in ours if ranks[it["id"]] < 2]    # vidéos Rutube de la chanson, karaokés d'abord
    after = [it for it in ours if ranks[it["id"]] == 2]  # de la chanson, mais pas le karaoké demandé
    rest = [it for it in ru if ranks[it["id"]] == 3]     # hors sujet ou trop longues

    def pc(items: list[dict], there: bool) -> list[dict]:
        return [it for it in items if it["cached"] == there]

    head = _mix(pc(song, True), pc(yt, True)) + pc(after, True)  # déjà sur le PC
    if blocked:
        new = pc(yt, False)
        return (head + pc(song, False) + [it for it in new if not it.get("blocked")] + pc(after, False) + rest
                + [it for it in new if it.get("blocked")])
    return head + _mix(pc(song, False), pc(yt, False)) + pc(after, False) + rest


# ---------- lecture directe ----------
_embeddable: dict[str, bool] = {}


def embeddable(vid: str) -> bool | None:
    """La vidéo YouTube accepte-t-elle le lecteur intégré d'une page web ? None si on n'a pas pu le savoir.

    La page /embed/ le dit avant toute lecture (« previewPlayabilityStatus ») : vérifié le 2026-12-20 sur
    8 vidéos contre le lecteur réel dans Chrome, 8 sur 8. Les clips officiels des maisons de disques
    refusent souvent (erreur 150 du lecteur) ; les versions karaoké acceptent presque toujours.
    oEmbed, lui, répond 200 dans tous les cas."""
    if vid in _embeddable:
        return _embeddable[vid]
    req = urllib.request.Request(f"https://www.youtube.com/embed/{vid}",
                                 headers={"User-Agent": BROWSER_UA, "Referer": "http://127.0.0.1:8765/"})
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            html = r.read().decode("utf-8", "replace")
    except Exception as e:
        log.warning("lecture directe de %s : vérification impossible (%s)", vid, str(e)[:120])
        return None
    m = re.search(r'previewPlayabilityStatus\\?":\{\\?"status\\?":\\?"(\w+)', html)
    if not m:
        return None
    _embeddable[vid] = m.group(1) == "OK"
    return _embeddable[vid]


# Le lecteur intégré peut refuser une vidéo que la page /embed/ annonçait jouable : essai du 2026-12-20, la même
# vidéo passe par la connexion de la maison et donne l'erreur 150 quand Chrome sort par le VPS, que YouTube
# bloque durablement (de là-bas, la page /embed/ répond pourtant « OK »). Ce n'est alors pas la vidéo qui
# refuse, c'est YouTube : inutile de continuer à proposer la lecture directe aux invités.
DIRECT_PAUSE = 10 * 60    # durée de mise à l'écart de la lecture directe après deux refus inattendus
REFUSAL_MEMORY = 60 * 60  # une vidéo refusée par le lecteur intégré n'est plus proposée en lecture directe pendant 1 h
_player_refused: dict[str, float] = {}  # vidéo -> heure du refus par le lecteur intégré
_direct_strikes = 0
_direct_down_until = 0.0


def direct_available() -> bool:
    """La lecture directe vaut-elle d'être proposée ? Non pendant les dix minutes qui suivent deux refus inattendus."""
    return time.time() >= _direct_down_until


def player_refused(vid: str) -> bool:
    """Le lecteur intégré a-t-il refusé cette vidéo il y a moins d'une heure ?"""
    return time.time() - _player_refused.get(vid, 0) < REFUSAL_MEMORY


def direct_failed(vid: str, why: str) -> bool:
    """L'écran n'a pas pu jouer `vid` par le lecteur intégré (`why` : ce qu'il en dit).
    Rend True si la lecture directe est mise à l'écart (elle l'était déjà, ou ce refus est celui de trop)."""
    global _direct_strikes, _direct_down_until
    if re.search(r"erreur (101|150)\b", why):  # « lecture interdite sur les autres sites »
        _player_refused[vid] = time.time()
        if _embeddable.get(vid) is True:  # annoncée jouable : le refus ne vient pas du propriétaire de la vidéo
            _direct_strikes += 1
            if _direct_strikes >= 2:
                _direct_down_until = time.time() + DIRECT_PAUSE
                _direct_strikes = 1  # au retour, un seul nouveau refus suffira
                log.warning("le lecteur YouTube intégré refuse des vidéos annoncées jouables : lecture directe "
                            "mise de côté pour %d min", DIRECT_PAUSE // 60)
    return not direct_available()


def direct_played() -> None:
    """Une chanson est allée au bout en lecture directe : le lecteur intégré fonctionne."""
    global _direct_strikes, _direct_down_until
    _direct_strikes, _direct_down_until = 0, 0.0


# ---------- état de YouTube ----------
def youtube_blocked() -> bool:
    try:
        return time.time() - float(YT_BLOCK.read_text()) < BLOCK_MEMORY
    except (OSError, ValueError):
        return False


def _set_blocked(blocked: bool) -> None:
    try:
        if blocked:
            YT_BLOCK.write_text(str(time.time()))
        else:
            YT_BLOCK.unlink(missing_ok=True)
    except OSError as e:
        log.warning("état de YouTube non enregistré : %s", e)


# ---------- session YouTube de l'appli ----------
SESSION_COOKIES = ("SID", "__Secure-1PSID", "__Secure-3PSID", "__Secure-1PSIDTS", "__Secure-3PSIDTS", "LOGIN_INFO")
_fresh_session = False  # la session vient d'être recopiée depuis Firefox et n'a pas encore servi


def firefox_youtube_cookies() -> list[tuple]:
    """Cookies youtube.com du profil Firefox le plus récent : (hôte, nom, valeur, chemin, expiration, sûr).

    Seuls ces cookies sont lus, pas ceux des autres sites. La base est copiée avec son journal (-wal),
    sinon on lirait un état en retard quand Firefox est ouvert."""
    root = Path(os.path.expandvars(r"%APPDATA%\Mozilla\Firefox\Profiles"))
    dbs = sorted(root.glob("*/cookies.sqlite"), key=lambda p: p.stat().st_mtime)
    if not dbs:
        return []
    db = dbs[-1]
    with tempfile.TemporaryDirectory(prefix="karaoke") as tmp:
        copy = Path(tmp) / "cookies.sqlite"
        shutil.copy(db, copy)
        wal = db.with_name(db.name + "-wal")
        if wal.exists():
            shutil.copy(wal, copy.with_name(copy.name + "-wal"))
        con = sqlite3.connect(copy)
        try:
            in_ms = con.execute("PRAGMA user_version").fetchone()[0] >= 16  # Firefox 142 : expiration en ms
            rows = con.execute("SELECT host, name, value, path, expiry, isSecure, originAttributes FROM moz_cookies "
                               "WHERE host = 'youtube.com' OR host LIKE '%.youtube.com'").fetchall()
        finally:
            con.close()
    plain = [r for r in rows if not r[6]]  # hors « conteneurs » de Firefox, sauf si la session n'est que là
    if any(r[1] == "LOGIN_INFO" for r in plain):
        rows = plain
    return [(h, n, v, p, (e / 1000 if in_ms and e else e), bool(s)) for h, n, v, p, e, s, _ in rows]


def youtube_session() -> Path | None:
    """Fichier de cookies de la session YouTube de l'appli, ou None s'il n'y en a pas.

    La session est (re)copiée depuis Firefox quand celle du navigateur a changé depuis la dernière copie :
    première connexion, reconnexion, ou cookies renouvelés par un onglet YouTube resté ouvert. Sinon le
    fichier de l'appli fait foi : yt-dlp y enregistre les renouvellements que YouTube lui envoie."""
    global _fresh_session
    try:
        cookies = firefox_youtube_cookies()
    except Exception as e:  # Firefox absent, base illisible…
        log.warning("cookies de Firefox illisibles : %s", str(e)[:200])
        cookies = []
    names = {c[1] for c in cookies}
    if "LOGIN_INFO" in names and names & {"SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"}:
        session = sorted((c[1], c[2]) for c in cookies if c[1] in SESSION_COOKIES)
        mark = hashlib.sha256(repr(session).encode()).hexdigest()
        try:
            seen = YT_MARK.read_text().strip()
        except OSError:
            seen = ""
        if mark != seen:
            _fresh_session = True  # une session neuve vaut un nouvel essai tout de suite, même en plein blocage
            jar = YoutubeDLCookieJar(str(YT_COOKIES))
            for host, name, value, path, expiry, secure in cookies:
                jar.set_cookie(http.cookiejar.Cookie(
                    version=0, name=name, value=value, port=None, port_specified=False, domain=host,
                    domain_specified=bool(host), domain_initial_dot=host.startswith("."), path=path,
                    path_specified=bool(path), secure=secure, expires=expiry, discard=False, comment=None,
                    comment_url=None, rest={}))
            jar.save()
            YT_MARK.write_text(mark)
            log.info("session YouTube de l'appli : copiée depuis Firefox (%d cookies)", len(cookies))
    return YT_COOKIES if YT_COOKIES.exists() else None


# ---------- téléchargement ----------
class _Warnings:
    """Journal passé à yt-dlp : ne retient que ses avertissements."""

    def __init__(self):
        self.seen: list[str] = []

    def debug(self, msg):
        pass

    info = debug

    def warning(self, msg):
        self.seen.append(str(msg))

    error = warning


def _download(url: str, vid: str, fmt: str, **extra) -> dict:
    opts = {**YT_COMMON, "format": fmt, "merge_output_format": "mp4", "outtmpl": str(CACHE / f"{vid}.%(ext)s"),
            "match_filter": too_long, **extra}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=True)


def _again(ref: str, pauses: tuple[float, ...], ask):
    """Ce que rend `ask()` — une demande au site d'un lien collé —, refaite après chacune des `pauses` tant qu'elle
    échoue ; le dernier échec remonte tel quel. OK.ru répond par moments autre chose que la page de la vidéo, et
    la même demande passe l'instant d'après. Mesuré le 2026-12-22 : un 404 au téléchargement d'une vidéo dont la
    fiche avait été lue une minute et demie plus tôt ; puis, sur 28 demandes de la page de deux vidéos, espacées
    de 3 s, une page d'attente de 740 octets (sa connexion anonyme, que l'appli ne suit pas) à la place de l'une
    d'elles. Le 2026-12-21 : deux refus de suite avant un téléchargement réussi. Rien de tel vu ce jour-là chez
    VK (une cinquantaine de demandes) ni chez Dzen (une dizaine).

    Le prix : une vidéo vraiment retirée coûte autant de demandes qu'il y a d'essais avant d'être dite refusée.
    Une page qui renvoie vers un autre site (« No suitable extractor ») n'est pas redemandée : c'est une réponse,
    pas un refus."""
    for pause in (*pauses, None):
        try:
            return ask()
        except Exception as e:
            if pause is None or "No suitable extractor" in str(e):
                raise
            log.warning("%s : refus du site (%s), nouvelle demande dans %g s", ref, str(e)[:150], pause)
            time.sleep(pause)


_last_refused_try = 0.0             # dernier vrai essai refusé (téléchargement ou vérification)
_last_refused_vid: str | None = None  # la vidéo qu'il concernait : c'est elle qu'on revérifie
_yt_lock = threading.RLock()          # un seul échange avec YouTube à la fois (le fichier de session est partagé)


def _youtube(url: str, vid: str, download: bool) -> dict:
    """Un vrai échange avec YouTube, avec la session de l'appli s'il y en a une. Tient à jour l'état de
    blocage : levé si ça passe, (re)noté si YouTube répond « confirm you're not a bot »."""
    global _last_refused_try, _last_refused_vid, _fresh_session
    with _yt_lock:
        cookiefile = youtube_session()
        _fresh_session = False
        watch = _Warnings()
        extra = {"logger": watch, **({"cookiefile": str(cookiefile)} if cookiefile else {})}
        try:
            if download:
                info = _download(url, vid, YT_FORMAT, **extra)
            else:
                with yt_dlp.YoutubeDL({**YT_COMMON, "format": YT_FORMAT, **extra}) as ydl:
                    info = ydl.extract_info(url, download=False)
        except Exception as e:
            _drop_stale_session(cookiefile, watch)
            if "not a bot" in str(e):
                _last_refused_try, _last_refused_vid = time.time(), vid
                _set_blocked(True)
                raise YoutubeBlocked(str(e)[:300]) from e
            raise
        _drop_stale_session(cookiefile, watch)
        _set_blocked(False)
        return info


def _fetch_youtube(url: str, vid: str) -> dict:
    global _last_refused_vid
    if SIMULATED_BLOCK:
        _set_blocked(True)
        raise YoutubeBlocked("refus simulé pour un essai")
    with _yt_lock:
        youtube_session()  # une session neuve dans Firefox ? elle vaut un essai tout de suite
        if youtube_blocked() and not _fresh_session and time.time() - _last_refused_try < RETRY_EVERY:
            _last_refused_vid = vid
            raise YoutubeBlocked("YouTube bloque les téléchargements (dernier essai il y a moins de 3 min)")
        return _youtube(url, vid, download=True)


def _cached_youtube_id() -> str | None:
    """Une vidéo YouTube déjà téléchargée : elle existe, c'est un bon témoin pour une vérification."""
    with _lock:
        elsewhere = set(_known())
    for f in CACHE.glob("*.info.json"):
        vid = f.name[:-len(".info.json")]
        if VIDEO_ID.match(vid) and vid not in elsewhere:
            return vid
    return None


_last_probe = 0.0


def probe_due() -> bool:
    """Pendant un blocage : est-ce le moment de revérifier ? Toutes les 5 min, ou dès que Firefox a une
    session neuve (l'utilisateur vient de rouvrir YouTube). Appelée toutes les minutes par l'appli."""
    if SIMULATED_BLOCK or not youtube_blocked():
        return False
    with _yt_lock:  # pas de recopie de la session pendant qu'un téléchargement s'en sert
        youtube_session()
        return _fresh_session or time.time() - _last_probe >= PROBE_EVERY


def probe_youtube() -> bool:
    """YouTube laisse-t-il de nouveau télécharger ? Une seule requête, sans rien télécharger, sur la dernière
    vidéo refusée (à défaut, une vidéo du cache). Lève le blocage si oui, le confirme si non."""
    global _last_probe
    _last_probe = time.time()
    vid = _last_refused_vid or _cached_youtube_id()
    if vid is None:
        return False
    try:
        _youtube(f"https://www.youtube.com/watch?v={vid}", vid, download=False)
    except YoutubeBlocked:
        return False
    except Exception as e:  # vidéo retirée, réseau coupé… : on ne sait pas, le blocage noté s'éteindra de lui-même
        log.warning("vérification de YouTube impossible sur %s : %s", vid, str(e)[:200])
        return False
    log.info("YouTube laisse de nouveau passer les téléchargements")
    return True


def _drop_stale_session(cookiefile: Path | None, watch: _Warnings) -> None:
    """YouTube a déclaré la session invalide : on l'écarte. L'empreinte reste, pour ne pas recopier les
    mêmes cookies morts ; une reconnexion dans Firefox en donne de nouveaux, repris automatiquement."""
    if cookiefile and any("no longer valid" in w for w in watch.seen):
        log.warning("la session YouTube de l'appli n'est plus valide : se reconnecter à YouTube dans Firefox")
        cookiefile.unlink(missing_ok=True)


def fetch(vid: str) -> dict:
    """Télécharge la vidéo `vid` dans le cache ({vid}.mp4) et renvoie les métadonnées de yt-dlp."""
    src, url = origin(vid)
    if src == "rutube":
        return _download(url, vid, RUTUBE_FORMAT, concurrent_fragment_downloads=4)
    if src in LINK_SITES:
        # Vidéo venue par un lien collé : seul l'extracteur de son site sert. Une page qui renvoie vers un autre
        # site (vidéo intégrée) échoue donc, au lieu de faire télécharger n'importe quoi par ce poste. Un refus
        # du site est redemandé deux fois (_again) : la chanson est déjà dans la file, la perdre pour un refus
        # d'un instant obligerait à recoller le lien.
        return _again(url, LINK_RETRY, lambda: _download(
            url, vid, LINK_FORMAT, concurrent_fragment_downloads=LINK_PARALLEL, allowed_extractors=[LINK_SITES[src][1]],
            socket_timeout=20))
    return _fetch_youtube(url, vid)


# ---------- lien collé ----------
# Demandé le 2026-12-22 (« ajoute coller un lien ») : un lien collé dans la recherche d'un téléphone, ou dans une
# ligne de la liste de préparation, donne cette vidéo-là, seule, au lieu d'une recherche. Pour une version précise
# qu'on a sous les yeux, pour une vidéo non répertoriée, et surtout pour les sites où l'appli ne sait pas
# chercher : VK, Dzen et OK.ru, que yt-dlp lit sans compte (essais du 2026-12-21 sur les vidéos de ses propres
# jeux d'essai, sans rien télécharger : VK 3 sur 4, Dzen 2 sur 2 ; OK.ru : deux refus, puis un téléchargement en
# 73 s ; le 2026-12-22, par le chemin de l'appli — essais/essai_lien_reel.py — : leurs fiches lues en 1 à 18 s,
# six de leurs vidéos téléchargées et mises au format de la TV, prêtes 9 à 34 s après la demande).
# Seuls ces trois sites, YouTube et Rutube sont pris, et l'adresse que l'appli garde est refaite à partir de
# l'identifiant de la vidéo : un téléphone ne fait jamais chercher une adresse quelconque par ce poste. Une vidéo
# de VK, Dzen ou OK.ru reçoit un identifiant local de 11 caractères (« VK », « DZ » ou « OK » + 9 chiffres
# hexadécimaux tirés de son adresse), comme celles de Rutube : le cache et les écrans n'y voient aucune différence.
class LinkRefused(Exception):
    """Le lien collé ne mène pas à une vidéo que l'appli peut jouer. Le message est fait pour le téléphone."""


class _Elsewhere(Exception):
    """La page du lien ne fait qu'afficher la vidéo d'un autre site, dont l'adresse est l'argument."""


_LINK_HOSTS = {"youtube": ("youtube.com", "youtu.be", "youtube-nocookie.com"), "rutube": ("rutube.ru",),
               "vk": ("vk.com", "vk.ru", "vkvideo.ru"), "dzen": ("dzen.ru", "zen.yandex.ru"),
               "ok": ("ok.ru", "odnoklassniki.ru")}
# Une adresse complète, ou sans « https:// » quand elle commence par un des sites pris (« youtu.be/… »).
_LINK = re.compile(r"https?://[^\s<>\"']+|(?<![\w.@/-])(?:[\w-]+\.)*(?:"
                   + "|".join(re.escape(h) for hosts in _LINK_HOSTS.values() for h in hosts) + r")/[^\s<>\"']*", re.I)
LINK_OTHER = "Lien non pris : seuls ceux de YouTube, Rutube, VK, Dzen et OK.ru le sont."
LINK_NO_VIDEO = "Ce lien ne mène pas à une vidéo : colle celui de la vidéo elle-même."
LINK_GONE = "Vidéo introuvable : retirée, privée, ou lien incomplet."
LINK_UNFIT = "Cette vidéo ne peut pas être jouée ici : direct, vidéo payante ou réservée aux adultes."
LINK_PRIVATE = "Vidéo privée : l'appli ne prend que les vidéos publiques."
LINK_ELSEWHERE = "Cette page ne fait qu'afficher la vidéo d'un autre site, que l'appli ne prend pas."
LINK_UNREAD = "Le site n'a pas donné cette vidéo : privée, retirée, ou il refuse pour l'instant."


def link_target(q: str) -> tuple[str, str] | None:
    """Ce que désigne un lien collé dans une recherche : ("youtube", identifiant de la vidéo), ("rutube", sa
    référence), ("vk" | "dzen" | "ok", son adresse refaite, de la forme de LINK_SITES), ou ("", ce qu'il faut en
    dire au téléphone) quand le lien n'est pas celui d'une vidéo de ces sites. None : `q` n'est pas un lien,
    c'est une recherche ordinaire. Aucune requête."""
    m = _LINK.search(q)
    if not m:
        return None
    url = m.group(0).rstrip(".,;:!?)]}»…")   # la ponctuation de la phrase où le lien était pris
    try:
        parts = urllib.parse.urlsplit(url if re.match(r"https?://", url, re.I) else "https://" + url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "", LINK_NO_VIDEO
    site = next((s for s, hosts in _LINK_HOSTS.items() if any(host == h or host.endswith("." + h) for h in hosts)), None)
    if site is None:
        return "", LINK_OTHER
    segs = [s for s in parts.path.split("/") if s]
    query = urllib.parse.parse_qs(parts.query)

    def one(name: str) -> str:
        return (query.get(name) or [""])[0]

    if site == "youtube":
        if host == "youtu.be" or host.endswith(".youtu.be"):
            vid = segs[0] if segs else ""
        elif segs[:1] == ["watch"]:
            vid = one("v")
        else:
            vid = segs[1] if len(segs) >= 2 and segs[0] in ("shorts", "embed", "live", "v") else ""
        return ("youtube", vid) if VIDEO_ID.match(vid) else ("", LINK_NO_VIDEO)
    if site == "rutube":
        # /video/<réf>/, /play/embed/<réf>, /shorts/<réf>/ ; une vidéo privée porte une clé que l'appli ne garde pas
        ref = next((s for s in segs if RUTUBE_REF.match(s)), None)
        if ref and segs[0] == "live":
            return "", LINK_UNFIT
        if ref and "private" in segs:
            return "", LINK_PRIVATE
        return ("rutube", ref) if ref and segs[0] in ("video", "play", "embed", "shorts") else ("", LINK_NO_VIDEO)
    if site == "vk":
        # vkvideo.ru/video-1_2, vk.com/clip-1_2, …/playlist/-1_3/video-1_2, vk.com/videos-1?z=video-1_2%2F…,
        # vk.com/video_ext.php?oid=-1&id=2 ; `list` : la clé d'une vidéo visible par lien seulement
        found = re.search(r"(?:video|clip)(-?\d{1,15}_\d{1,15})", urllib.parse.unquote(parts.path + "?" + parts.query))
        key = found.group(1) if found else ""
        if not key and segs[-1:] == ["video_ext.php"] and re.fullmatch(r"-?\d{1,15}", one("oid")) and re.fullmatch(r"\d{1,15}", one("id")):
            key = f"{one('oid')}_{one('id')}"
        if not key:
            return "", LINK_NO_VIDEO
        access = one("list")
        return "vk", f"https://vkvideo.ru/video{key}" + (
            f"?list={access}" if re.fullmatch(r"[\da-f]{1,64}|ln-[\da-zA-Z]{1,64}", access) else "")
    if site == "dzen":
        tail = segs[1:] if segs[:1] == ["video"] else segs   # dzen.ru/video/watch/<id>, dzen.ru/watch/<id>
        ok = len(tail) == 2 and tail[0] == "watch" and re.fullmatch(r"[0-9a-f]{24}", tail[1])
        return ("dzen", f"https://dzen.ru/video/watch/{tail[1]}") if ok else ("", LINK_NO_VIDEO)
    if segs[:1] == ["live"]:
        return "", LINK_UNFIT
    ok = len(segs) >= 2 and segs[0] in ("video", "videoembed") and re.fullmatch(r"\d{5,20}(-\d{1,3})?", segs[1])
    return ("ok", f"https://ok.ru/video/{segs[1]}") if ok else ("", LINK_NO_VIDEO)


def link_rest(q: str) -> str:
    """Ce qu'on a écrit devant ou derrière le lien de `q` : « artiste - titre », quand la ligne dit aussi la
    chanson. Rien quand il y a des mots des deux côtés du lien : ce n'est plus le nom d'une chanson."""
    m = _LINK.search(q)
    if not m:
        return q.strip()
    before, after = q[:m.start()].strip(" \t-–—:,;|("), q[m.end():].strip(" \t-–—:,;|)")
    return "" if before and after else before or after


def _link_json(url: str, agent: str = "Mozilla/5.0") -> tuple[int, dict]:
    """(code HTTP, JSON) d'une adresse publique d'un site ; un refus (4xx) rend son code et {}."""
    req = urllib.request.Request(url, headers={"User-Agent": agent})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if 400 <= e.code < 500:
            return e.code, {}
        raise
    return 200, data if isinstance(data, dict) else {}


def _link_meta(site: str, ref: str, vid: str) -> dict:
    """Titre, chaîne, durée et vignette de la vidéo d'un lien, demandés à son site ; LinkRefused si elle n'est pas
    de celles que l'appli joue. YouTube : sa fiche publique « oEmbed » (0,2 s, sans la session de l'appli ni le
    verrou des téléchargements ; elle ne dit pas la durée, que le téléchargement apprendra). Rutube : son API
    publique, comme la recherche. VK, Dzen, OK.ru : yt-dlp, sans rien télécharger, limité à l'extracteur du site ;
    un refus y est redemandé une fois (_again)."""
    if site == "youtube":
        code, data = _link_json("https://www.youtube.com/oembed?" + urllib.parse.urlencode(
            {"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"}), BROWSER_UA)
        if code in (400, 404):   # mesuré le 2026-12-22 : 400 pour un identifiant qui n'existe pas
            raise LinkRefused(LINK_GONE)
        # tout autre refus (vidéo privée ? intégration interdite ?) : on la propose, le téléchargement tranchera
        title, channel = data.get("title"), data.get("author_name")
        return {"title": title.strip()[:150] if isinstance(title, str) and title.strip() else f"Vidéo YouTube {vid}",
                "channel": channel if isinstance(channel, str) else None, "duration": None,
                "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"}
    if site == "rutube":
        code, e = _link_json(f"https://rutube.ru/api/video/{ref}/?format=json")
        title, dur, thumb = e.get("title"), e.get("duration"), e.get("thumbnail_url")
        if code != 200 or e.get("is_deleted") or not isinstance(title, str) or not title.strip():
            raise LinkRefused(LINK_GONE)
        # comme la recherche (RUTUBE_SKIP), sauf `is_hidden` : une vidéo visible par lien seulement se colle très bien
        if any(e.get(k) for k in RUTUBE_SKIP if k != "is_hidden"):
            raise LinkRefused(LINK_UNFIT)
        author = e.get("author") if isinstance(e.get("author"), dict) else {}
        return {"title": title.strip()[:150], "channel": author.get("name"),
                "duration": dur if isinstance(dur, (int, float)) and dur > 0 else None,
                "thumb": thumb if isinstance(thumb, str) and thumb.startswith("https://") else None}
    opts = {**YT_COMMON, "format": LINK_FORMAT, "logger": _Warnings(), "allowed_extractors": [LINK_SITES[site][1]],
            "socket_timeout": 15}

    def ask() -> dict:
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(ref, download=False)

    try:
        info = _again(ref, LINK_RETRY[:1], ask)   # un refus est redemandé une fois : qui a collé le lien attend la réponse
    except Exception as e:   # vidéo privée ou retirée, page qui renvoie vers un autre site, site qui refuse
        other = re.search(r"No suitable extractor.*? found for URL (\S+)", str(e))
        if other:   # seul l'extracteur du site est permis : yt-dlp s'arrête à l'adresse de la vidéo intégrée
            raise _Elsewhere(other.group(1)) from None
        log.warning("lien %s : %s", ref, str(e)[:200])
        raise LinkRefused(LINK_UNREAD) from None
    if not isinstance(info, dict) or info.get("_type", "video") != "video":
        raise LinkRefused(LINK_NO_VIDEO)
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise LinkRefused(LINK_UNFIT)
    title, dur, thumb = info.get("title"), info.get("duration"), info.get("thumbnail")
    return {"title": title.strip()[:150] if isinstance(title, str) and title.strip() else f"Vidéo {site} {vid}",
            "channel": info.get("uploader") or info.get("channel"),
            "duration": dur if isinstance(dur, (int, float)) and dur > 0 else None,
            "thumb": thumb if isinstance(thumb, str) and thumb.startswith("https://") and len(thumb) < 600 else None}


def link_item(site: str, ref: str, direct_ok: bool = False, follow: bool = True) -> dict:
    """Le résultat de recherche que vaut la vidéo d'un lien collé (`site`, `ref` : ce que rend link_target), avec
    les mêmes champs que ceux de search_all. LinkRefused, avec ce qu'il faut en dire, quand le lien n'est pas
    celui d'une vidéo que l'appli peut jouer. Une vidéo déjà sur le PC ne coûte aucune requête.

    Une page de VK ou d'OK.ru qui ne fait qu'afficher une vidéo de YouTube, de Rutube ou d'un autre des sites
    pris donne cette vidéo-là, prise à son site (`follow` : une seule fois, et jamais vers un autre site)."""
    if site == "youtube" and VIDEO_ID.match(ref):
        vid, entry = ref, None
    elif site == "rutube" and RUTUBE_REF.match(ref):
        vid, entry = "RU" + ref[:9], {"src": "rutube", "ref": ref}
    elif site in LINK_SITES and LINK_SITES[site][2].match(ref):
        vid, entry = LINK_SITES[site][0] + hashlib.sha256(ref.encode()).hexdigest()[:9], {"src": site, "url": ref}
    else:
        raise LinkRefused(ref if not site and ref else LINK_NO_VIDEO)
    with _lock:
        seen = _known().get(vid)
    if seen is not None and seen != entry:
        # L'identifiant est déjà celui d'une autre vidéo (une chance sur des milliards) : plutôt refuser que jouer l'autre.
        raise LinkRefused(LINK_UNREAD)
    cached, meta = (CACHE / f"{vid}.mp4").exists(), None
    if cached:
        try:
            info = json.loads((CACHE / f"{vid}.info.json").read_text(encoding="utf-8"))
            if isinstance(info.get("title"), str) and info["title"].strip():
                dur = info.get("duration")
                meta = {"title": info["title"].strip()[:150], "channel": info.get("channel"),
                        "duration": dur if isinstance(dur, (int, float)) else None,
                        "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg" if site == "youtube" else None}
        except (OSError, ValueError, AttributeError):
            pass
    if meta is None:
        try:
            meta = _link_meta(site, ref, vid)
        except _Elsewhere as e:
            target = link_target(str(e)) if follow else None
            if not target or not target[0]:
                raise LinkRefused(LINK_ELSEWHERE) from None
            return link_item(*target, direct_ok, follow=False)
    if entry:
        _keep({vid: entry})
    item = {"id": vid, "src": site, **meta, "cached": cached}
    if site == "youtube" and not cached and youtube_blocked():   # comme search_all : lecture directe, ou injouable
        ok = (False if player_refused(vid) else embeddable(vid)) if direct_ok and direct_available() else False
        item["blocked" if ok is False else "direct"] = True
    return item
