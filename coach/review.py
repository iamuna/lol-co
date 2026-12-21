"""Post-game review. Code computes every number and picks every point; the local
model may only rephrase them, and its wording is dropped if it adds anything.

The thresholds below are coaching rules of thumb, not figures from Riot.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import gamedata, plans
from .recorder import MIN_GAME, load_game

MAX_GAP = 30.0             # samples further apart than this leave a hole in the data
MIN_COVERAGE = 0.6         # share of a period that must be sampled before judging it
EARLY_END, MID_END = 14 * 60, 25 * 60
MAJOR = {"DragonKill": "dragon", "BaronKill": "Baron", "HeraldKill": "Rift Herald",
         "AtakhanKill": "Atakhan", "HordeKill": "void grub"}
STRUCTURES = {"TurretKilled": "turret", "InhibKilled": "inhibitor"}
CS_ROLES = ("TOP", "MIDDLE", "BOTTOM")
ROLE_WORDS = {"TOP": "top", "JUNGLE": "jungle", "MIDDLE": "mid", "BOTTOM": "bot", "UTILITY": "support"}
RIFT_MODES = ("CLASSIC", "SWIFTPLAY", "PRACTICETOOL")
MAX_WORDS = 120
_BAD_DATA = (KeyError, TypeError, ValueError, AttributeError)


# ==================================================================== speech
_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
         "fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


def _words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10 - 2] + (f" {_ONES[n % 10]}" if n % 10 else "")
    return str(n)


def _count(n: int, noun: str) -> str:
    return f"{_words(n) if n <= 12 else n} {noun if n == 1 else noun + 's'}"


def _say_time(seconds: float) -> str:
    """390 -> 'six minutes thirty'. Rounded to ten seconds, for the ear."""
    total = int(round(seconds / 10.0)) * 10
    minutes, rest = divmod(total, 60)
    if not minutes:
        return f"{_words(rest)} seconds"
    return f"{_words(minutes)} minute{'' if minutes == 1 else 's'}" + (f" {_words(rest)}" if rest else "")


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


# ===================================================================== facts
def _at(samples: list, t: float) -> dict | None:
    """The sample closest to t, or None when nothing was sampled within 15 seconds."""
    near = [s for s in samples if abs(s["t"] - t) <= 15]
    return min(near, key=lambda s: abs(s["t"] - t)) if near else None


def _diff(a, b):
    return None if a is None or b is None else a - b


def _coverage(samples: list, start: float, end: float) -> float:
    if end <= start:
        return 0.0
    covered = sum(max(0.0, min(b["t"], end) - max(a["t"], start))
                  for a, b in zip(samples, samples[1:]) if b["t"] - a["t"] <= MAX_GAP)
    return covered / (end - start)


def _cs_stall(samples: list, duration: float) -> dict | None:
    """Longest time alive without a creep score change, from 2:00 to 20:00."""
    start, end = 120.0, min(duration, 1200.0)
    window = [s for s in samples if start <= s["t"] <= end and s.get("cs") is not None]
    if _coverage(window, start, end) < MIN_COVERAGE:
        return None
    best, first, dead = None, None, 0.0
    for before, now in zip([None] + window, window):
        if before is None or now["cs"] != before["cs"] or now["t"] - before["t"] > MAX_GAP:
            first, dead = now, 0.0
            continue
        if before.get("dead"):
            dead += now["t"] - before["t"]
        alive = now["t"] - first["t"] - dead
        if best is None or alive > best["seconds"]:
            best = {"start": first["t"], "end": now["t"], "seconds": round(alive), "cs": now["cs"]}
    return best


def _gold(samples: list, duration: float, deaths: list) -> dict:
    known = [s for s in samples if s.get("gold") is not None]
    out = {"seconds_over_1500": None, "seconds_over_2500": None, "max": None,
           "at_death": [{"time": d["time"], "gold": d["gold"]} for d in deaths if d["gold"] is not None]}
    if known:
        out["max"] = max(s["gold"] for s in known)
    if _coverage(known, 0, duration) >= MIN_COVERAGE:
        for limit in (1500, 2500):
            # Six filled slots: there may be nothing left to buy.
            out[f"seconds_over_{limit}"] = round(sum(
                b["t"] - a["t"] for a, b in zip(known, known[1:])
                if b["t"] - a["t"] <= MAX_GAP and a["gold"] >= limit and b["gold"] >= limit
                and len(a.get("items") or []) < 6))
    return out


def _side(name) -> str:
    """Team named inside a turret, inhibitor or minion id (T1/T100/TOrder, T2/T200/TChaos)."""
    match = re.search(r"_T(100|200|1|2|Order|Chaos)(?![0-9])", str(name or ""), re.I)
    if not match:
        return ""
    return "ORDER" if match.group(1).lower() in ("1", "100", "order") else "CHAOS"


def _objectives(events: list, team: str) -> list[dict]:
    out = []
    for event in events:
        kind = MAJOR.get(event.get("EventName")) or STRUCTURES.get(event.get("EventName"))
        when = event.get("EventTime")
        if not kind or when is None:
            continue
        owner = _side(event.get("TurretKilled") or event.get("InhibKilled"))
        if owner:
            taker = "CHAOS" if owner == "ORDER" else "ORDER"
        else:
            taker = event.get("KillerTeam") or _side(event.get("KillerName"))
        side = "unknown" if not taker or not team else "mine" if taker == team else "enemy"
        out.append({"time": when, "kind": kind, "by": side})
    return sorted(out, key=lambda o: o["time"])


def _before_objective(when: float, objectives: list) -> dict | None:
    """The first notable thing the enemy took soon after a death at `when`."""
    for kinds, window in ((MAJOR, 60), (STRUCTURES, 30)):
        for objective in objectives:
            gap = objective["time"] - when
            if objective["by"] == "enemy" and objective["kind"] in kinds.values() and 0 <= gap <= window:
                return {"death": when, "objective": objective["kind"], "time": objective["time"],
                        "gap": round(gap)}
    return None


def _duels(kills: list, events: list, opponent: str) -> dict:
    """Who killed the player, how often alone, and the score against the lane opponent."""
    by: dict = {}
    for event in kills:
        name = event.get("KillerName")
        if name in gamedata._CHAMPIONS:
            entry = by.setdefault(name, {"kills": 0, "solo": 0})
            entry["kills"] += 1
            entry["solo"] += not event.get("Assisters")
    types = [gamedata.damage(n) for n, e in by.items() for _ in range(e["kills"])]
    won = sum(e.get("EventName") == "ChampionKill" and e.get("KillerIsMe") is True
              and e.get("VictimName") == opponent for e in events) if opponent else 0
    return {"killers": by, "types": {k: types.count(k) for k in ("magic", "physical", "mixed")},
            "lane_kills": won, "lane_deaths": by.get(opponent, {}).get("kills", 0)}


def _outnumbered(deaths: list, events: list, team: str, objectives: list) -> list[dict]:
    """Deaths that came within 20 seconds of two or more allies dying first."""
    out = []
    for death in deaths:
        t = death["time"]
        down = {e.get("VictimName") for e in events if e.get("EventName") == "ChampionKill"
                and e.get("VictimTeam") == team and not e.get("VictimIsMe") and 0 < t - (e.get("EventTime") or t) <= 20}
        if len(down) >= 2:
            near = next((o["kind"] for o in objectives if o["kind"] in ("dragon", "Baron", "Rift Herald")
                         and abs(o["time"] - t) <= 30), "")
            out.append({"time": t, "down": len(down), "near": near})
    return out


def _tempo(events: list, objectives: list, team: str) -> dict:
    """What the player's side took soon after the player's kills, and objectives joined."""
    mine = sorted(e["EventTime"] for e in events if e.get("EventName") == "ChampionKill"
                  and e.get("EventTime") is not None and (e.get("KillerIsMe") or e.get("AssistedByMe")))
    fights: list = []
    for t in mine:                      # kills close together are one fight
        if fights and t - fights[-1] <= 30:
            fights[-1] = t
        else:
            fights.append(t)
    used = sum(any(o["by"] == "mine" and 0 <= o["time"] - t <= 60 for o in objectives) for t in fights)

    def credited(kinds):
        chosen = [e for e in events if e.get("EventName") in kinds]
        return sum(bool(e.get("KillerIsMe") or e.get("AssistedByMe")) for e in chosen)
    big = ("DragonKill", "BaronKill", "HeraldKill")
    return {"fights": len(fights), "converted": used,
            "big_team": sum(o["by"] == "mine" and o["kind"] in [MAJOR[b] for b in big] for o in objectives),
            "big_joined": sum(bool(e.get("KillerIsMe") or (e.get("AssistedByMe") and e.get("KillerTeam") == team))
                              for e in events if e.get("EventName") in big),
            "turrets_joined": credited(("TurretKilled",)),
            "turrets_team": sum(o["by"] == "mine" and o["kind"] == "turret" for o in objectives)}


def _phase(t: float) -> str:
    return "early" if t < EARLY_END else "mid" if t < MID_END else "late"


def facts(game: dict) -> dict:
    """Deterministic numbers. None means the recording does not support a value."""
    samples, events, duration = game["samples"], game["events"], game["duration"]
    minutes = duration / 60
    last = game.get("last") or (samples[-1] if samples else {})
    if duration - (last.get("t") or 0) > 60:
        last = {}
    role = game["role"]
    rift = game["mode"] in RIFT_MODES and game["map"] in (11, None)
    lane = rift and role in ROLE_WORDS

    def per_min(value, digits):
        return None if value is None or minutes < 5 else round(value / minutes, digits)

    # Deaths
    objectives = _objectives(events, game["team"])
    kills = [e for e in events if e.get("EventName") == "ChampionKill"
             and e.get("VictimIsMe") and e.get("EventTime") is not None]
    deaths = []
    for event in sorted(kills, key=lambda e: e["EventTime"]):
        t = event["EventTime"]
        gold = game["death_gold"].get(str(t))
        if gold is None:
            before = [s for s in samples if 0 <= t - s["t"] <= 15 and s.get("gold") is not None]
            gold = before[-1]["gold"] if before else None
        deaths.append({"time": t, "phase": _phase(t), "gold": gold})
    total = last.get("d")
    # Only talk about when deaths happened if every death has a time.
    timed = len(deaths) >= total if total is not None else bool(events)
    count = max(len(deaths), total or 0) if timed or total is not None else None
    chains = [[deaths[0]["time"]]] if deaths else []
    for before, now in zip(deaths, deaths[1:]):
        if now["time"] - before["time"] <= 120:
            chains[-1].append(now["time"])
        else:
            chains.append([now["time"]])
    chain = max(chains, key=len, default=[])
    stretch = None
    if timed:
        marks = [0.0] + [d["time"] for d in deaths] + [duration]
        a, b = max(zip(marks, marks[1:]), key=lambda pair: pair[1] - pair[0])
        stretch = {"start": a, "end": b, "seconds": round(b - a)}
    by_phase = {p: sum(d["phase"] == p for d in deaths) for p in ("early", "mid", "late")}

    # Creep score and lane
    cs_values = [s["cs"] for s in samples if s.get("cs") is not None]
    cs = {f"at_{m}": (_at(samples, m * 60) or {}).get("cs") if lane else None for m in (10, 15, 20)}
    cs["final"] = last.get("cs") if lane else None
    cs["per_min"] = per_min(cs["final"], 1)
    # The API may only move creep score in steps of ten; detect that from the data.
    cs["coarse"] = bool(cs_values) and max(cs_values) >= 20 and all(v % 10 == 0 for v in cs_values)
    versus = {}
    for m in (10, 15):
        sample = _at(samples, m * 60) if lane else None
        opponent = (sample or {}).get("opp")
        versus[f"at_{m}"] = None if not opponent else {
            "level": sample.get("level"), "opp_level": opponent.get("level"),
            "level_diff": _diff(sample.get("level"), opponent.get("level")),
            "cs": sample.get("cs"), "opp_cs": opponent.get("cs"),
            "cs_diff": None if role == "UTILITY" else _diff(sample.get("cs"), opponent.get("cs"))}

    k, a, team_kills = last.get("k"), last.get("a"), last.get("team_kills")
    participation = None
    if None not in (k, a, team_kills) and team_kills > 0:
        participation = min(100, round(100 * (k + a) / team_kills))
    tally = {side: {} for side in ("mine", "enemy", "unknown")}
    for objective in objectives:
        side = tally[objective["by"]]
        side[objective["kind"]] = side.get(objective["kind"], 0) + 1
    exposed = [b for b in (_before_objective(d["time"], objectives) for d in deaths) if b] if rift else []
    ward = last.get("ward") if rift else None

    return {
        "champion": game["champion"], "role": role, "mode": game["mode"], "result": game["result"],
        "opponent": (game["opponent"] or "laner") if lane else "",
        "duration": round(duration), "minutes": round(minutes),
        "rift": rift, "lane_analysis": lane, "cs_analysis": lane and role in CS_ROLES,
        "kills": k, "assists": a, "team_kills": team_kills, "enemy_kills": last.get("enemy_kills"),
        "kill_participation": participation,
        "cs": cs, "versus": versus, "cs_stall": _cs_stall(samples, duration) if lane else None,
        "deaths": {"count": count, "timed": timed, "list": deaths if timed else None,
                   "by_phase": by_phase if timed else None,
                   "chain": chain if timed and len(chain) > 1 else None,
                   "per_10_min": per_min(None if count is None else count * 10, 1),
                   "longest_stretch": stretch},
        "gold": _gold(samples, duration, deaths),
        "vision": {"score": ward, "per_min": per_min(ward, 2)},
        "objectives": tally if events else None,
        "deaths_before_objective": exposed,
        "outnumbered": _outnumbered(deaths, events, game["team"], objectives) if timed and rift else None,
        "takedowns_at_8": sum(e.get("EventName") == "ChampionKill" and (e.get("EventTime") or 0) <= 480
                              and bool(e.get("KillerIsMe") or e.get("AssistedByMe")) for e in events)
        if rift and events and duration >= 480 else None,
        "duels": _duels(kills, events, game["opponent"] if lane else "") if timed else None,
        "tempo": _tempo(events, objectives, game["team"]) if rift and events else None,
        "items": last.get("items") if rift else None,
        "allies": [r.split(":", 1)[1] for r in game["roster"]
                   if game["team"] and r.startswith(game["team"] + ":")],
        "enemies": [r.split(":", 1)[1] for r in game["roster"]
                    if ":" in r and game["team"] and not r.startswith(game["team"] + ":")],
        "sampled_share": round(_coverage(samples, 0, duration), 2),
    }


# ==================================================================== checks
# Each check returns None (cannot be judged), False (fine) or a finding.
def _finding(family: str, weight: float, text: str, practice: str) -> dict:
    return {"family": family, "weight": round(weight, 2), "text": text, "practice": practice}


def _check_objective_deaths(f):
    if not f["rift"] or f["objectives"] is None or not f["deaths"]["timed"]:
        return None
    found = f["deaths_before_objective"]
    major = [b for b in found if b["objective"] in MAJOR.values()]
    if not major and len(found) < 2:
        return False
    example = (major or found)[-1]
    kind = example["objective"]
    thing = {"Rift Herald": "the Rift Herald", "inhibitor": "an inhibitor"}.get(
        kind, kind if kind[0].isupper() else f"a {kind}")
    after = "right after" if example["gap"] < 10 else f"{_say_time(example['gap'])} after"
    text = f"You died at {_say_time(example['death'])}, and the enemy took {thing} {after}."
    if len(found) > 1:
        text += f" That kind of timing happened {_count(len(found), 'time')}."
    return _finding("objectives", (6 if major else 3) + 1.5 * (len(found) - 1), text,
                    "when an objective is about to come up, try to stay alive for it, "
                    "even if that means skipping a fight you would normally take")


def _check_early_deaths(f):
    phases = f["deaths"]["by_phase"]
    if not f["rift"] or phases is None:
        return None
    if phases["early"] < 2:
        return False
    times = [d["time"] for d in f["deaths"]["list"] if d["phase"] == "early"]
    text = (f"You died {_count(len(times), 'time')} in the first fourteen minutes, "
            f"{'starting ' if len(times) > 3 else ''}at {_join([_say_time(t) for t in times[:3]])}.")
    return _finding("deaths", 2 * len(times), text,
                    "try to get through the first fourteen minutes with one death at most, "
                    "and treat giving up a wave as a fair option when a trade looks risky")


def _check_chain(f):
    if not f["deaths"]["timed"]:
        return None
    chain = f["deaths"]["chain"]
    if not chain or (not f["rift"] and len(chain) < 4):
        return False
    first, final = _say_time(chain[0]), _say_time(chain[-1])
    span = f"around {first}" if first == final else f"between {first} and {final}"
    return _finding("deaths", 2 + 1.5 * len(chain),
                    f"You died {_count(len(chain), 'time')} in quick succession, {span}.",
                    "after each death, make the next minute a quiet one, "
                    "and collect safe farm or regroup before you look for another fight")


def _check_death_rate(f):
    count, rate = f["deaths"]["count"], f["deaths"]["per_10_min"]
    if count is None or rate is None:
        return None
    limit, least = (2.5, 6) if f["rift"] else (5.0, 9)
    if count < least or rate < limit:
        return False
    return _finding("deaths", 5 + (rate - limit),
                    f"You died {_count(count, 'time')} in {_count(f['minutes'], 'minute')}.",
                    "before you join a fight, check your health and who is with you, "
                    "and count arriving late as better than arriving alone")


_SPEND = ("glance at your gold after every wave, and once you can afford "
          "a big item part, look for a safe moment to go back")


def _check_rich_deaths(f):
    known, count = f["gold"]["at_death"], f["deaths"]["count"]
    if not f["rift"] or count is None or (count and not known):
        return None
    rich = [d for d in known if d["gold"] >= 1200]
    if len(rich) < 2 and not any(d["gold"] >= 2000 for d in rich):
        return False
    worst = max(rich, key=lambda d: d["gold"])
    gold, when = worst["gold"] // 100 * 100, _say_time(worst["time"])
    text = f"You died at {when} with at least {gold} gold unspent."
    if len(rich) > 1:
        least = min(d["gold"] for d in rich) // 100 * 100
        text = f"{_share(len(rich), count).capitalize()} came with at least {least} gold unspent."
    return _finding("gold", 3 + len(rich) + (gold >= 2000), text, _SPEND)


def _check_floating_gold(f):
    seconds = f["gold"]["seconds_over_2500"]
    if not f["rift"] or seconds is None:
        return None
    if seconds < 120:
        return False
    return _finding("gold", 3 + seconds / 120,
                    f"You held 2500 gold or more for about {_say_time(seconds)} in total.", _SPEND)


def _check_low_cs(f):
    rate = f["cs"]["per_min"]
    if not f["cs_analysis"] or rate is None or f["duration"] < 900:
        return None
    if rate >= 6:
        return False
    return _finding("cs", 3 + (6 - rate) * 2,
                    f"You finished with about {f['cs']['final']} creeps, or {rate:g} a minute.",
                    "pick up every side wave you can reach safely between fights, "
                    "and aim for six creeps a minute")


def _check_behind_cs(f):
    marks = [(m, f["versus"][f"at_{m}"]) for m in (15, 10)]
    marks = [(m, v["cs_diff"]) for m, v in marks if v and v["cs_diff"] is not None]
    if not f["cs_analysis"] or not marks:
        return None
    for minute, diff in marks:
        if diff <= -2 * minute:
            return _finding("cs", 4 + -diff / 15,
                            f"At {_words(minute)} minutes you were about {_count(-diff, 'creep')} "
                            f"behind the enemy {f['opponent']}.",
                            "make last hits the first priority in lane, and let a trade go "
                            "when it would cost you creeps")
    return False


def _check_behind_level(f):
    marks = [(m, f["versus"][f"at_{m}"]) for m in (15, 10)]
    marks = [(m, v["level_diff"]) for m, v in marks if v and v["level_diff"] is not None]
    if not f["lane_analysis"] or f["role"] == "UTILITY" or not marks:
        return None
    for minute, diff in marks:
        if diff <= -2:
            return _finding("level", 3 - diff,
                            f"You were {_count(-diff, 'level')} behind the enemy {f['opponent']} "
                            f"at {_words(minute)} minutes.",
                            "stay close enough to soak experience even when you cannot last hit, "
                            "and keep trips away from your farm short")
    return False


def _check_cs_stall(f):
    stall = f["cs_stall"]
    if not f["cs_analysis"] or stall is None:
        return None
    if stall["seconds"] < (240 if f["cs"]["coarse"] else 150):
        return False
    gained = "gained fewer than ten creeps" if f["cs"]["coarse"] else "did not get a single creep"
    return _finding("cs", 2 + stall["seconds"] / 60,
                    f"Between {_say_time(stall['start'])} and {_say_time(stall['end'])} you {gained}.",
                    "whenever a fight or a roam ends, look for the nearest safe wave first")


def _check_vision(f):
    rate = f["vision"]["per_min"]
    if not f["lane_analysis"] or rate is None or f["duration"] < 900:
        return None
    limit = 1.0 if f["role"] == "UTILITY" else 0.5
    if rate >= limit:
        return False
    return _finding("vision", 3 + 3 * (limit - rate) / limit,
                    f"Your vision score was only {round(f['vision']['score'])} "
                    f"after {_count(f['minutes'], 'minute')}.",
                    "try to place a ward every time your trinket is ready, "
                    "and buy a control ward when you have gold to spare")


def _check_participation(f):
    share = f["kill_participation"]
    if share is None or f["team_kills"] < 15 or (f["rift"] and not f["role"]):
        return None
    if share >= (25 if f["role"] == "TOP" else 35):
        return False
    return _finding("fights", 3 + (35 - share) / 10,
                    f"You were part of only {share} percent of your team's kills.",
                    "check the map after each wave, and see if there is a fight nearby "
                    "you can reach in time")


def _share(part: int, count: int) -> str:
    """'four of your six deaths', or 'all six of your deaths'."""
    if part >= count:
        return f"all {_words(count)} of your deaths"
    return f"{_words(part)} of your {_count(count, 'death')}"


def _check_outnumbered(f):
    if f["outnumbered"] is None:
        return None
    if not f["outnumbered"]:
        return False
    worst = max(f["outnumbered"], key=lambda o: (bool(o["near"]), o["down"]))
    where = f" near the {worst['near']}" if worst["near"] else ""
    return _finding("deaths", 7 + 1.5 * len(f["outnumbered"]),
                    f"At {_say_time(worst['time'])} you died{where} just after {_words(worst['down'])} allies went down.",
                    "when two allies are down, leave the fight and the objective, "
                    "and use that time to farm or go back")


def _check_ganks(f):
    if f["role"] != "JUNGLE" or f["takedowns_at_8"] is None:
        return None
    if f["takedowns_at_8"] >= 3:
        return False
    n = f["takedowns_at_8"]
    had = f"had a hand in only {_count(n, 'kill')}" if n else "were not part of a single kill"
    return _finding("ganks", 7 - n, f"By eight minutes you {had}.",
                    "after each clear, look for the lane that is pushed toward your side, "
                    "and try one gank before you start the next clear")


def _check_nemesis(f):
    if not f["rift"] or f["duels"] is None:
        return None
    killers, count = f["duels"]["killers"], f["deaths"]["count"]
    if not killers:
        return False
    name, entry = max(killers.items(), key=lambda pair: pair[1]["kills"])
    if entry["kills"] < 3 or entry["kills"] * 2 < count:
        return False
    solo = f", {_words(entry['solo'])} of them one against one" if entry["solo"] >= 2 else ""
    return _finding("deaths", 5 + 1.5 * entry["kills"],
                    f"{name} got the killing blow in {_share(entry['kills'], count)}{solo}.",
                    f"if you meet {name} again, {plans.lower_first(plans.get(name)['versus']).rstrip('.')}"
                    if plans.get(name) else
                    "notice early which enemy keeps beating you, and fight them only with an ally "
                    "close by or right after they waste a key ability")


def _check_build(f):
    """Dying to one damage type without an item against it."""
    if not f["rift"] or f["duels"] is None or not f["items"] or f["duration"] < 720 \
            or not gamedata.is_frontline(f["champion"]):
        return None
    types, total = f["duels"]["types"], sum(e["kills"] for e in f["duels"]["killers"].values())
    if total < 4:
        return False
    for kind, defence in (("magic", "magic resist"), ("physical", "armor")):
        if types[kind] >= 0.75 * total and not gamedata.resists(f["items"], kind):
            return _finding("build", 6 + types[kind] / 2,
                            f"{_share(types[kind], f['deaths']['count']).capitalize()} "
                            f"came from {kind} damage champions, and you built no {defence} item beyond boots.",
                            "when most of what kills you is one damage type, "
                            "fit an item against it into your first three")
    return False


def _check_tempo(f):
    if f["tempo"] is None or not f["role"]:
        return None
    fights, used = f["tempo"]["fights"], f["tempo"]["converted"]
    if fights < 5 or used * 5 >= fights * 2:
        return False
    return _finding("tempo", 5 + (fights - used) / 3,
                    f"You won {_count(fights, 'fight')}, but your team took a turret or a big objective "
                    f"within a minute after only {_words(used)}.",
                    "after every kill, name one thing to take before you leave: "
                    "the wave, a turret, an objective, or a clean trip back to base")


def _check_absent(f):
    if f["tempo"] is None or not f["role"]:
        return None
    team, joined = f["tempo"]["big_team"], f["tempo"]["big_joined"]
    if team < 3 or joined * 4 >= team:
        return False
    return _finding("objectives", 5 + team / 3,
                    f"Your team took {_count(team, 'big objective')}, and you had a hand in {_words(joined) if joined else 'none'}.",
                    "a minute before a big objective, finish your side wave and start moving toward it")


CHECKS = {
    "outnumbered": (_check_outnumbered, "fighting on when allies are already down"),
    "few_early_ganks": (_check_ganks, "few early ganks"),
    "same_killer": (_check_nemesis, "dying to the same enemy again and again"),
    "wrong_defence": (_check_build, "no item against the damage that kills you"),
    "unused_fights": (_check_tempo, "winning fights without taking anything after"),
    "absent_objectives": (_check_absent, "missing your team's big objectives"),
    "deaths_before_objectives": (_check_objective_deaths, "dying shortly before the enemy takes an objective"),
    "early_deaths": (_check_early_deaths, "dying more than once in the early game"),
    "death_chains": (_check_chain, "dying again soon after a death"),
    "death_rate": (_check_death_rate, "dying often"),
    "unspent_gold_deaths": (_check_rich_deaths, "dying with a lot of unspent gold"),
    "floating_gold": (_check_floating_gold, "carrying a lot of gold for a long time"),
    "low_cs": (_check_low_cs, "a low creep score"),
    "behind_in_cs": (_check_behind_cs, "falling behind your lane opponent in creeps"),
    "behind_in_level": (_check_behind_level, "falling behind your opponent in levels"),
    "cs_stall": (_check_cs_stall, "a long stretch without creeps"),
    "low_vision": (_check_vision, "a low vision score"),
    "low_participation": (_check_participation, "missing most of your team's kills"),
}


def _run_checks(f: dict) -> dict:
    return {key: check(f) for key, (check, _) in CHECKS.items()}


def _good(f: dict, mistakes: list) -> str:
    """One true, positive statement, avoiding the subjects of the chosen mistakes."""
    options = []       # (weight, family, text)
    deaths, count = f["deaths"], f["deaths"]["count"]
    length = _count(f["minutes"], "minute")
    if count == 0:
        options.append((10, "deaths", f"You did not die once in {length}."))
    elif count is not None and count <= 2 and f["duration"] >= 1200:
        options.append((7, "deaths", f"You died only {_count(count, 'time')} in {length}."))
    elif f["rift"] and deaths["by_phase"] and deaths["by_phase"]["early"] == 0 and f["duration"] >= 1200:
        options.append((6, "deaths", "You got through the first fourteen minutes without dying."))
    for minute in (15, 10):
        versus = f["versus"][f"at_{minute}"] or {}
        lead, levels = versus.get("cs_diff"), versus.get("level_diff")
        if f["cs_analysis"] and lead is not None and lead >= 1.5 * minute:
            options.append((8, "cs", f"You were about {_count(lead, 'creep')} ahead of the enemy "
                                     f"{f['opponent']} at {_words(minute)} minutes."))
        if levels is not None and levels >= 1:
            options.append((5 + levels, "level", f"You were {_count(levels, 'level')} ahead of the enemy "
                                                 f"{f['opponent']} at {_words(minute)} minutes."))
    rate = f["cs"]["per_min"]
    if f["cs_analysis"] and rate is not None and rate >= 7:
        options.append((7, "cs", f"You kept up about {rate:g} creeps a minute, which is solid farming."))
    share = f["kill_participation"]
    if share is not None and share >= 60 and f["team_kills"] >= 10:
        options.append((6.5, "fights", f"You were part of {share} percent of your team's kills."))
    vision = f["vision"]["per_min"]
    if f["lane_analysis"] and vision is not None and vision >= (2 if f["role"] == "UTILITY" else 1):
        options.append((6, "vision", f"Your vision score of {round(f['vision']['score'])} "
                                     f"in {length} was strong."))
    if f["rift"] and f["objectives"] and not f["objectives"]["unknown"]:
        mine, enemy = (f["objectives"][side].get("dragon", 0) for side in ("mine", "enemy"))
        if mine >= enemy + 2:
            options.append((5, "objectives", f"Your team took {_count(mine, 'dragon')}, "
                                             f"and the enemy took {_words(enemy) if enemy else 'none'}."))
    enemy_kills = f["enemy_kills"]
    if f["rift"] and f["result"] != "win" and count and enemy_kills and enemy_kills >= 10 and count * 6 <= enemy_kills:
        options.append((8, "share", f"Your team struggled, but only {_words(count)} of the enemy's "
                                    f"{_words(enemy_kills)} kills were on you."))
    taken = {m["family"] for m in mistakes}
    options = [o for o in options if o[1] not in taken]
    if options:
        return max(options, key=lambda o: o[0])[2]
    stretch = deaths["longest_stretch"]
    if stretch and stretch["seconds"] >= 240:
        start = "at the beginning" if not stretch["start"] else "at " + _say_time(stretch["start"])
        return f"Your longest stretch without dying lasted {_say_time(stretch['seconds'])}, starting {start}."
    if f["kills"] is not None and f["assists"] is not None and f["kills"] + f["assists"]:
        return f"You finished with {_count(f['kills'], 'kill')} and {_count(f['assists'], 'assist')}."
    return ""


# ==================================================================== trends
def _load_recent(folder: Path, last: int, until: float | None) -> list[dict]:
    games = [g for g in map(load_game, Path(folder).glob("game_*.json")) if g and g["duration"] >= MIN_GAME]
    if until is not None:
        games = [g for g in games if g["started_at"] <= until]
    return sorted(games, key=lambda g: g["started_at"], reverse=True)[:max(last, 0)]


def _patterns(results: list[dict]) -> list[dict]:
    """Findings present in at least 3 games and in half of the games that could show them."""
    out = []
    for key, (_, label) in CHECKS.items():
        judged = [r[key] for r in results if r[key] is not None]
        count = sum(bool(r) for r in judged)
        if count >= 3 and count * 2 >= len(judged):
            out.append({"key": key, "label": label, "count": count, "of": len(judged),
                        "text": f"{label[0].upper()}{label[1:]}: {count} of {len(judged)} games "
                                "where it could be measured"})
    return sorted(out, key=lambda p: (-p["count"] / p["of"], -p["count"]))


def trends(folder: Path, last: int = 10, until: float | None = None) -> dict:
    """Recurring patterns in the newest games. `until` ignores games started later."""
    results = []
    for game in _load_recent(folder, last, until):
        try:
            results.append((game, _run_checks(facts(game))))
        except _BAD_DATA:
            continue         # a hand-edited or damaged file
    n = len(results)
    out = {"games": n, "enough": n >= 3, "patterns": _patterns([r for _, r in results]),
           "same_champion": None,
           "results": {r: sum(g["result"] == r for g, _ in results) for r in ("win", "loss", "unknown")},
           "note": f"Based on {n} saved games." if n >= 3 else
                   f"Only {n} saved game{'' if n == 1 else 's'}: too few to call anything a trend."}
    if results:
        newest = results[0][0]
        same = [r for g, r in results if (g["champion"], g["role"]) == (newest["champion"], newest["role"])]
        out["same_champion"] = {"champion": newest["champion"], "role": newest["role"],
                                "games": len(same), "patterns": _patterns(same)}
    return out


# ================================================================ LLM guard
_NUMBER_WORDS = {w: i for i, w in enumerate(_ONES)} | {w: 20 + 10 * i for i, w in enumerate(_TENS)}
_NUMBER_WORDS |= {"hundred": 100, "thousand": 1000, "dozen": 12, "couple": 2, "once": 1, "twice": 2,
                  "thrice": 3, "half": 0.5, "quarter": 0.25, "double": 2, "triple": 3, "third": 3,
                  "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10}
_UNITS = {"minute", "second", "creep", "gold", "percent", "death", "time", "level", "kill", "assist",
          "dragon", "game", "turret", "ward", "wave", "point"}

_CHAMPIONS = """Aatrox|Ahri|Akali|Akshan|Alistar|Ambessa|Amumu|Anivia|Annie|Aphelios|Ashe|Aurelion Sol|Aurora|
Azir|Bard|Bel'Veth|Blitzcrank|Brand|Braum|Briar|Caitlyn|Camille|Cassiopeia|Cho'Gath|Corki|Darius|Diana|
Mundo|Draven|Ekko|Elise|Evelynn|Ezreal|Fiddlesticks|Fiora|Fizz|Galio|Gangplank|Garen|Gnar|Gragas|
Graves|Gwen|Hecarim|Heimerdinger|Hwei|Illaoi|Irelia|Ivern|Janna|Jarvan|Jax|Jayce|Jhin|Jinx|K'Sante|Kai'Sa|
Kalista|Karma|Karthus|Kassadin|Katarina|Kayle|Kayn|Kennen|Kha'Zix|Kindred|Kled|Kog'Maw|LeBlanc|Lee Sin|Leona|
Lillia|Lissandra|Lucian|Lulu|Lux|Malphite|Malzahar|Maokai|Master Yi|Mel|Milio|Miss Fortune|Mordekaiser|Morgana|
Naafiri|Nami|Nasus|Nautilus|Neeko|Nidalee|Nilah|Nocturne|Nunu|Olaf|Orianna|Ornn|Pantheon|Poppy|Pyke|Qiyana|
Quinn|Rakan|Rammus|Rek'Sai|Rell|Renata|Renekton|Rengar|Riven|Rumble|Ryze|Samira|Sejuani|Senna|Seraphine|Sett|
Shaco|Shen|Shyvana|Singed|Sion|Sivir|Skarner|Smolder|Sona|Soraka|Swain|Sylas|Syndra|Tahm Kench|Taliyah|Talon|
Taric|Teemo|Thresh|Tristana|Trundle|Tryndamere|Twisted Fate|Twitch|Udyr|Urgot|Varus|Vayne|Veigar|Vel'Koz|Vex|
Vi|Viego|Viktor|Vladimir|Volibear|Warwick|Wukong|Xayah|Xerath|Xin Zhao|Yasuo|Yone|Yorick|Yunara|Yuumi|Zaahen|
Zac|Zed|Zeri|Ziggs|Zilean|Zoe|Zyra""".replace("\n", "").split("|")
# Ordinary English words: only a capital letter makes these champion names.
_WORDLIKE = {"bard", "brand", "briar", "graves", "jinx", "karma", "kindred", "mel", "nocturne", "poppy",
             "rumble", "smolder", "swain", "talon", "twitch", "aurora", "singed", "fizz", "pantheon", "vi",
             "vex"}
# Game things the model may mention only if the point it is phrasing does.
_GUARDED = """dragon|drake|baron|nashor|herald|atakhan|grub|turret|tower|inhibitor|nexus|jungler|jungle|gank|roam|
flash|ignite|teleport|smite|heal|barrier|exhaust|cleanse|ultimate|ult|cooldown|summoner|rune|ward|trinket|potion|
buff|scuttle|boots|zhonya|rabadon|deathcap|infinity edge|luden|liandry|rylai|shadowflame|void staff|banshee|
guardian angel|bloodthirster|ruined king|botrk|kraken|trinity force|sheen|black cleaver|sunfire|
thornmail|randuin|warmog|heartsteel|morellonomicon|mejai|lich bane|rod of ages|tear|manamune|
muramana|essence reaver|navori|phantom dancer|rapid firecannon|runaan|statikk|stormrazor|lord dominik|
mortal reminder|collector|youmuu|duskblade|edge of night|serylda|eclipse|ravenous|titanic|sterak|death's dance|
maw|mercurial|quicksilver|guinsoo|wit's end|spirit visage|force of nature|frozen heart|iceborn|jak'sho|
locket|redemption|mikael|ardent|moonstone|shurelya|zeke|knight's vow|doran|hourglass|sword|staff|
mythic|legendary|support|top|mid|bot|adc|carry|teammate|respawn|recall|freeze|wave|level|gold|vision|creep|
kill|assist|enemy|team""".replace("\n", "").split("|")


def _normal(text: str) -> str:
    for a, b in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"'), ("\u2013", "-"),
                 ("\u2014", ", "), ("\u2026", "."), ("%", " percent"), ("\u00a0", " ")):
        text = text.replace(a, b)
    return re.sub(r"[ \t]+", " ", text).strip()


def _numbers(text: str) -> list[tuple[float, str]]:
    """Every number in the text, as digits or words, with the unit word that follows it.

    "one hundred and five" is read as 100 and 5: unusual spellings fail the check, which is safe.
    """
    tokens = re.findall(r"\d+(?:[.,]\d+)*[a-z]*|[a-z]+(?:'[a-z]+)?|[.!?;:,]", text.lower())
    out, i = [], 0
    while i < len(tokens):
        token = tokens[i]
        if token[0].isdigit():
            digits = re.match(r"\d+(?:[.,]\d+)*", token).group()
            digits = re.sub(r",(?=\d{3}(?!\d))", "", digits)
            value = float(digits) if re.fullmatch(r"\d+(\.\d+)?", digits) else -1.0
            if token.endswith("k"):
                value *= 1000
        elif token in _NUMBER_WORDS:
            value = float(_NUMBER_WORDS[token])
            ahead = tokens[i + 1] if i + 1 < len(tokens) else ""
            if token in _TENS and ahead in _ONES[1:10]:
                value += _NUMBER_WORDS[ahead]
                i += 1
            elif ahead in ("hundred", "thousand"):
                value *= _NUMBER_WORDS[ahead]
                i += 1
            if i + 2 < len(tokens) and tokens[i + 1] == "point" and tokens[i + 2] in _ONES[:10]:
                value += _NUMBER_WORDS[tokens[i + 2]] / 10
                i += 2
        else:
            i += 1
            continue
        following = tokens[i + 1].removesuffix("s") if i + 1 < len(tokens) else ""
        unit = following if following in _UNITS else ""
        if token != "one" or value != 1 or unit:     # "one thing" is not a count
            out.append((round(value, 2), unit))
        i += 1
    return out


def _mentions(text: str, term: str, exact_case: bool = False) -> bool:
    return bool(re.search(rf"(?<![A-Za-z]){re.escape(term)}(?:e?s)?(?![A-Za-z])", text,
                          0 if exact_case else re.I))


_NEGATIVE = re.compile(r"\b(?:not|never|no|none|without|cannot|fewer|less)\b|n't\b", re.I)


def _line_problem(line: str, source: str) -> str:
    """Why a model-written line may not replace its source sentence; '' when it may."""
    count = len(line.split())
    if count < 4 or count > max(30, 2 * len(source.split())):
        return "length"
    if (re.search(r"[*_#`|<>\[\]{}\\/~=]|\d:\d|https?", line)
            or any(ord(c) > 126 and c not in source for c in line)):
        return "formatting"
    given, used = _numbers(source), _numbers(line)
    values = {n for n, _ in given}
    # "six minutes thirty" may also be said "six minutes thirty seconds".
    allowed = set(given) | {(b, "second") for (_, unit), (b, bare) in zip(given, given[1:])
                            if unit == "minute" and not bare}
    for value, unit in used:
        if value not in values or (unit and (value, unit) not in allowed):
            return f"number {value:g} {unit}".strip()
    if values - {n for n, _ in used}:
        return "dropped a number"
    for name in _CHAMPIONS:
        exact = name.lower() in _WORDLIKE
        if _mentions(line, name, exact) and not _mentions(source, name, exact):
            return f"champion {name}"
    for term in _GUARDED:
        if _mentions(line, term) and not _mentions(source, term):
            return f"unsupported term {term}"
    for match in re.finditer(r"(?<![.!?] )(?<!^)\b[A-Z][A-Za-z']+", line):
        if match.group() not in ("I'm", "I'd", "I'll", "I've") and not _mentions(source, match.group()):
            return f"unknown name {match.group()}"
    if bool(_NEGATIVE.search(line)) != bool(_NEGATIVE.search(source)):
        return "changed meaning"
    for word in ("behind", "ahead"):
        if _mentions(line, word) != _mentions(source, word):
            return "changed meaning"
    return ""


_SYSTEM = ("You rewrite short coaching notes so they sound natural when read aloud. "
           "You never add facts, advice, numbers, names or game terms. Plain English sentences only.")


def _phrase(points: list[tuple[str, str]], generate) -> tuple[dict | None, str]:
    """Let the model reword each labelled point. Returns (lines, '') or (None, reason)."""
    labels = [label for label, _ in points]
    prompt = ("Reword each note below as friendly spoken English, talking to the player as 'you'.\n"
              "Keep every number, time and name exactly as written. Add nothing new. "
              "Keep the meaning of each note.\n"
              f"Answer with exactly {len(points)} lines, each starting with the same label as the note. "
              "No markdown, no other text.\n\n" + "\n".join(f"{label}: {text}" for label, text in points))
    try:
        reply = generate(prompt, system=_SYSTEM, in_game=False, max_tokens=300, timeout=60)
    except Exception:        # the review must survive any backend
        return None, "generate raised"
    if not isinstance(reply, str) or not reply.strip():
        return None, "no model reply"
    reply = _normal(re.sub(r"<think>.*?</think>", "", reply, flags=re.S))
    found: dict = {}
    for raw in filter(None, (part.strip() for part in reply.splitlines())):
        match = re.match(r"^[*\-\s]*([A-Z]+)\**\s*:\s*\**\s*(.+)$", raw)
        if not match or match.group(1) not in labels or match.group(1) in found:
            return None, "unexpected format"
        found[match.group(1)] = match.group(2).strip().strip('"')
    for label, source in points:
        if label not in found:
            return None, f"missing {label}"
        problem = _line_problem(found[label], source)
        if problem:
            return None, f"{label}: {problem}"
        if found[label][-1] not in ".!?":
            found[label] += "."
    return {label: found[label] for label in labels}, ""


# ===================================================================== build
def _plan(f: dict, recurring: dict) -> dict:
    ranked = [{"key": key, **finding, "weight": finding["weight"] + (1.5 if key in recurring else 0)}
              for key, finding in _run_checks(f).items() if finding]
    if any(m["key"] == "outnumbered" for m in ranked) and any(o["near"] for o in f["outnumbered"]):
        ranked = [m for m in ranked if m["key"] != "deaths_before_objectives"]      # the same death twice
    ranked.sort(key=lambda m: -m["weight"])
    mistakes: list = []
    for mistake in ranked:
        if len(mistakes) < 2 and mistake["family"] not in {m["family"] for m in mistakes}:
            mistakes.append(mistake)
    if mistakes:
        practice = mistakes[0]["practice"]
    elif f["cs_analysis"]:
        practice = "keep playing the way you did, and try to stay a few creeps ahead in lane"
    else:
        practice = "keep playing the way you did, and check your health before each fight"
    return {"good": _good(f, mistakes), "mistakes": mistakes, "practice": practice}


AREAS = (("Fights and deaths", ("outnumbered", "same_killer", "early_deaths", "death_chains", "death_rate")),
         ("Ganks", ("few_early_ganks",)),
         ("Lane", ("behind_in_cs", "behind_in_level")),
         ("Farm", ("low_cs", "cs_stall")),
         ("Build", ("wrong_defence",)),
         ("Gold", ("unspent_gold_deaths", "floating_gold")),
         ("Turning fights into wins", ("unused_fights",)),
         ("Objectives", ("absent_objectives", "deaths_before_objectives")),
         ("Teamwork", ("low_participation",)),
         ("Vision", ("low_vision",)))


def _playbook(f: dict) -> list[str]:
    """The champion, matchup and team plan for this game."""
    mine, theirs = plans.get(f["champion"]), plans.get(f["opponent"])
    if not f["rift"] or not mine:
        return []
    out = [f"## Playing {f['champion']}" + (f" against {f['opponent']}" if theirs else ""), "",
           f"- **Early:** {plans.role_plan(f['champion'], f['role'], f['opponent'])}", f"- **Fights:** {mine['fight']}",
           f"- **Usual first items:** {', then '.join(plans.core_items(f['champion'], f['enemies']))}"]
    if theirs:
        out.append(f"- **To beat {f['opponent']}:** {theirs['versus']}")
    team = plans.team_strategy(f["champion"], f["allies"], f["enemies"])
    return out + ([f"- **Team strategy:** {team}"] if team else []) + [""]


def _areas(f: dict) -> list[str]:
    """One verdict per side of the game, so the review never hangs on a single habit."""
    results, out = _run_checks(f), []
    for name, keys in AREAS:
        if (name == "Ganks") != (f["role"] == "JUNGLE") and name in ("Ganks", "Lane", "Farm"):
            continue
        judged = [results[k] for k in keys if results[k] is not None]
        found = sorted(filter(None, judged), key=lambda x: -x["weight"])
        if found:
            out.append(f"- **{name}: work on this.** {found[0]['text']}")
        elif judged:
            out.append(f"- **{name}: fine.**")
        else:
            out.append(f"- **{name}:** not enough data to judge.")
    return out


def _title(f: dict) -> str:
    return f["champion"] + (f" {ROLE_WORDS[f['role']]}" if f["lane_analysis"] else "")


def _assemble(intro: str, lines: list[str], trend: str) -> str:
    text = ""
    for parts in ([intro, *lines, trend], [intro, *lines], lines, [lines[0], lines[-1]]):
        text = " ".join(p for p in parts if p)
        if len(text.split()) <= MAX_WORDS:
            break
    return text


def _written(f: dict, plan: dict, trend: dict) -> str:
    def show(value, suffix=""):
        return "not recorded" if value is None else f"{value}{suffix}"

    out = [f"# {_title(f)}, {_clock(f['duration'])}", "",
           f"Result: {f['result']}. Mode: {f['mode'] or 'unknown'}.", ""]
    if plan["good"]:
        out += ["## What went well", "", plan["good"], ""]
    out += ["## Biggest mistakes", ""]
    out += [f"{i}. {m['text']}" for i, m in enumerate(plan["mistakes"], 1)] or \
        ["Nothing stood out in the recorded data."]
    out += ["", "## Practise next game", "", plan["practice"][0].upper() + plan["practice"][1:] + ".", "",
            *_playbook(f), "## Every area", "", *_areas(f), "",
            "## Numbers", "",
            f"- Kills, deaths, assists: {show(f['kills'])} / {show(f['deaths']['count'])} / {show(f['assists'])}",
            f"- Kill participation: {show(f['kill_participation'], '%')}"]
    if f["lane_analysis"]:
        cs = f["cs"]
        out.append(f"- Creep score at 10 / 15 / 20: {show(cs['at_10'])} / {show(cs['at_15'])} / "
                   f"{show(cs['at_20'])}; per minute: {show(cs['per_min'])}"
                   + (" (the API reported it in steps of ten)" if cs["coarse"] else ""))
        for minute in (10, 15):
            v = f["versus"][f"at_{minute}"]
            if v:
                creeps = "" if v["cs_diff"] is None else f", creeps {v['cs_diff']:+d}"
                level = "not recorded" if v["level_diff"] is None else f"{v['level_diff']:+d}"
                out.append(f"- Against {f['opponent']} at {minute}: level {level}{creeps}")
        if f["cs_stall"]:
            s = f["cs_stall"]
            out.append(f"- Longest time alive without creep score change before 20:00: {_clock(s['seconds'])} "
                       f"({_clock(s['start'])} to {_clock(s['end'])})")
    if f["rift"]:
        out.append(f"- Vision score: {show(f['vision']['score'])} ({show(f['vision']['per_min'])} per minute)")
        over = f["gold"]["seconds_over_1500"], f["gold"]["seconds_over_2500"]
        out.append("- Time holding 1500 / 2500 gold or more: "
                   + " / ".join("not recorded" if s is None else _clock(s) for s in over))
    if f["duels"] and f["duels"]["killers"]:
        out.append("- Killed by: " + ", ".join(
            f"{n} x{e['kills']}" + (f" ({e['solo']} solo)" if e["solo"] else "")
            for n, e in sorted(f["duels"]["killers"].items(), key=lambda p: -p[1]["kills"])))
        if f["lane_analysis"]:
            out.append(f"- Kills between you and {f['opponent']}: "
                       f"{f['duels']['lane_kills']} for you, {f['duels']['lane_deaths']} for them")
    if f["tempo"]:
        out.append(f"- Fights won: {f['tempo']['fights']}, followed by a turret or objective within "
                   f"a minute: {f['tempo']['converted']}")
        out.append(f"- Your part in team turrets: {f['tempo']['turrets_joined']} of {f['tempo']['turrets_team']}; "
                   f"big objectives: {f['tempo']['big_joined']} of {f['tempo']['big_team']}")
    if f["deaths"]["list"]:
        out.append("- Deaths: " + ", ".join(
            _clock(d["time"]) + (f" ({d['gold']} gold)" if d["gold"] is not None else "")
            for d in f["deaths"]["list"]))
    if f["objectives"] is not None:
        for side, label in (("mine", "your team"), ("enemy", "enemy team"), ("unknown", "unclear")):
            if f["objectives"][side] or side != "unknown":
                taken = ", ".join(f"{k} x{n}" for k, n in f["objectives"][side].items()) or "none"
                out.append(f"- Objectives, {label}: {taken}")
    out += [f"- Share of the game sampled: {round(f['sampled_share'] * 100)}%", "", "## Trends", "",
            trend["note"]]
    out += [f"- {p['text']}" for p in trend["patterns"]]
    same = trend["same_champion"]
    if same and 3 <= same["games"] < trend["games"]:
        name = f"{same['champion']} {ROLE_WORDS.get(same['role'], '')}".strip()
        out += ["", f"On {name} ({same['games']} games):"]
        out += [f"- {p['text']}" for p in same["patterns"]] or ["- No recurring pattern."]
    return "\n".join(out) + "\n"


def build(path: Path, folder: Path, generate) -> dict:
    """Review one saved game. Keys: spoken, written, source ('model', 'rules' or 'none'),
    fallback_reason, facts, plan."""
    game = load_game(path)
    try:
        f = facts(game) if game else None
    except _BAD_DATA:
        f = None
    if f is None:
        return {"spoken": "I could not read the recording of that game, so there is no review.",
                "written": "The recording could not be read.\n", "source": "none",
                "fallback_reason": "unreadable game file", "facts": None, "plan": None}
    trend = trends(folder, until=game["started_at"])
    recurring = {p["key"]: p for p in trend["patterns"]}
    plan = _plan(f, recurring)

    points = [("GOOD", plan["good"])] if plan["good"] else []
    points += [(label, m["text"]) for label, m in zip(("FIRST", "SECOND"), plan["mistakes"])]
    points.append(("NEXT", f"Next game, {plan['practice']}."))
    lines, reason = _phrase(points, generate)
    source = "model" if lines else "rules"
    if not lines:
        lines = dict(points)
        if "SECOND" in lines:
            lines["SECOND"] = "Also, " + lines["SECOND"][0].lower() + lines["SECOND"][1:]
    if not plan["mistakes"]:
        following = lines.pop("NEXT")
        lines |= {"NONE": "No clear mistake stood out in what I recorded.", "NEXT": following}
    seen = next((recurring[m["key"]] for m in plan["mistakes"] if m["key"] in recurring), None)
    remark = (f"I have now seen {seen['label']} in {_words(seen['count'])} "
              f"of the last {_words(seen['of'])} games I could judge." if seen else "")
    spoken_families = {m["family"] for m in plan["mistakes"]}
    also = [name.lower() for name, keys in AREAS
            if any(r and r["family"] not in spoken_families for r in (_run_checks(f)[k] for k in keys))]
    if also:
        remark = f"{remark} The written review also covers {_join(also[:3])}.".strip()
    outcome = {"win": "a win in ", "loss": "a loss in "}.get(f["result"], "")
    intro = f"{_title(f)}, {outcome}{_count(f['minutes'], 'minute')}."
    return {"spoken": _assemble(intro, list(lines.values()), remark),
            "written": _written(f, plan, trend), "source": source, "fallback_reason": reason,
            "facts": f, "plan": plan}
