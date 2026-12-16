# pyright: basic
"""bg3bench.pins: buildinfo, the mod version, the tree digest, the version pins and their drift (moved from
runner/test_runs.py)."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import bg3harness
from bg3harness import game_fingerprint
from bg3harness import pins as harness_pins

import bg3bench
from bg3bench import pins as R
from bg3bench import suite

FINGERPRINTS = "tools/dev/game_fingerprints.json"


def _git(answers: dict):
    """A fake pins._git: {first arg: stdout} (None: git failed)."""
    return lambda cwd, *args: answers.get(args[0])


class TmpDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bg3bench-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)


class Pins(TmpDir):
    def test_a_linked_pi_install_leaves_the_tree_clean(self):
        """A worktree's tools/pi/node_modules as a link to another checkout's: the repo's own .gitignore must cover it,
        or every match it plays records dirty: true (B1 smoke, 2026-11-05)."""
        repo = self.tmp / "repo"
        (repo / "tools" / "pi").mkdir(parents=True)
        shutil.copy(Path(__file__).resolve().parents[3] / ".gitignore", repo / ".gitignore")
        (repo / "tools" / "pi" / "package.json").write_text("{}")
        for args in (
            ["init", "-q"],
            ["add", ".gitignore", "tools/pi/package.json"],
            ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x"],
        ):
            subprocess.run(["git", *args], cwd=repo, check=True)
        elsewhere = self.tmp / "other-checkout-node_modules"
        elsewhere.mkdir()
        (repo / "tools" / "pi" / "node_modules").symlink_to(elsewhere)
        self.assertIs(harness_pins.repo_pin(repo)["dirty"], False)

    def test_buildinfo_mod_version_and_digest(self):
        info = R.buildinfo(
            "bg3le commit: 3728a68\npatch: 0001-a.patch 126c\npatch: 0002-b.patch 51bc\n"
            "built: 2026-10-13\nsha256: 7d4c\n"
        )
        self.assertEqual(
            info, {"commit": "3728a68", "sha256": "7d4c", "patches": ["0001-a.patch 126c", "0002-b.patch 51bc"]}
        )
        self.assertEqual(R.mod_version('<attribute id="Version64" type="int64" value="36028797018963968"/>'), "1.0.0.0")
        v = (1 << 55) | (2 << 47) | (3 << 31) | 4
        self.assertEqual(R.mod_version(f'id="Version64" type="int64" value="{v}"'), "1.2.3.4")
        self.assertIsNone(R.mod_version("<save/>"))
        self.assertEqual(R.tree_digest({"a": "1", "b": "2"}), R.tree_digest({"b": "2", "a": "1"}))
        self.assertNotEqual(R.tree_digest({"a": "1"}), R.tree_digest({"a": "2"}))

    def test_version_pins(self):
        dist = self.tmp / "dist"
        dist.mkdir()
        (dist / "BUILDINFO").write_text("bg3le commit: abc\npatch: 0001-x.patch 1\nsha256: feed\n")
        (dist / "libbg3le.so").write_bytes(b"the library")
        meta = self.tmp / "meta.lsx"
        meta.write_text('<attribute id="Version64" type="int64" value="36028797018963968"/>')
        git = _git(
            {
                "rev-parse": "92634f4\n",
                "status": " M runner/runs.py\n?? runner/new.py\n",
                "diff": "diff --git a/runner/runs.py\n",
                "describe": "v0.3.6-dirty\n",
            }
        )
        pins = R.version_pins(self.tmp, "25605617", dist, meta, {"Mods/x.lua": "aa"}, git)
        self.assertEqual(pins["game_build"], "25605617")
        self.assertEqual(
            pins["bg3le"],
            {
                "source": "v0.3.6-dirty",
                "local_changes": True,
                "commit": "abc",
                "patches": 1,
                "sha256": hashlib.sha256(b"the library").hexdigest(),
            },  # the bytes, not BUILDINFO's "feed" (review-195)
        )
        self.assertEqual(pins["mod"]["version"], "1.0.0.0")
        self.assertEqual((pins["repo"]["commit"], pins["repo"]["dirty"]), ("92634f4", True))
        self.assertEqual(len(pins["repo"]["diff"]), 16)
        self.assertEqual(
            pins["versions"],
            {"harness": bg3harness.__version__, "bench": bg3bench.__version__, "suite": suite.suite_version()},
        )
        # another edit → another diff hash; a clean tree has none
        other = R.repo_pin(
            self.tmp, _git({"rev-parse": "92634f4", "status": " M runner/runs.py\n", "diff": "something else"})
        )
        self.assertNotEqual(other["diff"], pins["repo"]["diff"])
        clean = R.repo_pin(self.tmp, _git({"rev-parse": "92634f4", "status": "", "diff": ""}))
        self.assertEqual(clean, {"commit": "92634f4", "dirty": False, "diff": None, "code_sha1": None})
        # no BUILDINFO: the binary's own sha256; no git, no manifest: None, never an exception
        (dist / "BUILDINFO").unlink()
        (dist / "libbg3le.so").write_bytes(b"elf")
        bare = R.version_pins(self.tmp, "", dist, self.tmp / "missing.lsx", {}, _git({}))
        self.assertEqual(len(bare["bg3le"]["sha256"]), 64)
        self.assertEqual(
            (bare["game_build"], bare["mod"], bare["repo"]["commit"], bare["bg3le"]["local_changes"]),
            (None, {"version": None, "sha1": None}, None, None),
        )
        (dist / "libbg3le.so").unlink()  # nothing built: no sha256
        self.assertIsNone(R.bg3le_pin(dist, self.tmp, _git({}))["sha256"])
        other = self.tmp / "elsewhere.so"  # $BG3AI_BG3LE_LIB naming another file: that file's bytes
        other.write_bytes(b"other")
        got = harness_pins.run_pins(self.tmp, "", dist, self.tmp / "missing.lsx", {}, _git({}), lib=other)
        self.assertEqual(got["bg3le"]["sha256"], hashlib.sha256(b"other").hexdigest())

    def test_code_digest_hashes_the_code_blobs_not_the_tests(self):
        # REVIEW-4 2.1: the release pins the code a run plays with besides the mod (bridge, runner, harness, play,
        # the pi client, uv.lock); its tests are left out, so a test-only commit keeps the pin
        tree = (
            "100644 blob aa11\tbridge/src/bg3ai/tools/travel.py\n"
            "100644 blob bb22\tpackages/harness/src/bg3harness/pi_client.py\n"
            "100644 blob cc33\tbridge/tests/test_travel.py\n"
            "100644 blob dd44\trunner/test_runs.py\n"
        )
        code = harness_pins.code_digest(self.tmp, _git({"ls-tree": tree}))
        want = R.tree_digest(
            {"bridge/src/bg3ai/tools/travel.py": "aa11", "packages/harness/src/bg3harness/pi_client.py": "bb22"}
        )
        self.assertEqual(code, want)
        edited = tree.replace("aa11", "ee55")
        self.assertNotEqual(harness_pins.code_digest(self.tmp, _git({"ls-tree": edited})), code)
        tests_only = tree.replace("cc33", "ff66").replace("dd44", "0077")
        self.assertEqual(harness_pins.code_digest(self.tmp, _git({"ls-tree": tests_only})), code)
        self.assertIsNone(harness_pins.code_digest(self.tmp, _git({})))  # no git
        pinned = R.repo_pin(self.tmp, _git({"rev-parse": "92634f4", "status": "", "diff": "", "ls-tree": tree}))
        self.assertEqual(pinned["code_sha1"], code)
        # a local edit under packages/harness/src makes the run dirty (it wasn't in the dirty paths before)
        for path in harness_pins.CODE_TREE:  # every pinned path is under a dirty-checked one
            self.assertTrue(any(path == c or path.startswith(c + "/") for c in harness_pins.CODE_PATHS), path)

    def test_an_edited_game_fingerprints_file_moves_the_code_pin(self):
        # review-hotfix11-prep round 8 G1: a run's game_build is checked against tools/dev/game_fingerprints.json
        # (game_fingerprint.PINS); outside the digest, a committed edit recording another executable as the pinned
        # build left code_sha1 at the release's, so the run counted
        self.assertEqual(game_fingerprint.PINS.relative_to(game_fingerprint.REPO).as_posix(), FINGERPRINTS)
        repo = self.tmp / "repo"
        (repo / "runner").mkdir(parents=True)
        (repo / "tools/dev").mkdir(parents=True)
        (repo / "runner/run.py").write_text("print()\n")
        (repo / FINGERPRINTS).write_text('{"27290467": {"sha256": "aa"}}\n')
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q", str(repo)], check=True)
        subprocess.run([*git, "-C", str(repo), "add", "-A"], check=True)
        subprocess.run([*git, "-C", str(repo), "commit", "-qm", "a"], check=True)
        code = harness_pins.code_digest(repo)
        self.assertIsNotNone(code)
        (repo / FINGERPRINTS).write_text('{"27290467": {"sha256": "bb"}}\n')
        subprocess.run([*git, "-C", str(repo), "commit", "-qam", "b"], check=True)
        self.assertNotEqual(harness_pins.code_digest(repo), code)

    def test_git_runs_or_gives_none(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        self.assertIsNone(R._git(repo, "rev-parse", "HEAD"))  # not a repository: git fails
        self.assertIsNone(R._git(self.tmp / "missing", "status"))  # no such cwd: OSError

    def test_pin_drift(self):
        first = {
            "game_build": "1",
            "bg3le": {"sha256": "a", "source": "v0.3.6-dirty"},
            "mod": {"sha1": "m"},
            "repo": {"commit": "c1", "dirty": False, "diff": None},
        }
        self.assertEqual(R.pin_drift(first, json.loads(json.dumps(first))), [])
        self.assertEqual(R.pin_drift(None, first), [])
        now = json.loads(json.dumps(first))
        now["game_build"] = "2"
        now["repo"].update(commit="c2", dirty=True, diff="d")
        self.assertEqual(
            R.pin_drift(first, now),
            ["game_build: 1 → 2", "repo.commit: c1 → c2", "repo.dirty: False → True", "repo.diff: None → d"],
        )
        # another harness or suite version drifts; a series from before the versions pin drifts from None
        now = {**first, "versions": {"harness": "0.1.0", "bench": "0.1.1", "suite": "bench-v0.1"}}
        later = {**now, "versions": {"harness": "0.2.0", "bench": "0.2.0", "suite": "bench-v0.2"}}
        self.assertEqual(
            R.pin_drift(now, later), ["versions.harness: 0.1.0 → 0.2.0", "versions.suite: bench-v0.1 → bench-v0.2"]
        )
        self.assertEqual(
            R.pin_drift(first, now), ["versions.harness: None → 0.1.0", "versions.suite: None → bench-v0.1"]
        )

    def test_platform_drift(self):
        """A series stays on one OS and extender (and one bg3se build); a Linux series started before platforms were
        pinned doesn't drift when its next run carries a Linux one."""
        first = {"game_build": "1", "bg3le": {"sha256": "a"}}
        linux = {**first, "platform": {"os": "linux", "extender": {"name": "bg3le", "version": "v0.3.6", "digest": "a"},
                                       "game_exe": None, "host": "0123456789abcdef"}}  # fmt: skip
        self.assertEqual(R.pin_drift(first, linux), [])
        self.assertEqual(R.platform_of(first), R.LINUX)
        se = {"name": "bg3se", "version": "33.0.0.0", "digest": "d1"}
        win = {**first, "platform": {**linux["platform"], "os": "windows", "extender": se}}
        self.assertEqual(
            R.pin_drift(linux, win), ["platform.os: linux → windows", "platform.extender.name: bg3le → bg3se"]
        )
        win2 = {
            **first,
            "platform": {**win["platform"], "extender": {**se, "digest": "d2"}, "host": "fedcba9876543210"},
        }
        self.assertEqual(R.pin_drift(win, win2), ["platform.extender.digest: d1 → d2"])
        self.assertEqual(R.pin_drift(win, json.loads(json.dumps(win))), [])  # the host may differ: not a pin
        self.assertEqual(R.pin_drift(win, {**win2, "platform": {**win2["platform"], "extender": se}}), [])
