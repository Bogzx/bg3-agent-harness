# Arena releases

One file per released arena (`<arena>.json`, kind `bg3bench.arena_release`). A release fixes the arena definition
and the matrix by sha256, and the pins its published matches played with. A change to the arena or the matrix file
makes a new arena; the release file is not edited.

- `community-arena-v2.json`: the community arena, which anyone can play and submit. It fixes the arena, the code and
  mod pins, the players, the seeds and the money cap: community-arena-v1's arena, players, seeds, cap and start save
  on bench-v0.13's pins (Patch 8 Hotfix 11). How to play it: [docs/SUBMIT-ARENA.md](../../../../docs/SUBMIT-ARENA.md).
  Its pins are rebuilt with bench-v0.13's (`test_v2_is_v1_on_bench_v013s_pins_and_the_current_release` fails until
  then).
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
