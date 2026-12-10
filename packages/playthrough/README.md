# bg3play: the playthrough app

bg3play plays the whole game for people to watch. It has a launcher to pick the client, model, persona and
difficulty, a live view of the screen and the agent, the memory, a timeline of choices and fights, recording, a
stream overlay and replay. It reads the runner's files (`runtime/`, `playthroughs/`), plays sessions through the
harness, and never imports the benchmark.

Version: `pyproject.toml` (0.1.0).

[docs/APP.md](../../docs/APP.md) is the manual: install, flags, settings, screens, where runs and recordings live,
what needs the game, and the tests.

```bash
cd packages/playthrough/web && npm ci && npm run build      # once: the web app into web/dist
cd ../../..                                                 # back to the repo root
uv run --project packages/playthrough bg3play-serve --runtime runtime --playthroughs playthroughs
# open http://127.0.0.1:8780/
```

The shots below are from a real recorded run (playthrough `e2e-naut-claude`, 2026-10-22: Claude Code on Opus 5.5,
one 15-minute session through the Nautiloid), served offline from its copied `runtime/`.

Watch, after the session ended (the game capture shows only while a game runs):

![Watch](docs/watch.webp)

Replay, 7 minutes in: the recording next to the tool calls at that moment:

![Replay](docs/replay.webp)

Timeline: the session's fights (choices come from `decisions.md`, which this run left empty):

![Timeline](docs/timeline.webp)

Launcher, on a server started without `--supervise`:

![Launcher](docs/launcher.webp)

## Notes for working on it

- The app runs from the bg3-ai checkout: the defaults of `--repo` and `--web` and the memory tools' paths are
  computed from the source tree, and the package isn't published. Relative path options are made absolute at start.
- The files the app shares with `runner/play.py` have JSON Schemas in `schemas/`: `supervisor.json`
  (`supervisor.v1`), `runner.json` and `runner.status.json` (no version field yet: play.py writes them too).
- Playthrough runs have not been tested on Windows yet ([docs/WINDOWS.md](../../docs/WINDOWS.md)).
