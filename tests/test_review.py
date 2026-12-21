import json
import re
import tempfile
import unittest
from pathlib import Path

from coach import review
from coach.recorder import Recorder, load_game
from tests.test_recorder import START, kill, snapshot

DRAGON = {"EventID": 50, "EventName": "DragonKill", "EventTime": 1130.0, "KillerName": "SecretZac",
          "DragonType": "Fire", "Stolen": "False", "Assisters": []}
BAD_EVENTS = [START, kill(1, 250.0), kill(2, 390.0), kill(3, 700.0), kill(4, 1090.0), DRAGON]


def echo(prompt, **_):
    """A well-behaved model: returns the notes unchanged."""
    return prompt.split("\n\n", 1)[1]


class ReviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.now = 1_800_000_000.0

    def game(self, minutes=24, events=(START,), cs=7.0, opp=7.0, gold=600, ward=1.0, skip=None, result=None, **kw):
        """Record a synthetic game and return its path."""
        rec = Recorder(self.folder, clock=lambda: self.now)
        events = list(events)
        end = minutes * 60
        if result:
            events.append({"EventID": 99, "EventName": "GameEnd", "EventTime": float(end), "Result": result})
        for t in range(0, end + 1, 5):
            self.now += 5
            if skip and skip[0] < t < skip[1]:
                continue
            deaths = [e["EventTime"] for e in events
                      if e.get("VictimName") == f"Secret{kw.get('me', 'Ahri')}" and e["EventTime"] <= t]
            stats = {"cs": int(cs(t) if callable(cs) else cs * t / 60), "opp_cs": int(opp * t / 60),
                     "gold": gold(t) if callable(gold) else gold, "ward": ward * t / 60, "d": len(deaths),
                     "dead": bool(deaths) and t - deaths[-1] < 20, "k": 4, "a": 5, **kw}
            rec.update(snapshot(float(t), events=[e for e in events if e["EventTime"] <= t], **stats))
        self.now += 3600
        return rec.finish()

    def bad_game(self):
        return self.game(events=BAD_EVENTS, cs=4.0, gold=lambda t: 1800 if 600 < t < 1100 else 500, result="Lose")

    def facts(self, *args, **kw):
        return review.facts(load_game(self.game(*args, **kw)))

    # ------------------------------------------------------------- facts
    def test_facts(self):
        f = review.facts(load_game(self.bad_game()))
        self.assertEqual((f["cs"]["at_10"], f["cs"]["at_15"], f["cs"]["at_20"], f["cs"]["per_min"]), (40, 60, 80, 4.0))
        self.assertEqual(f["versus"]["at_10"]["cs_diff"], -30)
        self.assertEqual(f["versus"]["at_10"]["level_diff"], 0)
        self.assertEqual(f["deaths"]["by_phase"], {"early": 3, "mid": 1, "late": 0})
        self.assertEqual([d["gold"] for d in f["deaths"]["list"]], [500, 500, 1800, 1800])
        self.assertEqual(f["objectives"]["enemy"], {"dragon": 1})
        self.assertEqual(f["deaths_before_objective"][0]["gap"], 40)
        self.assertEqual(f["kill_participation"], 75)
        self.assertEqual(f["vision"]["per_min"], 1.0)
        self.assertEqual(f["gold"]["seconds_over_1500"], 480)
        self.assertEqual(f["gold"]["seconds_over_2500"], 0)
        self.assertEqual(f["result"], "loss")

    def test_missing_ranges_are_none(self):
        f = self.facts(skip=(400, 1000))
        self.assertIsNone(f["cs"]["at_10"])
        self.assertIsNone(f["versus"]["at_15"])
        self.assertIsNone(f["cs_stall"])
        self.assertIsNone(f["gold"]["seconds_over_1500"])
        self.assertEqual(f["cs"]["at_20"], 140)
        self.assertIsNone(self.facts(minutes=12)["cs"]["at_15"])

    def test_untimed_deaths_are_not_placed(self):
        f = self.facts(events=[START, kill(1, 200.0)], d=3)
        self.assertEqual(f["deaths"]["count"], 3)
        self.assertIsNone(f["deaths"]["by_phase"])
        self.assertIsNone(review._check_early_deaths(f))

    def test_cs_stall(self):
        f = self.facts(cs=lambda t: 7 * (t if t < 600 else 600 if t < 840 else t - 240) / 60)
        self.assertEqual((f["cs_stall"]["start"], f["cs_stall"]["seconds"]), (600, 240))
        self.assertIn("did not get a single creep", review._check_cs_stall(f)["text"])

    def test_coarse_cs_is_not_a_stall(self):
        f = self.facts(cs=lambda t: int(7 * t / 60) // 10 * 10)
        self.assertTrue(f["cs"]["coarse"])
        self.assertFalse(review._check_cs_stall(f))

    def test_turret_sides(self):
        turrets = [{"EventID": 10 + i, "EventName": "TurretKilled", "EventTime": 700.0 + i, "TurretKilled": name,
                    "KillerName": "Minion_T200L1S01N0001"} for i, name in
                   enumerate(("Turret_T2_L_03_A", "Turret_TOrder_L1_P3_123", "Turret_T100_x"))]
        f = self.facts(events=[START, *turrets])
        self.assertEqual((f["objectives"]["mine"], f["objectives"]["enemy"]), ({"turret": 1}, {"turret": 2}))

    def test_aram_unknown_role_and_support(self):
        aram = self.facts(mode="ARAM", number=12, positions=False, cs=1, opp=6)
        self.assertFalse(aram["lane_analysis"])
        self.assertIsNone(aram["cs"]["at_10"])
        blank = self.facts(positions=False, cs=1)
        support = self.facts(me="Lulu", cs=0.5, opp=3, ward=1.5)
        self.assertIsNone(support["versus"]["at_10"]["cs_diff"])
        for f in (aram, blank, support):
            for key in ("low_cs", "behind_in_cs", "cs_stall"):
                self.assertIsNone(review._run_checks(f)[key])

    # ------------------------------------------------------------ trends
    def test_trends(self):
        self.bad_game()
        self.bad_game()
        t = review.trends(self.folder)
        self.assertEqual((t["games"], t["enough"], t["patterns"]), (2, False, []))
        self.assertIn("too few", t["note"])
        self.bad_game()
        self.game(me="Jinx")
        (self.folder / "game_broken.json").write_text("{", "utf-8")
        t = review.trends(self.folder)
        self.assertEqual(t["games"], 4)
        early = next(p for p in t["patterns"] if p["key"] == "early_deaths")
        self.assertEqual((early["count"], early["of"]), (3, 4))
        self.assertEqual((t["same_champion"]["champion"], t["same_champion"]["games"]), ("Jinx", 1))
        self.assertEqual(review.trends(self.folder, last=2)["games"], 2)
        self.assertEqual(review.trends(self.folder / "nowhere")["games"], 0)

    # ------------------------------------------------------------- build
    def check_spoken(self, text):
        self.assertLessEqual(len(text.split()), 120)
        self.assertNotRegex(text, r"[*_#`]|\d:\d|\n|None")

    def test_rules_review(self):
        path = self.bad_game()
        out = review.build(path, self.folder, lambda *a, **k: None)
        self.check_spoken(out["spoken"])
        self.assertEqual(out["source"], "rules")
        self.assertEqual(len(out["plan"]["mistakes"]), 2)
        self.assertIn("Next game", out["spoken"])
        self.assertIn("## Practise next game", out["written"])
        self.assertNotIn("games I could judge", out["spoken"])

    def test_recurring_pattern_is_mentioned(self):
        for _ in range(3):
            path = self.bad_game()
        out = review.build(path, self.folder, lambda *a, **k: None)
        self.check_spoken(out["spoken"])
        self.assertIn("three of the last three games", out["spoken"])

    def test_clean_game_and_aram(self):
        for kw in ({}, {"mode": "ARAM", "number": 12, "positions": False}, {"minutes": 6}):
            out = review.build(self.game(**kw), self.folder, lambda *a, **k: None)
            self.check_spoken(out["spoken"])
            self.assertEqual(out["plan"]["mistakes"], [])
            self.assertIn("No clear mistake", out["spoken"])

    def test_outnumbered_death_is_noticed_once(self):
        def kill(t, victim, **extra):
            return {"EventName": "ChampionKill", "EventTime": t, "VictimName": victim, "VictimTeam": "ORDER", **extra}
        events = [kill(353, "Teemo"), kill(353, "Locke"), kill(370, "Malphite", VictimIsMe=True)]
        dragon = [{"time": 378, "kind": "dragon", "by": "enemy"}]
        self.assertEqual(review._outnumbered([{"time": 370}], events, "ORDER", dragon),
                         [{"time": 370, "down": 2, "near": "dragon"}])
        self.assertEqual(review._outnumbered([{"time": 400}], events, "ORDER", dragon), [])

    def test_model_wording_is_used(self):
        def model(prompt, system="", in_game=False, max_tokens=300, timeout=120):
            self.assertFalse(in_game)
            return "<think>hm</think>\n" + echo(prompt).replace("You finished", "Sadly you finished", 1)
        out = review.build(self.bad_game(), self.folder, model)
        self.assertEqual((out["source"], out["fallback_reason"]), ("model", ""))
        self.assertIn("Sadly you finished", out["spoken"])
        self.check_spoken(out["spoken"])

    def test_bad_model_output_falls_back(self):
        path = self.bad_game()
        plain = review.build(path, self.folder, lambda *a, **k: None)["spoken"]

        def broken(*_, **__):
            raise RuntimeError("down")

        def edit(old, new):
            def model(prompt, **_):
                text = re.sub(old, new, echo(prompt), count=1, flags=re.M)
                self.assertNotEqual(text, echo(prompt))
                return text
            return model

        cases = {
            "raises": broken,
            "digits": edit(r"^(FIRST: .*)\.$", r"\1, which cost 17 waves."),
            "words": edit(r"^(FIRST: .*)\.$", r"\1, over eleven fights."),
            "champion": edit(r"^(FIRST: .*)\.$", r"\1 against Yasuo."),
            "item": edit(r"^(NEXT: .*)\.$", r"\1 and buy zhonya's hourglass."),
            "unknown name": edit(r"^(NEXT: .*)\.$", r"\1 with the Frobnicator."),
            "spell": edit(r"^(NEXT: .*)\.$", r"\1 while flash is down."),
            "clock": edit(r"^(FIRST: .*)\.$", r"\1 at 6:30."),
            "markdown": edit(r"^(FIRST: )(\w+)", r"\1**\2**"),
            "missing line": edit(r"^SECOND: .*\n", ""),
            "extra line": lambda p, **_: echo(p) + "\nHope that helps!",
            "too long": edit(r"^(NEXT: .*)\.$", r"\1" + " and so on" * 40 + "."),
            "short": lambda *_, **__: "Good game!",
            "not text": lambda *_, **__: 42,
        }
        for name, model in cases.items():
            with self.subTest(name):
                out = review.build(path, self.folder, model)
                self.assertEqual(out["source"], "rules")
                self.assertTrue(out["fallback_reason"])
                self.assertEqual(out["spoken"], plain)

    def test_number_reading(self):
        self.assertEqual(review._numbers("six minutes thirty"), [(6, "minute"), (30, "")])
        self.assertEqual(review._numbers("twenty-five creeps, 1,500 gold and 5.8"),
                         [(25, "creep"), (1500, "gold"), (5.8, "")])
        self.assertEqual(review._numbers("one thing, five point eight, 2k, fifteen hundred"),
                         [(5.8, ""), (2000, ""), (1500, "")])
        self.assertEqual(review._numbers("one hundred and one"), [(100, "")])
        source = "You died at six minutes thirty and were 5 creeps behind."
        self.assertEqual(review._line_problem("At six minutes thirty seconds you died, 5 creeps behind.", source), "")
        self.assertIn("number", review._line_problem("You died at 5 minutes thirty, six creeps behind.", source))
        self.assertEqual(review._line_problem("You died at six minutes thirty and were 5 creeps ahead.", source),
                         "changed meaning")

    def test_every_finding_reads_cleanly_and_accepts_itself(self):
        path = self.game(events=BAD_EVENTS + [kill(5, 1200.0), kill(6, 1250.0), kill(7, 1300.0)], cs=3, gold=2600,
                         ward=0.1, k=0, a=1, level=7, opp_level=10)
        found = {k: v for k, v in review._run_checks(review.facts(load_game(path))).items() if v}
        self.assertGreaterEqual(len(found), 8, found.keys())
        for finding in found.values():
            self.check_spoken(finding["text"])
            self.assertEqual(review._line_problem(finding["text"], finding["text"]), "")
            practice = f"Next game, {finding['practice']}."
            self.assertEqual(review._line_problem(practice, practice), "")

    def test_spoken_time(self):
        for seconds, words in ((390, "six minutes thirty"), (600, "ten minutes"), (64, "one minute"),
                               (42, "forty seconds"), (1510, "twenty five minutes ten")):
            self.assertEqual(review._say_time(seconds), words)

    def test_unreadable_game(self):
        path = self.folder / "game_x.json"
        path.write_text(json.dumps({"schema": 1}), "utf-8")
        self.assertEqual(review.build(path, self.folder, echo)["source"], "none")


if __name__ == "__main__":
    unittest.main()
