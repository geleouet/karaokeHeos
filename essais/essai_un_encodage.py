"""Un seul encodage : les fichiers d'une chanson traitée sont écrits d'emblée au niveau sonore commun (level_first).

La version karaoké d'un clip, le clip à 35 % de voix et la voix seule ne sont plus encodés puis réencodés.
Vérifie sur des sons fabriqués : le niveau obtenu, le calage à l'échantillon près des fichiers entre eux, la
marque {id}.niveau.json, que la suite de la préparation ne refait rien, les replis (mise à niveau coupée,
échec en cours de route), et que le résultat vaut au moins celui du chemin d'avant. Aucun passage de Demucs :
la « séparation » est donnée par l'essai (une quinzaine de passages de ffmpeg sur 20 s de son).
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c  # noqa: E402

CLASSE = "rapide"

c.exiger_ffmpeg()
import numpy as np  # noqa: E402

P = c.appli("processing")
K = c.appli("karaoke")
SR, CACHE = c.SR, c.CACHE
MID = f".v{round(P.MID_VOICE * 100)}.mp4"
PART = (P.MID_VOICE - P.GUIDE_VOICE) / (1 - P.GUIDE_VOICE)


def decalage(a: np.ndarray, b: np.ndarray, portee: int = 64) -> int:
    """De combien d'échantillons `b` est en retard sur `a` (0 : calés), cherché sur 4 s du milieu."""
    a, b = a.mean(0).astype(np.float64), b.mean(0).astype(np.float64)
    n = min(len(a), len(b))
    lo, m = n // 4, min(n // 2, 4 * SR)
    x = a[lo:lo + m]
    return max(range(-portee, portee + 1), key=lambda k: float(np.dot(x, b[lo + k:lo + k + m])))


def fidelite(ref: np.ndarray, son: np.ndarray) -> float:
    """Rapport (dB) entre le son attendu et ce qui en sépare le son obtenu ; plus c'est haut, plus c'est fidèle."""
    n = min(ref.shape[1], son.shape[1])
    lo = SR // 2   # hors des toutes premières et dernières tranches de l'encodeur
    r, s = ref[:, lo:n - lo].astype(np.float64), son[:, lo:n - lo].astype(np.float64)
    return float(10 * np.log10((r ** 2).sum() / max(((r - s) ** 2).sum(), 1e-30)))


def matiere(vid: str, niveau: float, duree: float = 20.0):
    """Un clip d'essai dans le cache, et ce que l'appli en a en mémoire après la séparation : le son du clip
    décodé, la « voix » et l'« accompagnement » (ceux dont le clip est fait, coupés à la même longueur)."""
    fond, chant = c.accompagnement(duree, niveau), c.voix(duree, niveau=1.25 * niveau)
    c.clip(CACHE / f"{vid}.mp4", fond + chant)
    wav = P.decode_audio(CACHE / f"{vid}.mp4")
    n = min(wav.shape[1], fond.shape[1])
    vocals, accomp = np.zeros_like(wav), np.zeros_like(wav)
    vocals[:, :n], accomp[:, :n] = chant[:, :n], fond[:, :n]
    return wav, vocals, accomp


def restes(vid: str) -> list[str]:
    return sorted(p.name for p in CACHE.glob(f"{vid}*.tmp*"))


def marque(vid: str) -> dict:
    return json.loads((CACHE / f"{vid}.niveau.json").read_text(encoding="utf-8"))


def un_cas(vid: str, niveau: float, sens: str) -> None:
    wav, vocals, accomp = matiere(vid, niveau)
    kara = accomp + P.GUIDE_VOICE * vocals
    mix = kara + PART * (wav - kara)
    avant, _ = P.loudness_pcm(mix)
    clip_avant, _ = P.loudness(CACHE / f"{vid}.mp4")
    dit = P.level_first(CACHE / f"{vid}.mp4", wav, kara.copy(), CACHE / f"{vid}.kara.mp4", CACHE / f"{vid}.lyrics.json")
    m = marque(vid)
    gain = m["gain"]
    c.verifier(dit is not None and "premier encodage" in dit, f"{sens} : fait dès le premier encodage", dit)
    c.verifier((gain > 0) if sens == "chanson faible" else (gain < 0), f"{sens} : gain de {gain:+.1f} dB dans le bon sens")
    c.verifier(all((CACHE / f"{vid}{p}").exists() for p in (MID, ".kara.mp4", ".voice.m4a")) and not restes(vid),
               "les trois fichiers sont en place, sans fichier de travail oublié", restes(vid))
    c.verifier(m["ref"] == MID and m["target"] == P.LEVEL_TARGET and m["total"] == gain and m.get("enc") == P.LEVEL_ENC
               and "pending" not in m and abs(m["lufs"] - avant) < 0.05, "marque du niveau comme celle de level_song", m)
    obtenu, crete = P.loudness(CACHE / f"{vid}{MID}")
    c.verifier(abs(obtenu - P.LEVEL_TARGET) <= 0.5, f"fichier joué par défaut à {obtenu:.1f} LUFS (visé {P.LEVEL_TARGET:g})")
    c.verifier(crete <= 20 * np.log10(P.LEVEL_CEIL) + 1.0 or gain < 0, f"crêtes tenues ({crete:.1f} dBFS)")
    clip_apres, _ = P.loudness(CACHE / f"{vid}.mp4")
    c.verifier(abs(clip_apres - clip_avant - gain) <= 0.5, "le clip d'origine a reçu le même gain",
               f"{clip_avant:.1f} -> {clip_apres:.1f}")
    g = 10 ** (gain / 20)
    lus = {p: P.decode_audio(CACHE / f"{vid}{p}") for p in (MID, ".kara.mp4", ".voice.m4a", ".mp4")}
    attendus = {MID: g * mix, ".kara.mp4": g * kara, ".voice.m4a": g * (wav - kara), ".mp4": g * wav}
    ecarts = {p: decalage(attendus[p], lus[p]) for p in lus}
    c.verifier(not any(ecarts.values()), "les quatre fichiers sont calés à l'échantillon près sur le son calculé", ecarts)
    fid = {p: round(fidelite(attendus[p], lus[p]), 1) for p in lus}
    c.verifier(min(fid[MID], fid[".kara.mp4"]) >= 20, f"son fidèle au son calculé ({fid} dB)")
    n = min(a.shape[1] for a in lus.values())
    recompose = lus[".kara.mp4"][:, :n] + PART * lus[".voice.m4a"][:, :n]
    c.verifier(fidelite(lus[MID][:, :n], recompose) >= 15,
               "karaoké + voix seule redonne le clip à 35 % : le réglage de la voix garde son sens",
               f"{fidelite(lus[MID][:, :n], recompose):.1f} dB")
    voix = np.load(CACHE / f"{vid}.lyrics.voice.npy")
    c.verifier(voix.dtype == np.float16 and abs(len(voix) / (wav.shape[1] * P.WORD_SR / SR) - 1) < 0.005
               and float(np.abs(voix).max()) > 0.01, "voix gardée pour l'alignement mot à mot (mono 16 kHz)",
               f"{voix.dtype} {len(voix)}")
    # la suite de la préparation ne doit rien refaire
    dates = {p: (CACHE / f"{vid}{p}").stat().st_mtime_ns for p in (MID, ".voice.m4a", ".kara.mp4")}
    K.ensure_audio_extras(vid)
    c.verifier(dates == {p: (CACHE / f"{vid}{p}").stat().st_mtime_ns for p in dates},
               "les fichiers annexes ne sont pas refaits ensuite")
    c.verifier(all((CACHE / f"{vid}{p}").exists() for p in (".m4a", ".kara.m4a")), "sons seuls tirés des fichiers à niveau")
    seul, _ = P.loudness(CACHE / f"{vid}.kara.m4a")
    kara_lu, _ = P.loudness(CACHE / f"{vid}.kara.mp4")
    c.verifier(abs(seul - kara_lu) < 0.1, "le son seul de la version karaoké est au même niveau qu'elle")
    c.verifier(P.level_song(CACHE, vid) == "déjà fait" and vid not in K.unlevelled_cache(),
               "la mise à niveau qui suit ne trouve plus rien à faire")


wav, vocals, accomp = matiere("essaiMESURE", 0.2)
kara = accomp + P.GUIDE_VOICE * vocals
BASE, _ = P.loudness_pcm(kara + PART * (wav - kara))   # sonie du son d'essai au niveau 0,2


def niveau_pour(gain: float) -> float:
    """Le niveau à donner au son d'essai pour que la mise à niveau ait `gain` dB à appliquer."""
    return 0.2 * 10 ** ((P.LEVEL_TARGET - gain - BASE) / 20)


c.titre("1. Chanson faible : remontée de 8 dB, par le limiteur")
un_cas("essaiFAIBLE", niveau_pour(8), "chanson faible")

c.titre("2. Chanson forte : baissée de 4 dB")
un_cas("essaiFORTE0", niveau_pour(-4), "chanson forte")

c.titre("3. Chanson déjà au niveau : écrite telle quelle, clip d'origine intact")
vid = "essaiNIVEAU"
wav, vocals, accomp = matiere(vid, niveau_pour(0))
kara = accomp + P.GUIDE_VOICE * vocals
origine = (CACHE / f"{vid}.mp4").read_bytes()
dit = P.level_first(CACHE / f"{vid}.mp4", wav, kara.copy(), CACHE / f"{vid}.kara.mp4")
m = marque(vid)
c.verifier(dit is not None and "déjà au niveau" in dit and m["gain"] == 0 and m["total"] == 0 and "enc" not in m, "aucun gain", dit)
c.verifier((CACHE / f"{vid}.mp4").read_bytes() == origine, "le clip d'origine n'est pas touché")
c.verifier(not (CACHE / f"{vid}.lyrics.voice.npy").exists(), "pas de voix gardée quand l'alignement n'est pas demandé")
dates = {p: (CACHE / f"{vid}{p}").stat().st_mtime_ns for p in (MID, ".voice.m4a")}
K.ensure_audio_extras(vid)
c.verifier(dates == {p: (CACHE / f"{vid}{p}").stat().st_mtime_ns for p in dates} and P.level_song(CACHE, vid) == "déjà fait",
           "rien n'est refait ensuite")

c.titre("4. Chaîne complète (process_clip), séparation donnée par l'essai")
vid = "essaiCHAINE"
wav, vocals, accomp = matiere(vid, niveau_pour(6))
P.separate = lambda w, threads, on_local=lambda: None: (vocals.copy(), accomp.copy())
P.attach_lyrics = lambda info, active, out, on_step=lambda s: None, env=None: {"found": False, "lines": []}
etapes: list[str] = []
paroles = P.process_clip(CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4", CACHE / f"{vid}.lyrics.json", {}, 2, etapes.append)
c.verifier(paroles == {"found": False, "lines": []} and "mixage" in etapes, "la chaîne va au bout", etapes)
c.verifier(all((CACHE / f"{vid}{p}").exists() for p in (MID, ".kara.mp4", ".voice.m4a", ".niveau.json",
                                                         ".lyrics.activity.npy", ".lyrics.env.npy")) and not restes(vid),
           "version karaoké, clip à 35 %, voix seule et marque écrits par la chaîne", restes(vid))
c.verifier(abs(P.loudness(CACHE / f"{vid}{MID}")[0] - P.LEVEL_TARGET) <= 0.5 and marque(vid).get("first") is True,
           "au niveau visé dès la sortie de la chaîne")
c.verifier(any("niveau sonore de essaiCHAINE" in ligne and "premier encodage" in ligne for ligne in c.journal),
           "le journal dit ce qui a été fait")

c.titre("5. Replis : mise à niveau coupée, puis échec en cours de route")
vid = "essaiCOUPE0"
wav, vocals, accomp = matiere(vid, niveau_pour(6))
P.TUNING_FILE.write_text("niveau = 0\n", encoding="utf-8")
kara = accomp + P.GUIDE_VOICE * vocals
c.verifier(P.level_first(CACHE / f"{vid}.mp4", wav, kara.copy(), CACHE / f"{vid}.kara.mp4") is None
           and sorted(p.name for p in CACHE.glob(f"{vid}*")) == [f"{vid}.mp4"],
           "mise à niveau coupée dans calcul.txt : rien n'est écrit ici", sorted(p.name for p in CACHE.glob(f"{vid}*")))
P.process_clip(CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4", CACHE / f"{vid}.lyrics.json", {}, 2, etapes.append)
c.verifier((CACHE / f"{vid}.kara.mp4").exists() and not (CACHE / f"{vid}{MID}").exists(),
           "la chaîne écrit alors la version karaoké seule, comme avant")
P.TUNING_FILE.unlink()

vid = "essaiECHEC0"
wav, vocals, accomp = matiere(vid, niveau_pour(6))
origine = (CACHE / f"{vid}.mp4").read_bytes()
encoder, appels = P.mux, []


def mux_qui_casse(video_in, audio, out, chain=None):
    appels.append(out.name)
    if len(appels) == 2:   # le deuxième fichier : le premier est déjà écrit
        raise RuntimeError("panne d'essai")
    encoder(video_in, audio, out, chain)


P.mux = mux_qui_casse
try:
    P.process_clip(CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4", CACHE / f"{vid}.lyrics.json", {}, 2, etapes.append)
finally:
    P.mux = encoder
c.verifier(len(appels) == 3 and (CACHE / f"{vid}.kara.mp4").exists(), "panne pendant l'écriture : la version karaoké est écrite comme avant", appels)
c.verifier(not restes(vid) and not (CACHE / f"{vid}.niveau.json").exists() and not (CACHE / f"{vid}{MID}").exists()
           and (CACHE / f"{vid}.mp4").read_bytes() == origine, "rien n'est laissé à moitié fait", sorted(p.name for p in CACHE.glob(f"{vid}*")))
c.verifier(any("abandonnée" in ligne for ligne in c.journal), "le journal le dit")
K.ensure_audio_extras(vid)
fait = P.level_song(CACHE, vid)
c.verifier("dB" in fait and abs(P.loudness(CACHE / f"{vid}{MID}")[0] - P.LEVEL_TARGET) <= 0.5,
           "et le chemin d'avant (fichiers annexes puis mise à niveau) finit le travail", fait)

c.titre("6. Comparaison avec le chemin d'avant, sur le même son")
import shutil  # noqa: E402

wav, vocals, accomp = matiere("essaiNOUVE0", niveau_pour(6))
shutil.copyfile(CACHE / "essaiNOUVE0.mp4", CACHE / "essaiANCIEN.mp4")   # le même clip pour les deux chemins
kara = accomp + P.GUIDE_VOICE * vocals
P.level_first(CACHE / "essaiNOUVE0.mp4", wav, kara.copy(), CACHE / "essaiNOUVE0.kara.mp4")
P.mux(CACHE / "essaiANCIEN.mp4", kara, CACHE / "essaiANCIEN.kara.mp4")
K.ensure_audio_extras("essaiANCIEN")
P.level_song(CACHE, "essaiANCIEN")
g_n, g_a = (10 ** (marque(v)["gain"] / 20) for v in ("essaiNOUVE0", "essaiANCIEN"))
c.verifier(abs(marque("essaiNOUVE0")["gain"] - marque("essaiANCIEN")["gain"]) <= 0.3, "même gain par les deux chemins",
           f"{marque('essaiNOUVE0')['gain']} / {marque('essaiANCIEN')['gain']}")
mix = kara + PART * (wav - kara)
for part, attendu, nom in ((MID, mix, "clip à 35 % de voix"), (".kara.mp4", kara, "version karaoké"), (".voice.m4a", wav - kara, "voix seule")):
    nouveau = fidelite(g_n * attendu, P.decode_audio(CACHE / f"essaiNOUVE0{part}"))
    ancien = fidelite(g_a * attendu, P.decode_audio(CACHE / f"essaiANCIEN{part}"))
    c.verifier(nouveau >= ancien - 0.5, f"{nom} : au moins aussi fidèle qu'avant ({nouveau:.1f} dB contre {ancien:.1f})")

c.bilan()
