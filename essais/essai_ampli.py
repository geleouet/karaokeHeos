"""L'ampli HEOS vu par heos.py, contre un faux ampli local : aucun vrai appareil n'est joint.

Vérifie : ce qui compte comme « un morceau que l'ampli joue » (pas une entrée, pas une radio sans artiste) ;
la liaison et l'état lu ; le volume par pas, le plafond que les téléphones ne dépassent pas, la baisse
toujours possible, le silence, les autres lecteurs ignorés ; le suivi du morceau et de sa position (lecture,
pause, reprise, saut) ; la liaison perdue puis reprise ; l'ampli qui ne répond plus aux commandes.
Une bonne part de la durée de l'essai est de l'attente : le faux ampli, comme le vrai, parle une fois par seconde.
"""

import asyncio
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # lancé avec python -I : le dossier n'y est pas
import _commun as c

CLASSE = "rapide"

heos = c.appli("heos")
PID = "-42"
PORT = c.port()


class FauxAmpli:
    def __init__(self):
        self.level, self.mute, self.state = 27, "off", "stop"
        self.media = {"type": "station", "song": "Optical In 1", "station": "Optical In 1", "artist": "", "mid": "inputs/optical_in_1", "sid": 1027}
        self.writers, self.sent, self.server = set(), [], None
        self.t0 = None          # instant où le morceau en cours a commencé (None : rien ne joue)
        self.silent = False

    async def start(self, port):
        self.server = await asyncio.start_server(self.client, "127.0.0.1", port)

    async def stop(self):
        self.server.close()
        for w in list(self.writers):
            w.close()
        await self.server.wait_closed()

    def emit(self, command, message, payload=None):
        m = {"heos": {"command": command, "message": message}}
        if payload is not None:
            m["heos"]["result"] = "success"
            m["payload"] = payload
        elif not command.startswith("event/"):
            m["heos"]["result"] = "success"
        data = (json.dumps(m) + "\r\n").encode()
        for w in list(self.writers):
            w.write(data)

    async def client(self, reader, writer):
        self.writers.add(writer)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                cmd = line.decode().strip().removeprefix("heos://")
                name, _, query = cmd.partition("?")
                q = heos.fields(query)
                self.sent.append(cmd)
                if self.silent:
                    continue
                if name == "player/get_players":
                    self.emit(name, "", [{"name": "Faux ampli", "pid": int(PID), "model": "essai", "ip": "127.0.0.1"}])
                elif name == "player/get_volume":
                    self.emit(name, f"pid={PID}&level={self.level}")
                elif name == "player/get_mute":
                    self.emit(name, f"pid={PID}&state={self.mute}")
                elif name == "player/get_play_state":
                    self.emit(name, f"pid={PID}&state={self.state}")
                elif name == "player/get_now_playing_media":
                    self.emit(name, f"pid={PID}", self.media)
                elif name == "player/set_volume":
                    self.emit(name, "command under process")      # comme le vrai : d'abord « en cours », puis le résultat
                    self.level = int(q["level"])
                    self.emit(name, f"pid={PID}&level={self.level}")
                    self.emit("event/player_volume_changed", f"pid={PID}&level={self.level}&mute={self.mute}")
                elif name == "player/set_mute":
                    self.mute = q["state"]
                    self.emit(name, f"pid={PID}&state={self.mute}")
                    self.emit("event/player_volume_changed", f"pid={PID}&level={self.level}&mute={self.mute}")
                else:
                    self.emit(name, query)
        except (ConnectionError, OSError):
            pass
        finally:
            self.writers.discard(writer)

    async def ticker(self):
        """Comme le vrai : la position une fois par seconde, tronquée à la seconde, avec un retard variable."""
        while True:
            await asyncio.sleep(1.0)
            if self.state == "play" and self.t0 is not None:
                pos = int(time.monotonic() - self.t0) * 1000
                await asyncio.sleep(random.uniform(0.0, 0.25))
                self.emit("event/player_now_playing_progress", f"pid={PID}&cur_pos={pos}&duration=200000")


def sans_liaison() -> None:
    c.titre("0. sans liaison : ce qui compte comme un morceau, l'adresse retenue")
    amp = heos.Amp()
    morceau = {"type": "station", "song": "Chanson d'essai", "artist": "Artiste d'essai", "album": "Album d'essai", "mid": "1234567", "sid": 5,
               "station": "Artiste d'essai"}
    amp.media = dict(morceau)
    c.verifier(amp.song() is None and amp.summary() is None and amp.position() is None and not amp.playing,
               "ampli non relié : ni morceau, ni volume, ni position")
    amp.connected = True
    c.verifier(amp.song() == morceau, "morceau d'un service de musique annoncé comme « station » (titre, artiste, numéro) : c'est un morceau")
    amp.media = {**morceau, "type": "song"}
    c.verifier(amp.song() is not None, "morceau annoncé comme « song » : c'est un morceau")
    amp.media = {"type": "station", "song": "Optical In 1", "station": "Optical In 1", "artist": "", "mid": "inputs/optical_in_1", "sid": 1027}
    c.verifier(amp.song() is None, "entrée optique (le son de la TV) : pas un morceau")
    amp.media = {**morceau, "mid": "inputs/aux_in_1"}
    c.verifier(amp.song() is None, "une entrée de l'ampli n'est jamais un morceau, même avec un titre et un artiste")
    amp.media = {"type": "station", "song": "Radio d'essai", "artist": "", "mid": "s1234", "sid": 3}
    c.verifier(amp.song() is None, "radio qui ne donne pas d'artiste : pas un morceau")
    amp.media = {**morceau, "type": "autre"}
    c.verifier(amp.song() is None, "genre inconnu : pas un morceau")
    c.verifier(heos.fields("pid=1&level=27&mute=off") == {"pid": "1", "level": "27", "mute": "off"} and heos.fields("") == {}
               and heos.fields("pid=1&song=") == {"pid": "1", "song": ""}, "lecture des champs d'un message de l'ampli")
    memo = c.TRAVAIL / "ampli.json"
    retenu = heos.Amp(memo)
    c.verifier(retenu._remembered() is None, "pas de fichier : aucune adresse retenue")
    retenu._remember("127.0.0.1", "Faux ampli")
    c.verifier(retenu._remembered() == "127.0.0.1", "adresse retenue d'une fois sur l'autre")
    for contenu in ('{"host": "ampli.exemple.invalid"}', '{"host": 12}', "pas du JSON", "{}"):
        memo.write_text(contenu, encoding="utf-8")
        c.verifier(retenu._remembered() is None, f"fichier « {contenu} » : rien n'est retenu (seule une adresse en chiffres l'est)")
    memo.unlink()


async def main() -> None:
    random.seed(7)
    fake = FauxAmpli()
    await fake.start(PORT)
    tick = asyncio.create_task(fake.ticker())
    seen = []

    async def on_change(kind):
        seen.append(kind)

    # adresse imposée : ni découverte sur le réseau, ni fichier
    amp = heos.Amp(None, on_change, max_level=45, step=2, host="127.0.0.1", port=PORT)
    run = asyncio.create_task(amp.run())
    try:
        c.titre("1. liaison")
        if not c.verifier(await c.jusqu_a(lambda: amp.connected, 5), "liaison établie avec le faux ampli"):
            return
        c.verifier(amp.summary() == {"name": "Faux ampli", "level": 27, "mute": False, "max": 45}, "état lu : nom, volume, silence, plafond", amp.summary())
        c.verifier(amp.song() is None and amp.position() is None and not amp.playing, "entrée de l'ampli : pas de morceau à suivre")
        c.verifier("system/register_for_change_events?enable=on" in fake.sent and seen == ["link"],
                   "abonnement aux évènements demandé, liaison annoncée à l'appli", (fake.sent[:2], seen))
        avant = len(fake.sent)

        c.titre("2. volume")
        c.verifier(await amp.nudge(True) and await c.jusqu_a(lambda: amp.level == 29, 5) and "volume" in seen, "un cran de plus : 27 → 29, annoncé à l'appli")
        c.verifier(await amp.nudge(False) and await c.jusqu_a(lambda: amp.level == 27, 5), "un cran de moins : 29 → 27")
        fake.level = 44
        fake.emit("event/player_volume_changed", f"pid={PID}&level=44&mute=off")
        await c.jusqu_a(lambda: amp.level == 44, 5)
        c.verifier(await amp.nudge(True) and await c.jusqu_a(lambda: amp.level == 45, 5), "de 44, un cran de plus s'arrête au plafond (45), qui reste atteignable")
        n = len(fake.sent)
        c.verifier(not await amp.nudge(True) and len(fake.sent) == n, "au-delà du plafond : refus, sans rien envoyer à l'ampli")
        fake.level = 60
        fake.emit("event/player_volume_changed", f"pid={PID}&level=60&mute=off")   # monté à la télécommande
        await c.jusqu_a(lambda: amp.level == 60, 5)
        c.verifier(not await amp.nudge(True) and await amp.nudge(False) and await c.jusqu_a(lambda: amp.level == 58, 5),
                   "volume monté à 60 à la télécommande : pas de hausse, la baisse reste possible (58)")
        c.verifier(not await amp.set_level(100) and amp.level == 58, "volume 100 demandé : refusé")
        c.verifier(await amp.set_mute(True) and await c.jusqu_a(lambda: amp.mute is True, 5)
                   and await amp.set_mute(False) and await c.jusqu_a(lambda: amp.mute is False, 5), "silence mis puis levé")
        fake.emit("event/player_volume_changed", "pid=999&level=5&mute=on")            # un autre lecteur de la maison
        await asyncio.sleep(0.2)
        c.verifier(amp.level == 58 and amp.mute is False, "volume d'un autre lecteur de la maison : ignoré")
        envoyees = sorted({cmd.split("?")[0] for cmd in fake.sent[avant:]})
        c.verifier(envoyees == ["player/set_mute", "player/set_volume"], "seules commandes envoyées : volume et silence", envoyees)

        c.titre("3. morceau et position")
        seen.clear()
        fake.media = {"type": "song", "song": "Chanson d'essai", "artist": "Artiste d'essai", "album": "Album d'essai",
                      "image_url": "http://127.0.0.1/x.jpg", "mid": "123", "sid": 5}
        fake.state, fake.t0 = "play", time.monotonic()
        fake.emit("event/player_state_changed", f"pid={PID}&state=play")
        fake.emit("event/player_now_playing_changed", f"pid={PID}")
        vu = await c.jusqu_a(lambda: amp.song() is not None and amp.playing, 5)
        c.verifier(vu and "media" in seen and "state" in seen, "nouveau morceau et mise en lecture vus, annoncés à l'appli", seen)
        if not vu:
            return
        await asyncio.sleep(6.5)
        errs = []
        for _ in range(20):
            errs.append(amp.position() - (time.monotonic() - fake.t0))
            await asyncio.sleep(0.1)
        c.verifier(amp.duration == 200.0 and max(abs(e) for e in errs) < 0.5 and max(errs) < 0.05,
                   f"durée lue (200 s) ; position après 6 s : de {min(errs):+.2f} à {max(errs):+.2f} s de la vraie, jamais en avance")

        seen.clear()
        at = time.monotonic() - fake.t0
        fake.state = "pause"
        fake.emit("event/player_state_changed", f"pid={PID}&state=pause")
        await c.jusqu_a(lambda: not amp.playing, 5)
        p1 = amp.position()
        await asyncio.sleep(1.2)
        c.verifier(not amp.playing and amp.position() == p1 and p1 is not None and abs(p1 - at) < 0.4,
                   f"pause : position figée à {p1 if p1 is None else round(p1, 1)} s (vraie : {at:.1f})")
        fake.state, fake.t0 = "play", time.monotonic() - at
        fake.emit("event/player_state_changed", f"pid={PID}&state=play")
        await c.jusqu_a(lambda: amp.playing, 5)
        await asyncio.sleep(3.3)
        e = amp.position() - (time.monotonic() - fake.t0)
        c.verifier(amp.playing and -0.6 < e < 0.05, f"reprise : écart de position {e:+.2f} s")

        seen.clear()
        fake.t0 = time.monotonic() - 120                                              # saut à 2 min
        vu = await c.jusqu_a(lambda: "seek" in seen and abs(amp.position() - (time.monotonic() - fake.t0)) < 1.3, 4)
        await asyncio.sleep(3.3)
        e = amp.position() - (time.monotonic() - fake.t0)
        c.verifier(vu and -1.3 < e < 0.05,
                   f"saut à 2 min vu et annoncé, écart {e:+.2f} s (au pire une seconde : le faux ampli tronque la position à la seconde)")

        c.titre("4. liaison perdue, reprise, ampli qui ne répond plus")
        seen.clear()
        await fake.stop()
        perdue = await c.jusqu_a(lambda: not amp.connected and "link" in seen, 5)
        c.verifier(perdue and amp.summary() is None and amp.song() is None and not await amp.nudge(True),
                   "liaison perdue : vue, annoncée ; plus de volume ni de morceau, commande refusée")
        fake = FauxAmpli()
        fake.level = 31
        await fake.start(PORT)
        reprise = await c.jusqu_a(lambda: amp.connected and amp.level == 31, 15)
        c.verifier(reprise, "liaison reprise toute seule, volume relu (31)")
        if reprise:
            fake.silent = True                                                        # l'ampli ne répond plus aux commandes
            t = time.monotonic()
            refus = not await amp.nudge(True)
            c.verifier(refus and 5 < time.monotonic() - t < 8, f"ampli muet aux commandes : refus au bout de {time.monotonic() - t:.1f} s, sans erreur")
    finally:
        run.cancel()
        tick.cancel()
        await asyncio.gather(run, tick, return_exceptions=True)
        await fake.stop()


sans_liaison()
asyncio.run(main())
c.bilan()
