# League voice coach

A voice coach for League of Legends on Windows. It speaks short tips while you play and reviews the game afterwards.
Work in progress.

- **Live tips** open with your champion, lane opponent, a starting buy and a plan, then cover builds, threats, tempo, objectives, farm and gold. They come from fixed rules, using Riot's official Live Client Data API on your own PC.
- **The review** is worked out in code, and a free local model (Ollama) words it.
- **Games and logs stay on your PC.** They are saved in `games/` and `coach.log`.

It does not read the screen or game memory, and it does not track enemy cooldowns or positions.

## Needs
- Windows and Python 3.12 (standard library only)
- [Ollama](https://ollama.com) with `qwen3:8b` or `qwen2.5:7b`. Without it you get a plainer review.

## Use
Double-click `Coach Panel.pyw` and press **Start** before or during a match. Press **Stop** when you are done.

From a terminal: `python -m coach.main` (add `--mute` to print instead of speak), or `python -m coach.main review` to repeat the last review.

## Test without the game
    python -m sim.fake_game --speed 20
    python -m coach.main --url http://127.0.0.1:29990 --games test-games
    python -m unittest discover tests

Champion plans live in `data/champions.txt` and are general coaching knowledge you can edit. Objective times are for patch 26.24 and need checking when the season changes. Run `python tools/update_data.py` after a patch to refresh champion and item data.

League voice coach isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.
