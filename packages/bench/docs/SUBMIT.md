# Submitting a run to the BG3 Bench site

bench-v0.13 is the current community suite, open on the bench site since 2026-12-16. bench-v0.12 takes no new runs.
The site takes runs only of suites that use tickets (see "Tickets" below), and bench-v0.11 doesn't, so the submit
command refuses its runs. bench-v0.13 has the same scenarios and grading as bench-v0.12, played on a newer game build
(Patch 8 Hotfix 11) with a newer harness, so its results are not directly comparable with bench-v0.12's. Its start
saves were not loaded on Hotfix 11 before the release ([GAME-UPDATES.md](../../../docs/GAME-UPDATES.md) lists which
checks it was released with). `fight_act1_windmill`'s has been since: a run of it passed the start check on
2026-12-16. The site rejects a run whose start differs from the one the release recorded for its scenario (party,
gold, region, area, difficulty: check X01), and those were recorded on Hotfix 10: if Hotfix 11 changed one of them for
a save, every run of that scenario is rejected. A save that starts right but plays differently is not caught by that
check.

You play a bench run on your own machine, with the model you want to benchmark, and send it to the site ("The model
you benchmark" below says which models and how). A run that passes shows on the board after the
site's checks have run, marked "community, not verified". A community run the admin checks by hand is marked verified
and counts in its model's numbers, but gets no place: places come only from the release's ranking of our own runs. The
submitter doesn't need to do anything for it: the admin decides which runs to check.

How a run is scored and which runs count is in [docs/BENCHMARK.md](../../../docs/BENCHMARK.md). To play the
community arena instead, where two models fight each other, read [docs/SUBMIT-ARENA.md](../../../docs/SUBMIT-ARENA.md).

Read this guide here on GitHub, on the main branch, also when you play from a tag: a tag checkout holds the guide as
it was on the day of the tag, and it can be out of date.

## The easy way: uv run bg3bench start

Once the repo is cloned and `uv sync` has run in it ([docs/SETUP.md](../../../docs/SETUP.md) on Linux,
[docs/WINDOWS.md](../../../docs/WINDOWS.md) on Windows), run `uv run bg3bench start` from the repo's folder, on main:
the tags bench-v0.13.2 and bench-v0.13.1 have it too, the older tag bench-v0.13 doesn't. A run played from main counts
for bench-v0.13 while main's code digest is the release's (3da82e58). It works the same in a Linux terminal, cmd and
PowerShell, and walks you through this guide one screen at a time:

- It runs the doctor's checks and shows each one that fails with its fix. It offers to install pi.
- You pick the model to benchmark, from the verified pi profiles, then the scenario and the run's max_cost. If the
  profile's API key is missing, you paste it. It goes into the repo's `.env` and isn't shown.
- It writes `runtime/budget.json` if there is none.
- It downloads the scenario's start save from the site and installs it, after checking it against
  `packages/bench/saves.json`.
- It logs you in to the site, as step 1 below does.
- It shows the run's plan (step 2's `bench plan`) and asks before anything is spent.
- It plays the run, with the recording on.
- It runs the submit command of steps 3 and 4 on the run, which helps you upload the video and send it.

You can stop it at any step. Run it again and it goes on from what this computer already has. It doesn't install the
game, bg3le or the Script Extender: the checks name what is missing and how to get it. The run it plays is written to
`runtime/start/start-<n>.toml`, so its run id starts with `start-<n>`. The rest of this guide covers the same steps
by hand.

## Before you start

- The game and this repo, set up as [docs/SETUP.md](../../../docs/SETUP.md) (Linux) or
  [docs/WINDOWS.md](../../../docs/WINDOWS.md) (Windows) describes, with `ffmpeg` on your PATH (it renders the evidence
  video). Run the commands below from the repo root as they are written: `uv run` runs each one in the repo's
  environment, whether or not its `.venv` is active.
- The site is at https://benchmark.bogdantruta.com. The commands below are written out with that address.
- The start saves. The scenarios start from saves this repo doesn't ship. Download them from the site's /submit page.
  Each zip holds one folder named after the save, `<Name>-<n>__SCN-<scenario>`. `uv run bg3bench saves install <zips or
  their folder>` puts them in the game's Story save folder: it checks each zip's size and sha256 against
  `packages/bench/saves.json` and never overwrites a folder that is already there. To do it by hand, unzip each zip so
  that its folder sits directly in the Story folder:
  - Linux: `~/.local/share/Larian Studios/Baldur's Gate 3/PlayerProfiles/Public/Savegames/Story`
  - Windows: `%LOCALAPPDATA%\Larian Studios\Baldur's Gate 3\PlayerProfiles\Public\Savegames\Story`

  `BG3AI_SAVE_DIR` names another folder. Keep one copy of each save: on Windows the run refuses a start save that has
  an identical copy in another save folder, and if Steam Cloud holds such a copy, the game puts it back each time it
  starts. One bench-v0.13 scenario, `fight_act2_house_of_healing`, has no start save yet, so it can't be played.
  Another, `fight_act2_ketheric`, has a start save, but its scenario file marks it not ready, so a matrix gives it no
  run (`bench plan` lists it as skipped).
- A GitHub account at least 30 days old, to sign in to the site. The site's /submit page shows the minimum age it
  asks for.
- Linux or Windows. We have played whole bench runs on Windows: on 2026-12-04 and 2026-12-05 two runs of bench-v0.12's
  community matrix, packed and uploaded to a test copy of the site with the submit command
  ([docs/WINDOWS.md](../../../docs/WINDOWS.md) says what was checked). On 2026-12-16 a run of bench-v0.13's
  `community-v013.toml` played on Windows to a valid pass ($0.08), and a community-arena-v2 pairing played two valid
  matches; the submit command packed and checked both. No parity test against Linux has been run, so a Windows run
  carries the `parity_unchecked` flag ("parity not checked"). bench-v0.13's release has Windows pins, measured on Hotfix
  11 with the Script Extender 33.0.0.0 ([docs/GAME-UPDATES.md](../../../docs/GAME-UPDATES.md)).
- On Linux, the release's exact bg3le binary: the site rejects a run that recorded another bg3le sha256 (P02). On
  main, `uv run python tools/bg3le_prebuilt.py fetch` downloads that binary, and from bench-v0.13 on
  `tools/build_bg3le.sh` at the release's tag builds it
  ([docs/SETUP.md](../../../docs/SETUP.md#which-bg3le-a-counted-run-needs) says on which machines this was checked).
  A bg3le built from other code, or for bench-v0.12, has another sha256: it plays and is fine for local runs, but its
  runs are rejected on submit. On a logged-in machine,
  `uv run python runner/play.py bench run` from bench-v0.12.4 on refuses such a run before its first
  ticket; with `--local` it plays it as a local run.
- A YouTube account. The video goes on your own channel. YouTube lets an account upload videos longer than 15
  minutes only after it is verified by phone ([YouTube's help page](https://support.google.com/youtube/answer/71673)).
  Most bench runs are longer than that, so verify the account before your first run.

## The model you benchmark

A run plays one model through one profile, a file under [profiles/](../../../profiles) that names the client, the model,
its reasoning effort and, for pi, the endpoint and the name of the variable that holds its API key. You pick the
profile. The ready matrix of step 2, `community-v013.toml`, plays `profiles/deepseek-flash.toml` (DeepSeek V4.1 Flash),
the cheapest verified pi profile with a billed cost, so it is the cheapest way to go through the whole procedure once.
It is an example: you need a DeepSeek key only to play that file.

What bench-v0.13 takes:

- Runs through pi. A profile whose client is Claude Code (`client = "claude"`) plays its own prompt file, not the
  condition's, so its run is a pilot, and the submit command refuses a pilot run. The Codex CLI profile
  (`codex.toml`) has passed offline checks only, and the Gemini CLI one is not supported.
- Any model. bench-v0.13's release pins no profile files (the community arena's release does:
  [SUBMIT-ARENA.md](../../../docs/SUBMIT-ARENA.md)), and the site reads the model from the client's own log
  ("What leaves your machine" below). A model the site hasn't seen yet gets its own row on the board, under the model
  id that log names.

The pi profiles in this repo, and the variable each one reads its key from (in the repo's `.env` or the environment):

- verified: `deepseek-flash.toml`, DeepSeek V4.1 Flash on DeepSeek's API, `DEEPSEEK_API_KEY`. DeepSeek updates the model
  behind that name: V4.1-Flash-1214 since 2026-12-14, V4.1-Flash-1017 before, which our bench-v0.11 and arena results
  played ([DeepSeek's change log](https://api-docs.deepseek.com/updates));
- verified: `claude-haiku-5-5.toml`, `claude-sonnet-5-5.toml` and `claude-opus-5-5.toml`, Claude Haiku, Sonnet and
  Opus 5.5 on Anthropic's API, `BG3AI_ANTHROPIC_API_KEY`;
- offline: `deepseek-v4-pro.toml`, DeepSeek V4 Pro (V4-Pro-0813 on 2026-12-21) on DeepSeek's API, `DEEPSEEK_API_KEY`;
- offline: `deepseek-v4.1-flash-pi.toml` and `opus-5.5-pi.toml`, DeepSeek V4.1 Flash and Claude Opus 5.5 through
  OpenRouter, `OPENROUTER_API_KEY`. OpenRouter refuses DeepSeek's endpoint if your account excludes providers that
  may train on prompts (openrouter.ai/settings/privacy); if yours does, use `deepseek-flash.toml` with a DeepSeek key
  instead;
- offline: `gpt-6-astra-pi.toml`, `gpt-6-luna-pi.toml` and `gpt-6.1-sol-pi.toml`, GPT-6 Astra, GPT-6 Luna and
  GPT-6.1 Sol, no key: they use the Codex CLI's ChatGPT login ([profiles/README.md](../../../profiles/README.md)).

Status is the profile's `status` line. Verified profiles have played the game live; an offline one has passed only the
offline checks, and a matrix plays it only when the matrix file sets `allow_unverified = true`. The three GPT-6 profiles
are the exception: they say offline but played bench-v0.11 live, through matrices that set `allow_unverified`. `submit`
doesn't look at the status. For a model with no profile here, write one: copy a pi profile and change the model, as
[QUICKSTART.md](../../../docs/QUICKSTART.md#1-a-profile) shows for any OpenAI-compatible endpoint (OpenRouter, the
model's own API, or yours), and put its key in `.env` under the name its `api_key_env` gives.

Then make a matrix for it. Copy `packages/bench/matrices/community-v013.toml` to a file of your own, for example
`packages/bench/matrices/my-model.toml`, and change:

- `models`: your profile, for example `["profiles/my-model.toml"]`;
- `allow_unverified = true` if the profile's status is offline;
- `max_cost` under `[budget]`: the run's cap in US dollars.

A run stops when its cost reaches its cap, and its local grade is a fail (`over_budget`,
[docs/BENCHMARK.md](../../../docs/BENCHMARK.md)). On the site, such a run isn't counted, neither a pass nor a fail,
when its model is one bench-v0.11 measured and its cost reached the suggested cap; below it, or for a model we
never measured, it counts as a fail. So pick a cap that covers the whole scenario. `fight_act1_windmill`
gives the agent at most one hour. The file's comment shows how its $1.40 was found: 60 minutes, times deepseek-flash's
highest measured cost per minute, times 1.5, rounded up to the next $0.10, then doubled. Do the same with your model's
cost per minute. `uv run bg3bench start` does it for you where no matrix caps your model on that scenario: the
scenario's minutes times 3 times the model's highest cost per minute in our bench-v0.11 runs
(`packages/bench/cost_rates.json`), or, for a model we never ran, times the dearest token mix per minute we measured at
your profile's prices. Only a measured model's suggestion is also the lowest cap it takes; a profile priced all zero
gets no suggestion. `max_cost = { <scenario> = "none" }` instead stops the run only at what `runtime/budget.json` has
left when it starts. If you don't know it, play the model once first as a local run: add `--local` to step 2's
`play.py bench run` command, and the run takes no ticket and can't be submitted. The series folder's `runs.jsonl`
records each run's cost and wall time ([QUICKSTART.md](../../../docs/QUICKSTART.md#where-results-land)). The
comments of the `launch-v1-*.toml` matrices show how the caps for the Claude profiles were sized, and
`launch-v1-opus.toml`'s gives Opus's measured cost per minute. `runtime/budget.json` needs `max_cost` free for every
attempt (step 2). Everything else in step 2 is the same with your matrix in place of `community-v013.toml`.

## The four steps

You do four things by hand. The rest is automatic.

1. Log in once. Run `uv run bg3bench login --site https://benchmark.bogdantruta.com`. It tells you to open the site's
   Account page, sign in with GitHub and create a token. Paste the token when it asks. You won't see it as you paste,
   and the command never prints it. The command checks the token with the site before it saves it: if the site doesn't
   accept it, nothing is saved and the error says why and what to do. Before it asks for the token, it tells you that
   while this computer is logged in, every run of a suite that uses tickets reports to the site, also a run you never
   submit (see "What leaves your machine"). The token goes into `~/.config/bg3bench/site-token`, on Windows
   `%USERPROFILE%\.config\bg3bench\site-token` (only your user can read that file), next to the site's URL. The panel's
   Settings use the same token file. From bench-v0.13 on (and in main since PR #200) the panel takes the site's URL
   from there too, together with the token; the panel at bench-v0.12.4 doesn't, so start that one with
   `--site https://benchmark.bogdantruta.com`
   ([QUICKSTART.md](../../../docs/QUICKSTART.md#the-benchmark-panel)).
2. Run the bench.
   - First run `uv run python runner/play.py bench plan --matrix packages/bench/matrices/community-v013.toml`: it
     prints the run it will play, the money it holds back for it and your budget, and names anything still missing,
     each with its fix: the game, its native build, bg3le and the input shim (the same checks as `tools/doctor.py`),
     the start save (missing, empty, or holding another save), the API key, pi and the site login. The run command
     below refuses with the same lines before it makes a run folder or takes a ticket.
   - That matrix is the ready example: it plays one run you can submit, DeepSeek V4.1 Flash through pi on
     `fight_act1_windmill`, under the rules condition. To benchmark another model, use your own matrix ("The model you
     benchmark" above) in this command and the ones below.
   - It needs:
     - the scenario's start save;
     - pi, with Node.js 22.19 or newer: from the repo's folder run `cd tools/pi`, then `npm ci --ignore-scripts`, then
       `cd ../..` to go back. It is the same in bash, cmd and PowerShell, except that in Windows PowerShell you type
       `npm.cmd` instead of `npm`, since its default policy refuses to run `npm.ps1`. If `npm ci` ends by counting
       vulnerabilities and suggesting `npm audit fix --force`, don't run that: it replaces the versions that
       `package-lock.json` pins;
     - the API key of the model's profile, under the name its `api_key_env` gives, in the repo's `.env` (or in the
       environment): `DEEPSEEK_API_KEY=<your key>` for community-v013's deepseek-flash;
     - a budget file, `runtime/budget.json`, for example `{"cap": 3.0, "spent": 0}`. A fresh clone has no `runtime`
       folder: make it first (`mkdir runtime`, the same in bash, cmd and PowerShell).
   - community-v013's cap is $1.40 a run, which the budget holds back while it plays; the run stops once its cost
     reaches the cap, so it can end a little over. A run that ends invalid is played again, at most twice, and each
     new attempt needs $1.40 free again: a cap of 3.0 leaves room for a second attempt after a first one that used its
     whole cap. With your own matrix, the same holds for its `max_cost`.
   - Before you play, know the rule the site's terms (/terms) set: you submit every valid run of a cell (one
     scenario, one model, one condition) or none of them. Picking the best of several attempts is a false submission.
   - A run that can't play its condition exactly (Claude Code plays its own prompt file, so its matrix needs
     `allow_gaps`) is labelled pilot, and `submit` refuses a pilot run.
   - Then play it: from the panel with Record ticked, or with
     `uv run python runner/play.py bench run --matrix packages/bench/matrices/community-v013.toml`, which records
     unless `BG3AI_BENCH_RECORD=0` is set. The panel's New run plays what community-v013 plays when you pick the
     deepseek-flash profile, the fight_act1_windmill scenario, condition rules, 1 repeat and a max cost of 1.40. Its
     run ids then start with the panel's matrix name, `panel-<date>-<time>`, not `community-v013`. Once you are
     logged in, a run of a suite that uses tickets gets one from the site on its own (see "Tickets" below). If the
     site can't be reached, the run plays anyway.
3. Upload the evidence video to YouTube. `uv run bg3bench submit runtime/sessions/<run>` packs and checks the run,
   renders its evidence video, and prints the file's path along with the exact title and description to use. Upload it
   to your own channel as unlisted or public, and leave embedding on, because the run's page on the site plays it. The
   title has to contain the run id, so copy it exactly. Run in a terminal, the command then helps with this:
   it opens YouTube's upload page in your browser and the folder that holds the video, puts the title on the clipboard
   (with wl-copy, xclip or xsel on Linux, clip.exe on Windows; it says which, or that it found none and you type the
   printed title), and waits for you to paste the video's URL. If one of those can't open, it says so in one line and
   carries on. Press Enter without a URL to stop there and come back later with step 4. `--no-open` skips the browser,
   the folder and the question; so does running it from a script, where nothing waits for an answer. The benchmark panel
   does the same from its Results screen, with the same link check before Upload
   ([QUICKSTART.md](../../../docs/QUICKSTART.md#the-benchmark-panel)).
4. Send it. Paste the URL when the command asks, or run `uv run bg3bench submit runtime/sessions/<run> --video <the
   YouTube URL>`. It first checks the video link on YouTube the way the site will: the video exists, can be
   embedded, and its title contains the run id. If it fails that check, nothing is uploaded: the command says what is
   wrong and what to change on YouTube (the title, the visibility, or embedding); fix it and run the command again (with
   `--video <the URL>` if you pasted it). `--send-anyway` uploads it anyway and says what the site will then do with it
   (hold it for review or reject it). If YouTube can't be reached or gives an answer the command doesn't expect, it says
   the link could not be checked and goes on; the site checks it after the upload. It then checks the run again, prints
   the result and the full list of files that will leave your machine, then uploads them and prints the submission's
   status and its status page, `https://benchmark.bogdantruta.com/submission?id=<submission id>`. Add `--dry-run` if you
   want to see all of that without uploading anything.

Running `uv run bg3bench submit <run>` again picks up where it stopped, with the bundle it packed before. If the check
finds that bundle's files changed or don't match the run (F01, F02 or M02), `uv run bg3bench submit
runtime/sessions/<run> --repack` packs the run and renders its video again. Once a run is submitted, the same command
shows its status. If something goes wrong, the error ends with a line starting `next:` that says what to do.

To take a run back while it is being checked, in review or on the board, use "Withdraw this run" on its status page. A
withdrawn run can't be sent again.

A run's id is its series and a number (`<series>-r001`, `<series>-r002`, ...). Its folder, the `<run>` of steps 3 and 4,
is named another way: `runtime/sessions/<series>` for run 1 and `runtime/sessions/<series>-r<N>` for run N (`-r2`,
`-r3`, ..., without zeros). The series is the matrix file's `name`, the scenario, the model, the client, the effort and
the condition, joined by `-` in lower case and cut at 100 characters, for example
`community-v013-fight_act1_windmill-deepseek-flash-pi-high-rules`. The next number comes after the runs recorded in the
checkout's `runtime/sessions/` and, for a run that takes a site ticket (you are logged in and the suite takes tickets),
after the highest number your account already has on the site for that series, so a new clone or a deleted `runtime/`
doesn't reuse an id; when the site can't be asked, `play.py bench run` prints a line saying so and numbers from the
checkout alone. The site then reserves the number with the run's ticket: it gives the run the next number of the
series that none of your account's runs and tickets holds, at or above the one this checkout would use, and the run
plays under that number. So two machines logged in to one account that play the same series at the same time get
different ids. A run that plays without a ticket (`--local`, or the site couldn't give one), or a site that doesn't
reserve numbers, numbers as before: two checkouts playing the same series at the same time, or a run sent but not
checked yet when its checkout was wiped, can then get an id your account already has, and the site rejects that run
(D01) even when the run itself is new. So play a job on one machine at a time. `play.py bench plan` names the id each
job would play next in this checkout, and `play.py bench run` names each run's id as it starts. Before
`uv run bg3bench submit <run>` renders or uploads anything, it asks the site for the highest number your account has
in the run's series. If that is this run's own number, submit stops and says so, and you don't render and upload a
video for a run the site would reject.
To play the same cell again, copy the matrix file, change the `name = ` line in the copy to a short name
you haven't played under (for example `name = "community-v013-b"`), and play the copy: `uv run python runner/play.py
bench run --matrix <the copy>`. The file's own name doesn't matter. Keep the `name` short, because it starts the run id
and the video title. The new name gives the run an id the site hasn't seen. A run played in one checkout but never
submitted still uses its number in that checkout only.

## What leaves your machine

- When the run starts (only for a run with a ticket), the site gets your account, plus the scenario, model, client and
  condition, the run's series name and the run number this checkout would use next. While it plays, the site gets a
  heartbeat every minute: line counts and hashes of the run's record files, but no text from them. At the end it gets
  whether the run was valid (and if not, a reason from a fixed list). The site gets this even for runs you never
  submit.
- When you run `submit` on a logged-in machine, the site first gets the run's series name, and answers with the highest
  run number your account has in that series (see the run ids above). Nothing else is sent before the upload.
- When you submit, the site gets the bundle, one `bundle.tar.gz`. `submit` lists every file in it, with its size, before
  anything is sent. It holds the run's manifest and result, the game facts, the fight log, the dice rolls, the
  agent's event log (its tool calls and replies, without hidden reasoning), the tools and instructions it was given
  (system prompt included), the video's timing file and one small still frame every 30 seconds of the run. The video
  itself goes to YouTube, not to the site. Home folders, e-mail addresses, Steam IDs, things shaped
  like API keys, and every value in your `.env` are replaced before packing. The check refuses a bundle if any of
  them are still in it. Your saves, the game's logs and the client's raw session files are never included.
- Every run's manifest carries a machine id hash (`pins.platform.host`): the first 16 hex characters of the SHA-256 of
  a fixed salt and your computer's machine id (`/etc/machine-id` on Linux, `MachineGuid` on Windows). The id itself
  never leaves your computer. The hash is published with your run, so anyone can see that two runs with the same hash
  were played on the same computer.
- The site also learns which model played, taken from the client's own log: the model id it names for each
  response (the id the provider's API returned where the client records it, otherwise the model it asked for), the
  provider and API host, and the reasoning effort. You don't type it. You can add what you know with
  `--model-name`, `--base-model` and `--model-link`, which the site shows as "declared by submitter". If the log
  doesn't show the model the run names, or the base model you declare, `submit` stops before it uploads anything,
  because a submitted run can't be changed. If the base model you declared is wrong, correct `--base-model` and run
  the same command again. To send the run as it is, add `--yes`; the site then puts it in review.
- Your site token goes in the request header. It is never written to the bundle.
- To check the video link before the upload, `submit` sends only the video's URL to YouTube (its public
  oEmbed page).

## Tickets

A ticket is the site's record that a run started at a certain time. You never handle it: the run takes one when you are
logged in. The ticket's video code (for example `T-hhgrrqk6`) is drawn on the evidence video's id line and written into
the bundle, so a reviewer can check that the video belongs to this run. You don't type it anywhere. `uv run bg3bench
ticket-code <run>` prints it.

A run without a ticket can still be submitted, for example if you weren't logged in or the site was down. It goes to
review instead of onto the board, and it doesn't get the "ticketed" badge. On Linux this holds only for a run played
with the release's bg3le: a machine that isn't logged in plays a run on another bg3le as a local run, with a warning,
and `uv run bg3bench submit <run>` refuses it.

When the site refuses the ticket because the suite isn't open yet or takes no new runs, because your saved token no
longer works (expired, revoked, or made on another site), or because you haven't accepted the site's current terms, the
run doesn't start: `play.py bench run` stops before the game launches, prints the site's reason and what to do (for
example run `uv run bg3bench login` again, or accept the terms on the site's /welcome page), and uses none of the job's
attempts. Then run the same command again. A token that `uv run bg3bench login` saved for another site than the one
`--site` or `$BG3BENCH_SITE` names stops it the same way before the site is asked, naming both sites. Submitting a run
or a pairing, playing an arena pairing, and the panel's Upload and Status refuse such a token too. A matrix already
playing keeps the token it started with: if that token is revoked or expires, the matrix stops at its next run, and
the same command starts again with your new login. An arena pairing keeps its token the same way and stops at its
next match. Start a new pairing with another `--out`, since the old one still holds its first match.

## When a run goes to review instead

The site routes a run with missing evidence to review, where an admin decides: no ticket, a video title without the
run id, or a check the site is set up for that couldn't run. (`submit` stops before the upload when the video link
fails its check, unless you add `--send-anyway`.) A check the site isn't set up for (for example the video
length check, which needs a YouTube API key on the site) shows as not checked on the status page and holds nothing
back. A run whose evidence contradicts itself is rejected: edited files, hashes that don't match, a ticket that was
reused or belongs to another run, a tool the condition doesn't allow, or a result that re-grading doesn't reproduce.
