# pyright: basic
"""The community arena's release (releases/arena/<release>.json, kind bg3bench.arena_release, `community`): DEFAULT,
community-arena-v3, is the current one; community-arena-v2 and v1 stay as released (bg3bench submit checks a pairing
against the release its pairing.json names: arena_submit.recorded_release).

A community arena match is played and submitted by someone else, both sides on their own keys, and rated only
against other community matches (never in our arena tables). The release fixes what such a match must cite:

- `arena`: the arena definition (packages/bench/arenas/<name>.json) by sha256, with its start save. A match plays it
  on a seed the site draws with the match-1 ticket, `seeds.base + k` for k in 0..seeds.count-1; only `seed` differs
  from the released file (`arena_for_seed`).
- `pins`: a suite's release pins (game build, bg3le, mod tree, code digest; v2: bench-v0.13's, v1: bench-v0.12's),
  exact: no suite.json exception lists.
- `players`: the client profiles a side may play, by player name ("<client>/<model slug>", bg3bench.arena_matrix.player)
  and profile digest (bg3harness.profiles.digest, which leaves out the status). `verified` false marks a profile the
  arena allows without it being a verified bench profile. Each side's tool list and prompt hash, as the side's
  bg3 server serves them (`side_served`: bg3harness.arena.live.side_env + client_setup.run_files, what the match's
  arena.json records per side): the prompt hash doesn't depend on the seed (run_manifest.manifest_fields keeps the
  seed apart from it).
- `max_cost_per_match` (both sides together: `play.py arena --max-cost`, where a match over it ends invalid,
  over_budget) and `expected_cost_per_side` (the split it was sized for; not enforced). From community-arena-v3 it is
  null: the submitter sets each side's cap (`bg3bench arena --cap X Y`, USD or none) and the match's cap is their
  sum; `suggested_cap_per_side` gives each player's suggestion, which is also the lowest cap allowed (the floor).
- `open_players` (community-arena-v3, D276 c): {"client": "pi", "sides": {A, B}}: any other pi model may play a side,
  "pi/<model>" by its own profile (the digest is recorded, not pinned), served the prompt and tools these sides name
  (the same every listed player is served); the client log must name that model (arena_validate R14, R15). Its
  suggestion is costcap's rule on the arena's wall cap, a floor only for a model bench-v0.11 measured (D276 b); a
  listed player's is `suggested_cap_per_side`, a floor too only for a measured model.
- `save_zip`: the start save's published zip, which `bg3bench saves install` accepts for the arena (`saves_index`).
- `bench_commit`: the commit whose bg3bench validates these bundles (the site's job), filled when it is tagged.

    python -m bg3bench.community_arena digests [--release FILE]   # each player's sides as this checkout serves them
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bg3bench import arena as barena
from bg3bench import costcap, saves, suite

Json = dict[str, Any]

KIND = "bg3bench.arena_release"
RELEASE_DIR = suite.PACKAGE_ROOT / "releases" / "arena"
DEFAULT = "community-arena-v3"
SIDES = ("A", "B")
SCRIPTED = "scripted"  # the harness's no-model client (play.py arena --a scripted): plumbing tests only
SCRIPTED_PLAYER = "scripted/none"


class ArenaReleaseError(ValueError):
    pass


def release_path(name: str = DEFAULT) -> Path:
    return RELEASE_DIR / f"{name}.json"


@dataclass(frozen=True)
class CommunityRelease:
    doc: Json

    @property
    def name(self) -> str:
        return self.doc["release"]

    @property
    def arena_name(self) -> str:
        return self.doc["arena"]

    @property
    def arena_entry(self) -> Json:
        return self.doc["arenas"][self.arena_name]

    @property
    def pins(self) -> Json:
        return self.doc["pins"]

    @property
    def players(self) -> dict[str, Json]:
        return self.doc["players"]

    @property
    def max_cost_per_match(self) -> float | None:
        """The release's cap per match; None: the submitter's (each side's cap, summed: community-arena-v3)."""
        cap = self.doc["max_cost_per_match"]
        return None if cap is None else float(cap)

    def suggested_cap(self, player: str) -> float:
        """A listed player's suggested cap (a scripted side costs nothing: 0)."""
        return 0.0 if player == SCRIPTED_PLAYER else float(self.doc["suggested_cap_per_side"][player])

    @property
    def open_players(self) -> Json | None:
        """{"client", "sides"}: the release takes any model of that client (D276 c), else None (v1, v2)."""
        return self.doc.get("open_players")

    def listed(self, player: str) -> bool:
        return player in self.players

    def suggestion(self, player: str, profile: Any = None) -> costcap.Suggestion:
        """A side's cap suggestion (D276 b): a listed player's from suggested_cap_per_side, any other's by costcap's rule
        on the arena's wall cap from its bg3harness `profile`; a floor only for a model bench-v0.11 measured."""
        if player == SCRIPTED_PLAYER:
            return costcap.Suggestion(None, False, "scripted")
        if self.listed(player):
            return costcap.Suggestion(self.suggested_cap(player), costcap.measured(player), "release")
        return costcap.suggest(profile, float(self.arena()["wall_cap_min"]))

    def served(self, player: str, side: str) -> Json:
        """The prompt and tools a side of `player` must be served: its own entry's, else open_players'."""
        return (self.players.get(player) or self.open_players or {})["sides"][side]

    def seeds(self) -> range:
        s = self.doc["seeds"]
        return range(s["base"], s["base"] + s["count"])

    def arena_path(self, root: Path = barena.ARENA_DIR) -> Path:
        return root / f"{self.arena_name}.json"

    def arena(self, root: Path = barena.ARENA_DIR) -> Json:
        """The released arena definition, its file checked against the release's sha256."""
        path = self.arena_path(root)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != self.arena_entry["sha256"]:
            raise ArenaReleaseError(f"{path} is not the arena {self.name} released (sha256 differs)")
        return barena.load(path)

    def arena_for_seed(self, seed: int, root: Path = barena.ARENA_DIR) -> Json:
        """The arena a match on `seed` plays: the released one with only its seed changed."""
        if seed not in self.seeds():
            raise ArenaReleaseError(f"seed {seed} is not one of {self.name}'s ({self.seeds().start}..)")
        return {**self.arena(root), "seed": seed}

    def player_problem(self, player: str, digest: str | None, *, plumbing: bool = False) -> str | None:
        """Why a side's player can't play or be submitted in this release, else None."""
        if player == SCRIPTED_PLAYER:
            return None if plumbing else "a scripted side is a plumbing test (--plumbing), never a community match"
        entry = self.players.get(player)
        if entry is None and (op := self.open_players) is not None:
            client, _, model = player.partition("/")
            if client != op["client"] or not model:
                return f"{player} is not a {op['client']} model: {self.name} plays any {op['client']} model"
            return None if isinstance(digest, str) or digest is None else f"{player}: no profile digest"
        if entry is None:
            return f"{player} is not a player of {self.name} (it allows {', '.join(sorted(self.players))})"
        if digest != entry["digest"]:
            return f"{player}: the profile isn't the one {self.name} allows (profile digest differs)"
        return None


def load(path: Path | None = None) -> CommunityRelease:
    """A community arena release file; ArenaReleaseError when it isn't one."""
    path = path or release_path()
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ArenaReleaseError(f"{path}: {e}") from None
    if errs := errors(doc):
        raise ArenaReleaseError(f"{path}: " + "; ".join(errs))
    return CommunityRelease(doc)


def errors(doc: Any) -> list[str]:
    """What keeps `doc` from being a community arena release; [] = it is one."""
    if not isinstance(doc, dict):
        return ["not a JSON object"]
    out = []
    if doc.get("kind") != KIND or doc.get("community") is not True:
        out.append(f"kind must be {KIND} with community true")
    for key in ("release", "arena", "pins", "arenas", "seeds", "players", "max_cost_per_match", "save_zip"):
        if key not in doc:
            out.append(f"no {key}")
    if out:
        return out
    if doc["arena"] not in doc["arenas"]:
        out.append(f"arenas has no {doc['arena']}")
    for k in ("game_build", "bg3le_sha256", "mod_sha1", "code_sha1"):
        if not isinstance(doc["pins"].get(k), str):
            out.append(f"pins.{k} missing")
    s = doc["seeds"]
    if not (isinstance(s.get("base"), int) and isinstance(s.get("count"), int) and s["count"] > 0):
        out.append("seeds needs an int base and count > 0")
    for p, e in doc["players"].items():
        if not isinstance(e.get("digest"), str) or set(e.get("sides") or {}) != set(SIDES):
            out.append(f"players.{p} needs a digest and sides A and B")
    cap, sug = doc["max_cost_per_match"], doc.get("suggested_cap_per_side")
    if cap is None:
        if not (isinstance(sug, dict) and set(sug) == set(doc["players"]) and all(_usd(v) for v in sug.values())):
            out.append("a release without max_cost_per_match needs suggested_cap_per_side: USD > 0 for every player")
    elif not _usd(cap):
        out.append("max_cost_per_match must be > 0 (or null, with suggested_cap_per_side)")
    if (op := doc.get("open_players")) is not None:
        sides = op.get("sides") if isinstance(op, dict) else None
        if not (
            isinstance(op, dict) and isinstance(op.get("client"), str) and isinstance(sides, dict)
            and set(sides) == set(SIDES)
            and all(isinstance(v.get("prompt_sha256"), str) and isinstance(v.get("tools"), dict) for v in sides.values())
        ):  # fmt: skip
            out.append("open_players needs a client and sides A and B, each a prompt_sha256 and tools")
        elif doc["max_cost_per_match"] is not None:
            out.append("open_players needs the submitter's caps (max_cost_per_match null)")
    return out


def _usd(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and v > 0


def saves_index(rel: CommunityRelease) -> dict[str, saves.Save]:
    """The arena's start save as `bg3bench saves install` checks it ({save name: Save})."""
    z = rel.doc["save_zip"]
    s = saves.Save(z["name"], (), z["save_sha1"], z["zip"], z["key"], z.get("bytes"), z.get("sha256"), None)
    return {s.name: s}


# ------------------------------------------------------------------------------------------------ side digests


Dump = Callable[[Path, Path, Path, Path], None]


def side_served(
    arena: Mapping[str, Any], side: str, profile_path: Path, repo: Path, environ: Mapping[str, str], dump: Dump | None
) -> Json:
    """What a side's bg3 server serves a pi profile in this arena: {"prompt_sha256", "tools": {allowlist_sha256,
    count}}, worked out as bg3harness.arena.live.side_client does for a match (its env: side_env over `environ`)."""
    from bg3harness import client_setup, profiles
    from bg3harness.arena.live import side_env
    from bg3harness.arena.spec import ArenaSpec

    spec = ArenaSpec.from_dict(arena)
    prof = profiles.load(profile_path)
    with tempfile.TemporaryDirectory(prefix="bg3bench-arena-") as tmp:
        env = {**environ, **side_env(spec, side, prof, Path(tmp))}
        files = client_setup.run_files(
            Path(tmp) / side, "pi", spec.seed, "turn_based", repo, lambda _m: None, dump=dump,
            version=lambda _c: None, environ=env,
        )  # fmt: skip
    man = files["manifest"]
    if "error" in man:
        raise ArenaReleaseError(f"{profile_path} side {side}: {man['error']}")
    return {"prompt_sha256": man["prompt"]["sha256"], "tools": man["tools"]}


def digests(rel: CommunityRelease, repo: Path, environ: Mapping[str, str], dump: Dump | None = None) -> dict[str, Json]:
    """{player: {"digest", "sides": {A, B}}} as this checkout serves each of the release's players."""
    from bg3harness import profiles

    base = {k: v for k, v in environ.items() if not k.startswith("BG3AI_")}
    arena = rel.arena()
    out = {}
    for player, entry in sorted(rel.players.items()):
        path = repo / entry["profile"]
        out[player] = {
            "digest": profiles.digest(profiles.load(path)),
            "sides": {s: side_served(arena, s, path, repo, base, dump) for s in SIDES},
        }
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bg3bench.community_arena")
    ap.add_argument("what", choices=("digests",))
    ap.add_argument("--release", type=Path, default=release_path())
    ap.add_argument("--repo", type=Path, default=suite.PACKAGE_ROOT.parents[1])
    a = ap.parse_args(argv)
    try:
        rel = load(a.release)
        print(json.dumps(digests(rel, a.repo, os.environ), indent=1, sort_keys=True))
    except ArenaReleaseError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
