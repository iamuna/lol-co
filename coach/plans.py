"""Champion plans, starting buys, next buys and team strategy, from data/champions.txt and item data."""
import logging
from pathlib import Path

from . import gamedata

START_ITEMS = {"B": "Doran's Blade", "R": "Doran's Ring", "S": "Doran's Shield", "W": "World Atlas"}
START_GOLD, SWIFT_START_GOLD = 500, 1400        # Swiftplay figure seen in a recorded game
FIELDS = ("name", "styles", "start", "items", "plan", "fight", "versus")


def _load():
    path = Path(__file__).resolve().parent.parent / "data" / "champions.txt"
    try:
        lines = path.read_text("utf-8").splitlines()
    except OSError:
        logging.getLogger("coach").warning("data/champions.txt is missing, so there are no champion plans")
        return {}
    out = {}
    for line in lines:
        parts = line.split("|")
        if line.startswith("#") or len(parts) != len(FIELDS):
            continue
        entry = dict(zip(FIELDS, parts))
        entry["items"] = [i.strip() for i in entry["items"].split(", ")]
        out[entry["name"]] = entry
    return out


PLANS = _load()


def get(champion):
    return PLANS.get(champion)


def lower_first(text):
    return text[:1].lower() + text[1:]


# ==================================================================== buying
def _parts(name):
    """Every component under an item, nested ones included."""
    found = gamedata.item(name)
    out = []
    for part in (found or {}).get("from", []):
        out += [part, *_parts(part)]
    return out


def _missing_cost(name, owned):
    """(gold still needed, components still to buy) given what is in the inventory."""
    left = [o.lower() for o in owned]

    def visit(item_name):
        if item_name.lower() in left:
            left.remove(item_name.lower())
            return 0, []
        found = gamedata.item(item_name)
        if not found:
            return 0, []
        parts = found.get("from", [])
        whole = sum((gamedata.item(p) or {"gold": 0})["gold"] for p in parts)
        cost, todo = found["gold"] - whole, [item_name]
        for part in parts:
            more, names = visit(part)
            cost, todo = cost + more, todo + names
        return cost, todo
    return visit(name)


def next_buy(champion, owned, gold):
    """A short phrase for the next purchase toward the usual first two items, or ''."""
    entry = get(champion)
    if not entry or gold is None:
        return ""
    have = {o.lower() for o in owned}
    target = next((i for i in entry["items"] if i.lower() not in have), None)
    if not target or not gamedata.item(target):
        return ""
    cost, todo = _missing_cost(target, owned)
    if cost <= gold:
        return f"That is enough to finish {target}."
    options = [(c, n) for n in todo[1:] for c in [_missing_cost(n, owned)[0]] if 300 <= c <= gold]
    if not options:
        return ""
    return f"{max(options)[1]} is a good step toward {target}."


def start_buy(champion, role, swift):
    entry = get(champion)
    first = {"JUNGLE": "a jungle pet", "UTILITY": "World Atlas"}.get(role)
    if not swift:
        first = first or START_ITEMS.get((entry or {}).get("start"))
        return f"Start with {first} and a potion." if first else ""
    if not entry:
        return f"Start with {first}." if first else ""
    target = entry["items"][0]
    budget = SWIFT_START_GOLD - (450 if first else 0)
    parts = [(gamedata.item(p)["gold"], p) for p in set(_parts(target))
             if gamedata.item(p) and gamedata.item(p)["gold"] <= budget]
    if not parts:
        return f"Start with {first}." if first else ""
    part = max(parts)[1]
    return f"Start with {f'{first} and ' if first else ''}{part}, building toward {target}."


def lane_plan(champion, rival):
    """The champion's early plan, squared with the matchup when the two pull in different directions."""
    mine, theirs = get(champion), get(rival)
    if not mine:
        return ""
    text = mine["plan"]
    if theirs and "long trades" in text and ("short trades" in theirs["versus"] or "avoid long" in theirs["versus"]):
        text += f" Against {rival}, keep trades shorter than usual."
    return text


# ==================================================================== strategy
def _styles(champions, letter):
    return [c for c in champions if letter in (get(c) or {"styles": ""})["styles"]]


def _names(found):
    return found[0] if len(found) == 1 else f"{found[0]} and {found[1]}"


def team_strategy(me, ours, theirs):
    """One or two sentences on how this team beats that team, from what the champions are good at."""
    if sum(c in PLANS for c in ours) < 4 or sum(c in PLANS for c in theirs) < 4:
        return ""
    late = lambda team: len(_styles(team, "C")) - len(_styles(team, "D"))
    gap = late(ours) - late(theirs)
    if gap >= 2:
        tempo = "Your team gets stronger later than theirs, so avoid even fights early and trade objectives."
    elif gap <= -2:
        tempo = "Your team is stronger early, so take fights, turrets and dragons before they scale."
    else:
        tempo = "Both teams peak at similar times, so objectives decide this one."
    engage, poke, picks, late_carries = (_styles(ours, s) for s in "EPKC")
    others = [c for c in engage if c != me]
    if len(engage) >= 2 and "E" in (get(me) or {"styles": ""})["styles"] and others:
        how = f"You and {others[0]} can start fights, so go in together."
    elif others:
        how = f"Let {_names(others)} start fights, then follow."
    elif "E" in (get(me) or {"styles": ""})["styles"]:
        how = "You are the one who can start fights, so your team waits for your move."
    elif len(poke) >= 3:
        how = "You outrange them, so poke before objectives instead of diving in."
    elif len(picks) >= 2:
        how = "You lack engage, so use vision to catch one target before each objective."
    elif late_carries:
        how = f"You lack engage, so protect {next((c for c in late_carries if c != me), 'yourself')} and hit whoever walks in."
    else:
        how = "You lack engage, so let them come to you and answer."
    danger = _styles(theirs, "E")
    if len(danger) >= 3:
        how += f" Watch for {_names(danger)} going in."
    return f"{tempo} {how}"
