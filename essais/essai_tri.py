"""L'ordre des résultats de recherche (sources.search_all), YouTube, Rutube et Gemini simulés : aucun appel réseau.

Vérifie : les rangs que search_rutube donne aux résultats de Rutube (karaokés de la chanson, clips, hors
sujet, doublons) ; la fusion par règles (ce qui est déjà sur le PC, alternance Rutube / YouTube, YouTube
bloqué, lecture directe, vidéos jumelles) ; `on_topic` ; l'ordre quand Gemini a rendu son verdict ; `llm_sort`
(clé absente, mémoire, fichier d'arrêt, échec, pause, lenteur) ; ce qui part vers Gemini (la clé dans
l'en-tête, jamais dans l'adresse) et la lecture de sa réponse.
"""

import io
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

sources = c.appli("sources")
remembered = []
sources._remember = lambda pairs: remembered.append([vid for vid, ref in pairs])
real_search_rutube, real_llm_sort, real_ask = sources.search_rutube, sources.llm_sort, sources._llm_ask
entorses = []   # ce qui doit rester vrai de tout résultat de search_all, quel que soit le cas


def check(label, got, want):
    c.verifier(got == want, label, f"obtenu {got} ; attendu {want}")


# ---------- 1a : rangs donnés par search_rutube (réponse de Rutube simulée) ----------
class FakeResponse:
    def __init__(self, payload):
        self.body = io.BytesIO(json.dumps(payload).encode())

    def __enter__(self):
        return self.body

    def __exit__(self, *a):
        return False


def rutube_ranks(q, rows, seconds=False):
    payload = {"results": [{"id": f"{i:09x}" + "0" * 23, "title": t, "duration": d} for i, (t, d) in enumerate(rows, 1)]}
    real = sources.urllib.request.urlopen
    sources.urllib.request.urlopen = lambda req, timeout=None: FakeResponse(payload)
    try:
        pool, refs = real_search_rutube(q)
        if not set(refs) >= {it["id"] for it in pool}:
            entorses.append("une référence Rutube manque")
        return [f"{it['rank']} {it['title']}" + (f" {it['duration']}" if seconds else "") for it in pool]
    finally:
        sources.urllib.request.urlopen = real


c.titre("1. rangs des résultats de Rutube")
ROWS = [("Караоке Баста - Сансара", 300), ("Любэ - Конь", 225), ("Караоке ЛЮБЭ - Конь", 240), ("Любэ Конь караоке 2", 240),
        ("Любэ Конь караоке 3", 240), ("Любэ Конь (аккорды, разбор) караоке", 200), ("Любэ Конь караоке 4", 240),
        ("Любэ Конь караоке 5", 240), ("Любэ Конь караоке 6", 240), ("Любэ Конь караоке сборник", 1500), ("Пелагея и Любэ — Конь", 240)]
check("recherche avec « караоке » : tous les karaokés de la chanson (0), puis clips et leçon (2), puis hors sujet et trop long (3)",
      rutube_ranks("Любэ Конь караоке", ROWS),
      ["0 Караоке ЛЮБЭ - Конь", "0 Любэ Конь караоке 2", "0 Любэ Конь караоке 3", "0 Любэ Конь караоке 4", "0 Любэ Конь караоке 5",
       "0 Любэ Конь караоке 6", "2 Любэ - Конь", "2 Любэ Конь (аккорды, разбор) караоке", "2 Пелагея и Любэ — Конь",
       "3 Караоке Баста - Сансара", "3 Любэ Конь караоке сборник"])
check("recherche sans « караоке » : 5 karaokés au plus en tête (0), puis clips, leçon et 6e karaoké (1)",
      rutube_ranks("Любэ Конь", ROWS),
      ["0 Караоке ЛЮБЭ - Конь", "0 Любэ Конь караоке 2", "0 Любэ Конь караоке 3", "0 Любэ Конь караоке 4", "0 Любэ Конь караоке 5",
       "1 Любэ - Конь", "1 Любэ Конь (аккорды, разбор) караоке", "1 Любэ Конь караоке 6", "1 Пелагея и Любэ — Конь",
       "3 Караоке Баста - Сансара", "3 Любэ Конь караоке сборник"])
check("rien de la chanson : tout au rang 3", rutube_ranks("Калинка караоке", ROWS[:3]),
      ["3 Караоке Баста - Сансара", "3 Любэ - Конь", "3 Караоке ЛЮБЭ - Конь"])
check("même vidéo envoyée plusieurs fois sur Rutube : une seule ; autre durée ou autre ordre des mots : gardées",
      rutube_ranks("Любэ Конь караоке", [("Караоке ЛЮБЭ - Конь", 240), ("Караоке ЛЮБЭ - Конь", 241), ("Караоке ЛЮБЭ – Конь!", 239),
                                         ("Караоке ЛЮБЭ - Конь", 300), ("Любэ - Конь (Караоке)", 240)], seconds=True),
      ["0 Караоке ЛЮБЭ - Конь 240", "0 Караоке ЛЮБЭ - Конь 300", "0 Любэ - Конь (Караоке) 240"])
payload = {"results": [{"id": "1" * 32, "title": "Любэ Конь", "duration": 30}, {"id": "2" * 32, "title": "Любэ Конь", "duration": 200, "is_paid": True},
                       {"id": "pas-une-reference", "title": "Любэ Конь", "duration": 200}, {"id": "3" * 32, "title": "  ", "duration": 200},
                       {"id": "4" * 32, "title": "Любэ Конь", "duration": 200, "thumbnail_url": "http://exemple.invalid/x.jpg"}]}
sources.urllib.request.urlopen, real_urlopen = (lambda req, timeout=None: FakeResponse(payload)), sources.urllib.request.urlopen
try:
    pool, refs = real_search_rutube("Любэ Конь")
finally:
    sources.urllib.request.urlopen = real_urlopen
check("écartés d'emblée : moins de 40 s, payant, référence ou titre invalide ; une vignette qui n'est pas en https n'est pas reprise",
      ([(it["id"], it["thumb"], it["src"]) for it in pool], refs), ([("RU444444444", None, "rutube")], {"RU444444444": "4" * 32}))


# ---------- 1b : fusion par search_all, tri par règles (les deux sources simulées, pas de Gemini) ----------
def yt(i, cached=False, title=None, dur=200):
    return {"id": f"YT{i:09d}", "src": "youtube", "title": title or f"yt{i}", "channel": None, "duration": dur, "thumb": None, "cached": cached}


def ru(i, rank, cached=False, title=None, dur=200):
    return {"id": f"RU{i:09x}", "src": "rutube", "title": title or f"ru{i}", "channel": None, "duration": dur, "thumb": None,
            "cached": cached, "rank": rank}


def order(yts, rus, blocked=False, direct_ok=False, embed=None, verdict=None, q="x"):
    """`verdict` : {titre: genre} dans l'ordre rendu par Gemini (None = Gemini absent)."""
    sent = {}

    def fake_sort(q, cands):
        sent["cands"] = [cand["title"] for cand in cands]
        if verdict is None:
            return None
        by_title = {cand["title"]: cand["id"] for cand in cands}
        return {"song": "x", "kinds": {by_title[t]: kind for t, kind in verdict.items() if t in by_title}}

    sources.search_youtube = lambda q, n=10: [dict(x) for x in yts]
    sources.search_rutube = lambda q: ([dict(x) for x in rus], {x["id"]: "0" * 32 for x in rus})
    sources.youtube_blocked = lambda: blocked
    sources.embeddable = lambda vid: (embed or {}).get(vid)
    sources.llm_sort = fake_sort
    remembered.clear()
    res = sources.search_all(q, direct_ok)
    if any("rank" in it for it in res):
        entorses.append("le rang interne est parti vers les téléphones")
    if len({it["id"] for it in res}) != len(res):
        entorses.append("un résultat en double")
    if remembered != [[it["id"] for it in res if it["src"] == "rutube"]]:
        entorses.append("références Rutube retenues ≠ résultats rendus")
    order.sent = sent.get("cands")
    return [("✓" if it["cached"] else "") + ("B" if it.get("blocked") else "D" if it.get("direct") else "") + it["title"] for it in res]


c.titre("2. fusion des deux sources, tri par règles")
Y = [yt(1), yt(2, cached=True), yt(3)]
R = [ru(1, 0), ru(2, 0), ru(3, 1), ru(5, 1, cached=True), ru(4, 3)]  # search_rutube rend déjà trié par rang
check("YouTube libre : PC, puis alternance Rutube / YouTube, Rutube en premier, hors sujet à la fin",
      order(Y, R), ["✓ru5", "✓yt2", "ru1", "yt1", "ru2", "yt3", "ru3", "ru4"])
check("YouTube bloqué, sans écran : PC, tout Rutube de la chanson, reste, YouTube injouable à la fin",
      order(Y, R, blocked=True), ["✓ru5", "✓yt2", "ru1", "ru2", "ru3", "ru4", "Byt1", "Byt3"])
check("YouTube bloqué, écran branché : la lecture directe passe après Rutube de la chanson, avant le reste",
      order(Y, R, blocked=True, direct_ok=True, embed={"YT000000001": True, "YT000000003": False}),
      ["✓ru5", "✓yt2", "ru1", "ru2", "ru3", "Dyt1", "ru4", "Byt3"])
check("Rutube hors sujet mais déjà sur le PC : reste à la fin",
      order(Y, R + [ru(6, 3, cached=True)]), ["✓ru5", "✓yt2", "ru1", "yt1", "ru2", "yt3", "ru3", "ru4", "✓ru6"])
check("Rutube en panne : YouTube seul", order(Y, []), ["✓yt2", "yt1", "yt3"])
check("YouTube en panne : Rutube seul", order([], R), ["✓ru5", "ru1", "ru2", "ru3", "ru4"])
check("à rang égal, Rutube d'abord", order([yt(1)], [ru(1, 1), ru(2, 3)]), ["ru1", "yt1", "ru2"])
check("plus de YouTube que de Rutube : la fin de YouTube suit, puis le hors-sujet",
      order([yt(1), yt(2), yt(3), yt(4)], [ru(1, 0), ru(2, 3)]), ["ru1", "yt1", "yt2", "yt3", "yt4", "ru2"])
check("recherche « karaoké » : les clips Rutube de la chanson (rang 2) passent après YouTube, avant le hors-sujet",
      order([yt(1), yt(2)], [ru(1, 0), ru(2, 2), ru(3, 3)]), ["ru1", "yt1", "yt2", "ru2", "ru3"])
check("recherche « karaoké », YouTube bloqué, écran branché : karaokés Rutube, lecture directe, clips Rutube, reste, injouable",
      order([yt(1), yt(2)], [ru(1, 0), ru(2, 2), ru(3, 3)], blocked=True, direct_ok=True, embed={"YT000000001": True, "YT000000002": False}),
      ["ru1", "Dyt1", "ru2", "ru3", "Byt2"])
check("un clip Rutube de la chanson déjà sur le PC remonte en tête, même pour une recherche « karaoké »",
      order([yt(1)], [ru(1, 0), ru(2, 2, cached=True)]), ["✓ru2", "ru1", "yt1"])
check("sans Gemini, 8 résultats Rutube au plus",
      order([yt(1)], [ru(i, 1) for i in range(1, 13)]), ["ru1", "yt1"] + [f"ru{i}" for i in range(2, 9)])

T_Y = [yt(1, title="Земфира — Хочешь? (Official Video)", dur=222), yt(2, title="Земфира-Хочешь", dur=217)]
T_R = [ru(1, 0, title="Караоке Земфира - Хочешь", dur=202), ru(2, 1, title="Земфира - Хочешь", dur=216)]
check("même vidéo des deux côtés : seule celle de Rutube reste",
      order(T_Y, T_R), ["Караоке Земфира - Хочешь", "Земфира — Хочешь? (Official Video)", "Земфира - Хочешь"])
check("même vidéo, celle de YouTube déjà sur le PC : c'est elle qui reste",
      order([T_Y[0], dict(T_Y[1], cached=True)], T_R), ["✓Земфира-Хочешь", "Караоке Земфира - Хочешь", "Земфира — Хочешь? (Official Video)"])
check("même vidéo, les deux déjà sur le PC : celle de Rutube",
      order([T_Y[0], dict(T_Y[1], cached=True)], [T_R[0], dict(T_R[1], cached=True)]),
      ["✓Земфира - Хочешь", "Караоке Земфира - Хочешь", "Земфира — Хочешь? (Official Video)"])
check("même titre mais 10 s d'écart : deux vidéos différentes, les deux restent",
      order([yt(2, title="Земфира-Хочешь", dur=227)], T_R), ["Караоке Земфира - Хочешь", "Земфира-Хочешь", "Земфира - Хочешь"])
check("mêmes mots dans un autre ordre : deux vidéos différentes, les deux restent",
      order([yt(2, title="Хочешь - Земфира", dur=216)], T_R), ["Караоке Земфира - Хочешь", "Хочешь - Земфира", "Земфира - Хочешь"])
check("durée inconnue côté YouTube : pas de fusion",
      order([yt(2, title="Земфира-Хочешь", dur=None)], T_R), ["Караоке Земфира - Хочешь", "Земфира-Хочешь", "Земфира - Хочешь"])
check("jumelle d'un clip Rutube passé après YouTube (rang 2) : une seule fois, côté Rutube",
      order([T_Y[1]], [T_R[0], dict(T_R[1], rank=2)]), ["Караоке Земфира - Хочешь", "Земфира - Хочешь"])
check("jumelle d'un résultat Rutube hors sujet : pas de fusion (le hors-sujet ne chasse rien)",
      order([yt(2, title="Земфира-Хочешь", dur=217)], [ru(2, 3, title="Земфира - Хочешь", dur=216)]), ["Земфира-Хочешь", "Земфира - Хочешь"])
check("YouTube bloqué : la jumelle YouTube injouable disparaît au profit de Rutube",
      order(T_Y, T_R, blocked=True), ["Караоке Земфира - Хочешь", "Земфира - Хочешь", "BЗемфира — Хочешь? (Official Video)"])
sources.search_youtube = sources.search_rutube = lambda *a, **k: (_ for _ in ()).throw(OSError("panne simulée"))
try:
    sources.search_all("x")
    panne = "aucune erreur"
except RuntimeError as e:
    panne = str(e)
check("les deux sources en panne : la recherche échoue, et le dit", panne, "aucune source ne répond")

c.titre("3. le titre répond-il à la recherche (on_topic)")
for q, title, want in [("Кино Группа крови", "Караоке Виктор Цой - Группа крови", True), ("Любэ Конь", "Караоке ЛЮБЭ - Ты неси меня река", False),
                       ("Калинка караоке", "Караоке Баста - Сансара", False), ("celine dion pour que tu m'aimes encore", "Céline Dion Pour que tu m'aimes encore Karaoké", True),
                       ("Бременские музыканты", "По следам Бременских музыкантов", True), ("караоке", "Караоке Конь Любэ", False),
                       ("в лесу родилась елочка", "В лесу родилась ёлочка (караоке)", True), ("zemfira", "Земфира - Хочешь", False)]:
    check(f"on_topic({q!r}, {title!r}) = {want}", sources.on_topic(q, title), want)

c.titre("4. ordre quand Gemini a rendu son verdict (Gemini simulé)")
CY = [yt(1), yt(2), yt(3), yt(4)]
CR = [ru(2, 0), ru(1, 1), ru(4, 1), ru(3, 3), ru(5, 3)]
check("la version Rutube, puis celles de YouTube ; écartés : YouTube, puis Rutube « de la chanson » selon les règles ; "
      "le bruit Rutube (rang 3) n'est plus montré",
      order(CY, CR, verdict={"ru1": "original", "yt2": "original", "yt3": "original"}),
      ["ru1", "yt2", "yt3", "yt1", "yt4", "ru2", "ru4"])
check("Gemini reçoit Rutube (sans les vidéos trop longues) puis YouTube",
      (order(CY, CR + [ru(6, 3, dur=1500)], verdict={"ru1": "original"}), order.sent)[1],
      ["ru2", "ru1", "ru4", "ru3", "ru5", "yt1", "yt2", "yt3", "yt4"])
check("20 résultats Rutube au plus sont soumis à Gemini",
      (order([yt(1)], [ru(i, 1) for i in range(1, 31)], verdict={"ru1": "original"}), len(order.sent))[1], 21)
BIG_Y = [yt(1), yt(2), yt(3), yt(4)]
BIG_R = [ru(i, 1) for i in range(1, 8)]
BIG_V = {"ru1": "original", "ru2": "original", "ru3": "original", "ru4": "original", "yt1": "original",
         "ru5": "karaoke", "ru6": "karaoke", "yt2": "karaoke", "yt3": "live", "ru7": "cover"}
check("sans le mot « karaoké » : 3 versions d'origine (alternance, Rutube d'abord), 3 karaokés, le reste des deux, concerts, reprises, puis l'écarté",
      order(BIG_Y, BIG_R, verdict=BIG_V), ["ru1", "yt1", "ru2", "ru5", "yt2", "ru6", "ru3", "ru4", "yt3", "ru7", "yt4"])
check("avec le mot « karaoké » : karaokés d'abord (alternance, Rutube d'abord), puis versions d'origine, concerts, reprises",
      order(BIG_Y, BIG_R, verdict=BIG_V, q="x караоке"), ["ru5", "yt2", "ru6", "ru1", "yt1", "ru2", "ru3", "ru4", "yt3", "ru7", "yt4"])
check("dans chaque genre, chaque source garde son ordre, quel que soit l'ordre des verdicts",
      order(BIG_Y, BIG_R, verdict={"ru3": "original", "yt4": "original", "ru1": "original", "yt1": "original"}),
      ["ru1", "yt1", "ru3", "yt4", "yt2", "yt3", "ru2", "ru4", "ru5"])
check("beaucoup de versions d'origine sur Rutube : le karaoké Rutube reste sur le premier écran, 8 Rutube au plus",
      order([yt(1)], [ru(i, 1) for i in range(1, 12)], verdict={**{f"ru{i}": "original" for i in range(1, 11)}, "ru11": "karaoke", "yt1": "original"}),
      ["ru1", "yt1", "ru2", "ru11", "ru3", "ru4", "ru5", "ru6", "ru7"])
check("YouTube bloqué, sans écran : même mise en avant du karaoké côté Rutube, YouTube injouable à la fin",
      order([yt(1)], [ru(i, 1) for i in range(1, 7)], blocked=True,
            verdict={**{f"ru{i}": "original" for i in range(1, 6)}, "ru6": "karaoke", "yt1": "original"}),
      ["ru1", "ru2", "ru3", "ru6", "ru4", "ru5", "Byt1"])
check("déjà sur le PC : en tête parmi les vidéos retenues, pas parmi les écartées",
      order([yt(1, cached=True), yt(2), yt(3, cached=True)], [ru(1, 1), ru(2, 1, cached=True)],
            verdict={"ru1": "original", "yt2": "original", "yt1": "cover"}),
      ["✓yt1", "ru1", "yt2", "✓yt3", "✓ru2"])
check("YouTube bloqué, écran branché : Rutube retenu, lecture directe retenue, écartés (direct puis Rutube), injouable à la fin",
      order([yt(1), yt(2), yt(3)], [ru(1, 0), ru(2, 1), ru(3, 1)], blocked=True, direct_ok=True,
            embed={"YT000000001": True, "YT000000002": False, "YT000000003": True},
            verdict={"yt1": "original", "yt2": "original", "ru1": "karaoke", "ru2": "cover"}),
      ["ru1", "ru2", "Dyt1", "Dyt3", "ru3", "Byt2"])
check("même vidéo des deux côtés, retenue d'un seul côté par Gemini : une seule fois, celle de Rutube",
      order(T_Y, T_R, verdict={"Земфира-Хочешь": "original", "Земфира — Хочешь? (Official Video)": "original"}),
      ["Земфира - Хочешь", "Земфира — Хочешь? (Official Video)", "Караоке Земфира - Хочешь"])
check("même vidéo des deux côtés, celle de YouTube déjà sur le PC : c'est elle qui reste",
      order([T_Y[0], dict(T_Y[1], cached=True)], T_R, verdict={"Земфира - Хочешь": "original", "Караоке Земфира - Хочешь": "karaoke"}),
      ["✓Земфира-Хочешь", "Караоке Земфира - Хочешь", "Земфира — Хочешь? (Official Video)"])
check("plus de 8 vidéos Rutube retenues : 8 gardées, et pas de Rutube écarté en plus",
      order([yt(1)], [ru(i, 1) for i in range(1, 13)], verdict={**{f"ru{i}": "original" for i in range(1, 11)}, "yt1": "cover"}),
      ["ru1", "ru2", "ru3", "ru4", "ru5", "ru6", "ru7", "ru8", "yt1"])
check("3 Rutube écartés au plus après les retenus",
      order([yt(1), yt(2)], [ru(i, 1) for i in range(1, 9)], verdict={"ru8": "original", "yt2": "original"}),
      ["ru8", "yt2", "yt1", "ru1", "ru2", "ru3"])
check("Gemini ne retient aucun résultat de YouTube : il a compris autre chose, tri par règles",
      order(Y, R, verdict={"ru1": "live", "ru2": "live"}), ["✓ru5", "✓yt2", "ru1", "yt1", "ru2", "yt3", "ru3", "ru4"])
check("Gemini ne retient rien : tri par règles", order(Y, R, verdict={}), ["✓ru5", "✓yt2", "ru1", "yt1", "ru2", "yt3", "ru3", "ru4"])
check("Rutube en panne, Gemini trie YouTube seul", order([yt(1), yt(2), yt(3)], [], verdict={"yt2": "original"}), ["yt2", "yt1", "yt3"])
check("YouTube en panne, Gemini trie Rutube seul", order([], [ru(1, 1), ru(2, 1), ru(3, 3)], verdict={"ru2": "original"}), ["ru2", "ru1"])
check("dans tous les cas ci-dessus : pas de rang interne ni de doublon dans les résultats, et les références Rutube "
      "retenues sont celles des résultats rendus", entorses, [])

c.titre("5. llm_sort (clé factice, aucun appel)")
sources.llm_sort = real_llm_sort
C = [dict(ru(1, 1)), dict(yt(1))]
calls = []


def fake_ask(q, cands, wait=0.0, fail=False):
    calls.append(q)
    time.sleep(wait)
    if fail:
        raise OSError("HTTP Error 429")
    return {"song": "s", "kinds": {cands[0]["id"]: "original"}}


off = sources.LLM_OFF   # détourné : le fichier d'arrêt du dossier de travail
sources._llm_ask = fake_ask
check("sans clé : pas d'appel", (sources.llm_sort("a", C), sources.llm_enabled(), calls), (None, False, []))
sources.LLM_KEY = "factice"
check("avec clé : le verdict est rendu", (sources.llm_enabled(), sources.llm_sort("a", C)["kinds"]), (True, {C[0]["id"]: "original"}))
check("même recherche (casse, espaces), mêmes vidéos : réponse gardée, pas de nouvel appel", (sources.llm_sort("  A ", C)["song"], calls), ("s", ["a"]))
check("mêmes mots, autres vidéos : nouvel appel", (sources.llm_sort("a", C[:1])["song"], calls), ("s", ["a", "a"]))
off.write_text("x")
check("fichier d'arrêt présent : tri coupé, pas d'appel", (sources.llm_enabled(), sources.llm_sort("b", C), calls), (False, None, ["a", "a"]))
off.unlink()
sources._llm_ask = lambda q, cands: fake_ask(q, cands, fail=True)
check("échec de Gemini : None", sources.llm_sort("c", C), None)
sources._llm_ask = fake_ask
check("juste après un échec : pas d'appel (pause)", (sources.llm_sort("d", C), calls[-1]), (None, "c"))
check("pendant la pause, une réponse déjà gardée sert encore", sources.llm_sort("a", C)["song"], "s")
sources._llm_down_until = 0
sources.LLM_TIMEOUT = 0.2
sources._llm_ask = lambda q, cands: fake_ask(q, cands, wait=0.6)
t0 = time.time()
late = sources.llm_sort("e", C)
check("Gemini trop lent : None sans attendre la réponse", (late, time.time() - t0 < 0.45), (None, True))
time.sleep(0.7)
check("la réponse arrivée en retard sert à la recherche suivante, même pendant la pause", (sources.llm_sort("e", C) or {}).get("song"), "s")
sources._llm_down_until = 0
sources.LLM_TIMEOUT = 2.5

c.titre("6. ce qui part vers Gemini, ce qui en revient (appel simulé)")


class FakeGemini(FakeResponse):
    def __init__(self, answer):
        super().__init__({"candidates": [{"content": {"parts": [{"text": json.dumps(answer)}]}}]})


def parsed(answer):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"], seen["key"], seen["body"] = req.full_url, req.get_header("X-goog-api-key"), json.loads(req.data)
        return FakeGemini(answer)

    real = sources.urllib.request.urlopen
    sources.urllib.request.urlopen = fake_urlopen
    try:
        return real_ask("le coach", [dict(ru(1, 1)), dict(yt(1)), dict(yt(2, title="t" * 300, dur=None))]), seen
    finally:
        sources.urllib.request.urlopen = real


sources._llm_ask = real_ask
res, seen = parsed({"song": "Soprano - Le Coach", "videos": [
    {"i": 1, "k": "original"}, {"i": 0, "k": "cover"}, {"i": 1, "k": "karaoke"}, {"i": 7, "k": "original"}, {"i": -1, "k": "live"},
    {"i": "2", "k": "karaoke"}, {"i": True, "k": "live"}, "x", None, {"i": 2, "k": "bogus"}, {"k": "live"}, {"i": 2, "k": "other"}]})
check("réponse de Gemini : verdicts en double, hors limites, mal typés ou inconnus ignorés ; « other » n'est pas retenu",
      res, {"song": "Soprano - Le Coach", "kinds": {"YT000000001": "original", "RU000000001": "cover"}})
check("réponse de Gemini sans la liste attendue : rien de retenu", parsed({"song": 3})[0], {"song": "3", "kinds": {}})
sent = json.loads(seen["body"]["contents"][0]["parts"][0]["text"])
check("la clé part dans l'en-tête, pas dans l'adresse", (seen["key"], "factice" in seen["url"], "key" in seen["url"].lower()), ("factice", False, False))
check("envoyé à Gemini : la recherche et, par vidéo, source, titre (110 caractères), chaîne, durée — rien d'autre",
      (sent["search"], [sorted(cand) for cand in sent["candidates"]], len(sent["candidates"][2]["title"]), sent["candidates"][2]["sec"]),
      ("le coach", [["channel", "i", "sec", "src", "title"]] * 3, 110, 0))
check("la clé n'apparaît nulle part dans le journal de l'appli", [ln for ln in c.journal if "factice" in ln], [])

c.bilan()
