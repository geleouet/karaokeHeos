"""La page écran (tv.html) dans un vrai Chrome sans fenêtre et muet, branchée sur le vrai serveur de l'appli.

Les vrais tv_page, ws_tv, media et qr_svg de karaoke.py, une vraie Party (salle d'essai, relais absent), une
chanson fabriquée aux paroles inventées, une fausse appli de la TV et un faux ampli. Vérifie ce que la page
montre : l'accueil, la veille quand l'appli de la TV a la main, la reconnexion après une coupure, le
rechargement quand la page change ; puis une chanson (annonce, clip, feuille de paroles, ligne du moment,
balayage mot à mot, décompte de l'intro, phonétique, niveau de la voix, fin) ; puis le mode écoute (paroles du
morceau de l'ampli, horloge qui survit aux pauses et aux reprises annoncées sans position).

Chrome (à défaut Edge) est lancé avec un profil neuf dans le dossier de travail, sans son et sans réseau (toute
résolution de nom y échoue). Essai sauté s'il n'y en a pas : la variable KARAOKE_CHROME dit où il est.
Une minute environ. Avec --garder, une capture de la feuille de paroles reste dans le dossier de travail.
"""

import asyncio
import base64
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "navigateur"

import aiohttp  # noqa: E402
import numpy as np  # noqa: E402
from aiohttp import web  # noqa: E402


def navigateur() -> Path | None:
    voulu = os.environ.get("KARAOKE_CHROME")
    if voulu:
        return Path(voulu) if Path(voulu).is_file() else None
    for chemin in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        for racine in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if os.environ.get(racine) and (Path(os.environ[racine]) / chemin).is_file():
                return Path(os.environ[racine]) / chemin
    for nom in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        if shutil.which(nom):
            return Path(shutil.which(nom))
    return None


CHROME = navigateur()
if CHROME is None:
    c.sauter("pas de Chrome sur ce poste (la variable KARAOKE_CHROME dit où il est)")
c.exiger_ffmpeg()
K = c.appli("karaoke")
P = c.appli("processing")
K.SCREEN_GRACE = 1.5            # attente du retour de l'appli de la TV, raccourcie pour l'essai (12 s en service)
PORT, PORT_CHROME = c.port(), c.port()
VID, DUREE = "essaiPage01", 24.0


def ligne(t: float, fin: float, texte: str, mots: list[float] | None = None, tr: str | None = None) -> dict:
    ln = {"t": t, "end": fin, "text": texte}
    if mots:
        ln["w"] = mots
    if tr:
        ln["tr"] = tr
    return ln


# Paroles inventées. Trois lignes ont les temps de leurs mots (dont une en cyrillique avec sa phonétique, et
# une longue, qui se replie) ; les deux dernières n'en ont pas : balayage régulier.
LIGNES = [ligne(6.0, 8.6, "le banc est vert ce soir", [6.0, 6.3, 6.9, 7.2, 7.9, 8.2]),
          ligne(9.0, 11.6, "зелёная дверь открыта", [9.0, 9.9, 10.8], "zelionaïa dver otkryta"),
          ligne(12.0, 14.8, "la table est mise pour douze amis qui chantent tous ensemble sans regarder l'heure",
                [round(12.0 + 0.2 * k, 1) for k in range(14)]),
          ligne(15.4, 17.6, "le chat dort bien"),
          ligne(18.2, 20.4, "la porte est close")]
PAROLES = {"found": True, "sure": True, "offset": 0.0, "lines": LIGNES}
# La fiche que le faux LRCLIB rend pour le morceau de l'ampli (mode écoute) : une ligne toutes les 10 s.
ECOUTE = [(4, "premier vers du morceau"), (14, "le banc attend dehors"), (24, "la table est déjà mise"),
          (34, "le chat traverse la cour"), (44, "la porte reste ouverte"), (54, "on compte jusqu'à douze"),
          (64, "la lampe veille encore"), (74, "le vent tourne la page"), (84, "dernier vers du morceau")]
FICHE = {"id": 9, "trackName": "La Chanson du banc", "artistName": "Groupe Essai", "albumName": "Album d'essai", "duration": 100,
         "syncedLyrics": "\n".join(f"[{t // 60:02d}:{t % 60:05.2f}]{texte}" for t, texte in ECOUTE)}

# Ce que la page montre, en un coup d'œil.
VU = r"""
(() => {
  const $ = (i) => document.getElementById(i), on = (i) => $(i).classList.contains("on");
  const lz = [...document.querySelectorAll("#lzSheet .s-line")], v = $("video");
  const m = /scaleX\(([\d.]+)\)/.exec($("progIn").style.transform || "");
  return JSON.stringify({
    ecran: (document.querySelector(".screen.on") || {}).id || null,
    veille: on("veille") ? $("veille").textContent : "",
    statut: on("status") ? $("status").textContent : "",
    code: $("codeBig").textContent,
    barre: on("prog") && m ? parseFloat(m[1]) : null,
    lignes: lz.length, ligne: lz.findIndex((r) => r.classList.contains("cur")),
    sans: $("lzNone").textContent, titre: $("lzTitle").textContent,
    marque: window.essaiMarque || null,
    video: { src: v.currentSrc || "", t: v.currentTime, pause: v.paused },
    toast: $("toast").textContent,
  });
})()
"""

# La feuille de paroles pendant la chanson, relevée toutes les 70 ms : heure du clip, ligne du moment, part du
# texte colorée, hauteur de la ligne dans la feuille, décompte ; et, pour chaque ligne vue, où commence chacun
# de ses mots dans la bande de texte (mesuré comme le fait la page).
SONDE = r"""
(async () => {
  const out = { samples: [], lines: {} };
  const sheet = document.getElementById('sheet'), video = document.getElementById('video');
  const t0 = performance.now();
  while (performance.now() - t0 < DUREE_MS) {
    const rows = [...sheet.querySelectorAll('.s-line')];
    const k = rows.findIndex((r) => r.classList.contains('cur'));
    let p = null, mid = null;
    if (k >= 0) {
      const span = rows[k].firstChild.firstChild;
      p = parseFloat(span.style.getPropertyValue('--p')) / 100;
      const b = sheet.getBoundingClientRect(), r = rows[k].getBoundingClientRect();
      mid = ((r.top + r.bottom) / 2 - b.top) / b.height;
      if (!(k in out.lines)) {
        const node = span.firstChild, text = node.textContent, bx = [...span.getClientRects()];
        const total = bx.reduce((s, x) => s + x.width, 0), rg = document.createRange(), frs = [];
        for (const m of text.matchAll(/\S+/g)) {
          rg.setStart(node, m.index); rg.setEnd(node, m.index + 1);
          const c = rg.getClientRects()[0], y = (c.top + c.bottom) / 2;
          let acc = 0, f = null;
          for (const x of bx) { if (y >= x.top && y <= x.bottom) { f = (acc + c.left - x.left) / total; break; } acc += x.width; }
          frs.push(f);
        }
        out.lines[k] = { text, frs, boxes: bx.length, size: parseFloat(getComputedStyle(span).fontSize) };
      }
    }
    const d = sheet.querySelector('.s-dots');
    out.samples.push([video.currentTime, k, Number.isFinite(p) ? p : null, mid, rows.length, d ? d.textContent : null]);
    await new Promise((r) => setTimeout(r, 70));
  }
  out.screen = (document.querySelector('.screen.on') || {}).id;
  out.cls = sheet.className;
  out.tr = sheet.querySelectorAll('.s-tr').length;
  return JSON.stringify(out);
})()
"""


class Onglet:
    """Un onglet de Chrome, piloté par son port de mise au point."""

    def __init__(self, ws):
        self.ws, self.n, self.erreurs = ws, 0, []

    async def appel(self, methode: str, **params) -> dict:
        self.n += 1
        n = self.n
        await self.ws.send_str(json.dumps({"id": n, "method": methode, "params": params}))
        while True:
            brut = await asyncio.wait_for(self.ws.receive(), 60)
            if brut.type != aiohttp.WSMsgType.TEXT:
                raise RuntimeError(f"onglet fermé ({brut.type})")
            m = json.loads(brut.data)
            if m.get("id") == n:
                if "error" in m:
                    raise RuntimeError(f"{methode} : {m['error'].get('message')}")
                return m.get("result", {})
            if m.get("method") == "Runtime.exceptionThrown":   # une erreur de la page elle-même
                d = m["params"]["exceptionDetails"]
                self.erreurs.append((d.get("exception") or {}).get("description") or d.get("text"))

    async def js(self, expr: str):
        r = await self.appel("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        if r.get("exceptionDetails"):
            raise RuntimeError("JS : " + json.dumps(r["exceptionDetails"], ensure_ascii=False)[:300])
        return r.get("result", {}).get("value")

    async def vu(self) -> dict:
        return json.loads(await self.js(VU))

    async def touche(self, touche: str, code: str, vk: int) -> None:
        await self.appel("Input.dispatchKeyEvent", type="keyDown", key=touche, code=code, windowsVirtualKeyCode=vk, text=touche)
        await self.appel("Input.dispatchKeyEvent", type="keyUp", key=touche, code=code, windowsVirtualKeyCode=vk)

    async def photo(self, nom: str) -> None:
        r = await self.appel("Page.captureScreenshot", format="png")
        (c.TRAVAIL / nom).write_bytes(base64.b64decode(r["data"]))


class FauxAmpli:
    """Ce que Party lit d'un ampli pour le mode écoute : s'il joue, quel morceau, et où il en est."""

    def __init__(self):
        self.state, self.playing, self.duration, self.morceau, self.base, self.depuis = "stop", False, 0, None, None, 0.0

    def jouer(self, pos: float | None) -> None:
        self.state, self.playing, self.base, self.depuis = "play", True, pos, time.monotonic()

    def pause(self, pos: float | None) -> None:
        self.state, self.playing, self.base = "pause", False, pos

    def position(self) -> float | None:
        if self.base is None:
            return None
        return self.base + (time.monotonic() - self.depuis if self.playing else 0.0)

    def song(self) -> dict | None:
        return self.morceau

    def summary(self) -> None:
        return None   # rien à montrer aux téléphones


def attendu(lignes: list[dict], ct: float, debuts) -> tuple[int, float]:
    """(ligne du moment, part du texte colorée) que la page doit montrer quand le clip en est à `ct` : la règle
    de tv.html, refaite ici. `debuts(i)` : où commence chaque mot de la ligne i dans la bande de texte."""
    i = -1
    while i + 1 < len(lignes) and lignes[i + 1]["t"] <= ct + 0.15:
        i += 1
    if i < 0:
        return -1, 0.0
    cur, frs = lignes[i], debuts(i)
    if "w" not in cur or not frs or len(frs) != len(cur["w"]) or any(f is None for f in frs):
        return i, max(0.0, min(1.0, (ct - cur["t"]) / max(0.3, cur["end"] - cur["t"])))
    mots, etapes = cur["text"].split(), []
    for k, mot in enumerate(mots):
        dernier = k + 1 == len(mots)
        t0, t1 = cur["w"][k], cur["end"] if dernier else cur["w"][k + 1]
        etapes.append((t0, frs[k]))
        plafond = max(0.35, 0.1 * len(mot))   # un mot suivi d'un silence ne met pas ce silence à se colorer
        if t1 - t0 > plafond:
            etapes.append((t0 + plafond, 1.0 if dernier else frs[k + 1]))
    etapes.append((max(cur["end"], etapes[-1][0]), 1.0))
    k = -1
    while k + 1 < len(etapes) and etapes[k + 1][0] <= ct:
        k += 1
    if k < 0:
        return i, 0.0
    if k + 1 == len(etapes):
        return i, etapes[k][1]
    (t0, x0), (t1, x1) = etapes[k], etapes[k + 1]
    return i, max(0.0, min(1.0, x0 + (x1 - x0) * (ct - t0) / max(0.001, t1 - t0)))


def proche(a, b, tol: float = 0.35) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol


async def scenario(tab: Onglet, http: aiohttp.ClientSession, party, connexions: list[str]) -> None:
    c.titre("1. la page s'ouvre")
    await tab.appel("Page.navigate", url=f"http://127.0.0.1:{PORT}/tv?mute")
    await c.jusqu_a(lambda: bool(connexions) and party.screen is not None, 20, 0.05)
    if not c.verifier(bool(connexions), "la page se charge et se branche à l'appli"):
        return
    await asyncio.sleep(0.6)
    v = await tab.vu()
    async with http.get(f"http://127.0.0.1:{PORT}/healthz") as r:
        sante = await r.json()
    c.verifier(connexions == ["embed=1&fresh=1"] and sante.get("screens") == 1 and sante.get("screen") == "pc",
               "elle se branche comme un écran du PC ouvert à l'instant (embed=1, fresh=1) et prend la main", (connexions, sante))
    c.verifier(v["ecran"] == "idle" and v["code"] == c.SALLE and not v["veille"],
               "accueil : le code de la salle, pas de veille", v)
    c.verifier(v["statut"].startswith("Relais"), "relais absent (c'est le cas de l'essai) : la page le dit", v["statut"])

    c.titre("2. l'appli de la TV se branche, puis se débranche")
    tv = await http.ws_connect(f"http://127.0.0.1:{PORT}/ws/tv")

    async def lire() -> None:
        async for _ in tv:
            pass

    lecture = asyncio.create_task(lire())
    await c.jusqu_a(lambda: party.screen_kind() == "tv", 3)
    await asyncio.sleep(0.3)
    v = await tab.vu()
    en_veille = v["veille"]
    c.verifier(party.screen_kind() == "tv" and bool(en_veille) and v["ecran"] == "idle",
               "l'appli de la TV a la main : la page reste à l'accueil et se dit en veille", v)
    await tv.close()
    await lecture
    await asyncio.sleep(0.3)
    v = await tab.vu()
    c.verifier(party.screen is None and bool(v["veille"]) and v["veille"] != en_veille,
               "l'appli de la TV se débranche : la page annonce qu'elle prendra le relais si elle ne revient pas", v["veille"])
    await c.jusqu_a(lambda: party.screen_kind() == "pc", K.SCREEN_GRACE + 4)
    await asyncio.sleep(0.3)
    v = await tab.vu()
    c.verifier(party.screen_kind() == "pc" and not v["veille"], f"… et le prend au bout de l'attente ({K.SCREEN_GRACE:g} s dans l'essai)", v["veille"])

    c.titre("3. la connexion tombe, comme quand l'appli redémarre")
    n = len(connexions)
    for ecran in list(party.embed_tvs):
        await ecran.close()
    await asyncio.sleep(0.5)
    v = await tab.vu()
    c.verifier(bool(v["statut"]) and not v["statut"].startswith("Relais"), "la page dit qu'elle a perdu l'appli", v["statut"])
    await c.jusqu_a(lambda: len(connexions) > n and party.screen is not None, 8, 0.05)
    await asyncio.sleep(0.4)
    v = await tab.vu()
    c.verifier(connexions[n:] == ["embed=1"] and party.screen_kind() == "pc" and v["ecran"] == "idle",
               "elle se rebranche d'elle-même, sans se dire neuve (pas de fresh=1), et reprend la main", (connexions[n:], v["ecran"]))

    c.titre("4. la page change sur le disque")
    await tab.js("window.essaiMarque = 'avant'; 1")
    n, vraie = len(connexions), party.tv_state

    def plus_recente() -> dict:
        s = vraie()
        s["ver"] += 1
        return s

    party.tv_state = plus_recente
    await party.state_to_tvs()
    await c.jusqu_a(lambda: len(connexions) > n and party.screen is not None, 10, 0.05)
    await asyncio.sleep(0.6)
    v = await tab.vu()
    c.verifier(v["marque"] is None and connexions[n:] == ["embed=1"] and v["ecran"] == "idle" and v["code"] == c.SALLE,
               "elle se recharge seule, sans se dire neuve pour autant, et revient à l'accueil", (v["marque"], connexions[n:]))

    c.titre("5. une chanson : annonce, clip, feuille de paroles")
    item = {"qid": 1, "id": VID, "title": "Groupe Essai - La Chanson du banc", "mode": "kara", "duration": DUREE, "by": "Essai",
            "uid": "u1", "status": "ready", "stage": "ready", "step": None, "lyrics": PAROLES}
    party.queue.append(item)
    await party.maybe_start()
    await asyncio.sleep(0.6)
    v = await tab.vu()
    c.verifier(party.now is item and v["ecran"] == "interlude", "la chanson est annoncée avant de partir", v["ecran"])
    src = party.tv_state()["now"]["src"]
    parti, fin = False, time.monotonic() + 30
    while time.monotonic() < fin and not parti:
        await asyncio.sleep(0.2)
        v = await tab.vu()
        parti = v["ecran"] == "play" and not v["video"]["pause"] and v["video"]["t"] > 0.1
    c.verifier(parti and v["video"]["src"].endswith(src) and src.endswith(f"{VID}.v{K.MID_PCT}.mp4"),
               f"le clip part, avec le fichier que l'appli désigne ({src.rsplit('/', 1)[-1]} : la voix moyenne)", v["video"])
    if parti:
        d = json.loads(await tab.js(SONDE.replace("DUREE_MS", str(int(max(1.0, 21.6 - v["video"]["t"]) * 1000)))))
        await tab.photo("page-feuille.png")
        vues = {int(k): x for k, x in d["lines"].items()}
        faux, ecarts, hauteurs, a_mots, points_bons, points_vus, comptes = 0, [], [], 0, 0, 0, set()
        premiere = LIGNES[0]["t"]
        for ct, k, p, mid, _, points in d["samples"]:
            i, voulu = attendu(LIGNES, ct, lambda j: (vues.get(j) or {}).get("frs"))
            bord = any(abs(ct - (ln["t"] - 0.15)) < 0.09 for ln in LIGNES)   # à l'instant où la ligne change
            reste = premiere - ct
            if reste > 0.25 and abs(reste - round(reste)) > 0.06:   # l'intro : un point par seconde qui reste, 4 au plus
                points_vus += 1
                points_bons += len(points or "") == (math.ceil(reste) if reste <= 4 else 0)
                comptes.add(len(points or ""))
            if k != i:
                faux += 0 if bord else 1
                continue
            if k < 0 or p is None:
                continue
            ecarts.append(abs(p - voulu))
            a_mots += "w" in LIGNES[k]
            if not bord:
                hauteurs.append(mid)
        total, ecarts, hauteurs = len(d["samples"]), np.array(ecarts or [9.0]), np.array(hauteurs or [9.0])
        classes = d["cls"].split()
        c.verifier(d["screen"] == "play" and "on" in classes and "sweep" in classes and d["samples"][0][4] == len(LIGNES),
                   f"la feuille de paroles est par-dessus le clip, en mode balayage, avec ses {len(LIGNES)} lignes", (d["screen"], d["cls"]))
        c.verifier(total > 100 and faux <= 0.03 * total and sorted(vues) == list(range(len(LIGNES))),
                   f"la ligne du moment est la bonne : {total - faux} relevés sur {total}, du début à {d['samples'][-1][0]:.1f} s du clip",
                   (faux, total, sorted(vues)))
        c.verifier(float(np.median(ecarts)) <= 0.03 and float(np.percentile(ecarts, 95)) <= 0.12 and a_mots > 40,
                   f"le balayage suit les temps des mots : écart médian {np.median(ecarts):.3f}, 95e centile {np.percentile(ecarts, 95):.3f} "
                   f"de la largeur du texte ({a_mots} relevés sur des lignes à temps de mots, {sum(1 for x in vues.values() if x['boxes'] > 1)} "
                   "ligne(s) repliée(s))")
        c.verifier(0.35 <= float(np.median(hauteurs)) <= 0.55,
                   f"la ligne du moment reste à hauteur d'œil ({np.median(hauteurs):.2f} de la hauteur de la feuille)", float(np.median(hauteurs)))
        c.verifier(points_vus > 30 and points_bons >= 0.95 * points_vus and {1, 2, 3, 4} <= comptes,
                   f"décompte de l'intro : un point par seconde qui reste, {points_bons} relevés justes sur {points_vus}", sorted(comptes))
        apres = [s for s in d["samples"] if s[0] > premiere + 0.3]
        c.verifier(bool(apres) and all(not s[5] for s in apres), "le décompte s'efface à la première ligne")
        c.verifier(d["tr"] == sum(1 for ln in LIGNES if ln.get("tr")), "la phonétique est sous la ligne en cyrillique, et seulement là", d["tr"])
        await tab.touche("+", "NumpadAdd", 107)
        await asyncio.sleep(0.3)
        plus = (await tab.vu())["toast"]
        await tab.touche("-", "NumpadSubtract", 109)
        await asyncio.sleep(0.3)
        moins = (await tab.vu())["toast"]
        c.verifier("50" in plus and str(K.MID_PCT) in moins,
                   f"niveau de la voix : le réglage part de la voix moyenne (« + » : « {plus} », puis « - » : « {moins} »)")
        await c.jusqu_a(lambda: party.now is None, DUREE + 10)
        await asyncio.sleep(0.5)
        v = await tab.vu()
        c.verifier(party.now is None and not party.queue and v["ecran"] == "idle",
                   "à la fin du clip la page le dit à l'appli, qui passe à la suite : retour à l'accueil", (v["ecran"], v["video"]))

    c.titre("6. mode écoute : le morceau que l'ampli joue, ses paroles, son horloge")
    P._get = lambda url: [dict(FICHE)]           # LRCLIB simulé
    amp = party.amp = FauxAmpli()
    amp.duration = 100
    amp.morceau = {"mid": "essai-1", "artist": "Groupe Essai", "song": "La Chanson du banc", "album": "Album d'essai", "image_url": None}

    async def heure() -> tuple[float | None, dict]:
        """L'horloge de la page (lue sur la barre d'avancement : le morceau dure 100 s), et ce qu'elle montre."""
        vu = await tab.vu()
        return (None if vu["barre"] is None or vu["ecran"] != "listen" else round(vu["barre"] * 100, 2)), vu

    amp.jouer(30.0)
    await party.listen_sync()
    await c.jusqu_a(lambda: party.listen is not None and party.listen["lyrics"] is not None, 10)
    await asyncio.sleep(2.0)
    h1, v = await heure()
    c.verifier(v["ecran"] == "listen" and v["titre"] == "La Chanson du banc" and v["lignes"] == len(ECOUTE),
               f"l'ampli joue un morceau : son titre et ses {len(ECOUTE)} lignes de paroles (LRCLIB simulé) sont à l'écran", v)
    c.verifier(proche(h1, amp.position()), f"position connue : l'horloge de la page suit celle de l'ampli ({h1} pour {amp.position():.2f})")
    if h1 is not None and all(abs(h1 + 0.15 - t) > 0.4 for t, _ in ECOUTE):
        c.verifier(v["ligne"] == max(i for i, (t, _) in enumerate(ECOUTE) if t <= h1 + 0.15), "… et la ligne du moment suit l'horloge", v["ligne"])
    vrai = amp.position()
    amp.pause(None)
    await party.state_to_tvs()                    # un état complet, sans position
    await asyncio.sleep(0.3)
    h2, _ = await heure()
    c.verifier(h2 is not None and -0.1 <= h2 - vrai <= 0.4, f"pause annoncée sans position : l'horloge garde le temps écoulé ({vrai:.2f} → {h2})")
    await asyncio.sleep(1.2)
    h3, _ = await heure()
    c.verifier(h3 == h2, f"en pause, elle ne bouge plus ({h2} → {h3})")
    amp.jouer(50.0)
    await party.state_to_tvs()
    await asyncio.sleep(1.0)
    h4, _ = await heure()
    c.verifier(proche(h4, amp.position()), f"un état avec position la recale ({h4} pour {amp.position():.2f})")
    vrai = amp.position()
    amp.pause(None)
    await party.listen_sync("state")              # le message léger « listen », sans position
    await asyncio.sleep(0.3)
    h5, _ = await heure()
    c.verifier(h5 is not None and -0.1 <= h5 - vrai <= 0.4, f"pause par message léger, sans position : elle s'arrête où elle en était ({vrai:.2f} → {h5})")
    await asyncio.sleep(1.5)
    amp.jouer(None)
    await party.state_to_tvs()
    await asyncio.sleep(0.3)
    h6, _ = await heure()
    c.verifier(h6 is not None and h5 is not None and 0.0 <= h6 - h5 <= 0.8,
               f"reprise annoncée sans position : elle repart d'où elle était, sans y ajouter la durée de la pause ({h5} → {h6})")
    await asyncio.sleep(1.0)
    h7, _ = await heure()
    c.verifier(h7 is not None and h6 is not None and proche(h7 - h6, 1.0), f"puis elle avance au rythme de l'heure ({h6} → {h7} en 1 s)")
    P._get = lambda url: []                       # rien sur LRCLIB pour le morceau suivant
    amp.morceau = {**amp.morceau, "mid": "essai-2", "song": "Un autre morceau"}
    await party.listen_sync()
    await c.jusqu_a(lambda: party.listen is not None and party.listen["lyrics"] is not None, 10)
    await asyncio.sleep(1.0)
    h8, v = await heure()
    c.verifier(h8 == 0.0 and v["titre"] == "Un autre morceau" and v["lignes"] == 0 and bool(v["sans"]),
               "autre morceau, position inconnue, pas de paroles : horloge à zéro, immobile, et la page dit qu'il n'y a pas de paroles",
               (h8, v["titre"], v["lignes"], v["sans"]))
    amp.jouer(10.0)
    await party.listen_sync("seek")
    await asyncio.sleep(1.0)
    h9, _ = await heure()
    c.verifier(proche(h9, amp.position()), f"position donnée par message léger : l'horloge s'y cale ({h9} pour {amp.position():.2f})")
    amp.state, amp.playing, amp.morceau = "stop", False, None
    await party.listen_sync()
    await asyncio.sleep(0.4)
    v = await tab.vu()
    c.verifier(party.listen is None and v["ecran"] == "idle" and v["barre"] is None, "l'ampli s'arrête : retour à l'accueil", v["ecran"])
    party.amp = None

    c.titre("7. chanson sans fiche de paroles : celles transcrites à l'oreille arrivent en route, puis sont annoncées")
    etiquette_js = "document.getElementById('ilTag').textContent"
    feuille_js = "JSON.stringify([document.getElementById('sheet').classList.contains('on'), document.querySelectorAll('#sheet .s-line').length])"
    sans = {"qid": 2, "id": VID, "title": "Groupe Essai - La Chanson du banc", "mode": "kara", "duration": DUREE, "by": "Essai",
            "uid": "u1", "status": "ready", "stage": "ready", "step": "sans paroles", "lyrics": {"found": False, "lines": [], "offset": 0.0}}
    party.queue.append(sans)
    await party.maybe_start()
    await asyncio.sleep(0.6)
    etiquette = await tab.js(etiquette_js)
    c.verifier(party.now is sans and "introuvables" in (etiquette or ""), "elle est annoncée sans paroles", etiquette)
    parti, fin = False, time.monotonic() + 30
    while time.monotonic() < fin and not parti:
        await asyncio.sleep(0.2)
        v = await tab.vu()
        parti = v["ecran"] == "play" and not v["video"]["pause"] and v["video"]["t"] > 0.1
    feuille = json.loads(await tab.js(feuille_js))
    c.verifier(parti and feuille == [False, 0], "le clip joue sans feuille de paroles", feuille)
    entendues = {**PAROLES, "heard": True, "partial": True}
    sans["lyrics"] = entendues
    await party.to_tvs({"t": "lyrics", "qid": 2, "lyrics": entendues})   # ce que karaoke.hearer envoie quand elles arrivent
    await party.to_tvs({"t": "toast", "text": K.heard_note(entendues)})
    await asyncio.sleep(0.5)
    feuille, v = json.loads(await tab.js(feuille_js)), await tab.vu()
    c.verifier(feuille == [True, len(LIGNES)] and v["ecran"] == "play" and not v["video"]["pause"],
               f"les paroles arrivent en route : la feuille apparaît avec ses {len(LIGNES)} lignes, le clip continue", (feuille, v["ecran"]))
    c.verifier(v["toast"] == K.heard_note(entendues) and "il en manque" in v["toast"], "… avec un mot qui dit ce qu'elles valent", v["toast"])
    await party.advance(2)
    await asyncio.sleep(0.5)
    encore = {**sans, "qid": 3, "step": None, "lyrics": {**PAROLES, "heard": True}}
    party.queue.append(encore)
    await party.maybe_start()
    await asyncio.sleep(0.6)
    etiquette, v = await tab.js(etiquette_js), await tab.vu()
    c.verifier(party.now is encore and v["ecran"] == "interlude" and (etiquette or "").endswith("paroles transcrites à l'oreille"),
               "à son passage suivant, l'annonce de la chanson dit d'où viennent les paroles", etiquette)
    c.verifier(v["toast"] == K.heard_note(encore["lyrics"]), "… et le mot d'avertissement revient au départ", v["toast"])
    await party.advance(3)
    await asyncio.sleep(0.5)
    v = await tab.vu()
    c.verifier(party.now is None and v["ecran"] == "idle", "chanson passée : retour à l'accueil", v["ecran"])

    c.titre("8. la page elle-même")
    await tab.vu()   # laisse arriver les dernières erreurs
    c.verifier(not tab.erreurs, "aucune erreur JavaScript du début à la fin", tab.erreurs[:3])


async def essai() -> None:
    fond, chant = c.accompagnement(DUREE, 0.2), c.voix(DUREE, [(ln["t"], ln["end"]) for ln in LIGNES], niveau=0.25)
    c.chanson(VID, DUREE, fond=fond, chant=chant)
    P.mux(K.CACHE / f"{VID}.mp4", fond + P.MID_VOICE * chant, K.CACHE / f"{VID}.v{K.MID_PCT}.mp4")
    K.ensure_audio_extras(VID)
    party, connexions = K.Party(c.SALLE, c.RELAIS), []

    async def ws_tv(request):
        # ce que la page annonce en se branchant, dans un ordre fixe ; « ctl=1 » (elle prend les réglages faits
        # depuis un téléphone, voir l'essai telephones) est laissé de côté : la page d'avant ne le dit pas
        connexions.append("&".join(sorted(f"{k}={v}" for k, v in request.query.items() if k != "ctl")))
        return await K.ws_tv(request)

    app = web.Application()
    app["party"] = party
    app.router.add_get("/tv", K.tv_page)
    app.router.add_get("/ws/tv", ws_tv)
    app.router.add_get("/qr.svg", K.qr_svg)
    app.router.add_get("/media/{name}", K.media)
    app.router.add_get("/healthz", K.healthz)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    c.note(f"navigateur : {CHROME.name}")
    chrome = subprocess.Popen(
        [str(CHROME), "--headless=new", f"--remote-debugging-port={PORT_CHROME}", f"--user-data-dir={c.TRAVAIL / 'chrome'}",
         "--mute-audio", "--autoplay-policy=no-user-gesture-required", "--no-first-run", "--no-default-browser-check",
         "--disable-extensions", "--disable-sync", "--disable-default-apps", "--disable-background-networking",
         "--disable-component-update", "--disable-domain-reliability", "--disable-client-side-phishing-detection",
         "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", "--window-size=1280,720",
         "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
         "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with aiohttp.ClientSession() as http:
            pages = []
            for _ in range(80):
                try:
                    async with http.get(f"http://127.0.0.1:{PORT_CHROME}/json") as r:
                        pages = [p for p in await r.json(content_type=None) if p.get("type") == "page"]
                    if pages:
                        break
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(0.25)
            if not c.verifier(bool(pages), "le Chrome d'essai répond sur son port de mise au point"):
                return
            async with http.ws_connect(pages[0]["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                tab = Onglet(ws)
                await tab.appel("Runtime.enable")
                await tab.appel("Page.enable")
                try:
                    await scenario(tab, http, party, connexions)
                except Exception as e:   # page muette, onglet fermé… : un échec de l'essai, avec son bilan
                    c.verifier(False, f"essai interrompu : {type(e).__name__} : {str(e)[:300]}")
    finally:
        chrome.terminate()
        try:
            chrome.wait(8)
        except subprocess.TimeoutExpired:
            chrome.kill()
        await runner.cleanup()
        await asyncio.sleep(1.0)   # le temps que Chrome rende les fichiers de son profil


asyncio.run(essai())
c.bilan()
