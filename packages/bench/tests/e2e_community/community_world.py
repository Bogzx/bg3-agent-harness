"""The community E2E's shared world: a fake site on a fake clock, one user, and the shipped bench-v0.11 release with
`tickets` added (a ticketed suite, CONTRACT.md revision 2) in a tmp releases dir that pack reads (requires_ticket).
conftest.py makes `world` a fixture; tests import World and fixture_run from here."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator
from pathlib import Path

import community_fake_site as fs
import community_replay as cr
import pytest

from bg3bench import tickets
from bg3bench.submission import pack

SHIPPED = pack.RELEASES / "bench-v0.11.json"


@dataclasses.dataclass
class World:
    tmp: Path
    clock: fs.FakeClock
    site: fs.FakeSite
    url: str
    token: str
    release_file: Path

    def replay(self, src: Path, name: str, *, optional: bool = False, dst: Path | None = None) -> cr.Replayed:
        self.clock.t = cr.run_start(src) - 3  # a ticket taken a moment before the game starts
        site = tickets.http_site(self.url, {})
        return cr.replay(src, dst or self.tmp / name, site, self.token, self.clock, optional=optional)


def fixture_run(world: World, name: str) -> Path:
    return cr.unpack_fixture(world.tmp / name)


def make_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    doc = json.loads(SHIPPED.read_text(encoding="utf-8")) | {"tickets": {"version": 1}}
    releases = tmp_path / "releases"
    releases.mkdir()
    (releases / SHIPPED.name).write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(pack, "RELEASES", releases)  # requires_ticket reads the suite's release from here
    clock = fs.FakeClock(0)
    site = fs.FakeSite(clock)
    with fs.serving(site) as url:
        yield World(tmp_path, clock, site, url, site.add_user("alice"), releases / SHIPPED.name)
