"""Recale les paroles des chansons déjà traitées du cache, avec le calage actuel de processing.py.

Pour chaque clip qui a sa version karaoké : reprend le masque « quelqu'un chante » et l'enveloppe de la voix
gardés au traitement, ou les reconstitue depuis la voix seule (clip moins version karaoké, sans repasser par
Demucs), puis refait le choix de la fiche LRCLIB et le calage. Les nouvelles paroles ne remplacent les
anciennes que si elles collent mieux à la voix : plus de reprises de la voix sur un début de ligne, ou autant
mais nettement plus près (0,15 s). Sinon l'ancien fichier garde ses temps et reçoit seulement les champs qui
disent si son calage est sûr. L'ancien fichier est gardé dans cache/paroles-avant-recalage/ (le premier gardé
n'est jamais écrasé).

usage : python -I recaler.py [--ecrire] [--travail DOSSIER] [id ...]
        python -I recaler.py --mots [--ecrire] [--coeurs N] [id ...]
Sans --ecrire : montre ce qui changerait, sans rien modifier ; --travail garde alors les enveloppes calculées
dans DOSSIER, pour ne pas redécoder le son à chaque essai. Une chanson à la fois : chaque décodage prend
quelques centaines de Mo. L'appli relit les paroles à chaque ajout d'une chanson : pas besoin de la relancer.

--mots : deuxième passe seulement, l'alignement mot à mot des paroles déjà calées (processing.word_align).
Le modèle met la moitié de la durée du morceau et prend 1,5 Go (jusqu'à 3 Go) ; ce qu'il a entendu est gardé dans
{id}.lyrics.emis.npy, et les fois suivantes sont immédiates. L'appli fait cette passe d'elle-même après
chaque chanson traitée : ce mode sert à reprendre le cache, ou à rejouer l'alignement après un changement
de réglage dans processing.py.
"""

import argparse
import hashlib
import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))  # lancé avec python -I : le dossier n'y est pas
import processing  # noqa: E402

CACHE = Path(__file__).resolve().parent.parent / "cache"
KEPT = CACHE / "paroles-avant-recalage"


def voice_data(vid: str, keep: Path | None) -> tuple[np.ndarray, np.ndarray]:
    """(masque « quelqu'un chante », enveloppe de la voix) du clip ; ce qui manque est gardé dans `keep`."""
    act, env = CACHE / f"{vid}.lyrics.activity.npy", CACHE / f"{vid}.lyrics.env.npy"
    spare = None if keep is None else keep / env.name
    if act.exists() and env.exists():
        return np.load(act), np.load(env).astype(np.float32)
    if act.exists() and spare is not None and spare.exists():
        return np.load(act), np.load(spare).astype(np.float32)
    kara = CACHE / f"{vid}.kara.m4a"
    voice, _ = processing.voice_diff(CACHE / f"{vid}.mp4", kara if kara.exists() else CACHE / f"{vid}.kara.mp4")
    voice /= 1 - processing.GUIDE_VOICE  # la version karaoké garde un fond de voix
    active = np.load(act) if act.exists() else processing.vocal_activity(voice)
    envelope = processing.voice_envelope(voice)
    if keep is not None:
        if keep == CACHE and not act.exists():
            np.save(act, active)
        np.save(keep / env.name, envelope.astype(np.float16))
    return active, envelope


def measure(lyrics: dict, restarts: np.ndarray) -> tuple[int, int, float] | None:
    """(reprises de la voix sur un début de ligne, reprises dans l'étendue des paroles, écart médian en s
    entre une reprise et le début de ligne le plus proche)."""
    lines = lyrics.get("lines") or []
    if not lyrics.get("found") or not lines:
        return None
    starts = np.array([ln["t"] for ln in lines])
    hit, total = processing.anchors(starts, lines[-1]["end"], restarts)
    gaps = np.array([starts[np.argmin(np.abs(starts - v))] - v for v in restarts])
    gaps = gaps[np.abs(gaps) <= 0.7]
    return hit, total, float(np.median(gaps)) if len(gaps) else 9.9


def describe(lyrics: dict, m: tuple[int, int, float] | None) -> str:
    if m is None:
        return "pas de paroles"
    lines = lyrics["lines"]
    mid = f", écart médian {m[2]:+.2f} s" if m[2] != 9.9 else ""
    return (f"fiche n° {lyrics.get('lrclib', '?')}, {len(lines)} lignes de {lines[0]['t']:.1f} à {lines[-1]['t']:.1f} s, "
            f"reprises de la voix sur un début de ligne : {m[0]}/{m[1]}{mid}")


def words(ids: list[str], write: bool, threads: int) -> None:
    """Affine mot à mot les paroles déjà calées (processing.word_align). Sans --ecrire, tout se passe sur une
    copie : le cache n'est pas touché, sauf pour y garder ce que le modèle a entendu ({id}.lyrics.emis.npy)."""
    if not processing.word_model_ready():
        print(f"alignement mot à mot impossible : il manque torchaudio ou {processing.WORD_MODEL}")
        return
    with tempfile.TemporaryDirectory() as tmp:
        for vid in ids:
            target, emis = CACHE / f"{vid}.lyrics.json", CACHE / f"{vid}.lyrics.emis.npy"
            clip, kara = CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4"
            if not (target.exists() and clip.exists() and kara.exists()):
                print(f"{vid} : clip, version karaoké ou paroles absents, laissée telle quelle")
                continue
            old = json.loads(target.read_text(encoding="utf-8"))
            if not old.get("found"):
                print(f"{vid} : pas de paroles")
                continue
            work = target
            if write:
                KEPT.mkdir(exist_ok=True)
                if not (KEPT / target.name).exists():
                    shutil.copy2(target, KEPT / target.name)
            else:
                work = Path(tmp) / target.name
                shutil.copyfile(target, work)
                if emis.exists():
                    shutil.copyfile(emis, work.with_suffix(".emis.npy"))
            new = processing.word_align(clip, kara, work, threads)
            if not write and not emis.exists() and work.with_suffix(".emis.npy").exists():
                shutil.copyfile(work.with_suffix(".emis.npy"), emis)  # deux minutes de calcul à ne pas refaire
            if new is None:
                print(f"{vid} : rien à affiner")
                continue
            moves = np.array([ln["t"] - b[0] for ln, b in zip(new["lines"], new["base"]) if "w" in ln])
            done, heard = new["words"]
            print(f"{vid} — {new.get('artist')} — {new.get('track')} : {done} ligne(s) sur {heard} affinées"
                  + (f", déplacées de {np.median(moves):+.2f} s en médiane, de plus de 0,3 s pour {(np.abs(moves) > 0.3).sum()}"
                     if len(moves) else "") + ("" if write else " (rien d'écrit)"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ecrire", action="store_true", help="remplacer les fichiers de paroles du cache")
    ap.add_argument("--travail", type=Path, help="sans --ecrire : dossier où garder les enveloppes calculées")
    ap.add_argument("--mots", action="store_true",
                    help="ne pas refaire le calage ligne à ligne : affiner mot à mot les paroles déjà calées")
    ap.add_argument("--coeurs", type=int, default=4, help="avec --mots : cœurs donnés au modèle (4 par défaut)")
    ap.add_argument("ids", nargs="*", help="identifiants des vidéos (toutes les chansons traitées par défaut)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="      %(message)s")
    ids = args.ids or sorted(p.name[: -len(".kara.mp4")] for p in CACHE.glob("*.kara.mp4"))
    if args.mots:
        words(ids, args.ecrire, args.coeurs)
        return
    keep = CACHE if args.ecrire else args.travail
    with tempfile.TemporaryDirectory() as tmp:
        for vid in ids:
            target, meta = CACHE / f"{vid}.lyrics.json", CACHE / f"{vid}.info.json"
            if not (CACHE / f"{vid}.mp4").exists() or not (CACHE / f"{vid}.kara.mp4").exists():
                print(f"\n{vid} : clip ou version karaoké absents, laissée telle quelle")
                continue
            old = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
            if meta.exists():
                info = json.loads(meta.read_text(encoding="utf-8"))
            else:  # traitée avant que les métadonnées soient gardées : artiste et titre de l'ancienne fiche
                info = {"artist": old.get("artist"), "track": old.get("track"),
                        "title": f"{old.get('artist') or ''} - {old.get('track') or ''}"}
            active, envelope = voice_data(vid, keep)
            info.setdefault("duration", round(len(active) * processing.HOP))
            restarts = processing.voice_restarts(active)
            print(f"\n{vid} — {info.get('title')} ({info.get('duration')} s)")
            before = measure(old, restarts)
            print("   avant :", describe(old, before))
            out = Path(tmp) / f"{vid}.lyrics.json"
            new = processing.attach_lyrics(info, active, out, env=envelope)
            after = measure(new, restarts)
            print("   après :", describe(new, after), "" if new.get("sure", True) else "— calage DOUTEUX")
            if after is None:
                print("   paroles introuvables cette fois : ancien fichier gardé")
                continue
            # paroles affinées mot à mot depuis : leurs temps du calage ligne à ligne sont gardés dans `base`
            flat = old.get("base") if len(old.get("base") or []) == len(old.get("lines") or [1]) else None
            same = ([b[0] for b in flat] if flat else [ln["t"] for ln in old.get("lines", [])]) == [ln["t"] for ln in new["lines"]]
            better = before is None or after[0] > before[0] or (
                after[0] == before[0] and abs(before[2]) - abs(after[2]) >= 0.15)
            if not same and better:
                if args.ecrire:
                    KEPT.mkdir(exist_ok=True)
                    if target.exists() and not (KEPT / target.name).exists():
                        shutil.copy2(target, KEPT / target.name)
                    shutil.copyfile(out, target)
                    if (CACHE / f"{vid}.lyrics.emis.npy").exists():
                        # ce que le modèle a entendu est gardé : l'alignement mot à mot se refait sans lui
                        processing.word_align(CACHE / f"{vid}.mp4", CACHE / f"{vid}.kara.mp4", target, 4)
                print("   fichier de paroles remplacé" if args.ecrire else "   serait remplacé")
            elif "sure" in old:
                print("   inchangé")
            else:
                # mêmes temps, ou nouvelles paroles pas meilleures : l'ancien fichier garde ses lignes et dit
                # seulement si son calage est sûr
                hit, total, _ = before
                starts = np.array([ln["t"] for ln in old["lines"]])
                accord = float(processing._edge_at(processing.voice_edges(envelope), starts).mean())
                old.update(accord=round(accord, 3), anchors=[hit, total],
                           sure=bool(hit >= 0.7 * total if total >= 3 else accord >= 0.3),
                           rev=hashlib.md5(",".join(f"{ln['t']:.2f}" for ln in old["lines"]).encode()).hexdigest()[:8])
                print("   anciennes paroles gardées" + ("" if same else " (les nouvelles ne collent pas mieux)")
                      + ("" if old["sure"] else " : calage DOUTEUX"))
                if args.ecrire:
                    KEPT.mkdir(exist_ok=True)
                    if not (KEPT / target.name).exists():
                        shutil.copy2(target, KEPT / target.name)
                    target.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
