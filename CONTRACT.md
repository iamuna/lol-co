# League voice coach: module contract

Windows 11, Python 3.12, **standard library only**.
Ollama at http://127.0.0.1:11434 with `qwen3:8b` and `qwen2.5:7b` installed.
Personal tool for one player. Output is voice only. League may run at the same time: protect FPS.

## Rules for every tip (Riot policy)
- Only use what the Live Client Data API returns, and only what the player could already see in game.
- Never track or estimate enemy ultimates, summoner spells, or positions. Never guess where the jungler is.
- Point out the situation and offer options; do not issue orders that remove the decision.
- Never invent facts. If data is missing, say nothing.

## Snapshot
The raw dict from `GET https://127.0.0.1:2999/liveclientdata/allgamedata`
(`activePlayer`, `allPlayers`, `events.Events`, `gameData`). Fields can be missing or empty
(e.g. `position` is "" outside Summoner's Rift draft, `riotId` can be absent): never crash.
Match the active player to `allPlayers` by `riotId`, falling back to `summonerName`.
Event KillerName/VictimName use the game name without the #tag.

## Modules and owners
### coach/live.py + coach/tips.py (live agent)
- `live.fetch(base_url="https://127.0.0.1:2999", timeout=2.0) -> dict | None`: None when no game is running or loading. Self-signed cert: skip verification for loopback hosts only. Must also accept http:// for the simulator.
- `live.me(snapshot) -> dict | None`: the active player's allPlayers entry.
- `tips.Tip`: dataclass `text: str`, `priority: int` (1 urgent .. 3 nice to know), `key: str` (dedupe id), `expires_in: float` (seconds until stale).
- `tips.TipEngine().update(snapshot) -> list[Tip]`: called about once per second, stateful, no I/O. Handles its own cooldowns and dedupe. Joining a game midway must not replay old events.

### coach/voice.py + coach/llm.py (voice agent)
- `voice.Voice(rate=1, volume=90, mute=False)`: `.say(text, priority=2, expires_in=15.0)` never blocks, drops expired lines, urgent first; `.wait(timeout=None)` waits until the queue is spoken; `.close()`.
- `llm.available() -> tuple[bool, str]`: (ok, reason or model name).
- `llm.generate(prompt, system="", in_game=False, max_tokens=300, timeout=120) -> str | None`: None on any failure, never raises. `in_game=True` must run on CPU with limited threads and must not hold VRAM.
- `llm.unload()`: free the model from memory.

### coach/recorder.py + coach/review.py (review agent)
- `recorder.Recorder(folder: Path)`: `.update(snapshot)` about once per second (samples stats at most every 10 s, keeps all events); `.finish() -> Path | None` writes a game JSON; None for games under 5 minutes. Must survive a crash (periodic save).
- `review.facts(game: dict) -> dict`: computed deterministically. All numbers come from here.
- `review.trends(folder: Path, last=10) -> dict`: patterns across saved games, same champion/role noted.
- `review.build(path: Path, folder: Path, generate) -> dict` with `spoken` (max about 120 words) and `written` (markdown). `generate` has the signature of `llm.generate`. Must give a useful rules-based review if it returns None. LLM output must not introduce numbers absent from facts: check, and fall back if it does.

### coach/main.py + sim/ (integrator, do not touch)

Each agent also writes `tests/test_<module>.py` using unittest, run from the project folder with
`python -m unittest tests.test_<module>`. Do not edit another owner's files, install anything, or use git.
