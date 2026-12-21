# Changelog

The repo holds three packages (see [docs/TARGET-ARCHITECTURE.md](docs/TARGET-ARCHITECTURE.md)), each with its own
version:

| Package | Version lives in | Now |
|---|---|---|
| harness (mod, bg3 MCP server, runner, clients) | `packages/harness/pyproject.toml` (`bg3-agent-harness`; `bg3harness.__version__`) | 0.19.1 |
| benchmark | `packages/bench/pyproject.toml` (`bg3bench`; `bg3bench.__version__`) | 0.13.0 |
| benchmark suite | derived: `bench-vX.Y` of bg3bench `X.Y.Z` (`bg3bench.suite`), its files pinned in `packages/bench/suite.json` | bench-v0.13 |
| playthrough app | `packages/playthrough/pyproject.toml` (`bg3play`) | 0.1.0 |

The pyproject is the only place a version is written; `__version__` reads it (from the source tree, else from the
installed package).

How versions and tags work:

- A benchmark release is a git tag `bench-vX.Y` on the commit it was run from, and `bg3bench`'s version is `X.Y.0`
  at that commit. Before 1.0, anything that changes a score bumps Y: the scenario set or a scenario file, a grader,
  the conditions, the statistics, the invalid-run rule. Fixes that change no score bump only the patch number and
  get no new tag. (One exception, bench-v0.11.1: a re-grade that moves scores, under the Benchmark entries.)
  `packages/bench/suite.json` pins a digest of those files (scenarios, graders, predicates, the
  choice grader, conditions, statistics, `results.py`) per suite version, and `tests/test_suite.py` fails when they
  change without one: bump the minor version and pin the new digest under the new `bench-vX.Y`, or, for a change
  that moves no score, append the digest to the current version's list. Entries are never edited.
- The harness version bumps its minor number for any change to what the agent sees or can do (tools, tool
  descriptions, rules text, fairness filters), and its patch number for fixes that change none of that.
- Every result cites the versions: each run record's `pins.versions` (harness, bench, suite), the run manifest's
  `versions`, each release run's `versions`, the release's `suite` and each leaderboard row's harness versions,
  plus the pins (game build, bg3le, mod tree, repo commit). A release holds runs of one suite version only (and its
  `bench_tag` must be that version), so results from different `bench-v` tags are never on one leaderboard.

Dates are when the work landed on the `overhaul` branch.

## Unreleased (overhaul, 2026-10-21)

The overhaul branch, from `main` at 471ee66. Nothing here has been tagged yet, and none of it has run in the live
game unless it says so.

### Plans and layout

- Target architecture (harness, benchmark, playthrough app with one-way dependencies), the multi-model benchmark
  plan and the ordered overhaul plan with decisions D1-D15.
- The repo root is a uv workspace (`bridge` + `packages/*`) with one `uv.lock`.
- Root ruff, pyright, pytest and coverage config: strict on new code, shrink-only lists for legacy code.
- CI on GitHub-hosted runners: lint, types, the dependency rule (report mode), the 1000-line cap, offline pytest
  with coverage, the Lua Docker suites and the TypeScript checks.

### Harness

- Low RAM and heat no longer refuse, pause or stop a run unless the machine turns that guard on (owner,
  2026-12-17). Off by default: ramwatch's game kills (RSS, RAM plus swap, low available RAM) and its test-run
  actions (`BG3AI_RAMWATCH_KILL=1`), the heat kill (`BG3AI_HEAT_KILL_CPU_C`), the runner's heat pause
  (`BG3AI_HEAT_PAUSE_CPU_C`) and the bench recording's RAM and heat stops (`BG3AI_RECORD_GUARD=1`). `ram.log`,
  `thermal.log` and the RSS spike log stay. Less RAM than the game's memory cap is a doctor and preflight WARN,
  no longer a FAIL. The runner log names the guards that are on. The game still runs in its own cgroup, but its
  memory cap (`BG3AI_GAME_MEMORY_MAX`, was 10G by default) is set only when the machine sets one; without it the
  doctor's ram row compares with nothing. A machine keeps its guards in `~/.config/bg3ai/guards` (KEY=VALUE, read by
  play.py, the playthrough app, the doctor, the preflight and ramwatch at start; the environment wins).
  docs/SETUP.md lists the variables.
- On Windows the recording and the screenshots capture the game window alone with ffmpeg's `gfxcapture`
  (Windows.Graphics.Capture), with or without a monitor. With a monitor on, the recorder took ddagrab of the whole
  screen and the screenshots took DXGI duplication of the window's area of the screen (tudorpc's paid runs,
  2026-12-16). A bench run refuses to record with an ffmpeg that has no gfxcapture (8.1 or newer), and the doctor's
  grab row fails then.
- The bench recording's encoder no longer defaults to `h264_nvenc` (on an AMD machine without NVENC, every recorded run died
  at recorder start). It is `BG3AI_BENCH_RECORD_ENCODER`, else the machine's `~/.config/bg3ai/record-encoder`, which
  `bg3harness.doctor` writes once with the first of `h264_nvenc` and `libx264` that encodes a test frame. With
  neither set, `play.py bench` refuses before any run and names the fix.
  The run record and its manifest (`record_encoder`, manifest v1, optional) name the encoder the recording used;
  null when the run wasn't recorded.
- Every play process writes `Sxxx.events.jsonl`, one normalized event log for all clients; triage, the judge,
  model time, fairness flags and run totals read sessions through it.
- The bg3 server switches tools off per session (`BG3AI_TOOLS`, `BG3AI_TOOLS_OFF`) and refuses `note=` when memory
  is off.
- The agent's text is split into rules (how the game, the tools, fairness and the clock work) and coaching, with
  the session anecdotes taken out. `assemble(condition, client)` builds the text with its sha256; `play/CLAUDE.md`
  is generated from it, and the server gives the assembled rules to non-Claude clients.
- pi 1.3.0 is pinned in `tools/pi`, with `bg3.ts` (bg3 tools as sequential `mcp__bg3__` tools, the system text
  verbatim, a billing entry per response), an offline conformance suite against a stub model and a stub MCP
  server, and a real-call check through one endpoint (DeepSeek, $0.0088).
- Client profiles: one TOML format for claude, codex, gemini and pi (`profiles/*.toml`), with pi's `models.json`
  generated from them. `PiClient` runs pi from a profile and treats an exit 0 after an API error as a failure.
- pi runs in the container sandbox, with egress to OpenRouter and DeepSeek only.
- The mod keeps a hidden referee log (trades, pickpockets, crimes, kills, loot, fights) and a log of every roll,
  both read by the harness and never by the agent.
- Scenario setup RPCs (dice seed, Karmic Dice, renames, undo), refused unless the game runs with
  `BG3AI_SCENARIO_SETUP=1`; the seed and renames are applied again after every load.
- A save inspector (`tools/saves/inspect.py`) that lists what a save embeds and flags anything personal.
- The harness version is `packages/harness/pyproject.toml`'s, exposed as `bg3harness.__version__`.
- 0.2.0 (2026-11-01): the bg3 tools' results changed after the launch runs (bridge/CHANGELOG.md, 2026-10-30:
  get_character shows status names only; a give the game refuses, an item fixed in place, a busy camp UI and a
  short rest the game ignores fail at once with the reason instead of timing out; 2026-11-01: use_ability's
  opener says when a conversation is open after the hit, camp leave in a night camp talk says nothing was pressed,
  get_status doesn't show the minimap's pre-trip subregion after a fast travel or camp trip as where the party is,
  camp leave and fast_travel from camp with a conversation screen up refuse at once, a camp leave the game
  doesn't answer says what the game showed at the press, get_status no longer shows a
  notification's "[ForceUpdate]" placeholder, fast_travel from camp under a conversation screen says so instead of
  "(Condition)", get_status doesn't wait 3 s per read on a re-chain the game refused, and act.chain fails 0.6 s after
  an attach the game didn't take instead of at 3 s). bench-v0.9's release cites it.
- 0.3.0 (2026-11-02): what the agent sees and can do changed again after bench-v0.9's graded fight re-run (walks
  out of combat block by default, the minimap block, the PASSED line, a walk ends a batch, roll_check's reroll, trade's SOLD list, known ground to 16 m,
  required camp talks named, a misread variant list refused). bench-v0.10's release cites it; the list is under
  bench-v0.10 below.
- 0.4.0 (2026-11-05): what a maximise run's agent is told changed: the kickoff states the end rule (a stretch with
  no acting call since a restart ends the run) and names the served tools that are acting calls, and the resume
  message no longer says the run goes on until its time cap. It also covers the bg3 tool changes of bench-v0.11
  (bridge/CHANGELOG.md, 2026-11-04 night and 2026-11-05 entries). bench-v0.11's release cited it until 0.5.0.
- 0.5.0 (2026-11-07): what the agent sees changed: `rules/arena.md` on who answers a reaction prompt and when one is
  declined, and in normal play too, `react` with use=true says when its prompt closed and its observers' resources
  hadn't dropped, and a swing the game took the cost of and then cancelled no longer says the game refused it. The
  served tool definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.6.0.
- 0.6.0 (2026-11-07): what the agent sees changed: `react`'s served definition no longer says Do Not React has never
  closed a prompt with one row per level (it closes one in a match; outside one it's unread), and a cast paused for a reaction no
  longer promises that it goes on or that its outcome shows in the events (a Counterspell stops it). An order the pause
  caught before it started says what 4 live reads showed, that it didn't run after the answer and its action stayed,
  with no promise. The bench prompts don't change. bench-v0.11's release cited it until 0.7.0.
- 0.7.0 (2026-11-07): what the agent can do changed: an order for a character whose last cast is still resolving after
  a reaction is refused, as one sent 1 s after a Counterspell ran and got two casts for one action. It lifts when the
  cast lands, the game takes its cost, or 10 s after any prompt closes. A cast countered with no prompt holds the same
  way and says so. Tool definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.8.0.
- 0.8.0 (2026-11-07): what the agent sees changed: an order sent after the game charged a held attack and before it
  landed took that landing as its own and read `done, no_damage, unrolled=`, then its real swing went. It now waits
  for its own swing and reports that. It also wrote a false `cast_unrolled` to the run's facts, which no longer
  happens. Tool definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.9.0.
- 0.9.0 (2026-11-07): what the agent sees and can do changed, in `level_up`: it closes the page the game opens after a
  finish even past that page's intro; it won't finish without the plan's skills, expertise and passives even when the
  game calls the page complete; `plan.skills` reaches the expertise group; a held name no later group can take comes
  back as `already_held`; `set.<group>_off` names picks that left the page; a refusal names a skill group short of its
  max, where it said nothing was open. The read-back's refusal has no live read yet. Tool definitions and the bench
  prompts don't change. bench-v0.11's release cited it until 0.10.0.
- 0.10.0 (2026-11-07): what the agent sees changed: a raw id of a container spell the character doesn't hold reads
  `the character does not have that action`, where it read `choose a variant:` with variants that were then refused.
  So does a raw id of a call-allies container not held. For an order behind a held cast, a hit or status before its own
  CastSpell no longer counts in its result: a held arrow's late hit had read `damage=[6; 6]` where the order's own was
  6; read live, part 5a. An Osiris-ordered cast that is countered pays every cost but the four turn resources, on a
  prompt or with none, as a hotbar cast did for its slot; it had paid the action alone (a30-read). Read live for a
  spell slot only. A swing a Riposte answered reads as a miss, `done ... no_damage`, when every die on its own cast
  read below its dc and none is a natural 20; otherwise its text keeps the true words and drops `what came of it shows
  in the events`. A weapon attack with no Action among its costs no longer says `extra_attack` in its result, which
  Frenzied Strike did; not read live. Tool definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.11.0.
- 0.11.0 (2026-11-07): what the agent sees changed: every status whose boost frees an Action counts as the free attack,
  in the guard, the action list and a Canceled swing's cost. An L12 Fighter had its second and third swings refused
  `not enough action`, with EXTRA_ATTACK_2 on and read by nothing; it now makes its 3 attacks, read live. An unarmed
  attack and a throw count as the game's check does. A weapon action with an Action cost takes the free attack, read
  live on L12. A hover preview's CastSpellFailed no longer ends the order, which had read `the game refused the cast (no
  reason given)`. Tool definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.12.0.
- 0.12.0 (2026-11-07): what the agent sees changed: words only, no order runs or stops that didn't. Until a held weapon
  attack has landed, a weapon attack with no Action and no free status reads `not enough action yet: ...`, and the list
  gives it `last cast still resolving`. Before, they read `not enough action` and `no action` while a free attack was coming.
  Tool definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.13.0.
- 0.13.0 (2026-11-07): what the agent sees changed: a character whose turn the game runs itself reads so, and nothing
  a client sends reaches the game for it. Live (Goading Attack, in a match and in normal play) the game's AI cast,
  spent and ended such a turn with no order, the HUD read `Can't control: Goaded`, a player's End Turn click did
  nothing and the hotbar cells read can_use false. The mod reads the game's LoseControlComponent by entity (present),
  which lasts as long as the status (present on every sample under all 5 statuses read), not its LoseControl bool
  (false under Command: Approach and Confusion while the AI ran) nor the stats' flag. In combat only: out of combat
  nothing changes, as every read was of a combat turn. Every such status counts, Compelled Duel too, where an order
  once ran but a player's hotbar is grey. The action list, the guard, end_turn, stop and an order that never
  started now say `can't control: Goaded, the game runs its turn`, or `the game runs its turn` when a player can't see
  the status on the character (Minor Illusion shows no HUD bar and is hidden from the portrait); is_my_turn is false,
  the state.combat row reads `game_turn`, not `ended`, get_status reads `turn=e1 (can't control: Goaded, the game runs
  its turn)`, the wait no longer says `now e1's turn` for it, and the side's
  own casts in its own open turn read `cast e1 Red Ash (game's turn): ...` (a reaction the side answers on another's
  turn isn't tagged). Before, the list offered actions, orders failed three
  ways (one naming an unrelated status as the cause) or cut the game's cast, and end_turn ended a turn a player can't
  (6 of 6, 2.15-2.18 s later). The mod's re-sent end for a dropped group end skips such a member. In a match the runner
  gives that phase no cap and no forfeit count and writes `arena_control_lost`, and one that hangs is the game's stall;
  the grade lists `lost_control` and `valid` doesn't read it. Read live: the component under 5 statuses (live.md "## Goaded read 2"); the fix itself not yet. Known, not
  changed: a member both stunned and the game's gets both row flags, and the bridge's end for a passing row is refused
  in the same words (`did not end`); a task of ours queued before the status (a timed-out walk) can't be purged while
  it's on, and whether the game's AI clears it is unread. Tool definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.14.0.
- 0.14.0 (2026-11-08): what the agent sees changed: an order's result in combat states a free attack. Its `after={...}`
  reads `Extra Attack: free` beside `action=` while the game's free-attack status (any of Guard's
  EXTRA_ATTACK_STATUSES) is on at that read, the words get_actions tags the attack with. With none on, in a held
  weapon attack's landing gap at Action 0, it reads `last cast still resolving`, the list's reason there. Otherwise
  nothing: absence claims nothing either way. Before, a swing's result read `action=0` alone, and in the L12 S6 rerun
  7 free attacks went unused by pM's count (3 attacks per action), inferred, all after the turn's last paid swing with
  no list read in between (extra-attack-read.md).
  A Canceled swing's status comes 43-137 ms after its return (pK's reads), so its result stays as before. Tool
  definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.14.1.
- 0.14.1 (2026-11-08): what the agent sees doesn't change. A mirror kit fails on a passive held twice only when the kit
  added it: a twin the game's own class rows gave one twice (a Ranger's UnlockedSpellSlotLevel1 at levels 2 and 3)
  holds it as its reference does, and team 2's first S4 failed on it (live 2026-11-08). bench-v0.11's release cited it
  until 0.15.0.
- 0.15.0 (2026-11-08): what the agent sees changed: a cast the game never started is never sent again by the mod. In
  combat, a cast with no cast state and no step at 3 s after a hit on the caster, a shown status ending on it, or an
  enemy's reaction cast in the same seconds used to be purged and ordered once more by the mod (the hit route since
  2026-10-17, the reaction route since 2026-10-18; a player's dropped order isn't clicked again for them). Now it fails
  as the game left it, naming what the mod read and when: `the game never started it (3 s, no cast, no step): a hit on
  the caster 1.0 s before the order`, `...: someone's reaction cast 0.4 s after the order`. The hold while an enemy's
  reaction plays (the game may start the cast after it, at most 8 s), the countered route (`... the game took the
  action: most likely countered`) and the held-cast routes are unchanged. The result no longer reads `twice: ordered
  again after ...`. Owner, D346: "make it like a real player would". In a match, a reaction prompt its owner leaves
  open is declined after 45 s from its first read on screen, not the arena's turn cap, as a player who lets it pass
  (rules/arena.md states it; the prompts' digest moves). The wait comes off that side's next turns' model-time caps, at
  most half a cap each (`arena_turn_charged`), so unanswered prompts alone never end a turn; the rest carries over. A
  phase capped only because of the charge (model time under the full cap) is told the time it had, is marked
  `charged_cap` on `arena_turn_forced`, counts toward no forfeit and breaks the run in the runner and the grader, so
  only a side's own full cap can forfeit (owner, 2026-11-08). While the runner's end at a cap runs, a new order for
  that character is refused (`this character's turn is being ended at <the cap>`): live, its own next `move_to`
  replaced the end, and it walked and swung after the cap. The runner stops polling that end once it reaches any final
  status; it waited 22 s on an `interrupted` one, with no cap, hold or stall check. A
  side's waits are budgeted at a sixth of the wall cap: past it (`arena_reaction_budget_spent`, once) its prompts are
  declined at their first read, so unanswered prompts can't use up a match. The side reads an `arena_notice` event for
  each decline and each charge (`reaction: Sentinel (Red Ash) unanswered for 46 s: declined; 46 s comes off your next
  turns`); the other side reads what it read before. `arena_reaction_declined` gains `waited_s` and `over_budget`; the
  grade gains `reactions_unanswered` {A, B: declined, over_budget, waited_s, charged_s, budget_spent}, and `valid`
  doesn't read it. No match on record has ended on the wall cap this way: it is the owner's rule for the public bench,
  bounded by arithmetic (D188, D346, ops wall-cap-design.md). Tool definitions don't change. bench-v0.11's release
  cited it until 0.16.0.
- 0.16.0 (2026-11-08): what the agent sees changed: combat events name what dealt a hit. A `damage` event from a visible
  source says `by <name>`: the object that dealt it when it isn't its owner, the item that left the thrower during that
  Throw or the spell of the cast with the hit's story action, else, for a hit with storyActionID 0, the item of the
  source's own Throw while it is open or under 1 s after it landed. The game's
  `damageCause` names nothing (read live: Attack, InventoryThrow, SurfaceCreate). A Throw's `cast` says
  the item (`Throw of Bomb`). Nothing is named for an unseen source. Owner, 2026-11-08, after a wipe by eight bare Force
  hits (windmill, S001): "fix what the agent is told". Read live: the blast's hits carry storyActionID 0, 10 ms before the Throw's CastedSpell on one load and 224 ms after it on the next.
  Also `set_party sneak_on`: a Hide the game doesn't carry out fails with what was read (the game's refusal, never
  started, began but didn't land, cast but not sneaking) instead of a bare job timeout, which voided a run as a harness
  failure (v011-pilot act1_gold_max, S001). Why the game dropped those two orders is not read.
  Also the session clock: a run resumed during a fight hold keeps its real end (the fight's end plus its wrap-up), not
  the held ceiling, which gave S001 about 10 min of play it wasn't due; and a bench run isn't resumed with less than 8
  min left when its agent ends its turn (the runner's log says so). Owner rulings, 2026-11-08.
  Tool definitions and the bench prompts don't change. bench-v0.11's release cited it until 0.17.0.
- 0.17.0 (2026-11-09): what the agent sees changed: a maximise run's resume text says the run ends at the Game Over
  screen, no longer at a party wipe (bench-v0.11's third digest moved that rule). Tool definitions and the first prompt
  don't change. bench-v0.11's release cited it until 0.17.1.
- 0.17.1 (2026-11-09): the referee ring writes `party_down` when a party member goes down, for the losses statistic
  only. The 15 s poll misses a down the game undoes inside one interval: `deaths.downs` undercounted (35 downs in the
  debriefs against 21 records over six v0.11 pilot sessions). `downed`, `revived` and the snapshots stay the poll's and
  a run's verdict and grade read only those, so a down the game undoes at once can't end a run. No way up is recorded:
  the game reports up before a death and before the Downed status lands (fight_act1_windmill at 678.9). What the agent
  sees doesn't change. bench-v0.11's release cited it until 0.18.0.
- 0.18.0 (2026-11-09): what the agent sees changed: an arena agent restarted mid-fight is told, facts only, where it
  was told only "The fight is on.": after a client fault, that its client stopped and was restarted, the game kept
  running, and an order sent before it stopped may have run (live: one did); and the round and whose turn it is,
  naming only its own side's character, else "the other side's turn". A stalled stream is infrastructure, not play (owner, 2026-11-09; the v0.11 pilot's L12 match was lost
  by forfeit to one stalled DeepSeek response): a phase capped with its side's stream silent through a whole
  `turn_cap_s` of model time, or in progress when its side's client failed, is forced as before but counts toward no
  forfeit and breaks the run (`arena_turn_forced`'s `excused`, `stream_silent` or `client_fault`). A second fault is
  still `client_fault`, invalid. Limits: a stall that starts inside what would be a side's third forced phase in a row
  doesn't fill a whole cap, and still forfeits; a client that writes nothing during a response (`claude -p` writes
  whole messages) reads as silent through a single response longer than the cap, while pi streams deltas. The turn the
  fault interrupted keeps the model time it had used. An arena side's short ids (e12) now survive its restart, kept in
  `<side>.handles.json` (`BG3AI_HANDLES_PATH`, set by the arena only): a new process renumbered them, so an id from the
  conversation could name another character. A playthrough's resume still renumbers; out of scope here.
  bench-v0.11's release cited it until 0.19.0.
- 0.19.0 (2026-11-09): what the agent sees changed: end_turn's wait and wait_for('my_turn') stop when the game is
  waiting on a party member at 0 HP without the Downed status, whose open turn only an end moves on (state.combat
  `zero_hp_turn`), and say so: `now e2's turn`, then `e2 Gale is at 0 HP without the Downed status (no death saving
  throws): the game kept its turn open`, with no action block. The row also reads `zero_hp_turn`. They left that
  member out as downed and ran their caps (windmill 01:39:19: 81 s, then 15 s, one of 223 end_turn calls in the v0.11
  pilot's 19 sessions). A turn under the Downed status still passes by itself, enemy turns and the other side's are
  waited out as before, and a match is unchanged: its phase tick ends that turn itself. A Lockpick row pressed with no
  roll that the game answered with a failed Use of the door by the actor, who stayed put, reads `the game ran a plain
  Use of it, which failed; no lockpicking started; the actor did not move` (read live: 16 of 16 no-rolls), no longer
  `nothing happened`; when the game walked the actor, the last clause gives the distance (`the actor moved 1.4 m`), and
  with no failed Use read it is `no roll came; the actor moved 1.4 m`. The game's own notices during the wait now follow
  as its words (`the game said "Can't reach this", "Can't reach"`, on all 32 no-roll tries read and none of the 26 that
  rolled). On the one door read (e482, Makeshift Prison) whether the roll came depended on where another party member
  stood; why is still not known. A walked
  actor's `after=` gives where it ended. A `react` answered while the next reaction prompt comes up no longer reports `TIMEOUT` after 10 s;
  it comes back done, with that prompt. The answer had landed: the game's popup is down 30-82 ms between two prompts,
  under the 80 ms between the job's checks, so the next prompt read as the same one at the same event count (the v0.11
  pilot's L12 match; 3 of 5 declines with a next prompt in a live read). The job now holds the event it answered and
  compares it by identity (`==`, stable over 2666 frames in that read and false on all 3 next prompts; a prompt's text
  can't tell two saves that rolled the same). A chosen row's decline reads the same way, so another prompt at the same
  count is no longer declined by mistake. Not read in a live match on this code. An arena side's tool timeouts and
  tool exceptions are now counted after the match, over all its processes (`arena_tool_faults {side, n, faults}`): one
  per side is tolerated and recorded, and a side's second makes the match invalid, rerun and never rated (`arena_end`'s
  `invalid: "tool_faults"`; its reason and winner stay what happened). Our tools failing is infrastructure, not the
  side's play, and a real timeout can decide a match. The bench still voids a run at the first. Tool definitions don't
  change. bench-v0.11's release cites it.
- Codex through pi, on 0.19.0: what the agent sees doesn't change. A pi profile can play a Codex model on the account's Codex
  credits: `api = "openai-codex-responses"`, whose only egress is `chatgpt.com`. The token comes from the profile's
  `api_key_env`, else the access token of the Codex CLI's own login in `~/.codex/auth.json`, read only and never
  refreshed from here; the refresh token stays in that file, out of the sandbox. A run with an expired token is refused
  with the words to run the Codex CLI once, which refreshes its own file.
  The backend reports tokens, so the spend ledger counts pi's estimate at the profile's rates.
- No GPU temperature limit, on 0.19.0: what the agent sees doesn't change. Owner, 2026-11-18: "you can put no limit
  on gpu temp overall and remove it". The recorder's guard no longer stops for the GPU (`GuardLimits.max_gpu_c`, 82 C,
  was tuned for dev2's RTX 3050 and stopped dev1's RX 6900 XT recordings 417 times within its spec). ramwatch's heat
  pause and heat kill go by the CPU alone (`BG3AI_HEAT_PAUSE_GPU_C` / `BG3AI_HEAT_KILL_GPU_C`, 85 / 92 C, are gone),
  and the live dashboard's `thermal.pause_gpu_c` with them. The GPU temperature is still sampled and logged
  (thermal.log, the heat records, the runner's messages, the dashboard). The CPU, RAM and disk limits are unchanged.
  The harness code changed, so `releases/bench-v0.11.json` pins its new code_sha1 (3454f67c), and suite.json `code`
  lists 64be8d5f, the pin bench-v0.11's runs cite, under bench-v0.11: P02 still takes those runs
  (`test_submission_code_exceptions.py`). The suite digest and bg3bench 0.11.0 are unchanged.
- long_rest doesn't press the rest button under a book or note page, mod only (harness 0.19.0 unchanged): what the
  agent sees changes. With the game's `Book` page open (it hides the HUD, so a player can't press the button),
  `long_rest` and the camp leave and fast travel that sleep through it fail with `a book or note page is open (Book)`
  and press nothing, at call entry and on every later press (bridge/CHANGELOG.md, 2026-12-03). 3 of the 16 bench-v0.11
  act3_gold_max runs whose logs were read pressed sleep under Orin's note and their night stayed stuck 4.6 to 18.7
  minutes. Offline-tested only (`tools/dev/test_confirm.sh`). The mod changed, so `releases/bench-v0.11.json` pins its
  new mod_sha1 (dbc83202), and suite.json `mod`, new, lists 90fc1070, the mod bench-v0.11's runs cite, under
  bench-v0.11: P02 takes a mod_sha1 listed there for the run's suite the way it takes `code` (`suite.mod_exceptions`,
  `test_submission_code_exceptions.py`). The code pin, the suite digest and bg3bench 0.11.0 are unchanged.
- pick_up refuses an item nobody can walk to, mod only (harness 0.19.0 unchanged, as is uv.lock, so the code pin
  stays): what the agent sees changes. `pick_up` refuses an item the walkable ground doesn't reach before anything is
  sent: `can't reach it: the walkable ground ends 4.0m short of it, at (-164.0,24.0,-63.0)`. It is
  path_preview's own read (its `NOT REACHED`), taken only when the tool would walk to a spot around the item (not from
  within reach, and not for a big target's rim or a walk with no path answer) and only when all the free spots around
  the item were checked. The game drops an order to such a target
  without a word: v011-day-opus act3_gold_max (2026-11-10) sent Pickup on Omotola's Chest Key from 2.3 m twice, got no
  failure back, waited out 40 s each time and the run was voided as a tool timeout. A `pick_up` whose order leaves the
  game's queue a third time (sent, then re-sent twice) with nothing picked up now fails then, `the game didn't run the
  pickup: sent 3 times, each order left the queue with nothing picked up and no failure from the game (2.3m from it)`,
  not at the timeout. Offline only, not read live on this code. `interact` doesn't take this read: about 2460
  `interact` calls in our action logs hold one timeout, after an 83.2 m walk, against 13 `pick_up` timeouts in about
  440. Tool definitions don't change. The mod changed, so `releases/bench-v0.11.json` pins mod_sha1 a447c57b; the
  runs' 90fc1070 stays listed in suite.json `mod`.
- A stop after the harness said WRAP UP is the time cap (harness 0.19.0 unchanged): what the agent sees doesn't
  change. A run whose agent ends its turn inside the wrap-up window (the clock line's `WRAP UP NOW`, 3 min before the
  end) is recorded `timeout`, not `agent_exited` (an agent failure): the harness asked for that stop. Before the
  window it stays `agent_exited` (#131). In bench-v0.11's 179 published runs 18 of the 24 `agent_exited` stopped
  inside the window; the change applies to new runs only, moves no score, and no published result is re-graded. The
  harness code changed, so `releases/bench-v0.11.json` pins code_sha1 26e3ae5d; the runs'
  64be8d5f stays listed in suite.json `code`.
- A Game Over the agent's tools read ends the run as a wipe even when the agent answers the box before the next
  facts poll (harness 0.19.0 unchanged): what the agent sees doesn't change. The bridge marks a tool call whose
  ui.state read showed the Game Over screen (`game_over_at` in its runtime/actions.jsonl record), and every facts poll
  (the progress loop's, and the stop check's before it resumes an agent) writes a `game_over` event at that time when
  no poll recorded that screen (facts.FactsWriter.tools_game_over; two reads within 60 s with no other screen between
  are one). In v0.11, 3 published maximise runs (night-luna act1_gold_max r003, act3_gold_max r002, night-luna-r4
  act3_gold_max r001) read `ended_by_agent` after their agent clicked Main Menu or Load Game 1 to 4 s after wait_for
  showed the box, and were resumed at the menu for 95 to 164 s; their scores at the wipe were already right. Applies
  to new runs only.
- use_ability says `done` with the damage for a cast whose hit landed before the game's Canceled (mod ActionsCast
  CastSpellFailed): the result carries `damage`, `total_damage` and `canceled_after_hit` instead of "FAILED — the game
  took the action, then cancelled the cast". In v0.11, 6 fight_act2_moonrise_assault runs had one such call each, e.g.
  v011-day-opus-moonrise r001: Reckless Attack hit Guardian of Faith for 14 Slashing and 2 Radiant, then the cast was
  Canceled. A Canceled cast with its cost taken and no hit read stays failed; a read miss stays `done`, `no_damage`.
- A Surprised party member's turn reads as one the game passes (mod Guard.turn_passes, state.combat `passes`) and
  gets a DISABLED line ("Surprised: cannot act"), as a Stunned one's does. In
  v011-night-deepseek act3_gold_max r003, wait_for offered Surprised Wyll and Tav their round-1 turn with "YOUR
  ACTIONS"; the game passed it, and Wyll's Disengage 16 s later failed "it is not this character's turn".
- The pi client doesn't log the tool calls of a model message whose stream failed (stopReason `error`, e.g.
  "WebSocket error") or that was aborted (`aborted`): pi runs none of them (it retries a failed stream and asks the
  model again), so they stayed open in events.jsonl with no tool_result, and bench validity V02 read them as
  unanswered (v011-night-luna fight_act2_balthazar r002: get_status, usage 0, then "retry 1/3"). The `error`
  event and the message's usage are kept.
- The runner's relaunch point between sessions follows the game's memory cap (the scope's, else
  `BG3AI_GAME_MEMORY_MAX`): 1200 MiB under ramwatch's anon+swap kill to the nearest 100, at most
  `BG3AI_RELAUNCH_RAM_MB`. 6500 at 8G (the flat 7000 left about 45 minutes of growth under the 7692 kill), 7000 at
  10G as before. The relaunch reason names the kill the game really runs under, not always 9000.
- The game's swap cap defaults to 4G under a `BG3AI_GAME_MEMORY_MAX` below 10G (`ramwatch.default_swap_max`): the v0.10
  pilot's act3_gold_max runs went past 2 GB of swap at 8G. 10G keeps 2G, and `BG3AI_GAME_SWAP_MAX` always wins.
- An arena match isolates the mod's nav files and scenario.json as a bench run does: moved into `<run_dir>/reset/` before the
  game starts and back on every way out, the match's own kept in `reset/run/`. It used to overwrite the avatar's nav mirror.

- Casts the harness starts now roll their dice. A cast an Osiris `UseSpell` or
  `UseSpellAtPosition` starts carries IgnoreSpellRolls (live 2026-11-03: its options also name IgnoreHasSpell,
  IgnoreCastChecks, IgnoreTargetChecks and AvoidDangerousAuras), so the game skipped its spell roll. Every attack the
  harness started hit without a d20 (30 of 30 arena attacks; 8 of 8 at AC 35 in the Balthazar save), and Sacred Flame
  never rolled a save (8 of 8 did full damage). The game AI's casts and the hotbar click route rolled (the hotbar
  missed 9 of 9 at AC 35). After each order (`use_ability` casts, the cast after a walk into range, sneak's Hide), the
  mod drops IgnoreSpellRolls from the cast's `SpellCastState.CastOptions` when the cast entity is made and reads it
  back (live, by hand: 6 of 6 attacks missed at AC 35, and 2 of 6 Sacred Flame saves were made). When the write
  doesn't take, or the cast ends with no cast state seen, the cast fails and says it went without its roll. Live
  check through `use_ability` (tools/dev/check_cast_rolls.py, 2026-11-03, PASS): 3 hits in 21 weapon attacks and 0
  of 6 Eldritch Blast beams at AC 35, 1 Sacred Flame save made in 12, and every cast drew its spell die. The harness
  has cast through Osiris `UseSpell` since the mod's first commit (043d06a4, 2026-10-09), so attacks and saving
  throws cast by the harness never rolled in any run before this: party attacks could not miss and party save
  spells always landed (launch-v1: 368 of 368 harness weapon attacks dealt damage). bench-v0.10 results are not
  comparable with bench-v0.8 or v0.9 results for any scenario with a fight.
- Casts the harness starts are now checked by the game's own rules, as a player's are. The same cast-state write
  also drops IgnoreCastChecks and IgnoreTargetChecks; IgnoreHasSpell stays, because dropping it refused every cast.
  Before this, a harness cast skipped the spell's Requirements, RequirementConditions and TargetConditions.
  Window 7 showed Rage cast out of combat and Jump cast while Ensnared; with IgnoreCastChecks dropped, the game
  refused Rage out of combat by itself. The guard still checks the caster's readable rules before the order
  (Server/GuardRules.lua: the Requirements Combat/!Combat/!Immobile and the RequirementConditions terms, which the
  game skips: window 8, Hide while Flanked), so the agent gets a plain refusal and loses no action. TargetConditions
  are left to the game: with the guard off it refused all four targets they rule out (window 9: Sleep at 48 HP,
  Healing Word on an undead, a swing at a corpse, Help on a healthy ally; InvalidTarget, nothing spent), so the
  guard no longer refuses on them, and a term it misreads can't refuse a legal cast. If IgnoreTargetChecks stays set
  on a cast (the engine then won't check its target), the guard reads the target conditions at the cast state and,
  when one reads false, stops the cast (fail closed) with "<spell> can't target that: <fact> (the game wouldn't check
  the target ...): stopped"; a cast that goes through anyway says so in `target_unchecked`. When the game refuses a cast, the result now gives the game's own reason
  (`SpellCastOutcome.Result`, e.g. "it can't be cast now (its requirements aren't met) (the game's CantCast)")
  instead of "no reason given", when the cast entity has one. At a ground point, the game's target reasons
  (MissingTarget, TooFewTargets, InvalidTarget) read "it can't be cast at that spot", because they can depend on
  hidden creatures there. An InvalidTarget at a creature adds the guard's reading of the spell's TargetConditions:
  the terms not read as met, in plain words, each marked "(not read)" or with the fact that fails it (window 8:
  Sneak Attack "needs ... the caster has advantage on a melee weapon attack (not read) or there is an ally of the
  caster ... within 1.5 m of the target"). The old guesses after a refusal ("probably just outside the engine's
  reach: step closer", "usually the shot's path is blocked ... try another target") are gone; they sent a Sneak
  Attack at 1.0 m into the same refusal twice. The other refusals and failures in the mod's actions and guard state
  facts only: the advice after them ("move closer first", "travel_to that spot first", "climb it yourself first",
  "pick a landing ...", "Read a Scroll of Revivify ...", "Never jump there again ...") is gone. A tool option is
  still named as what it does ("force=true casts anyway", "trespass=true walks in anyway", "its variants (which=)"),
  and facts about the game and the tools stay ("a Scroll of Revivify through use_ability gives both picks ...;
  Withers revives at camp", "it takes target=<its id>", "loot_corpse does", "interact on <ladder> climbs it").
  A status in a spell's conditions reads with the game's name: "the caster has the Flanked status" (it said "the
  caster has flanked"). A check flag that stays set is recorded: the done result carries `unchecked`, and the
  referee gets a `cast_unchecked` row with the flags, any rule terms the guard couldn't read for that cast, and,
  when IgnoreTargetChecks stayed set, the guard's reading of the target conditions at that target.
- Melee reach is now measured with the creatures' Move bounds (`AIBounds.Move`, 0.25 m for a medium creature), not
  their Stand footprint (0.5 m). One measure (`G.melee_reach`) serves the guard's range check, move_to's stop and its
  already-there test, and the walk into range before a cast. Window 8 (the engine checking): a 1.5 m greataxe swing
  was refused from 2.1 m centre to centre (10 of 10) and cast from 1.4 m. The guard had allowed 2.5 m, and
  `move_to target` said already_there at 2.1 m, so the agent could not close in. A plain `move_to target` now stops
  inside the mover's own melee reach. Window 9 measured the edge: the engine cast from 2.0 m and refused 2.05 m,
  which fits the Move radii (1.5 + 0.249 + 0.249 = 1.998 m); the Hit radii (1.9 m) were 0.1 m too strict. A guard refusal on a Shout's caster names "the caster" (it said "the target
  has flanked" for Hide).
- The guard's rule check reads the condition terms the launch-v1 casts use that it left unread before.
  - From the game's own helper scripts (Shared `CommonConditions.khn`): HasHelpableCondition (Help),
    IsCrowdControlled, MobileShootingCasterCondition, CanUseWeaponActions, HasHPMoreThan (Sleep).
  - Read directly: Player, Locked (Knock), HasPassive (Sculpt Spells).
  - IsProficientWithEquippedWeapon: the character's Proficiency flags against the equipped weapons'
    ProficiencyGroup flags.
  - IsImmuneToStatus: refused only when the immunity is listed; otherwise it stays unknown.
  - A condition ending in ';' (Grease) now reads.
  - A status-group term (`HasStatus('SG_...')`) never read as off before (a Lua `x and false or nil` slip), so it
    was never refused; it now reads.
  - Replaying the 199 launch-v1 casts gives the same 3 refusals as before (Prayer of Healing in combat) and no new
    one.
- A move in combat (`move_to`, `walk_toward`, `jump_to`) answers only after the casts its walk set off from the
  mover's foes have resolved, at most 8 s after the move ended, and its result names them under REACTIONS (who,
  what, the damage to the mover). Arena window 8, seed 7 m1: `move_to` answered "done, hp 20/20" 0.6 s before the
  opportunity attack it provoked landed (critical, 13), and the agent read it a call later as an ordinary enemy
  cast. Window 9 checked it live: the opportunity attack's cast starts only after the walk arrives (+0.33 s,
  +0.93 s), while the reactor's ReactionInterruptUsed fires before (-0.63 s, -1.30 s); so a foe's interrupt during
  the move holds it until that foe's cast starts (at most 4 s after the interrupt), then the cast holds it.
- A character knocked down (StatusType KNOCKED_DOWN or SG_Prone: PRONE, PRONE_GREASE, ...) during its own combat turn
  can't walk or cast through the harness, as a player can't: the game keeps it down until the status goes at its next
  turn start (Shared Status_KNOCKED_DOWN.txt PRONE: RemoveEvents OnTurn, RemoveConditions half its movement). w10 L6
  ST-P5(d): a harness move_to stood a prone character up at no cost beyond the metres walked. The guard refuses both
  before any order ("cannot move while Prone (the status keeps it in place this turn)", "cannot act while Prone (it
  did not stand up this turn: standing needs half its movement)"), and the movement figure shows 0. A knocked-down
  status without that condition gives its own effect, read from its RemoveEvents/RemoveConditions. Outside its own
  turn nothing changes.
  In a match, where every member's turn starts in the round's burst before any phase, the mod stands a prone member up
  at its own phase start for half its movement when it has that much (REVIEW-12 (a)); it takes that half itself unless
  the status's removal already did. The arena rules state the house rule for durations (an N-turn status lasts the rest
  of its round plus N-1 rounds) and the prone rule. Not run live: whether the game's removal of the status spends the
  half itself is w10 ST-P5(f) (`Ar.PRONE_DEDUCT` switches the mod's half off).
- `runner/launch_game.sh` checks the game build (`tools/ci/game_build.py` against `WANT_BUILD`): another build is
  refused, exit 6, also with `--dry-run`, unless `BG3AI_ALLOW_OTHER_BUILD=1`; when it can't tell, or an update is
  pending, it warns. `--no-bg3le` skips it. When the game exits the launcher prints the game log and the bg3le log
  paths and, after a nonzero exit or a logged crash, up to 8 `crash:`/`WARNING: resolve` lines per bg3le log; the
  exit status stays the game's. Issue #101: a crash at a save load's end with no build, bg3le info or logs to go
  on. The bug report template asks for `tools/bg3le_buildinfo.py`, `launch_game.sh --dry-run` and those logs.
- The runner reads the launcher's exit 6 as a refusal, not a game death: `GameBuildRefused` (a `LaunchBlocked`, so the
  run loop retries like a Steam or display refusal and the bench records no attempt), the log line, event and alert
  say "launcher refused: game build X, pinned Y" from the launcher's refusal line. Before, it counted as a launch
  that died and was retried until the crash-loop stop.
- bg3le patch 0013: bg3se's globals (`gStaticSymbols`, `gExtender`) are created at the end of bg3le's own setup
  (the first Osiris callback, once the engine heap is installed), not only by the ImGui overlay from bg3le's
  `vkCreateInstance` export. Issue #101: where the overlay never built (`BG3LE_IMGUI=0`, or Vulkan calls that
  don't reach bg3le's exports), the first entity read of a still-pending component crashed at the first server
  tick after Running (SIGSEGV at 0xa0 in `ThreadRegistry::RequestThreadIndex`); reproduced with `BG3LE_IMGUI=0`.
  bg3le with 0001-0013: sha256 e84d6044c057f3d8e3c4d8ce2259bac944fe873a18f6d5603d891a98e0be0f95, pinned by
  `releases/bench-v0.11.json` (was b7ecfd06, untagged and ungraded); `releases/bench-v0.10.json` is unchanged.
- bg3le patches 0014 and 0015, for a game crash in `Noesis::bg3le_ui::l_get`: a call through a held object that was
  already on the allocator's free list. 0014: `push_object` no longer raises the count of an object whose count is 0
  (its `OnDestroy` is running): it returns nil. `object_arg` holds a reference for the whole C call, and refuses a dying
  object with the existing "Noesis object is gone". A reference that would be the last goes to the UI thread's queue.
  0015: the crash log names the running Ext.UI call: its function, string argument, object, class, and the object's
  first word and count. Tested offline by `tools/test_bg3le_ui_refs.py`, which also requires the crash on the series
  without the fix. What freed the object in that crash is not known. bg3le with 0001-0015: sha256
  498efbceca3144922a77809be8a31412cf947e18f569828a31ffdbce8a0a6085, pinned by `releases/bench-v0.11.json` (was
  e84d6044); the v0.8-v0.10 releases are unchanged.
- bg3le patch 0016, for a wrong stats pool: on 14 of 685 kept launches the string pool scan took another array instead
  of the real pool at +32 from the rarity run (the 1512-entry array at -384 on 13, the 15754-entry array at -576 on 1),
  so GUID, Float and TranslatedString attributes had no pool, "attributes available" was logged anyway, and FixedString
  writes went into the engine's array. A candidate now needs the guid, float and translated pools after it (all 1333
  good scans in the logs have them, all 29 bad scans don't), and the log names the dice string that matched. With no candidate, attributes stay unavailable. Why the dice
  test passes on that array is not known. Tested offline by `tools/test_bg3le_stats_pool.py`, which also requires the
  wrong pick on the series without the fix. The runner reads the same from the launch's bg3le log
  (`LaunchWatch.stats_problem`): a game at the menu or at Running with a pool missing, or with no scan logged, is killed
  and refused with `StatsPoolsMissing`, with no relaunch. A crash found in that read counts as a game death. bg3le with 0001-0016: sha256
  d21546c06f5f307e6c8bd1f68ca3bf70bf95fb23ca54b809405ce4e8d1c16de9, pinned by `releases/bench-v0.11.json` (was
  498efbce), with its code_sha1; the v0.8-v0.10 releases are unchanged and keep the bug.
- Operator messages (the playthrough app's operator chat): with `BG3AI_OPERATOR_DIR` set, the bg3 server adds each
  pending message from `operator.jsonl` there to the next tool result the client gets, once, as `OPERATOR MESSAGE
  (from the person running this playthrough, sent HH:MM:SS): <text>`, and appends `{id, t, session, tool}` to
  `operator.delivered.jsonl`; a metrics record `{"type": "operator", "t", "tool", "ids"}` names the ids. Only the
  MCP layer takes them: a tool another tool calls and a batch step never do, so a batch carries them in its own end. Without the variable nothing is opened or added. No tool, description or rules text changes,
  so the served tool definitions and their digests stay the same. A bench run never has it: `LiveRunHost` drops
  every `BG3AI_OPERATOR_*` from the env a run gets, whatever the shell that started the bench exports.
  The harness version stays: the block appears only with the playthrough's option on. A session's `latency.json`
  has `operator_messages`: how many message ids its `operator` metrics records carried (0 without the option).
- The play `claude` gets `play/.claude/settings.json` through `--settings` (the container sandbox already did).
  Issue #101: Claude Code ignores a project's `permissions.allow` while its folder isn't trusted ("Ignoring 1
  permissions.allow entry from .claude/settings.json: this workspace has not been trusted"), so in a clone nobody
  had opened interactively every `mcp__bg3__*` call was refused and the session ended at once. The allow, the deny
  list and `--tools ToolSearch` are the same as before; the bg3 tools served don't change.
- 4v4 arenas with built teams, at levels 2, 5 and 12. A build file (`packages/bench/builds/`) generates its arena; both
  sides of a pair are copies given the same stats and kit. A rated arena compares
  each pair with a reference: a real hireling respecced and levelled through the game's own pages to that build
  (`tools/dev/arena_reference.py`, `probe_route_h.py`) and read live. `arena.setup` fails on any difference that isn't
  listed, row by row, in the build's `reference.accepted`, and on a host outside the tier's XP window
  (`mirror.party_xp`). Only a draft arena may lack references. Rated: `builds-l2-4v4-v1` (Fighter, Rogue, Barbarian,
  Ranger) and `builds-l5-4v4-v1` (Fighter, Bard, Wizard, Rogue). Drafts with no references that can't be played:
  `builds-l12-4v4-v1` and `builds-l5-4v4-team2-v1`. Every builds arena has a 90 s turn cap and can set its members'
  gap along the line (`location.line_gap`, default 1.5 m; these four use 1.25 m), with the fairness limits unchanged.
- The kit gives a copy its spell abilities, and the upcast rows a character's book gets from the game, up to its highest
  slot (`UnlockSpell(X,AddChildren,..)`). It waits out the copy's rebuild, so no passive lands twice, and fails when a
  part didn't land. `tools/dev/arena_scan.py` walks what every build can reach (items, class rows, kit, race, passives)
  over a checked-in stat graph, `tools/dev/arena_stat_graph.json`, of stats entry ids, their references and what each
  does against the arena's bar. `test_arena_scan.py` fails on a knock-down or side-changing spell. Chromatic Orb and
  the Quarterstaff (it unlocks Topple) left the Wizard builds, and a Wizard twin holds only its prepared spells, so
  what a reference learned beyond them (5 spells at level 5, with their upcasts) is accepted, row by row.
- Respec and level-up, which the references drive through the mod's character pages: a respec now applies its point
  buy, skills, expertise, passives, spell picks and equipment selector, and reads every pick back. Normal play's
  level-up changes too: `ui.level_up` waits up to 15 s for the intro (was 5 s; live, a Wizard's 5 s wasn't enough and
  the page stayed without panels), and it returns to the overview after the subclass and deity tabs, as it did after
  the feat tab.
- Reaction prompts in a match. A prompt belongs to the side of the character it asks: the HUD stays on a living team
  member so the prompt shows, and only that side sees it and answers it, by a row click where the game needs one. The
  rules text says so, in place of "a match never makes" that click. While the game is paused for a reaction, a side's
  orders and ends are refused and nothing is purged, and an order the pause caught reads INTERRUPTED. The runner reads
  for a hold before a turn cap, doesn't count time held, and declines a prompt left open past the cap
  (`arena_reaction_declined`). A stall while the game is held, or a hold or decline nobody can clear, ends the match as a
  fault, never as the acting side's forfeit. Known and open: an Extra Attack order sent after a decline, before the held
  attack lands, can answer `done` with `unrolled=` though its own swing then goes, and a refused or cancelled order's die
  is recorded on that caster's next attack. No grader reads either.
- Also in normal play: a cast that lands after a pause pays for itself, as the resource audit now waits for the cast's
  CastedSpell (a released Healing Word healed with its slot unspent). `react` with use=true says so when its prompt
  closed and its observers' resources hadn't dropped 4 s later. A swing the game took the cost of and then cancelled no
  longer says the game refused it.
- S6: `packages/bench/matrices/arena-s6-{l2,l5,l12}.toml`, one DeepSeek self-match per tier under one $1 budget file,
  graded and never rated, with no release. The L12 matrix plans no match while its arena is a draft. A matrix queue the
  operator closed (an `operator_stop` line) is refused before anything is charged or played.
- The served tool definitions don't change in this round, but match rules and `react`'s results do, so the harness goes
  to 0.5.0. `releases/bench-v0.11.json` moves that version, `mod_sha1` and `code_sha1`; its game and bg3le pins don't
  change.
- Also in normal play: `level_up` closes the page the game opens after a finish even when that page's intro has already
  ended. It used to keep such a page for the next call, and that page could lack the next level's selectors for good: a
  Battle Master's level 7 stopped with its manoeuvres "not offered", and reopened by hand the same page offered them. A
  page that ignores the close is still reported as `page_still_open`, and a page the game opens later than the first look
  is still carried, so a kept page remains possible. Each such level now takes a reopen: live, a 5.5-7.2 s intro on top of
  the close. The `closed` stage allows 12 s, so a long Finishing and a close don't read as a failure after the level applied.
- `level_up` reads the plan's skills, expertise and passives back, and won't finish without them even when the game calls
  the page complete. A level's expertise group can open full of the game's own picks, and the plan's toggles don't all land: a
  Rogue's level 6 opened on Deception and Sleight of Hand, and toggling Acrobatics then Athletics left Sleight of Hand and
  Athletics, with `done` and `complete`, where the plan said Acrobatics. How the game moved them isn't read. Now, only for a
  pick that didn't land, the group's unnamed picks come off as far as the picks lacking exceed its free room, never one the
  game shows as locked. `set.<group>_off` names the rows still listed that were selected before the toggles and aren't after
  them, including one the game took, and it's still there on the bridge's rerun after spell clicks. `plan.skills` now reaches the expertise group: a row the game shows disabled and
  unselected no longer stops the search for a name, so a name no group offers is reported as `not offered`. That search is
  shared with character creation's `plan.skills`. On a level-up, a `plan.skills` name a group holds as an earlier pick moves
  on to a later group that can take it, so naming a proficient skill at a Bard's level 3 takes an expertise pick; if none
  can, nothing changes and the result's `already_held` names it. Character creation still stops at the held row. A level-up refused as not complete now names a skill group short of its max (`3 class skills (plan.skills)`), where it said the page showed nothing open. A plan's skill or passive the page doesn't offer is now a failure, no longer `done`.
- A kit's subclass spell with no ability on its row or class reads the stats' ability, as a character's does (a Thief's
  Shout_SupremeSneak read None on a twin, Intelligence on the reference).
- `builds-l12-4v4-v1` and its build file aren't drafts any more, so its S6 matrix plans its one match.
- A kit gives a race's rows above level 1 up to its level, as a real character of that race has them: at level 5 a Drow
  twin holds Faerie Fire and Darkness beside Dancing Lights. Only `builds-l5-4v4-team2-v1`'s Ranger moves, and it's still
  a draft. Read live (2026-11-08): a twin casts each once, and a second try on a later turn is refused as on cooldown
  until a long rest, as a character's.
- `builds-l5-4v4-team2-v1`'s Barbarian (Wildheart) and Bard (Valor) become a Fighter (Champion) and a Bard (Lore): a
  twin can't lose a passive its class rows gave (`RemovePassive` does nothing to one, live 2026-11-07), and every
  Barbarian subclass and Valor remove one at level 3. Swords and Glamour fail the knock-down scan. Still a draft.
- `make_arena_save` refuses a build whose subclass rows remove a passive, naming the row: no call takes one off a
  twin.
- `builds-l5-4v4-team2-v1` has its four references, read live from respecced hirelings, and accepts by exact value only
  the rows L5's first team accepts (each build's weapon action DC; the Wizard's unprepared spells, book rows and Arcane
  Recovery upcasts). Its S4 and a scripted S5 passed (2026-11-08). It stays a draft until the owner rules on its
  classes and on rating it; its draft reason now says so.
- The arena scan (`tools/dev/arena_scan.py`, its graph and `test_arena_scan`) refuses a build that can apply a status
  whose flags (inheritance resolved) hold `LoseControl`, naming the way from the build's pick to the status (owner,
  2026-11-08: the game AI doesn't play in the arena). 45 statuses carry it. Of the played builds only the L5 and L12
  Battle Master reached one, Goaded by Goading Attack, whose holders lost their turns to the game's AI. The flag alone
  doesn't prove that: one Compelled Duel turn under it stayed the player's, and all 3 Goaded turns on record were twins.
- `builds-l5-4v4-v1` and `builds-l12-4v4-v1`'s Battle Master takes Sweeping Attack in place of Goading Attack: its own
  attack with an area damage roll, no status, no ally's action and no dropped weapon (Commander's Strike and
  Manoeuvring Attack hand an ally an action, Disarming Attack leaves a weapon on the ground; Trip, Pushing and
  Menacing were already out). The Fighter's references were read again and both arenas' S4 passed (2026-11-08), so
  neither file is a draft. Not read live: a cast of Sweeping Attack, and a match on either arena since the change.
- Windows, part 1 (the platform seam and the bridge on bg3se), on 0.19.0: on Linux nothing the agent sees changes.
  The harness can run on Windows with the Windows build of BG3 and Norbyte's Script Extender (bg3se); the launcher,
  the mod's bg3se paths, screenshots, input, the recorder and the docs follow in the next Windows changes.
  - `bg3ai.hostos` holds what differs by OS: file locks (msvcrt on Windows, so `bg3ai-mcp` and the runner import
    there), the profile, saves and Script Extender folders, the Steam root, process groups and their signals
    (CTRL_BREAK, `taskkill /T /F`), the game process lookup, and resolving a bare client name with PATHEXT.
  - `steam_paths.libraries` keeps a Windows library folder (`D:\SteamLibrary`) from libraryfolders.vdf.
  - The LuaDebug client speaks bg3se's protocol 5: handshake, message numbering, frame -1, and one-line `local`
    chunks sent as statements. bg3se serves one debugger client and pushes no jobs, so on protocol 5 the bridge keeps
    one connection, polls jobs, and the activity sampler, movie skipper and do_actions watch share the tools'
    connection from their first call (kept connection 0.07 ms p50 for a server eval, measured live on Windows,
    against 33.3 ms to reconnect per eval). bg3le keeps its pool of 4 and job push.
  - Text files are read and written as UTF-8 (Windows' default is cp1252): the reads and writes in the bridge, the
    bench, the harness, the playthrough app and the runner name `encoding="utf-8"`, and a scan test
    (`tools/ci/test_utf8_open.py`) keeps it so. Linux-only modules are left as they are. `tools/pi/dump_server.py`
    writes its prompt files with LF, and `.gitattributes` checks every text file out with LF whatever
    `core.autocrlf` says, so the pins (mod_sha1, the suite digest) hash the same bytes on Windows as on Linux.
  - CI: a portability lint (pyright as Windows against pyright as Linux, shrink-only allowlist) in the lint job, and
    a `windows-latest` job that installs the workspace, imports the MCP server, the run host, the bench and the app,
    and runs a named subset of the offline tests. `tools/ci/task.py` runs both.
- Windows, part 3 (the mod on bg3se), on 0.19.0. bg3le keeps its paths; one thing the agent sees on Linux changes:
  a `load_game` that ends without loading (failed or the mod's job timed out) closes the Load page it left open
  (only the retry path did).
  - Launch switches come from a runner-written `switches.json`, because bg3se has no `os.getenv`. The file is written
    only when the game runs on bg3se, no file means nothing dangerous is on, and the ready line names the stamp it
    read. It is removed after the game, and also when a game controller starts or the process exits while no game of
    this harness runs.
  - Job ticks, AutoSkip, saved settings and every command press run inside `Ext.UI.Defer`; a press outside it
    returns OK and the game does nothing. The bridge's synchronous client ops still read the UI from the debugger
    eval. Plain command parameters are boxed with `Ext.UI.Box` where the extender has it (without it, the level-up
    page closes by ESCAPE). Collections are read through `UI.count`/`UI.at`, CastOptions through `__Labels`, and
    localization handles and `ResStr_` keys as their text. Dialogue nodes are read without `Ext._Internal`.
  - `load_game` finds the save by its title in the Load page's whole save list, then presses Load and the Mod
    Verification box's Start Game. Steal is the game's Enter key with the item selected, `long_rest` selects the rest
    screen's supply rows itself, `new_game` re-reads the difficulty preset in its own tick, and AutoSkip and the
    objective markers load and tick inside the extender's rules. The pickpocket window and its items are read again
    in every job tick, `long_rest` waits up to 3 s for the rest screen's supply list, a character-creation or
    level-up pick is kept by its id, and `new_game` reads character creation off the screen when its job is lost.
    On bg3se `load_game` selects the save as the Load page's `SelectedSave`, and `create_character` checks the
    character in the world only after the load that follows Venture forth. On bg3se `load_game` also refuses, before
    pressing anything, a save with an identical copy in the save folder (the same save file, byte for byte): the
    game exited loading one.
  - `tools/install_mod.py` packs the mod, installs the pak under `Mods` and adds BG3AI to `modsettings.lsx` (backup
    first), and writes a build record beside the pak (`BG3AI.pak.json`, the mod pin's digest over the packed files).
- Windows, part 4 (the launcher, screenshots, input, the recorder, the doctor and the docs), on 0.19.0: on Linux
  nothing the agent sees changes. How to play on Windows is in docs/WINDOWS.md.
  - `bg3harness-winlaunch`, the Windows twin of runner/launch_game.sh: checks the exe, the bg3se pin, the debugger
    setting, the pak and the build, starts `bin\bg3.exe` directly from a terminal on the desktop, or through an
    interactive scheduled task when it runs from an ssh session or session 0 so the game still shows on the desktop,
    records its pid and stops only that pid (WM_CLOSE first, killed after 90 s). It refuses more than one BG3AI pak,
    and a pak whose build record (`BG3AI.pak.json` from `tools/install_mod.py`) is missing or doesn't match the
    checkout's `mod/`. The runner's game controller uses it on Windows, takes the game's identity from its record,
    finds Steam through tasklist, and skips the X display, bg3le build and stats-scan checks and the RAM watchdog.
  - On Windows a start save loads from the main menu's Load page (the game's Mod Verification box, then Start Game),
    never with `-loadSaveGame`, which drops a mod the save doesn't list on bg3se. The start saves are the same files
    with the same sha1 on both platforms.
  - Screenshots on Windows use DXGI Desktop Duplication (`dxcam`, a Windows-only dependency) on the monitor that
    shows the game. Input tools use SendInput behind `InputClient` where bg3se has no engine path, with the game
    brought to the front first. Yes/No boxes are answered with the game's own keys (RETURN for the default Yes,
    ESCAPE for No).
  - The recorder on Windows grabs the game window's DXGI output with ffmpeg's `ddagrab` and stops with `q`;
    `h264_amf` joins the encoder probe after `h264_nvenc` and before `libx264`.
  - The doctor and the panel's preflight have a Windows section (the game build, bg3se's pin and debugger settings,
    the pak and its modsettings entry, the desktop session, one capture and the encoders) in place of the Linux-only
    checks. The Linux doctor's output is unchanged.
  - The play and arena agents start suspended and run only once they are in a Windows job object, so killing the
    group also ends a client's MCP server; a Ctrl-Break exit counts as killed; a play client that resolves to a batch
    shim (`claude.cmd`) is refused, because cmd.exe cuts multi-line prompts. bg3se's `EVAL_ENGINE_NOT_READY` is waited
    through as the game loading.
  - The playthrough app: play/memory is a directory junction, memory files are written with LF line ends (CRLF hid
    a deletion from the memory lint), the keeper kills its client through `bg3ai.hostos`, and the session review
    starts without `nice`.
  - A pid check on Windows asks `hostos.process_alive` (the series view, the app's live view and `play.py status`):
    `os.kill(pid, 0)` there is CTRL_C_EVENT, a Ctrl-C to every process on the console.
  - `mod_tree_hashes` keys mod files by their `/` path on every OS, so a Windows checkout gets the same mod_sha1.
  - `python -m bg3harness.windows_pins` measures a release's `platform_pins.windows` on a Windows install, and
    `python -m bg3harness.acceptance` runs the acceptance list (launch, attach, read state, move, dialogue, combat
    turn, save/load, recorder) through the run host and the real bridge.
  - The offline tests pass on Windows: Linux-only features skip there with a reason; nothing is skipped on Linux.
- Windows, part 5 (the runner on bg3se), on 0.19.0. Linux and bg3le are unchanged.
  - bg3se has one debugger client. The bridge's Game keeps its connection while evals come back to back and closes
    it after 0.3 s idle or 1 s held, so the runner (its movie skipper and checks, one shared connection per process)
    gets the slot in turn; a runner check waits for a busy slot within its own timeout, and a refused connect still
    raises at once (the menu load falls back to `--load`).
  - The runner doesn't restart itself on Windows when its own code changes (`os.execv` starts a new process there,
    so the handover and the series lock wouldn't carry over): it logs that it keeps the running code.
  - The runner refuses to load a save that has a byte-identical copy in another folder, as the agent's `load_game`
    does on Windows (bg3se exited loading one). It checks before any launch and again in the menu load (Steam Cloud
    can restore a copy after the launch), logs the refusal and stops with a launch block naming both folders (the run
    loop retries later; nothing counts as a crash). Its menu load no longer sends the copies
    list, which the mod doesn't read.
  - Subprocess pipes the harness reads as text decode UTF-8 by name; on Windows the Python processes it starts run
    in UTF-8 mode (`PYTHONUTF8=1` unless set) so they write what the readers decode, and Windows' own console tools
    (`tasklist`, `taskkill`, `schtasks`) are read with errors replaced.
  - A Windows run pins the executable its renderer launches (`BG3AI_RENDERER`: vulkan `bin/bg3.exe`, dx11
    `bin/bg3_dx11.exe`); `BG3AI_GAME_EXE`, which nothing set, is gone.
- When `claude auth status` gives no login status, the bench's login refusal names only its exit code and the config
  dir, none of its output: that output can name the account, and the refusal goes into run logs, jobs and runs.jsonl.
- Windows, parts 1-5, the login refusal, the machine id hash in `pins.platform.host` and the QA round-2 fixes: the
  harness code and the mod changed, so `releases/bench-v0.11.json` pins the new code_sha1 (e2e90b71) and mod_sha1
  (2c638770). No published run cites the pins they replace, so suite.json doesn't change; the suite digest and
  bg3bench 0.11.0 are unchanged.
- The LuaDebug client sets the connect's seq before it sends the connect (round 2026-12-13). bg3se's connect reply
  carries no reply seq, so a reply the reader thread handled before the send returned matched nothing, and the
  connect waited out its timeout ("no connect response", the CI flake of
  `test_a_loaded_server_and_bg3le_are_asked_as_before`). The runner also logs a play setting the mod answered with
  errors (`ui.settings` lists a switch it could not set in its reply instead of failing the call), so a run log says
  whether tutorials were turned off (QA Q7-24).
- The game build pin moves to Patch 8 Hotfix 11: Steam buildid 27290467, game version 4.1.1.7854485 (owner, 2026-12-13:
  "we need to move to the newer version"). Steam has installed it since 2026-12-10; we found no patch notes.
  `WANT_BUILD` in `tools/dev/first_launch.sh`, `PINNED_BUILD` in `bg3harness.preflight`, the build's fingerprint in
  `tools/dev/game_fingerprints.json` (fingerprint cc7aebc1c0f5b8e2), its depots in docs/GAME-UPDATES.md, and the build
  named in README.md, docs/SETUP.md, docs/BENCHMARK.md, docs/HUMAN-BASELINE.md and runner/README.md. GAME-UPDATES.md
  step 3 (bg3le resolve: no `WARNING: resolve:` line, game version v4.78.54.485) passed on a Debian 13 machine with an
  AMD RX 6800-class GPU (native Linux build, English) on 2026-12-16. Step 4's offline part ran on a machine without the
  game (it needs none): `acceptance.py --check` (its 8 checks that need no save pass, as on the game's machine; the
  other 7 need the acceptance saves), the Lua suites and the offline suite. Step 4's live acceptance was not run: its 7
  `Claude-*` acceptance saves exist on no machine of ours. In its place, one bench start save was loaded and `smoke.py`,
  `check_vis.py`, `check_act.py` and `check_se.py` ran on it, compared with Hotfix 10 at the same save on the same
  machine: smoke 0 failing, check_vis 0 FAIL 2 WARN and check_act 0 failures on both, check_se 10 PASS 1 WARN 0 FAIL
  against 8 PASS 3 WARN 0 FAIL. Steps 5 to 7 (the fake-mod fixtures recorded again, the stress matrix, the start saves
  with their oracle and baseline runs) were not run for this move (owner, 2026-12-13). bg3le: no patch changed.
  bench-v0.13 is the first suite on this build.
- `tools/build_bg3le.sh` builds the same `libbg3le.so` bytes from the same sources, however the repo is cloned
  (checked on two Debian 13 machines, not on another distribution: docs/SETUP.md). The repo is mounted at `/bg3ai`
  in the build container and SOURCE_DATE_EPOCH is the bg3le commit's. The sniper SDK is pinned by digest
  (3.0.20260805.254768) and a sysroot unpacked from another image is refused. The builder image
  is pinned (debian trixie by digest, packages from snapshot.debian.org 2026-12-13 at exact versions, its own tag
  `trixie-20261213`). The externals bg3le's `fetch-externals.sh` clones at a branch HEAD or a tag (imgui, lua-dos,
  rapidjson, tinycrypt, optick, glm, Vulkan-Headers, abseil, protobuf) and the LLVM runtimes are checked by commit, and
  the Noesis SDK zip by sha256 over https. imgui's HEAD stopped compiling with bg3se's `Vulkan.inl` on 2026-11-11, so
  every fresh clone's build failed before this. The build container is named and killed when the script ends. The
  version bg3le compiles in is the bg3le commit and the patch series' sha256, passed by the script (patches/bg3le/0017).
  bg3le ran `git describe` in the container, which said `unknown` in a clone with borrowed objects and `v0.3.6-dirty` in
  a plain one, so two machines built different bytes. BUILDINFO's `builder:` line names the image and its package
  list's sha256: the image id changed between two cached builds of the same Dockerfile. A run records the sha256 of the
  library's own bytes (the file `$BG3AI_BG3LE_LIB` names), not BUILDINFO's `sha256:` line: a BUILDINFO copied beside
  another library passed the release's bg3le pin.
- A root `.python-version` pins the repo to Python 3.14, the one CI tests: a fresh uv 0.13.15 picked 3.15.3. The
  doctor's `python` line names the version uv runs the repo with and WARNs when it isn't that one. On a machine
  with no Steam install of the game, the `updates` line is one short PASS: Steam has nothing to update. Before,
  it was about 400 characters on Steam offline mode and AutoUpdateBehavior (walk 2, M2 and minor 8).
- When Steam's appmanifest names the pinned build, the build check also compares the game's executable with that build's
  recorded fingerprint (its size, then the sha256 of `bin/bg3`). Another build's files copied over an install Steam had
  updated to the pin, such as Hotfix 10's depots over Hotfix 11, counted as the pin; now the doctor's build line fails
  with "let Steam verify the game's files", `tools/ci/game_build.py` says another build, and a run's pins record no
  build. A build whose fingerprint is not recorded yet (a placeholder entry) gets no such check; `tools/dev/pin_move.py`
  records it from the install (review-hotfix11-prep M4). `runner/launch_game.sh` passes `BG3AI_GAME_FINGERPRINTS`, when
  set, to that check as its fingerprint file: its tests' fake game, installed as the pin, records its own executable
  there, since Hotfix 11's recorded fingerprint names the real `bin/bg3`. Set, the launcher warns that a run's pins
  check the game against the repo's file only, so a game that only the variable's file accepts plays a run that won't
  count, as BG3AI_ALLOW_OTHER_BUILD warns (round 8 N1).
- `tools/dev/game_fingerprints.json` is in the code digest (`pins.CODE_TREE`). A run's game_build is checked against
  that file, so a committed edit that recorded another executable as the pinned build kept the release's code_sha1, and
  the run counted. Such an edit now moves code_sha1, and P02 rejects the run ("the code differs from the release's").
  bench-v0.13's code pin moves with it. bench-v0.12's does not: it is the digest of its tag's code, played from that
  tag. `tools/dev/pin_move.py --write` says that writing the fingerprint moves the code pin of every release on the
  build (review-hotfix11-prep round 8 G1).
- A `play.py run` child of `play.py bench run --runner legacy` (and resume and start-states) no longer exits at its
  runner lock. play.py bench holds `runtime/runner.lock` for the whole matrix and plays each job as such a child, whose
  own lock refused with "another runner is already active", so every job ended as "no run record (play.py exit 1)".
  play.py bench now names the held lock's descriptor in `BG3AI_RUNNER_LOCK_FD`, bg3bench's legacy adapter passes that
  descriptor to each job, and the job's `play.py run` goes on under it once it is runtime/runner.lock and its lock is
  held. The lock stays held while either process lives: if play.py bench dies while a job plays, a second runner is
  still refused until the job ends. It stays held across the runner's self-restart too. POSIX only: on Windows nothing
  is handed over, so a job there still refuses as a second runner (read from the code, not run on Windows). Checked
  offline with real processes; no legacy bench run was played (review-hotfix11-prep N5, N5-1, N5-2). A process that
  has the variable but not the descriptor (a descendant other than a job) passes nothing on, where its job start
  failed with "Bad file descriptor" (N6-2).
- A runner refused at `runtime/runner.lock` leaves the holder's pid in it. It opened the file for writing before it
  tried the lock, which emptied it, so after a refused `play.py run` the panel no longer showed or could stop the
  matrix `play.py bench` was playing (review-hotfix11-prep N6-4).

- Fixes from the 2026-12-16 walks through the setup on a fresh Linux machine and a fresh Windows PC (bench-v0.13 PR):
  - The doctor's `updates` WARN says why Steam's offline mode is unknown when loginusers.vdf has several remembered
    accounts and none marked MostRecent, or no account at all, and still gives Steam's reason for not being offline.
    Its `vram` WARN without nvidia-smi says on Linux what it says on Windows: VRAM wasn't checked because only
    nvidia-smi is read. With no node, or a node older than 22.19, it prints a `pi` WARN saying pi needs a newer
    Node.js, as WINDOWS.md says it does.
  - On Windows the doctor's install fix no longer asks for the native Linux build, its build row no longer names
    bg3le, and its `win-mod` fix no longer asks for `core.autocrlf false`: the repo's `.gitattributes` checks the mod
    out with LF. `bg3harness.windows_pins` says to clone again when mod/ has CRLF files, as WINDOWS.md does.
  - `tools/steam_paths.py buildid` says "download not finished" and exits 3 while Steam is still downloading the game,
    instead of printing buildid 0 with exit 0.
  - `winlaunch --first-start` starts the game once without the mod while `modsettings.lsx` doesn't exist yet, and is
    refused once it does. With Steam's own start failing, winlaunch and install_mod.py refused each other: each
    waited for the other to run first. Not yet tried on Windows.
  - `tools/smoke.py` prints UTF-8 on a console that isn't (Windows' cp1252 raised UnicodeEncodeError), and
    `tools/check_all.py` imports on Windows.
  - WINDOWS.md covers a Node.js install without administrator rights, that the doctor may pick h264_nvenc on an
    NVIDIA card, that check_vis, check_act, check_se and check_all are Linux dev tools, and, under known limits, that
    a game started under a PreferSystem32 parent loads System32's DWrite.dll and runs without bg3se. SETUP.md names a
    Node.js 22 route for Debian 13, whose nodejs is 20.19.2, and `BG3LE_MEMORY`.

### Benchmark (`packages/bench`)

- Statistics: Wilson intervals, pass^k, a two-level bootstrap, paired differences and the luck covariate.
- Goal predicates and graders over `facts.jsonl` v1, the do-nothing check and the progress curve.
- Sandbox method attribution (trade, pickpocket, loot, quest), reported beside the verdict and never graded.
- Run manifest, run result and release results as versioned JSON Schemas with builders. Every manifest and every run in
  `results.json` cites the harness, bench and suite versions (the harness one is null when neither the runner nor
  the record's pins give it).
- Versions: `bg3bench.__version__` from the pyproject, the suite version `bench-vX.Y` derived from it with its files
  pinned in `suite.json`, and the versions in every run record's pins (a series refuses a run of another harness or
  suite version unless `--allow-version-drift`). A release refuses runs of two suite versions or of a suite other
  than its `bench_tag`; the leaderboard shows the suite and each row's harness versions.
- Scenario schema v2 (family, holdout, goal or until, game settings, dice seed, realtime or turn-based timing,
  requires, conditions) and a loader that converts the v1 files. The think-pause is gone: the ESC menu does not
  pause BG3 (D7).
- The v2 scenario set, each scenario with a closed-book quiz. Suite versions so far: bench-v0.1, the first set
  (`nautiloid`, a 45-minute `act1_gold_1000` sandbox, fights and choice scenes from claude-run-2's game points);
  bench-v0.2, five fights with a Tactician twin (28 scenarios, 15 fights); bench-v0.3, the start saves made in the
  live game on 2026-10-22 (research/ovh/live6.md §2) and the start notes corrected to what those saves hold. 17 of
  the 27 save starts are ready. Four saves are made but not registered (the save inspector refused them on false
  positives), `fight_act2_house_of_healing` has none yet and the Tactician twins wait for theirs. The matrix skips
  a scenario that isn't ready and lists it with the reason (`start.not_ready`, or no start save). bench-v0.4: a
  run an endpoint served outside its profile's `[routing].only` is invalid (`off_route`) and rerun; the manifest's
  `model.served` lists the providers and pi's thinking levels after its clamp.
  bench-v0.5: a run of a seeded scenario whose seed the game didn't apply is invalid (`unseeded`) and rerun, and its
  manifest's `seed` is the one the game applied (null when none).
  bench-v0.6: every scenario tells the agent its task and how it is scored (`task`, `scored_by`, first in the
  kickoff), a goal run ends once its live verdict decides it (or at the time cap, which the kickoff names; no "play
  until WRAP UP NOW"), and every scenario but the choice scenes plays a neutral brief with light roleplay
  (docs/BENCHMARK.md §2).
  bench-v0.7: maximise scenarios (scenario v2 `maximise: {fact}`): no goal and no pass, the run plays its whole
  time cap and scores the fact's gain over it (`graders.measure`; result.json `score`, `passed` null, left out of
  every pass rate). `act1_gold_max` (act1_gold_1000's start save, 45 min) and its Act 3 twin `act3_gold_max` (its
  start save not made yet); act1_gold_1000 keeps its target (user, 2026-10-25).
  bench-v0.8: every start save's avatar is a half-orc paladin, so the save scenarios' character brief says so (it
  said half-elf); a save-start run renames the avatar to the scenario's character (the saves still load as
  "Claude", live B1). `act3_gold_max` has its start save (`Tav-30251267957__SCN-act3_gold_max`): Gale level 6 at
  camp, the avatar with a level-up to 8 pending, max HP halved by the Explorer -> Balanced switch. A party wipe
  (every party member dead or downed: the Game Over screen) ends every run: a goal not passed by then fails
  (`graders.verdict` "wiped", a `{"wipe": true}` violation), a maximise run scores its gain up to the wipe; a run
  whose game loaded a save that is not its start save or its own is invalid (`foreign_save`). Pinned into the
  unreleased bench-v0.8 (diverse-2026-10-25 plays it; its earlier records can be regraded). A fight scenario passes
  only when its own fight is won: its goal is `{"combats_won": {"gte": 1, "enemy": re}}`, a won combat in which a
  character outside the party whose name matches the regex died (`kill` or `died` events, `facts.State.won_kills`);
  `{"combats_won": {"gte": 1}}` passed any won combat (diverse-2026-10-25 Haiku x `fight_act1_windmill` killed a
  sleeping Scrawny Bugbear in 1.1 min). `facts.py` is a suite file now.
  bench-v0.9: the launch runs were graded under bench-v0.8 against `releases/bench-v0.8.json`, which is frozen
  now (a test pins its sha256). bench-v0.9 has the same scenario and grading files (suite.json `shared` pairs the
  two versions, so they may pin one digest) and its own release file and start save keys (`saves/bench-v0.9/`);
  the mod and bg3 tool changes after the launch are pinned in bench-v0.9's release, never in bench-v0.8's.
  bench-v0.10 (bg3bench 0.10.0, harness 0.3.0, 2026-11-02): `releases/bench-v0.9.json` is frozen as it was for the
  fights-v09 re-run (a test pins its sha256). The scenarios and graders are bench-v0.9's; results.py adds the
  optional `recovered_launches` to result.json (below; no score effect), so bench-v0.10 pins its own suite digest.
  Its own release file (`releases/bench-v0.10.json`: mod tree 6ec901b5, the same 81 bg3 tools, new prompt hashes for
  pi, claude and pi without screenshots) and start save keys (`saves/bench-v0.10/`, the same save files). Its
  conditions also pin the served tool definitions, `tools.defs_sha256` (release v1, optional; release.defs_digest:
  each served tool's tools/list entry, whole, canonical JSON), and C02 rejects a bundle whose `bg3-tools.json` hashes
  otherwise; bench-v0.8 and v0.9's releases have no such field and keep checking names only. What changed for the
  agent (bridge/CHANGELOG.md, 2026-11-02, and docs/FAIRNESS.md):
  - Walks out of combat return at their end: `move_to`, `walk_toward`, `travel_to` (and a far `move_to`) default
    to `wait=true`, `route(go=true)` always blocks (it has no `wait`), and they return what `wait_for` on the walk
    returned, with its early stops, CHANGES and the minimap block; a walk still going after 90 s returns its
    progress and the id `wait_for` keeps waiting on. `wait=false` keeps the old pipelining.
  - travel_to and regroup name what the trip passed: a PASSED line before CHANGES (what came into view at a leg's
    end and is out of view at the trip's end, not in the agent's last view; nearest first, up to 6).
  - The leader's `travel_to` doesn't re-chain or wait for a member more than 24 m away at the trip's start (said
    once: `not with you: e1 Shadowheart 77m (unchained, stays there)`; one already chained stays chained, so the
    game's follow can still bring it), checks for stragglers only after legs that don't arrive, gives a
    straggler's walk back 30-60 s for the gap (was a flat 30 s), and a stop on a straggler says how its walk back
    ended (was a guessed "stuck on a ladder, gap or door?").
  - Out of combat a batch ends with its first walk step: `do_actions` runs (`queue_actions` queues) the steps up to
    and with the first `move_to`/`walk_toward`/`travel_to`/`jump_to` and lists the rest as not run (not queued);
    batches without a walk, or with the walk last, are unchanged. A walk step with `if`/`unless` ends the batch only
    when it runs (the steps after it then say "not run").
  - Every walk end out of combat and every `look` carry the minimap block (OBJECTIVES with distance, direction and
    height, WAYS, the 3 nearest unvisited LEADS), also after a walk that stopped short.
  - `roll_check` returns a failed roll with the roll screen open; a reroll is its own call, `roll_check(reroll=true)`.
    `reroll_on_fail` is removed (it spent Inspiration before the failure was seen). A reroll on a success is refused
    and presses nothing.
  - `trade(sell="junk")` names every item it sold (SOLD, by name with count and gold) and counts what the junk rule
    kept back (KEPT).
  - Known ground (FAIRNESS.md) from the camera: ground within 16 m of the leader (what the default camera shows at
    16:9, measured live; owner D448; earlier bench-v0.10 builds used 40 m) or within a member's own Sight (~18.5 m)
    with a clear eye ray, and ground up to 15 m below an
    edge at up to 41 degrees, the camera's measured pitch (was 4 m, 45 degrees). route, travel_to,
    walk_toward, path_preview, WAYS, jump solvers, move_to/jump_to's "not in view" and hazard names follow it.
    Characters and items keep the Sight stat.
  - At night in camp, `long_rest`, camp leave and `fast_travel` from camp refuse before pressing anything while the
    camp story still wants a talk, and name who (the "!" over them; someone out of sight as "someone not in view"),
    instead of failing 30 s later. At night camp, get_status and look show the camp "!" over the characters in view
    in their TALK line. `long_rest` (and the sleep press of camp leave and fast_travel) refuses at once while the
    game menu is open.
  - `use_ability` on a spell container lists the variants that read as a spell's stats entry and says how many
    entries didn't (after one more read); with none that reads it refuses without names. The raw text is never shown.
  - `talk_to` / `interact` on a target past reach or out of sight walk there and then talk or use it in the same
    call; a walk there that stops short runs no step and says so (`not run (the walk there stopped before
    arriving)`); one still walking at the ~90 s budget queues it for the arrival. `do_actions` ending at its walk step
    carries the minimap block too, and a blocking walk that its walker's own conversation ended says it ended. A
    travel_to inside another call (route go=true, a far move_to, a walk there) counts its budget from that call's
    start.
  - Combat output lists the harmful clouds and surfaces a party member sees within 12 m (`HAZARD` lines, as `look`):
    `get_combat_state` every call; the turn block and a combat action's result when the patches in view changed.
    Nearby rows, party rows and CHANGES say who starts or stops concentrating (`concentrating on Cloudkill`).
  - An answer the game ignores for 3 s is pressed once with its bound number key, and the result says so (`note=`);
    the settle after an answer compares the whole node, so a list scrolled during the wait isn't taken as answered.
    Answer rows pair with the game's answers by the answer index each row carries (its AnswerIdx; window 5: the
    number a row shows read only '.'), so a list with a wrapped row is answered with its tags (window 4: Lae'zel's
    cage counted 7 rows of 6 and the press was ignored); with no readable bound key, the ignored answer gets the
    number key it shows.
  - `flee` fails at once with the reason the greyed-out Flee button's tooltip shows (`FAILED: the game won't flee
    now (Flee is greyed out: Enemy too close! (10.6/27 m))`), with no command or cursor search, and runs each Flee
    command name once (window 4: 48 s before failing). When the tooltip's own fields are empty, the reason comes from
    the game's flee state (FleeCapability: the flags in words, nearest enemy / distance needed: `Enemy too close!
    (2.3/27 m)`; window 5 said `the game gives no reason`).
  - Attacks and saving throws cast by the harness roll their dice (above, under Harness): before, they never
    rolled, so bench-v0.10 results are not comparable with bench-v0.8 or v0.9 results for scenarios with fights.
    rolls.jsonl gains a row per attack-roll cast with its `cast_roll` (d20, total, DC; a saving throw's goes to the
    saver's row), kept out of `natural`/`dc` so the luck covariate is unchanged; a death or concentration save has no
    skill. A cast that went through without its roll is done with `unrolled`, and the referee records `cast_unrolled`.
  - Harness casts are checked by the game's own rules, and melee reach is measured with the creatures' Hit bounds
    (both above, under Harness): a cast the game refuses says the game's reason, a check flag that stays set gives
    `unchecked` and a `cast_unchecked` referee record. facts v1 has the `cast_unrolled` and `cast_unchecked` events
    (compatible extension), so F03 accepts bundles that have them. A cast whose cast state was made counts as
    started; one the game holds paused for a reaction is reported interrupted (paused), not purged as never started.
  - `react(use=true)` on a prompt with one interruptor and one row (Reckless Attack after a natural 1) clicks the row,
    as a player does (window 6: Accept closed it without the reaction; window 7: the row's command left it up).
  - `ui_action` refuses commands that would change the difficulty, its settings (Karmic Dice ...), the ruleset or the
    game options; every attempt is a `rule_change` referee record (facts v1 compatible extension; REVIEW-5 F8).
  - The game's mouse is the harness's from a run's start (`gio.take_input`): the operator's pointer no longer reaches
    the game or edge-scrolls the camera (window 7).
  - A fall down a drop link of the walk's own route is no longer failed as an engine teleport, and `end_turn`'s End
    Turn press refused by the busy UI is asked again after the cooldown instead of failing at once. Any fall of a walk
    (at least 1.5 m down, no longer across than down, up to 8 m, not onto the walk's end) goes on as the walk
    (`walk_fell` event); the engine's no-path snap across to the walk's end is still blocked. A busy answer that came
    after the End Turn press ran checks whether the turn moved on, as after any press, before failing.
  - An enemy's spell on first sight in a fight (cast in view, or a row showing it concentrating on it) gives a
    `spell_info` line with what its tooltip shows: the game's description with its numbers filled in, then level,
    concentration, range, area, save or attack, damage and duration from its stats (act2-fights-analysis fix 4).
    Its damage uses the caster's numbers where the tooltip's number can be rebuilt: `LevelMapValue(...)` at the
    caster's level. A weapon formula is not resolved (the off-hand rule, versatile weapons and the caster's own damage
    boosts change it; REVIEW-13), so it is left out like any part that stays a formula (one log line). No
    spell_info for an action every party member has in its own spellbook and that isn't a spell (Main Hand Attack,
    Ranged Attack, Jump, Dash), and a Shout no longer fails it (w10 L2).
  Metric definition change: a tool call counts as async only when its own background job is still running when the
  call returns (bridge metrics_record.py). A blocking walk's job starts and ends inside the call, and a walk that
  ended in the 0.3 s settle window no longer counts. Async % and the latency figures built on it are not 1:1 with
  bench-v0.9 or bench-v0.8 runs.
  The behaviour card shifts with blocking walks too, with no change in play: the `wait_for` calls that followed walks
  are gone and a walk's time is inside its own call, so calls per minute, the read share and the think gaps (tool
  result to next call) are not 1:1 with earlier suites. `moves.refused` now reads a walk's own lines only (not its
  EVENTS, CHANGES, PASSED or minimap block: a companion's queue failing during the walk is not the walk's refusal),
  and a walk's own result now carries its outcome, which earlier suites reported in the `wait_for` after it.
  Invalid-run rule: a `launch_failed` before the run's run_start that relaunched the scenario's own start save is
  the run's note (run record `recovered_launches`: t, attempt, save, error), not a harness failure; a launch failure
  after run_start, or for a new-game start, still voids the run (bg3harness runs.recovered_launch). Records written
  before it keep their failures, so re-grading a bench-v0.9 record doesn't change its validity. result.json
  discloses such launches in the optional `recovered_launches` (result v1, [{t, attempt, save, error}]; absent when
  none).
  Evidence video and panel: a blocking walk's timeline entry shows the walk's outcome, not its start line; results the
  bridge reports as failed (FAILED/REFUSED lines, bg3harness triage.failed_lines) are marked as fails; the local
  panel's results list shows a run's recovered launches.
  What a valid bundle is (REVIEW-4, 2026-11-03; bench-v0.10 and later: the job validates a suite at its released
  commit, so bench-v0.8 and v0.9 submissions keep their rules):
  - P02 also requires the code the release pins: release pins `code_sha1` (optional in release v1;
    bg3harness.pins.code_digest, the git blobs at HEAD of bridge/src, runner, packages/harness/src, play, tools/pi
    and uv.lock, tests left out) and the run's `pins.repo.code_sha1` must equal it. packages/harness/src and uv.lock
    are dirty-checked now too. The release is rebuilt whenever that code changes (the release test says so).
  - New check C04 (reject, panel and job): every process's session_start and init name the manifest's model slug,
    and the effort the usage/result events say was served is the declared `reasoning_effort`. launch-v1's 36
    DeepSeek runs declared `medium` and pi served `high` (the DeepSeek profiles' thinking_level_map has no medium
    and pi clamps up), so the three DeepSeek pi profiles (deepseek-flash, deepseek-v4-pro, deepseek-v4.1-flash-pi)
    now declare `effort = "high"`: their bench-v0.10 rows read high, and launch-v1's DeepSeek row (declared medium)
    is not 1:1 with them by label, only by what was served.
  - X03 rejects a save start whose first load mark is not the release's start save folder.
  - F03 also rejects a bundle.json whose `attempt.cell` is not `<scenario>/<model slug>/<condition>` of its own
    manifest (X07 picks its reference runs by the cell). All 146 launch-v1 bundles pass.
  - results: a leaderboard row is (client, model, reasoning effort, condition); runs, groups and the ranking's
    models carry `effort` (results v1, optional). The suite digest is re-pinned under bench-v0.10 (no score moves
    for runs of one effort per model).
  bench-v0.11 (bg3bench 0.11.0, 2026-11-05): `releases/bench-v0.10.json` is frozen as merged and graded (the
  v0.10 pilot; a test pins its sha256). A maximise run's kickoff and the gold_max scenarios no longer say the run
  always plays all its minutes, so a maximise score can move: bench-v0.11 pins its own suite digest. Its own release
  file (`releases/bench-v0.11.json`) pins the night follow-up's mod tree, tool definitions and served prompts, and
  its start save keys are `saves/bench-v0.11/` (the same save files as bench-v0.10). What changed for the agent is
  in bridge/CHANGELOG.md (2026-11-04 night and 2026-11-05 entries). The five Tactician twins and
  `fight_act3_sarevok` got their start saves before the suite was tagged: new scenarios to run, no existing score
  moves. `fight_act1_gith_patrol_tactician` is a holdout, so its save stays out of saves.json and the release.
  A maximise run its end rule ended before the time cap is recorded as `ended_by_agent` (run record, facts' run_end,
  result.v1 still, the render's ENDED BY AGENT ending), not `timeout`; its score is computed as before, and older
  runs keep `timeout`. results.py lists the new outcome. Both changes share bench-v0.11's second digest (no score
  moves; the version stays 0.11.0, untagged and ungraded, as bench-v0.10's second digest did).
  A maximise run now ends and scores only at the game's Game Over screen (graders.measure, and the live verdict of a
  run with no goal). It used to stop when every real member read as dead or downed, which the facts see only if a read
  lands in that moment, while the prompt says "A party wipe (the Game Over screen) ends it sooner". In the v0.11
  pilot's two gold runs a defeat sent the party to prison with no Game Over, and one missing `downed` record decided
  the score. Goal runs keep the wipe rule. This can move a maximise score, so by the rule above it would be a new
  minor; it is bench-v0.11's third digest instead because v0.11 is untagged and has no published results. bench-v0.8's
  published scores and results-144.json don't change.
  A run its agent left with time on the clock and no cap hit is recorded `agent_exited` (run record, facts' run_end,
  result.v1 still, the render's ENDED BY AGENT ending), not `timeout`; older runs keep `timeout`. The v0.11 pilot's two
  gold runs read `timeout` at 39.1 and 42.5 of 45 minutes. results.py lists the new outcome: bench-v0.11's fourth
  digest, no score moves.
  `deaths.downs` (facts.party_losses) also counts the referee ring's `party_down`, one per member until a read shows
  them up, with the poll's read of that same down not counted again. `wipes`, `State`, every goal and the score stay
  on the poll: bench-v0.11's fifth digest, no score moves. Known gap, ruled 2026-11-09: a capture the poll never saw
  as a whole-party down still reads as a won combat in a `combats_won` goal, as before (none on record). Reading the
  ring there would fail at grade a run the live verdict had ended as passed, and a last member's down and straight up
  just before a win would grade the win as a defeat.
  The arena grader's forfeit streak skips a forced turn carrying `excused`, as it does `charged_cap`: the runner and
  the grader read the same run. `arena.py` isn't a suite file, so no digest; no match on record carries it.
  fight_act1_windmill (and its Tactician twin) is won only by a combat with Fezzerk among the dead: the goal's enemy
  is `^fezzerk$` instead of any goblin or worg, and the task and note name him. The goblin pack east of the windmill
  passed the old goal and is another fight (claude-run-2's Opus fixture and the v0.11 night's Haiku r2 won only it).
  bench-v0.11's sixth digest; only these two scenarios' digests move in its release, so runs of the other scenarios
  still match it. The night's two windmill runs (sol, Haiku) no longer validate (P01).
  An arena matrix file may set `first_repeat` (default 1): its repeats are numbered from there, with the seed of that
  number. The v0.11 division files go on from the placement round's repeat 1 with `first_repeat = 2`, so no division
  pairing reuses placement's dice. `arena_matrix.py` isn't a suite or code-pin file, so no digest moves.
  bench-v0.11.1 (2026-11-19, bg3bench still 0.11.0) is bench-v0.11's runs re-graded with two rules the owner set after
  them. A fight target who surrenders, which ends the combat with him alive, and is executed in the dialogue after it
  counts for the won combat: a death within 60 s of its end (`AFTER_COMBAT_S`), before another combat, with the party
  standing (owner 2026-11-18; v0.11 windmill's Fezzerk died 5.1-18.6 s after the end in 8 counted runs). A combat the
  party left is not won: within 30 s of its end (`LEFT_S`) the party reached camp (BG3's Flee sends whoever flees
  there) or the fight started again (the party hid); a fight that starts again within 30 s is the same fight and keeps
  its kills (owner 2026-11-19, "Fleeing = fail"; v0.11 Moonrise: 5 passes become fails, 4 of them on the board). Both
  move scores, so by the rule above this is a new minor. It is bench-v0.11's seventh digest instead, the one
  exception, because the owner named the release bench-v0.11.1 ("same runs and code, new grading rules"): the suite id
  stays bench-v0.11 and bench-v0.11.1 is the release's tag (its results files' `bench_tag`). bg3bench stays 0.11.0 on
  purpose (orchestrator 2026-11-19): the runs' code didn't change, so `releases/bench-v0.11.json` keeps the versions
  and the code_sha1 the v0.11 runs played with and their bundles cite (uv.lock is in the code pin).
  bench-v0.11 has no tag and no published results under its earlier digests. The facts can't show a party member who
  turns invisible and walks off with enemies alive when the fight doesn't come back before the run ends (no statuses
  or enemy roster in facts.jsonl); one such v0.11 run is adjudicated a fail in the release's `adjudications.json`,
  not in code. Recording the combat's participants and statuses in the facts is for v0.12.
  Commit W (08d809f2), at which dev1 played bench-v0.11 runs on 2026-11-21, is the frozen bench-v0.11 tree with
  the recorder's heat stop removed (owner 2026-11-21, D292: "remove the temperature thing only for this one"). The
  recorder stopped capturing video when the CPU passed 90 C or the GPU 82 C, and on dev1 under load that cut videos
  short. The change touches video capture and no gameplay code, but recorder.py is in the code pin, so W has its own
  code_sha1 (5ca81c59). suite.json lists that digest under bench-v0.11's `code` with the reason, and a run played at W
  counts in its slot under bench-v0.11 the same as one played at the release's code_sha1 (64be8d5f).
  `releases/bench-v0.11.json` still pins 64be8d5f, and the suite digest stays the same because recorder.py isn't a
  suite file. Bench's validator (P02) takes a run's code_sha1 when it is the release's pin or listed under the run's
  suite in suite.json `code` with its exception (`suite.code_exceptions`), so W's bundles pass the chain's end-of-run
  check; every other code is still refused.
- Matrix runner: a models x scenarios x conditions x repeats queue that resumes after a crash, reruns invalid runs
  and stops at the global budget. It drives `runner/play.py` through a temporary adapter, with a condition table
  that maps each condition to play.py flags and lists what play.py still lacks.
- Baseline agents (do nothing, seeded random) that speak MCP to the bg3 server.
- Fairness probe table: every bg3 tool has a hidden-fact probe or a written exemption.
- Contamination tools: the quiz format and scoring, condition ids with the wiki and reloads off by default, and
  holdout scenarios kept out of published results.
- Scenario authoring kit: register a start save with hashes and a neutral-name check, draft the v2 file, attach
  the oracle trajectory, run both baselines.
- Outputs: a series report (Markdown and one HTML page), a static leaderboard with a success-vs-cost plot per
  family, an Inspect AI `.eval` export, and a publish pipeline for GitHub release assets and a Hugging Face dataset
  (dry run only; holdout runs are refused).
- `bg3bench` (the submitter's command), after the first-time-submitter QA of 2026-12-04 (bg3bench 0.11.0 unchanged:
  the release pins it). `login` checks the token with the site (one request) and saves nothing the site refuses; a
  run whose ticket the site refuses for the saved token says to log in again. The status after an upload is the
  status page's word and line (Pending, In review, On the board, Rejected, ...) with the site's next steps and the
  admin's reason, never the raw status and flags. The upload stops when the local check finds the run's log doesn't
  show the declared model (M01), unless `--yes`; flags given for a run submitted already are named as ignored.
  `--repack` packs and renders a run again, and F01, F02 and M02 say to use it; a rejection's last `next:` line is
  the failed check's own step and the rejection says "Nothing was sent." P02 names the run's and the suite's value of
  each pin that differs, and its step names the game build, bg3le and mod. A site that doesn't answer is named with
  what to check. YouTube Studio links name their video. The help leaves out the site's job commands (`reference`,
  `near-copy`, which still run).
- Windows runs in the bench (Windows, part 2): a run's pins name its platform (`pins.platform`: OS, the extender
  with bg3se's pinned digest, the game executable's sha256, and `host`, a machine id hash). `host` is the first 16
  hex characters of the sha256 of a fixed salt and the OS's machine id (Linux `/etc/machine-id`, Windows
  `MachineGuid`); the id itself is never written. Every manifest carries it, on Linux too, and a submitted run's
  manifest is published with the run: the same 16 characters on two runs mean the same machine played them. It is
  null when the id can't be read. A manifest without `pins.platform` reads as Linux with bg3le, and a series drifts
  when its platform changes (a different `host` is not drift). A release can pin Windows
  (`platform_pins.windows`, parity `unchecked` or `verified`). The validator refuses a Windows bundle without them as
  not a counted run, checks the bg3se digest in P02 (and the executable, when a release pins one; bench-v0.12's
  doesn't), and accepts a Windows run with unchecked
  parity under the new flag check P03 (`parity_unchecked`). This follows the owner's rule for Windows runs: "I want
  on board, but community without being verified yet". P03 runs only for non-Linux bundles, so a Linux verdict is
  unchanged. The Windows game fingerprint is kept under `<buildid>/windows`, and the series report tags Windows rows.
  No suite file changed, so no digest moved and bg3bench stays 0.11.0. A platform tag in `results.json` waits for the
  next suite version, because `results.py` is a suite file. bench-v0.11.json has no Windows pins, so no Windows run
  counts on bench-v0.11.
- bench-v0.12 (bg3bench 0.12.0, 2026-12-04), the first suite that takes community runs: the same scenarios, start
  saves, conditions and grading as bench-v0.11 (the bench-v0.11.1 rules), played with a newer harness (the Windows
  port and the harness fixes above). suite.json pins bench-v0.11's last digest for it under `shared`, since no suite
  file changed. Its release, `releases/bench-v0.12.json`, is the first with `tickets` (each run needs one from the
  site) and with `platform_pins.windows`: the game build and bg3se's digest measured on the Windows test machine
  (not the game executable: Vulkan starts bin/bg3.exe, DX11 bin/bg3_dx11.exe, and the release holds one exe hash),
  this release's mod and code pins, and parity `unchecked`, so a Windows run gets the
  `parity_unchecked` flag. The start saves are bench-v0.11's zips (same sha256) under `saves/bench-v0.12/`. We have
  played no bench-v0.12 runs, so it has no reference runs and no ranking. The release builder takes the Windows pins
  from `python -m bg3harness.windows_pins` output (`--windows-pins`). The harness stays 0.19.0, and the platform tag
  in `results.json` still waits for a suite file change. `releases/bench-v0.11.json` is frozen.
- bench-v0.12, the Windows new-user fixes (QA Q7): pi starts on Windows, a client that can't start is found before
  the game launches and not rerun, the doctor's and preflight's pi and claude rows, and the acceptance tool's
  output encoding changed the harness code, so `releases/bench-v0.12.json` pins the new code_sha1 (d27b20e6) in
  `pins` and `platform_pins.windows`; mod_sha1 (2c638770) is unchanged. suite.json lists the old pin, d61932f9
  (main from dce90c49 to da97fc0e), under bench-v0.12's `code`, so runs from those clones still count. No suite
  file changed: the suite digest and bg3bench 0.12.0 are unchanged.
- bench-v0.12, the pinned-code fixes (owner 2026-12-05): travel_to stops the trip when a leg ended done and the
  executor's check right after it saw an interrupt (a conversation, combat, ...); it walked the next leg before, and
  its door step went on the same way (the Windows CI flake of `test_interrupt_stops_the_trip`, #164 and #166).
  read_all, in the same case, reads the open book as any other (its page taken, the panel closed) and stops before
  the next; it opened the next one before. A `.env` that isn't UTF-8 (Windows PowerShell 5.1's `>` and `>>` write
  UTF-16, with or without a BOM) is refused with one line saying to save it as UTF-8, instead of a traceback or keys
  read with NULs in them: `bench plan` names it, `bench run` and `bg3bench arena` refuse before their first ticket and
  `bg3bench` prints it as an error; a UTF-8 BOM is read (QA Q8-01). On Windows the doctor's and the run's pi fix hints
  say `npm.cmd ci --ignore-scripts`, without `&&` (QA Q8-02). These changed the harness code, so
  `releases/bench-v0.12.json` pins the new code_sha1 (90d146b0) in `pins` and `platform_pins.windows`; mod_sha1
  (2c638770) is unchanged. suite.json lists the old pin, d27b20e6 (main from e4fd394e to 7d9ed0f3), under
  bench-v0.12's `code` next to d61932f9, so runs from those clones still count on Linux and Windows. No suite file
  changed: the suite digest and bg3bench 0.12.0 are unchanged. `releases/arena/community-arena-v1.json` is not
  edited: it pins d27b20e6, its tag's code, exactly, so a match played from the tag still validates and one played
  from this code would not; `bg3bench arena` now refuses a pairing before its first ticket when the checkout's code
  isn't the arena release's pin, and says to check out the tag.
- `bg3bench submit` guides the YouTube step (owner 2026-12-10). Run in a terminal without `--video`, after the render it
  opens YouTube's upload page and the folder holding the video, puts the exact title on the clipboard (wl-copy, xclip or
  xsel; clip.exe on Windows; it says which, or that none was found) and asks for the video's URL (a pairing: one per
  match, in order), then goes on as `--video` does; Enter alone stops there. A helper that fails is one line and the
  submit goes on; on Linux without DISPLAY or WAYLAND_DISPLAY (SSH, a headless box) the browser and the folder aren't
  opened, the page's URL and the video's path are printed instead, so no console browser takes the terminal. With
  `--no-open`, `--dry-run` or stdin not a terminal nothing is opened or asked, as before. Before any upload, the video
  link (from `--video` or pasted) is checked on YouTube's public oEmbed page with the site's rule
  (`validate.video_rule`, which E01 now calls): the video exists, can be embedded, and its title holds the run id (a
  bench run) or the ticket's video code (an arena match). A link that fails stops the upload with what to change on
  YouTube and exit 1 (a pasted link: run it again with `--video <that URL>`); `--send-anyway` uploads it and says what
  the site will do (hold the run for review or reject it; an arena match: reject it). A check that can't run (no answer
  in 5 s, another status, a body that isn't oEmbed JSON) is one line and the upload goes on. Only the video's URL goes
  to YouTube. `BG3BENCH_SKIP_OEMBED=1` doesn't ask YouTube, as the staging site's `SKIP_OEMBED`: the website E2E's
  `tests/e2e_community/run_local.py` sets it for its stand-in video. packages/bench only: the pinned code (code_sha1
  90d146b0) and the suite digest are unchanged.
- The benchmark panel's Results screen does the same YouTube step (owner 2026-12-10): once a run's video is rendered,
  the Submit box shows its title and description, copies the title, links YouTube's upload page and opens the video's
  folder (on the computer running the panel). After Add video it checks the link with the same check as `bg3bench
  submit` (`submit.link_check`, new endpoint `/api/v1/submit/check`), and Upload runs it again before it sends: a
  failed check stops the upload unless Send anyway is ticked, a check that can't run goes on. Arena pairings stay in
  the terminal (the panel doesn't list them). packages/bench only.
- `bg3bench submit` shows the site's `status_reason` for a run or match that waits (received, queued, validating; a
  run's error too), as the status page does when YouTube didn't answer the video lookup, instead of the generic Pending
  line: a run prints the reason, then the command that asks again; a match reads "Pending: <reason>". Without a reason
  the lines are as before. SUBMIT.md and SUBMIT-ARENA.md write every command with `uv run`, show `--site` in the arena's
  login, say a fresh clone has no `runtime` folder for the budget file, not to run `npm audit fix --force` after `npm
  ci`, and SUBMIT.md says how a run's folder is named (`runtime/sessions/<series>`, then `<series>-r2`, ...) next to its
  id (walk report M3 and minors 1, 4, 6, 7). After a pasted link fails, the next step quotes it for the shell (a `&t=5s`
  link) and, for a pairing, names the `--video` of each match not sent yet: the guide asks for both links before it
  checks and sends either, so a failed match 1 no longer leaves match 2 for a third run (review of #180/#183, N1 and
  N2).
- `bg3bench submit` uploads a community arena match again when the site says its submission is in error (website #55:
  YouTube didn't answer the match's video lookup on its last try, or the check gave no verdict; the site then takes its
  ticket and bundle again). The new `submission.json` keeps the earlier ids under `earlier`; a refused upload leaves the
  old record as it was; `--dry-run` sends nothing; a match in any other status is never sent again. A bench run in error
  is unchanged (it waits for the admin).
- A matrix whose automatic ticket the site refuses for every run of the suite no longer plays the job (round
  2026-12-13: it played an hour without a ticket and was rejected at upload). The site's `suite_not_open`,
  `suite_closed` and `suite_not_ticketed`, a `banned` account, `terms_not_accepted` (`tickets.FINAL`) and a 401 on
  the saved token (bad, revoked, expired or another site's) refuse the start as a required ticket does: nothing plays,
  no attempt is used, no run folder is made, the matrix stops with exit 1, and the stop line carries the site's own
  sentence and what to do (`bg3bench login` again; accept the terms on the site's /welcome); the same command then
  resumes. Neither of the last two clears without a person, and the site's upload refuses the same way. Anything else
  (no answer, a 5xx, `tickets_paused`, a rate limit) plays without a ticket as before, and its warning now carries the
  site's sentence too. A machine without a site URL or a site token, a suite whose release takes no
  tickets and the legacy runner ask nothing, as before. packages/bench only: the pinned code (code_sha1 90d146b0) and
  the suite digest are unchanged.
- `bench plan`, `bench run` and the panel's Start name a machine's missing game before anything is made (walk 2 M4). On
  a machine without the game, bg3le or the input shim, `bench run` made the run's session and playthrough folders and a
  mod snapshot and started a movie skipper, then the launch refused with "Steam isn't running", and plan had named none
  of them. setup_needs now adds the doctor's own FAIL lines and fixes (bg3harness.preflight's install, native, sniper
  and bg3le checks, doctor's shim check; on Windows the install only), so run refuses with them before its first job: no
  queue, no run folder, no ticket, no launch. From bench-v0.13 on, `play.py bench` takes `runtime/runner.lock` and
  starts the movie skipper and the RAM watchdog only once these refusals have passed (matrix_cli's `before_play`);
  before, all three started for the moment of the refusal. While the install line fails, the native build's line is left
  out, since its fix doesn't apply to a game that isn't installed. For a local run, a game folder without a Steam
  manifest that holds the game's executable (a `download_depot` copy) is not named, as the launchers only warn that they
  can't tell its build, and its paks are not fingerprinted for it; a run that will be submitted keeps the install check
  on such a folder and is refused before its ticket when it isn't the pinned build (review-hotfix11-prep S5). A missing
  start save the suite doesn't publish is named with "the site has no download for it" instead of the site's Submit
  page. A stale bg3le is named unless `BG3AI_ALLOW_STALE_BG3LE=1`, as the launcher allows. A start-save folder that
  holds no single .lsv, or an .lsv other than the scenario's `save_sha1` (saves.json's), is named too: the runner found
  no save in an empty one and left the game at the main menu as for a new game before the start-save check stopped the
  run, and another save's .lsv would load and play from the wrong start. `bench status` no longer counts a start the
  host refused as an attempt (it said `attempts 1` above the line saying a refused start is not one). packages/bench
  only: the pinned code (code_sha1 90d146b0) and the suite digest are unchanged.

- bench-v0.13 (bg3bench 0.13.0, harness 0.19.1; round 2026-12-13): bench-v0.12's scenarios, start saves, served tools
  and prompts and grading on the new game build, Patch 8 Hotfix 11 (27290467). The game build moved, the tasks and the
  grading did not, so suite.json pins bench-v0.12's digest for it (bench-v0.11's last, so `shared` pairs bench-v0.13
  with bench-v0.11), and its start saves are bench-v0.12's zips under `saves/bench-v0.13/`. `releases/bench-v0.13.json`
  pins game_build 27290467, the code at the move, bg3le_sha256 1619f67b... and mod_sha1 2c638770... (bench-v0.12's mod,
  unchanged), with tickets, and Windows pins: game_build 27290467 and the Script Extender 33.0.0.0's digest 10efd553...,
  parity unchecked, measured on 2026-12-16 on a Windows 11 PC whose Steam had just installed Hotfix 11 (bg3se loaded,
  the doctor 0 FAIL, the acceptance check 5 PASS 0 FAIL 4 SKIP on the running game, smoke 0 failing). The Windows
  fingerprint is `27290467/windows` in tools/dev/game_fingerprints.json.
  `matrices/community-v013.toml` is its submittable run. `releases/bench-v0.12.json` is frozen: bench-v0.12's runs stay
  on Hotfix 10, and results from the two suites are not on one leaderboard.
  Released with GAME-UPDATES.md step 3 and step 4's offline part run on Hotfix 11 (bg3le resolve on a Debian 13 machine
  with an AMD RX 6800-class GPU, and acceptance --check, the Lua suites and the offline suite on a machine without the
  game (they need none), on 2026-12-16), and in place of the live acceptance, whose saves are missing, a bench start
  save with smoke.py, check_vis.py, check_act.py and check_se.py. Not run (owner, 2026-12-13): the fixtures, the stress
  matrix, and the start saves' check: none of the 21 start saves, which cover 22 scenarios, nor nautiloid's new-game
  start was loaded on Hotfix 11, and no oracle or baseline run was played on it. A save that starts in the wrong place
  is rejected at upload by X01, against bench-v0.12's start-state fingerprints recorded on Hotfix 10: if Hotfix 11
  changed a fingerprinted field for a save, every run of that scenario is rejected. A save that starts right but plays
  differently would show up first in a submitted run.
- community-arena-v2 (round 2026-12-16): community-arena-v1's arena, players, seeds, money cap and start save on
  bench-v0.13's pins (Patch 8 Hotfix 11, 27290467; its bg3le, mod and code pins, and its Windows pins: the Script
  Extender 33.0.0.0's digest 10efd553..., parity unchecked). It is the default release of `bg3bench arena`, `bg3bench saves install` and `bg3bench submit`.
  `bg3bench submit` checks a pairing or match against the release its `pairing.json` or `ticket.json` names, so a v1
  pairing played from its tag is still checked against v1. `releases/arena/community-arena-v1.json` is unchanged.
- bench-v0.13.1 (2026-12-17, owner: "merge them all now and do that together"): the Windows game-window capture
  (Harness, above) and the arena match video's ending chip changed the harness code, so `releases/bench-v0.13.json`
  pins the new code_sha1 (09ad270a) in `pins` and `platform_pins.windows`; mod_sha1 (2c638770), the Windows game and
  extender pins (measured on Hotfix 11, unchanged) and parity "unchecked" stay. suite.json lists the old pin,
  a07b81ea (the tag bench-v0.13 and main up to 1f1a5997), under bench-v0.13's `code`, so runs from the tag and from
  those clones still count on Linux and Windows. No suite file changed, and bg3bench 0.13.0 and harness 0.19.1 stay
  on purpose: P01 holds a run's versions to the release's, so a bump would reject every run at a07b81ea.
  `releases/arena/community-arena-v2.json` is not edited: it pins a07b81ea exactly, and its matches are played from
  its tag. README, SUBMIT.md and WINDOWS.md name the tag bench-v0.13.1.
- bench-v0.13.2 and community-arena-v3 (2026-12-17, one PR for #220 and #221, D277): the opt-in machine guards
  (Harness, above) changed the harness code, so `releases/bench-v0.13.json` pins the new code_sha1 (3da82e58) in
  `pins` and `platform_pins.windows`; mod_sha1, the Windows game and extender pins and parity "unchecked" stay.
  suite.json adds bench-v0.13.1's pin, 09ad270a (its tag and main from 2a876140 to b96aa9ab), under bench-v0.13's
  `code` next to a07b81ea, so runs from both older tags still count on Linux and Windows. No version bump, for the
  same reason as bench-v0.13.1. The tag also carries the submitter's money caps (suggested caps doubled, `none`, a
  suggestion for any model and a floor only for a model bench-v0.11 measured) and community-arena-v3
  (`releases/arena/community-arena-v3.json`, on these pins: each side's cap from the submitter, any pi model may play
  a side, R13-R15), which is now the default release of `bg3bench arena`. community-arena-v2.json is not edited (it
  pins a07b81ea exactly and is played from its tag). README, SUBMIT.md and WINDOWS.md name the tag bench-v0.13.2.
  `profiles/deepseek-v4.1-flash-pi.toml`, the example of a player v3 doesn't list, names
  `deepseek/deepseek-v4.1-flash-1214`: its `[routing] only = ["deepseek"]` matched no OpenRouter endpoint for the plain
  `deepseek/deepseek-v4.1-flash`, so every request would have been refused after the ticket and the launch. Its cost
  stays DeepSeek's weekday peak price there; test_profiles holds each provider-pinned example to the endpoints
  OpenRouter listed on 2026-12-17.
- For a bg3le that isn't the release's, `bench plan`, `bench run`, the panel's Start and `bg3bench arena` say that
  `tools/build_bg3le.sh` at the release's tag builds the one it pins (`bg3le_pin.RELEASE_BUILD`), instead of "a prebuilt
  of the release's bg3le is not published yet, so a Linux run can't count today", which no longer holds from bench-v0.13
  on, whose build is reproducible. While a release's bg3le pin is a TODO- placeholder, they say the release doesn't pin
  a bg3le yet and is not published, so the site takes no run of it, instead of calling every library the wrong one
  (review-hotfix11-prep S2, N6).
- Fixes from the 2026-12-16 setup walks (bench-v0.13 PR): every message that asks for a login gives the command as it
  runs from the checkout, `uv run bg3bench login`, and where no site is known it names the public site,
  `uv run bg3bench login --site https://benchmark.bogdantruta.com` (`--site` still has no default). The panel's
  `--config-dir` defaults to `$BG3BENCH_CONFIG_DIR`, as `bg3bench login` and `saves install` do: with the variable set,
  the panel wrote its token to `~/.config/bg3bench` and handed that folder to the matrix it started. The panel's
  Preflight on a fresh clone measures the disk at the nearest folder that exists instead of showing FileNotFoundError
  for the missing `runtime/` folder. SUBMIT.md says which New run choices play community-v013.
- Run ids across machines (2026-12-17): two machines logged in to one account played the same job before either had
  submitted, both runs took `<series>-r001`, and the site refused the second (D01) after its video was rendered and
  uploaded. `bg3bench submit` now asks the site for the account's highest run number of the run's series before any
  render or upload and stops when the account already holds this run's own number, with a `next:` line (a new matrix
  name). `bench run` prints each run's id with its folder, `bench plan` the id each job plays next in this checkout, and
  both say to play a job on one machine at a time.
- Run numbers reserved with the ticket (pin-16, 2026-12-17): a ticketed attempt asks for its ticket as its run is
  numbered, with the series and the first number free in this checkout, and plays the number the site answers (`run`,
  the next one none of the account's runs and tickets of the series holds). Two machines of one account that play a
  series before either submits now get different run ids. A site that answers no `run` (before the website change)
  leaves the numbering as it was; a run without a ticket still numbers from its checkout and the account's submitted
  runs.

- A prebuilt bg3le for Linux (2026-12-21): `patches/bg3le-prebuilt.toml` names a 13 MB package on the GitHub release
  bench-v0.13.2, so `tools/bg3le_prebuilt.py fetch` replaces the Docker build (about 12 GB of disk, 8-14 min). It holds
  the bg3le that bench-v0.13 and community-arena-v3 pin (1619f67b), the input shim and every licence text
  (`tools/dev/pack_bg3le_release.py`). No code pin moves. SETUP.md starts with the download and no longer sends players
  to the tag bench-v0.13, which has no `bg3bench start`; SUBMIT.md and QUICKSTART.md no longer say that bench-v0.13
  isn't open yet; QUICKSTART.md says what a model on your own machine needs.

### Playthrough app (`packages/playthrough`)

- The grade card shows a maximise run's score and how it ended (`+517 gold (ended by agent)`), not "fail": such a run
  has no pass or fail.
- Config in `playthrough.toml`, migrated from `profile.json`.
- A run store, a v1 JSON API and an SSE stream that resumes from `Last-Event-ID`.
- A Svelte web app: Watch, Memory, Timeline, Launcher, Overlay (transparent 1920x1080 for streaming) and Replay.
- A recorder: ffmpeg writes the game into rolling MP4 segments with a disk cap and a RAM and heat guard, plus a
  live MJPEG view.
- Party positions sampled into `positions.jsonl`, shown as a breadcrumb plot.
- A supervisor that starts, stops and resumes a multi-session playthrough, runs the keeper between sessions, nudges
  after two sessions without progress and stops after three crashes in a row.
- Playwright tests of every screen against a fixture run, off by default.
- Operator messages: `[operator] messages = true` in `playthrough.toml` (Launch field `operator_messages`, off by
  default) lets `POST /api/v1/playthroughs/<pt>/messages` (`{"text": ...}`, the same write rules as start/stop) queue
  a message for the agent: 201 `{id, t, status}`, 409 when the option is off or the dir is a bench run's, 400 for an
  empty or over-1000-character text, 429 for more than one per 5 s or 10 still queued. The runner gives the bg3
  server `BG3AI_OPERATOR_DIR` (`runtime/sessions/<pt>`) only for such a playthrough; at every agent start (a new
  session or a restart) a delivered message its session's stream log never showed is queued again (a `redeliver`
  row). The Watch snapshot carries
  `operator: {enabled, messages}`, the SSE stream an `operator` event per new row (with `playthrough`), Replay
  `operator` events at the sent and delivered times, and each session's `supervisor.json` row, `/sessions` row and
  Timeline session `operator: {enabled, sent, delivered}` (null when the option was off).
- The operator messages' dir reaches a session only from the runner, for a playthrough with the option on: the
  `harness` runner's agent and the `legacy` runner's `play.py run` drop a `BG3AI_OPERATOR_*` the app's shell
  exports, and the `legacy` runner passes `BG3AI_OPERATOR_DIR` to `play.py` (its bg3 server delivers; no restart
  redelivery there). The memory keeper's client and bg3 server never get one (`keeper.keeper_env`).

## Before the overhaul (`main` up to 471ee66)

claude-run-2 finished the game (2026-10-09 to 2026-10-18), and three Nautiloid series ran 9 of 9 to the goal. The
history is in git.
