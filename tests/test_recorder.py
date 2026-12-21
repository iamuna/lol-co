import copy
import json
import tempfile
import unittest
from pathlib import Path

from coach.recorder import Recorder, load_game

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
BLUE = ("Garen", "Vi", "Ahri", "Jinx", "Lulu")
RED = ("Darius", "Zac", "Zed", "Ashe", "Nami")


def snapshot(t, me="Ahri", mode="CLASSIC", number=11, events=(), positions=True, **stats):
    """stats: cs, k, d, a, level, gold, ward, dead, opp_cs, opp_level, items."""
    players = []
    for team, champions in (("ORDER", BLUE), ("CHAOS", RED)):
        for role, champion in zip(ROLES, champions):
            mine = champion == me
            facing = team == "CHAOS" and role == ROLES[BLUE.index(me)]
            name = f"Secret{champion}"
            players.append({
                "championName": champion, "team": team, "position": role if positions else "",
                "riotId": f"{name}#EUW", "summonerName": f"{name}#EUW", "isDead": mine and stats.get("dead", False),
                "level": stats.get("level", 9) if mine else stats.get("opp_level", 9) if facing else 8,
                "items": stats.get("items", [{"displayName": "Doran's Ring", "slot": 0},
                                             {"displayName": "Stealth Ward", "slot": 6}]) if mine else [],
                "scores": {"creepScore": stats.get("cs", 0) if mine else stats.get("opp_cs", 0) if facing else 0,
                           "kills": stats.get("k", 0) if mine else 2, "deaths": stats.get("d", 0) if mine else 1,
                           "assists": stats.get("a", 0) if mine else 0, "wardScore": stats.get("ward", 5.0)}})
    return {"activePlayer": {"riotId": f"Secret{me}#EUW", "currentGold": stats.get("gold", 500.7),
                             "fullRunes": {"keystone": {"displayName": "Electrocute"},
                                           "generalRunes": [{"displayName": "Electrocute"}]}},
            "allPlayers": players, "events": {"Events": copy.deepcopy(list(events))},
            "gameData": {"gameMode": mode, "mapNumber": number, "gameTime": t}}


def kill(number, t, victim="Ahri", killer="Zed"):
    return {"EventID": number, "EventName": "ChampionKill", "EventTime": t, "VictimName": f"Secret{victim}",
            "KillerName": f"Secret{killer}", "Assisters": ["SecretZac"]}


START = {"EventID": 0, "EventName": "GameStart", "EventTime": 0.0}


class RecorderTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "games"
        self.now = 1_800_000_000.0

    def recorder(self):
        return Recorder(self.folder, clock=lambda: self.now)

    def play(self, rec, start, end, events=(), step=1, **kw):
        for t in range(start, end + 1, step):
            self.now += step
            rec.update(snapshot(float(t), events=[e for e in events if e["EventTime"] <= t], **kw))

    def files(self):
        return sorted(self.folder.glob("*.json"))

    def test_records_a_game(self):
        rec = self.recorder()
        self.play(rec, 0, 400, [START, kill(1, 100.5)], cs=50, k=3)
        path = rec.finish()
        game = load_game(path)
        self.assertEqual((game["champion"], game["role"], game["opponent"], game["mode"], game["map"]),
                         ("Ahri", "MIDDLE", "Zed", "CLASSIC", 11))
        self.assertEqual(game["runes"]["keystone"], "Electrocute")
        self.assertEqual(game["result"], "unknown")
        self.assertEqual(game["duration"], 400)
        self.assertEqual(len(game["samples"]), 41)
        self.assertEqual(game["samples"][3]["items"], ["Doran's Ring"])
        self.assertEqual((game["last"]["team_kills"], game["last"]["enemy_kills"]), (11, 10))
        self.assertEqual(len(game["events"]), 2)
        self.assertEqual(game["death_gold"], {"100.5": 500})
        self.assertFalse(rec.partial.exists())

    def test_no_player_names_stored(self):
        extra = {"EventID": 2, "EventName": "Strange", "EventTime": 120.0, "Who": "SecretZed",
                 "KillerName": "SomebodyGone"}
        turret = {"EventID": 3, "EventName": "TurretKilled", "EventTime": 130.0,
                  "TurretKilled": "Turret_T1_C_05_A", "KillerName": "Minion_T200L1S01N0001"}
        rec = self.recorder()
        self.play(rec, 0, 310, [START, kill(1, 100.0), extra, turret])
        for text in (rec.partial.read_text("utf-8"), rec.finish().read_text("utf-8")):
            self.assertNotIn("Secret", text)
            self.assertNotIn("SomebodyGone", text)
        event = load_game(self.files()[0])["events"][1]
        self.assertEqual((event["VictimName"], event["KillerName"], event["Assisters"]), ("Ahri", "Zed", ["Zac"]))
        self.assertTrue(event["VictimIsMe"])
        self.assertEqual(event["KillerTeam"], "CHAOS")

    def test_shared_game_name_is_not_guessed(self):
        rec = self.recorder()
        for t in range(0, 320, 10):
            snap = snapshot(float(t), events=[kill(1, 5.0)])
            snap["allPlayers"][9]["riotId"] = snap["allPlayers"][9]["summonerName"] = "SecretAhri#NA"
            rec.update(snap)
        self.assertEqual(load_game(rec.finish())["events"][0]["VictimName"], "unknown")

    def test_short_game_and_nothing(self):
        rec = self.recorder()
        self.assertIsNone(rec.finish())
        self.play(rec, 0, 200)
        self.assertIsNone(rec.finish())
        self.assertEqual(self.files(), [])

    def test_short_disconnect_continues(self):
        rec = self.recorder()
        self.play(rec, 0, 200)
        self.assertIsNone(rec.finish())
        self.now += 40
        self.play(rec, 240, 400)
        game = load_game(rec.finish())
        self.assertEqual((game["samples"][0]["t"], game["duration"]), (0, 400))

    def test_crash_then_same_game(self):
        events = [START, kill(1, 100.0), kill(2, 450.0)]
        self.play(self.recorder(), 0, 400, events)       # never finished
        self.now += 100
        rec = self.recorder()
        self.play(rec, 500, 700, events)
        game = load_game(rec.finish())
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(game["samples"][0]["t"], 0)
        self.assertEqual([e["EventID"] for e in game["events"]], [0, 1, 2])

    def test_crash_then_other_game_saves_both(self):
        self.play(self.recorder(), 0, 400, [START])
        self.now += 60
        rec = self.recorder()
        self.play(rec, 0, 350, me="Jinx")
        rec.finish()
        self.assertEqual({load_game(p)["champion"] for p in self.files()}, {"Ahri", "Jinx"})
        self.assertEqual(len(rec.saved), 2)

    def test_same_champion_later_history_differs(self):
        self.play(self.recorder(), 0, 400, [START, kill(1, 100.0)])
        self.now += 900
        rec = self.recorder()
        self.play(rec, 420, 800, [START, kill(1, 222.0)])
        rec.finish()
        self.assertEqual(len(self.files()), 2)

    def test_long_gap_is_another_game(self):
        self.play(self.recorder(), 0, 400, [START])
        self.now += 86400
        rec = self.recorder()
        self.play(rec, 410, 800, [START])
        rec.finish()
        self.assertEqual(len(self.files()), 2)

    def test_recover(self):
        self.play(self.recorder(), 0, 400)
        rec = self.recorder()
        self.assertGreaterEqual(load_game(rec.recover())["duration"], 370)
        self.assertIsNone(rec.recover())

    def test_reconnect_after_finish_uses_same_file(self):
        rec = self.recorder()
        self.play(rec, 0, 400, [START])
        first = rec.finish()
        self.now += 60
        self.play(rec, 460, 600, [START])
        self.assertEqual(rec.finish(), first)
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(load_game(first)["duration"], 600)

    def test_time_backwards_starts_new_game(self):
        rec = self.recorder()
        self.play(rec, 0, 400, [START, kill(1, 100.0)])
        self.play(rec, 0, 330, [START])
        rec.finish()
        games = [load_game(p) for p in self.files()]
        self.assertEqual(sorted(g["duration"] for g in games), [330, 400])

    def test_client_catching_up_is_not_a_new_game(self):
        events = [START, kill(1, 100.0)]
        rec = self.recorder()
        self.play(rec, 0, 400, events)
        self.play(rec, 300, 500, events)
        rec.finish()
        self.assertEqual(len(self.files()), 1)
        times = [s["t"] for s in load_game(self.files()[0])["samples"]]
        self.assertEqual(times, sorted(set(times)))

    def test_event_ids_restarting_keeps_events(self):
        rec = self.recorder()
        self.play(rec, 0, 400, [START, kill(1, 100.0)])
        self.play(rec, 401, 500, [kill(0, 450.0), kill(1, 480.0)])
        times = [e["EventTime"] for e in load_game(rec.finish())["events"]]
        self.assertEqual(times, [0.0, 100.0, 450.0, 480.0])

    def test_game_end_result_and_lingering_snapshots(self):
        end = {"EventID": 9, "EventName": "GameEnd", "EventTime": 390.0, "Result": "Win"}
        rec = self.recorder()
        self.play(rec, 0, 392, [START, end])
        path = rec.finish()
        self.assertEqual(load_game(path)["result"], "win")
        self.play(rec, 393, 400, [START, end])
        self.assertIsNone(rec.finish())
        again = self.recorder()
        self.play(again, 401, 405, [START, end])
        self.assertIsNone(again.finish())
        self.assertEqual(len(self.files()), 1)

    def test_garbage_never_crashes(self):
        rec = self.recorder()
        for bad in (None, {}, [], {"activePlayer": None, "allPlayers": None}, {"activePlayer": {"error": "x"}},
                    {"activePlayer": {"summonerName": "A"}, "allPlayers": [{"summonerName": "A"}, None]},
                    {"activePlayer": {"summonerName": "A"}, "gameData": {"gameTime": 5.0},
                     "allPlayers": [{"summonerName": "A", "championName": "Ahri", "scores": None, "items": [None]}],
                     "events": {"Events": [None, {}, {"EventID": 1}]}}):
            rec.update(bad)
        self.assertIsNone(rec.finish())

    def test_damaged_partial_is_ignored(self):
        self.folder.mkdir(parents=True)
        (self.folder / "current.partial").write_text('{"schema":1,"samp', "utf-8")
        rec = self.recorder()
        self.play(rec, 0, 310)
        self.assertIsNotNone(rec.finish())
        self.assertEqual(json.loads(self.files()[0].read_text("utf-8"))["schema"], 1)


if __name__ == "__main__":
    unittest.main()
