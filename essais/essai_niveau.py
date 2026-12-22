"""Le niveau sonore commun des chansons, sur des chansons fabriquées (8 s de mire et de sons de synthèse).

Vérifie processing.level_song et son usage par karaoke.py : la chanson qui joue n'est pas touchée ; une
chanson trop faible est remontée au niveau visé, crêtes tenues, image intacte, fichiers alignés à
l'échantillon près, même gain partout ; rien n'est refait ensuite ; des fichiers tenus par un lecteur sont
remplacés au passage suivant ; une chanson déjà au niveau n'est pas réencodée ; dans la file (vrai
`downloader`, vrai `level_restored`, vrai `leveller`, fausse salle) ; la voix gardée pour l'alignement mot à
mot ; la remise à niveau à partir des fichiers d'avant ; « niveau = 0 » qui coupe tout.
"""

import asyncio
import contextlib
import json
import shutil
import struct
import subprocess
import sys
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import numpy as np  # noqa: E402

c.exiger_ffmpeg()
K = c.appli("karaoke")
P = c.appli("processing")
VISE = P.LEVEL_TARGET
D = 8.0
Q, S, A = "essaiNiv0Q1", "essaiNiv0S1", "essaiNiv0A1"   # traitée et trop faible ; traitée et au niveau ; gardée telle quelle, trop forte
MID = f".v{K.MID_PCT}.mp4"
PARTS = (MID, ".kara.mp4", ".mp4", ".kara.m4a", ".voice.m4a", ".m4a")
PAROLES = {"found": True, "artist": "Artiste d'essai", "track": "Chanson d'essai", "offset": 0.0, "sure": True, "rev": "essai",
           "lines": [{"t": 0.6, "end": 1.9, "text": "premiere ligne inventee"}, {"t": 3.1, "end": 4.4, "text": "deuxieme ligne inventee"},
                     {"t": 5.6, "end": 6.9, "text": "troisieme ligne inventee"}]}


def video_md5(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
                          capture_output=True, text=True).stdout.strip()


def atoms(path):
    out = []
    with open(path, "rb") as f:
        while len(out) < 8:
            h = f.read(8)
            if len(h) < 8:
                break
            size, typ = struct.unpack(">I4s", h)
            out.append(typ.decode("latin1"))
            if size == 1:
                size = struct.unpack(">Q", f.read(8))[0]
                f.seek(size - 16, 1)
            elif size == 0:
                break
            else:
                f.seek(size - 8, 1)
    return out


def lag(a, b):
    """Décalage (échantillons) de b par rapport à a, sur 6 s au milieu."""
    n = 1 << 18
    m = max(0, len(a) // 2 - n // 2)
    x, y = a[m:m + n], b[m:m + n]
    r = np.fft.irfft(np.fft.rfft(y, 2 * n) * np.conj(np.fft.rfft(x, 2 * n)))
    k = int(np.argmax(r))
    return k if k < n else k - 2 * n


def fit(a, b):
    """(gain en dB de b par rapport à a, rapport signal sur écart en dB)."""
    n = min(a.shape[-1], b.shape[-1])
    a, b = a[..., :n].astype(np.float64), b[..., :n].astype(np.float64)
    g = float((a * b).sum() / max((a * a).sum(), 1e-12))
    err = float(((b - g * a) ** 2).sum())
    return 20 * np.log10(max(abs(g), 1e-9)), 10 * np.log10(((g * a) ** 2).sum() / max(err, 1e-12))


def marque(cache, vid) -> dict:
    try:
        return json.loads((cache / f"{vid}.niveau.json").read_text(encoding="utf-8"))
    except OSError:
        return {}


def ref_level(cache, vid):
    f = next(cache / f"{vid}{p}" for p in (MID, ".kara.mp4", ".mp4") if (cache / f"{vid}{p}").exists())
    return P.loudness(f)[0]


def coups(amplitude: float):
    """Deux pointes très brèves (6 ms à 1 kHz), l'une sous la voix, l'autre non : de quoi faire travailler le
    limiteur d'une chanson remontée sans peser dans sa sonie (quatre pointes de 20 ms en portaient 1,2 dB, que
    le limiteur reprenait : la chanson finissait à -16,8 LUFS pour -16 visés, le gain étant calculé avant lui)."""
    n, m = int(D * c.SR), int(0.006 * c.SR)
    un = amplitude * (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(m) / m)) * np.sin(2 * np.pi * 1000 * np.arange(m) / c.SR)
    out = np.zeros(n, np.float32)
    for t in (3.6, 5.0):
        out[int(t * c.SR): int(t * c.SR) + m] += un
    return np.stack([out, out])


def copie(nom: str, *vids: str, paroles: bool = True) -> Path:
    """Un cache d'essai `nom` avec les chansons demandées, telles qu'avant toute mise à niveau."""
    d = c.TRAVAIL / nom
    d.mkdir(exist_ok=True)
    for vid in vids:
        for f in d.glob(f"{vid}*"):
            f.unlink()
        for f in MODELES.glob(f"{vid}*"):
            if paroles or not f.name.endswith(".lyrics.json"):
                shutil.copy2(f, d / f.name)
    return d


@contextlib.contextmanager
def sans_attente():
    """Le temps de l'essai, processing ne patiente pas (3 s devant un fichier tenu par un lecteur)."""
    vrai = P.time
    P.time = types.SimpleNamespace(**{k: getattr(vrai, k) for k in dir(vrai) if not k.startswith("_")})
    P.time.sleep = lambda s: None
    try:
        yield
    finally:
        P.time = vrai


tardives = []   # mises en place qu'il a fallu attendre : le compte rendu de l'appli n'est alors plus celui du réencodage


def niveler(vid, *args) -> str:
    """karaoke.level_song. Un antivirus regarde volontiers un fichier qui vient d'être écrit : s'il le tient plus
    longtemps que l'appli ne patiente, les fichiers réencodés sont mis en place à l'appel suivant."""
    said = K.level_song(vid, *args)
    for _ in range(8):
        if "pas encore" not in said:
            break
        tardives.append(vid)
        time.sleep(1)
        said = K.level_song(vid, *args)
    return said


def dit(said: str, attendu: str) -> bool:
    """Le compte rendu de l'appli porte-t-il `attendu` ? (Non vérifiable quand la mise en place a dû attendre.)"""
    return attendu in said or bool(tardives)


# ---------- les chansons d'essai ----------
t_debut = time.monotonic()
MODELES = c.TRAVAIL / "modeles"
MODELES.mkdir()
fond, chant = c.accompagnement(D, 1.0), c.voix(D, niveau=0.6)
c.clip(MODELES / "mesure.mp4", 0.1 * (fond + P.MID_VOICE * chant))
nominal = P.loudness(MODELES / "mesure.mp4")[0] + 20.0    # sonie du mélange joué par défaut, à l'échelle 1
(MODELES / "mesure.mp4").unlink()
k16 = 10 ** ((VISE - nominal) / 20)                       # échelle à laquelle ce mélange est au niveau visé
bas = 10 ** (-10 / 20)
c.chanson(Q, cache=MODELES, fond=bas * (k16 * fond + coups(1.6)), chant=bas * k16 * chant)   # 10 dB trop bas, avec des pointes
c.chanson(S, cache=MODELES, fond=k16 * fond, chant=k16 * chant)                               # au niveau visé
c.chanson(A, cache=MODELES, fond=1.5 * k16 * fond, chant=np.zeros_like(chant), traitee=False)   # trop forte, sans version karaoké
K.CACHE = MODELES
for vid in (Q, S, A):
    K.ensure_audio_extras(vid)
(MODELES / f"{Q}.lyrics.json").write_text(json.dumps(PAROLES, ensure_ascii=False), encoding="utf-8")
(MODELES / f"{S}.lyrics.json").write_text(json.dumps({"found": False, "lines": [], "offset": 0.0}), encoding="utf-8")
c.note(f"trois chansons fabriquées en {time.monotonic() - t_debut:.0f} s ; niveau visé {VISE} LUFS")

# ---------- 1. une chanson traitée, trop faible ----------
c.titre("1. chanson traitée et trop faible : remontée au niveau visé")
a = copie("a", Q, S, paroles=False)
K.CACHE = a
parts = [p for p in PARTS if (a / f"{Q}{p}").exists()]
c.verifier(len(parts) == 6 and (a / f"{Q}.jpg").exists(), "la chanson d'essai a ses six fichiers de son et son image fixe", parts)
before = {p: P.loudness(a / f"{Q}{p}") for p in parts}
wav0 = {p: P.decode_audio(a / f"{Q}{p}") for p in parts}
md5 = {p: video_md5(a / f"{Q}{p}") for p in parts if p.endswith(".mp4")}
size0 = {p: (a / f"{Q}{p}").stat().st_size for p in parts}
said = P.level_song(a, Q, in_use=lambda: True)
c.verifier("lecture" in said and not (a / f"{Q}.niveau.json").exists() and all((a / f"{Q}{p}").stat().st_size == size0[p] for p in parts),
           f"chanson en cours de lecture : rien n'est touché (« {said} »)")
started = []
said = niveler(Q, None, lambda: started.append(1))
state = marque(a, Q)
gain = state.get("gain", 0.0)
after = {p: P.loudness(a / f"{Q}{p}") for p in parts}
c.verifier("pending" not in state and state.get("ref") == MID and state.get("target") == VISE and state.get("enc") == P.LEVEL_ENC
           and state.get("total") == gain and state.get("lufs") == before[MID][0],
           "marque écrite : fichier mesuré, niveau visé, sonie d'avant, gain, réglage de l'encodeur ; rien en attente", state)
c.verifier(gain == round(VISE - before[MID][0], 1) and 5 < gain <= P.LEVEL_UP, f"gain appliqué = écart au niveau visé ({gain:+.1f} dB)", (said, before[MID]))
c.verifier(bool(started), "le début du réencodage est annoncé (étape montrée aux téléphones)")
c.verifier(abs(after[MID][0] - VISE) <= 0.5, f"fichier joué par défaut à {after[MID][0]:.1f} LUFS (visé {VISE})")
pire = max(after[p][1] for p in parts)
c.verifier(pire <= 0.5 and before[".mp4"][1] + gain > 1.0,
           f"crêtes tenues par le limiteur : {pire:+.1f} dBFS vrais au plus, là où le gain seul portait le clip à {before['.mp4'][1] + gain:+.1f}")
c.verifier(not list(a.glob("*.niv.tmp.*")) and not list(a.glob("*.tmp")), "aucun fichier de travail laissé")
c.verifier(all(video_md5(a / f"{Q}{p}") == md5[p] for p in md5) and len(md5) == 3, "image intacte, au paquet près (3 vidéos)")
c.verifier(all(K.tv_ready(a / f"{Q}{p}") for p in md5), "vidéos toujours au format de la TV (h264 1280 720)")
heads = {p: atoms(a / f"{Q}{p}") for p in parts}
c.verifier(all("moov" in h and "mdat" in h and h.index("moov") < h.index("mdat") for h in heads.values()),
           "index en tête de chaque fichier (lecture en continu)", heads)
wav1 = {p: P.decode_audio(a / f"{Q}{p}") for p in parts}
c.verifier(all(abs(wav1[p].shape[1] - wav0[p].shape[1]) <= 0.1 * c.SR for p in parts), "durées inchangées")
lags = {p: lag(wav0[p].mean(0), wav1[p].mean(0)) for p in parts}
c.verifier(all(v == 0 for v in lags.values()), "son aligné à l'échantillon près avec l'ancien fichier, pour les six", lags)
fits = {p: fit(wav0[p], wav1[p]) for p in parts}
c.verifier(all(abs(g - gain) <= 1.5 for g, _ in fits.values()),
           "même gain sur tous les fichiers (à 1,5 dB près : le limiteur)", {p: round(g, 2) for p, (g, _) in fits.items()})
n = min(w.shape[1] for w in (wav0[".mp4"], wav0[".kara.mp4"], wav1[".mp4"], wav1[".kara.mp4"]))
g, s = fit(wav0[".mp4"][:, :n] - wav0[".kara.mp4"][:, :n], wav1[".mp4"][:, :n] - wav1[".kara.mp4"][:, :n])
c.verifier(abs(g - gain) <= 1.5 and s >= 12, f"voix seule (clip − karaoké) retrouvée après coup : {g:+.2f} dB, fidélité {s:.0f} dB")
del wav1
times = {p: (a / f"{Q}{p}").stat().st_mtime for p in parts}
c.verifier(len(set(times.values())) == 1, "même date sur tous les fichiers de la chanson")
t0 = time.monotonic()
said = P.level_song(a, Q)
K.ensure_audio_extras(Q)
c.verifier(said == "déjà fait" and {p: (a / f"{Q}{p}").stat().st_mtime for p in parts} == times,
           f"deuxième passage : « {said} », aucun fichier refait, ni par la mise à niveau ni par les fichiers annexes ({time.monotonic() - t0:.2f} s)")

c.titre("2. fichiers tenus par un lecteur")
b = copie("b", Q, paroles=False)
free = P._free
P._free = lambda path: False
with sans_attente():
    said = P.level_song(b, Q)
st = marque(b, Q)
c.verifier("pas encore" in said and len(st.get("pending", [])) == len(parts)
           and all((b / f"{Q}{p}").stat().st_size == size0[p] for p in parts) and len(list(b.glob("*.niv.tmp.*"))) == len(parts),
           f"rien n'est remplacé, les {len(parts)} fichiers réencodés attendent (« {said} »)", st)
P._free = free
said = P.level_song(b, Q, in_use=lambda: True)
c.verifier("pas encore" in said and len(marque(b, Q).get("pending", [])) == len(parts), "la chanson joue entre-temps : toujours rien de remplacé")
said = P.level_song(b, Q)
for _ in range(8):   # un antivirus peut tenir un instant les fichiers tout juste écrits
    if "pas encore" not in said:
        break
    time.sleep(1)
    said = P.level_song(b, Q)
st = marque(b, Q)
niveau_b = P.loudness(b / f"{Q}{MID}")[0]
c.verifier(said == "déjà fait" and "pending" not in st and not list(b.glob("*.niv.tmp.*")) and abs(niveau_b - VISE) <= 0.5,
           f"passage suivant : fichiers mis en place sans nouveau calcul, {niveau_b:.1f} LUFS", (said, st))

c.titre("3. chanson déjà au niveau")
size_s = {p: (a / f"{S}{p}").stat().st_size for p in PARTS}
niveau_s = ref_level(a, S)
started.clear()
said = niveler(S, None, lambda: started.append(1))
st = marque(a, S)
c.verifier(abs(niveau_s - VISE) < P.LEVEL_STEP and dit(said, "déjà au niveau") and not started
           and all((a / f"{S}{p}").stat().st_size == size_s[p] for p in PARTS),
           f"à {niveau_s:.1f} LUFS : aucun fichier réencodé (« {said} »)")
c.verifier(st.get("gain") == 0.0 and st.get("total") == 0.0 and "enc" not in st and st.get("ref") == MID, "marque écrite quand même : on n'y revient pas", st)
c.verifier(K.unlevelled_cache() == [], "plus rien à mettre à niveau dans ce cache")


# ---------- 4. dans la file de l'appli ----------
class Salle:
    """Ce que le downloader et le leveller demandent à la salle, sans écran ni relais."""

    def __init__(self):
        self.queue, self.now, self.resumed = [], None, None
        self.wake_downloader, self.wake_separator, self.wake_refiner = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.wake_hearer = asyncio.Event()   # paroles à l'oreille remises à plus tard (karaoke.hearer)
        self.steps, self.dropped = [], []

    async def broadcast(self):
        for it in self.queue:
            s = (it["id"], it.get("status"), it.get("step"))
            if not self.steps or self.steps[-1] != s:
                self.steps.append(s)

    async def maybe_start(self):
        pass

    async def to_singer(self, item, msg):
        pass

    async def drop(self, item, why, *more):
        self.dropped.append((item["id"], why))
        self.queue.remove(item)


def item(qid, vid, mode, title):
    return {"qid": qid, "id": vid, "title": title, "by": "essai", "uid": "u", "mode": mode, "status": "preparing",
            "stage": "download", "step": None, "duration": 8}


async def telecharger(salle, delai: float) -> float:
    task = asyncio.create_task(K.downloader(salle))
    salle.wake_downloader.set()
    t0 = time.monotonic()
    await c.jusqu_a(lambda: all(it["status"] == "ready" for it in salle.queue) or salle.dropped, delai, 0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return time.monotonic() - t0


async def file_d_attente() -> None:
    c.titre("4. dans la file : le vrai downloader, une fausse salle")
    f = copie("file", Q, S, A)
    K.CACHE = f
    before = {v: ref_level(f, v) for v in (Q, S, A)}
    salle = Salle()
    salle.queue += [item(1, Q, "kara", "chanson traitée à remonter"), item(2, S, "kara", "chanson traitée déjà au niveau"),
                    item(3, A, "asis", "Караоке gardé tel quel")]
    took = await telecharger(salle, 120)
    c.verifier(len(salle.queue) == 3 and not salle.dropped and all(it["status"] == "ready" for it in salle.queue),
               f"les trois chansons du cache sont prêtes en {took:.0f} s, aucune écartée", (salle.dropped, salle.steps))
    after = {v: ref_level(f, v) for v in (Q, S, A)}
    c.verifier(abs(after[Q] - VISE) <= 0.5 and abs(after[A] - VISE) <= 0.5 and before[A] > VISE + 1,
               f"chanson remontée ({before[Q]:.1f} → {after[Q]:.1f} LUFS) et karaoké gardé tel quel, baissé ({before[A]:.1f} → {after[A]:.1f})")
    c.verifier(after[S] == before[S], "chanson déjà au niveau : laissée telle quelle")
    c.verifier(any(s[0] == Q and s[2] == "mise à niveau du son" for s in salle.steps), "l'étape « mise à niveau du son » est annoncée", salle.steps)
    c.verifier(all((f / f"{v}.niveau.json").exists() for v in (Q, S, A)) and not list(f.glob("*.niv.tmp.*")), "trois marques, aucun fichier de travail")
    c.verifier(salle.queue[0].get("lyrics", {}).get("found") is True and marque(f, A).get("ref") == ".mp4",
               "la chanson traitée garde ses paroles ; le karaoké gardé tel quel est mesuré sur son clip")

    salle2 = Salle()
    salle2.queue += [item(4, Q, "kara", "encore"), item(5, A, "asis", "Караоке encore")]
    stamp = {x.name: x.stat().st_mtime for x in f.iterdir()}
    took = await telecharger(salle2, 60)
    c.verifier(all(it["status"] == "ready" for it in salle2.queue) and {x.name: x.stat().st_mtime for x in f.iterdir()} == stamp
               and not any(s[2] == "mise à niveau du son" for s in salle2.steps), f"ajoutées de nouveau : prêtes en {took:.1f} s, aucun fichier touché")

    c.titre("5. file reprise au démarrage, puis passage du cache (vrais level_restored et leveller)")
    copie("file", Q, A)
    salle3 = Salle()
    qa, qb = item(6, Q, "kara", "jouait à l'arrêt"), item(7, A, "asis", "Караоке prête")
    qa.update(status="ready", stage="ready")
    qb.update(status="ready", stage="ready")
    salle3.queue += [qa, qb]
    salle3.resumed = Q
    await K.level_restored(salle3)
    c.verifier(not (f / f"{Q}.niveau.json").exists() and ref_level(f, Q) == before[Q], "reprise : la chanson qui jouait à l'arrêt n'est ni mesurée ni touchée")
    c.verifier(abs(ref_level(f, A) - VISE) <= 0.5, "reprise : la chanson prête suivante passe au niveau")
    salle3.resumed, salle3.now = None, qa
    salle3.queue.remove(qa)
    await K.level_restored(salle3)
    K.level_song(Q, salle3)
    c.verifier(not (f / f"{Q}.niveau.json").exists(), "chanson en cours de lecture : pas touchée non plus")
    K.LEVEL_START, K.LEVEL_RETRY = 0, 0.01
    c.verifier(K.unlevelled_cache() == [Q], "le cache a une chanson à mettre à niveau : celle qui joue", K.unlevelled_cache())
    await asyncio.wait_for(K.leveller(salle3), 60)
    c.verifier(not (f / f"{Q}.niveau.json").exists() and any("restent " + Q in ln for ln in c.journal),
               "passage du cache pendant qu'elle joue : laissée de côté après plusieurs essais, et c'est noté au journal")
    salle3.now = None
    await asyncio.wait_for(K.leveller(salle3), 60)
    c.verifier(abs(ref_level(f, Q) - VISE) <= 0.5 and K.unlevelled_cache() == [], "passage du cache une fois la chanson finie : elle est au niveau, plus rien à faire")

    c.titre("6. la voix gardée pour l'alignement mot à mot")
    keep, lyr = f / f"{Q}.lyrics.voice.npy", f / f"{Q}.lyrics.json"
    avant = P.vocals_16k(MODELES / f"{Q}.mp4", MODELES / f"{Q}.kara.mp4")
    gardee = np.load(keep).astype(np.float32) if keep.exists() else np.zeros(1, np.float32)
    g, s = fit(avant, gardee)
    apres = P.vocals_16k(f / f"{Q}.mp4", f / f"{Q}.kara.mp4")
    c.verifier(keep.exists() and len(gardee) == len(avant) and abs(g) < 0.1 and s > 40,
               f"avant le réencodage, la voix seule (16 kHz) est gardée telle que le modèle l'aurait entendue (fidélité {s:.0f} dB ; "
               f"celle des fichiers réencodés : {fit(avant, apres / 10 ** (marque(f, Q).get('gain', 0) / 20))[1]:.0f} dB)")
    recu = {}

    def faux_modele(wav, threads, stop=None, span=None):
        recu.update(wav=wav.copy(), span=span, threads=threads)
        total = (len(wav) - P.WORD_WIN) // P.WORD_STRIDE + 1
        out = np.full((total, len(P.WORD_LABELS)), -30.0, np.float16)   # le modèle n'entend rien
        out[:, 0] = 0
        return out

    P.word_emissions = faux_modele
    lyrics = P.word_align(f / f"{Q}.mp4", f / f"{Q}.kara.mp4", lyr, 2)
    c.verifier(lyrics is not None and "wav" in recu and np.array_equal(recu["wav"], gardee) and recu["span"] is not None,
               "l'alignement mot à mot écoute la voix gardée, pas les fichiers réencodés (faux modèle : aucun calcul)")
    c.verifier(not keep.exists() and lyr.with_suffix(".emis.npy").exists() and (lyrics or {}).get("words") == [0, 3],
               "puis il l'efface, garde ce que le modèle a entendu et note son passage dans les paroles", lyrics)


asyncio.run(file_d_attente())

# ---------- 7. remise à niveau à partir des fichiers d'avant ----------
c.titre("7. chanson réencodée avec un ancien réglage, fichiers d'avant gardés")
K.CACHE = a
P.LEVEL_SOURCES.mkdir(parents=True)
for p in PARTS:
    shutil.copy2(MODELES / f"{Q}{p}", P.LEVEL_SOURCES / f"{Q}{p}")
st = marque(a, Q)
(a / f"{Q}.niveau.json").write_text(json.dumps({**st, "enc": "ancien réglage"}), encoding="utf-8")
c.verifier(P.level_stale(a, Q, marque(a, Q)) and K.unlevelled_cache() == [Q], "elle est à refaire, et le passage du cache la voit")
c.verifier(P.level_song(a, Q) == "déjà fait", "à l'ajout d'une chanson (sans `redo`) : on ne la refait pas, ce serait faire attendre")
said = niveler(Q, None, lambda: None, True)
st = marque(a, Q)
niveau_a = ref_level(a, Q)
c.verifier(dit(said, "refaits depuis ceux d'avant") and st.get("enc") == P.LEVEL_ENC and st.get("total") == st.get("gain") == gain
           and abs(niveau_a - VISE) <= 0.5 and K.unlevelled_cache() == [],
           f"au passage du cache : refaite depuis ses fichiers d'avant, un seul réencodage ({niveau_a:.1f} LUFS)", (said, st))
P.TUNING_FILE.write_text(f"niveau = {before[MID][0]}\n", encoding="utf-8")
said = niveler(Q)
st = marque(a, Q)
g, s = fit(wav0[".mp4"], P.decode_audio(a / f"{Q}.mp4"))
c.verifier(dit(said, "remis tels qu'avant") and st.get("total") == 0.0 and "enc" not in st and abs(g) < 0.01 and s > 80,
           f"niveau visé = celui des fichiers d'avant : ils sont remis tels quels, sans réencodage (fidélité {s:.0f} dB)", (said, st))
P.TUNING_FILE.unlink()
said = niveler(Q)
st = marque(a, Q)
c.verifier(st.get("total") == gain and abs(ref_level(a, Q) - VISE) <= 0.5, "retour au niveau visé habituel : remontée de nouveau", (said, st))
(a / f"{Q}.niveau.json").write_text(json.dumps({**st, "enc": "ancien réglage", "lufs": st["lufs"] + 2}), encoding="utf-8")
said = niveler(Q, None, lambda: None, True)
st = marque(a, Q)
c.verifier("non reconnus" in said and st.get("origine") == "non reconnue" and not P.level_stale(a, Q, st) and K.unlevelled_cache() == [],
           "fichiers d'avant dont la sonie n'est pas celle notée : récusés, la chanson est laissée telle quelle et on n'y revient pas", (said, st))
P.TUNING_FILE.write_text("niveau = -20\n", encoding="utf-8")
c.verifier(K.unlevelled_cache() == [Q, S], "autre niveau visé dans calcul.txt : tout le cache est à refaire", K.unlevelled_cache())
depart = ref_level(a, Q)
said = niveler(Q)
st = marque(a, Q)
niveau_a = ref_level(a, Q)
c.verifier(abs(niveau_a + 20) <= 0.5 and st.get("target") == -20.0 and st.get("gain") == round(-20 - depart, 1)
           and st.get("total") == round(gain + st.get("gain", 0), 1),
           f"chanson amenée à -20 LUFS depuis ses fichiers du cache ({niveau_a:.1f}), le gain total depuis l'origine est tenu à jour", (said, st))

c.titre("8. « niveau = 0 » coupe tout")
P.TUNING_FILE.write_text("niveau = 0\n", encoding="utf-8")
c.verifier(P.level_song(a, S) == "coupé" and K.level_song(S) == "coupé" and K.unlevelled_cache() == [], "rien n'est fait, rien n'est à faire")
P.TUNING_FILE.unlink()
if tardives:
    c.note(f"mise en place attendue pour {sorted(set(tardives))} (fichiers tenus un instant par un autre programme) : "
           "le libellé du compte rendu de l'appli n'a pas pu être vérifié pour ces passages")

c.bilan()
