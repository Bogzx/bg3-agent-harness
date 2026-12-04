"""docs/SUBMIT.md against the real `bg3bench` command line: every `bg3bench ...` command the guide shows parses with
cli.parser() (placeholders filled in), login is shown with --site (without a saved site it refuses), and the guide
names the status page the command prints (<site>/submission?id=<id>) and YouTube's 15-minute limit."""

from __future__ import annotations

import re
import shlex

import pytest

from bg3bench import cli, suite

DOC = suite.PACKAGE_ROOT / "docs" / "SUBMIT.md"
PLACEHOLDER = re.compile(r"<[^>]+>")


def commands() -> list[str]:
    text = re.sub(r"\s+", " ", DOC.read_text(encoding="utf-8"))
    return [c for c in re.findall(r"`((?:uv run )?bg3bench [^`]+)`", text) if not c.endswith("...")]


def test_the_guide_shows_the_commands_a_submitter_types():
    shown = " | ".join(commands())
    for want in ("bg3bench login --site", "bg3bench submit runtime/sessions/<run> --video", "bg3bench ticket-code"):
        assert want in shown, want


@pytest.mark.parametrize("command", commands())
def test_every_command_in_the_guide_parses(command: str):
    argv = shlex.split(PLACEHOLDER.sub("x", command.removeprefix("uv run ")))[1:]
    try:
        cli.parser().parse_args(argv)
    except SystemExit as e:
        pytest.fail(f"`{command}` does not parse: exit {e.code}")


def test_the_guide_names_the_status_page_and_the_youtube_limit():
    text = re.sub(r"\s+", " ", DOC.read_text(encoding="utf-8"))
    assert "/submission?id=<submission id>" in text
    assert "longer than 15 minutes only after it is verified by phone" in text
    assert "`bench run`" not in text  # no such command: play.py bench run --matrix
