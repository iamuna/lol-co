"""Records one player's game from Live Client Data snapshots into a JSON file.

No player names are ever written: they are replaced with champion names.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from pathlib import Path

SCHEMA = 1
SAMPLE_EVERY = 10.0      # game seconds
SAVE_EVERY = 30.0        # game seconds
MIN_GAME = 300.0         # shorter games are not kept
BACKWARDS = 10.0         # game clock jumping back more than this suggests a new game
MAX_PAUSE = 30 * 60.0    # wall time a game may stand still and still be the same game
PARTIAL_NAME = "current.partial"
UNKNOWN = "unknown"

_NAME_KEYS = {"KillerName", "VictimName", "Recipient", "Acer"}
_SAFE_KEYS = {"EventName", "DragonType", "TurretKilled", "InhibKilled", "InhibRespawned",
              "InhibRespawningSoon", "Stolen", "Result", "AcingTeam"}
_ENTITY = re.compile(r"^(Minion|Turret|Barracks|Inhib|HQ|Nexus|SRU|TT|HA|Dragon|Baron|Herald)_", re.I)
_ROUTINE_EVENTS = {"GameStart", "MinionsSpawning"}


# ---------------------------------------------------------------- safe access
def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _int(value):
    value = _num(value)
    return None if value is None else int(value)


def _str(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _players(snapshot) -> list[dict]:
    return [p for p in _list(_dict(snapshot).get("allPlayers")) if isinstance(p, dict)]


def _me(snapshot) -> dict | None:
    active = _dict(_dict(snapshot).get("activePlayer"))
    for key in ("riotId", "summonerName"):
        wanted = _str(active.get(key))
        if wanted:
            for player in _players(snapshot):
                if _str(player.get(key)) == wanted:
                    return player
    return None


def _events(snapshot) -> list[dict]:
    events = _list(_dict(_dict(snapshot).get("events")).get("Events"))
    return [e for e in events if isinstance(e, dict) and _int(e.get("EventID")) is not None]


def _role(player) -> str:
    role = _str(_dict(player).get("position")).upper()
    return role if role in ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY") else ""


# ------------------------------------------------------------- anonymisation
def _name_map(players) -> dict:
    """Every spelling of a player's name -> player, or None when two players share it."""
    names: dict = {}
    for player in players:
        spellings = set()
        for key in ("riotId", "summonerName", "riotIdGameName"):
            name = _str(player.get(key))
            if name:
                spellings |= {name, name.split("#")[0].strip()}
        for name in spellings - {""}:
            names[name] = None if name in names else player
    return names


def _clean_event(event: dict, names: dict, me: dict) -> dict:
    out = {"EventID": _int(event.get("EventID")), "EventName": _str(event.get("EventName")),
           "EventTime": _num(event.get("EventTime"))}

    def label(name):
        player = names.get(name)
        if player is not None:
            return _str(player.get("championName")) or UNKNOWN
        if name not in names and _ENTITY.match(name):
            return name
        return UNKNOWN

    for key, value in event.items():
        if key in out:
            continue
        if key in _NAME_KEYS:
            name = _str(value)
            if not name:
                continue
            out[key] = label(name)
            player = names.get(name)
            if player is not None:
                prefix = key.removesuffix("Name")
                out[prefix + "Team"] = _str(player.get("team"))
                out[prefix + "IsMe"] = player is me
        elif key == "Assisters":
            assisters = [_str(a) for a in _list(value)]
            out[key] = [label(a) for a in assisters if a]
            out["AssistedByMe"] = any(names.get(a) is me for a in assisters if a)
        elif key in _SAFE_KEYS:
            if isinstance(value, (str, bool, int, float)):
                out[key] = value
        elif _num(value) is not None:
            out[key] = value
        # Any other text might hold a name, so it is dropped.
    return out


def _unresolved(event: dict) -> bool:
    return any(event.get(k) == UNKNOWN for k in _NAME_KEYS) or UNKNOWN in event.get("Assisters", [])


def _same_event(a: dict, b: dict) -> bool:
    ta, tb = _num(a.get("EventTime")), _num(b.get("EventTime"))
    if a.get("EventName") != b.get("EventName"):
        return False
    return ta == tb if ta is None or tb is None else abs(ta - tb) <= 1.0


# ------------------------------------------------------------------ sampling
def _stats(player: dict) -> dict:
    scores = _dict(player.get("scores"))
    items = [_str(i.get("displayName")) for i in _list(player.get("items"))
             if isinstance(i, dict) and i.get("slot") != 6]  # slot 6 is the trinket
    dead = player.get("isDead")
    return {"cs": _int(scores.get("creepScore")), "k": _int(scores.get("kills")),
            "d": _int(scores.get("deaths")), "a": _int(scores.get("assists")),
            "level": _int(player.get("level")), "items": [i for i in items if i],
            "dead": dead if isinstance(dead, bool) else None}


def _opponent(players, me) -> dict | None:
    role, team = _role(me), _str(me.get("team"))
    if not role or not team:
        return None
    found = [p for p in players if _role(p) == role and _str(p.get("team")) not in ("", team)]
    return found[0] if len(found) == 1 else None


def _team_kills(players, team: str):
    mine, theirs = [], []
    for player in players:
        kills = _int(_dict(player.get("scores")).get("kills"))
        side = _str(player.get("team"))
        if kills is not None and side:
            (mine if side == team else theirs).append(kills)
    return (sum(mine) if mine else None), (sum(theirs) if theirs else None)


def _sample(snapshot, me: dict, t: float) -> dict:
    players = _players(snapshot)
    out = {"t": round(t, 1), **_stats(me)}
    out["gold"] = _int(_dict(snapshot.get("activePlayer")).get("currentGold"))
    ward = _num(_dict(me.get("scores")).get("wardScore"))
    out["ward"] = None if ward is None else round(ward, 1)
    out["team_kills"], out["enemy_kills"] = _team_kills(players, _str(me.get("team")))
    opponent = _opponent(players, me)
    out["opp"] = {"champion": _str(opponent.get("championName")), **_stats(opponent)} if opponent else None
    return out


def _runes(snapshot) -> dict:
    full = _dict(_dict(snapshot.get("activePlayer")).get("fullRunes"))

    def name(value):
        return _str(_dict(value).get("displayName"))

    runes = {"keystone": name(full.get("keystone")), "primary": name(full.get("primaryRuneTree")),
             "secondary": name(full.get("secondaryRuneTree")),
             "all": [n for n in map(name, _list(full.get("generalRunes"))) if n]}
    return runes if any(runes.values()) else {}


# --------------------------------------------------------------------- files
def _write_atomic(path: Path, data: dict) -> bool:
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        return False
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return True
        except OSError:      # Windows: a scanner or reader may hold the file for a moment
            time.sleep(0.02)
    return False


def load_game(path: Path) -> dict | None:
    """Read a recorded game; None when missing, damaged or not one of ours."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return None
    valid = (
        all(isinstance(data.get(k), str)
            for k in ("file", "champion", "role", "team", "opponent", "mode", "result"))
        and all(_num(data.get(k)) is not None for k in ("duration", "started_at", "updated_at"))
        and all(isinstance(data.get(k), list) for k in ("samples", "events", "roster"))
        and all(isinstance(data.get(k), dict) for k in ("death_gold", "runes"))
        and "map" in data and "ended" in data and data["file"]
        and all(isinstance(e, dict) and "EventID" in e for e in data["events"])
        and all(isinstance(s, dict) and _num(s.get("t")) is not None for s in data["samples"]))
    return data if valid else None


class Recorder:
    """Call update() about once a second and finish() when the game is gone.

    `saved` lists every game file written by this instance, including ones finalised
    because a different game started. `clock` is replaceable for tests.
    """

    def __init__(self, folder: Path, clock=time.time):
        self.folder = Path(folder)
        self.partial = self.folder / PARTIAL_NAME
        self.saved: list[Path] = []
        self._clock = clock
        self._data: dict | None = None
        self._closed: dict | None = None    # ended game whose snapshots may linger
        self._saved_at: float | None = None

    # ---------------------------------------------------------------- public
    def update(self, snapshot) -> None:
        if not isinstance(snapshot, dict):
            return
        me = _me(snapshot)
        t = _num(_dict(snapshot.get("gameData")).get("gameTime"))
        if me is None or not _str(me.get("championName")) or t is None or t < 0:
            return
        if self._data is not None and not self._same_game(self._data, snapshot, me, t):
            self._finalise(self._data)
            self._data = None
        if self._data is None and not self._begin(snapshot, me, t):
            return
        self._record(snapshot, me, t)

    def finish(self) -> Path | None:
        """Save the current game. None when there is none or it lasted under 5 minutes."""
        data, self._data = self._data, None
        if data is None:
            return None
        if data["duration"] < MIN_GAME and not data["ended"]:
            # Possibly just a disconnect: keep the partial so a reconnect can continue it.
            _write_atomic(self.partial, data)
            return None
        return self._finalise(data)

    def recover(self) -> Path | None:
        """Turn a partial left by a crash into a saved game. Call when no game is running."""
        if self._data is not None:
            return None
        data = load_game(self.partial)
        return self._finalise(data) if data else None

    # -------------------------------------------------------------- identity
    def _same_game(self, data: dict, snapshot, me: dict, t: float) -> bool:
        game = _dict(snapshot.get("gameData"))
        if (data["champion"] != _str(me.get("championName")) or data["team"] != _str(me.get("team"))
                or (data["mode"] and _str(game.get("gameMode")) not in ("", data["mode"]))
                or (data["map"] is not None and _int(game.get("mapNumber")) not in (None, data["map"]))):
            return False
        old, new = set(data["roster"]), set(self._roster(snapshot))
        if old and new and len(old & new) < 0.7 * min(len(old), len(new)):
            return False
        wall = self._clock() - data["updated_at"]
        ahead = t - data["duration"]
        if wall - max(ahead, 0) > MAX_PAUSE:
            return False
        if ahead >= -BACKWARDS and wall <= 30:
            return True
        # After a gap or a clock jump, compare histories: the API resends all events.
        past = [e for e in _events(snapshot)
                if (_num(e.get("EventTime")) or 0) < data["duration"] - 5]
        matched = [e for e in past if any(_same_event(e, known) for known in data["events"])]
        if data["events"] and len(matched) < len(past):
            return False
        if ahead < -BACKWARDS:
            return any(e.get("EventName") not in _ROUTINE_EVENTS for e in matched)
        return True

    @staticmethod
    def _roster(snapshot) -> list[str]:
        return sorted(f"{_str(p.get('team'))}:{_str(p.get('championName'))}"
                      for p in _players(snapshot) if _str(p.get("championName")))

    def _begin(self, snapshot, me: dict, t: float) -> bool:
        """Continue a known game or start a new one. False when the game already ended."""
        if self._closed is not None and self._same_game(self._closed, snapshot, me, t):
            return False
        self._closed = None
        self._saved_at = None
        partial = load_game(self.partial)
        if partial is not None:
            if self._same_game(partial, snapshot, me, t):
                self._data = partial
                return True
            self._finalise(partial)
            self._closed = None
        for path in sorted(self.folder.glob("game_*.json"), reverse=True)[:1]:
            previous = load_game(path)
            if previous and self._same_game(previous, snapshot, me, t):
                if previous["ended"]:
                    self._closed = previous
                    return False
                self._data = previous
                return True
        self._data = self._new(snapshot, me, t)
        return True

    def _new(self, snapshot, me: dict, t: float) -> dict:
        game = _dict(snapshot.get("gameData"))
        now = self._clock()
        champion = _str(me.get("championName"))
        safe = re.sub(r"[^A-Za-z0-9]", "", champion) or "Champion"
        stem = f"game_{time.strftime('%Y%m%d_%H%M%S', time.localtime(max(now - t, 86400)))}_{safe}"
        name, n = f"{stem}.json", 2
        while (self.folder / name).exists():
            name, n = f"{stem}_{n}.json", n + 1
        return {"schema": SCHEMA, "file": name, "started_at": round(now - t, 1), "updated_at": now,
                "champion": champion, "role": "", "team": _str(me.get("team")), "opponent": "",
                "mode": _str(game.get("gameMode")), "map": _int(game.get("mapNumber")),
                "runes": {}, "roster": [], "result": UNKNOWN, "ended": False,
                "duration": round(t, 1), "death_gold": {}, "samples": [], "last": None, "events": []}

    # ------------------------------------------------------------- recording
    def _record(self, snapshot, me: dict, t: float) -> None:
        data = self._data
        data["updated_at"] = self._clock()
        data["role"] = data["role"] or _role(me)
        data["runes"] = data["runes"] or _runes(snapshot)
        roster = self._roster(snapshot)
        if len(roster) > len(data["roster"]):
            data["roster"] = roster
        sample = _sample(snapshot, me, t)
        if sample["opp"] and not data["opponent"]:
            data["opponent"] = sample["opp"]["champion"]
        if t >= data["duration"] or data["last"] is None:
            data["duration"] = max(data["duration"], round(t, 1))
            data["last"] = sample
        if not data["samples"] or t - data["samples"][-1]["t"] >= SAMPLE_EVERY:
            data["samples"].append(sample)
        ended_now = self._record_events(snapshot, me, t, sample["gold"])
        if ended_now or self._saved_at is None or not 0 <= t - self._saved_at < SAVE_EVERY:
            if _write_atomic(self.partial, data):
                self._saved_at = t

    def _record_events(self, snapshot, me: dict, t: float, gold) -> bool:
        data = self._data
        names = _name_map(_players(snapshot))
        by_id = {e["EventID"]: i for i, e in enumerate(data["events"])}
        ended = False
        for raw in _events(snapshot):
            index = by_id.get(_int(raw.get("EventID")))
            if index is not None and _same_event(raw, data["events"][index]):
                if _unresolved(data["events"][index]):
                    data["events"][index] = _clean_event(raw, names, me)
                continue
            event = _clean_event(raw, names, me)
            if index is not None and any(
                    _same_event(event, e) and event.get("VictimName") == e.get("VictimName")
                    for e in data["events"]):
                continue     # IDs restarted after a reconnect and this one is already known
            data["events"].append(event)
            when = event["EventTime"]
            if (event["EventName"] == "ChampionKill" and event.get("VictimIsMe")
                    and when is not None and 0 <= t - when <= 5 and gold is not None):
                data["death_gold"][str(when)] = gold
            if event["EventName"] == "GameEnd":
                ended = True
                data["ended"] = True
                result = _str(event.get("Result")).lower()
                data["result"] = {"win": "win", "lose": "loss", "loss": "loss"}.get(result, UNKNOWN)
        return ended

    def _finalise(self, data: dict) -> Path | None:
        path = None
        if data["duration"] >= MIN_GAME:
            path = self.folder / Path(data["file"]).name
            if not _write_atomic(path, data):
                return None      # the partial is still there to recover from
            if path not in self.saved:
                self.saved.append(path)
        try:
            self.partial.unlink(missing_ok=True)
        except OSError:
            pass
        if data["ended"]:
            self._closed = data
        return path
