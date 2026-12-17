"""docs/SUBMIT-ARENA.md against the code: every `bg3bench ...` command it shows parses with cli.parser(), its players
table is the release's players with their profiles, and the numbers it states (suggested caps, seeds, the save) are the
release file's."""

from __future__ import annotations

import re
import shlex

import pytest
from bg3harness import profiles

from bg3bench import cli, community_arena, suite

REPO = suite.PACKAGE_ROOT.parents[1]
DOC = REPO / "docs" / "SUBMIT-ARENA.md"
PLACEHOLDER = re.compile(r"<[^>]+>")
REL = community_arena.load()


def text() -> str:
    return re.sub(r"\s+", " ", DOC.read_text(encoding="utf-8"))


def commands() -> list[str]:
    """The commands it shows with arguments; a bare `bg3bench arena` in a sentence names the command."""
    return re.findall(r"`((?:uv run )?bg3bench [\w-]+ [^`]+)`", text())


def test_the_guide_shows_play_render_and_send():
    shown = " | ".join(commands())
    for want in (
        "bg3bench arena --pair profiles/",
        "bg3bench submit runtime/sessions/my-pairing --video m1=",
        "bg3bench saves install",
    ):
        assert want in shown, want


def test_every_command_in_the_guide_is_written_with_uv_run():
    """walk-report minor 1: a fresh clone has no bg3bench on PATH; `uv run bg3bench ...` works as written."""
    assert commands() and [c for c in commands() if not c.startswith("uv run ")] == []


@pytest.mark.parametrize("command", commands())
def test_every_command_in_the_guide_parses(command: str):
    argv = shlex.split(PLACEHOLDER.sub("x", command.removeprefix("uv run ")))[1:]
    try:
        cli.parser().parse_args(argv)
    except SystemExit as e:
        pytest.fail(f"`{command}` does not parse: exit {e.code}")


def test_the_players_table_is_the_releases():
    rows = dict(
        re.findall(r"^\| `(pi/[^`]+)` \| `(profiles/[^`]+)` \|$", DOC.read_text(encoding="utf-8"), re.MULTILINE)
    )
    assert rows == {p: e["profile"] for p, e in REL.players.items()}
    unverified = [p for p, e in REL.players.items() if not e["verified"]]
    assert unverified == ["pi/deepseek-v4-pro"]
    assert "The arena allows `pi/deepseek-v4-pro` without it being a verified bench profile" in text()


def test_the_key_table_names_each_players_profile_variable():
    rows = re.findall(r"^  \| (`pi/[^|]+) \| `([A-Z0-9_]+)` \|$", DOC.read_text(encoding="utf-8"), re.MULTILINE)
    shown = {p: var for players, var in rows for p in re.findall(r"`(pi/[^`]+)`", players)}
    assert shown == {p: key_env(e["profile"]) for p, e in REL.players.items()}


def key_env(profile: str) -> str:
    endpoint = profiles.load(REPO / profile).endpoint
    assert endpoint is not None, profile
    return endpoint.api_key_env


def test_the_numbers_are_the_releases():
    t = text()
    seeds = REL.doc["seeds"]
    assert REL.name == community_arena.DEFAULT == "community-arena-v3" and REL.max_cost_per_match is None
    rows = dict(re.findall(r"^\| `(pi/[^`]+)` \| \$([0-9.]+) \|$", DOC.read_text(encoding="utf-8"), re.MULTILINE))
    assert {p: float(c) for p, c in rows.items()} == REL.doc["suggested_cap_per_side"]
    pair = REL.suggested_cap("pi/deepseek-flash") + REL.suggested_cap("pi/deepseek-v4-pro")
    assert f"a match's cap is ${pair:.2f} and a pairing needs ${2 * pair:.2f}" in t
    assert "--cap 0.50 1.00" in t
    assert f"one of {seeds['count']} seeds, {seeds['base']} to {seeds['base'] + seeds['count'] - 1}" in t
    assert f"`{REL.doc['save_zip']['zip']}`" in t
    assert "Those offline tests also run in CI's Windows job." in t
    assert "a match can pass its cap by one in-flight reply per side" in t
    assert "a match can pass its cap by one in-flight reply per side" in REL.doc["about"]


def test_the_rules_are_said_in_the_sites_words():
    t = text()
    assert (
        "A pairing counts only when both of its ticketed matches are submitted and valid; a submitter who leaves a "
        "started arena ticket unsubmitted after it expires is left out of the community ratings." in t
    )
    assert "Its ratings are separate from ours and not verified." in t
    assert (
        "Log in to the site once with `uv run bg3bench login --site https://benchmark.bogdantruta.com`, as step 1 of"
        in t
    )
    assert "A submitter can end a match early by making a side fail; such pairings are listed but not rated." in t


def test_a_crashed_match_is_sent_without_a_video():
    """D-y/D-z: bg3bench submit sends a crashed match (no arena.json) as invalid harness_failure, with no --video."""
    t = " ".join(text().split())
    assert (
        "A match that crashed (the game runner stopped without writing `arena.json`) is still submitted, without a video"
        in t
    )
    assert "uploads the bundle without asking for `--video`" in t and "invalid (`harness_failure`)" in t
    assert "If match 1 ends invalid or crashes, `bg3bench arena` doesn't play match 2" in t


def test_a_plumbing_pairing_is_said_as_main_plays_it_and_the_tag_played_it():
    """AB-10: bg3bench arena on main plays both matches of a plumbing pairing (arena_play.plumbing_end); the release's
    tag (14e61c9f) still stops after its scripted match 1, which is what the Windows test of 2026-12-05 played."""
    t = text()
    assert "known bug" not in t and "A plumbing pairing never plays match 2" not in t
    assert (
        "One plumbing pairing with scripted sides (`--plumbing`), with the tag's code. Its match 1 was played, "
        "rendered, submitted and accepted; its match 2 wasn't played, since that code stops a pairing after an invalid "
        "match 1." in t
    )
    assert (
        "A scripted match always ends invalid, by design. `bg3bench arena` on `main` plays both matches of a plumbing "
        "pairing; the code at the release's tag `community-arena-v1` stops it after match 1, as after any invalid match "
        "1. The site takes plumbing pairings only on our test site, lists them as plumbing tests and never counts them."
        in t
    )


def test_the_guide_says_main_guides_the_youtube_step_and_stops_a_video_the_site_would_reject():
    """bg3bench.guided and youtube_check (owner 2026-12-10): in a terminal, main's submit asks one URL per match; a
    link that fails the site's R53 rule stops that match's upload unless --send-anyway; a check that can't run goes on."""
    t = text()
    assert "asks for that video's URL, match 1 first, then match 2" in t
    assert "it checks and sends the pasted ones after its last question" in t
    assert "Press Enter without a URL to stop there and send by hand with step 4" in t
    assert "The site rejects a match whose video fails that check, so nothing of that match is uploaded" in t
    assert (
        "fix it and run the command again (after pasted URLs, with the `--video` values the error names: one for each"
        " match not sent yet). `--send-anyway` uploads it anyway and says that the site will reject it" in t
    )
    assert "it says the link could not be checked and goes on" in t
    assert "sends only the video's URL to YouTube" in t
    a = cli.parser().parse_args(["submit", "x", "--send-anyway", "--no-open"])  # the flags it names exist
    assert a.send_anyway and a.no_open


def test_the_guide_says_a_match_in_error_is_uploaded_again_and_nothing_else_is():
    """arena_submit.resend (website #55: a match the site's check ended in error goes again)."""
    assert (
        "when the site's check of a match ends in error (for example, YouTube didn't answer its video lookup), running"
        " the command again uploads that match again, and its record keeps the earlier submission's id; a match in any"
        " other status is never sent again." in text()
    )
