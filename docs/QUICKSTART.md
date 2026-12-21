# Quickstart

This page is for you once the game is set up: [SETUP.md](SETUP.md) on Linux or [WINDOWS.md](WINDOWS.md) on
Windows, and `uv run python -m bg3harness.doctor` shows no FAIL line. It covers four things:

- [Test your own model](#test-your-own-model) from the command line, through pi.
- [The benchmark panel](#the-benchmark-panel), a local web page for the same runs.
- [Bring your own MCP client](#bring-your-own-mcp-client) and play through the bg3 server.
- [The playthrough app](#the-playthrough-app), for watching a long run.

To submit a benchmark run to the bench site, read
[packages/bench/docs/SUBMIT.md](../packages/bench/docs/SUBMIT.md) instead.

bench-v0.13 (`packages/bench/releases/bench-v0.13.json`) is the current community suite, open on the bench site since
2026-12-16 ([SUBMIT.md](../packages/bench/docs/SUBMIT.md)). Play it from main or from the tag `bench-v0.13.2`
([README](../README.md#where-to-start)). On Linux a run counts only on the release's own bg3le, which SETUP.md's
download and a build at the tag both give ([SETUP.md](SETUP.md#which-bg3le-a-counted-run-needs)). bench-v0.12
(`packages/bench/releases/bench-v0.12.json`) takes no new runs. It has the same scenarios and grading on the previous
game build (Patch 8 Hotfix 10) and an older harness, so the results of the two are not directly comparable.

## Test your own model

Every model on the benchmark's ranked track plays through pi, one pinned client, so changing the model means changing
one file. You need an API key for an OpenAI-compatible endpoint (OpenRouter, DeepSeek), or [a server of your
own](#a-model-on-your-own-machine), and pi installed once in the repo (pinned, never globally):

```bash
(cd tools/pi && npm ci --ignore-scripts)
```

On Windows, type `cd tools\pi`, then `npm.cmd ci --ignore-scripts`, then `cd ..\..` ([WINDOWS.md](WINDOWS.md),
step 5). If `npm ci` ends by counting vulnerabilities and suggesting `npm audit fix --force`, don't run that: it
replaces the versions that `package-lock.json` pins.

### 1. A profile

Copy one of `profiles/*.toml` and change the model. For OpenRouter:

```toml
# profiles/my-model.toml
client = "pi"
model = "vendor/model-id"          # the OpenRouter slug
effort = "high"

[endpoint]
provider = "openrouter"
base_url = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY" # the name of the variable, never the key

[routing]
only = ["vendor"]                  # pin one provider: no mid-run switches, no surprise quantization

[model_info]
input = ["text", "image"]
reasoning = true
context_window = 200000
max_tokens = 32000
cost = { input = 1.0, output = 4.0, cache_read = 0.1 }   # USD per M tokens, required: prices unbilled responses
```

Put the key in the repo's `.env` (`OPENROUTER_API_KEY=...`), which git ignores, or in the environment. The runner
reads it from there and never writes it to a file or a log. `packages/harness/src/bg3harness/profiles.py` documents
every field. A profile with a field its client doesn't use is refused. `profiles/deepseek-flash.toml` is an example
that calls DeepSeek directly (no OpenRouter, so no `[routing]`).

### A model on your own machine

pi can also talk to a server you run yourself, as long as it speaks OpenAI's chat completions with tool calls. No
local model has played the game with this harness yet. On 2026-12-21 we checked the connection only, with a stand-in
for the game's server: Qwen3-4B (Q4_K_M) on llama.cpp's `llama-server` (b13565, started with `--jinja
--reasoning-budget 0`) got all 94 tools through pi and made five correct tool calls in a row. With thinking on, the
same model was still thinking after 3,000 tokens when our one-minute limit ended the test, and Qwen3-1.7B described
the tools instead of calling them. We haven't tried Ollama, vLLM or LM Studio, which offer the same kind of API.

```toml
# profiles/my-local-model.toml
client = "pi"
model = "my-model"                       # the name your server gives the model (llama-server: --alias)
effort = "low"

[endpoint]
provider = "local"
base_url = "http://127.0.0.1:8080/v1"
api_key_env = "LOCAL_API_KEY"            # must be set, even when the server wants no key: LOCAL_API_KEY=none in .env

[model_info]
input = ["text"]                         # add "image" only for a model that takes images
reasoning = false                        # true when the server lets the model think
context_window = 131072                  # what the server really serves (llama-server: -c 131072)
max_tokens = 8192
cost = { input = 0, output = 0, cache_read = 0 }
```

What to know before you try:

- Context is the limit you hit first. The first request alone, the rules and 94 tool definitions, is 14,000 to 26,000
  tokens, depending on the model's tokenizer. Nothing is summarised while a session runs, so it grows from there: in
  120 of our own pi sessions the largest request was typically about 73,000 tokens (the median), and 308,000 at most.
  When the context is full, the session ends and the next one starts from the agent's memory notes. Serve 64K or more
  for a short fight like `fight_act1_windmill`, and 128K or more for the longer scenarios.
- The game needs about 4 GB of GPU memory itself. If the model doesn't fit beside it, run the server on another
  computer and put its address in `base_url`. A submitted run publishes the host name in `base_url`, so use one you
  don't mind showing.
- Time counts, not only money: a scenario's clock runs while the model thinks. A server that keeps the prompt cached
  between requests matters more than raw speed, since every tool call sends the whole conversation again.
- pi still wants `--max-cost` and a budget file, but a profile priced all zero never reaches the cap.
- To submit a run, set `allow_unverified = true` in your matrix, since the profile's status is offline
  ([SUBMIT.md](../packages/bench/docs/SUBMIT.md#the-model-you-benchmark)). The site shows the model name your server
  gives. Say what it is with `--base-model` and `--model-link`.

### 2. One command

```bash
uv run python -m bg3harness.doctor
uv run python runner/play.py run --scenario nautiloid --runs 3 --playthrough naut-my-model \
    --profile profiles/my-model.toml --max-cost 5 --budget 20 --no-keeper --no-judge
uv run python runner/play.py runs --playthrough naut-my-model
```

The first command checks the machine (the same doctor as in SETUP.md; the bench preflight,
`tools/bench_preflight.py`, runs a subset of its checks). Nothing caps the game's memory, and nothing pauses or stops
a run because RAM runs low or the machine runs hot, unless you turn those guards on
([SETUP.md](SETUP.md#memory-and-heat-limits)). The second plays three runs. The third prints their
results. The block is for a Linux shell (bash), and this path has been tested on Linux only. On Windows, the tested
run is the bench run in [WINDOWS.md](WINDOWS.md) (`community-v013.toml`: the steps at the top and section 6).

Add `--plan` to the `run` line first. It checks the profile and the key, and prints what the series would freeze and
the first session's pi command. It launches nothing and writes nothing.

What the flags do:

- `--scenario nautiloid` plays the opening chapter, from a new game until the party escapes the Nautiloid.
  `uv run python runner/play.py scenarios` lists the other scenarios and which ones are ready.
- `--max-cost` is required for pi. The runner stops the run when the billed cost reaches it and records the run as
  over budget. A `--max-cost` at or under the scenario's own cost cap (nautiloid sets none) is your spend cap: the
  run record keeps it as `spend_cap`, and the scenario's caps stay what the series measures. A looser one changes
  the caps and needs `--allow-cap-change`, which is recorded in `series.json`.
- `--budget 20` creates the global budget, `runtime/budget.json`, when there is none. A paid run refuses to start
  without one. Once the file exists, pass the same value or leave the flag out.
- `--no-keeper` is required for pi: the memory keeper can't run through pi yet.
- `--no-judge` skips the persona judge, which would otherwise run on Claude after each run. To judge with another
  model afterwards: `uv run python runner/judge.py <session_dir> --profile profiles/<judge>.toml --max-cost 0.2`
  (any client profile; a paid one needs the cap, and the judge is never the model under test).

The agent is served the `rules` text, which is the ranked condition. To play with the optional coaching text, set
`BG3AI_PROMPT_CONDITION=rules+coaching` in the environment ([MCP-SERVER.md](MCP-SERVER.md)).

The matrix runner queues the same kind of run over models x scenarios x conditions x repeats, under one budget:

```bash
uv run python runner/play.py bench plan --matrix packages/bench/matrices/pilot-2026-10-22.toml
uv run python runner/play.py bench run --matrix packages/bench/matrices/pilot-2026-10-22.toml
```

`plan` is a dry run: it prints the jobs, the budget it holds back, and what `play.py` can't play exactly yet. `run`,
`resume` and `status` do the rest. The matrix file format is in
[packages/bench/README.md](../packages/bench/README.md). A matrix refuses a profile that has never played live (its
`status` is "offline" unless it says "verified") until the matrix file sets `allow_unverified = true`. Play such a
profile once with `play.py run` first. To play your profile as a bench-v0.13 run you can submit to the bench site,
copy `packages/bench/matrices/community-v013.toml` and change its `models` and `max_cost`:
[SUBMIT.md](../packages/bench/docs/SUBMIT.md#the-model-you-benchmark) says which profiles count and how to pick the
cap.

### What it costs

Cost is what the endpoint bills for the tokens. Two runs of DeepSeek V4.1 Flash 1017 through pi, for scale: escaping
the Nautiloid took 24.6 minutes of play and was billed $0.19, and the run from the crash site to the Emerald Grove took
33 minutes and cost $0.18. The Claude runs are in the README's [What it has done](../README.md#what-it-has-done).

For DeepSeek's own API, the runner computes the bill (`bg3harness.pi_client`, `deepseek_bill.py`) from DeepSeek's
usage fields (cache hits, cache misses, output) at the profile's `cost` rates, which are the peak prices. It halves
them in DeepSeek's off-peak hours: Beijing time, outside 09:00-12:00 and 14:00-18:00 on weekdays. Chinese public
holidays count as peak, so the estimate errs high. Other endpoints are priced from the profile's `cost` table, or
from OpenRouter's own `usage.cost` where it sends one.

What limits your spend:

- `--max-cost` per run, checked against the billed cost as it streams.
- `runtime/budget.json`, for example `{"cap": 20, "spent": 0}`: a global budget across runs. A paid run refuses to
  start once it is used up, and its per-run cap is cut to what is left. Every run adds its cost when it ends.
- The worst case for a series is `--runs` x `--max-cost`.

### Where results land

Everything is under `runtime/sessions/` (or `$BG3AI_RUNTIME/sessions/`). Run 1 of a series has the playthrough's
name, and the later runs are `<name>-r2`, `<name>-r3` and so on.

| File | What |
|---|---|
| `<name>/series.json` | what the series froze: scenario digest, caps, client, model, pins (game build, bg3le, mod, repo commit) |
| `<name>/runs.jsonl` | one record per run: outcome, wall time, cost, tokens, failures by class |
| `<run>/Sxxx.events.jsonl` | the event log of each play process |
| `<run>/Sxxx.log` | the readable session log |

`uv run python runner/play.py runs --playthrough NAME [--failures]` prints the table. The series view
(`uv run python runner/dashboard/seriesview.py`, http://127.0.0.1:8766/series) shows the same rows and the run in
progress. The benchmark's report and leaderboard read the same files
([packages/bench/README.md](../packages/bench/README.md)).

Every published result names the benchmark tag (`bench-vX.Y`) and the harness version
([CHANGELOG.md](../CHANGELOG.md)). Don't compare runs made at different pins. The runner refuses to add a run to a
series whose pins changed, unless you pass `--allow-version-drift`, which is recorded.

## The benchmark panel

The panel runs the same matrix from a local web page instead of the command line.

```bash
(cd packages/bench/web && npm ci && npm run build)    # once
uv run --project packages/bench bg3bench-serve        # http://127.0.0.1:8790/
```

`--port` changes the port. `--repo` and `--runtime` point it at another checkout. `--site` (or `$BG3BENCH_SITE`) names
the submissions site. Without either, the panel uses the site `bg3bench login` saved (from bench-v0.13 on, and in main
since PR #200), read when it is used, together with the saved token, for New run's tickets, the runs Start launches and
Upload. The runs one Start launches read the site and the token once, when they start: a login while they play counts
from the next Start, and they send no token `bg3bench login` saved for another site than the one they use. The panel at
the tag bench-v0.12.4 doesn't read that saved site, so start that one with `--site https://benchmark.bogdantruta.com`:
without it, that panel's New run screen says the runs play without a ticket (the run Start launches still takes one from
the saved login), and Upload has no site to send to. `--release` names the suite's release file that Validate checks
against (default `packages/bench/releases/<suite>.json`).

The screens:

- Preflight: the bench preflight's checks, plus ffmpeg, a display and free disk space.
- Doctor: `bg3harness.doctor`'s checks of the whole machine, each failure with what to do about it.
- Saves: each scenario's start save, installed or missing.
- New run: pick profiles (pi profiles only for now), scenarios, the condition, repeats and a cost cap per run.
  Plan shows the jobs and what they hold back from `runtime/budget.json`. It also notes a scenario that can run
  longer than 15 minutes, the longest video a YouTube account without phone verification can upload. Start writes
  `runtime/panel/<name>.toml` and runs `runner/play.py bench run --matrix` on it, one matrix at a time. Record (on
  by default) records the game window of every run into its run folder's `recording/`. Submit when done packs and
  validates each valid run as it ends. It never uploads.
- Queue: every matrix's progress. A matrix whose file says running while no process plays it shows as unknown.
  Stop writes `runtime/STOP`: the run playing now ends and is recorded as an operator stop, and no new run starts.
  If the panel's own matrix is still running two minutes later, the panel sends it one SIGTERM, which stops it the
  same way. The panel also finds a matrix it didn't start (from a terminal, or from before the panel restarted)
  through `runtime/runner.lock`, and stops it with `runtime/STOP` too.
- Results: the finished runs. Validate packs a run into `runtime/submissions/<run>/`, checks it with the same
  validator the site runs, and shows the verdict and every file that would be sent. A pilot run can't be submitted,
  so it has no Validate. Render video makes the evidence video from that bundle and the recording, adds the video's
  sync table and contact sheet to the bundle and validates it again, now as a submission (the bundle hash changes;
  the run hash shown in the video doesn't). Then upload `evidence.mp4` to YouTube yourself, public or unlisted, with
  the run id in its title, and paste its link: Add video puts it into `bundle.json` and validates again. Upload
  sends that bundle with your site token. It waits until the bundle names its video.
  The panel helps with the YouTube step the way `bg3bench submit` does in a terminal. Once the video is
  rendered it shows the title and description to upload it with, Copy title puts the title on the clipboard, Open
  YouTube upload page opens youtube.com/upload in a new tab, and Open video folder opens the folder that holds
  `evidence.mp4` on the computer running the panel. After Add video it checks the link on YouTube the way the site
  will: the video exists, can be embedded, and its title contains the run id. Only the video's URL goes to YouTube.
  If the check fails, it says what is wrong and what to change on YouTube; fix it, press Check link, then Upload.
  Upload runs the check once more before it sends anything and stops if the check fails, unless you tick Send
  anyway. If YouTube can't be reached, the panel says the link could not be checked and Upload goes on; the site
  checks it after the upload. Arena pairings aren't in the panel: submit them from a terminal
  ([SUBMIT-ARENA.md](SUBMIT-ARENA.md)).
- Settings: API keys are written to the repo's `.env` (refused while git doesn't ignore that file) and shown
  masked. The site token goes to `~/.config/bg3bench/site-token`.

Every request must name `127.0.0.1` or `localhost` as its host, and every write needs the token the panel puts into
its page (also saved to `~/.config/bg3bench/panel-token`). The panel sends no CORS headers.

Not built yet: Saves can't download, install or remove a save, and it checks that the save's folder is there, not
its hash. On the command line, `bg3bench saves install` installs downloaded saves and checks their hashes
([SUBMIT.md](../packages/bench/docs/SUBMIT.md)). There is no live view of a run.

## Bring your own MCP client

The bg3 server is a normal MCP server, and any MCP client can play through it. The runner only automates launching
the game and the client. On Linux:

```bash
runner/launch_game.sh --continue                              # the game with the mod (or start it with the runner)
uv run --project bridge bg3ai-mcp                             # stdio, one client
uv run --project bridge bg3ai-mcp --transport http --host 127.0.0.1 --port 8770   # MCP streamable HTTP at /mcp
```

On Windows, start the game as [WINDOWS.md](WINDOWS.md) section 6 says.

- `play/.mcp.json` is a working stdio config; Claude Code uses it. Give tool calls a long timeout, because some
  tools wait for the game. That config uses 110 seconds.
- The server sends the rules of play itself, so the client needs no files from the repo. Environment variables
  turn tool groups off and pick the rules text: [MCP-SERVER.md](MCP-SERVER.md) has them all.
- The memory tools reach only `$BG3AI_MEMORY_DIR` (default `play/memory`) and the read-only `play/knowledge/`.
  Create a memory with `uv run python tools/memory/new_playthrough.py NAME`.
- Switch off your client's own file, shell and web tools, or the comparison isn't fair. If you can't, run it in the
  container sandbox, where it can reach only the bg3 server and its model API
  ([tools/container/README.md](../tools/container/README.md)).

Results from your own client are reported as a separate "bring your own agent" condition, apart from the ranked
track. The fairness rules every client plays under are in [FAIRNESS.md](FAIRNESS.md).

## The playthrough app

The app plays the whole game for people to watch, with a launcher, a live view, the memory, a timeline and
recording.

```bash
(cd packages/playthrough/web && npm ci && npm run build)       # once
uv run --project packages/playthrough bg3play-serve --runtime runtime --playthroughs playthroughs --supervise --record
# http://127.0.0.1:8780/
```

[APP.md](APP.md) has its screens, flags, settings and how to start a playthrough.
