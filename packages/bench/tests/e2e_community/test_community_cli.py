# pyright: basic
"""The submitter's real command, `bg3bench submit` (bg3bench.cli.main), on replayed bench-v0.11 runs against the fake
site: the steps a submitter types (SUBMIT.md), the dry run, and what it says when it can't go on.

Only the renderer is swapped (Deps.render): the run copies have no recording, so community_replay.fake_render writes
what bg3harness.video would, from the job the command built. Everything else is the command's own: pack (ticketed by
the --release file), validate, add_render, add_video, the upload client and the poll, to the fake site over HTTP.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import community_replay as cr
import pytest
from community_world import World, fixture_run

from bg3bench import cli, tickets
from bg3bench.serve import submit, video
from bg3bench.submission import codes, ticket_hash

pytestmark = pytest.mark.integration

YOUTUBE = "https://youtu.be/dQw4w9WgXcQ"


class Cli:
    """`bg3bench` with this world's site, token file, release and an empty checkout (no .env values)."""

    def __init__(self, world: World):
        self.world = world
        self.jobs: list[video.Job] = []
        self.config = world.tmp / "config"
        self.config.mkdir()
        (self.config / tickets.SITE_TOKEN).write_text(world.token + "\n")
        (world.tmp / "checkout").mkdir()

    def render(self, job: video.Job) -> None:
        self.jobs.append(job)
        cr.fake_render(job.source, job.out)

    def deps(self, render=None) -> cli.Deps:
        return cli.Deps(
            render=render or self.render,
            environ={tickets.CONFIG_ENV: str(self.config)},
            now=lambda: self.world.clock.now(),
        )

    def __call__(self, *args: str, render=None, capsys=None) -> tuple[int, str, str]:
        out = io.StringIO()
        argv = [*args, "--site", self.world.url, "--release", str(self.world.release_file)]
        argv += ["--repo", str(self.world.tmp / "checkout")]
        rc = cli.main(argv, deps=self.deps(render), out=out)
        err = capsys.readouterr().err if capsys else ""
        return rc, out.getvalue(), err


def sessions(world: World) -> Path:
    d = world.tmp / "runtime" / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ticketed_run(world: World, name: str = "run") -> cr.Replayed:
    """A run played back under a ticket into <runtime>/sessions/<name>, where a matrix leaves its runs."""
    return world.replay(fixture_run(world, f"{name}-src"), name, dst=sessions(world) / name)


def nonce_of(world: World, r: cr.Replayed) -> str:
    assert r.ticket is not None
    return world.site.ticket_doc(r.ticket["id"])["nonce"]


def plain_run(world: World, name: str = "plain") -> Path:
    return cr.unpack_fixture(sessions(world) / name)


@pytest.fixture
def bg3bench(world):
    return Cli(world)


def test_the_submitters_steps_end_to_end(world, bg3bench, capsys):
    """SUBMIT.md's steps after the run: submit (packs, renders, prints the YouTube text), submit --video --dry-run
    (shows what leaves, uploads nothing), submit --video (uploads), submit again (the status)."""
    r = ticketed_run(world)
    rc, out, _ = bg3bench("submit", str(r.run_dir), capsys=capsys)
    assert rc == 0, out
    title = re.search(r"title:\s+(.+)", out)
    assert title and json.loads((r.run_dir / "manifest.json").read_text())["run_id"] in title[1]
    code = ticket_hash.ticket_video_code(nonce_of(world, r))
    assert [j.video_code for j in bg3bench.jobs] == [code]  # the id line of the video shows the ticket's code

    rc, out, _ = bg3bench("submit", str(r.run_dir), "--video", YOUTUBE, "--dry-run", capsys=capsys)
    assert rc == 0, out
    assert "Local validation: accepted" in out
    assert f"Ticket: yes, video code {code}" in out
    assert "Model, from the client's log (logged): gpt-6-luna x27" in out
    assert "Dry run: nothing was uploaded." in out
    assert world.site.submissions == {}

    rc, out, _ = bg3bench("submit", str(r.run_dir), "--video", YOUTUBE, capsys=capsys)
    assert rc == 0, out
    (sid,) = world.site.submissions
    assert f"Uploaded: submission {sid}." in out and f"Status of {sid}: Pending" in out
    sent = world.site.submissions[sid]
    (shown,) = (r.run_dir.parents[1] / submit.SUBMISSIONS).glob(f"*/*/{submit.ARCHIVE}")
    assert shown.read_bytes() == sent.archive  # the archive the command listed is the one that left

    rc, out, _ = bg3bench("submit", str(r.run_dir), capsys=capsys)
    assert rc == 0 and f"Status of {sid}: Pending" in out and len(world.site.submissions) == 1


def test_a_run_without_a_ticket_is_shown_as_going_to_review(world, bg3bench, capsys):
    d = plain_run(world)
    assert bg3bench("submit", str(d), capsys=capsys)[0] == 0
    rc, out, _ = bg3bench("submit", str(d), "--video", YOUTUBE, "--dry-run", capsys=capsys)
    assert rc == 0 and "Local validation: accepted" in out
    assert "Ticket: none. The site takes the run into review, without the ticketed badge." in out
    unrun = re.search(r"not checked here.*: (.+)", out)
    assert unrun and {"T01", "T03"} <= set(unrun[1].split(", "))
    assert [j.video_code for j in bg3bench.jobs] == [""]


def test_one_byte_changed_in_a_ticketed_run_is_refused_with_a_next_step(world, bg3bench, capsys):
    r = ticketed_run(world)
    cr.flip_time_digit(r.run_dir / ticket_hash.FACTS, 10)
    rc, out, err = bg3bench("submit", str(r.run_dir), capsys=capsys)
    assert rc == 1
    assert "T03 failed" in out
    assert err.startswith("error: the local validation rejects this run\nnext: ")
    assert bg3bench.jobs == [] and world.site.submissions == {}


def test_another_runs_ticket_is_refused(world, bg3bench, capsys):
    other = ticketed_run(world, "other")
    d = plain_run(world)
    cr.shift_times(d, 3600)
    (d / tickets.TICKET_FILE).write_bytes((other.run_dir / tickets.TICKET_FILE).read_bytes())
    rc, out, err = bg3bench("submit", str(d), capsys=capsys)
    assert rc == 1 and "T03 failed" in out and "\nnext: " in err


def test_a_declared_base_model_the_log_does_not_show_is_flagged_not_refused(world, bg3bench, capsys):
    r = ticketed_run(world)
    assert bg3bench("submit", str(r.run_dir), capsys=capsys)[0] == 0
    rc, out, _ = bg3bench(
        "submit", str(r.run_dir), "--video", YOUTUBE, "--dry-run",
        "--model-name", "Luna tuned", "--base-model", "claude-opus-5-5", "--model-link", "https://example.org/luna",
        capsys=capsys,
    )  # fmt: skip
    assert rc == 0, out
    assert "Local validation: accepted, flags: model_mismatch" in out
    row = re.search(r"M01 failed: .*\n    next: (.+)", out)
    assert row and row[1] == codes.NEXT["M01"]  # QA Q2r2-01: the step that works, not "as it was logged"
    # QA Q2-28: a dry run says the real upload stops here; without --dry-run it does, unless --yes
    assert "Without --yes the upload stops here: the run's log doesn't show the model this submission names" in out
    # QA Q2r2-02: and says what sends it, not "Run the same command without --dry-run to send it."
    assert (
        "To send it, run the same command without --dry-run and with --base-model corrected, or with --yes added."
        in out
    )
    assert 'Model, declared by you: {"base_model": "claude-opus-5-5", "link": "https://example.org/luna"' in out


def test_mixed_models_are_shown_with_their_counts(world, bg3bench, capsys):
    src = fixture_run(world, "src")
    session = next((src / "pi-sessions").glob("*.jsonl"))
    rows = [json.loads(line) for line in session.read_text().splitlines()]
    for row in [r for r in rows if r.get("type") == "message"][::3]:
        row["message"]["responseModel"] = "gpt-6-1-sol"  # the API answered with another model (M02: not the ask)
    session.write_text("".join(json.dumps(r) + "\n" for r in rows))
    r = world.replay(src, "run", dst=sessions(world) / "run")
    assert bg3bench("submit", str(r.run_dir), capsys=capsys)[0] == 0
    rc, out, _ = bg3bench("submit", str(r.run_dir), "--video", YOUTUBE, "--dry-run", capsys=capsys)
    assert rc == 0 and "Model, from the client's log (logged): gpt-6-1-sol x9, gpt-6-luna x18" in out


def test_a_run_without_its_recording_says_what_to_do_next(world, bg3bench, capsys):
    """The real renderer's first step on a run copy with no recording: refused, with the next step."""
    r = ticketed_run(world)
    run_id = json.loads((r.run_dir / "manifest.json").read_text())["run_id"]
    rc, _, err = bg3bench("submit", str(r.run_dir), render=cli.render_process, capsys=capsys)
    assert rc == 1
    assert err == (
        f"error: {run_id} has no recording ({video.RECORDING_INDEX} in its run dir)\n"
        "next: a run needs its recording (play it with recording on) and ffmpeg on PATH\n"
    )
    assert world.site.submissions == {}


def test_ticket_code_prints_the_sites_code(world, capsys):
    r = ticketed_run(world)
    out = io.StringIO()
    assert cli.main(["ticket-code", str(r.run_dir)], out=out) == 0
    assert f"video code: {ticket_hash.ticket_video_code(nonce_of(world, r))}" in out.getvalue()
