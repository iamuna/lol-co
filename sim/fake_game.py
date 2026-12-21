"""Fake League match served in the Live Client Data API format, for testing without the game.

python -m sim.fake_game --port 29990 --speed 60
Not real match data. Everything here is invented.
"""
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LENGTH = 1710.0
END_HOLD = 4.0          # real seconds the end screen stays up, so the end event can be seen at any speed
ROLES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
BLUE = ["Garen", "Vi", "Ahri", "Jinx", "Leona"]
RED = ["Darius", "Lee Sin", "Zed", "Caitlyn", "Thresh"]
MY_DEATHS = [390, 555, 1140, 1385]          # Ahri, the simulated player
OTHER_KILLS = [(410, "Blue3", "Red2"), (820, "Red1", "Blue0"), (825, "Blue1", "Red1"),
               (1380, "Red0", "Blue4"), (1500, "Blue3", "Red0"), (1505, "Blue2", "Red2"),
               (1512, "Blue2", "Red4")]


def _events(t):
    raw = [(0.0, "GameStart", {}), (30.0, "MinionsSpawning", {})]
    raw += [(d, "ChampionKill", {"KillerName": "Red2", "VictimName": "Blue2", "Assisters": []}) for d in MY_DEATHS]
    raw += [(a, "ChampionKill", {"KillerName": k, "VictimName": v, "Assisters": []}) for a, k, v in OTHER_KILLS]
    raw += [(430.0, "DragonKill", {"DragonType": "Fire", "Stolen": "False", "KillerName": "Red1", "Assisters": []}),
            (900.0, "TurretKilled", {"TurretKilled": "Turret_T1_C_05_A", "KillerName": "Red2", "Assisters": []}),
            (1410.0, "BaronKill", {"Stolen": "False", "KillerName": "Red1", "Assisters": []}),
            (LENGTH - 8, "GameEnd", {"Result": "Lose"})]
    raw.sort(key=lambda e: e[0])
    return [{"EventID": i, "EventName": n, "EventTime": float(a), **x}
            for i, (a, n, x) in enumerate(raw) if a <= t]


def _player(side, i, t, events):
    name = f"{side}{i}"
    kills = [e for e in events if e["EventName"] == "ChampionKill"]
    died = [e["EventTime"] for e in kills if e["VictimName"] == name]
    respawn = max(0.0, died[-1] + 10 + t / 60 - t) if died else 0.0
    level = min(18, 1 + int(t / 95))
    rate = {"JUNGLE": 5.5, "UTILITY": 0.9}.get(ROLES[i], 7.2)
    if name == "Blue2":
        rate, level = 5.2, max(1, level - (1 if t > 600 else 0))
    items = [{"itemID": 1056, "displayName": "Doran's Ring", "count": 1, "slot": 0,
              "price": 400, "canUse": False, "consumable": False}]
    if t > 700:
        items.append({"itemID": 3020, "displayName": "Sorcerer's Shoes", "count": 1, "slot": 1,
                      "price": 1100, "canUse": False, "consumable": False})
    return {"championName": (BLUE if side == "Blue" else RED)[i], "isBot": False,
            "isDead": respawn > 0, "items": items, "level": level, "position": ROLES[i],
            "rawChampionName": "", "respawnTimer": respawn, "riotId": f"{name}#SIM",
            "riotIdGameName": name, "riotIdTagLine": "SIM", "summonerName": f"{name}#SIM",
            "runes": {}, "summonerSpells": {}, "skinID": 0,
            "scores": {"assists": 0, "creepScore": int(max(0, t - 65) / 60 * rate),
                       "deaths": len(died), "kills": sum(e["KillerName"] == name for e in kills),
                       "wardScore": round(t / 60 * (0.25 if name == "Blue2" else 0.8), 1)},
            "team": "ORDER" if side == "Blue" else "CHAOS"}


def snapshot(t):
    events = _events(t)
    players = [_player(s, i, t, events) for s in ("Blue", "Red") for i in range(5)]
    mine = players[2]
    # Gold builds up and is spent on five recalls.
    last_buy = max([b for b in (0, 400, 700, 1150, 1400) if b <= t])
    hp = 0.0 if mine["isDead"] else 900.0
    return {"activePlayer": {"abilities": {}, "currentGold": 500 * (t < 20) + (t - last_buy) * 5.8,
                             "level": mine["level"], "fullRunes": {}, "riotId": "Blue2#SIM",
                             "riotIdGameName": "Blue2", "riotIdTagLine": "SIM", "summonerName": "Blue2#SIM",
                             "championStats": {"currentHealth": hp, "maxHealth": 1400.0,
                                               "resourceValue": 400.0, "resourceMax": 900.0}},
            "allPlayers": players, "events": {"Events": events},
            "gameData": {"gameMode": "CLASSIC", "gameTime": t, "mapName": "Map11",
                         "mapNumber": 11, "mapTerrain": "Default"}}


class FakeGame:
    def __init__(self, port=0, speed=60.0, start=0.0):
        self.speed, self.offset, self.began = speed, start, time.monotonic()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                t = outer.now()
                if self.path != "/liveclientdata/allgamedata" or t > LENGTH:
                    self.send_error(404)
                    return
                body = json.dumps(snapshot(t)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def now(self):
        """Game time, frozen on the end screen for END_HOLD real seconds, then past LENGTH."""
        real = time.monotonic() - self.began
        t = self.offset + real * self.speed
        if t < LENGTH:
            return t
        over = real - (LENGTH - self.offset) / self.speed
        return LENGTH if over < END_HOLD else LENGTH + 1

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def close(self):
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=29990)
    p.add_argument("--speed", type=float, default=60.0)
    p.add_argument("--start", type=float, default=0.0, help="game seconds to start at")
    a = p.parse_args()
    g = FakeGame(a.port, a.speed, a.start).start()
    print(f"Fake match at {g.url}, {a.speed:g}x speed", flush=True)
    while g.now() <= LENGTH:
        time.sleep(1)
    time.sleep(5)
