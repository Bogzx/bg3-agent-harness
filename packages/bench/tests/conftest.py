"""No bench test reaches YouTube or opens a browser: `bg3bench submit` checks a video link on YouTube
(bg3bench.youtube_check) and, in a terminal, opens the browser (bg3bench.guided). A test that wants either passes
its fakes in cli.Deps; one that doesn't sees no answer from YouTube and no terminal, even under `pytest -s`.
A Story folder's start save reads as published when its .lsv is story_stand_in's stand-in (test_matrix_cli.ready)."""

from __future__ import annotations

import pytest
from story_stand_in import lsv_sha1  # pyright: ignore[reportMissingImports]

from bg3bench import guided, saves, youtube_check


def _no_network(url: str, timeout: float) -> tuple[int, bytes]:
    raise OSError("no network in tests")


@pytest.fixture(autouse=True)
def _offline_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(youtube_check, "http_get", _no_network)
    monkeypatch.setattr(guided, "stdin_is_tty", lambda: False)


@pytest.fixture(autouse=True)
def _published_start_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(saves.DirStory, "lsv_sha1", lsv_sha1)
