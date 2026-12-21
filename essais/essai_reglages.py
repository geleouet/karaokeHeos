"""Les réglages du calcul (calcul.txt) se lisent, se bornent et arrivent jusqu'à Demucs, sans lancer Demucs.

Vérifie : fichier absent, valeurs, commentaires, virgule française, marque d'ordre des octets, lignes
illisibles ; bornes du nombre de fils ; que `separate_here` passe le recouvrement, les ouvriers et les fils à
Demucs (faux modèle : aucun calcul) et note le passage dans calcul-temps.txt ; que la version installée de
Demucs accepte ces arguments.
"""

import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

import numpy as np  # noqa: E402

P = c.appli("processing")
f = P.TUNING_FILE   # détourné : le calcul.txt du dossier de travail

c.titre("lecture de calcul.txt")
c.verifier(P.tuning() == {} and P.tuned_threads(8) == 8, "sans fichier : aucun réglage, 8 fils restent 8")
f.write_text("# essai\nfils = 16\nrecouvrement = 0,1   # virgule française\nouvriers=2\nn'importe quoi\nfils\nNiveau = -14\n",
             encoding="utf-8")
c.verifier(P.tuning() == {"fils": 16.0, "recouvrement": 0.1, "ouvriers": 2.0, "niveau": -14.0},
           "fichier lu : quatre réglages, commentaires et lignes illisibles ignorés, noms sans casse", P.tuning())
c.verifier(P.tuned_threads(8) == 16, "8 fils deviennent 16")
f.write_text("\ufefffils = 0\n", encoding="utf-8")
c.verifier(P.tuned_threads(8) == 1, "fils = 0 ramené à 1 (et fichier avec marque d'ordre des octets lu)")
f.write_text("fils = 1000\n", encoding="utf-8")
c.verifier(P.tuned_threads(8) == 64, "fils = 1000 ramené à 64")
f.write_text("fils = 12\n", encoding="utf-8")
c.verifier(P.tuned_threads(8) == 12, "le fichier est relu à chaque fois, sans relancer l'appli")

c.titre("ce que Demucs reçoit (faux modèle, aucun calcul)")
import demucs.apply  # noqa: E402
import torch  # noqa: E402

params = inspect.signature(demucs.apply.apply_model).parameters
c.verifier(all(k in params for k in ("shifts", "split", "overlap", "progress", "device", "num_workers")),
           "le Demucs installé accepte les arguments qu'on lui passe (overlap, num_workers…)")
appels = []


def faux_calcul(model, mix, **kw):
    appels.append({**kw, "fils": torch.get_num_threads(), "forme": tuple(mix.shape)})
    return torch.stack([mix[0] / 4] * 4)[None]   # quatre pistes égales : (1, 4, 2, n)


class FauxModele:
    sources = ["drums", "bass", "other", "vocals"]

    def eval(self):
        pass


demucs.apply.apply_model = faux_calcul
P._model = FauxModele()
son = c.accompagnement(3.0) + c.voix(3.0)
n = son.shape[1]

f.unlink()
voix, reste = P.separate_here(son, 6)
a = appels[-1]
c.verifier(a.get("overlap") == 0.25 and a.get("num_workers") == 0 and a["fils"] == 6 and a.get("shifts") == 0
           and a.get("split") is True and a.get("device") == "cpu" and a["forme"] == (1, 2, n),
           "sans fichier : recouvrement 0,25, aucun ouvrier, les 6 fils demandés", a)
c.verifier(voix.shape == (2, n) and reste.shape == (2, n) and float(np.abs(voix + reste - son).max()) < 0.01,
           "deux pistes de la forme du son donné, dont la somme redonne ce son")
f.write_text("fils = 4\nrecouvrement = 0,1\nouvriers = 2\n", encoding="utf-8")
P.separate_here(son, 6)
a = appels[-1]
c.verifier(a.get("overlap") == 0.1 and a.get("num_workers") == 2 and a["fils"] == 2,
           "fils = 4, recouvrement = 0,1, ouvriers = 2 : passés à Demucs, les fils partagés entre les ouvriers", a)
f.write_text("fils = 3\nrecouvrement = 0,9\nouvriers = 99\n", encoding="utf-8")
P.separate_here(son, 6)
a = appels[-1]
c.verifier(a.get("overlap") == 0.5 and a.get("num_workers") == 8 and a["fils"] == 1,
           "valeurs hors bornes ramenées : recouvrement 0,5 au plus, 8 ouvriers au plus, un fil au moins", a)
f.write_text("recouvrement = 0\n", encoding="utf-8")
P.separate_here(son, 6)
c.verifier(appels[-1].get("overlap") == 0.05, "recouvrement = 0 ramené à 0,05")
temps = P.TIMES_FILE.read_text(encoding="utf-8").splitlines() if P.TIMES_FILE.exists() else []
c.verifier(len(temps) == 4 and "fils=4 recouvrement=0.1 ouvriers=2" in temps[1] and temps[1].split()[2] == "demucs",
           f"chaque passage ajoute une ligne à calcul-temps.txt, avec les réglages du moment ({len(temps)} lignes)")
c.verifier("tuned_threads(threads)" in inspect.getsource(P.word_emissions),
           "le modèle d'alignement prend le même nombre de fils")

c.bilan()
