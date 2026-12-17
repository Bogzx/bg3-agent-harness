# Arena releases

One file per released arena (`<arena>.json`, kind `bg3bench.arena_release`). A release fixes the arena definition
and the matrix by sha256, and the pins its published matches played with. A change to the arena or the matrix file
makes a new arena; the release file is not edited.

- `community-arena-v3.json`: the community arena, which anyone can play and submit. It fixes the arena, the code and
  mod pins, the players and the seeds: v2's arena, players, seeds and start save on bench-v0.13.1's pins, with no
  release cap, and any other pi model may play a side (`open_players`: its own profile, the listed players' prompt
  and tools, its model checked against its client log, R14/R15). The submitter gives each side's cap (`bg3bench arena
  --cap X Y`), at least its suggestion for a model bench-v0.11 measured (a listed player's
  `suggested_cap_per_side`, any other's from `packages/bench/cost_rates.json`), and the match's cap is the two
  together, sent with each ticket and checked against it (R13). How to play it: [docs/SUBMIT-ARENA.md](../../../../docs/SUBMIT-ARENA.md).
- `community-arena-v2.json`: the community arena with a fixed cap of $0.60 per match on bench-v0.13's first code pin,
  as released; it takes no new pairings once v3 opens. Its arena, players, seeds, cap and start save are
  community-arena-v1's (`test_v2_is_v1_on_bench_v013s_pins`).
- `community-arena-v1.json`: the community arena on bench-v0.12's pins (Patch 8 Hotfix 10), as released. `bg3bench
  submit` still checks a pairing played under it against it (the release its `pairing.json` names).
- `arena-v0.json`: our seat run (matrix `arena-v0-seat-o1`, [docs/ARENA-RESULTS.md](../../../../docs/ARENA-RESULTS.md)).
  `packages/bench/arenas/arena-v0.json` stays byte for byte as that run played it. Today's code wants each kit's
  race part to name its race, so this file validates only with the code its pins name. To re-grade the published
  seat-run table (`runner/play.py arena-matrix --matrix packages/bench/matrices/arena-v0-seat-o1.toml --table`),
  check out the release's pinned commit e7e0fcf1.
- `arena-v0.1` (`packages/bench/arenas/arena-v0.1.json`) has no release yet; it gets one with pins when it is played.
  It is arena-v0 with one field added: each kit's race part names its race (`race.race`). Nothing a twin plays with
  differs: boosts, passives, spells, gear, spawns, seed and caps are v0's
  (`test_arena_v0_1_is_arena_v0_with_the_race_identity_fields`). New matrices use v0.1.
