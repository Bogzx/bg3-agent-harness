# pyright: basic
"""bg3harness.doctor on test_preflight's fixture machine (Steam libraries, manifests and a repo in a temp dir) plus fake
layers, shim, X socket, Xwayland and stubbed commands (ffmpeg, uv, node): nothing real is read or run."""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import signal
import sys
import unittest
from contextlib import redirect_stdout, suppress
from pathlib import Path
from typing import NamedTuple
from unittest import mock

from bg3harness import bg3le_prebuilt, clients, doctor, game_fingerprint, pi_client
from bg3harness.preflight import FAIL, PASS, PINNED_BUILD, WARN
from test_preflight import Fixture


class Usage(NamedTuple):
    total: int
    used: int
    free: int


ENCODERS = " V....D libx264              libx264 H.264\n V....D h264_nvenc           NVIDIA NVENC H.264 encoder\n"


class DoctorFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.have |= {"ffmpeg", "uv", "node"}
        self.cmds.update({"uv": (0, "uv 0.12.6"), "node": (0, "v24.20.0"), "pi": (0, "1.3.0")})
        self.encoders = (0, ENCODERS)
        self.encode: dict[str, tuple[int, str]] = {"h264_nvenc": (0, ""), "libx264": (0, "")}
        self.grabs = (0, " ... ddagrab           |->V       Grab Windows Desktop images (Desktop Duplication)\n")
        self.python = (0, "3.14.0")
        self.free_gb = 100.0
        self.layers = self.tmp / "layers"
        self.layers.mkdir()
        (self.layers / doctor.LAYER).write_text("{}")
        shim = self.repo / "build/bg3sdl/libbg3sdl.so"
        shim.parent.mkdir(parents=True)
        shim.write_bytes(b"\x7fELF")
        (self.repo / "tools/pi/node_modules/.bin").mkdir(parents=True)
        (self.repo / "tools/pi/node_modules/.bin/pi").write_text("")
        self.x11 = self.tmp / "x11"
        self.x11.mkdir()
        (self.x11 / "X1").write_text("")
        self.xauth = self.tmp / "xauth_ABC"
        self.xauth.write_text("")
        self.ps = f"1234 /usr/bin/Xwayland :1 -rootless -auth {self.xauth} -listenfd 55"
        self.build_bg3le()
        self.deploy_mod()
        self.login(offline_log=True)

    def dctx(self, **env: str) -> doctor.Ctx:
        base = self.ctx(**env)

        def run(cmd: list[str]) -> tuple[int, str]:
            name = Path(cmd[0]).name
            if name == "ffmpeg":
                if "-filters" in cmd or "-devices" in cmd:
                    return self.grabs
                return self.encoders if "-encoders" in cmd else self.encode[cmd[cmd.index("-c:v") + 1]]
            if name == "uv" and cmd[1:2] == ["python"]:
                return self.python
            return base.run(cmd)  # type: ignore[operator]

        return doctor.Ctx(
            home=base.home,
            env=base.env,
            repo=base.repo,
            steam=base.steam,
            bg3le=base.bg3le,
            run=run,
            which=base.which,
            meminfo=base.meminfo,
            platform=base.platform,
            disk_usage=lambda p: Usage(0, 0, int(self.free_gb * 1e9)),
            xwayland=lambda: self.ps,
            x11_dir=str(self.x11),
            layer_dirs=(self.layers,),
        )

    def checks(self, **env: str) -> dict[str, doctor.Check]:
        return {c.name: c for c in doctor.doctor(self.dctx(**env))}


# the Linux doctor's display check reads the uid (os.getuid); the Windows doctor: test_doctor_windows
LINUX_DISPLAY = unittest.skipIf(sys.platform == "win32", "the Linux doctor's display check (os.getuid)")


class TestDoctor(DoctorFixture):
    @LINUX_DISPLAY
    def test_a_ready_machine(self):
        checks = doctor.doctor(self.dctx())
        got = {c.name: c.status for c in checks}
        for name in ("install", "build", "bg3le", "screenshot", "shim", "display", "ffmpeg", "record", "disk",
                     "uv", "python", "node", "pi"):  # fmt: skip
            self.assertEqual(got.get(name), PASS, (name, [c for c in checks if c.name == name]))
        self.assertTrue(doctor.report(checks)["ready"])

    def test_every_warn_and_fail_says_what_to_do(self):
        self.have = {"nvidia-smi"}  # no claude, docker, ffmpeg, uv, node
        (self.layers / doctor.LAYER).unlink()
        (self.repo / "build/bg3sdl/libbg3sdl.so").unlink()
        self.install(build="1")
        self.ps = ""
        checks = doctor.doctor(self.dctx(DISPLAY=":7"))
        bad = [c for c in checks if c.status != PASS]
        self.assertGreater(len(bad), 8)
        self.assertEqual([c.name for c in bad if not c.fix], [])
        self.assertEqual([c.name for c in checks if c.status == PASS and c.fix], [])

    def test_windows_fix_lines_give_windows_advice(self):
        # QA Q1-06 (2026-12-04, Windows): docker's fix named the docker group and the bg3le build, updates' fix said
        # `touch ~/.config/...`, vram's fix named nvidia-smi on an AMD box
        ctx = self.dctx()
        ctx.platform = "win32"
        fixes = {n: doctor.PREFLIGHT_FIXES[n](ctx, "") for n in ("updates", "vram")}
        self.assertNotIn("touch", fixes["updates"])
        self.assertNotIn("~/", fixes["updates"])
        self.assertIn("makes the runner refuse", fixes["updates"])  # review nit 1: winlaunch checks no Steam state
        self.assertNotIn("nvidia-smi", fixes["vram"])
        # Windows walk 1216 #3: the install fix (also bench plan's missing: line) said "native Linux build"
        install = doctor.PREFLIGHT_FIXES["install"](ctx, "no Steam manifest at x")
        self.assertEqual(install, "install Baldur's Gate 3 through Steam and let Steam finish")
        # review should-fix: the container recipe is Linux only, so Windows has nothing to install (no WARN, no fix)
        (docker,) = [c for c in doctor.from_preflight(ctx) if c.name == "docker"]
        self.assertEqual((docker.status, docker.fix), (PASS, ""))
        self.assertIn("not used on Windows", docker.detail)
        ctx.platform = "linux"  # Linux keeps its advice
        self.assertIn("(native Linux build)", doctor.PREFLIGHT_FIXES["install"](ctx, "no Steam manifest at x"))
        self.assertIn("docker group", doctor.PREFLIGHT_FIXES["docker"](ctx, ""))
        self.assertIn("makes the launcher refuse", doctor.PREFLIGHT_FIXES["updates"](ctx, ""))

    def test_screenshot_layer(self):
        (self.layers / doctor.LAYER).unlink()
        c = self.checks()["screenshot"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("mesa-vulkan-drivers", c.fix)
        user = self.tmp / "data/vulkan/explicit_layer.d"
        user.mkdir(parents=True)
        (user / doctor.LAYER).write_text("{}")
        self.assertEqual(self.checks(XDG_DATA_HOME=str(self.tmp / "data"))["screenshot"].status, PASS)

    def test_shim(self):
        (self.repo / "build/bg3sdl/libbg3sdl.so").write_bytes(b"not an ELF")
        with mock.patch.object(bg3le_prebuilt, "config", return_value=("", "")):  # a checkout that names no package
            c = self.checks()["shim"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("native/bg3sdl/build.sh after tools/build_bg3le.sh", c.fix)
        self.assertNotIn("bg3le_prebuilt.py fetch", c.fix)
        c = self.checks(BG3AI_BG3LE_PREBUILT_URL="https://example.invalid/p.tar.gz")["shim"]
        self.assertIn("bg3le_prebuilt.py fetch (the prebuilt carries the shim)", c.fix)

    @LINUX_DISPLAY
    def test_display_from_the_desktop_xwayland(self):
        c = self.checks()["display"]
        self.assertEqual(c.status, PASS, c.detail)
        self.assertIn(f"XAUTHORITY={self.xauth}", c.detail)

    @LINUX_DISPLAY
    def test_no_display(self):
        self.ps = ""
        c = self.checks(DISPLAY=":1", XAUTHORITY=str(self.tmp / "gone"))["display"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("XAUTHORITY", c.detail)
        self.assertIn("pgrep -a Xwayland", c.fix)
        c = self.checks(DISPLAY=":9")["display"]
        self.assertIn("no X server socket", c.detail)

    def test_ffmpeg(self):
        self.have.discard("ffmpeg")
        self.assertEqual(self.checks()["ffmpeg"].status, FAIL)
        self.assertNotIn("record", self.checks())
        self.have.add("ffmpeg")
        self.encoders = (0, " V....D h264_nvenc   NVENC\n")
        self.assertEqual(self.checks()["ffmpeg"].status, FAIL)

    def setting(self) -> Path:
        return self.home / ".config/bg3ai/record-encoder"

    def test_the_recording_encoder_set_must_encode(self):
        self.encode["h264_nvenc"] = (1, "[h264_nvenc] Cannot load libcuda.so.1\nError while opening encoder")
        c = self.checks(**{doctor.RECORD_ENCODER_ENV: "h264_nvenc"})["record"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("Error while opening encoder", c.detail)
        self.assertIn(doctor.RECORD_ENCODER_ENV, c.fix)
        self.assertEqual(self.checks(**{doctor.RECORD_ENCODER_ENV: "libx264"})["record"].status, PASS)
        self.assertFalse(self.setting().exists())  # the variable set: nothing written
        self.setting().parent.mkdir(parents=True)
        self.setting().write_text("h264_nvenc\n")
        c = self.checks()["record"]
        self.assertEqual(c.status, FAIL)
        self.assertIn(str(self.setting()), c.detail)
        self.assertIn(f"delete {self.setting()}", c.fix)
        self.encoders = (0, " V....D libx264   x264\n")  # no NVENC in this ffmpeg build
        self.assertIn("lists no h264_nvenc", self.checks()["record"].detail)

    def test_with_no_encoder_set_the_doctor_writes_the_one_that_encodes_once(self):
        self.encode["h264_nvenc"] = (1, "[h264_nvenc] Cannot load libcuda.so.1\nError while opening encoder")  # AMD
        c = self.checks()["record"]
        self.assertEqual(c.status, PASS)
        self.assertIn(f"wrote it to {self.setting()}", c.detail)
        self.assertEqual(self.setting().read_text(), "libx264\n")
        self.encode["h264_nvenc"] = (0, "")  # once written, the setting stays whatever encodes later
        self.assertEqual(self.checks()["record"].status, PASS)
        self.assertEqual(self.setting().read_text(), "libx264\n")
        self.setting().unlink()
        self.checks()
        self.assertEqual(self.setting().read_text(), "h264_nvenc\n")  # an NVIDIA machine: the GPU's encoder

    def test_with_no_encoder_that_encodes_nothing_is_written(self):
        self.encode.update({"h264_nvenc": (1, "no libcuda"), "libx264": (1, "broken x264")})
        c = self.checks()["record"]
        self.assertEqual(c.status, FAIL)
        tried = "h264_nvenc: no libcuda; h264_amf: ffmpeg lists no h264_amf encoder; libx264: broken x264"
        self.assertIn(tried, c.detail)
        self.assertFalse(self.setting().exists())

    def test_an_amd_machine_records_with_amf(self):
        self.encoders = (0, ENCODERS + " V....D h264_amf             AMD AMF H.264 Encoder\n")
        self.encode.update({"h264_nvenc": (1, "[h264_nvenc] Cannot load nvEncodeAPI64.dll"), "h264_amf": (0, "")})
        checks = self.checks()
        self.assertEqual(checks["record"].status, PASS)
        self.assertEqual(self.setting().read_text(), "h264_amf\n")
        self.assertIn("h264 encoders: h264_amf, h264_nvenc, libx264", checks["ffmpeg"].detail)

    def test_windows_checks_the_screen_grab(self):
        self.assertNotIn("grab", self.checks())  # Linux records with x11grab
        with mock.patch.object(doctor.hostos, "WINDOWS", True):
            # tudorpc 2026-12-16 (win-report.md Task 7): a ddagrab-only ffmpeg recorded the whole screen; Windows
            # records and screenshots the game window only, through gfxcapture, so without it the row fails
            c = self.checks()["grab"]
            self.assertEqual(c.status, FAIL)
            self.assertIn("ffmpeg lists no gfxcapture", c.detail)
            self.assertIn("ffmpeg 8.1+", c.fix)
            self.grabs = (0, self.grabs[1] + " ... gfxcapture        |->V       Windows.Graphics.Capture\n")
            c = self.checks()["grab"]
            self.assertEqual(c.status, PASS)
            self.assertIn("gfxcapture (window capture: the bench recording and the screenshots take the game window "
                          "only)", c.detail)  # fmt: skip
            self.grabs = (0, " ... gdigrab\n")
            self.assertEqual(self.checks()["grab"].status, FAIL)
            self.assertEqual(self.checks(BG3AI_RECORD_GRAB="gdigrab")["grab"].status, FAIL)  # no GDI grab switch

    def test_the_encoder_variable_is_the_bench_hosts(self):
        from bg3harness.runner import run_host

        self.assertEqual(doctor.RECORD_ENCODER_ENV, run_host.RECORD_ENCODER_ENV)

    def test_disk(self):
        for free, want in ((100, PASS), (10, WARN), (2, FAIL)):
            self.free_gb = free
            self.assertEqual(self.checks()["disk"].status, want, free)

    def test_uv_and_python(self):
        self.python = (2, "error: No interpreter found for Python >=3.14")
        c = self.checks()["python"]
        self.assertEqual(c.status, WARN)
        self.assertIn("uv python install 3.14", c.fix)
        self.have.discard("uv")
        got = self.checks()
        self.assertEqual(got["uv"].status, FAIL)
        self.assertNotIn("python", got)

    def test_python_says_the_version_the_repo_runs(self):
        # walk 2: "Python >= 3.14" passed while a fresh uv ran the repo on 3.15; the line names the version uv picks
        # for the repo (its .python-version) and warns when that isn't the one CI tests
        (self.repo / ".python-version").write_text("3.14\n")
        ctx = self.dctx()
        asked = []

        def run(cmd):
            asked.append(cmd)
            return ctx.run(cmd)

        for out, want in (((0, "3.14.11"), PASS), ((0, "3.15.3"), WARN)):
            self.python = out
            c = {c.name: c for c in doctor.check_python(dataclasses.replace(ctx, run=run))}["python"]
            self.assertEqual(c.status, want, c)
            self.assertIn(out[1], c.detail)
        self.assertIn("3.14", c.fix)
        find = [a for a in asked if a[1:3] == ["python", "find"]][-1]
        self.assertEqual(find[3:], ["--project", str(self.repo), "--show-version"])

    def test_node_and_pi(self):
        for old in ("v18.19.0", "v22.12.0"):  # pi needs 22.19
            self.cmds["node"] = (0, old)
            got = self.checks()
            self.assertEqual(got["node"].status, WARN, old)
            # Windows walk 1216 #2: WINDOWS.md promises a pi row saying why pi doesn't start; an old node printed none
            self.assertEqual(got["pi"].status, WARN, old)
            self.assertIn(f"pi needs Node.js >= {doctor.NODE} (node {old})", got["pi"].detail)
            self.assertIn("needed for pi profiles such as community-v013", got["pi"].detail)
        self.cmds["node"] = (0, "v22.19.0")
        self.assertEqual(self.checks()["node"].status, PASS)
        self.cmds["node"] = (0, "v24.20.0")
        self.cmds["pi"] = (0, "1.3.0")
        c = self.checks()["pi"]
        self.assertEqual(c.status, PASS)
        self.assertIn("pi 1.3.0 starts", c.detail)
        # QA Q7-17: the file is there but doesn't start (Windows: npm's sh shim, WinError 193): not a PASS
        self.cmds["pi"] = (127, "[WinError 193] %1 is not a valid Win32 application")
        with mock.patch.object(doctor.hostos, "WINDOWS", False):  # the fix hint is the host's (Windows: below)
            c = self.checks()["pi"]
        self.assertEqual((c.status, c.fix), (WARN, "cd tools/pi && npm ci --ignore-scripts"))
        self.assertIn("WinError 193", c.detail)
        self.assertIn("needed for pi profiles such as community-v013", c.detail)
        # QA Q8-02: in Windows PowerShell 5.1 && is a parse error and npm (npm.ps1) is refused by the default policy
        with (
            mock.patch.object(doctor.hostos, "WINDOWS", True),
            mock.patch.object(doctor.hostos, "resolve_command", lambda argv, env, which=None: argv),
        ):
            c = self.checks()["pi"]
        self.assertEqual((c.status, c.fix), (WARN, "cd tools/pi, then npm.cmd ci --ignore-scripts"))
        (self.repo / "tools/pi/node_modules/.bin/pi").unlink()
        del self.cmds["pi"]
        self.assertEqual(self.checks()["pi"].status, WARN)
        self.have.discard("node")
        got = self.checks()
        self.assertEqual(got["node"].status, WARN)
        self.assertEqual(got["pi"].status, WARN)
        self.assertIn(f"pi needs Node.js >= {doctor.NODE} (no node on PATH)", got["pi"].detail)

    def test_pi_starts_on_windows_as_the_runner_starts_it(self):
        """QA Q7-17: the doctor runs `--version` through pi_client.pi_program, as a run starts pi: on Windows node
        (found on PATH) with the package's bin script, not .bin/pi."""
        pkg = self.repo / "tools/pi/node_modules" / pi_client.PI_PACKAGE
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"bin": {"pi": "dist/bundle/cli.js"}}), encoding="utf-8")
        ran = []
        ctx = self.dctx()
        node_version = ctx.run

        def run(cmd):
            ran.append(cmd)
            return (0, "1.3.0") if cmd[1:2] == [str(pkg / "dist" / "bundle" / "cli.js")] else node_version(cmd)

        ctx.run = run
        with mock.patch.object(pi_client.hostos, "WINDOWS", True):
            checks = {c.name: c for c in doctor.check_node(ctx)}
        self.assertEqual(checks["pi"].status, PASS)
        self.assertEqual(ran[-1], [ctx.which("node"), str(pkg / "dist" / "bundle" / "cli.js"), "--version"])

    def test_wrong_game_build_points_at_the_depot_procedure(self):
        self.install(build="99999999")
        c = self.checks()["build"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("download_depot", c.fix)
        self.assertIn("docs/GAME-UPDATES.md", c.fix)

    def depot_table(self):
        """The fixture repo's GAME-UPDATES.md depot table, naming the pinned build's release."""
        (self.repo / "docs").mkdir(exist_ok=True)
        (self.repo / "docs/GAME-UPDATES.md").write_text(
            f"| buildid | game version | depot |\n|---|---|---|\n| {PINNED_BUILD} | 4.1.1.1 (Patch 8 Hotfix 11) | 1 |\n"
        )

    def test_a_newer_build_fix_says_what_the_downgrade_gives_and_what_it_does_not(self):
        """walk 3 M2: the fix sent a reader to a 155 GB download_depot without saying a Linux run still can't count
        after it, and didn't name the release it gets."""
        self.depot_table()
        self.install(build="99999999")
        fix = self.checks()["build"].fix
        self.assertIn(f"get the pinned build {PINNED_BUILD} (Patch 8 Hotfix 11) with download_depot", fix)
        self.assertIn("~155 GB", fix)
        self.assertIn("a counted Linux run also needs the release's bg3le", fix)
        self.assertIn("docs/SETUP.md#which-bg3le-a-counted-run-needs", fix)
        self.assertIn("Steam neither updates nor verifies the copy", fix)

    def test_an_older_build_fix_updates_through_steam_first(self):
        self.depot_table()
        self.install(build="1")
        fix = self.checks()["build"].fix
        self.assertTrue(fix.startswith(f"update the game through Steam to {PINNED_BUILD} (Patch 8 Hotfix 11)"), fix)
        self.assertIn("download_depot", fix)  # Steam may already ship a newer one

    def test_no_installed_game_fix_says_install_it_first(self):
        """walk 3 M2: with `install` FAILing, the build fix sent the reader to download_depot."""
        (self.lib / "steamapps/appmanifest_1086940.acf").unlink()  # the fixture's install, without its manifest
        c = self.checks()["build"]
        self.assertEqual((c.status, self.checks()["install"].status), (FAIL, FAIL))
        self.assertTrue(c.fix.startswith("install the game first (the install row's fix)"), c.fix)
        self.assertNotIn("download_depot", c.fix)

    def test_another_builds_files_under_the_pins_manifest_get_steams_verify(self):
        """review-hotfix11-prep 4th M4: the fix for Hotfix 10's files under a manifest that names the pin."""
        game = self.install(build=PINNED_BUILD)
        (self.repo / "tools/dev").mkdir(parents=True, exist_ok=True)
        (self.repo / "tools/dev/first_launch.sh").write_text(f"WANT_BUILD={PINNED_BUILD}\n")
        fp = game_fingerprint.make(game, ["bin/bg3"])
        (self.repo / "tools/dev/game_fingerprints.json").write_text(json.dumps({PINNED_BUILD: fp}))
        (game / "bin/bg3").write_bytes(b"\x7fELF\x02\x01\x02")
        c = self.checks()["build"]
        self.assertEqual(c.status, FAIL)
        self.assertTrue(c.fix.startswith("let Steam verify the game's files"), c.fix)

    def test_bg3le_fix_offers_the_prebuilt_when_configured(self):
        self.build_bg3le(current=False)
        with mock.patch.object(bg3le_prebuilt, "config", return_value=("", "")):
            self.assertNotIn("bg3le_prebuilt.py fetch", self.checks()["bg3le"].fix)
        c = self.checks(BG3AI_BG3LE_PREBUILT_URL="https://example.invalid/p.tar.gz")["bg3le"]
        self.assertEqual(c.status, FAIL)
        self.assertIn("bg3le_prebuilt.py fetch", c.fix)

    def test_bg3le_fix_says_what_a_counted_run_needs(self):
        """walk 3 minor 6: "build it (Docker, ~10 GB RAM, 10-20 min)", against SETUP's measured numbers, and no word
        that only the release's exact bg3le counts."""
        self.build_bg3le(current=False)
        for package in (("", ""), ("https://example.invalid/p.tar.gz", "a" * 64)):
            with mock.patch.object(bg3le_prebuilt, "config", return_value=package):
                fix = self.checks()["bg3le"].fix
            self.assertIn("a counted Linux run needs the exact bg3le its release file pins", fix)
            # review-hotfix11-prep 5th (S2 nit): the harness can't see the bench pin, so the advice holds either way
            self.assertIn("a release that pins none yet is not published, and the site takes no run of it", fix)
            self.assertIn("from bench-v0.13 on, a build at the release's tag gives it", fix)
            self.assertNotIn("which a build at the release's tag gives", fix)
            self.assertIn("any other build plays local runs only", fix)
            self.assertIn("docs/SETUP.md#which-bg3le-a-counted-run-needs", fix)
            self.assertIn("BG3LE_JOBS=2 on a 16 GB machine", fix)
            self.assertNotIn("10-20 min", fix)
            self.assertNotIn("10 GB RAM", fix)

    def test_a_verified_prebuilt_says_so(self):
        dist = self.repo / "build/bg3le/dist"
        lib = (dist / "libbg3le.so").read_bytes()
        info = (dist / "BUILDINFO").read_text()
        (dist / "BUILDINFO").write_text(info + f"sha256: {hashlib.sha256(lib).hexdigest()}\n")
        (dist / "bg3lua").write_text("")
        path, sha = bg3le_prebuilt.pack(dist, self.repo / "patches/bg3le", self.tmp / "pkg")
        for name in ("libbg3le.so", "bg3lua", "BUILDINFO"):
            (dist / name).unlink()
        bg3le_prebuilt.fetch(path.as_uri(), sha, dist, self.repo / "patches/bg3le")
        c = self.checks()["bg3le"]
        self.assertEqual(c.status, PASS, c.detail)
        self.assertIn("a prebuilt, verified", c.detail)

    def test_a_crashing_check_is_a_fail_not_an_abort(self):
        with mock.patch.object(doctor, "check_display", side_effect=RuntimeError("boom")):
            checks = doctor.doctor(self.dctx())
        crashed = [c for c in checks if c.name == "display"]
        self.assertEqual(crashed[0].status, FAIL)
        self.assertIn("boom", crashed[0].detail)
        self.assertIn("pi", [c.name for c in checks])  # later checks still ran

    @LINUX_DISPLAY
    def test_main_json_and_exit(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = doctor.main(["--json"], self.dctx())
        rep = json.loads(out.getvalue())
        self.assertEqual((rc, rep["ready"], rep["fails"]), (0, True, 0))
        self.assertEqual(set(rep["checks"][0]), {"name", "status", "detail", "fix"})
        (self.repo / "build/bg3sdl/libbg3sdl.so").unlink()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = doctor.main([], self.dctx())
        self.assertEqual(rc, 1)
        self.assertRegex(out.getvalue(), r"fix: .*native/bg3sdl/build\.sh")
        self.assertIn("NOT READY: 1 FAIL", out.getvalue())

    def test_main_reads_the_machines_guards_file(self):
        guards = self.tmp / "guards"
        guards.write_text("BG3AI_GAME_MEMORY_MAX=10G\nBG3AI_RAMWATCH_KILL=1\n")
        ctx = self.dctx()
        with mock.patch.dict(os.environ, {"BG3AI_GUARDS_FILE": str(guards)}), redirect_stdout(io.StringIO()):
            doctor.main([], ctx)
        self.assertEqual((ctx.env["BG3AI_GAME_MEMORY_MAX"], ctx.env["BG3AI_RAMWATCH_KILL"]), ("10G", "1"))

    def test_default_ctx_is_this_checkout(self):
        ctx = doctor.default_ctx()
        self.assertTrue((ctx.repo / "runner" / "launch_game.sh").is_file())
        self.assertEqual(ctx.env.get("HOME"), os.environ.get("HOME"))


# --claude-probe: a fake `claude` (a script) prints one stream case and records its argv and cwd; no API call.
FAKE_CLAUDE = """#!{python}
import json, os, subprocess, sys, time
case = {case!r}
with open({log!r}, "w") as f:
    memory = os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")
    json.dump({{"argv": sys.argv[1:], "cwd": os.getcwd(), "memory": memory}}, f)
sys.stderr.write("stderr of " + case + "\\n")
mcp = "failed" if case == "mcp" else "connected"
lines = [{{"type": "system", "subtype": "init", "session_id": "s", "model": "claude-haiku",
          "tools": ["ToolSearch", "mcp__bg3__session_clock"], "mcp_servers": [{{"name": "bg3", "status": mcp}}]}}]
call = {{"type": "assistant", "message": {{"id": "m1", "content": [
    {{"type": "tool_use", "id": "t1", "name": "mcp__bg3__session_clock", "input": {{}}}}]}}}}
denied = "Claude requested permissions to use mcp__bg3__session_clock, but you haven't granted it yet."
ok = {{"type": "result", "subtype": "success", "is_error": False, "result": "No session deadline set.",
      "total_cost_usd": 0.0012, "num_turns": 2, "permission_denials": []}}
failed = {{**ok, "is_error": True, "total_cost_usd": 0}}
tool_error = [
    {{"type": "assistant", "message": {{"id": "m0", "content": [
        {{"type": "tool_use", "id": "t0", "name": "ToolSearch", "input": {{}}}}]}}}},
    {{"type": "user", "message": {{"content": [
        {{"type": "tool_result", "tool_use_id": "t0", "is_error": True, "content": "search: boom"}}]}}}}]
if case == "login":
    sys.stderr.write("auth: no credentials\\n")
    lines.append({{"type": "result", "subtype": "success", "is_error": True,
                  "result": "Not logged in · Please run /login", "total_cost_usd": 0, "permission_denials": []}})
elif case == "usage":
    lines.append({{**failed, "result": "Claude AI usage limit reached|1762365600"}})
elif case == "apikey":
    lines.append({{**failed, "result": "Invalid API key · Fix external API key"}})
elif case == "noinit-api":
    lines = [{{**failed, "result": "API Error: 529 overloaded"}}]
elif case == "crash":
    sys.stderr.write("Error: unknown option '--frobnicate'\\n")
    print("not json")
    sys.exit(1)
elif case == "stderr-login":
    sys.stderr.write("Not logged in · Please run /login\\n")
    sys.exit(1)
elif case in ("timeout", "escape"):  # a child holds stdout: in claude's process group, or out of it
    child = subprocess.Popen(["sleep", "30"], start_new_session=case == "escape")
    with open({log!r} + ".child", "w") as f:
        f.write(str(child.pid))
    sys.stderr.write("waiting for the MCP server\\n")
    sys.stderr.flush()
    time.sleep(30)
elif case == "toolsearch-only":
    lines += tool_error + [{{**ok, "result": "I can't."}}]
elif case == "silent":
    lines += [{{"type": "assistant", "message": {{"id": "m1", "content": [{{"type": "text", "text": "Sure."}}]}}}},
              ok]
else:
    if case == "toolsearch-ok":
        lines += tool_error
    lines.append(call)
    if case == "denied":
        lines.append({{"type": "user", "message": {{"content": [
            {{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": denied}}]}}}})
        lines.append({{**ok, "permission_denials": [{{"tool_name": "mcp__bg3__session_clock", "tool_use_id": "t1",
                                                     "tool_input": {{}}}}]}})
    elif case == "error":
        lines.append({{"type": "user", "message": {{"content": [
            {{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "bridge: boom"}}]}}}})
        lines.append(ok)
    else:
        text = [{{"type": "text", "text": "No session deadline set."}}]
        lines.append({{"type": "user", "message": {{"content": [
            {{"type": "tool_result", "tool_use_id": "t1", "content": text}}]}}}})
        if case == "end-failed":
            lines.append({{**failed, "subtype": "error_during_execution", "result": "API Error: 500 late"}})
        elif case == "other-denied":
            lines.append({{**ok, "permission_denials": [{{"tool_name": "ToolSearch", "tool_use_id": "t0"}}]}})
        elif case != "no-end":
            lines.append(ok)
for ev in lines:
    print(json.dumps(ev), flush=True)
sys.exit(3 if case == "bad-rc" else 0)
"""


@unittest.skipIf(sys.platform == "win32", "the fake claude is a /bin/sh script")
class TestClaudeProbe(DoctorFixture):
    def setUp(self):
        super().setUp()
        play = self.repo / "play"
        (play / ".claude").mkdir(parents=True)
        real = Path(__file__).resolve().parents[3] / "play"
        for name in (".mcp.json", ".claude/settings.json"):
            (play / name).write_text((real / name).read_text())
        self.fake = self.tmp / "bin" / "claude"
        self.fake.parent.mkdir()
        self.log = self.tmp / "claude-args.json"

    def probe(self, case: str, timeout: float = 20) -> doctor.Check:
        self.fake.write_text(FAKE_CLAUDE.format(python=sys.executable, case=case, log=str(self.log)))
        self.fake.chmod(0o755)
        ctx = self.dctx()
        ctx.which = lambda n: str(self.fake) if n == "claude" else None
        return doctor.check_claude_probe(ctx, timeout=timeout)

    def test_pass_runs_the_real_play_command_in_play(self):
        c = self.probe("ok")
        self.assertEqual(c.status, PASS, c)
        self.assertIn("session_clock: 'No session deadline set.' ($0.0012", c.detail)
        got = json.loads(self.log.read_text())
        self.assertEqual(Path(got["cwd"]).resolve(), (self.repo / "play").resolve())
        self.assertEqual(got["memory"], "1")  # ClaudeClient.env
        argv = got["argv"]
        want = clients.ClaudeClient(mcp_config=self.repo / "play/.mcp.json", binary=str(self.fake)).command(
            clients.Request(prompt=doctor.PROBE_PROMPT, model="haiku", session_dir=self.repo, session="x")
        )[1:]
        self.assertEqual(argv[: argv.index("--session-id")], want[: want.index("--session-id")])
        self.assertIn("mcp__bg3__*", json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"])

    def test_each_failing_stream_is_a_fail_with_claudes_stderr(self):
        login = "run `claude auth login` with the harness's CLAUDE_CONFIG_DIR"  # the run's refusal says the same
        cases = {
            "denied": ("Claude Code denied mcp__bg3__session_clock", "must allow mcp__bg3__*"),
            "other-denied": ("Claude Code denied ToolSearch", "must allow mcp__bg3__*"),
            "error": ("session_clock failed: bridge: boom", "see the error"),
            "mcp": ("the bg3 MCP server didn't connect (init: ['bg3:failed'])", "uv sync in bridge/"),
            "login": ("claude isn't logged in: Not logged in", login),
            "stderr-login": ("claude isn't logged in", login),
            "crash": ("claude exited 1 without its init event", "too old for the play command, update it"),
            "usage": ("claude ended in an error (success): Claude AI usage limit reached", "usage-limit failure"),
            "apikey": ("claude ended in an error (success): Invalid API key", "usage-limit failure"),
            "noinit-api": ("claude ended in an error (success): API Error: 529", "usage-limit failure"),
            "end-failed": ("(error_during_execution): API Error: 500 late", "usage-limit failure"),
            "bad-rc": ("claude exited 3: No session deadline set.", "see the error"),
            "no-end": ("claude exited 0", "see the error"),
            "silent": ("haiku never called mcp__bg3__session_clock (calls 0, results 0): No session", "rerun"),
            "toolsearch-only": ("(calls 0, results 0, a tool failed: search: boom): I can't.", "rerun"),
        }
        for case, (detail, fix) in cases.items():
            with self.subTest(case):
                c = self.probe(case)
                self.assertEqual(c.status, FAIL, c)
                self.assertIn(detail, c.detail)
                self.assertIn(fix, c.fix)
                self.assertIn(f"(claude's stderr: stderr of {case}", c.fix)
        crash = self.probe("crash")
        self.assertIn("unknown option '--frobnicate'", crash.fix)
        self.assertNotIn("auth login", crash.fix)  # a rejected flag isn't a login problem

    def test_another_tools_error_before_a_good_call_passes(self):
        c = self.probe("toolsearch-ok")
        self.assertEqual(c.status, PASS, c)

    def test_timeout_kills_the_process_group_and_fails(self):
        c = self.probe("timeout", timeout=1)
        self.assertEqual(c.status, FAIL, c)
        self.assertIn("didn't finish in 1 s", c.detail)
        self.assertIn("waiting for the MCP server", c.fix)
        self.assertNotIn("still holds", c.detail)  # the kill closed stdout: claude and its child are both gone

    def test_a_child_outside_the_group_doesnt_hold_doctor_past_the_timeout(self):
        with mock.patch.object(doctor, "PROBE_KILL_WAIT_S", 0.2):
            c = self.probe("escape", timeout=2)
        child = int(Path(f"{self.log}.child").read_text())

        def stop() -> None:
            with suppress(ProcessLookupError):
                os.kill(child, signal.SIGKILL)

        self.addCleanup(stop)
        self.assertEqual(c.status, FAIL, c)
        self.assertIn("didn't finish in 2 s, and a child outside its process group still holds", c.detail)
        self.assertIn("waiting for the MCP server", c.fix)  # what it wrote before the kill
        os.kill(child, 0)  # it outlives doctor's return: raises if doctor waited for it to exit

    def test_no_claude(self):
        ctx = self.dctx()
        ctx.which = lambda n: None
        c = doctor.check_claude_probe(ctx)
        self.assertEqual((c.status, c.detail), (FAIL, "no claude on PATH"))
        self.assertIn("log in", c.fix)

    def test_only_with_the_flag(self):
        self.fake.write_text(FAKE_CLAUDE.format(python=sys.executable, case="denied", log=str(self.log)))
        self.fake.chmod(0o755)
        ctx = self.dctx()
        ctx.which = lambda n: str(self.fake) if n == "claude" else f"/usr/bin/{n}" if n in self.have else None
        with redirect_stdout(io.StringIO()):
            self.assertEqual(doctor.main([], ctx), 0)
        self.assertFalse(self.log.exists())  # no claude run, no spend
        self.assertNotIn(doctor.PROBE, [c.name for c in doctor.doctor(ctx)])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(doctor.main(["--claude-probe"], ctx), 1)
        self.assertIn("FAIL  claude-probe", out.getvalue())
        self.assertIn("spends about $0.005", self.help())
        self.assertIn("--claude-probe runs the bridge: uv may create bridge/.venv and bridge/uv.lock", self.help())

    def help(self) -> str:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            doctor.main(["--help"])
        return " ".join(out.getvalue().split())
