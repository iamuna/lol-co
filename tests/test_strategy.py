import unittest

from coach import gamedata
from coach.tips import TipEngine

ME = "Blue0"


def snap(t, champs=None, events=(), dead=False, gold=300, items=(), scores=None, hp=900, level=8, mode="SWIFTPLAY"):
    champs = champs or ["Warwick", "Teemo", "Yasuo", "Yone", "Zyra", "Mordekaiser", "Lee Sin", "Zoe", "Nilah", "Lux"]
    players = []
    for i, champ in enumerate(champs):
        side = "Blue" if i < 5 else "Red"
        name = f"{side}{i % 5}"
        kills, deaths = (scores or {}).get(name, (0, 0))
        players.append({"championName": champ, "riotId": f"{name}#T", "summonerName": f"{name}#T",
                        "riotIdGameName": name, "level": level, "isDead": dead and name == ME, "respawnTimer": 20.0,
                        "position": ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"][i % 5],
                        "items": [{"displayName": n, "itemID": 1, "slot": k} for k, n in enumerate(items)]
                        if name == ME else [], "team": "ORDER" if i < 5 else "CHAOS",
                        "scores": {"kills": kills, "deaths": deaths, "assists": 0, "creepScore": 50, "wardScore": 5}})
    listed = [{"EventID": 0, "EventName": "GameStart", "EventTime": 0.0}] + [
        {"EventID": n + 1, "EventName": "ChampionKill", "EventTime": float(a), "KillerName": k, "VictimName": v,
         "Assisters": []} for n, (a, k, v) in enumerate(events) if a <= t]
    return {"activePlayer": {"riotId": f"{ME}#T", "currentGold": gold, "level": level,
                             "championStats": {"currentHealth": 0 if dead else hp, "maxHealth": 1000}},
            "allPlayers": players, "events": {"Events": listed},
            "gameData": {"gameMode": mode, "gameTime": float(t), "mapNumber": 11}}


OPENING = ("intro", "lane", "versus", "strategy", "fights", "plan")


def run(times, engine=None, opening=False, **kw):
    engine = engine or TipEngine()
    if not opening:         # leave out the scripted opening to test one situation at a time
        engine._said.update(dict.fromkeys(OPENING, 0.0))
    return [tip for t in times for tip in engine.update(snap(t, **kw))]


def said(tips):
    return " | ".join(t.text for t in tips)


class StrategyTests(unittest.TestCase):
    def test_plan_names_the_enemy_damage(self):
        self.assertIn("Three of their champions deal mostly magic damage", said(run(range(15, 160), opening=True)))

    def test_kill_suggests_a_follow_up(self):
        self.assertIn("recall locks in the lead", said(run(range(180, 200), events=[(190, ME, "Red0")], gold=1000)))
        self.assertIn("Turn it into something", said(run(range(180, 200), events=[(190, ME, "Red0")])))

    def test_repeat_killer(self):
        events = [(250, "Red0", ME), (400, "Red0", ME)]
        text = said(run(range(395, 405), events=events, gold=1300))
        self.assertIn("Mordekaiser has killed you twice", text)
        self.assertIn("Stay near minions", text)
        self.assertIn("1300 gold to spend", text)

    def test_resist_advice_until_an_item_is_bought(self):
        events = [(a, "Red0", ME) for a in (250, 400, 600)]
        kw = dict(events=events, dead=True)
        self.assertIn("magic resist item", said(run(range(620, 640), items=["Mercury's Treads"], **kw)))
        self.assertNotIn("magic resist", said(run(range(620, 640), items=["Maw of Malmortius"], **kw)))

    def test_threat_and_strong_ally(self):
        text = said(run(range(600, 720), scores={"Red2": (8, 1), "Blue3": (7, 1)}))
        self.assertIn("Zoe is their biggest threat with 8 kills", text)
        self.assertIn("Yone is your strongest ally with 7 kills", text)

    def test_item_spike_only_when_newly_finished(self):
        engine = TipEngine()
        run(range(500, 505), engine)
        self.assertIn("is done", said(run(range(505, 510), engine, items=["Blade of The Ruined King"])))
        self.assertNotIn("is done", said(run(range(700, 710), items=["Blade of The Ruined King"])))

    def test_low_health(self):
        self.assertIn("still low", said(run(range(500, 520), hp=150)))
        self.assertNotIn("still low", said(run(range(500, 505), hp=150)))

    def test_state_of_the_game(self):
        self.assertIn("ahead", said(run(range(800, 830), scores={"Blue1": (4, 0), "Blue2": (4, 0)})))
        self.assertIn("behind", said(run(range(800, 830), scores={"Red1": (4, 0), "Red3": (4, 0)})))

    def test_enemy_levels_and_items_are_never_used(self):
        base, changed = snap(900), snap(900)
        for p in changed["allPlayers"][5:]:
            p["level"], p["items"] = 18, [{"displayName": "Rabadon's Deathcap", "itemID": 3089, "slot": 0}]
        self.assertEqual([t.text for t in TipEngine().update(base)], [t.text for t in TipEngine().update(changed)])

    def test_game_data(self):
        self.assertGreater(len(gamedata._CHAMPIONS), 160)
        self.assertEqual([gamedata.damage(c) for c in ("Mordekaiser", "Gwen", "Zed", "Nobody")],
                         ["magic", "magic", "physical", None])
        missing = [n for n in list(gamedata._DAMAGE) + list(gamedata.HEALERS) if n not in gamedata._CHAMPIONS]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
