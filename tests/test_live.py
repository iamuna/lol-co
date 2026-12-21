import json
import ssl
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from coach import live


class Server:
    def __init__(self, status, body, headers=()):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.path = self.path
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def __enter__(self):
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *args):
        self.http.shutdown()
        self.http.server_close()


GOOD = {"activePlayer": {}, "allPlayers": [{"team": "ORDER"}], "events": {"Events": []},
        "gameData": {"gameTime": 5.0}}


class Fetch(unittest.TestCase):
    def test_reads_snapshot(self):
        with Server(200, json.dumps(GOOD).encode()) as s:
            self.assertEqual(live.fetch(s.url + "/"), GOOD)
            self.assertEqual(s.http.path, "/liveclientdata/allgamedata")

    def test_none_when_not_in_game(self):
        for status, body in ((404, b"{}"), (200, b"not json"), (200, b"[]"), (200, b"\xff"),
                             (200, json.dumps({**GOOD, "allPlayers": []}).encode())):
            with self.subTest(body=body), Server(status, body) as s:
                self.assertIsNone(live.fetch(s.url))
        self.assertIsNone(live.fetch(s.url, timeout=0.5))      # closed port
        self.assertIsNone(live.fetch("file:///c:/x"))

    def test_does_not_follow_redirects(self):
        with Server(200, json.dumps(GOOD).encode()) as target:
            with Server(302, b"", [("Location", target.url)]) as s:
                self.assertIsNone(live.fetch(s.url))

    def test_certificate_skipped_for_loopback_only(self):
        for host in ("127.0.0.1", "localhost", "::1"):
            self.assertEqual(live._context(host).verify_mode, ssl.CERT_NONE)
        for host in ("example.com", "192.168.1.5", "127.0.0.1.example.com", None):
            self.assertEqual(live._context(host).verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(live._context(host).check_hostname)


class Me(unittest.TestCase):
    def test_matching(self):
        a = {"riotId": "Ann#EUW", "summonerName": "Ann"}
        b = {"riotId": "Ann#NA1", "summonerName": "Ann"}
        c = {"summonerName": "Cid"}
        players = [a, b, c]
        self.assertIs(live.me({"activePlayer": {"riotId": "Ann#NA1"}, "allPlayers": players}), b)
        self.assertIs(live.me({"activePlayer": {"summonerName": "Cid"}, "allPlayers": players}), c)
        self.assertIs(live.me({"activePlayer": {"summonerName": "Cid#EUW"}, "allPlayers": players}), c)
        self.assertIsNone(live.me({"activePlayer": {"summonerName": "Ann"}, "allPlayers": players}))

    def test_missing_data(self):
        for bad in (None, {}, {"activePlayer": {"error": "spectator"}, "allPlayers": [{}, None]},
                    {"activePlayer": None, "allPlayers": None}):
            self.assertIsNone(live.me(bad))


if __name__ == "__main__":
    unittest.main()
