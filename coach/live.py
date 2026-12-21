"""Reads the running match from Riot's Live Client Data API."""
import http.client
import ipaddress
import json
import ssl
import urllib.parse
import urllib.request

PATH = "/liveclientdata/allgamedata"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _is_loopback(host):
    if (host or "").lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def _context(host):
    context = ssl.create_default_context()
    if _is_loopback(host):      # the game signs its own certificate
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def fetch(base_url="https://127.0.0.1:2999", timeout=2.0):
    """The current snapshot, or None when no game is running or it is still loading."""
    try:
        handlers = [urllib.request.ProxyHandler({}), _NoRedirect()]
        parts = urllib.parse.urlsplit(base_url)
        if parts.scheme not in ("http", "https"):
            return None
        if parts.scheme == "https":
            handlers.append(urllib.request.HTTPSHandler(context=_context(parts.hostname)))
        opener = urllib.request.build_opener(*handlers)
        with opener.open(base_url.rstrip("/") + PATH, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("gameData"), dict):
        return None
    if not isinstance(data.get("allPlayers"), list) or not data["allPlayers"]:
        return None
    return data


def _text(value):
    return value.strip().casefold() if isinstance(value, str) else ""


def base_name(entry):
    """Game name without the tag, casefolded, as events spell it."""
    entry = entry if isinstance(entry, dict) else {}
    for field in ("riotIdGameName", "riotId", "summonerName"):
        name = _text(entry.get(field)).split("#")[0].strip()
        if name:
            return name
    return ""


def me(snapshot):
    """The active player's entry in allPlayers, or None (spectating, or ambiguous)."""
    if not isinstance(snapshot, dict):
        return None
    active = snapshot.get("activePlayer")
    players = snapshot.get("allPlayers")
    if not isinstance(active, dict) or not isinstance(players, list):
        return None
    players = [p for p in players if isinstance(p, dict)]
    for field in ("riotId", "summonerName"):
        wanted = _text(active.get(field))
        found = [p for p in players if wanted and _text(p.get(field)) == wanted]
        if len(found) == 1:
            return found[0]
    wanted = base_name(active)
    found = [p for p in players if wanted and base_name(p) == wanted]
    return found[0] if len(found) == 1 else None
