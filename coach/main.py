"""League voice coach: waits for a match, gives live tips, reviews the game afterwards."""
import _thread
import argparse
import logging
import socket
import sys
import threading
import time
from pathlib import Path

from . import live, llm, review
from .recorder import Recorder
from .tips import TipEngine
from .voice import Voice

ROOT = Path(__file__).resolve().parent.parent
GAMES = ROOT / "games"
LIVE_URL = "https://127.0.0.1:2999"
LOST_AFTER = 90.0        # seconds without data before a game with no end event counts as over
MODEL_TIMEOUT = 300.0    # seconds for the review's model reply, including loading it
LOCK_PORT = 47631        # held while running, so two coaches never talk over each other
log = logging.getLogger("coach")


def ended(snapshot):
    events = (snapshot.get("events") or {}).get("Events") or []
    return any(e.get("EventName") == "GameEnd" for e in events)


def do_review(path, folder, voice, use_llm=True):
    generate = (lambda *a, **k: None)
    if use_llm:
        ok, why = llm.available()
        if not ok:
            ok, why = llm.ensure_server()
        if ok:
            voice.say("Game over. Give me a moment to review it.", priority=1, expires_in=60)

            def generate(*a, **k):
                # The first load after a restart can take minutes while the model is read from disk.
                k["timeout"] = max(k.get("timeout", 0), MODEL_TIMEOUT)
                return llm.generate(*a, **k)
        else:
            log.warning("Local model unavailable (%s), using the plain review", why)
    try:
        result = review.build(path, folder, generate)
    finally:
        if use_llm:
            llm.unload()
            llm.stop_server()      # only stops a server we started
    out = path.with_suffix(".md")
    out.write_text(result["written"], encoding="utf-8")
    reason = result.get("fallback_reason")
    log.info("Review saved: %s (worded by %s%s)", out, result.get("source"), f": {reason}" if reason else "")
    voice.say(result["spoken"], priority=1, expires_in=600)
    return out


def play(voice, folder, url=LIVE_URL, use_llm=True, once=False, lost_after=LOST_AFTER, poll=1.0, stop=None):
    """Coach games until stopped. With once=True, return after the first finished game.

    Stopping mid-game leaves the recorder's partial file, which the next start picks up.
    """
    stop = stop or threading.Event()
    engine = recorder = None
    last_seen = 0.0
    last_time = -1.0
    over = False
    while not stop.is_set():
        started = time.monotonic()
        snap = live.fetch(url)
        if snap:
            now = float((snap.get("gameData") or {}).get("gameTime") or 0.0)
            if recorder is None or now < last_time - 30:
                if recorder is not None:
                    recorder.finish()
                engine, recorder, over = TipEngine(), Recorder(folder), False
                voice.say("Coach connected. Good luck.", priority=2, expires_in=20)
                log.info("Game found at %.0f seconds", now)
            last_seen, last_time = started, now
            for step in (lambda: recorder.update(snap), lambda: speak(engine, snap, voice)):
                try:
                    step()
                except Exception:           # one odd snapshot must not end the coaching
                    log.exception("Problem handling live data")
            over = over or ended(snap)
        elif recorder is not None and (over or started - last_seen > lost_after):
            log.info("Game over")
            path = recorder.finish()
            engine = recorder = None
            last_time = -1.0
            if path is None:
                log.info("Game too short to review")
            else:
                try:
                    do_review(path, folder, voice, use_llm)
                except Exception:
                    log.exception("Review failed; the game is saved at %s", path)
                    voice.say("The review failed, but your game was saved.", priority=1, expires_in=60)
            if once:
                return path
        idle = 5.0 if recorder is None and not once else poll
        stop.wait(max(0.05, idle - (time.monotonic() - started)))


def speak(engine, snap, voice):
    for tip in engine.update(snap):
        log.info("[%s] %s", tip.key, tip.text)
        voice.say(tip.text, priority=tip.priority, expires_in=tip.expires_in)


def watch_panel(stop):
    """The panel holds our stdin open. When it closes, by Stop or by the panel dying, shut down."""
    sys.stdin.read()
    stop.set()
    _thread.interrupt_main()      # also breaks out of a review in progress


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", nargs="?", default="run", choices=["run", "review", "test"],
                   help="run: coach games. review: repeat the last review. test: check voice and model")
    p.add_argument("--mute", action="store_true", help="print instead of speaking")
    p.add_argument("--no-llm", action="store_true", help="plain review without the local model")
    p.add_argument("--volume", type=int, default=90)
    p.add_argument("--rate", type=int, default=1, help="speech speed, -10 to 10")
    p.add_argument("--panel", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--url", default=LIVE_URL, help=argparse.SUPPRESS)
    p.add_argument("--games", type=Path, default=GAMES, help=argparse.SUPPRESS)
    p.add_argument("--once", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args()
    a.games.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(ROOT / "coach.log", encoding="utf-8")])
    lock = None
    if a.command == "run":
        lock = socket.socket()
        try:
            lock.bind(("127.0.0.1", LOCK_PORT))
        except OSError:
            sys.exit("The coach is already running.")
    stop = threading.Event()
    if a.panel:
        threading.Thread(target=watch_panel, args=(stop,), daemon=True).start()
    voice = Voice(rate=a.rate, volume=a.volume, mute=a.mute)
    try:
        if a.command == "test":
            voice.say("Coach voice is working.")
            print("Local model:", llm.available())
        elif a.command == "review":
            saved = sorted(f for f in a.games.glob("*.json") if "partial" not in f.name)
            if not saved:
                sys.exit("No saved games yet.")
            do_review(saved[-1], a.games, voice, not a.no_llm)
        else:
            log.info("Waiting for a League match.%s", "" if a.panel else " Press Ctrl+C to stop.")
            play(voice, a.games, a.url, not a.no_llm, a.once, stop=stop)
        if not stop.is_set():
            voice.wait(180)
    except KeyboardInterrupt:
        print("Coach stopped.")
    finally:
        voice.close()
        if lock:
            lock.close()


if __name__ == "__main__":
    main()
