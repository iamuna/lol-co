"""Turns live match snapshots into short spoken tips.

Everything here comes from the scoreboard, the player's own gold, and announced events.
Nothing about enemy cooldowns or positions.
"""
import math
import re
from dataclasses import dataclass

from .live import base_name, me as find_me
from . import plans
from .strategy import Strategy

# --------------------------------------------------------------------------------------
# Game rules. Checked 2026-12-21 for patch 26.24 (the 26.2 to 26.24 notes were searched and
# show no change to these). Season 2027 starts with patch 27.1 in January: CHECK AGAIN THEN.
#
# Summoner's Rift, seconds of game time:
#   minions 0:30, Baron first spawn 20:00, Atakhan removed
#     https://www.leagueoflegends.com/en-us/news/game-updates/patch-26-1-notes/
#   dragon 5:00, back 5:00 after a kill; Elder replaces it after a team's 4th, 6:00 after a kill
#     https://wiki.leagueoflegends.com/en-us/Dragon_pit
#     https://wiki.leagueoflegends.com/en-us/Elder_Dragon
#   void grubs 8:00, once           https://wiki.leagueoflegends.com/en-us/Voidgrub
#   Rift Herald 15:00, once         https://wiki.leagueoflegends.com/en-us/Rift_Herald
#   Baron respawn 6:00, buff 3:00   https://wiki.leagueoflegends.com/en-us/Baron_Nashor
#   inhibitor back after 5:00       https://wiki.leagueoflegends.com/en-us/Inhibitor
#   control ward is item 2055       https://wiki.leagueoflegends.com/en-us/Control_Ward
DRAGON_FIRST, DRAGON_RESPAWN = 300, 300
ELDER_RESPAWN = 360
GRUBS_AT, HERALD_AT = 480, 900
BARON_FIRST, BARON_RESPAWN = 1200, 360
SOUL_DRAGONS = 4
CONTROL_WARD = 2055
# Swiftplay: Baron 12:00, Elder 15:00, soul after 2 dragons, no grubs or Herald, champions
# start at level 3. Its first dragon and respawn times are not confirmed, so not used.
#     https://www.leagueoflegends.com/en-us/news/game-updates/patch-26-1-notes/
#     https://wiki.leagueoflegends.com/en-us/Swiftplay
SWIFT_BARON_FIRST, SWIFT_ELDER_FIRST, SWIFT_SOUL_DRAGONS = 720, 900, 2
SWIFT_START_LEVEL = 3
# League Classic (until patch 27.1) is a different ruleset whose API name is undocumented. If
# it reports itself as normal Summoner's Rift, only late minions (modern ones spawn at 0:30)
# or impossibly early objective kills can reveal it.
LATE_MINIONS = 75

# Total gold cost of Summoner's Rift items, patch 26.24. The API's own "price" field is not
# documented as the full cost, so it is not used. An unknown item means no item comparison.
#     https://ddragon.leagueoflegends.com/cdn/16.24.1/data/en_US/item.json
_ITEMS_BY_COST = {
    0: (1501, 1502, 1503, 1505, 1506, 1507, 1508, 1509, 1510, 1511, 1512, 1515, 1516, 1517,
        1518, 1519, 1520, 1521, 1522, 1523, 1524, 3330, 3340, 3363, 3364, 3599, 3600,),
    60: (2001, 2007,),
    150: (2031,),
    200: (1004,),
    250: (1042, 2022,),
    300: (1001, 1006, 1027, 1029, 2422,),
    350: (1036, 1082,),
    400: (1028, 1033, 1052, 1056, 1086, 3070, 3865, 3866, 3867, 3869, 3870, 3871, 3876, 3877,),
    450: (1054, 1055, 1083, 1101, 1102, 1103, 1105, 1106, 1107, 1120,),
    500: (2033,),
    600: (1018, 3114, 3144,),
    700: (1043,),
    775: (6690,),
    800: (1031, 3066, 3067, 3076, 3123, 3801, 3916,),
    850: (1026, 1057, 3108,),
    875: (1037,),
    900: (1011, 1053, 2508, 3010, 3013, 3024, 3057, 3113, 3158, 3171, 3176, 4642, 6660,),
    950: (2051, 3112, 3177, 3184,),
    1000: (3009, 3082, 3117, 3134, 3170,),
    1050: (3133,),
    1100: (2019, 3006, 3008, 3020, 3044, 3145, 3168, 3172, 3175, 4630,),
    1150: (2021,),
    1200: (1058, 3047, 3051, 3077, 3086, 3174, 3802,),
    1250: (3111, 3173, 3211,),
    1265: (4635,),
    1300: (1038, 3140, 3147, 3155, 3803, 6670,),
    1337: (2020,),
    1450: (3035,),
    1500: (3041,),
    1600: (2420, 2421, 4632,),
    1900: (3011,),
    2200: (2065, 3050, 3190, 3504, 6617, 6620,),
    2250: (2526, 2530, 6616,),
    2300: (2524, 3107, 3109, 3222,),
    2400: (3002, 3119, 3121, 4005,),
    2450: (3075,),
    2500: (3110, 6621, 6695, 8001,),
    2600: (2525, 3116, 6657,),
    2650: (2512, 3046, 3085, 3094, 3152, 6675, 8020,),
    2700: (3065, 3118, 3143, 4628, 6701,),
    2750: (6655, 6696,),
    2765: (4636,),
    2800: (2502, 2503, 2522, 2523, 3068, 3091, 3142, 3179, 4401, 4646, 6664, 6697,),
    2850: (3165, 6693, 6698,),
    2900: (2504, 3003, 3004, 3040, 3042, 3100, 3115, 3742, 6662, 6692, 8010,),
    3000: (2520, 3032, 3033, 3071, 3073, 3084, 3087, 3102, 3124, 3135, 3137, 3146, 3181, 3302,
        3814, 4629, 4637, 6609, 6653, 6672, 6673, 6676, 6694, 6699,),
    3050: (3508,),
    3100: (2510, 2517, 3083, 3156, 3161, 4633, 6610,),
    3200: (3026, 3053, 3095, 3139, 3153, 4645, 6665,),
    3250: (3157,),
    3300: (2501, 3036, 3074, 3748, 6333, 6631,),
    3333: (3078,),
    3400: (3072,),
    3500: (3031, 3089,),
}
ITEM_COST = {item: cost for cost, items in _ITEMS_BY_COST.items() for item in items}

# --------------------------------------------------------------------------------------
# Coaching judgement, not game rules.
CS_PER_MINUTE = {"TOP": 6.5, "JUNGLE": 5.5, "MIDDLE": 7.0, "BOTTOM": 7.0}
CS_FROM = 60                    # nothing to farm before about 1:00
CS_CHECKS = (6, 10, 14, 18, 22)     # minutes
CS_LOW, CS_GOOD = 0.8, 1.05
CS_ROUNDING = 9                 # tolerance: the live count is believed to move in tens
VISION_PER_MINUTE = {"TOP": 0.4, "JUNGLE": 0.6, "MIDDLE": 0.4, "BOTTOM": 0.4, "UTILITY": 1.1}
VISION_CHECKS = (12, 20, 28)
CHECK_WINDOW = 90
RECALL_GOLD = ((9 * 60, 1100), (14 * 60, 1300), (25 * 60, 1700), (math.inf, 2300))
RECALL_ROLE = {"UTILITY": 0.7, "JUNGLE": 0.9}
RECALL_HOLD = 15                # seconds above the threshold first
DEAD_GOLD = 500
ITEM_GAP, LEVEL_GAP = 1500, 2
NO_CONTROL_WARD = 7 * 60

# Chatter limits, in game seconds.
MIN_GAP = 20                    # between any tip and the next non-urgent one
QUIET_GAP = 45                  # same, for priority 3
MAX_PER_MINUTE = 2              # non-urgent
EVENT_FRESH = 15                # older events are not worth announcing

ROLE_NAMES = {"TOP": "top laner", "JUNGLE": "jungler", "MIDDLE": "mid laner",
              "BOTTOM": "bot laner", "UTILITY": "support"}
NUMBERS = {2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six", 7: "Seven", 8: "Eight"}


@dataclass
class Tip:
    text: str
    priority: int           # 1 urgent .. 3 nice to know
    key: str
    expires_in: float


def _num(value, default=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return value


def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _name(value):
    return base_name({"summonerName": value})


def _role(player):
    value = player.get("position")
    return value if isinstance(value, str) and value in ROLE_NAMES else ""


def _hundreds(gold):
    return int(gold // 100 * 100)


def _building_team(name):
    """Owner of a structure from its internal name, e.g. Barracks_T1_L1 or Barracks_TOrder_L1."""
    found = re.search(r"_T(1|2|100|200|Order|Chaos)(?:_|L\d|$)", str(name or ""), re.I)
    if not found:
        return None
    return "ORDER" if found.group(1).lower() in ("1", "100", "order") else "CHAOS"


def _is_elder(event):
    return str(event.get("DragonType")).lower() == "elder"


class TipEngine:
    """Call update() about once a second with the newest snapshot."""

    def __init__(self, opponent_gaps=False):
        # Off by default: it is unconfirmed whether the API shows an opponent's live level and
        # items or only what the player last saw. Live values would reveal hidden information.
        self.opponent_gaps = opponent_gaps
        self._reset()

    def _reset(self):
        self._now = None
        self._identity = None
        self._seen_events = None    # None until the first snapshot
        self._pending = []          # (created, tip) from events
        self._said = {}             # key -> game time
        self._spoken = []           # (game time, priority)
        self._gold_since = None
        self._recall_gold = None    # gold when a recall was last suggested
        self._control_seen = None
        self._had_control = False
        self._swift = False
        self._strategy = Strategy(Tip)

    # ---------------------------------------------------------------- main entry
    def update(self, snapshot):
        if not isinstance(snapshot, dict):
            return []
        game = _dict(snapshot.get("gameData"))
        now = _num(game.get("gameTime"))
        mine = find_me(snapshot)
        if now is None or mine is None or mine.get("team") not in ("ORDER", "CHAOS"):
            return []
        identity = (base_name(mine), mine["team"])
        if self._now is not None and (now < self._now - 5 or identity != self._identity):
            self._reset()
        if self._now is None:
            self._identity, self._control_seen = identity, now
        self._now = now

        self._load(snapshot, mine)
        new_events = self._new_events()
        mode = self._mode(game)
        if mode == "silent" or any(e["EventName"] == "GameEnd" for e in self.events):
            return []
        if mode in ("rift", "swift"):
            self._announce(new_events, mode)
            self._pending += self._strategy.on_events(self, new_events, mode)
        self._pending = [(t, tip) for t, tip in self._pending if now - t < EVENT_FRESH]
        return self._choose([tip for _, tip in self._pending] + self._collect(mode))

    def _load(self, snapshot, mine):
        self.mine = mine
        self.team = mine["team"]
        self.role = _role(mine)
        self.dead = mine.get("isDead") is True
        self.players = _list(snapshot.get("allPlayers"))
        self.events = [e for e in _list(_dict(snapshot.get("events")).get("Events"))
                       if _num(e.get("EventTime")) is not None and isinstance(e.get("EventName"), str)]
        self.gold = _num(_dict(snapshot.get("activePlayer")).get("currentGold"))
        self.stats = _dict(_dict(snapshot.get("activePlayer")).get("championStats"))
        self.scores = _dict(mine.get("scores"))
        self.items = _list(mine["items"]) if isinstance(mine.get("items"), list) else None
        teams = {}
        for player in self.players:
            teams.setdefault(base_name(player), set()).add(str(player.get("team")))
        self.teams = {n: next(iter(t)) for n, t in teams.items() if n and len(t) == 1}
        # If the event list starts late (after a reconnect, say) dragon counts are unknown.
        self.full_history = self._now < 60 or any(e["EventName"] == "GameStart" for e in self.events)

    def _new_events(self):
        ids = {self._event_id(e): e for e in self.events}
        if self._seen_events is None:       # joined now: everything so far is old news
            self._seen_events = set(ids)
            return []
        fresh = [e for i, e in ids.items() if i not in self._seen_events
                 and self._now - e["EventTime"] < EVENT_FRESH]
        self._seen_events |= set(ids)
        return fresh

    @staticmethod
    def _event_id(event):
        number = event.get("EventID")
        return number if isinstance(number, int) else f"{event['EventName']}{event['EventTime']}"

    def _mode(self, game):
        """rift, swift, aram, arena, other, or silent."""
        mode, number = str(game.get("gameMode") or "").upper(), game.get("mapNumber")
        if not mode or "TFT" in mode or mode.startswith("TUTORIAL") or mode == "STRAWBERRY" \
                or number in (22, 33):
            return "silent"
        if number == 30 or mode == "CHERRY":
            return "arena"
        if number in (12, 14):
            return "aram"
        if number != 11 or mode not in ("CLASSIC", "PRACTICETOOL", "SWIFTPLAY"):
            return "other"
        if mode == "SWIFTPLAY":
            return "swift"
        # Swiftplay may also report CLASSIC: everyone at level 3 from the start gives it away.
        levels = [_num(p.get("level"), 0) for p in self.players]
        if self._now < 40 and min(levels) >= SWIFT_START_LEVEL:
            self._swift = True
        if self._swift:
            return "swift"
        earliest = {"DragonKill": DRAGON_FIRST, "HordeKill": GRUBS_AT,
                    "HeraldKill": HERALD_AT, "BaronKill": BARON_FIRST}
        for event in self.events:
            name, at = event["EventName"], event["EventTime"]
            if at < earliest.get(name, 0) or (name == "MinionsSpawning" and at > LATE_MINIONS):
                return "other"      # not the ruleset the timers were checked for
        return "rift"

    # ---------------------------------------------------------------- limits
    def _choose(self, tips):
        """At most one tip per update; the rest are offered again while they still apply."""
        now = self._now
        self._spoken = [(t, p) for t, p in self._spoken if now - t < 60]
        since = now - self._spoken[-1][0] if self._spoken else math.inf
        calm = sum(p > 1 for _, p in self._spoken)
        if not tips:
            return []
        tip = min(tips, key=lambda t: t.priority)
        if tip.priority > 1 and (since < MIN_GAP or calm >= MAX_PER_MINUTE):
            return []
        if tip.priority > 2 and since < QUIET_GAP:
            return []
        self._said[tip.key] = now
        self._spoken.append((now, tip.priority))
        self._pending = [(t, p) for t, p in self._pending if p is not tip]
        if tip.key == "recall":
            self._recall_gold = self.gold
        return [tip]

    def _ready(self, key, cooldown=math.inf):
        return key not in self._said or self._now - self._said[key] >= cooldown

    # ---------------------------------------------------------------- events
    def _taker(self, event):
        """Team that took an objective, or None if the names do not settle it."""
        assisters = event.get("Assisters")
        for name in [event.get("KillerName")] + (assisters if isinstance(assisters, list) else []):
            team = self.teams.get(_name(name))
            if team in ("ORDER", "CHAOS"):
                return team
        return None

    def _dragons(self):
        """(elemental kills by team, kills by unknown teams, last kill time, last was Elder)."""
        count, unknown, last, elder = {"ORDER": 0, "CHAOS": 0}, 0, None, False
        for event in sorted(self.events, key=lambda e: e["EventTime"]):
            if event["EventName"] != "DragonKill":
                continue
            last, elder = event["EventTime"], _is_elder(event)
            if elder:
                continue
            team = self._taker(event)
            if team:
                count[team] += 1
            else:
                unknown += 1
        return count, unknown, last, elder

    def _announce(self, events, mode):
        for event in events:
            name, team = event["EventName"], self._taker(event)
            ours = team == self.team
            text, priority = None, 1
            if name == "BaronKill":
                text = ("Baron taken." if team is None else
                        "Your team has Baron for three minutes. Grouping to push a lane is an option."
                        if ours else
                        "They have Baron for three minutes. Clearing waves near your towers is an option.")
            elif name == "DragonKill" and _is_elder(event):
                text = ("Elder Dragon taken." if team is None else
                        "Your team has the Elder buff. Looking for a fight is an option." if ours else
                        "They have the Elder buff. Avoiding fights until it ends is an option.")
            elif name == "DragonKill" and team and self.full_history:
                text, priority = self._soul_text(team, mode)
            elif name == "InhibKilled":
                text, priority = self._inhibitor_text(event, team), 2
            if text:
                key = f"event:{name}:{self._event_id(event)}"
                self._pending.append((event["EventTime"], Tip(text, priority, key, 12.0)))

    @staticmethod
    def turret_owner(event):
        return _building_team(event.get("TurretKilled"))

    def _soul_text(self, team, mode):
        needed = SOUL_DRAGONS if mode == "rift" else SWIFT_SOUL_DRAGONS
        count = self._dragons()[0][team]
        ours = team == self.team
        if count == needed:
            return ("Your team has the dragon soul. Elder Dragon comes next." if ours else
                    "The enemy team has the dragon soul. Elder Dragon comes next."), 1
        if count == needed - 1:
            return ("Your team is on soul point. The next dragon would give you the soul." if ours else
                    "The enemy team is on soul point. The next dragon matters a lot."), 2
        return None, 2

    def _inhibitor_text(self, event, team):
        owner = _building_team(event.get("InhibKilled"))
        if owner is None and team:
            owner = "CHAOS" if team == "ORDER" else "ORDER"
        if owner is None:
            return "An inhibitor is down for five minutes."
        if owner == self.team:
            return "Your inhibitor is down. Watch for super minions in that lane."
        return "Enemy inhibitor down. Super minions will push there, so another objective is an option."

    # ---------------------------------------------------------------- situations
    def _collect(self, mode):
        tips = []
        if mode in ("rift", "swift"):
            tips += self._objectives(mode)
        if mode in ("rift", "swift", "aram"):
            tips += self._numbers(mode)
        tips += self._arena_gold() if mode == "arena" else self._death(mode)
        if mode in ("rift", "swift"):
            tips += self._recall()
            tips += self._gaps() if self.opponent_gaps else []
        if mode in ("rift", "swift", "aram"):
            tips += self._strategy.collect(self, mode)
        if mode == "rift":
            tips += self._farm()
            tips += self._vision()
        return tips

    def _spawns(self, mode):
        """(name, verb, spawn time) of the next known objective spawns."""
        barons = [e["EventTime"] for e in self.events if e["EventName"] == "BaronKill"]
        if mode == "swift":
            return [("Elder Dragon", "spawns", SWIFT_ELDER_FIRST), ("Baron", "spawns", SWIFT_BARON_FIRST)]
        spawns = [("Void grubs", "spawn", GRUBS_AT), ("Rift Herald", "spawns", HERALD_AT),
                  ("Baron", "spawns", max(barons) + BARON_RESPAWN if barons else BARON_FIRST)]
        count, unknown, last, elder = self._dragons()
        most = max(count.values())
        if last is None:
            spawns.append(("The first dragon", "spawns", DRAGON_FIRST))
        elif elder or most >= SOUL_DRAGONS:
            spawns.append(("Elder Dragon", "spawns", last + ELDER_RESPAWN))
        elif self.full_history and most + unknown < SOUL_DRAGONS:
            spawns.append(("The next dragon", "spawns", last + DRAGON_RESPAWN))
        return spawns

    def _objectives(self, mode):
        for name, verb, at in sorted(self._spawns(mode), key=lambda s: s[2]):
            left, key = at - self._now, f"spawn:{name}:{at:.0f}"
            if 25 <= left <= 62 and self._ready(key):
                when = "a minute" if left > 50 else f"{int(round(left, -1))} seconds"
                yield Tip(f"{name} {verb} in about {when}. Vision or pushing a lane first are options.",
                          2, key, 10.0)

    def _down(self, team, at_least=0):
        return sum(p.get("isDead") is True and _num(p.get("respawnTimer"), 99) >= at_least
                   for p in self.players if p.get("team") == team)

    def _numbers(self, mode):
        """Several players dead on one side, with enough time left for it to matter."""
        if self.dead:
            return
        enemy = "CHAOS" if self.team == "ORDER" else "ORDER"
        foes, allies = self._down(enemy, 8), self._down(self.team, 8)
        if foes - self._down(self.team) >= 2 and self._ready("numbers:up", 180):
            whole = foes == sum(p.get("team") == enemy for p in self.players)
            who = "The whole enemy team is" if whole else f"{NUMBERS.get(foes, 'Several')} enemies are"
            what = ("Pushing the wave is an option." if mode == "aram" else
                    self._advantage(mode))
            yield Tip(f"{who} down. {what}", 2, "numbers:up", 6.0)
        if allies - self._down(enemy) >= 2 and self._ready("numbers:down", 75 if mode == "aram" else 40):
            yield Tip(f"{NUMBERS.get(allies, 'Several')} allies are down. "
                      f"{'Wait for them to return.' if mode == 'aram' else 'Even a dragon is not worth that fight. Farm safely or recall until they return.'}", 2 if mode == "aram" else 1, "numbers:down", 6.0)

    def _next_buy(self):
        owned = [str(i.get("displayName") or "") for i in self.items or []]
        enemies = [str(p.get("championName") or "") for p in self.players if p.get("team") != self.team]
        return plans.next_buy(str(self.mine.get("championName") or ""), owned, self.gold, enemies)

    def _advantage(self, mode):
        """What a numbers advantage could buy, given the clock and the player's own state."""
        health, most = _num(self.stats.get("currentHealth")), _num(self.stats.get("maxHealth"))
        if health and most and health < 0.35 * most:
            return "You are low, so a safe reset is an option."
        barons = [e["EventTime"] for e in self.events if e["EventName"] == "BaronKill"]
        first = SWIFT_BARON_FIRST if mode == "swift" else BARON_FIRST
        if self._now >= first and (not barons or
                                   (mode == "rift" and self._now >= max(barons) + BARON_RESPAWN)):
            return "Baron or a turret could be free."
        if self.gold is not None and self.gold >= 2000:
            return "Push the wave, then spending your gold is an option."
        return "The nearest turret or wave is yours to take."

    def _full_build(self):
        return self.items is not None and sum(
            _num(i.get("slot"), 9) < 6 and not i.get("consumable") for i in self.items) >= 6

    def _death(self, mode):
        timer = _num(self.mine.get("respawnTimer"), 0)
        if not self.dead or timer < 4:
            return
        name = base_name(self.mine)
        deaths = [e["EventTime"] for e in self.events if e["EventName"] == "ChampionKill"
                  and _name(e.get("VictimName")) == name]
        unique = sum(base_name(p) == name for p in self.players) == 1
        recent = sum(self._now - d <= 300 for d in deaths)
        if mode in ("rift", "swift") and unique and recent >= 3 and self._ready("deaths", 300):
            yield Tip(f"{NUMBERS.get(recent, 'Several')} deaths in five minutes. "
                      "Playing back for a wave or two is an option.", 2, "deaths", min(timer, 10.0))
        key = f"dead:{_num(self.scores.get('deaths'), 0) or max(deaths, default=0)}"
        if self.gold is not None and self.gold >= DEAD_GOLD and not self._full_build() \
                and self._ready(key):
            yield Tip(f"You have about {_hundreds(self.gold)} gold. {self._next_buy() or 'You can shop while you wait.'}",
                      2, key, min(timer, 10.0))

    def _arena_gold(self):
        if self.gold is not None and self.gold >= 3000 and self._ready("arena:gold", 240):
            yield Tip(f"You are holding about {_hundreds(self.gold)} gold. "
                      "Worth spending at the next shop.", 3, "arena:gold", 15.0)

    def _recall(self):
        if self.gold is None or self.dead or self._full_build():
            self._gold_since = None
            return
        if self._recall_gold is not None and self.gold < self._recall_gold - 400:
            self._recall_gold = None        # spent it: ready for the next one
            self._said.pop("recall", None)
        needed = next(g for until, g in RECALL_GOLD if self._now < until)
        if self.gold < needed * RECALL_ROLE.get(self.role, 1.0):
            self._gold_since = None
            return
        if self._gold_since is None:
            self._gold_since = self._now
        if self._now - self._gold_since >= RECALL_HOLD and self._ready("recall", 240):
            moment = {"JUNGLE": "after this camp", "UTILITY": "when it is safe"}.get(
                self.role, "after this wave")
            yield Tip(f"You have about {_hundreds(self.gold)} gold. "
                      f"A recall {moment} is worth considering. {self._next_buy()}".strip(), 3, "recall", 15.0)

    @staticmethod
    def _worth(player):
        """Total cost of a player's items, or None if any item is unknown."""
        if not isinstance(player.get("items"), list):
            return None
        total = 0
        for item in _list(player["items"]):
            if item.get("consumable"):
                continue
            cost = ITEM_COST.get(_num(item.get("itemID")))
            if cost is None:
                return None
            total += cost * _num(item.get("count"), 1)
        return total

    def _gaps(self):
        rivals = [p for p in self.players if p.get("team") != self.team and self.role
                  and _role(p) == self.role]
        if len(rivals) != 1 or self._now < 240 or not self._ready("gap", 300):
            return
        rival, who = rivals[0], ROLE_NAMES[self.role]
        mine, theirs = _num(self.mine.get("level")), _num(rival.get("level"))
        if mine and theirs and abs(theirs - mine) >= LEVEL_GAP:
            size = NUMBERS.get(abs(theirs - mine), "several").lower()
            yield Tip(f"The enemy {who} is {size} levels ahead. Avoiding long fights alone is an option."
                      if theirs > mine else
                      f"You are {size} levels above the enemy {who}. Looking for a fight is an option.",
                      3, "gap", 15.0)
            return
        mine, theirs = self._worth(self.mine), self._worth(rival)
        if mine is not None and theirs is not None and abs(theirs - mine) >= ITEM_GAP:
            size = _hundreds(abs(theirs - mine))
            yield Tip(f"The enemy {who} is about {size} gold ahead in items. Fighting with allies helps."
                      if theirs > mine else
                      f"You are about {size} gold ahead of the enemy {who} in items.",
                      3, "gap", 15.0)

    def _check(self, minutes):
        """The checkpoint reached within the last CHECK_WINDOW seconds, if any."""
        return next((m for m in minutes if 0 <= self._now - m * 60 < CHECK_WINDOW), None)

    def _farm(self):
        minute, farm = self._check(CS_CHECKS), _num(self.scores.get("creepScore"))
        if minute is None or farm is None or self.role not in CS_PER_MINUTE:
            return
        target = CS_PER_MINUTE[self.role] * (self._now - CS_FROM) / 60
        key = f"farm:{minute}"
        if farm + CS_ROUNDING < target * CS_LOW and self._ready(key):
            yield Tip(f"Your farm is around {farm:.0f}, and about {round(target, -1):.0f} "
                      "is a good pace now.", 3, key, 20.0)
        elif farm >= target * CS_GOOD and self._ready("farm:good"):
            yield Tip(f"Your farm is around {farm:.0f}. That is a strong pace.", 3, "farm:good", 20.0)

    def _vision(self):
        minute, score = self._check(VISION_CHECKS), _num(self.scores.get("wardScore"))
        if minute is not None and score is not None and self.role in VISION_PER_MINUTE \
                and self._ready(f"vision:{minute}") \
                and score < 0.6 * VISION_PER_MINUTE[self.role] * self._now / 60:
            yield Tip(f"Your vision score is {score:.0f}. Placing wards more often would help.",
                      3, f"vision:{minute}", 20.0)
        if self.items is None:
            return
        if any(i.get("itemID") == CONTROL_WARD for i in self.items):
            self._control_seen, self._had_control = self._now, True
            return
        # Supports keep control wards in the role quest slot. Whether the API lists that slot is
        # unconfirmed, so for them stay quiet unless one has shown up this game.
        if self.role == "UTILITY" and not self._had_control:
            return
        if self._now - self._control_seen >= NO_CONTROL_WARD and not self._full_build() \
                and self._ready("control", 600):
            yield Tip("You have not carried a control ward for a while. Consider one next time you shop.",
                      3, "control", 15.0)
