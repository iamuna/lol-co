"""Wider live coaching: matchup, builds, tempo, threats, power spikes and the state of the game.

Works on a TipEngine. Uses only the scoreboard, the kill feed and the player's own state, plus public
champion and item facts. Enemy items and levels are left alone: see TipEngine.opponent_gaps.
"""
from collections import Counter

from . import gamedata, plans
from .live import base_name

PLAN_UNTIL = 420
ROLE_WORDS = {"TOP": "top", "JUNGLE": "jungle", "MIDDLE": "mid", "BOTTOM": "bot", "UTILITY": "support"}
FED_ALLY, FED_ENEMY = (5, 4), (4, 3)        # kills, kills minus deaths
NO_ULT_AT_SIX = {"Elise", "Jayce", "Karma", "Nidalee", "Udyr"}
STATE_CHECKS = (8, 13, 18, 24, 30)          # minutes
COUNT = {2: "twice", 3: "three times", 4: "four times", 5: "five times"}


def _champ(player):
    return str(player.get("championName") or "")


def _score(player, key):
    scores = player.get("scores")
    value = scores.get(key) if isinstance(scores, dict) else 0
    return value if isinstance(value, int) else 0


def _items(player):
    items = player.get("items")
    return [str(i.get("displayName") or "") for i in items if isinstance(i, dict)] if isinstance(items, list) else []


class Strategy:
    def __init__(self, tip):
        self.tip = tip
        self.big_items = None
        self.level = None
        self.low_since = None

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _by_name(engine):
        return {base_name(p): p for p in engine.players if engine.teams.get(base_name(p))}

    def _killers(self, engine):
        """Enemy champions who killed the player, with counts."""
        me, people = base_name(engine.mine), self._by_name(engine)
        if me not in people:
            return Counter()
        killers = [people.get(base_name({"summonerName": e.get("KillerName")})) for e in engine.events
                   if e["EventName"] == "ChampionKill" and base_name({"summonerName": e.get("VictimName")}) == me]
        return Counter(_champ(p) for p in killers if p and p.get("team") != engine.team)

    # ------------------------------------------------------------ kill feed
    def on_events(self, engine, events, mode):
        """[(event time, Tip)] for fresh events."""
        out = []
        me = base_name(engine.mine)
        for event in events:
            if event["EventName"] != "ChampionKill" or me not in engine.teams:
                continue
            victim = base_name({"summonerName": event.get("VictimName")})
            killer = base_name({"summonerName": event.get("KillerName")})
            if killer == me and victim != me and mode in ("rift", "swift") and not engine.dead \
                    and engine._ready("won", 100):
                gold = engine.gold or 0
                follow = (("Take what is free nearby, then recall and spend your gold." if engine.role == "JUNGLE"
                           else "Shove the wave, then a recall locks in the lead.") if gold >= 900 else
                          "Turn it into something: the wave, turret damage, an objective, or a deeper ward.")
                out.append((event["EventTime"], self.tip(f"Good kill. {follow}", 2, "won", 9.0)))
            elif victim == me:
                name, times = next(iter(self._killers(engine).most_common(1)), ("", 0))
                last = self._by_name(engine).get(killer)
                if last and _champ(last) == name and times >= 2 and engine._ready(f"nemesis:{name}:{times}") \
                        and engine._ready("nemesis", 150):
                    engine._said["nemesis"] = engine._now
                    gold = int((engine.gold or 0) // 100 * 100)
                    shop = f" You also have {gold} gold to spend." if gold >= 500 else ""
                    entry = plans.get(name)
                    advice = entry["versus"] if entry else \
                        "Next time, waiting for an ally or for a key ability to miss is an option."
                    out.append((event["EventTime"], self.tip(
                        f"{name} has killed you {COUNT.get(times, 'many times')}. {advice}{shop}", 2, f"nemesis:{name}:{times}", 14.0)))
        return out

    # ------------------------------------------------------------ situations
    def collect(self, engine, mode):
        rift = mode in ("rift", "swift")
        if rift:
            yield from self._low_health(engine)
        yield from self._build(engine)
        if rift:
            yield from self._opening(engine, mode)
        yield from self._plan(engine)
        yield from self._items_done(engine)
        if rift:
            yield from self._fights(engine, mode)
            yield from self._ultimate(engine)
            yield from self._swing(engine)
            yield from self._losing_lane(engine)
            yield from self._state(engine)
        yield from self._threats(engine, rift)

    def _enemies(self, engine):
        return [p for p in engine.players if p.get("team") != engine.team]

    def _rival(self, engine):
        found = [p for p in self._enemies(engine) if engine.role and p.get("position") == engine.role]
        return _champ(found[0]) if len(found) == 1 else ""

    def _opening(self, engine, mode):
        """Who you are, what to start with, the lane plan, the matchup, then the team strategy."""
        if engine._now > PLAN_UNTIL:
            return
        me, rival = _champ(engine.mine), self._rival(engine)
        mine, theirs = plans.get(me), plans.get(rival)
        if engine._now <= 180 and me and engine._ready("intro"):
            text = " ".join(filter(None, ["You are", me, ROLE_WORDS.get(engine.role)]))
            text += f", against {rival}." if rival else "."
            shopping = engine._now < 75 and not [i for i in engine.items or [] if i.get("slot") != 6]
            buy = plans.start_buy(
                me, engine.role, mode == "swift", [_champ(p) for p in self._enemies(engine)]) if shopping else ""
            yield self.tip(f"{text} {buy}".strip(), 1, "intro", 30.0)
        if mine and engine._ready("lane"):
            yield self.tip(f"Your plan. {plans.role_plan(me, engine.role, rival)}", 2, "lane", 25.0)
        if theirs and engine._ready("versus"):
            yield self.tip(f"Against {rival}. {theirs['versus']}", 2, "versus", 25.0)
        if engine.role == "JUNGLE" and engine._ready("gank"):
            sides = [{p.get("position"): _champ(p) for p in engine.players if (p.get("team") == engine.team) == own}
                     for own in (True, False)]
            idea = plans.gank_idea(*sides)
            if idea:
                yield self.tip(f"Gank idea. {idea}", 2, "gank", 25.0)
        if engine._ready("strategy"):
            ours = [_champ(p) for p in engine.players if p.get("team") == engine.team]
            text = plans.team_strategy(me, ours, [_champ(p) for p in self._enemies(engine)])
            if text:
                yield self.tip(f"Team strategy. {text}", 2, "strategy", 25.0)

    def _fights(self, engine, mode):
        """Around the end of lane, how this champion wins fights."""
        start = 480 if mode == "swift" else 780
        mine = plans.get(_champ(engine.mine))
        if mine and start <= engine._now <= start + 420 and engine._ready("fights"):
            yield self.tip(f"Fights matter more from here. {mine['fight']}", 2, "fights", 25.0)

    def _plan(self, engine):
        if not 20 <= engine._now <= PLAN_UNTIL or not engine._ready("plan"):
            return
        kinds = {_champ(p): gamedata.damage(_champ(p)) for p in self._enemies(engine)}
        for kind, defence in (("magic", "Magic resist"), ("physical", "Armor")):
            names = [n for n, k in kinds.items() if k == kind]
            if len(names) >= 3:
                size = {3: "three", 4: "four"}.get(len(names), "all")
                yield self.tip(f"Game plan. {size.capitalize()} of their champions deal mostly {kind} damage. "
                               f"{defence} is worth more than usual this game.", 2, "plan", 20.0)
                return
        healer = next((n for n in kinds if n in gamedata.HEALERS), None)
        if healer:
            yield self.tip(f"Game plan. {healer} heals a lot, so an anti heal item is an option early.",
                           2, "plan", 20.0)

    def _items_done(self, engine):
        if engine.items is None:
            return
        now = {n for n in _items(engine.mine) if gamedata.is_big_item(n)}
        if self.big_items is None:
            self.big_items = now
            return
        new, self.big_items = now - self.big_items, self.big_items | now
        for name in sorted(new)[:1]:
            if len(self.big_items) <= 3:
                engine._pending.append((engine._now, self.tip(
                    f"{name} is done. You are stronger now, so look for a fight or an objective.",
                    2, f"item:{name}", 15.0)))
        return
        yield

    def _ultimate(self, engine):
        level = engine.mine.get("level")
        if not isinstance(level, int):
            return
        if self.level is not None and self.level < 6 <= level and _champ(engine.mine) not in NO_ULT_AT_SIX:
            engine._pending.append((engine._now, self.tip(
                "Level six. Check which lane is pushed toward your side, because your ultimate can win it."
                if engine.role == "JUNGLE" else "Level six. Your ultimate opens up a kill or a roam.", 3, "six", 15.0)))
        self.level = level
        return
        yield

    def _low_health(self, engine):
        stats = engine.stats
        health, most = stats.get("currentHealth"), stats.get("maxHealth")
        if engine.dead or not health or not most or health / most > 0.28:
            self.low_since = None
            return
        if self.low_since is None:
            self.low_since = engine._now
        if engine._now - self.low_since >= 10 and engine._ready("low", 200):
            yield self.tip("You are still low. A reset now is safer than another fight.",
                           2, "low", 6.0)

    def _threats(self, engine, rift):
        if engine._now < 200:
            return

        def fed(players, limits):
            strong = [p for p in players if _score(p, "kills") >= limits[0]
                      and _score(p, "kills") - _score(p, "deaths") >= limits[1]]
            return max(strong, key=lambda p: _score(p, "kills") - _score(p, "deaths"), default=None)
        enemy = fed(self._enemies(engine), FED_ENEMY)
        if enemy and engine._ready("fed:enemy", 420):
            yield self.tip(f"{_champ(enemy)} is their biggest threat with {_score(enemy, 'kills')} kills. "
                           "Fighting them with numbers, or away from them, are options.", 2, "fed:enemy", 15.0)
        ally = fed([p for p in engine.players if p.get("team") == engine.team and p is not engine.mine], FED_ALLY)
        if ally and rift and engine._ready("fed:ally", 480):
            yield self.tip(f"{_champ(ally)} is your strongest ally with {_score(ally, 'kills')} kills. "
                           "Playing near them is an option.", 3, "fed:ally", 15.0)

    def _build(self, engine):
        """What to buy next, said while dead because that is when the shop is open."""
        if not engine.dead or engine.items is None or engine._now < 420 or engine._full_build():
            return
        mine = _items(engine.mine)
        killers = self._killers(engine)
        total = sum(killers.values())
        if gamedata.is_frontline(_champ(engine.mine)) and total >= 3 and engine._ready("resist", 360):
            for kind, defence in (("magic", "magic resist"), ("physical", "armor")):
                share = sum(n for c, n in killers.items() if gamedata.damage(c) == kind)
                if share >= 0.75 * total and not gamedata.resists(mine, kind):
                    yield self.tip(f"Most of your deaths came from {kind} damage champions. "
                                   f"A {defence} item next is an option.", 2, "resist", 12.0)
        healer = max((p for p in self._enemies(engine) if _champ(p) in gamedata.HEALERS
                      and _score(p, "kills") >= 4), key=lambda p: _score(p, "kills"), default=None)
        team = [p for p in engine.players if p.get("team") == engine.team]
        if healer and engine._ready("antiheal", 600) \
                and not any(gamedata.has_antiheal(_items(p)) for p in team):
            yield self.tip(f"{_champ(healer)} is ahead and heals a lot, and nobody on your team has anti heal. "
                           "It is an option for your next buy.", 2, "antiheal", 12.0)

    def _losing_lane(self, engine):
        """For junglers: a lane where the same enemy keeps killing the same ally."""
        if engine.role != "JUNGLE" or not 120 <= engine._now <= 840 or not engine._ready("lane:losing", 240):
            return
        people, pairs = self._by_name(engine), Counter()
        for e in engine.events:
            if e["EventName"] == "ChampionKill":
                k, v = (people.get(base_name({"summonerName": e.get(n)})) for n in ("KillerName", "VictimName"))
                if k and v and k is not engine.mine and v is not engine.mine and v.get("team") == engine.team \
                        and k.get("team") != engine.team and k.get("position") == v.get("position"):
                    pairs[_champ(k), _champ(v), plans.LANES.get(v.get("position"), "")] += 1
        (killer, victim, lane), times = next(iter(pairs.most_common(1)), (("", "", ""), 0))
        if times >= 2 and lane:
            yield self.tip(f"{killer} is beating {victim} {lane}. Help there soon, or trade it for something "
                           "on the other side of the map.", 2, "lane:losing", 12.0)

    def _swing(self, engine):
        """React as soon as the score gets lopsided instead of waiting for a checkpoint."""
        if engine._now < 180 or engine.dead:
            return
        ours = sum(_score(p, "kills") for p in engine.players if p.get("team") == engine.team)
        lead = ours - sum(_score(p, "kills") for p in self._enemies(engine))
        if lead <= -4 and engine._ready("swing:behind", 300):
            yield self.tip(f"You are {-lead} kills behind, so the plan changes. No even fights: farm, ward your side, "
                           "and only fight with more people than they have.", 2, "swing:behind", 15.0)
        elif lead >= 4 and engine._ready("swing:ahead", 420):
            yield self.tip(f"You are {lead} kills ahead. Use it now on turrets, dragons and their jungle.",
                           2, "swing:ahead", 15.0)

    def _state(self, engine):
        minute = engine._check(STATE_CHECKS)
        if minute is None or not engine._ready(f"state:{minute}") or engine.dead:
            return
        ours = sum(_score(p, "kills") for p in engine.players if p.get("team") == engine.team)
        lead = ours - sum(_score(p, "kills") for p in self._enemies(engine))
        towers = Counter(engine.turret_owner(e) for e in engine.events if e["EventName"] == "TurretKilled")
        other = "CHAOS" if engine.team == "ORDER" else "ORDER"
        gap = towers[other] - towers[engine.team]
        if lead >= 5 and gap >= 0:
            text = ("Your team is well ahead. Turrets and objectives end games, so chasing kills is worth less now."
                    if minute >= 13 else
                    "Your team is ahead in kills. Turning that into turrets is the next step.")
        elif lead <= -5 and gap <= 0:
            text = ("Your team is behind. Trading for the other side of the map, or defending under turrets, "
                    "are options until your items catch up.")
        elif gap <= -3:
            text = "The kills are close, but they lead in turrets. Catching side waves is an option."
        else:
            return
        yield self.tip(text, 3, f"state:{minute}", 20.0)
