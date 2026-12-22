"""Le lien collé contre les vrais sites : la fiche d'une vidéo de VK, de Dzen et d'OK.ru lue comme l'appli la lit,
puis, avec --telecharger, son téléchargement et sa mise au format de la TV par le chemin de l'appli.

Les essais ordinaires simulent ces sites : un changement de leur côté, ou de yt-dlp, ne s'y voit pas. Celui-ci
leur parle pour de bon, sur demande :

    python essais/tout.py lien_reel                       les fiches seulement : rien n'est téléchargé
    python essais/tout.py lien_reel -- --telecharger      deux vidéos par site, de 12 min au plus
    python essais/tout.py lien_reel -- --telecharger https://ok.ru/video/…     ces liens-là, des cinq sites pris

Sans lien en argument, les vidéos sont celles que yt-dlp garde pour ses propres essais de ces trois sites :
publiques, choisies par ses auteurs, remplacées par eux quand elles disparaissent. Aucune adresse n'est écrite
ici. Certaines ont disparu ou sont trop longues : on prend les premières qui vont.

Ce qui est essayé est le chemin de l'appli, sans raccourci : sources.link_target et sources.link_item pour la
fiche, karaoke.download_video pour le téléchargement (yt-dlp limité à l'extracteur du site, le flux HLS de la
vidéo quand elle en a un, puis l'image au format de la TV et les fichiers annexes). Le cache est celui de
l'essai : rien n'arrive dans celui de l'appli. La session YouTube de l'appli et les cookies du navigateur ne
sont jamais lus : un lien de YouTube donné en argument est pris sans compte.

Un site qui refuse ce jour-là fait échouer l'essai : c'est ce qu'on veut savoir. Un refus d'un instant, que
l'appli a redemandé et qui est passé, n'est pas un échec : il est compté dans une note à la fin. Les notes
donnent aussi, pour chaque vidéo, le temps de la fiche, la taille, le débit, et le temps jusqu'à la vidéo prête
à côté de l'attente que l'appli annonce (karaoke.download_wait) : c'est d'elles que viennent ses réglages.
"""
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "reseau"
PAR_SITE = 2     # vidéos téléchargées par site, sans lien en argument
ESSAYEES = 10    # fiches lues par site, au plus, pour les trouver
NOMS = {"youtube": "YouTube", "rutube": "Rutube", "vk": "VK", "dzen": "Dzen", "ok": "OK.ru"}

args = sys.argv[1:]
TELECHARGER = "--telecharger" in args
LIENS = [a for a in args if not a.startswith("--")]
if [a for a in args if a.startswith("--") and a != "--telecharger"]:
    print("usage : essai_lien_reel.py [--telecharger] [lien…]")
    sys.exit(2)

c.reseau()
if TELECHARGER:
    c.exiger_ffmpeg()
K, S = c.appli("karaoke"), c.appli("sources")
S.youtube_session = lambda: None   # ni la session YouTube de l'appli, ni les cookies du navigateur : un essai est anonyme


def fiche(site: str, ref: str) -> tuple[dict | None, str, float]:
    """(le résultat de recherche que vaut ce lien, ou None ; ce qui l'a empêché ; les secondes passées)."""
    t0 = time.monotonic()
    try:
        return S.link_item(site, ref), "", time.monotonic() - t0
    except S.LinkRefused as e:
        return None, str(e), time.monotonic() - t0
    except Exception as e:  # noqa: BLE001 — le site n'a pas répondu du tout
        return None, f"panne : {type(e).__name__} {str(e)[:150]}", time.monotonic() - t0


def essais_de_yt_dlp(site: str) -> list[str]:
    """Les vidéos que yt-dlp garde pour ses propres essais de ce site, sous l'adresse que l'appli en refait."""
    from yt_dlp.extractor import gen_extractor_classes
    motif, adresses = S.LINK_SITES[site][1], []
    for ie in gen_extractor_classes():
        if not re.fullmatch(motif, getattr(ie, "IE_NAME", None) or "", re.I):
            continue
        for essai in ie.get_testcases(True):
            cible = S.link_target(essai.get("url") or "")
            if cible and cible[0] == site and cible[1] not in adresses:
                adresses.append(cible[1])
    return adresses


def dire(adresse: str, it: dict, dt: float) -> None:
    d = it.get("duration")
    c.note(f"{adresse} : fiche lue en {dt:.1f} s, durée {f'{d:.0f} s' if isinstance(d, (int, float)) else 'inconnue'}, "
           f"titre de {len(it['title'])} caractères, source {NOMS.get(it['src'], it['src'])}"
           + (", déjà sur le PC" if it.get("cached") else ""))


def choisir(site: str) -> list[tuple[str, dict]]:
    """Les vidéos d'essai de ce site dont la fiche se lit et que l'appli jouerait : (adresse, résultat)."""
    adresses = essais_de_yt_dlp(site)[:ESSAYEES]
    bonnes = []
    for adresse in adresses:
        it, refus, dt = fiche(site, adresse)
        if it is None:
            c.note(f"{adresse} : pas de fiche ({dt:.1f} s) — {refus}")
            continue
        dire(adresse, it, dt)
        d = it.get("duration")
        if it["src"] == site and isinstance(d, (int, float)) and d <= S.MAX_DURATION:
            bonnes.append((adresse, it))
            if sum(b[1]["duration"] >= 30 for b in bonnes) >= PAR_SITE:
                break
    c.verifier(bool(bonnes), f"{NOMS[site]} : la fiche d'une vidéo de 12 min au plus se lit sans compte (titre, durée)",
               f"{len(adresses)} vidéo(s) d'essai de yt-dlp essayée(s)")
    return sorted(bonnes, key=lambda b: b[1]["duration"] < 30)[:PAR_SITE]   # les très courtes en dernier recours


def son(fichier: Path) -> str:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                          "-of", "csv=p=0", str(fichier)], capture_output=True, text=True)
    return out.stdout.strip()


def telecharger(q: str, it: dict) -> None:
    """Le téléchargement de l'appli (karaoke.download_video) pour la vidéo du lien `q`, puis le même lien collé de nouveau."""
    vid, pris = it["id"], {}
    cible, vrai = K.CACHE / f"{vid}.mp4", S.fetch

    def chrono(v: str) -> dict:   # la part de yt-dlp, et ce qu'il a rapporté, avant la mise au format de la TV
        t0 = time.monotonic()
        info = vrai(v)
        if cible.exists():
            hls = [f for f in info.get("formats") or [] if str(f.get("protocol")).startswith("m3u8") and (f.get("height") or 9999) <= 720
                   and f.get("vcodec") != "none" and f.get("acodec") != "none"]
            pris.update(s=time.monotonic() - t0, mo=cible.stat().st_size / 1e6, forme=K.video_format(cible), son=son(cible),
                        flux=str(info.get("protocol")), hls=bool(hls))
        return info

    S.fetch, t0 = chrono, time.monotonic()
    try:
        data = K.download_video(vid)
    except Exception as e:  # noqa: BLE001 — le refus, tel que l'appli le recevrait
        c.verifier(False, f"{q[:90]} : téléchargée par le chemin de l'appli", f"{type(e).__name__} : {str(e)[:300]}")
        return
    finally:
        S.fetch = vrai
    total, duree, voulue = time.monotonic() - t0, K.media_duration(cible), it.get("duration")
    if pris:
        annonce = K.download_wait(it["src"], voulue if isinstance(voulue, (int, float)) else None)
        c.note(f"{q[:90]} : {pris['mo']:.1f} Mo en {pris['s']:.0f} s ({pris['mo'] * 8 / max(pris['s'], 0.1):.0f} Mbit/s) par "
               f"« {pris['flux']} », reçue en « {pris['forme']} », son {pris['son'] or 'absent'} ; prête à jouer {total:.0f} s après "
               f"la demande ({annonce:.0f} s annoncées), {cible.stat().st_size / 1e6:.1f} Mo")
        if pris["hls"]:
            c.verifier(pris["flux"].startswith("m3u8"), f"{q[:90]} : prise par son flux HLS (chez VK, le fichier d'un seul tenant arrive cinq fois moins vite)",
                       pris["flux"])
    c.verifier(K.tv_ready(cible) and son(cible) == "aac" and duree is not None
               and (not isinstance(voulue, (int, float)) or abs(duree - voulue) <= max(3, 0.02 * voulue))
               and isinstance(data.get("title"), str) and (K.CACHE / f"{vid}.m4a").exists() and (K.CACHE / f"{vid}.jpg").exists(),
               f"{q[:90]} : téléchargée par le chemin de l'appli, au format de la TV (H.264 1280×720, son AAC), de la durée "
               "annoncée, avec son titre et ses fichiers annexes", (K.video_format(cible), son(cible), duree, voulue))
    vraie_fiche = S._link_meta

    def interdite(*_):
        raise AssertionError("la fiche a été redemandée au site")

    S._link_meta = interdite
    try:
        encore = S.link_item(*S.link_target(q))
        vu = (encore["id"], encore["cached"], encore["title"] == (data.get("title") or "").strip()[:150])
    except Exception as e:  # noqa: BLE001
        vu = f"{type(e).__name__} : {str(e)[:150]}"
    finally:
        S._link_meta = vraie_fiche
    c.verifier(vu == (vid, True, True), f"{q[:90]} : collée de nouveau, elle est rendue sans rien redemander au site (déjà sur le PC)", vu)


a_prendre: list[tuple[str, dict]] = []
if LIENS:
    c.titre("Les liens donnés")
    for q in LIENS:
        cible = S.link_target(q)
        if cible is None or not cible[0]:
            c.verifier(False, f"{q[:90]} : un lien que l'appli prend", cible[1] if cible else "ce n'est pas un lien")
            continue
        it, refus, dt = fiche(*cible)
        if c.verifier(it is not None, f"{q[:90]} : la fiche de la vidéo se lit ({NOMS[cible[0]]})", refus):
            dire(q[:90], it, dt)
            a_prendre.append((q, it))
else:
    for n, site in enumerate(S.LINK_SITES, 1):
        c.titre(f"{n}. {NOMS[site]} : les vidéos d'essai de yt-dlp, vues par l'appli")
        a_prendre += choisir(site)

if TELECHARGER:
    c.titre("Téléchargement par le chemin de l'appli")
    for q, it in a_prendre:
        telecharger(q, it)
else:
    c.note("rien n'a été téléchargé : « -- --telecharger » le demande")
redemandes = [ln for ln in c.journal if "refus du site" in ln]
if redemandes:   # un refus d'un instant, que l'appli a redemandé (sources._again) : pas un échec, mais bon à savoir
    c.note(f"{len(redemandes)} demande(s) refusée(s) par un site puis refaite(s) : "
           + " ; ".join(sorted({(re.search(r"https://([^/\s]+)", ln) or [None, "?"])[1] for ln in redemandes})))
c.bilan()
