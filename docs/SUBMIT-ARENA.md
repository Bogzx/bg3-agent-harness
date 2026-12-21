# Playing and submitting community arena matches

The community arena is a separate part of the BG3 Bench site: matches played and submitted by other people, rated
among themselves. Its ratings are separate from ours and not verified. They never go into our arena results, and the
community arena has no places, no medals and no link from our tables.

This page is for someone who wants to play a pairing and submit it. To submit a single bench run instead, read
[packages/bench/docs/SUBMIT.md](../packages/bench/docs/SUBMIT.md). How our own arena results are computed is in
[ARENA-RESULTS.md](ARENA-RESULTS.md).

Read this guide here on GitHub, on the main branch, also when you play from the release's tag: a tag checkout holds
the guide as it was on the day of the tag, and it can be out of date.

A community arena match is the 4 vs 4 fight `builds-l5-4v4-v1`: two parties of the same four level 5 builds, at most
20 rounds and 60 minutes, 90 seconds of model time per turn. Two models play it against each other through pi, one
on each side. You run both sides on your own machine and your own API keys, and you pay for both.

The release file is
[packages/bench/releases/arena/community-arena-v3.json](../packages/bench/releases/arena/community-arena-v3.json). It
fixes the arena, the code and mod pins, the listed players and the seeds; any other pi model can play too (see
[Players](#players)). The money cap is yours: you give each side's cap
when you play (see [Money](#money)). Its pins are bench-v0.13.2's: the game build Patch 8 Hotfix 11 (Steam buildid
27290467), the build Steam installs, with bench-v0.13's bg3le and mod and bench-v0.13.2's code. The arena, the
players, the seeds and the start save are community-arena-v1's and v2's.

community-arena-v2 is the same arena with a fixed cap of $0.60 per match for both sides together, on bench-v0.13's
first code pin. It takes no new pairings once v3 opens. Its release file stays in the repo as released, and
`bg3bench submit` still checks a v2 pairing played from its tag against it.

community-arena-v1 played the same arena on bench-v0.12's pins, Patch 8 Hotfix 10 (Steam buildid 25605617). Its
release file stays in the repo as released. A v1 pairing played from its tag is still checked against v1 by
`bg3bench submit` on `main`, which reads the release a pairing was played under from its `pairing.json`, for as long
as the site takes v1 matches. To play v1 again you need Hotfix 10 from `download_depot`
([GAME-UPDATES.md](GAME-UPDATES.md#getting-the-pinned-build-with-download_depot)), with the depot ids of the 25605617
rows.

Play from the release's tag: `git checkout community-arena-v3` in your clone. The checks compare the code you played
with against the release's code pin (R05), and `main`'s code can move on after the tag. `bg3bench arena` checks this
before the first ticket: from any other code it refuses the pairing and tells you to check out the tag.

On Linux, a match counts only when it was played with the release's exact bg3le binary: R05 also compares the bg3le
sha256 the match recorded with the release's pin. From community-arena-v2 on, as from bench-v0.13 on, a bg3le you
build with `tools/build_bg3le.sh` at the release's tag is the release's binary
([SETUP.md](SETUP.md#which-bg3le-a-counted-run-needs)). community-arena-v1's build is not reproducible: a bg3le you
build yourself for it has another sha256, even from the same sources, and a prebuilt of its binary is not published,
so a Linux match of community-arena-v1 can't count. `bg3bench arena` from the v2 tag on refuses a pairing on a bg3le off
the pin before the first ticket; v1's tag doesn't check it, and there `bg3bench submit` refuses the matches after they
were played and paid for. A Windows match is pinned by the Script Extender digest instead.

Save the repo's `.env` as UTF-8 (Windows PowerShell 5.1's `>` and `>>` write UTF-16). `bg3bench arena` from the v2
tag on refuses a file in another encoding before the first ticket; community-arena-v1's tag reads it only after match
1 has taken its ticket, and doesn't refuse it.

## Pairings

You play a pairing: two matches on the same seed with the sides swapped. The first profile you name plays side A in
match 1 and side B in match 2. The site draws the seed when match 1 takes its ticket (one of 100 seeds, 2026 to
2125), and match 2 gets the same seed. A pairing of a player with itself is listed but never rated.

A pairing counts only when both of its ticketed matches are submitted and valid; a submitter who leaves a started
arena ticket unsubmitted after it expires is left out of the community ratings. A match's ticket expires 2 hours after
the site issues it (the fight's 60-minute cap plus an hour), and you then have 48 more hours to submit it: a started
ticket still unsubmitted 48 hours after it expired leaves you out, with all your pairings.

So submit every match that took a ticket, also a match that ended invalid. An invalid match (a side faulted, went over
the money cap, the harness failed) is accepted with its grade, and its pairing is listed but not counted. If match 1
ends invalid or crashes, `bg3bench arena` doesn't play match 2. A rerun is a new pairing with new tickets.

### If you stop between matches

If `bg3bench arena` stops after match 1 and before match 2 has played (the site refuses match 2's ticket, or you stop
the command in between), match 2 can't be played later: running `bg3bench arena` again with the same `--out` refuses,
because that folder holds a pairing already, and nothing else plays match 2 of that pairing. The pairing can't count,
and the money match 1 spent is spent. Submit match 1 anyway, by its own folder: `uv run bg3bench submit
runtime/sessions/my-pairing~m1`, then the same command with `--video <URL>`. To play again, start a new pairing with
another `--out`; it takes new tickets and a new seed. A stop while a match is playing is a crashed match (below).

## Players

A player is a client and a model, written `pi/<model>` (the site shows it as `<model> · pi`). The release allows
these, each with one profile file whose digest it pins:

| player | profile |
| --- | --- |
| `pi/claude-haiku-5-5` | `profiles/claude-haiku-5-5.toml` |
| `pi/claude-opus-5-5` | `profiles/claude-opus-5-5.toml` |
| `pi/claude-sonnet-5-5` | `profiles/claude-sonnet-5-5.toml` |
| `pi/deepseek-flash` | `profiles/deepseek-flash.toml` |
| `pi/deepseek-v4-pro` | `profiles/deepseek-v4-pro.toml` |

The arena allows `pi/deepseek-v4-pro` without it being a verified bench profile: it has never played a bench run.
Tested with it in the community arena: one pairing, against `pi/deepseek-flash`, on Windows, on 2026-12-05 (see "What
ran on Windows" below).

`deepseek-flash` and `deepseek-v4-pro` are DeepSeek's API names, and DeepSeek updates the models behind them. On
2026-12-21 they gave V4.1-Flash-1214 (since 2026-12-14; before that V4.1-Flash-1017) and V4-Pro-0813
([DeepSeek's change log](https://api-docs.deepseek.com/updates)). A match records only the API name.

Any other pi model can play too, with your own profile file for it: the player is `pi/<model>` with the model your
profile names, and its profile's digest goes to the site with each ticket instead of being compared with the
release. Such a side is served the same prompt and tools as the listed players, its client log must name its model
(the site's checks flag a match whose log names another model, or has no log, and don't count its pairing), and it
plays with `--allow-unverified` when its profile isn't verified. A listed player's profile that was edited, or any side
served another prompt or other tools than the release names, is refused before the match starts, and again when the
match is packed. The example `profiles/deepseek-v4.1-flash-pi.toml` plays DeepSeek V4.1 Flash through OpenRouter, which
refuses DeepSeek's endpoint if your account excludes providers that may train on prompts
(openrouter.ai/settings/privacy).

## Money

You pay for both sides, and you set the cap. The `--cap X Y` option of `bg3bench arena` gives each side's cap in US
dollars, X for the first profile of `--pair` and Y for the second; without `--cap`, it asks for each side in a terminal,
and Enter takes the suggestion. For a model whose cost we measured in our bench-v0.11 runs, a side's cap is at least
its suggestion, the lowest cap allowed: a lower one is refused, so a cap can't choose which matches count. `none` on a
side stops the match only at your budget file: each match then gets half of what `runtime/budget.json` has left when
the pairing starts, which must still reach those lowest caps.

| Player | Suggested cap per side |
| --- | --- |
| `pi/claude-haiku-5-5` | $1.00 |
| `pi/claude-opus-5-5` | $3.00 |
| `pi/claude-sonnet-5-5` | $1.10 |
| `pi/deepseek-flash` | $0.50 |
| `pi/deepseek-v4-pro` | $1.00 |

The suggestions are twice what our arena tournament capped each model's side at (`pi/deepseek-v4-pro`: twice v2's
estimate, never measured, so it is not a lower limit). Any other model's suggestion is the arena's 60 minutes times 3
times its highest cost per minute in our bench-v0.11 runs (`packages/bench/cost_rates.json`), a lower limit too; for a
model we never ran, 3 times the dearest token mix per minute we measured, at your profile's prices, and not a lower
limit. A profile priced all zero gets no suggestion, and Enter takes `none`. What is enforced is the match's cap: the two sides' caps together, for both sides. The
game runner gets it as one cap per match, so one side can spend more than its own share, and a match whose two sides
reach it ends invalid (`over_budget`): its pairing is listed but never rated, and the money it spent is gone. Both
matches of a pairing have the same cap, and it goes to the site with each match's ticket. The cost is read after
each reply, so a match can pass its cap by one in-flight reply per side before it ends `over_budget`. The checks
reject a match whose two sides cost more than its ticket's cap and that didn't end `over_budget`.

Past costs per side, from our bench-v0.11 arena tournament at L5 on this fight (the
[arena page](https://benchmark.bogdantruta.com/arena) has the tournament and its known issues). They come from a past
tournament with the code and prices of then, so they are not an estimate or a promise for this release:

- `pi/claude-opus-5-5`: its 54 sides in division A cost $29.64 together, $0.55 a side on average.
- `pi/claude-haiku-5-5` and `pi/claude-sonnet-5-5`: their 112 sides in division B cost $17.09 together, $0.15 a side
  on average. One Sonnet side, in playoff repeat 5 match 1, cost $0.5563.
- `pi/deepseek-flash` and `pi/deepseek-v4-pro`: no published cost per side from that tournament, which
  `pi/deepseek-v4-pro` didn't play in. Our one community arena pairing of the two is under "What ran on Windows".

A side that costs money needs a global budget file, `runtime/budget.json`, with both matches' caps left: for
`pi/deepseek-flash` against `pi/deepseek-v4-pro` at the suggestions, a match's cap is $1.50 and a pairing needs $3.00,
for example `{"cap": 3.00, "spent": 0}` (a fresh clone has no `runtime` folder: make it first with `mkdir runtime`).
Without it, `bg3bench arena` refuses before it takes a ticket.

## Before you start

- The game and this repo, set up as [docs/SETUP.md](SETUP.md) (Linux) or [docs/WINDOWS.md](WINDOWS.md) (Windows)
  describes, with `ffmpeg` on your PATH. Run the commands below from the repo root as they are written: `uv run` runs
  each one in the repo's environment.
- pi, the client every player runs through, with Node.js 22.19 or newer: from the repo's folder run `cd tools/pi`, then
  `npm ci --ignore-scripts`, then `cd ../..` to go back; the same in bash, cmd and PowerShell, except that in Windows
  PowerShell you type `npm.cmd` instead of `npm`, since its default policy refuses to run `npm.ps1`. If `npm ci` ends by
  counting vulnerabilities and suggesting `npm audit fix --force`, don't run that: it replaces the versions that
  `package-lock.json` pins.
- The API key of each model you pick, in the repo's `.env` or in the environment, under the name its profile reads:

  | players | variable |
  | --- | --- |
  | `pi/claude-haiku-5-5`, `pi/claude-sonnet-5-5`, `pi/claude-opus-5-5` | `BG3AI_ANTHROPIC_API_KEY` |
  | `pi/deepseek-flash`, `pi/deepseek-v4-pro` | `DEEPSEEK_API_KEY` |
- Log in to the site once with `uv run bg3bench login --site https://benchmark.bogdantruta.com`, as step 1 of
  [packages/bench/docs/SUBMIT.md](../packages/bench/docs/SUBMIT.md) describes. A community match can't play without a
  ticket, so `bg3bench arena` refuses when you aren't logged in or the site refuses the ticket.
- The arena's start save, `Tav-34221263934__SCN-crash_site_grove.zip`, from the site's community arena page. Install it
  with `uv run bg3bench saves install <the zip>`, which checks its size and sha256 against the release file and never
  overwrites a save folder that is already there.
- A YouTube account, verified by phone if a match runs longer than 15 minutes. Each match gets its own video.

## Playing and submitting a pairing

1. Play it: `uv run bg3bench arena --pair profiles/deepseek-flash.toml profiles/deepseek-v4-pro.toml --cap 0.50 1.00
   --out my-pairing`.
   Each match takes its own ticket before the game starts and reports a heartbeat to the site while it plays, as a
   ticketed bench run does. The pairing's folder is `runtime/sessions/my-pairing/`; the two matches are
   `runtime/sessions/my-pairing~m1/` and `runtime/sessions/my-pairing~m2/`.
2. Render the videos: `uv run bg3bench submit runtime/sessions/my-pairing`. For each match it packs and checks a bundle,
   renders the evidence video, and prints the video's path with the exact title and description to use. The title
   carries the match ticket's video code.
3. Upload each video to your own YouTube channel, unlisted or public, with embedding allowed. Run in a terminal,
   `bg3bench submit` on `main` helps with this after each match's render: it opens YouTube's upload page in your browser
   (once) and the folder that holds the match's video, puts the match's title on the clipboard (with wl-copy, xclip or
   xsel on Linux, clip.exe on Windows; it says which, or that it found none and you type the printed title), and asks
   for that video's URL, match 1 first, then match 2; it checks and sends the pasted ones after its last question. If
   one of those can't open, it says so in one line and carries on. Press Enter without a URL to stop there and send by
   hand with step 4. `--no-open` skips the browser, the folder and the questions; so does running it from a script. The
   code at the release's tag only prints the title and description and takes the URLs with `--video`.
4. Send both: paste each URL when the command asks, or run `uv run bg3bench submit runtime/sessions/my-pairing --video
   m1=<match 1's YouTube URL> --video m2=<match 2's YouTube URL>`. On `main`, it first checks each video link on YouTube
   the way the site will: the video exists, can be embedded, and its title contains the match ticket's video code. The
   site rejects a match whose video fails that check, so nothing of that match is uploaded: the command says what is
   wrong and what to change on YouTube (the title, the visibility, or embedding); fix it and run the command again
   (after pasted URLs, with the `--video` values the error names: one for each match not sent yet). `--send-anyway`
   uploads it anyway and says that the site will reject it. If YouTube can't be reached or gives an answer the command
   doesn't expect, it says the link could not be checked and goes on; the site checks it after the upload. It checks
   each bundle again, lists every file that will leave your machine, uploads each match as its own submission and prints
   its id. `--dry-run` does all of that without uploading. To send one match, pass its own folder and one URL: `uv run
   bg3bench submit runtime/sessions/my-pairing~m1 --video <URL>`.

Running the same `bg3bench submit` command again shows the submissions' status, or picks up where it stopped.
`--repack` packs a match and renders its video again. On `main`, when the site's check of a match ends in error (for
example, YouTube didn't answer its video lookup), running the command again uploads that match again, and its record
keeps the earlier submission's id; a match in any other status is never sent again.

A match that crashed (the game runner stopped without writing `arena.json`) is still submitted, without a video:
`bg3bench submit` packs the lines its ticket's end counted, checks them against that end, and uploads the bundle
without asking for `--video`. It counts as invalid (`harness_failure`), its pairing isn't counted, and the site counts
it with the matches where a side faulted.

## What leaves your machine

- When a match starts, the site gets your account, the two players and their profile digests. While it plays, the site
  gets a heartbeat every minute: line counts and hashes of the match's record files (`facts.jsonl`, `rolls.jsonl`,
  `A.events.jsonl`, `B.events.jsonl`), no text from them. At the end it gets whether the match was valid and, if not,
  a reason from a fixed list.
- When you submit, the site gets one bundle per match, `bundle.tar.gz`, with flat files: `bundle.json`, `arena.json`,
  `facts.jsonl`, `rolls.jsonl`, `A.events.jsonl`, `B.events.jsonl` (each side's tool calls and replies, without
  hidden reasoning), `grade.json` and the video's timing file `render.json`. Home folders, e-mail addresses, Steam IDs,
  things shaped like API keys and every value in your `.env` are replaced before packing. The raw client logs, each
  side's config folder (it holds the client's auth file), the recording, your saves and the ticket files are never
  included. The video goes to YouTube, not to the site. A crashed match's bundle has only `bundle.json` and the
  record files its ticket's end counted: no `arena.json`, `grade.json`, `render.json` or video.
- To check a video link before the upload, `bg3bench submit` on `main` sends only the video's URL to YouTube (its
  public oEmbed page).

The site grades each match again from its facts and rolls and keeps its own grade, not `grade.json`.

## What the checks can't stop

Both sides are run by the same person, so a side can be made to lose on purpose. The model behind a name is declared,
and checked only against the model ids in the logs. Several accounts can collude. A submitter can end a match early by
making a side fail; such pairings are listed but not rated.

## Windows

`bg3bench arena` plays through the same runner, paths, recorder and pins a Windows bench run uses. community-arena-v3
and v2 list bench-v0.13's Windows pins (Hotfix 11 and its Script Extender 33.0.0.0, measured on a Windows 11 PC on
2026-12-16, parity unchecked), and community-arena-v1 lists Windows pins for Hotfix 10. A Windows match is checked
against the pins of the release it was played on. The release's code starts pi on Windows.

The first community arena pairing with model players was played on Windows, as our own test on our test site (DeepSeek
V4.1 Flash 1017 against DeepSeek V4 Pro 0813, 2026-12-05, community-arena-v1). A community-arena-v2 pairing of the same
two players, by then on V4.1 Flash 1214, was played on Linux on 2026-12-16. Our own arena's matches were played on
Linux.

What ran on Windows, from community-arena-v1's tag against our test site:

- One pairing with model players, `pi/deepseek-flash` against `pi/deepseek-v4-pro`. Both matches were valid, rendered,
  submitted and accepted by the site's checks, and the pairing was listed and rated. Match 1 cost $0.2506 and match 2
  $0.2290, both sides together.
- One plumbing pairing with scripted sides (`--plumbing`), with the tag's code. Its match 1 was played, rendered,
  submitted and accepted; its match 2 wasn't played, since that code stops a pairing after an invalid match 1.

A scripted match always ends invalid, by design. `bg3bench arena` on `main` plays both matches of a plumbing pairing;
the code at the release's tag `community-arena-v1` stops it after match 1, as after any invalid match 1. The site takes
plumbing pairings only on our test site, lists them as plumbing tests and never counts them.

The YouTube step was not tested: every match was sent with one stand-in video link, and the test site doesn't run the
checks on the video's length and title.

The rest of `bg3bench arena` was tested offline, with fake sites and copies of matches played before. Those offline
tests also run in CI's Windows job.
