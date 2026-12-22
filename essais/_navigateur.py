"""Un Chrome sans fenêtre pour les essais de la classe « navigateur » : le trouver, le lancer, piloter un onglet.

Chrome (à défaut Edge) est lancé avec un profil neuf dans le dossier de travail de l'essai, muet et sans réseau :
toute résolution de nom y échoue, seul 127.0.0.1 répond. La variable KARAOKE_CHROME dit où il est s'il n'est pas à
sa place habituelle.
"""

import asyncio
import base64
import json
import os
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp

import _commun as c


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

    async def touche(self, touche: str, code: str, vk: int) -> None:
        await self.appel("Input.dispatchKeyEvent", type="keyDown", key=touche, code=code, windowsVirtualKeyCode=vk, text=touche)
        await self.appel("Input.dispatchKeyEvent", type="keyUp", key=touche, code=code, windowsVirtualKeyCode=vk)

    async def photo(self, nom: str) -> None:
        r = await self.appel("Page.captureScreenshot", format="png")
        (c.TRAVAIL / nom).write_bytes(base64.b64decode(r["data"]))


@asynccontextmanager
async def onglet(chrome: Path, port: int, http: aiohttp.ClientSession, taille: tuple[int, int] = (1280, 720), genre=Onglet):
    """Lance le Chrome d'essai sur son port de mise au point et rend son onglet (un `genre`, Onglet par défaut),
    ou None s'il ne répond pas. Chrome est arrêté à la sortie."""
    proc = subprocess.Popen(
        [str(chrome), "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={c.TRAVAIL / 'chrome'}",
         "--mute-audio", "--autoplay-policy=no-user-gesture-required", "--no-first-run", "--no-default-browser-check",
         "--disable-extensions", "--disable-sync", "--disable-default-apps", "--disable-background-networking",
         "--disable-component-update", "--disable-domain-reliability", "--disable-client-side-phishing-detection",
         "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", f"--window-size={taille[0]},{taille[1]}",
         "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
         "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        pages = []
        for _ in range(80):
            try:
                async with http.get(f"http://127.0.0.1:{port}/json") as r:
                    pages = [p for p in await r.json(content_type=None) if p.get("type") == "page"]
                if pages:
                    break
            except aiohttp.ClientError:
                pass
            await asyncio.sleep(0.25)
        if not pages:
            yield None
            return
        async with http.ws_connect(pages[0]["webSocketDebuggerUrl"], max_msg_size=0) as ws:
            tab = genre(ws)
            await tab.appel("Runtime.enable")
            await tab.appel("Page.enable")
            yield tab
    finally:
        proc.terminate()
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.kill()
        await asyncio.sleep(1.0)   # le temps que Chrome rende les fichiers de son profil
