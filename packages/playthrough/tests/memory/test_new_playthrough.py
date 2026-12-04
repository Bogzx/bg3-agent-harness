# pyright: basic
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from bg3play.memory import memlib, new_playthrough

from tests.memory._testutil import isolate_git


class NewPlaythroughTest(unittest.TestCase):
    def setUp(self):
        isolate_git()
        self.root = Path(tempfile.mkdtemp(prefix="bg3root-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        shutil.copytree(memlib.TEMPLATE_DIR, self.root / "memory-template")
        (self.root / "play").mkdir()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = new_playthrough.main([*args, "--repo-root", str(self.root)])
        return rc, out.getvalue(), err.getvalue()

    def test_creates_memory_repo_and_symlink(self):
        rc, _out, err = self.run_main("run1")
        self.assertEqual(rc, 0, err)
        mem = self.root / "playthroughs" / "run1" / "memory"
        for f in memlib.REQUIRED_FILES:
            self.assertTrue((mem / f).is_file(), f)
        for d in memlib.REQUIRED_DIRS:
            self.assertTrue((mem / d).is_dir(), d)
        self.assertTrue((mem / ".gitignore").is_file())
        self.assertIn("# Playthrough: run1", (mem / "PLAYTHROUGH.md").read_text())
        self.assertNotIn("{{", (mem / "PLAYTHROUGH.md").read_text())
        log = memlib.git(mem, "log", "--format=%s").stdout.split("\n")
        self.assertEqual(log[0], "S000 init run1")
        self.assertEqual(memlib.git(mem, "status", "--porcelain").stdout, "")
        link = self.root / "play" / "memory"
        self.assertTrue(new_playthrough.is_link(link))  # a symlink; on Windows a junction (absolute)
        if sys.platform != "win32":
            self.assertFalse(os.path.isabs(os.readlink(link)))  # relative, so the repo can move
        self.assertEqual(link.resolve(), mem.resolve())

    def test_its_output_prints_on_a_cp1252_stdout(self):
        # QA Q1-23: Windows' stdout redirected (or over ssh) is cp1252; "play/memory → ..." raised after the memory
        # and the junction were made, exit 1
        self.run_main("run1")
        for name in ("run2", "run3"):  # run2 replaces run1's link: the "was ..." line too
            out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                rc = new_playthrough.main([name, "--repo-root", str(self.root)])
            out.flush()
            self.assertEqual(rc, 0)
            self.assertIn(b"play/memory -> ", out.buffer.getvalue())  # pyright: ignore[reportAttributeAccessIssue]

    def test_its_output_names_a_junction_as_typed_and_the_uv_command(self):
        # QA round 2 Q1r2-10: Windows' readlink of the junction printed "play/memory -> \\\\?\\C:\\...", and "next:" had
        # no `uv run python`
        with mock.patch.object(new_playthrough.os, "readlink", lambda p: "\\\\?\\C:\\Repo\\pt\\memory"):
            rc, out, _ = self.run_main("run1")
        self.assertEqual(rc, 0)
        self.assertIn("play/memory -> C:\\Repo\\pt\\memory\n", out)
        self.assertIn("next: uv run python runner/play.py run --playthrough", out)
        self.assertEqual(new_playthrough.shown("\\\\?\\UNC\\host\\share\\m"), "\\\\host\\share\\m")
        self.assertEqual(new_playthrough.shown("../playthroughs/run1/memory"), "../playthroughs/run1/memory")

    def test_replaces_existing_symlink(self):
        self.run_main("run1")
        rc, out, _ = self.run_main("run2")
        self.assertEqual(rc, 0)
        self.assertIn("replaced play/memory symlink", out)
        self.assertEqual(
            (self.root / "play" / "memory").resolve(), (self.root / "playthroughs" / "run2" / "memory").resolve()
        )

    def test_windows_links_with_a_junction_and_replaces_it(self):
        # a symlink needs Developer Mode or admin rights on Windows; a junction (absolute target) needs neither
        play, made = self.root / "play", []
        mem1, mem2 = self.root / "pt1" / "memory", self.root / "pt2" / "memory"
        mem1.mkdir(parents=True)
        mem2.mkdir(parents=True)

        def junction(target, link):
            made.append((target, link))
            os.mkdir(link)  # stands in for the junction (Linux has none)

        prev = new_playthrough.link_play_memory(play, mem1, windows=True, junction=junction)
        self.assertEqual((prev, made), (None, [(str(mem1.resolve()), str(play / "memory"))]))
        with (
            mock.patch.object(Path, "is_junction", lambda p: p == play / "memory"),
            mock.patch.object(os, "readlink", lambda p: str(mem1.resolve())),
        ):
            self.assertTrue(new_playthrough.is_link(play / "memory"))
            prev = new_playthrough.link_play_memory(play, mem2, windows=True, junction=junction)
        self.assertEqual(prev, str(mem1.resolve()))
        self.assertEqual(made[-1], (str(mem2.resolve()), str(play / "memory")))
        self.assertTrue(mem1.is_dir())  # the old target is untouched

    def test_refuses_real_directory_at_link(self):
        (self.root / "play" / "memory").mkdir()
        rc, _, err = self.run_main("run1")
        self.assertEqual(rc, 1)
        self.assertIn("not a symlink", err)

    def test_refuses_existing_nonempty_dest(self):
        self.run_main("run1")
        rc, _, err = self.run_main("run1")
        self.assertEqual(rc, 1)
        self.assertIn("already exists", err)

    def test_custom_memory_dir_and_no_link(self):
        dest = self.root / "elsewhere" / "mem"
        rc, _, err = self.run_main("run1", "--memory-dir", str(dest), "--no-link")
        self.assertEqual(rc, 0, err)
        self.assertTrue((dest / "HANDOFF.md").exists())
        self.assertFalse((self.root / "play" / "memory").exists())

    def test_invalid_name(self):
        rc, _, _ = self.run_main("../evil")
        self.assertEqual(rc, 2)

    def test_fresh_memory_lints_clean(self):
        from bg3play.memory import lint

        self.run_main("run1")
        r = lint.lint(self.root / "play" / "memory")
        self.assertEqual(r.errors, [])


if __name__ == "__main__":
    unittest.main()
