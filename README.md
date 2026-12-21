# bg3-agent-harness

An AI agent plays Baldur's Gate 3, and this repo holds everything it needs: a mod inside the game, an MCP server
the agent talks to, and a runner that launches the game and keeps the agent going. On top of that sit a benchmark
that scores models on short scenarios and an app for watching an agent play the whole game.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-%E2%89%A53.14-3776AB.svg?logo=python&logoColor=white)](packages/harness/pyproject.toml)
[![Platform: Linux | Windows (experimental)](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%20(experimental)-FCC624.svg)](docs/SETUP.md)
[![Status: work in progress](https://img.shields.io/badge/status-work%20in%20progress-orange.svg)](#limits)

## Where to start

| You want to | Read |
|---|---|
| Benchmark a model of your choice and submit its run to the [bench site](https://benchmark.bogdantruta.com) | After cloning and `uv sync`, run `uv run bg3bench start` on main, which walks you through each step. The steps by hand are in [packages/bench/docs/SUBMIT.md](packages/bench/docs/SUBMIT.md); on Windows, [docs/WINDOWS.md](docs/WINDOWS.md) walks you from zero |
| Play and submit community arena matches | [docs/SUBMIT-ARENA.md](docs/SUBMIT-ARENA.md) |
| Set up a machine | [docs/SETUP.md](docs/SETUP.md) (Linux) or [docs/WINDOWS.md](docs/WINDOWS.md) (Windows) |
| Test your own model, or plug in your own MCP client | [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| Watch an agent play the whole game | [docs/APP.md](docs/APP.md) |
| Understand how it works | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/FAIRNESS.md](docs/FAIRNESS.md), [docs/MCP-SERVER.md](docs/MCP-SERVER.md) |
| Change the code | [CONTRIBUTING.md](CONTRIBUTING.md) |

Which version to check out:

- Benchmark runs: main, or the tag `bench-v0.13.2`. A run played from main counts for bench-v0.13 while main's code
  digest is the release's (3da82e58; step 6 of `uv run bg3bench start` prints it, and the site checks the digest the
  run records). Runs from the older tags `bench-v0.13.1` and `bench-v0.13` still count; `bench-v0.13` has no `uv run
  bg3bench start` and on Windows, with a monitor attached, records the whole screen. The
  [release](https://github.com/Bogzx/bg3-agent-harness/releases/tag/bench-v0.13.2) lists which other code also counts.
  bench-v0.13 is the current community suite, open on the bench site since 2026-12-16: bench-v0.12's scenarios on
  Patch 8 Hotfix 11. Its start saves are on the bench site's [/submit page](https://benchmark.bogdantruta.com/submit).
  bench-v0.12 (on Hotfix 10, [docs/GAME-UPDATES.md](docs/GAME-UPDATES.md); the tag `bench-v0.12.4`) takes no new
  runs.
- Community arena matches: the tag `community-arena-v3` (on Patch 8 Hotfix 11, with bench-v0.13.2's pins; the tags
  `community-arena-v2` and `community-arena-v1` take no new pairings). A match played from other code fails the
  site's check.

Read the guides here on GitHub, on the main branch, also when you play from a tag: a tag checkout holds the guides
as they were on the day of the tag, and they can be out of date.

You need a copy of the game bought on Steam, at build 27290467 (Patch 8 Hotfix 11), 16 GB of RAM and a GPU with
4 GB or more. Linux with the game's native build is the reference platform. Windows works but is experimental.
On Linux, a run counts on the site only when it was played with the release's own bg3le. On main,
`uv run python tools/bg3le_prebuilt.py fetch` downloads it (13 MB). A build at the tag gives the same binary, and so
does a build on main while main's bg3le build inputs are the tag's
([docs/SETUP.md](docs/SETUP.md#which-bg3le-a-counted-run-needs)). bench-v0.13's release has Windows pins too,
measured on Hotfix 11 with the Script Extender 33.0.0.0, and a Windows run carries the "parity not checked" flag.

What it costs you is what your model's endpoint bills. The community run the guide starts with (bench-v0.13's windmill
fight with DeepSeek V4.1 Flash) has a cap of $1.40, and the run stops once its cost reaches it. Two longer runs of ours
with DeepSeek V4.1 Flash 1017, escaping the Nautiloid and the crash site to the Emerald Grove, cost $0.19 and $0.18
([docs/QUICKSTART.md](docs/QUICKSTART.md#what-it-costs)). In the arena you set each side's cap, at least its model's
suggestion ($0.50 for DeepSeek V4.1 Flash, $3.00 for Claude Opus), and a match stops at the two caps together. Our test
pairing of DeepSeek V4.1 Flash 1017 against DeepSeek V4 Pro 0813 (community-arena-v1 on our test site, 2026-12-05) cost
$0.25 and $0.23 per match ([docs/SUBMIT-ARENA.md](docs/SUBMIT-ARENA.md#money)). You also need your own copy of the
game.

![The playthrough app replaying a recorded session: the game on the left, the agent's tool calls on the right](docs/img/cover.jpg)

<sub>The playthrough app replaying a recorded session (the `vessa` playthrough, Claude Opus 5.5, Balanced
difficulty, 2026-10-24). Left: the recording of the game window. Right: the agent's tool calls and what it said, in
step with the playhead.</sub>

## Results

The [bench site](https://benchmark.bogdantruta.com) opens every run behind these numbers. Seven models played,
all through the pi client, on bench-v0.11 (Patch 8 Hotfix 10, re-graded as bench-v0.11.1). The game's own state
decides each pass, with no model as a judge.

| Model | Bench score | Bench runs passed | Arena Elo (95% interval) |
|---|---|---|---|
| GPT-6.1 Sol | 73% | 11 of 15 | 2018 (1918 to 2155) |
| GPT-6 Astra | 53% | 8 of 15 | 1925 (1836 to 2051) |
| DeepSeek V4.1 Flash 1017 | 20% | 3 of 15 | 1682 (1591 to 1790) |
| Claude Opus 5.5 | 20% | 2 of 9 | 1676 (1584 to 1786) |
| Claude Sonnet 5.5 | 20% | 3 of 15 | 1259 (1149 to 1375) |
| Claude Haiku 5.5 | 13% | 2 of 15 | 1176 (1049 to 1288) |
| GPT-6 Luna | 7% | 1 of 15 | 764 (424 to 918) |

The bench score is the mean of the five scenarios' pass rates. Only GPT-6.1 Sol and GPT-6 Astra can rank first,
and the runs can't say which of the two; the other five can't be ordered among themselves. Claude Opus 5.5 played 9
runs instead of 15, a cost cut. Two more scenarios score the party gold gained in 45 minutes instead of a pass; they
are on the board, not in this table.

DeepSeek updates the model behind its API name `deepseek-flash`. Its runs and matches here were played in November
2026, when it was V4.1-Flash-1017. Since 2026-12-14 it is V4.1-Flash-1214 ([DeepSeek's change
log](https://api-docs.deepseek.com/updates)), so a run you play now isn't on the same model.

In the arena two models fight each other, each with a party of four level 5 characters, the same builds on both
sides. The table's order is the arena's: 141 complete pairings in a division tournament, ranked by division first and
then by Elo. Every rating is provisional, and the [arena page](https://benchmark.bogdantruta.com/arena) explains the
divisions. The numbers are as of 2026-12-16.

## How it works

A Lua mod inside the game reads what a player could see and carries out the agent's actions. On Linux it runs
through [bg3le](https://github.com/lenonk/bg3le), a Linux port of Norbyte's Script Extender, on the game's native
Linux build. On Windows it runs through [Norbyte's Script Extender](https://github.com/Norbyte/bg3se) itself.

The bridge is an MCP server. It turns the mod into tools that any MCP client can call. The runner launches the game,
starts the agent, and recovers from crashes. Sessions last up to an hour, and the agent's own Markdown memory
carries the story from one session to the next.

The agent plays fair. It gets only what is on screen, or what it remembers having seen. It acts through the game's
own UI, engine actions, and mouse and keyboard input. [Fair play](#fair-play) below has the short version.

```mermaid
flowchart LR
    subgraph bench["benchmark (packages/bench)"]
        matrix["matrix runner<br/>scenarios, graders, stats"]
    end
    subgraph app["playthrough app (packages/playthrough)"]
        ui["web app + supervisor<br/>recorder, keeper"]
    end
    subgraph harness["harness"]
        runner["session runner<br/>launch, recovery, caps"]
        client["agent client<br/>Claude Code, Codex, Gemini, pi"]
        bridge["bg3 MCP server<br/>(bridge, Python)"]
    end
    memory[("memory/<br/>Markdown, git")]
    subgraph game["Baldur's Gate 3"]
        mod["BG3AI mod (Lua)<br/>via the Script Extender"]
        shot["screenshots"]
        input["mouse and keys"]
    end

    matrix -- "one run per job" --> runner
    ui -- "start, stop, resume" --> runner
    runner -- "launches, recovers" --> game
    runner -- "starts sessions" --> client
    client -- "MCP tools" --> bridge
    bridge -- "Lua over TCP" --> mod
    bridge -- "screenshots" --> shot
    bridge -- "mouse and keys" --> input
    bridge -- "memory tools" --> memory
```

The agent's only tools are the bg3 server's: game tools, its memory, the start and end of a session, and a
rate-limited [bg3.wiki](https://bg3.wiki) lookup. The runner drives Claude Code by default. Codex CLI, Gemini CLI and
pi are the other clients. pi talks to any OpenAI-compatible endpoint, such as OpenRouter or DeepSeek, and it is the
client every model on the benchmark's ranked track plays through.

The repo is one [uv](https://docs.astral.sh/uv/) workspace with three packages. The benchmark and the app use the
harness and never each other. CI checks that.

| Package | What it is | Where |
|---|---|---|
| Harness (`bg3-agent-harness`, `bg3ai-bridge`) | the mod, the bg3 MCP server, game launch and recovery, the clients, the rules text | `mod/`, `bridge/`, `runner/`, `packages/harness/` |
| Benchmark (`bg3bench`) | scenarios, graders, statistics, the matrix runner, submissions | `packages/bench/` ([README](packages/bench/README.md)) |
| Playthrough app (`bg3play`) | plays the whole game for people to watch | `packages/playthrough/` ([APP.md](docs/APP.md)) |

## See it play

These are screenshots the agent took for itself with its screenshot tool, at the size it saw them.

| | |
|---|---|
| ![The burning inn at Waukeen's Rest](docs/img/play-act1-waukeens-rest.jpg) | ![The paladin on the Ravaged Beach](docs/img/bench-crash-site-start.jpg) |
| claude-run-2 (Opus 5.5 through Claude Code), 2026-10-10: the burning inn at Waukeen's Rest in Act 1. | Benchmark, `crash_site_grove` (Opus 5.5, 2026-10-25): the half-orc paladin on the Ravaged Beach, 40 seconds into a run whose goal is the Emerald Grove. |
| ![Lae'zel in the tieflings' cage, with dialogue options](docs/img/bench-act1-laezel.jpg) | ![Gale's level-up screen](docs/img/play-act1-level-up.jpg) |
| Benchmark, `act1_level_3` (Opus 5.5, 2026-10-25): Lae'zel caged by tieflings. The agent reads the options and picks one with a skill check. | claude-run-2, 2026-10-10: Gale reaches level 4, and the agent picks his new spells on the game's own level-up screens. |

![Goblins attacking the party on the windmill's roof](docs/img/bench-act1-windmill-fight.jpg)

<sub>Benchmark, `fight_act1_windmill` (Opus 5.5, 2026-10-25), 2.6 minutes in, with goblins shooting at the party on
the roof. The agent: "A second Booyahg showed up, greased our roof, and is shooting us from hiding."</sub>

## What it has done

claude-run-2 played the whole game, from a new game to the epilogue. The harness was fixed and improved while it
ran, so it shows that the game can be finished this way. It is not a controlled measurement.

| | claude-run-2 (full game) | Nautiloid series (opening chapter) |
|---|---|---|
| Goal | new game to the epilogue | new game until the party escapes the Nautiloid |
| Dates | 2026-10-09 to 2026-10-18 | 2026-10-13, 2026-10-16/17, 2026-10-17 |
| Result | reached the epilogue | 9 of 9 runs reached the goal |
| Sessions | 96 numbered (99 with crash restarts) | 3 series of 3 runs |
| Play time | 38.9 hours | 9 to 13 minutes of wall time per run |
| Model cost | $711, memory keeper included | mean per run: $4.34 in the first series, $3.30 in the second, $1.46 in the third |
| Tool calls | 20,809 | |
| Fights | 149 recorded by the harness, 91 of them with a reload | |
| Model | Claude Opus 5.5, medium effort | Claude Opus 5.5 |
| Difficulty | Explorer | Explorer |

Both used the harness from before the reorganisation that became `main` on 2026-10-22. Fights are the harness's own
records, one per fight, graded when it ends. Benchmark results are on the
[bench site](https://benchmark.bogdantruta.com); [docs/BENCHMARK.md](docs/BENCHMARK.md) is the protocol.

## Fair play

The agent receives only what a player could see on screen at that moment, or remember having seen. General game
knowledge is allowed, the way a player who has read the wiki has it.

- Entities are reported only when a party member perceives them, using the engine's own sight checks. Hidden
  creatures, undiscovered traps and secret doors stay hidden until the game reveals them.
- Output is built from fields the game's UI shows. Disguised names stay disguised, and story flags and internal ids
  never appear.
- Containers show their contents only while the loot window is open. Targets must be perceivable, and cheat calls
  (teleport, add gold, set flags) are blocked.
- The agent has no shell and no web access apart from the wiki tool. Its memory tools reach only its own memory
  folder.

Every session gets an automatic audit of what the agent was shown. [docs/FAIRNESS.md](docs/FAIRNESS.md) has the
enforcement layers, the audit and the judgment calls.

## Limits

- claude-run-2 and the Nautiloid series played on Explorer, the easiest difficulty, and many fights were won only
  after reloading.
- About 12% of tool calls in claude-run-2 returned a failure or a refusal. The agent usually recovered, at a cost in
  time.
- Until 2026-10-17 a harness bug let the agent cast spells its characters had not prepared. It is fixed, but
  claude-run-2 had that advantage before then.
- Until 2026-11-03 attacks and saving throws the harness cast never rolled: the party's attacks couldn't miss, and its
  save spells always landed. claude-run-2 and the Nautiloid series played with that. The results above, on bench-v0.11,
  were played after the fix.
- Claude through Claude Code is the only client that has played the full game. The Codex and Gemini clients are
  tested offline against stubs only.
- The agent text was tuned on Claude's failures. It is now split into neutral rules and optional coaching.
  [docs/BENCHMARK-BIAS.md](docs/BENCHMARK-BIAS.md) lists where the old text favoured Claude.
- Windows is experimental. Whole bench runs have been played, packed and uploaded from Windows in our tests, but no
  parity test against Linux has been run, so the bench site marks a Windows run "parity not checked".
- The bench site lists community runs as "community, not verified" until an admin checks one by hand
  ([packages/bench/docs/SUBMIT.md](packages/bench/docs/SUBMIT.md)).
- The questions in [docs/LAUNCH-GATE.md](docs/LAUNCH-GATE.md), including Larian's terms on generative AI and sharing
  start saves, are not marked settled there.
- Things break when the game updates. [docs/GAME-UPDATES.md](docs/GAME-UPDATES.md) is the procedure for a new build.

## Documentation

| Doc | What it covers |
|---|---|
| [SETUP.md](docs/SETUP.md) | setting up a Linux machine: the game, the builds, the doctor, the first launch |
| [WINDOWS.md](docs/WINDOWS.md) | Windows: from zero to a submitted run, and what differs from Linux |
| [QUICKSTART.md](docs/QUICKSTART.md) | your own model through pi, the benchmark panel, your own MCP client |
| [SUBMIT.md](packages/bench/docs/SUBMIT.md) | submitting a benchmark run to the bench site |
| [SUBMIT-ARENA.md](docs/SUBMIT-ARENA.md) | playing and submitting community arena matches |
| [BENCHMARK.md](docs/BENCHMARK.md) | the benchmark protocol |
| [APP.md](docs/APP.md) | the playthrough app: screens, flags, settings, recording |
| [MCP-SERVER.md](docs/MCP-SERVER.md) | the bg3 MCP server on its own: settings, rules, tool groups |
| [FAIRNESS.md](docs/FAIRNESS.md) | what the agent may see and how that is enforced |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md), [PROTOCOL.md](docs/PROTOCOL.md) | the design, and the contract between the mod and the bridge |
| [GAME-UPDATES.md](docs/GAME-UPDATES.md) | the pinned game build, and how to move to a new one |
| [LAUNCH-GATE.md](docs/LAUNCH-GATE.md) | open questions: Larian's terms, publishing start saves |
| [CHANGELOG.md](CHANGELOG.md) | versions and benchmark tags |

## Contributing

Bug reports, fixes, new scenarios and runs with other clients are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers
the offline tests (none of them needs the game or an API key), the code style and the fairness rule for any change
to what the agent sees. Report security issues as [SECURITY.md](SECURITY.md) describes. To cite this project, see
[CITATION.cff](CITATION.cff).

## Credits

- [bg3le](https://github.com/lenonk/bg3le) by lenonk (MIT), the native Linux port of
  [Norbyte's Script Extender](https://github.com/Norbyte/bg3se). It is a git submodule in `third_party/bg3le`.
- [bg3.wiki](https://bg3.wiki), the wiki the agent can look things up in.
- Baldur's Gate 3 is made and owned by Larian Studios. This project is not affiliated with Larian. The screenshots in
  `docs/img/` are from the game; nothing else from it is included, and you need your own copy on Steam.

## License

MIT, see [LICENSE](LICENSE). `third_party/bg3le` keeps its own MIT license.
