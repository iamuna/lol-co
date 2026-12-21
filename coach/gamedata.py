"""Champion and item facts from Riot's Data Dragon (data/lol.json, see tools/update_data.py)."""
import json
import logging
from pathlib import Path

try:
    _DATA = json.loads((Path(__file__).resolve().parent.parent / "data" / "lol.json").read_text("utf-8"))
except (OSError, ValueError):
    logging.getLogger("coach").warning("data/lol.json is missing, so there is no build advice")
    _DATA = {"version": "", "champions": {}, "items": []}

VERSION = _DATA["version"]
_CHAMPIONS = _DATA["champions"]
_BY_NAME = {i["name"].lower(): i for i in _DATA["items"]}

# Data Dragon's attack and magic ratings are rough. These correct the ones that mislead, from general
# game knowledge. "mixed" also covers champions whose damage depends on the build.
_DAMAGE = {name: kind for kind, names in {
    "physical": ("Akshan", "Bel'Veth", "Ezreal", "Gnar", "K'Sante", "Nasus", "Qiyana", "Senna"),
    "magic": ("Alistar", "Bard", "Blitzcrank", "Braum", "Diana", "Elise", "Fizz", "Gwen", "Hwei", "Kennen",
              "Leona", "Ornn", "Rammus", "Rell", "Sejuani", "Seraphine", "Taric", "Thresh", "Twisted Fate", "Vex"),
    "mixed": ("Corki", "Dr. Mundo", "Jax", "Kai'Sa", "Kayle", "Kog'Maw", "Shaco", "Shen", "Shyvana", "Skarner",
              "Smolder", "Udyr", "Varus", "Volibear"),
}.items() for name in names}
# Champions whose healing is large enough that anti-heal items are a normal answer.
HEALERS = {"Aatrox", "Briar", "Dr. Mundo", "Fiddlesticks", "Illaoi", "Olaf", "Soraka", "Swain", "Sylas",
           "Vladimir", "Warwick", "Yuumi"}


def damage(champion):
    """'physical', 'magic', 'mixed', or None for an unknown champion."""
    if champion in _DAMAGE:
        return _DAMAGE[champion]
    info = _CHAMPIONS.get(champion)
    if not info or info["attack"] == info["magic"] == 0:
        return None
    gap = info["magic"] - info["attack"]
    return "magic" if gap >= 2 else "physical" if gap <= -2 else "mixed"


def tags(champion):
    return _CHAMPIONS.get(champion, {}).get("tags", [])


def is_frontline(champion):
    return bool({"Fighter", "Tank"} & set(tags(champion)))


def item(name):
    return _BY_NAME.get(str(name or "").lower())


def is_big_item(name):
    found = item(name)
    return bool(found and found["final"] and found["gold"] >= 2200)


def resists(names, kind):
    """Items beyond boots that defend against a damage type."""
    tag = {"magic": "SpellBlock", "physical": "Armor"}[kind]
    found = [item(n) for n in names]
    return [i["name"] for i in found if i and tag in i["tags"] and "Boots" not in i["tags"]]


def has_antiheal(names):
    return any(i and i["antiheal"] for i in map(item, names))
