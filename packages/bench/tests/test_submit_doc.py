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


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_the_guide_says_first_which_suite_takes_runs_and_where_its_start_saves_are():
    """bench-v0.12 (released with tickets) is the suite the site takes community runs of; bench-v0.11 has no tickets.
    Its start saves are downloaded from the site's /submit page, and no saves address is named (none is public)."""
    intro = _flat(DOC.read_text(encoding="utf-8").split("\n## ", 1)[0])  # what a newcomer reads first
    assert intro.startswith(
        "# Submitting a run to the BG3 Bench site bench-v0.12 is the first suite the site takes community runs of."
    )
    assert "bench-v0.11 doesn't" in intro and "planned" not in intro
    assert "same scenarios and grading as bench-v0.11" in intro
    before = _flat(DOC.read_text(encoding="utf-8").split("## The four steps", 1)[0])
    assert "Download them from the site's /submit page" in before
    assert not re.search(r"https?://[^ <]*saves", before)


def test_the_guide_says_windows_runs_are_listed_as_parity_not_checked():
    text = _flat(DOC.read_text(encoding="utf-8"))
    assert '"parity not checked"' in text and "docs/WINDOWS.md" in text


def test_verified_means_an_admin_checked_it_and_no_rerun_is_promised():
    text = _flat(DOC.read_text(encoding="utf-8"))
    assert (
        "A community run the admin checks by hand is marked verified and counts in its model's numbers, but gets no"
        " place: places come only from the release's ranking of our own runs. The submitter doesn't need to do anything"
        " for it: the admin decides which runs to check." in text
    )  # the site's statement (fix/q4-a), word for word
    assert not re.search(r"re-?run", text, re.IGNORECASE)


def test_a_run_shows_on_the_board_after_the_checks_not_straight_away():
    text = _flat(DOC.read_text(encoding="utf-8"))
    assert "shows on the board after the site's checks have run" in text
    assert "straight away" not in text and "straight onto" not in text


def test_the_guide_says_the_site_has_no_public_address_yet():
    before = _flat(DOC.read_text(encoding="utf-8").split("## The four steps", 1)[0])
    assert "The site isn't public yet; its address goes here when it is." in before
    assert "`https://<the site>`" in before  # the placeholder the commands use, explained before step 1


def test_the_bench_readme_links_the_guide():
    assert "[docs/SUBMIT.md](docs/SUBMIT.md)" in (suite.PACKAGE_ROOT / "README.md").read_text(encoding="utf-8")


def test_only_a_check_the_site_is_set_up_for_sends_a_run_to_review():
    text = _flat(DOC.read_text(encoding="utf-8"))
    assert "a check couldn't run" not in text
    assert "or a check the site is set up for that couldn't run" in text
    assert "A check the site isn't set up for" in text and "shows as not checked" in text
    assert "holds nothing back" in text


def test_the_guide_says_how_to_take_a_run_back():
    # QA Q2-34: the CLI has no withdraw command; the site's status page has "Withdraw this run" for a run that is being
    # checked, in review or on the board (site status.js canWithdraw), and a withdrawn run keeps its run id reserved
    # (site submissions.ts NOT_RESERVING), as the CLI keeps it submitted.
    text = _flat(DOC.read_text(encoding="utf-8"))
    assert (
        'To take a run back while it is being checked, in review or on the board, use "Withdraw this run" on its status'
        " page. A withdrawn run can't be sent again." in text
    )


def test_login_checks_the_token_with_the_site_before_saving_it():
    # QA Q2-04: bench/submit-cli-qa1 cli.py login asks the site about the token (_check_token) before it writes the token
    # file; a 401 or 403 refuses with the site's reason and saves nothing.
    step1 = _flat(DOC.read_text(encoding="utf-8").split("2. Run the bench", 1)[0].split("1. Log in once.", 1)[1])
    assert (
        "The command checks the token with the site before it saves it: if the site doesn't accept it, nothing is saved"
        " and the error says why and what to do." in step1
    )


def test_the_guide_says_how_to_pack_a_run_again():
    # QA Q2-10: running submit again reuses the prepared bundle; bench/submit-cli-qa1 adds --repack (pack and render
    # again), the next step F01, F02 and M02 give. The command is in commands(), so it must parse with the real CLI.
    text = _flat(DOC.read_text(encoding="utf-8"))
    assert "`bg3bench submit runtime/sessions/<run> --repack` packs the run and renders its video again" in text
    assert "bg3bench submit runtime/sessions/<run> --repack" in commands()


def test_a_model_the_log_doesnt_show_stops_the_upload_unless_yes():
    # QA Q2-28: bench/submit-cli-qa1 cli.py _model_stop: a local M01 failure stops submit before the upload (a submitted
    # run can't be changed); --yes sends it as it is, and the site holds it for review (M01 is a flag).
    text = _flat(DOC.read_text(encoding="utf-8"))
    assert "If the base model you declare doesn't match the logged id, the run goes to review." not in text
    assert (
        "If the log doesn't show the model the run names, or the base model you declare, `submit` stops before it uploads"
        " anything, because a submitted run can't be changed. If the base model you declared is wrong, correct"
        " `--base-model` and run the same command again. To send the run as it is, add `--yes`; the site then puts it in"
        " review." in text
    )
    # review b32: leaving --base-model out after a stop doesn't clear it (the prepared bundle keeps the declaration)
    assert "(or leave it out)" not in text


def test_the_guide_keeps_to_the_files_width():
    # review b32: a long line in the Markdown source is hard to review; the file wraps at 120 characters
    long = [n for n, line in enumerate(DOC.read_text(encoding="utf-8").splitlines(), 1) if len(line) > 120]
    assert long == []


def test_what_leaves_the_machine_names_the_machine_id_hash_the_manifest_carries():
    """pins.platform.host is published with every submitted run (land-prod-data.md's sentence), and the guide's
    description of it is what bg3harness.platform_pin.host_id computes: 16 hex of sha256(salt + machine id)."""
    import hashlib

    from bg3harness import platform_pin

    section = _flat(DOC.read_text(encoding="utf-8").split("## What leaves your machine", 1)[1].split("\n## ", 1)[0])
    assert (
        "Every run's manifest carries a machine id hash (`pins.platform.host`): the first 16 hex characters of the"
        " SHA-256 of a fixed salt and your computer's machine id (`/etc/machine-id` on Linux, `MachineGuid` on"
        " Windows). The id itself never leaves your computer. The hash is published with your run, so anyone can see"
        " that two runs with the same hash were played on the same computer."
    ) in section
    host = platform_pin.host_id("Linux", lambda _osn: "abc")
    assert host is not None and len(host) == 16
    assert host == hashlib.sha256(platform_pin.HOST_SALT + b"abc").hexdigest()[:16]
