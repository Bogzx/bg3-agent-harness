"""docs/SUBMIT.md against the real `bg3bench` command line: every `bg3bench ...` command the guide shows parses with
cli.parser() (placeholders filled in), login is shown with --site (without a saved site it refuses), and the guide
names the status page the command prints (<site>/submission?id=<id>) and YouTube's 15-minute limit."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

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


def test_the_guide_names_the_status_page_and_the_youtube_limit():
    text = re.sub(r"\s+", " ", DOC.read_text(encoding="utf-8"))
    assert "/submission?id=<submission id>" in text
    assert "longer than 15 minutes only after it is verified by phone" in text
    assert "`bench run`" not in text  # no such command: play.py bench run --matrix


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_the_guide_says_first_which_suite_takes_runs_and_where_its_start_saves_are():
    """bench-v0.13 (released with tickets) is the current community suite; bench-v0.11 has no tickets.
    Its start saves are downloaded from the site's /submit page, and no saves address is named (none is public)."""
    intro = _flat(DOC.read_text(encoding="utf-8").split("\n## ", 1)[0])  # what a newcomer reads first
    assert intro.startswith(
        "# Submitting a run to the BG3 Bench site bench-v0.13 is the current community suite, open on the bench site"
        " since 2026-12-16. bench-v0.12 takes no new runs."
    )
    assert "bench-v0.11 doesn't" in intro and "planned" not in intro
    assert "same scenarios and grading as bench-v0.12" in intro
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


SITE = "https://benchmark.bogdantruta.com"


def test_the_guide_names_the_sites_address_and_writes_the_commands_out():
    # QA Q6-03: once production is live the guide names its address, and the commands carry it, not a placeholder.
    text = _flat(DOC.read_text(encoding="utf-8"))
    assert "<the site>" not in text and "isn't public yet" not in text
    before = _flat(DOC.read_text(encoding="utf-8").split("## The four steps", 1)[0])
    assert f"The site is at {SITE}." in before
    assert f"uv run bg3bench login --site {SITE}" in commands()
    assert f"`{SITE}/submission?id=<submission id>`" in text


def test_the_repo_readme_names_the_sites_address():
    readme = _flat((suite.PACKAGE_ROOT.parents[1] / "README.md").read_text(encoding="utf-8"))
    # the sentence may start with "Its" or "its" (#211 made it a sentence of its own); the /submit link must stay
    assert f"start saves are on the bench site's [/submit page]({SITE}/submit)" in readme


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
    assert "`uv run bg3bench submit runtime/sessions/<run> --repack` packs the run and renders its video again" in text
    assert "uv run bg3bench submit runtime/sessions/<run> --repack" in commands()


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


def _before_you_start() -> str:
    return _flat(DOC.read_text(encoding="utf-8").split("## Before you start", 1)[1].split("## The four steps", 1)[0])


def test_the_guide_says_where_the_start_saves_go_as_the_harness_finds_them(monkeypatch: pytest.MonkeyPatch):
    """QA Q6-04: the guide said where to download the saves, not where they go. The two Story folders it names are
    the ones steam_paths.saves_dir gives on Linux and on Windows, and the command it names is the installer's."""
    from pathlib import Path

    from bg3ai import hostos
    from bg3harness import steam_paths

    text = _before_you_start()
    monkeypatch.setattr(hostos, "WINDOWS", False)  # the host's own OS doesn't matter (CI runs this on Windows too)
    linux = steam_paths.saves_dir({}, Path("~")).as_posix()
    monkeypatch.setattr(hostos, "WINDOWS", True)
    windows = steam_paths.saves_dir({"LOCALAPPDATA": "%LOCALAPPDATA%"}, Path("~")).as_posix()
    assert f"Linux: `{linux}`" in text
    assert "Windows: `" + windows.replace("/", "\\") + "`" in text
    windows_doc = _flat((suite.PACKAGE_ROOT.parents[1] / "docs" / "WINDOWS.md").read_text(encoding="utf-8"))
    assert "`" + windows.replace("/", "\\") + "`" in windows_doc and "bg3bench saves install" in windows_doc
    assert "`uv run bg3bench saves install <zips or their folder>` puts them in the game's Story save folder" in text
    assert "folder sits directly in the Story folder" in text and "Steam Cloud" in text
    assert "`fight_act2_house_of_healing`, has no start save yet, so it can't be played" in text  # QA Q6-17


def test_the_guide_names_the_account_age_the_site_asks_for():
    # QA Q6-21: the site's /api/config min_account_age_days (30, CONTRACT/F-launch default for open submissions)
    assert "A GitHub account at least 30 days old, to sign in to the site." in _before_you_start()


def _step(n: int) -> str:
    return _flat(DOC.read_text(encoding="utf-8").split(f"\n{n}. ", 1)[1].split(f"\n{n + 1}. ", 1)[0])


def test_step_2_names_a_matrix_whose_run_can_be_submitted_and_the_all_or_none_rule():
    """QA Q6-05: step 2 named `<file>.toml` and the README the pilot matrix, whose runs can't be submitted. QA Q6-06:
    /terms' all-or-none rule came nowhere in the steps; it comes before the run is played."""
    step2 = _step(2)
    assert "--matrix packages/bench/matrices/community-v013.toml" in step2 and "<file>.toml" not in step2
    assert (suite.PACKAGE_ROOT / "matrices" / "community-v013.toml").is_file()
    assert (
        "Before you play, know the rule the site's terms (/terms) set: you submit every valid run of a cell (one"
        " scenario, one model, one condition) or none of them. Picking the best of several attempts is a false"
        " submission." in step2
    )
    readme = (suite.PACKAGE_ROOT / "README.md").read_text(encoding="utf-8")
    assert "`matrices/community-v013.toml` is an example" in readme and "pilot-2026-10-22.toml" not in readme


def test_step_1_says_login_tells_about_ticket_reports_before_the_token():
    # QA Q6-14: cli.login prints the notice before it asks (test_cli.py checks the order)
    assert "Before it asks for the token, it tells you that while this computer is logged in" in _step(1)


def test_the_quickstart_status_is_current():
    """QA Q6-16: QUICKSTART's status named bench-v0.11 only, and said the panel's Validate and Render video wait for
    bg3bench.submission, which the bench has (serve/submit.py imports it)."""
    import importlib

    quick = _flat((suite.PACKAGE_ROOT.parents[1] / "docs" / "QUICKSTART.md").read_text(encoding="utf-8"))
    status = quick.split("## ", 1)[0]  # the page's intro, before its first section
    assert "bench-v0.13 (`packages/bench/releases/bench-v0.13.json`)" in status and "community suite" in status
    importlib.import_module("bg3bench.submission.pack")
    assert "until the bench has that module" not in quick


def test_windows_step_7_says_which_invalid_runs_are_played_again():
    """QA Q7-22: step 7 gave "a harness failure" as the invalid run that is played again, but a client that can't start
    is a harness failure the matrix doesn't rerun (matrix.SETUP, QA Q7-19): it stops, as the stops after step 13 say."""
    from bg3bench import matrix

    text = _flat((suite.PACKAGE_ROOT.parents[1] / "docs" / "WINDOWS.md").read_text(encoding="utf-8"))
    assert matrix.MAX_RERUNS == 2 and matrix.SETUP == "setup failed"
    assert "run that ends invalid (for example the game crashed or hung, or the agent stopped answering) is played" \
        " again, at most twice" in text  # fmt: skip
    assert "A run whose agent's client (pi) can't start is not played again: the matrix stops until you fix it" in text
    assert "for example a harness failure" not in text


def test_the_guide_says_submit_guides_the_youtube_step_and_checks_the_link_first():
    """bg3bench.guided and youtube_check (owner 2026-12-10): the terminal flow, how to do it by hand, the stop on a link
    the site wouldn't take, --send-anyway, the check that can't run, and what goes to YouTube."""
    text = _flat(DOC.read_text(encoding="utf-8"))
    step3, step4 = _flat(_step(3)), _flat(_step(4))
    assert "opens YouTube's upload page in your browser and the folder that holds the video" in step3
    assert "puts the title on the clipboard (with wl-copy, xclip or xsel on Linux, clip.exe on Windows" in step3
    assert "Press Enter without a URL to stop there and come back later with step 4. `--no-open` skips" in step3
    assert "or run `uv run bg3bench submit runtime/sessions/<run> --video <the YouTube URL>`" in step4
    assert "If it fails that check, nothing is uploaded" in step4
    assert "fix it and run the command again (with `--video <the URL>` if you pasted it)" in step4
    assert "Run in a terminal, the command then helps with this" in step3  # since the tag bench-v0.12.4 (README)
    assert "on `main`" not in text and "It first checks the video link on YouTube" in step4
    assert "The benchmark panel does the same from its Results screen" in step3
    assert "`--send-anyway` uploads it anyway and says what the site will then do with it" in step4
    assert "it says the link could not be checked and goes on" in step4
    assert "`submit` sends only the video's URL to YouTube (its public oEmbed page)" in text
    a = cli.parser().parse_args(["submit", "x", "--send-anyway", "--no-open"])  # the flags it names exist
    assert a.send_anyway and a.no_open


ROOT = suite.PACKAGE_ROOT.parents[1]


def _doc(rel: str) -> str:
    return _flat((ROOT / rel).read_text(encoding="utf-8"))


def test_the_panel_takes_the_saved_site_and_the_guides_keep_site_for_the_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """walk 3 M4: the panel from bench-v0.13 on (in main since PR #200) uses the site `bg3bench login` saved when
    neither --site nor $BG3BENCH_SITE names one (test_panel_server's main_site), so the documented command needs no
    --site; the tag bench-v0.12.4's panel doesn't, and the guides say to start that one with --site."""
    from test_panel_server import main_site

    from bg3bench import tickets

    monkeypatch.delenv(tickets.SITE_ENV, raising=False)
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / tickets.SITE_FILE).write_text(SITE + "\n")
    assert main_site(monkeypatch, tmp_path, []) == (SITE, SITE)
    quick = _doc("docs/QUICKSTART.md")
    assert "uv run --project packages/bench bg3bench-serve # http://127.0.0.1:8790/" in quick
    assert (
        "Without either, the panel uses the site `bg3bench login` saved (from bench-v0.13 on, and in main since PR"
        " #200), read when it is used, together with the saved token" in quick
    )
    assert (
        f"The panel at the tag bench-v0.12.4 doesn't read that saved site, so start that one with `--site {SITE}`"
        in (quick)
    )
    submit = _flat(DOC.read_text(encoding="utf-8"))
    assert "From bench-v0.13 on (and in main since PR #200) the panel takes the site's URL from there too" in submit
    assert f"the panel at bench-v0.12.4 doesn't, so start that one with `--site {SITE}`" in submit


def test_setup_says_which_bg3le_counts_before_the_build_command():
    """walk 3 M1: section 3 had the reader build bg3le (11 min, ~12 GB) before it said which bg3le counts."""
    section = _flat((ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8").split("## 3. Clone and install", 1)[1])
    says = section.find("From bench-v0.13 on, the bg3le you build here at the release's tag is that bg3le.")
    assert -1 < says < section.find("tools/build_bg3le.sh")
    assert "One built from other code, or for bench-v0.12 or earlier, plays and is fine for local runs only" in section


def test_the_guides_say_a_build_at_the_tag_counts_and_an_older_releases_build_doesnt():
    """walk 3 M1, M2: from bench-v0.13 on a build at the release's tag gives the pinned sha256 (P02), and the guides
    say a bench-v0.12 or Hotfix 10 copy's run doesn't count."""
    setup = _doc("docs/SETUP.md")
    assert (
        "From bench-v0.13 on, a bg3le you build with `tools/build_bg3le.sh` at the release's tag is the release's"
        in (setup)
    )
    assert "No prebuilt of those releases' binary is published, so a Linux run of those releases can't count" in setup
    depot = _doc("docs/GAME-UPDATES.md").split("## Getting the pinned build with download_depot", 1)[1]
    depot = depot.split("1. Check the disk", 1)[0]
    assert "On Linux a copy of bench-v0.13's build counts with the bg3le a build at bench-v0.13's tag gives" in depot
    assert "a copy of Hotfix 10, for bench-v0.12 or earlier, plays local runs only" in depot


def test_the_linux_guide_starts_with_the_published_download_and_a_tag_that_has_start():
    """2026-12-21: SETUP.md sent every Linux newcomer to `git checkout bench-v0.13`, where `uv run bg3bench start`
    doesn't exist, and to a 12 GB Docker build. The download is on main (the tags' prebuilt.toml is empty)."""
    from bg3harness import bg3le_prebuilt

    url, sha = bg3le_prebuilt.config({})
    assert url.startswith("https://github.com/Bogzx/bg3-agent-harness/releases/download/") and len(sha) == 64
    section = (ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8").split("## 3. Clone and install", 1)[1]
    first = section.split("```bash", 1)[1].split("```", 1)[0]
    assert "tools/bg3le_prebuilt.py fetch" in first and "build_bg3le.sh" not in first
    for doc in ("docs/SETUP.md", "docs/QUICKSTART.md", "docs/WINDOWS.md", "packages/bench/docs/SUBMIT.md"):
        assert not re.search(r"git checkout bench-v0\.13(?!\.)|from the tag\s+`bench-v0\.13`", _doc(doc)), doc
        assert "when its release is published" not in _doc(doc), doc


def test_the_guides_say_what_a_windows_bench_run_gets():
    """walk 3 M6, M2: README and SUBMIT's "Before you start" said "Linux or Windows" without this. bench-v0.13's
    release has Windows pins measured on Hotfix 11 (2026-12-16) with parity unchecked, and the depot path is untested on
    Windows (review-199 F2)."""
    readme = " ".join(_doc("README.md").split())
    assert (
        "bench-v0.13's release has Windows pins too, measured on Hotfix 11 with the Script Extender 33.0.0.0, and a "
        'Windows run carries the "parity not checked" flag.' in readme
    )
    before = " ".join(_before_you_start().split())
    assert "bench-v0.13's release has Windows pins, measured on Hotfix 11 with the Script Extender 33.0.0.0" in before
    depot = _doc("docs/GAME-UPDATES.md").split("## Getting the pinned build with download_depot", 1)[1]
    depot = " ".join(depot.split("1. Check the disk", 1)[0].split())
    assert "On Windows the steps are untested" in depot
    assert 'a Windows run carries the "parity not checked" flag' in depot


def test_the_windows_guide_says_the_recording_takes_the_game_window_with_or_without_a_monitor():
    # D200 / rev G4 (2026-12-17) warned that bench-v0.13 recorded the whole screen with a monitor attached; harness
    # #213 records the game window only, so the guide says that and no longer tells a submitter to close other windows
    windows = _flat((suite.PACKAGE_ROOT.parents[1] / "docs" / "WINDOWS.md").read_text(encoding="utf-8"))
    assert (
        "It is now the only way the harness captures the game on Windows, with or without a monitor: the recording "
        "and the screenshots take the game window alone." in windows
    )
    assert "records the whole screen on Windows" not in windows
