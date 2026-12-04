# pyright: basic
"""The community E2E's `world` fixture (community_world.make_world)."""

import community_world
import pytest


@pytest.fixture
def world(tmp_path, monkeypatch):
    yield from community_world.make_world(tmp_path, monkeypatch)
