"""Un lien collé à la place d'une recherche donne la vidéo de ce lien, seule : YouTube, Rutube, VK, Dzen, OK.ru.

Les sites sont simulés (aucun appel réseau) : `urlopen` pour la fiche publique de YouTube et l'API de Rutube, un
faux yt-dlp pour VK, Dzen et OK.ru. Vérifie : ce qui est reconnu comme un lien et l'adresse que l'appli en garde
(refaite à partir de l'identifiant, jamais celle du téléphone) ; la vidéo rendue, ses refus et ce qu'ils disent ;
un site qui refuse un instant puis donne la vidéo (redemandé, après une pause) ; une page qui ne fait qu'afficher
la vidéo d'un autre site ; le téléchargement par le seul extracteur du site, son flux HLS d'abord ; puis dans
l'appli : la recherche d'un téléphone, celle d'une ligne de la liste de préparation, une vidéo qui se révèle trop
longue au téléchargement, l'attente annoncée ; enfin que la page des téléphones reconnaît les mêmes liens que
l'appli. Contre les vrais sites : essai_lien_reel.py.
"""

import asyncio
import io
import json
import re
import sys
import time
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

K = c.appli("karaoke")
S = K.sources
PORT = c.port()
BASE = f"http://127.0.0.1:{PORT}"
MOI = {"Origin": BASE}
check = c.verifier
K.POLL = 0.03

YT, REF = "abcDEF_-123", "0123456789abcdef0123456789abcdef"
VK, DZ, OK = "https://vkvideo.ru/video-123456_456239017", "https://dzen.ru/video/watch/0123456789abcdef01234567", "https://ok.ru/video/1234567890123"


# ---------- les sites, simulés ----------
demandes: list[tuple[str, str | None]] = []   # (adresse, navigateur annoncé) de chaque requête faite par urlopen
toile: dict[str, object] = {}                 # morceau d'adresse -> JSON rendu, code de refus, ou erreur levée


class Reponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def faux_urlopen(req, timeout=None):
    url = req.full_url
    demandes.append((url, req.get_header("User-agent")))
    for cle, rep in toile.items():
        if cle in url:
            if isinstance(rep, int):
                raise urllib.error.HTTPError(url, rep, "refus", {}, None)
            if isinstance(rep, Exception):
                raise rep
            return Reponse(json.dumps(rep).encode())
    raise urllib.error.HTTPError(url, 404, "inconnue de l'essai", {}, None)


class FauxYtdlp:
    """Ce que sources.py demande à yt-dlp : les options, l'adresse, et si c'est pour télécharger."""
    appels: list[tuple[dict, str, bool]] = []
    pages: dict[str, object] = {}   # adresse -> métadonnées rendues, ou erreur levée

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=True):
        FauxYtdlp.appels.append((self.opts, url, download))
        rep = FauxYtdlp.pages.get(url, RuntimeError("ERROR: vidéo inconnue de l'essai"))
        if isinstance(rep, list):   # une réponse par demande, dans l'ordre : un site qui refuse puis qui donne
            rep = rep.pop(0)
        if isinstance(rep, Exception):
            raise rep
        return dict(rep)


S.urllib.request.urlopen = faux_urlopen
S.yt_dlp.YoutubeDL = FauxYtdlp
etat = {"bloque": False}
S.youtube_blocked = lambda: etat["bloque"]
pauses: list[float] = []   # les attentes de l'appli entre deux demandes au même site (voir sans_attendre)
REFUS_404 = "ERROR: [Odnoklassniki] 1234567890123: Unable to download webpage: HTTP Error 404: Not Found (caused by <HTTPError 404: Not Found>)"


class sans_attendre:
    """Le temps de ce bloc, les pauses de l'appli (time.sleep) sont notées dans `pauses` au lieu d'être attendues.
    Pour les parties de l'essai qui ne font rien d'autre en même temps : time.sleep est celui de tout le monde."""

    def __enter__(self):
        self.vrai, time.sleep = time.sleep, pauses.append

    def __exit__(self, *a):
        time.sleep = self.vrai
        return False


def refus(fonction, *args) -> str | None:
    """Ce que dit le refus (LinkRefused) de `fonction(*args)` ; None si elle ne refuse pas."""
    try:
        fonction(*args)
    except S.LinkRefused as e:
        return str(e)
    return None


def vue(*args) -> dict:
    """La vidéo que link_item rend pour ce lien. Un refus inattendu rend une vidéo vide qui porte `refus` : la
    vérification qui suit échoue, au lieu d'arrêter l'essai."""
    try:
        return S.link_item(*args)
    except S.LinkRefused as e:
        return {"refus": str(e), "id": "", "src": "", "title": "", "channel": None, "duration": None, "thumb": None, "cached": False}


def connues() -> dict:
    try:
        return json.loads(S.SOURCES.read_text(encoding="utf-8"))
    except OSError:
        return {}


# ---------- 1 : ce qui est un lien, et ce que l'appli en garde ----------
LIENS = [   # (ce qui est collé, ce que l'appli en comprend)
    (f"https://www.youtube.com/watch?v={YT}", ("youtube", YT)),
    (f"https://youtu.be/{YT}?si=AbCdEf123", ("youtube", YT)),
    (f"youtube.com/shorts/{YT}", ("youtube", YT)),
    (f"https://m.youtube.com/watch?feature=share&v={YT}&list=PLabc&index=3", ("youtube", YT)),
    (f"https://music.youtube.com/watch?v={YT}", ("youtube", YT)),
    (f"https://www.youtube.com/embed/{YT}", ("youtube", YT)),
    (f"https://www.youtube.com/live/{YT}?feature=share", ("youtube", YT)),
    (f"HTTPS://YOUTU.BE/{YT}", ("youtube", YT)),
    (f"Regarde celle-là : https://youtu.be/{YT}.", ("youtube", YT)),
    (f"Une chanson (https://youtu.be/{YT})", ("youtube", YT)),
    (f"https://rutube.ru/video/{REF}/", ("rutube", REF)),
    (f"rutube.ru/video/{REF}/?r=wd", ("rutube", REF)),
    (f"https://rutube.ru/play/embed/{REF}", ("rutube", REF)),
    (f"https://rutube.ru/shorts/{REF}/", ("rutube", REF)),
    (VK, ("vk", VK)),
    ("https://vk.com/video-123456_456239017", ("vk", VK)),
    ("https://vk.ru/clip-123456_456239017", ("vk", VK)),
    ("https://m.vk.com/video123456_456239017", ("vk", "https://vkvideo.ru/video123456_456239017")),
    ("https://vk.com/videos-123456?z=video-123456_456239017%2Fpl_-123456_-2", ("vk", VK)),
    ("https://vkvideo.ru/playlist/-123456_3/video-123456_456239017", ("vk", VK)),
    ("https://vk.com/video_ext.php?oid=-123456&id=456239017&hash=0a1b2c", ("vk", VK)),
    ("https://vk.com/video-123456_456239017?list=ln-AbC123xyZ", ("vk", VK + "?list=ln-AbC123xyZ")),
    ("https://vk.com/video-123456_456239017?list=0a1b2c3d4e", ("vk", VK + "?list=0a1b2c3d4e")),
    ("https://vk.com/video-123456_456239017?list=../../ailleurs", ("vk", VK)),
    (DZ, ("dzen", DZ)),
    (DZ + "?rid=123.45&share_to=link", ("dzen", DZ)),
    ("https://dzen.ru/watch/0123456789abcdef01234567", ("dzen", DZ)),
    ("https://zen.yandex.ru/video/watch/0123456789abcdef01234567", ("dzen", DZ)),
    (OK, ("ok", OK)),
    ("https://m.ok.ru/video/1234567890123", ("ok", OK)),
    ("https://ok.ru/videoembed/1234567890123?autoplay=1", ("ok", OK)),
    ("https://odnoklassniki.ru/video/1234567890123", ("ok", OK)),
    ("ok.ru/video/63567059965189-0", ("ok", "https://ok.ru/video/63567059965189-0")),
]
PAS_UNE_VIDEO = [
    "https://www.youtube.com/playlist?list=PLabc", "https://www.youtube.com/@une_chaine", "https://youtu.be/",
    "https://www.youtube.com/watch?v=court", "https://rutube.ru/channel/123456/", f"https://rutube.ru/video/{REF[:31]}/",
    "https://vk.com/wall-123456_789", "https://vk.com/music/album/-2000123_456", "https://dzen.ru/a/ZabcDEF123",
    "https://ok.ru/profile/123456789", "ok.ru/",
]
AUTRES_SITES = [
    "https://vimeo.com/123456789", "https://www.dailymotion.com/video/x8abcd", "http://192.168.1.1/admin",
    "http://127.0.0.1:8765/tv", f"https://youtube.com.exemple.test/watch?v={YT}", f"https://exemple.test/?u=https://youtu.be/{YT}",
]
RECHERCHES = [   # des mots : une recherche ordinaire
    "Кино Группа крови", "AC/DC - T.N.T", "le coach soprano", "vk", "youtube karaoké", "ok.ru", "www.exemple",
    f"notyoutube.com/watch?v={YT}", "quelqu.un@vk.com/video-1_2", "24/7 heaven", "https://",
]


def reconnaissance() -> None:
    c.titre("1. ce qui est un lien, et l'adresse que l'appli en garde")
    faux = [(q, S.link_target(q)) for q, voulu in LIENS if S.link_target(q) != voulu]
    check(not faux, f"{len(LIENS)} façons d'écrire le lien d'une vidéo (téléphone, partage, intégration, liste de lecture, "
          "phrase autour) : le site et l'identifiant sont retrouvés", faux[:3])
    formes = [ref for _, (site, ref) in LIENS if site in S.LINK_SITES and not S.LINK_SITES[site][2].match(ref)]
    check(not formes, "VK, Dzen, OK.ru : l'adresse gardée est refaite, toujours de la même forme, sur le site lui-même", formes[:3])
    check(all("list=.." not in (S.link_target(q) or ("", ""))[1] for q, _ in LIENS),
          "une clé d'accès qui n'en a pas la forme n'est pas gardée")
    faux = [(q, S.link_target(q)) for q in PAS_UNE_VIDEO if S.link_target(q) != ("", S.LINK_NO_VIDEO)]
    check(not faux, f"{len(PAS_UNE_VIDEO)} liens de ces sites qui ne mènent pas à une vidéo (chaîne, liste, article, profil) : "
          "refusés, avec la raison", faux[:3])
    faux = [(q, S.link_target(q)) for q in AUTRES_SITES if S.link_target(q) != ("", S.LINK_OTHER)]
    check(not faux, f"{len(AUTRES_SITES)} liens d'ailleurs (autre site, adresse de la maison, site qui imite un nom) : refusés", faux[:3])
    check(S.link_target(f"https://rutube.ru/video/private/{REF}/?p=clef") == ("", S.LINK_PRIVATE)
          and S.link_target(f"https://rutube.ru/live/video/{REF}/") == ("", S.LINK_UNFIT)
          and S.link_target("https://ok.ru/live/1234567890123") == ("", S.LINK_UNFIT),
          "vidéo privée, direct : refusés avec leur raison à eux")
    faux = [(q, S.link_target(q)) for q in RECHERCHES if S.link_target(q) is not None]
    check(not faux, f"{len(RECHERCHES)} recherches ordinaires (dont « AC/DC », « ok.ru » sans rien derrière) ne sont pas prises pour des liens", faux[:3])
    check(not demandes and not FauxYtdlp.appels, "reconnaître un lien ne fait aucune requête")


# ---------- 2 : la vidéo d'un lien ----------
def video() -> None:
    c.titre("2. la vidéo d'un lien : YouTube et Rutube")
    toile["youtube.com/oembed"] = {"title": "  Groupe Essai - La Chanson du banc  ", "author_name": "Chaîne d'essai", "type": "video"}
    it = vue("youtube", YT)
    check(it == {"id": YT, "src": "youtube", "title": "Groupe Essai - La Chanson du banc", "channel": "Chaîne d'essai",
                 "duration": None, "thumb": f"https://i.ytimg.com/vi/{YT}/mqdefault.jpg", "cached": False},
          "YouTube : titre et chaîne par sa fiche publique, durée inconnue, mêmes champs qu'un résultat de recherche", it)
    check(len(demandes) == 1 and "oembed" in demandes[0][0] and YT in demandes[0][0] and demandes[0][1] == S.BROWSER_UA
          and not FauxYtdlp.appels and not connues(),
          "… en une requête, sans yt-dlp (donc sans la session de l'appli ni le verrou des téléchargements), sans rien retenir", demandes)
    toile["youtube.com/oembed"] = 400
    check(refus(S.link_item, "youtube", YT) == S.LINK_GONE, "YouTube ne connaît pas la vidéo : refus, « introuvable »")
    toile["youtube.com/oembed"] = 401
    it = vue("youtube", YT)
    check(it["title"] == f"Vidéo YouTube {YT}" and it["channel"] is None, "YouTube refuse la fiche (intégration interdite) : "
          "la vidéo est proposée quand même, le téléchargement dira", it)
    toile["youtube.com/oembed"] = OSError("réseau coupé")
    try:
        S.link_item("youtube", YT)
        panne = False
    except S.LinkRefused:
        panne = False
    except OSError:
        panne = True
    check(panne, "YouTube ne répond pas : une panne, pas un refus (le téléphone lira « réessaie »)")
    toile["youtube.com/oembed"] = {"title": "Clip", "author_name": "c"}
    etat["bloque"] = True
    S.embeddable = lambda vid: True
    a, b = vue("youtube", YT), vue("youtube", YT, True)
    check(a.get("blocked") is True and "direct" not in a and b.get("direct") is True and "blocked" not in b,
          "YouTube bloque les téléchargements : la vidéo est marquée injouable, ou en lecture directe si un écran Chrome est là", (a, b))
    etat["bloque"] = False

    del demandes[:]
    toile["rutube.ru/api/video/" + REF] = {"title": "Песня (караоке)", "duration": 201, "author": {"name": "Канал"},
                                            "thumbnail_url": "https://pic.exemple.test/v.jpg", "is_hidden": True, "is_adult": False}
    it = vue("rutube", REF)
    check(it == {"id": "RU" + REF[:9], "src": "rutube", "title": "Песня (караоке)", "channel": "Канал", "duration": 201,
                 "thumb": "https://pic.exemple.test/v.jpg", "cached": False},
          "Rutube : sa fiche par l'API publique ; une vidéo visible par lien seulement est prise", it)
    check(S.origin("RU" + REF[:9]) == ("rutube", f"https://rutube.ru/video/{REF}/") and len(demandes) == 1,
          "… et son identifiant local mène à elle, comme pour un résultat de recherche", S.origin("RU" + REF[:9]))
    autre = "f" * 32
    toile["rutube.ru/api/video/" + autre] = {"title": "Film", "duration": 300, "is_adult": True}
    check(refus(S.link_item, "rutube", autre) == S.LINK_UNFIT and "RU" + autre[:9] not in connues(),
          "Rutube : vidéo réservée aux adultes refusée, et rien n'en est retenu")
    check(refus(S.link_item, "rutube", "e" * 32) == S.LINK_GONE, "Rutube ne connaît pas la vidéo : « introuvable »")

    c.titre("3. la vidéo d'un lien : VK, Dzen, OK.ru (yt-dlp, sans rien télécharger)")
    FauxYtdlp.pages[VK] = {"id": "-123456_456239017", "title": "Песня из ВК", "duration": 187.4, "uploader": "Группа",
                           "thumbnail": "https://img.exemple.test/a.jpg", "is_live": False}
    FauxYtdlp.pages[DZ] = {"id": "x", "title": "Клип", "duration": 240, "channel": "Канал Дзен", "thumbnail": "http://sans-chiffrement.test/a.jpg"}
    FauxYtdlp.pages[OK] = {"id": "y", "title": "  ", "duration": 0, "thumbnail": "https://img.exemple.test/" + "x" * 700}
    vk, dz, ok = vue("vk", VK), vue("dzen", DZ), vue("ok", OK)
    check(vk["id"].startswith("VK") and dz["id"].startswith("DZ") and ok["id"].startswith("OK")
          and all(K.VIDEO_ID.match(it["id"]) for it in (vk, dz, ok)) and len({vk["id"][2:], dz["id"][2:], ok["id"][2:]}) == 3,
          "chacune reçoit un identifiant local de 11 caractères, de la forme d'un identifiant de vidéo", (vk["id"], dz["id"], ok["id"]))
    check(vk == {"id": vk["id"], "src": "vk", "title": "Песня из ВК", "channel": "Группа", "duration": 187.4,
                 "thumb": "https://img.exemple.test/a.jpg", "cached": False}, "titre, auteur, durée et vignette viennent du site", vk)
    check(dz["channel"] == "Канал Дзен" and dz["thumb"] is None and ok["thumb"] is None and ok["duration"] is None
          and ok["title"].startswith("Vidéo ok"), "vignette sans chiffrement ou démesurée écartée, durée nulle ignorée, titre vide remplacé", (dz, ok))
    opts = [(o.get("allowed_extractors"), o.get("format"), url, dl) for o, url, dl in FauxYtdlp.appels]
    check(opts == [(["vk"], S.LINK_FORMAT, VK, False), ([r"dzen\.ru"], S.LINK_FORMAT, DZ, False), (["odnoklassniki"], S.LINK_FORMAT, OK, False)],
          "yt-dlp n'a droit qu'à l'extracteur du site, et ne télécharge rien", opts)
    check(S.origin(vk["id"]) == ("vk", VK) and S.origin(dz["id"]) == ("dzen", DZ) and S.origin(ok["id"]) == ("ok", OK)
          and connues().get(vk["id"]) == {"src": "vk", "url": VK}, "l'identifiant local mène à l'adresse gardée (cache/sources.json)")
    autre = "https://vkvideo.ru/video-1_2"
    FauxYtdlp.pages[autre] = {"title": "Трансляция", "is_live": True}
    check(refus(S.link_item, "vk", autre) == S.LINK_UNFIT, "un direct est refusé")
    FauxYtdlp.pages[autre] = {"_type": "playlist", "title": "Liste", "entries": []}
    check(refus(S.link_item, "vk", autre) == S.LINK_NO_VIDEO, "une liste de vidéos n'est pas une vidéo")
    FauxYtdlp.pages[autre] = RuntimeError("ERROR: [vk] -1_2: This video is only available for registered users")
    n = len(c.journal)
    check(refus(S.link_item, "vk", autre) == S.LINK_UNREAD and any("only available" in ln for ln in c.journal[n:]),
          "le site refuse la vidéo (privée, réservée aux inscrits) : refus, et le journal garde ce que le site a dit")
    check(not any(v.get("url") == autre for v in connues().values()), "rien n'est retenu d'une vidéo refusée")
    check(refus(S.link_item, "vk", "https://exemple.test/video-1_2") == S.LINK_NO_VIDEO and refus(S.link_item, "", "Raison donnée") == "Raison donnée"
          and refus(S.link_item, "youtube", "trop court") == S.LINK_NO_VIDEO and refus(S.link_item, "rutube", "pas une référence") == S.LINK_NO_VIDEO,
          "une adresse qui n'a pas la forme attendue n'est jamais demandée, d'où qu'elle vienne")

    c.titre("4. un site qui refuse un instant, puis donne la vidéo")
    capricieux = "https://ok.ru/video/7654321"
    fiche = {"id": "z", "title": "Песня с ОК", "duration": 132, "uploader": "Автор"}
    FauxYtdlp.pages[capricieux] = [RuntimeError(REFUS_404), fiche]
    n, j = len(FauxYtdlp.appels), len(c.journal)
    del pauses[:]
    it = vue("ok", capricieux)
    check(it["title"] == "Песня с ОК" and it["src"] == "ok" and len(FauxYtdlp.appels) == n + 2 and pauses == [S.LINK_RETRY[0]],
          "OK.ru répond 404 puis donne la page : la fiche est redemandée une fois, après une pause, et la vidéo est rendue",
          (it, len(FauxYtdlp.appels) - n, pauses))
    check(any("HTTP Error 404" in ln and "7654321" in ln for ln in c.journal[j:]), "le journal garde le refus, et de quelle vidéo", c.journal[j:])
    FauxYtdlp.pages[capricieux] = [RuntimeError(REFUS_404), RuntimeError(REFUS_404), fiche]
    n = len(FauxYtdlp.appels)
    del pauses[:]
    check(refus(S.link_item, "ok", capricieux) == S.LINK_UNREAD and len(FauxYtdlp.appels) == n + 2 and pauses == [S.LINK_RETRY[0]],
          "deux refus de suite : pas de troisième demande, et qui a collé le lien lit que le site refuse", (len(FauxYtdlp.appels) - n, pauses))

    c.titre("5. une page qui ne fait qu'afficher la vidéo d'un autre site")
    del pauses[:]
    n, m = len(FauxYtdlp.appels), len(demandes)
    FauxYtdlp.pages[autre] = RuntimeError(f"ERROR: No suitable extractor (Youtube) found for URL https://www.youtube.com/watch?v={YT}")
    it = vue("vk", autre)
    check(it["src"] == "youtube" and it["id"] == YT and it["title"] == "Clip", "VK affiche une vidéo de YouTube : c'est elle qui est rendue, prise à YouTube", it)
    check(len(FauxYtdlp.appels) == n + 1 and len(demandes) == m + 1 and not any(v.get("url") == autre for v in connues().values()),
          "… en une requête à chaque site, et la page de VK n'est pas retenue")
    FauxYtdlp.pages[autre] = RuntimeError("ERROR: No suitable extractor found for URL https://coub.exemple.test/embed/1keok9?autoplay=true")
    n = len(FauxYtdlp.appels)
    check(refus(S.link_item, "vk", autre) == S.LINK_ELSEWHERE and len(FauxYtdlp.appels) == n + 1,
          "la vidéo vient d'un site que l'appli ne prend pas : refus, et ce site n'est pas interrogé")
    relais = "https://ok.ru/video/7777777"
    FauxYtdlp.pages[autre] = RuntimeError(f"ERROR: No suitable extractor found for URL {relais}")
    FauxYtdlp.pages[relais] = RuntimeError(f"ERROR: No suitable extractor found for URL {DZ}")
    n = len(FauxYtdlp.appels)
    check(refus(S.link_item, "vk", autre) == S.LINK_ELSEWHERE and len(FauxYtdlp.appels) == n + 2,
          "un seul renvoi est suivi : une page qui renvoie à une page qui renvoie encore est refusée")
    check(not pauses, "une page qui renvoie ailleurs n'est jamais redemandée : c'est une réponse, pas un refus", pauses)

    c.titre("6. vidéo déjà sur le PC, identifiant déjà pris")
    (K.CACHE / f"{vk['id']}.mp4").write_bytes(b"clip")
    (K.CACHE / f"{vk['id']}.info.json").write_text(json.dumps({"title": "Титул из кэша", "duration": 187.4, "channel": "Группа"}), encoding="utf-8")
    (K.CACHE / f"{YT}.mp4").write_bytes(b"clip")
    (K.CACHE / f"{YT}.info.json").write_text(json.dumps({"title": "Clip du cache", "duration": 200}), encoding="utf-8")
    n, m = len(FauxYtdlp.appels), len(demandes)
    etat["bloque"] = True
    a, b = vue("vk", VK), vue("youtube", YT)
    etat["bloque"] = False
    check(a["cached"] and a["title"] == "Титул из кэша" and b["cached"] and b["title"] == "Clip du cache" and "blocked" not in b
          and len(FauxYtdlp.appels) == n and len(demandes) == m,
          "déjà téléchargée : annoncée disponible avec le titre de sa fiche, sans aucune requête, même quand YouTube bloque", (a, b))
    (K.CACHE / f"{YT}.mp4").unlink()
    faux = dict(connues())
    pris = S.LINK_SITES["ok"][0] + S.hashlib.sha256(b"https://ok.ru/video/5555555").hexdigest()[:9]
    faux[pris] = {"src": "ok", "url": "https://ok.ru/video/6666666"}
    faux[YT] = {"src": "rutube", "ref": REF}
    S.SOURCES.write_text(json.dumps(faux), encoding="utf-8")
    S._sources = None
    check(refus(S.link_item, "ok", "https://ok.ru/video/5555555") == S.LINK_UNREAD and refus(S.link_item, "youtube", YT) == S.LINK_UNREAD,
          "l'identifiant est déjà celui d'une autre vidéo : refus, plutôt que de jouer l'autre")
    faux.pop(pris), faux.pop(YT)
    faux["VKpiege0001"] = {"src": "vk", "url": "https://exemple.test/n-importe-quoi"}
    S.SOURCES.write_text(json.dumps(faux), encoding="utf-8")
    S._sources = None
    check(S.origin("VKpiege0001")[0] == "youtube", "une adresse d'une autre forme glissée dans cache/sources.json n'est pas suivie")


# ---------- 3 : le téléchargement ----------
def telechargement() -> None:
    c.titre("7. le téléchargement d'une vidéo venue par un lien")
    vus = []
    reponses: list[Exception] = []   # ce que le site oppose aux demandes qui viennent, dans l'ordre ; ensuite il donne la vidéo

    def faux_telechargement(url, vid, fmt, **extra):
        vus.append((url, vid, fmt, extra))
        if reponses:
            raise reponses.pop(0)
        return {"title": "t"}

    def issue(vid: str) -> tuple[object, str | None]:
        """(ce que rend S.fetch(vid), None), ou (None, ce que dit son échec)."""
        try:
            return S.fetch(vid), None
        except RuntimeError as e:
            return None, str(e)

    S._download = faux_telechargement
    S._fetch_youtube = lambda url, vid: vus.append((url, vid, "youtube", {})) or {"title": "t"}
    vk = S.LINK_SITES["vk"][0] + S.hashlib.sha256(VK.encode()).hexdigest()[:9]
    S.fetch(vk), S.fetch("RU" + REF[:9]), S.fetch(YT)
    check(vus[0][:3] == (VK, vk, S.LINK_FORMAT) and vus[0][3].get("allowed_extractors") == ["vk"],
          "VK : l'adresse gardée, par le seul extracteur de VK (une page qui renvoie ailleurs échoue au lieu de télécharger autre chose)", vus[0])
    check(S.LINK_FORMAT.split("/")[:2] == ["b[height<=720][protocol^=m3u8]", "b[height<=720]"]
          and vus[0][3].get("concurrent_fragment_downloads") == S.LINK_PARALLEL >= 8,
          "… son flux HLS d'abord, par 8 morceaux à la fois au moins (son fichier d'un seul tenant est bridé), à 720p au plus",
          (S.LINK_FORMAT, vus[0][3]))
    check(vus[1][:3] == (f"https://rutube.ru/video/{REF}/", "RU" + REF[:9], S.RUTUBE_FORMAT) and vus[2][1:3] == (YT, "youtube"),
          "Rutube et YouTube : comme avant", vus[1:])
    ok = S.LINK_SITES["ok"][0] + S.hashlib.sha256(OK.encode()).hexdigest()[:9]
    del vus[:], pauses[:]
    reponses[:] = [RuntimeError(REFUS_404), RuntimeError("ERROR: [Odnoklassniki] 1234567890123: Unable to extract player")]
    recu, dit = issue(ok)
    check(recu == {"title": "t"} and [v[0] for v in vus] == [OK] * 3 and pauses == list(S.LINK_RETRY) and 0 < S.LINK_RETRY[0] < S.LINK_RETRY[1],
          "OK.ru refuse deux fois puis donne la vidéo : redemandée deux fois, après une pause plus longue la seconde fois, elle arrive",
          (recu, dit, len(vus), pauses))
    del vus[:], pauses[:]
    reponses[:] = [RuntimeError(REFUS_404)] * 3
    recu, dit = issue(ok)
    check(dit == REFUS_404 and len(vus) == 3 and len(pauses) == 2 and not reponses,
          "trois refus : le téléchargement échoue avec ce que le site a dit, sans quatrième demande", (recu, dit, len(vus), pauses))
    del vus[:], pauses[:], reponses[:]
    reponses[:] = [RuntimeError(f"ERROR: No suitable extractor (Youtube) found for URL https://www.youtube.com/watch?v={YT}")]
    recu, dit = issue(ok)
    check(dit is not None and "No suitable extractor" in dit and len(vus) == 1 and not pauses,
          "une page qui renvoie vers un autre site n'est pas redemandée", (recu, dit, len(vus), pauses))
    del vus[:], pauses[:], reponses[:]
    reponses[:] = [RuntimeError("ERROR: réseau coupé")]
    recu, dit = issue("RU" + REF[:9])
    check(dit == "ERROR: réseau coupé" and len(vus) == 1 and not pauses, "Rutube : un échec n'est pas redemandé, comme avant", (recu, dit, len(vus), pauses))
    del reponses[:]
    check(S.too_long({"duration": S.MAX_DURATION + 1}) and S.too_long({"duration": 100, "is_live": True})
          and S.too_long({"live_status": "is_upcoming"}) and S.too_long({"duration": 100, "live_status": "was_live"}) is None
          and S.too_long({"duration": S.MAX_DURATION}) is None and S.too_long({}) is None,
          "yt-dlp ne télécharge ni une vidéo de plus de 12 min, ni un direct ; un direct terminé passe")


# ---------- 4 : dans l'appli ----------
class Relay:
    """Faux relais : garde ce que l'appli envoie aux téléphones."""
    closed = False

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []

    async def send_str(self, payload: str) -> None:
        data = json.loads(payload)
        self.sent.append((data["to"], data["msg"]))

    def to(self, cid: str, kind: str) -> list[dict]:
        return [m for to, m in self.sent if to == cid and m.get("t") == kind]


async def appli(session) -> None:
    c.titre("8. un téléphone colle un lien dans la recherche")
    party = K.Party(c.SALLE, c.RELAIS)
    relay = party.relay_ws = Relay()
    cherchees, suggerees = [], []

    def fausse_recherche(q, direct_ok=False):
        cherchees.append(q)
        return [{"id": "RUtrouve001", "src": "rutube", "title": "Trouvée", "duration": 200, "channel": "c", "cached": False}]

    S.search_all = fausse_recherche
    K.deezer.suggest = lambda q: suggerees.append(q) or []

    async def say(cid: str, **m) -> None:
        await party.on_relay({"from": cid, "msg": m})
        await asyncio.sleep(0.12)

    for cid, nom in (("a", "Ana"), ("b", "Bo")):
        await party.on_relay({"event": "join", "cid": cid})
        await say(cid, t="hello", name=nom, uid="u-" + cid)
    toile["youtube.com/oembed"] = {"title": "Groupe Essai - La Chanson du banc", "author_name": "Chaîne d'essai"}
    n, lien = len(c.journal), f"https://www.youtube.com/watch?v={YT}&list=PLabcdef&index=2&pp=xyz"
    await say("a", t="search", q=f"  {lien}  ")
    res = relay.to("a", "results")
    check(len(res) == 1 and res[0]["q"] == lien and [it["id"] for it in res[0]["items"]] == [YT] and not cherchees,
          "il reçoit cette vidéo, seule, sans recherche sur YouTube ni Rutube", (res, cherchees))
    lignes = [ln for ln in c.journal[n:] if "lien collé" in ln]
    check(len(lignes) == 1 and "Ana" in lignes[0] and "La Chanson du banc" in lignes[0] and YT in lignes[0] and "http" not in lignes[0],
          "le journal dit qui a collé quoi (titre, source, identifiant), sans l'adresse collée", lignes)
    long = f"{'la ' * 40}{VK}?list=ln-AbC123"   # un texte partagé : 120 caractères de phrase, puis le lien
    FauxYtdlp.pages[VK + "?list=ln-AbC123"] = {"title": "Песня из ВК", "duration": 187, "uploader": "Группа"}
    await say("a", t="search", q=long)
    res = relay.to("a", "results")
    check(len(res) == 2 and res[1]["q"] == long[:100] and res[1]["items"][0]["src"] == "vk",
          "un lien au-delà du centième caractère est lu, et la réponse répète les 100 premiers (ce que la page attend pour l'afficher)", res[-1])
    await say("a", t="search", q="https://vimeo.com/123456789")
    res, dit = relay.to("a", "results"), relay.to("a", "notice")
    check(len(res) == 3 and res[2]["items"] == [] and dit and dit[-1] == {"t": "notice", "level": "error", "text": S.LINK_OTHER},
          "lien d'un autre site : aucun résultat, et la raison reste affichée sur le téléphone", (res[-1], dit[-1:]))
    toile["youtube.com/oembed"] = OSError("réseau coupé")
    await say("a", t="search", q=f"https://youtu.be/{YT}")
    res, mot = relay.to("a", "results"), relay.to("a", "toast")
    check(len(res) == 4 and res[3]["items"] == [] and mot and "réessaie" in mot[-1]["text"], "le site du lien ne répond pas : « réessaie »", (res[-1], mot[-1:]))
    toile["youtube.com/oembed"] = {"title": "Groupe Essai - La Chanson du banc", "author_name": "Chaîne d'essai"}
    await say("b", t="search", q="  " + "mot " * 40)
    res = relay.to("b", "results")
    check(cherchees == [("mot " * 40).strip()[:100]] and len(res) == 1 and res[0]["q"] == cherchees[0] and res[0]["items"][0]["id"] == "RUtrouve001",
          "une recherche ordinaire part comme avant, sur ses 100 premiers caractères", (cherchees, res))
    await party.search_lock.acquire()   # une recherche de vidéos est en cours pour quelqu'un d'autre
    await say("b", t="search", q="autre chose")
    await say("a", t="search", q=f"youtu.be/{YT}")
    check(len(relay.to("a", "results")) == 5 and len(relay.to("b", "results")) == 1,
          "un lien n'attend pas le tour des recherches (une requête légère, à un seul site)")
    party.search_lock.release()
    await asyncio.sleep(0.2)
    check(len(relay.to("b", "results")) == 2 and cherchees[-1] == "autre chose", "… et la recherche en attente passe ensuite")
    await say("a", t="suggest", q=f"youtu.be/{YT}")
    await say("a", t="suggest", q="zoé clauz")
    check(suggerees == ["zoé clauz"], "pas d'aide à la saisie pour un lien", suggerees)
    it = relay.to("a", "results")[1]["items"][0]
    await say("a", t="add", id=it["id"], title=it["title"], duration=it["duration"])
    check(len(party.queue) == 1 and party.queue[0]["id"] == it["id"] and party.queue[0]["mode"] == "kara" and party.queue[0]["by"] == "Ana",
          "la vidéo du lien s'ajoute à la file comme un résultat de recherche", party.queue[:1])

    c.titre("9. une ligne de la liste de préparation qui est un lien")
    app = web.Application()
    app["party"] = party
    app.router.add_post("/preparer/chercher", K.prep_search)
    app.router.add_post("/preparer/liste", K.prep_change)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()

    async def ligne(q: str) -> dict:
        async with session.post(BASE + "/preparer/chercher", json={"q": q}, headers=MOI) as r:
            assert r.status == 200, r.status
            return await r.json()

    try:
        n = len(cherchees)
        got = await ligne(DZ + "?share_to=link")
        check(len(got["items"]) == 1 and got["items"][0]["src"] == "dzen" and got["items"][0]["title"] == "Клип" and got["items"][0]["mode"] == "kara"
              and not got["items"][0]["ready"] and got["artist"] == "" and got["track"] == "" and len(cherchees) == n,
              "elle donne cette vidéo, seule, sans recherche ; pas d'artiste ni de titre tirés de l'adresse", got)
        got = await ligne(f"Группа Дзен - Клип {DZ}")
        check(len(got["items"]) == 1 and got["items"][0]["src"] == "dzen" and got["artist"] == "Группа Дзен" and got["track"] == "Клип"
              and got["items"][0]["match"] is True and len(cherchees) == n,
              "« artiste - titre » écrit devant le lien : la vidéo du lien, et ces noms gardés pour ses paroles", got)
        autour = [await ligne(q) for q in (f"Группа Дзен - Клип {DZ} à voir", f"à voir : {DZ}", f"{DZ} - Группа Дзен - Клип")]
        check([(len(g["items"]), g.get("artist"), g.get("track")) for g in autour] == [(1, "", ""), (1, "", ""), (1, "Группа Дзен", "Клип")],
              "des mots des deux côtés du lien, ou qui ne disent pas « artiste - titre » : aucun nom ; les noms derrière le lien : gardés", autour)
        check(S.link_rest("Mon artiste - Ma chanson (live) : youtu.be/abcDEF_-123") == "Mon artiste - Ma chanson (live)"
              and S.link_rest(f"(https://youtu.be/{YT})") == "" and S.link_rest("des mots sans lien") == "des mots sans lien",
              "ce qui entoure un lien : la ponctuation qui l'annonce n'en fait pas partie, les parenthèses d'un titre restent")
        got = await ligne(f"https://rutube.ru/video/private/{REF}/?p=clef")
        check(got["items"] == [] and got.get("error") == S.LINK_PRIVATE, "lien refusé : la raison est rendue à la page", got)
        longue = "https://vkvideo.ru/video-18_45"
        FauxYtdlp.pages[longue] = {"title": "Концерт целиком", "duration": 1983}
        got = await ligne(longue)
        check(got["items"] == [] and got.get("error") == "Trop longue (12 min maximum).", "vidéo de plus de 12 min : dit, au lieu de « aucune vidéo »", got)
        toile["youtube.com/oembed"] = OSError("réseau coupé")
        got = await ligne(f"https://youtu.be/{YT}")
        check(got["items"] == [] and got.get("error") == "La recherche a échoué.", "site en panne : une phrase, pas une erreur", got)
        got = await ligne("Artiste - Ma chanson")
        check(cherchees[-1] == "Artiste - Ma chanson" and got["artist"] == "Artiste" and len(got["items"]) == 1, "une ligne ordinaire est cherchée comme avant", got)
    finally:
        await runner.cleanup()

    c.titre("10. une vidéo qui se révèle injouable au téléchargement")
    recues, attentes = {}, {}

    def fausse_recuperation(vid: str) -> dict:
        attendue = next(it for it in [*party.queue, *party.prep] if it["id"] == vid)
        attentes[vid] = attendue["eta"] - time.time()
        return recues[vid]   # yt-dlp rend la fiche sans écrire de fichier quand son filtre écarte la vidéo

    S.fetch = fausse_recuperation
    party.queue.clear()
    relay.sent.clear()
    vk = S.LINK_SITES["vk"][0] + S.hashlib.sha256(VK.encode()).hexdigest()[:9]
    (K.CACHE / f"{vk}.mp4").unlink()
    recues.update({YT: {"title": "Concert entier", "duration": 5400}, vk: {"title": "Трансляция", "is_live": True},
                   "RU" + REF[:9]: {"title": "Sans fichier"}})
    for cid, vid in (("a", YT), ("a", vk), ("b", "RU" + REF[:9])):
        await say(cid, t="add", id=vid, title=f"Chanson {vid[:2]}", duration=400 if vid == vk else None)
    tache = asyncio.create_task(K.downloader(party))
    try:
        await c.jusqu_a(lambda: not party.queue, 5)
        await asyncio.sleep(0.1)
        dits = {cid: [m["text"] for m in relay.to(cid, "notice") if m["level"] == "error"] for cid in "ab"}
        check(not party.queue and len(dits["a"]) == 2 and dits["a"][0].endswith("Trop longue (12 min maximum).")
              and dits["a"][1].endswith("C'est un direct : il ne peut pas être joué ici."),
              "trop longue (un lien YouTube n'en dit rien d'avance), direct : retirée de la file, et qui l'a demandée lit pourquoi", dits["a"])
        check(len(dits["b"]) == 1 and "Vidéo indisponible ou protégée" in dits["b"][0], "sans raison connue : le message d'avant", dits["b"])
        check(abs(attentes[YT] - 20) < 1 and abs(attentes[vk] - 75) < 1 and abs(attentes["RU" + REF[:9]] - 15) < 1,
              "attente annoncée : 20 s pour YouTube, 15 s pour Rutube ; pour VK, dont le débit est bridé, selon la durée de la vidéo "
              "(75 s pour 400 s)", attentes)
        def annonce(src: str, dur) -> object:
            try:
                return K.download_wait(src, dur)
            except Exception as e:  # noqa: BLE001 — une durée venue d'un téléphone ne doit jamais arrêter le téléchargeur
                return type(e).__name__

        check(isinstance(annonce("vk", 100), float) and annonce("vk", 100) < annonce("vk", 400) == 75 and annonce("vk", None) == 45
              and annonce("vk", 10 ** 9) == annonce("vk", K.MAX_DURATION) and annonce("vk", "400") == annonce("vk", -5) == 45
              and annonce("dzen", 240) == 20 and annonce("ok", None) == 25 and annonce("ailleurs", 100) == 45,
              "… bornée à celle de 12 min, et 45 s quand le téléphone ne la dit pas ou dit autre chose qu'une durée ; Dzen 20 s, OK.ru 25 s",
              [annonce(*a) for a in (("vk", 100), ("vk", None), ("vk", 10 ** 9), ("vk", "400"), ("vk", -5), ("dzen", 240), ("ok", None))])
        recues[vk] = {"title": "Концерт целиком", "duration": 1983}
        party.prep_add([{"id": vk, "title": "Концерт", "duration": None}])
        party.wake_downloader.set()
        await c.jusqu_a(lambda: party.prep and party.prep[0]["status"] == "error", 5)
        check(party.prep[0]["status"] == "error" and party.prep[0]["step"] == "Trop longue (12 min maximum).",
              "dans la liste de préparation : la ligne reste, en échec, avec la raison", party.prep[0])
    finally:
        tache.cancel()
        await asyncio.gather(tache, return_exceptions=True)
        check(tache.cancelled() or not tache.exception(), "le téléchargeur ne s'est pas arrêté sur une erreur")


# ---------- 5 : les pages ----------
def pages() -> None:
    c.titre("11. les pages : mêmes liens que l'appli, un nom pour chaque source")
    page = (c.DEPOT / "relay" / "static" / "remote.html").read_text(encoding="utf-8")
    m = re.search(r"const isLink = \(s\) => /(.+)/i\.test\(s\);", page)
    if check(bool(m), "la page des téléphones a sa règle pour reconnaître un lien (isLink)"):
        regle = re.compile(m.group(1).replace(r"\/", "/"), re.I)
        tous = [q for q, _ in LIENS] + PAS_UNE_VIDEO + AUTRES_SITES + RECHERCHES + [f"https://rutube.ru/video/private/{REF}/?p=clef"]
        faux = [q for q in tous if bool(regle.search(q)) != (S.link_target(q) is not None)]
        check(not faux, f"elle prend pour un lien exactement ce que l'appli prend pour un lien ({len(tous)} textes)", faux[:4])
    m = re.search(r"const SOURCES = \{(.+?)\};", page)
    noms = set(re.findall(r"(\w+):", m.group(1))) if m else set()
    check(noms >= {"rutube", *S.LINK_SITES}, "… et sait nommer chaque source (Rutube, VK, Dzen, OK.ru)", sorted(noms))
    prep = (c.APP / "static" / "preparer.html").read_text(encoding="utf-8")
    m = re.search(r"const SRC = \{(.+?)\};", prep)
    noms = set(re.findall(r"(\w+):", m.group(1))) if m else set()
    check(noms >= {"rutube", "youtube", *S.LINK_SITES}, "la page de préparation aussi", sorted(noms))


async def main() -> None:
    with sans_attendre():   # rien d'autre ne tourne pendant ces trois parties
        reconnaissance()
        video()
        telechargement()
    async with aiohttp.ClientSession() as session:
        await appli(session)
    pages()


asyncio.run(main())
c.bilan()
