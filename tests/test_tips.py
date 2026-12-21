import random
import unittest

from coach.tips import ITEM_COST, TipEngine

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")


def snap(t, events=(), mode="CLASSIC", number=11, gold=0, role="MIDDLE", **mine):
    """An even game where nothing deserves a tip; the player is Blue<role>."""
    players = []
    for side, team in (("Blue", "ORDER"), ("Red", "CHAOS")):
        for r in ROLES:
            players.append({"riotId": f"{side}{r}#EUW", "summonerName": f"{side}{r}", "team": team,
                            "championName": side + r, "position": r, "level": 1 + int(t // 100),
                            "isDead": False, "respawnTimer": 0.0,
                            "items": [{"itemID": 2055, "count": 1, "slot": 0, "consumable": True}],
                            "scores": {"creepScore": t / 60 * 6, "wardScore": t / 60 * 1.5, "deaths": 0}})
    me = next(p for p in players if p["riotId"] == f"Blue{role}#EUW")
    me["scores"].update(mine.pop("scores", {}))
    me.update(mine)
    raw = [(0.0, "GameStart", {}), (30.0, "MinionsSpawning", {}), *events]
    return {"activePlayer": {"riotId": me["riotId"], "currentGold": gold}, "allPlayers": players,
            "events": {"Events": [{"EventID": i, "EventName": n, "EventTime": float(a), **x}
                                  for i, (a, n, x) in enumerate(raw) if a <= t]},
            "gameData": {"gameMode": mode, "gameTime": float(t), "mapNumber": number}}


def play(start, stop, make=snap, engine=None, **kw):
    engine = engine or TipEngine(opponent_gaps=True)
    return [(t, tip) for t in range(start, stop) for tip in engine.update(make(t, **kw))]


def texts(tips):
    return " | ".join(tip.text for _, tip in tips)


def spawns(tips):
    return [(t, tip.text.split(" spawn")[0]) for t, tip in tips if " spawn" in tip.text]


def dragon(at, killer="BlueJUNGLE", kind="Fire", **extra):
    return (at, "DragonKill", {"KillerName": killer, "DragonType": kind, **extra})


def kill(at, victim="BlueMIDDLE"):
    return (at, "ChampionKill", {"VictimName": victim, "KillerName": "RedTOP"})


class Objectives(unittest.TestCase):
    def test_first_spawns(self):
        self.assertEqual(spawns(play(0, 1300)), [(238, "The first dragon"), (418, "Void grubs"),
                                                 (838, "Rift Herald"), (1138, "Baron")])

    def test_respawns(self):
        self.assertIn((638, "The next dragon"), spawns(play(300, 700, events=[dragon(400)])))
        baron = play(1250, 1700, events=[(1300, "BaronKill", {"KillerName": "RedTOP"})])
        self.assertIn("They have Baron", texts(baron))
        self.assertEqual(spawns(baron), [(1598, "Baron")])

    def test_late_reminder_states_real_time_left(self):
        self.assertIn("about 40 seconds", texts(play(262, 266)))
        self.assertEqual(play(280, 290), [])

    def test_soul_and_elder(self):
        got = play(290, 1700, events=[dragon(300), dragon(610), dragon(920), dragon(1230)])
        self.assertEqual([t for t, x in got if "Your team is on soul point" in x.text], [920])
        self.assertEqual([(t, x.priority) for t, x in got if "has the dragon soul" in x.text], [(1230, 1)])
        self.assertEqual(spawns(got)[-1], (1528, "Elder Dragon"))

    def test_unknown_killer(self):
        kills = [dragon(300), dragon(610), dragon(920), dragon(1230, "Minion_T100L1S1")]
        got = texts(play(1225, 1700, events=kills)).lower()
        self.assertNotIn("soul", got)
        self.assertNotIn("dragon", got)         # soul or not is unknown, so the timer is too
        helped = [dragon(300), dragon(610), dragon(920, "Minion", Assisters=["RedTOP", "x"])]
        self.assertNotIn("soul", texts(play(900, 1000, events=helped)))
        self.assertIn("Baron taken.", texts(play(1290, 1320, events=[(1300, "BaronKill", {"KillerName": "?"})])))

    def test_elder_and_inhibitor(self):
        self.assertIn("They have the Elder buff",
                      texts(play(2000, 2100, events=[dragon(2010, "RedTOP", "Elder")])))
        for name, expected in (("Barracks_T1_L1", "Your inhibitor"), ("Barracks_TChaos_C1", "Enemy inhibitor"),
                               ("odd", "An inhibitor")):
            events = [(2010, "InhibKilled", {"InhibKilled": name, "KillerName": "Minion_T200L1S1"})]
            self.assertIn(expected, texts(play(2000, 2060, events=events)))

    def test_joining_midway_does_not_replay(self):
        events = [dragon(900), (1296, "BaronKill", {"KillerName": "RedTOP"})]
        self.assertEqual(play(1300, 1310, events=events), [])

    def test_partial_history_gives_no_soul_or_dragon_timer(self):
        def make(t):
            s = snap(t, events=[dragon(1300)])
            s["events"]["Events"] = [e for e in s["events"]["Events"] if e["EventTime"] > 1000]
            return s
        self.assertNotIn("dragon", texts(play(1290, 1600, make)).lower())


class Modes(unittest.TestCase):
    def test_swiftplay(self):
        for mode in ("SWIFTPLAY", "CLASSIC"):
            def make(t):
                s = snap(t, mode=mode)
                for p in s["allPlayers"]:
                    p["level"] += 2
                return s
            got = [g for g in play(0, 1300, make) if g[1].key.startswith(("spawn", "farm", "vision", "control"))]
            self.assertEqual(spawns(got), [(658, "Baron"), (838, "Elder Dragon")])
            self.assertEqual(len(got), 2)

    def test_other_rulesets_get_no_timers(self):
        def late(t):
            return {**snap(t), "events": {"Events": [
                {"EventID": 1, "EventName": "MinionsSpawning", "EventTime": 90.0}]}}
        self.assertEqual(play(91, 1300, late), [])
        self.assertEqual(play(200, 1300, events=[dragon(200)]), [])
        self.assertEqual(play(0, 1300, mode="URF"), [])

    def test_silent_modes(self):
        for mode, number in (("TFT", 22), ("CLASSIC", 22), ("TUTORIAL", 11), ("STRAWBERRY", 33), ("", 11)):
            self.assertEqual(play(200, 400, mode=mode, number=number, gold=4000, isDead=True,
                                  respawnTimer=30.0), [])

    def test_aram_and_arena(self):
        low = {"creepScore": 0, "wardScore": 0}
        self.assertEqual(play(0, 1300, mode="ARAM", number=12, gold=3000, scores=low, items=[]), [])
        got = texts(play(500, 520, mode="ARAM", number=12, gold=1450, isDead=True, respawnTimer=20.0))
        self.assertEqual(got, "You have about 1400 gold. You can shop while you wait.")
        got = play(500, 700, mode="CHERRY", number=30, gold=3400, isDead=True, respawnTimer=20.0)
        self.assertEqual(len(got), 1)
        self.assertIn("next shop", texts(got))


class Player(unittest.TestCase):
    def test_farm(self):
        low = play(595, 700, scores={"creepScore": 30})
        self.assertIn("Your farm is around 30, and about 60 is a good pace now.", texts(low))
        self.assertIn("strong pace", texts(play(595, 700, scores={"creepScore": 80})))
        self.assertNotIn("farm", texts(play(595, 610, scores={"creepScore": 45})))     # may really be 54
        self.assertNotIn("farm", texts(play(595, 700, role="UTILITY", scores={"creepScore": 5})))
        self.assertNotIn("farm", texts(play(595, 700, position="", scores={"creepScore": 5})))

    def test_recall_gold(self):
        self.assertIn("after this wave", texts(play(500, 540, gold=1400)))
        self.assertNotIn("recall", texts(play(500, 515, gold=1400)))
        self.assertNotIn("recall", texts(play(500, 540, gold=1000)))
        self.assertIn("when it is safe", texts(play(500, 540, gold=1000, role="UTILITY")))
        self.assertNotIn("recall", texts(play(1300, 1330, gold=1400)))
        built = [{"itemID": 3089, "slot": i, "count": 1} for i in range(6)]
        self.assertNotIn("recall", texts(play(500, 540, gold=5000, items=built)))
        engine = TipEngine()
        self.assertEqual(texts(play(500, 600, gold=1400, engine=engine)).count("recall"), 1)
        play(600, 610, gold=100, engine=engine)
        self.assertIn("recall", texts(play(610, 700, gold=1400, engine=engine)))

    def test_deaths(self):
        got = play(791, 830, events=[kill(600), kill(700), kill(790)], gold=900, isDead=True,
                   respawnTimer=30.0, scores={"deaths": 3})
        self.assertEqual(len(got), 2)
        self.assertIn("Three deaths in five minutes", got[0][1].text)
        self.assertIn("about 900 gold", got[1][1].text)

    def test_gaps(self):
        def make(t, level=0, items=None):
            s = snap(t)
            rival = s["allPlayers"][7]
            rival["level"] += level
            rival["items"] = items or rival["items"]
            return s
        self.assertIn("enemy mid laner is two levels ahead", texts(play(500, 510, make, level=2)))
        self.assertEqual(play(500, 510, make, level=1), [])
        big = [{"itemID": 3089, "count": 1, "slot": 0, "price": 1}]
        self.assertEqual(ITEM_COST[3089], 3500)
        self.assertIn("about 3500 gold ahead in items", texts(play(500, 510, make, items=big)))
        self.assertEqual(play(500, 510, make, items=big + [{"itemID": 999999, "count": 1}]), [])

    def test_vision(self):
        self.assertIn("vision score is 2", texts(play(725, 760, scores={"wardScore": 2.0})))
        bare = dict(items=[{"itemID": 1056, "slot": 0, "count": 1}])
        self.assertIn("control ward", texts(play(960, 1500, **bare)))
        self.assertNotIn("control ward", texts(play(960, 1500, role="UTILITY", **bare)))
        self.assertNotIn("control ward", texts(play(960, 1500)))

    def test_numbers(self):
        def make(t, dead=()):
            s = snap(t)
            for i in dead:
                s["allPlayers"][i].update(isDead=True, respawnTimer=25.0)
            return s
        self.assertIn("Two enemies are down", texts(play(1000, 1010, make, dead=(5, 6))))
        self.assertIn("whole enemy team", texts(play(1000, 1010, make, dead=range(5, 10))))
        self.assertIn("Two allies are down", texts(play(1000, 1010, make, dead=(0, 1))))
        self.assertEqual(play(1000, 1010, make, dead=(0, 1, 5, 6)), [])
        self.assertEqual(play(1000, 1010, make, dead=(2, 5, 6, 7)), [])      # player is dead too


def rough_game(t):
    """A bad game with plenty to say."""
    deaths = [a for a in (350, 500, 620, 1000, 1290) if a <= t]
    s = snap(t, gold=t * 7 % 2600, items=[], level=1 + t // 140,
             isDead=bool(deaths) and t - deaths[-1] < 25, respawnTimer=25.0,
             scores={"creepScore": t // 20, "wardScore": 1.0, "deaths": len(deaths)},
             events=[*map(kill, deaths), dragon(420, "RedTOP"), dragon(760, "RedTOP"), dragon(1100, "RedTOP"),
                     (1310, "BaronKill", {"KillerName": "RedTOP"}), dragon(1420, "RedTOP"),
                     (1430, "InhibKilled", {"InhibKilled": "Barracks_T1_C1"}), dragon(1800, "RedTOP", "Elder")])
    for i in (6, 7):
        s["allPlayers"][i].update(isDead=1200 <= t < 1230, respawnTimer=30.0)
    return s


class Limits(unittest.TestCase):
    def test_pace_and_wording(self):
        got = play(0, 1900, rough_game)
        self.assertGreater(len(got), 15)
        for i, (t, tip) in enumerate(got):
            self.assertLessEqual(len(tip.text.split()), 16, tip.text)
            self.assertRegex(tip.text, r"^[A-Za-z0-9 .,]+$")
            self.assertGreater(tip.expires_in, 0)
            if tip.priority > 1:
                if i:
                    self.assertGreaterEqual(t - got[i - 1][0], 20)
                self.assertLessEqual(sum(t - 60 < u <= t and x.priority > 1 for u, x in got), 2)

    def test_silent_after_game_end(self):
        self.assertEqual(play(1000, 1060, gold=3000, events=[(1000, "GameEnd", {"Result": "Win"})]), [])

    def test_new_game_resets(self):
        engine = TipEngine()
        self.assertEqual(len(spawns(play(230, 300, engine=engine))), 1)
        self.assertEqual(len(spawns(play(0, 300, engine=engine))), 1)

    def test_damaged_data_never_crashes(self):
        rng = random.Random(1)
        junk = (None, "", "x", -1, [], {}, [None], float("nan"), True)

        def damage(node):
            for key in (list(node) if isinstance(node, dict) else range(len(node))):
                if rng.random() < 0.02:
                    node[key] = rng.choice(junk)
                elif isinstance(node[key], (dict, list)):
                    damage(node[key])
        engine, t = TipEngine(), 0
        for _ in range(6000):
            t = (t + rng.randrange(9)) % 1900
            s = rough_game(t)
            damage(s)
            engine.update(s)
        for s in (None, {}, [], {"gameData": {}}):
            self.assertEqual(TipEngine().update(s), [])


if __name__ == "__main__":
    unittest.main()
