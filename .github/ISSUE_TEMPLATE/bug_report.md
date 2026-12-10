---
name: Bug report
about: Something in the mod, bridge or runner doesn't work
labels: bug
---

### What you ran

The command or tool call, and the playthrough or scenario.

### What happened

The error, output or behaviour. Paste the relevant lines from `runtime/sessions/<run>/` or the game log.

### What you expected

### Setup

- Repo commit or tag (`git describe --tags --always`):
- Game build (`uv run python tools/steam_paths.py buildid`):
- Doctor output (`uv run python -m bg3harness.doctor`):
- OS (Linux distro or Windows version), GPU and driver:
- MCP client and model:
- Linux only: the bg3le build (`python3 tools/bg3le_buildinfo.py` output) and the launch command
  (`runner/launch_game.sh --dry-run` output, with the flags you used):

### Logs

For a crash or a game that won't start on Linux, attach the game log and the bg3le logs of that launch:
`runtime/logs/game-<stamp>.log` and `runtime/logs/bg3le-<stamp>.log.<pid>` (the launcher prints their paths when
the game exits). The lines that matter most:

    grep -a -E 'crash:|WARNING: resolve' runtime/logs/bg3le-<stamp>.log.*
