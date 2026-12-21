import unittest

from coach import gamedata, plans
from tests.test_strategy import run, said


class PlanTests(unittest.TestCase):
    def test_every_champion_is_complete(self):
        self.assertEqual(set(plans.PLANS), set(gamedata._CHAMPIONS))
        for name, p in plans.PLANS.items():
            with self.subTest(name):
                self.assertTrue(p["styles"] and set(p["styles"]) <= set("EKPSCDF"))
                self.assertIn(p["start"], plans.START_ITEMS)
                self.assertEqual(len(p["items"]), 2)
                for item in p["items"]:
                    self.assertTrue(gamedata.is_big_item(item) or gamedata.item(item)["gold"] >= 2000, item)
                for key in ("plan", "fight", "versus"):
                    self.assertTrue(p[key].endswith(".") and 4 <= len(p[key].split()) <= 24, p[key])
                self.assertTrue(plans.start_buy(name, "TOP", False) and plans.start_buy(name, "TOP", True))

    def test_opening_names_both_champions_and_a_buy(self):
        tips = run(range(1, 130), opening=True)
        self.assertIn("You are Warwick top, against Mordekaiser. Start with", tips[0].text)
        self.assertIn("building toward Blade of The Ruined King", tips[0].text)
        for part in ("Your plan.", "Against Mordekaiser.", "Team strategy."):
            self.assertIn(part, said(tips))

    def test_no_starting_buy_once_shopped(self):
        self.assertNotIn("Start with", said(run(range(30, 60), opening=True, items=["Long Sword"])))

    def test_lane_plan_never_contradicts_the_matchup(self):
        self.assertIn("shorter than usual", plans.lane_plan("Rumble", "Mordekaiser"))
        self.assertNotIn("shorter than usual", plans.lane_plan("Rumble", "Lux"))

    def test_roles(self):
        self.assertIn("jungle pet", plans.start_buy("Lee Sin", "JUNGLE", False))
        self.assertIn("World Atlas", plans.start_buy("Lux", "UTILITY", False))
        self.assertIn("Doran's Ring", plans.start_buy("Lux", "MIDDLE", False))

    def test_junglers_get_a_jungle_plan(self):
        for name in plans.PLANS:
            self.assertTrue(plans._JUNGLE_TALK.search(plans.role_plan(name, "JUNGLE", "")) or "gank" in
                            plans.role_plan(name, "JUNGLE", ""), name)
            self.assertNotRegex(plans.role_plan(name, "TOP", ""), r"(?i)\b(gank|camps?|clear)\b")
        self.assertEqual(set(plans.IMMOBILE) - set(plans.PLANS), set())

    def test_gank_idea(self):
        self.assertIn("Lux has no dash, so bot", plans.gank_idea({"UTILITY": "Swain"}, {"UTILITY": "Lux", "TOP": "Renekton"}))
        self.assertEqual(plans.gank_idea({}, {"TOP": "Renekton"}), "")

    def test_tank_items_follow_enemy_damage(self):
        magic = ["Lux", "Sylas", "Nunu & Willump", "Renekton", "Tristana"]
        self.assertEqual(plans.core_items("Malphite", magic)[0], "Hollow Radiance")
        self.assertEqual(plans.core_items("Malphite", ["Zed", "Jinx", "Darius"])[0], "Sunfire Aegis")

    def test_next_buy_respects_what_was_built(self):
        self.assertNotIn("Sunfire", plans.next_buy("Malphite", ["Hollow Radiance"], 1300))
        self.assertEqual(plans.next_buy("Malphite", ["Hollow Radiance", "Blasting Wand"], 1300), "")

    def test_next_buy(self):
        blade = "Blade of The Ruined King"
        full = gamedata.item(blade)["gold"]
        self.assertEqual(plans.next_buy("Warwick", [], full), f"That is enough to finish {blade}.")
        left = full - gamedata.item("Vampiric Scepter")["gold"]
        self.assertIn("finish", plans.next_buy("Warwick", ["Vampiric Scepter"], left))
        self.assertNotIn("finish", plans.next_buy("Warwick", ["Vampiric Scepter"], left - 1))
        self.assertIn("Titanic Hydra", plans.next_buy("Warwick", [blade], 1300))
        self.assertEqual(plans.next_buy("Nobody", [], 5000), "")
        self.assertEqual(plans.next_buy("Warwick", [], 50), "")


if __name__ == "__main__":
    unittest.main()
