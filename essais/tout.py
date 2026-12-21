"""Lance les essais de l'appli l'un après l'autre et dit, pour chacun, s'il passe.

    python -I -X utf8 essais/tout.py                     les essais rapides (hors ligne, calcul léger)
    python -I -X utf8 essais/tout.py ecrans niveau       ceux-là seulement, quelle que soit leur classe
    python -I -X utf8 essais/tout.py --classe navigateur une autre classe (plusieurs : rapide,navigateur ; toutes : tout)
    python -I -X utf8 essais/tout.py --sauf mots,tri     la classe, moins ceux-là
    python -I -X utf8 essais/tout.py --liste             ce qui existe, sans rien lancer
    python -I -X utf8 essais/tout.py calcul_reel -- --annulation   ce qui suit « -- » est passé à l'essai (un seul essai)

Autres options : --app <dossier> (le code à essayer ; sinon la variable KARAOKE_APP, sinon app/ du dépôt),
--bavard (la sortie complète de chaque essai, au fil de l'eau), --garder (les dossiers de travail restent).

Un essai est un fichier essai_<nom>.py de ce dossier ; sa classe est sa ligne « CLASSE = "…" » (à défaut, la
mention « Classe : … » de sa documentation), son résumé la première ligne de sa documentation. Les classes :
rapide (la suite par défaut), navigateur, reseau, materiel, lourd. Chacun tourne dans son propre Python (le
même que celui-ci : celui du venv de l'appli), avec son dossier de travail. Code de sortie : 0 si tout passe
(un essai sauté n'est pas un échec), 1 sinon.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ESSAIS = Path(__file__).resolve().parent
CLASSES = ("rapide", "navigateur", "reseau", "materiel", "lourd")
DELAI = {"rapide": 300}        # secondes accordées à un essai avant de le dire bloqué ; 30 min pour les autres
SAUTE = 77

for _flux in (sys.stdout, sys.stderr):
    try:
        _flux.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def essais() -> list[dict]:
    out = []
    for f in sorted(ESSAIS.glob("essai_*.py")):
        texte = f.read_text(encoding="utf-8")
        classe = re.search(r'(?m)^CLASSE\s*=\s*"(\w+)"', texte) or re.search(r"\bClasse\s*:\s*(\w+)", texte)
        resume = re.search(r'^\s*"""(.+?)(?:\n|""")', texte)
        out.append({"nom": f.stem[len("essai_"):], "fichier": f, "classe": classe.group(1) if classe else "?",
                    "resume": resume.group(1).strip() if resume else ""})
    return out


def lancer(e: dict, suite: list[str], env: dict, bavard: bool) -> tuple[str, float, str, list[str]]:
    """(résultat, secondes, précision, lignes à montrer) d'un essai."""
    cmd = [sys.executable, "-I", "-X", "utf8", str(e["fichier"]), *suite]
    t0 = time.monotonic()
    try:
        fait = subprocess.run(cmd, env=env, cwd=ESSAIS.parent, timeout=DELAI.get(e["classe"], 1800),
                              stdout=None if bavard else subprocess.PIPE, stderr=None if bavard else subprocess.STDOUT)
    except subprocess.TimeoutExpired as bloque:
        lignes = (bloque.stdout or b"").decode("utf-8", "replace").splitlines()[-15:]
        return "ÉCHEC", time.monotonic() - t0, "bloqué, arrêté", lignes
    duree = time.monotonic() - t0
    lignes = (fait.stdout or b"").decode("utf-8", "replace").splitlines()
    bons = sum(1 for ln in lignes if ln.startswith("  ok    "))
    mauvais = [ln for ln in lignes if ln.startswith("  ÉCHEC ")]
    if fait.returncode == SAUTE:
        raison = next((ln[len("SAUTÉ : "):] for ln in lignes if ln.startswith("SAUTÉ : ")), "")
        return "sauté", duree, raison, []
    if fait.returncode == 0:
        return "ok", duree, f"{bons} vérifications" if lignes else "", []
    if mauvais:
        return "ÉCHEC", duree, f"{len(mauvais)} échec(s) sur {bons + len(mauvais)} vérifications", mauvais
    return "ÉCHEC", duree, f"arrêt en erreur (code {fait.returncode})", lignes[-15:]


def main() -> int:
    ap = argparse.ArgumentParser(description="Essais de l'appli karaoké", add_help=True)
    ap.add_argument("noms", nargs="*", help="essais à lancer (par défaut : toute la classe)")
    ap.add_argument("--classe", default="rapide", help="classe(s) à lancer, séparées par des virgules ; « tout » : toutes")
    ap.add_argument("--sauf", default="", help="essais à laisser de côté, séparés par des virgules")
    ap.add_argument("--liste", action="store_true", help="montre les essais sans rien lancer")
    ap.add_argument("--app", type=Path, help="dossier de l'appli à essayer")
    ap.add_argument("--bavard", action="store_true", help="sortie complète de chaque essai")
    ap.add_argument("--garder", action="store_true", help="garde les dossiers de travail")
    argv = sys.argv[1:]
    suite = argv[argv.index("--") + 1:] if "--" in argv else []
    args = ap.parse_args(argv[:argv.index("--")] if "--" in argv else argv)

    connus = essais()
    if args.liste:
        for e in connus:
            print(f"{e['nom']:<22} {e['classe']:<11} {e['resume']}")
        return 0
    sauf = [n.strip() for n in args.sauf.split(",") if n.strip()]
    inconnus = [n for n in [*args.noms, *sauf] if n not in {e["nom"] for e in connus}]
    if inconnus:
        print(f"essai(s) inconnu(s) : {', '.join(inconnus)} (voir --liste)")
        return 1
    if args.noms:
        choisis = [e for e in connus if e["nom"] in args.noms]
    else:
        classes = CLASSES if args.classe == "tout" else tuple(c.strip() for c in args.classe.split(","))
        choisis = [e for e in connus if e["classe"] in classes]
    choisis = [e for e in choisis if e["nom"] not in sauf]
    if suite and len(choisis) != 1:
        print("« -- » ne passe ses arguments qu'à un seul essai : nomme-le")
        return 1
    if not choisis:
        print("aucun essai à lancer")
        return 1

    env = dict(os.environ)
    if args.app:
        env["KARAOKE_APP"] = str(args.app.resolve())
    if args.garder:
        env["KARAOKE_ESSAI_GARDER"] = "1"
    travail = ESSAIS / "tmp" / "travail"
    if travail.is_dir():   # restes d'essais interrompus : ceux de plus de six heures s'en vont
        for d in travail.iterdir():
            if d.is_dir() and time.time() - d.stat().st_mtime > 6 * 3600:
                shutil.rmtree(d, ignore_errors=True)
    app = Path(env.get("KARAOKE_APP") or ESSAIS.parent / "app").resolve()
    print(f"code essayé : {app}")
    print(f"python      : {sys.executable}\n")

    compte, t0 = {"ok": 0, "ÉCHEC": 0, "sauté": 0}, time.monotonic()
    for e in choisis:
        if args.bavard:
            print(f"===== {e['nom']} ({e['classe']}) =====", flush=True)
        resultat, duree, precision, lignes = lancer(e, suite, env, args.bavard)
        compte[resultat] += 1
        print(f"{e['nom']:<22} {resultat:<6} {duree:6.1f} s   {precision}", flush=True)
        for ln in lignes:
            print("    " + ln.strip(), flush=True)
    print(f"\n{len(choisis)} essai(s) en {time.monotonic() - t0:.0f} s : {compte['ok']} passent, "
          f"{compte['ÉCHEC']} en échec, {compte['sauté']} sauté(s)")
    sans_classe = [e["nom"] for e in connus if e["classe"] not in CLASSES]
    if sans_classe:   # un essai sans ligne CLASSE ne part avec aucune classe : autant le savoir
        print(f"sans classe connue, lancés seulement par leur nom : {', '.join(sans_classe)}")
    return 1 if compte["ÉCHEC"] else 0


if __name__ == "__main__":
    sys.exit(main())
