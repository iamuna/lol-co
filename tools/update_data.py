"""Refresh data/lol.json (champion and item facts) from Riot's Data Dragon. Run after a new season or patch.

python tools/update_data.py
"""
import json
import urllib.request
from pathlib import Path

BASE = "https://ddragon.leagueoflegends.com"
KEEP = {"Armor", "SpellBlock", "Boots", "Health", "Damage", "SpellDamage"}


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=30) as reply:
        return json.load(reply)


def main():
    version = get("/api/versions.json")[0]
    champions = get(f"/cdn/{version}/data/en_US/champion.json")["data"].values()
    items = get(f"/cdn/{version}/data/en_US/item.json")["data"]
    chosen = {}
    for number, item in sorted(items.items(), key=lambda pair: int(pair[0])):
        name = item["name"].lower()
        if not name or not item["maps"].get("11") or name in chosen:
            continue
        chosen[name] = {"id": int(number), "name": item["name"], "gold": item["gold"]["total"],
                        "tags": sorted(KEEP & set(item["tags"])), "final": not item.get("into"),
                        "from": [items[i]["name"] for i in item.get("from", []) if i in items],
                        "antiheal": "wounds" in item["description"].lower()}
    data = {"version": version,
            "champions": {c["name"]: {"attack": c["info"]["attack"], "magic": c["info"]["magic"],
                                      "tags": c["tags"]} for c in champions},
            "items": list(chosen.values())}
    out = Path(__file__).resolve().parent.parent / "data" / "lol.json"
    out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Patch {version}: {len(data['champions'])} champions, {len(data['items'])} items")


if __name__ == "__main__":
    main()
