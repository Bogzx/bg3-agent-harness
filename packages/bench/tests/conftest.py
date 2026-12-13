"""No bench test reaches YouTube or opens a browser: `bg3bench submit` checks a video link on YouTube
(bg3bench.youtube_check) and, in a terminal, opens the browser (bg3bench.guided). A test that wants either passes
its fakes in cli.Deps; one that doesn't sees no answer from YouTube and no terminal, even under `pytest -s`.

A test can't hold a published start save (its .lsv is megabytes of game data), so a Story folder's .lsv whose bytes
are `PUBLISHED + <sha1>` (test_matrix_cli.ready writes them) reads as that sha1; any other .lsv is hashed."""

from __future__ import annotations

import pytest

from bg3bench import guided, saves, youtube_check

PUBLISHED = b"test stand-in for the published .lsv of sha1 "


def _no_network(url: str, timeout: float) -> tuple[int, bytes]:
    raise OSError("no network in tests")


@pytest.fixture(autouse=True)
def _offline_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(youtube_check, "http_get", _no_network)
    monkeypatch.setattr(guided, "stdin_is_tty", lambda: False)


@pytest.fixture(autouse=True)
def _published_start_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    real = saves.DirStory.lsv_sha1

    def lsv_sha1(self: saves.DirStory, folder: str) -> str | None:
        found = [p for p in (self.root / folder).glob("*.lsv") if p.is_file()]
        if len(found) == 1 and (data := found[0].read_bytes()).startswith(PUBLISHED):
            return data.removeprefix(PUBLISHED).decode()
        return real(self, folder)

    monkeypatch.setattr(saves.DirStory, "lsv_sha1", lsv_sha1)
