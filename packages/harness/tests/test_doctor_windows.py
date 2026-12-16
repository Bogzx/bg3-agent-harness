# pyright: basic
"""bg3harness.doctor_windows (the doctor's Windows section) on Linux: a fake Windows game tree, profile and ffmpeg,
stubbed session/capture probes; and doctor() picking it instead of the Linux-only checks on win32 only."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bg3harness import doctor, steam_paths
from bg3harness import doctor_windows as D  # noqa: N812
from bg3harness.game import winlaunch as W  # noqa: N812
from bg3harness.preflight import FAIL, PASS, WARN
from test_doctor import DoctorFixture

PIN = "25605617"
REPO = Path(__file__).resolve().parents[3]


class Win(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        (self.repo / "tools/dev").mkdir(parents=True)
        (self.repo / "tools/dev/first_launch.sh").write_text(f"WANT_BUILD={PIN}\n")
        lib = self.tmp / "Steam" / "steamapps"
        self.game = lib / "common" / "Baldurs Gate 3"
        self.bin = self.game / "bin"
        self.bin.mkdir(parents=True)
        for f in ("bg3.exe", "bg3_dx11.exe", "DWrite.dll"):
            (self.bin / f).write_bytes(b"MZ")
        (self.bin / "ScriptExtenderUpdaterConfig.json").write_text(
            json.dumps({"TargetResourceDigest": "10ef", "DisableUpdates": True})
        )
        (self.bin / "ScriptExtenderSettings.json").write_text(
            json.dumps({"EnableLuaDebugger": True, "SendCrashReports": False})
        )
        self.acf = lib / "appmanifest_1086940.acf"
        self.acf.write_text(f'"AppState"\n{{\n\t"buildid"\t\t"{PIN}"\n}}\n')
        self.profile = self.tmp / "profile"
        (self.profile / "Mods").mkdir(parents=True)
        (self.repo / "mod/Mods/BG3AI").mkdir(parents=True)
        (self.repo / "mod/Mods/BG3AI/meta.lsx").write_bytes(b"<save/>\n")
        (self.profile / "Mods" / "BG3AI.pak").write_bytes(b"LSPK")
        (self.profile / "Mods" / "BG3AI.pak.json").write_text(
            json.dumps({"mod_sha1": W.mod_digest(self.repo / "mod"), "pak_sha256": hashlib.sha256(b"LSPK").hexdigest()})
        )
        (self.profile / "PlayerProfiles/Public").mkdir(parents=True)
        (self.profile / "PlayerProfiles/Public/modsettings.lsx").write_text(f'<attribute value="{W.MOD_UUID}"/>')
        self.env = {"BG3_DIR": str(self.game), "BG3AI_PROFILE_DIR": str(self.profile)}
        self.probe = D.WinProbe(session_id=lambda: 1, game_running=lambda: True,
                                grab=lambda: ("dxgi", 2560, 1440, 21.0, 0.01), dxcam_ok=lambda: True)  # fmt: skip

    def ctx(self) -> doctor.Ctx:
        def run(cmd: list[str]) -> tuple[int, str]:
            # the Windows section runs no programs; ffmpeg is doctor.check_ffmpeg's (test_doctor)
            raise AssertionError(f"the Windows section ran {cmd}")

        return doctor.Ctx(repo=self.repo, steam=steam_paths, bg3le=None, env=dict(self.env), run=run,
                          which=lambda n: f"C:/ffmpeg/{n}.exe")  # fmt: skip

    def checks(self, **kw) -> dict[str, list[doctor.Check]]:
        out: dict[str, list[doctor.Check]] = {}
        for c in D.windows_checks(kw.pop("ctx", None) or self.ctx(), kw.pop("probe", None) or self.probe):
            out.setdefault(c.name, []).append(c)
        return out

    def status(self, name: str, **kw) -> list[str]:
        return [c.status for c in self.checks(**kw)[name]]

    def test_a_ready_windows_box(self) -> None:
        got = self.checks()
        self.assertEqual({n: [c.status for c in cs] for n, cs in got.items()},
                         {n: [PASS] for n in ("win-game", "win-bg3se", "win-mod", "win-session", "win-capture",
                                              "win-checkout")},
                         got)  # fmt: skip
        self.assertIn("dxgi 2560x1440", got["win-capture"][0].detail)

    def test_linux_build_and_other_buildid(self) -> None:
        (self.bin / "bg3.exe").unlink()
        (self.bin / "bg3").write_bytes(b"\x7fELF")
        c = self.checks()["win-game"][0]
        self.assertEqual((c.status, "Linux build" in c.detail), (FAIL, True))
        (self.bin / "bg3.exe").write_bytes(b"MZ")
        self.acf.write_text('"AppState"\n{\n\t"buildid"\t\t"26000000"\n}\n')
        self.assertEqual(self.status("win-game"), [WARN])

    def test_a_copy_with_the_pinned_builds_windows_files_passes(self) -> None:
        # review-187: the row read only Steam's manifest, so it warned on a download_depot copy whose files are the
        # pinned build's (what the launcher's build check and the run pins accept by the "<build>/windows" entry)
        from bg3harness import game_fingerprint

        self.acf.write_text('"AppState"\n{\n\t"buildid"\t\t"26000000"\n}\n')
        fp = game_fingerprint.make(self.game, ["bin/bg3.exe"])
        (self.repo / "tools/dev/game_fingerprints.json").write_text(json.dumps({f"{PIN}/windows": fp}))
        c = self.checks()["win-game"][0]
        self.assertEqual((c.status, "fingerprint" in c.detail), (PASS, True), c.detail)
        (self.bin / "bg3.exe").write_bytes(b"MZ2")  # another build's exe: back to the manifest's answer
        self.assertEqual(self.status("win-game"), [WARN])

    def test_bg3se_problems_each_listed(self) -> None:
        (self.bin / "DWrite.dll").unlink()
        (self.bin / "ScriptExtenderSettings.json").write_text(json.dumps({"EnableLuaDebugger": False}))
        got = self.checks()["win-bg3se"]
        self.assertEqual(sorted(c.status for c in got), [FAIL, FAIL, WARN])
        self.assertTrue(all(c.fix for c in got))

    def test_a_lone_disable_updates_warn_names_only_that_fix(self) -> None:
        # QA Q1-07 (2026-12-04): only DisableUpdates was missing, and the fix repeated the whole bg3se setup
        (self.bin / "ScriptExtenderUpdaterConfig.json").write_text(json.dumps({"TargetResourceDigest": "10ef"}))
        (got,) = self.checks()["win-bg3se"]
        self.assertEqual(got.status, WARN)
        self.assertIn('"DisableUpdates": true', got.fix)
        self.assertNotIn("DWrite.dll", got.fix)
        self.assertNotIn("EnableLuaDebugger", got.fix)

    def test_a_crlf_checkout_warns(self) -> None:
        # QA Q1-09 (2026-12-04): a pre-.gitattributes clone kept mod/Mods/BG3AI/meta.lsx CRLF after a checkout
        (self.repo / "mod/Mods/BG3AI/meta.lsx").write_bytes(b"<save>\r\n</save>\r\n")
        (got,) = self.checks()["win-checkout"]
        self.assertEqual(got.status, WARN)
        self.assertIn("mod/Mods/BG3AI/meta.lsx", got.detail)
        self.assertIn("clone", got.fix)

    def test_mod_missing(self) -> None:
        (self.profile / "Mods" / "BG3AI.pak").unlink()
        self.assertEqual(self.status("win-mod"), [FAIL])

    def test_mod_pak_from_another_tree(self) -> None:
        (self.repo / "mod/Mods/BG3AI/meta.lsx").write_bytes(b"<save version='2'/>\n")
        (c,) = self.checks()["win-mod"]
        self.assertEqual((c.status, "another mod tree" in c.detail, "install_mod.py" in c.fix), (FAIL, True, True))
        # Windows walk 1216 #4: WINDOWS.md says no git setting is needed (.gitattributes); the fix named core.autocrlf
        self.assertNotIn("autocrlf", c.fix)

    def test_ssh_session_warns(self) -> None:
        self.env["SSH_CONNECTION"] = "192.0.2.2 5000 192.0.2.70 22"
        self.assertEqual(self.status("win-session"), [WARN])
        self.env.pop("SSH_CONNECTION")
        probe = D.WinProbe(session_id=lambda: 0, game_running=lambda: False, grab=self.probe.grab,
                           dxcam_ok=lambda: False)  # fmt: skip
        self.assertEqual(self.status("win-session", probe=probe), [WARN])

    def test_capture_states(self) -> None:
        nodx = D.WinProbe(session_id=lambda: 1, game_running=lambda: True, grab=self.probe.grab,
                          dxcam_ok=lambda: False)  # fmt: skip
        c = self.checks(probe=nodx)["win-capture"][0]
        self.assertEqual((c.status, "dxcam" in c.detail), (FAIL, True))  # no GDI fallback
        idle = D.WinProbe(session_id=lambda: 1, game_running=lambda: False, grab=self.probe.grab,
                          dxcam_ok=lambda: True)  # fmt: skip
        self.assertEqual(self.status("win-capture", probe=idle), [WARN])
        black = D.WinProbe(session_id=lambda: 1, game_running=lambda: True,
                           grab=lambda: ("dxgi", 2560, 1440, 30.0, 1.0), dxcam_ok=lambda: True)  # fmt: skip
        self.assertEqual(self.status("win-capture", probe=black), [FAIL])

        def boom() -> tuple[str, int, int, float, float]:
            raise RuntimeError("no game window")

        broken = D.WinProbe(session_id=lambda: 1, game_running=lambda: True, grab=boom, dxcam_ok=lambda: True,
                            monitors=lambda: 1)  # fmt: skip
        c = self.checks(probe=broken)["win-capture"][0]
        self.assertEqual((c.status, "no game window" in c.detail), (FAIL, True))
        self.assertNotIn("monitor", c.detail + c.fix)

    def test_capture_names_a_missing_monitor_and_the_window_capture(self) -> None:
        """tudorpc 2026-12-16 (win-report.md): no monitor present, DXGI duplication got no frames, and the row said
        "window visible, not minimized"; window capture (wgc) works there."""

        def none() -> tuple[str, int, int, float, float]:
            raise TimeoutError("no new frame from the dxgi capture in 5 s")

        dark = D.WinProbe(session_id=lambda: 1, game_running=lambda: True, grab=none, dxcam_ok=lambda: True,
                          monitors=lambda: 0)  # fmt: skip
        c = self.checks(probe=dark)["win-capture"][0]
        self.assertEqual(c.status, FAIL)
        self.assertIn("no monitor attached: DXGI duplication gets no frames", c.detail)
        self.assertIn("turn the display on or plug in a dummy display", c.fix)
        wgc = D.WinProbe(session_id=lambda: 1, game_running=lambda: True, grab=lambda: ("wgc", 3840, 2160, 850.0, 0.1),
                         dxcam_ok=lambda: True, monitors=lambda: 0)  # fmt: skip
        c = self.checks(probe=wgc)["win-capture"][0]
        self.assertEqual((c.status, c.detail), (PASS, "wgc 3840x2160 in 850 ms, 10% black (window capture: no monitor "
                                                      "attached, DXGI duplication gets no frames)"))  # fmt: skip
        asked: list[int] = []
        dxgi = D.WinProbe(session_id=lambda: 1, game_running=lambda: True, grab=self.probe.grab, dxcam_ok=lambda: True,
                          monitors=lambda: asked.append(1) or 1)  # fmt: skip
        self.assertEqual(self.checks(probe=dxgi)["win-capture"][0].detail, "dxgi 2560x1440 in 21 ms, 1% black")
        self.assertEqual(asked, [])  # a DXGI grab that worked asks nothing more

    def test_the_capture_time_is_the_grab_not_the_game_lookup(self) -> None:
        # win, tudorpc 2026-12-16 (Task 6): "wgc 3840x2160 in 1759 ms" was mostly tasklist finding the game
        # (~1.36 s); the window is found before the clock starts now.
        from bg3ai import screen_win as S  # noqa: N812
        from PIL import Image

        now = [0.0]

        class Find:
            found = False

            def game_window(self) -> S.GameWindow:
                if not self.found:
                    self.found, now[0] = True, now[0] + 1.4  # tasklist, once (Win32Windows keeps the process)
                return S.GameWindow(9, (0, 0, 64, 36), (0, 0, 64, 36), True, False)

        class OneFrame:
            name = "wgc"

            def grab(self, win: S.GameWindow) -> Image.Image | None:
                now[0] += 0.2
                return Image.new("RGB", (64, 36), (90, 90, 90))

        with mock.patch.object(S, "default_capture", lambda: S.WinCapture(Find(), OneFrame())), \
             mock.patch.object(D.time, "monotonic", lambda: now[0]):  # fmt: skip
            backend, _w, _h, ms, _black = D._grab()
        self.assertEqual((backend, round(ms)), ("wgc", 200))

    def test_ffmpeg_is_left_to_the_doctors_own_check(self) -> None:
        # doctor.check_ffmpeg already probes the recording's encoder (NVENC, AMF or libx264) and ddagrab on Windows;
        # a second encoder check here warned about h264_amf on NVIDIA machines that never use it (ctx's run raises)
        got = self.checks()
        names = ["win-bg3se", "win-capture", "win-checkout", "win-game", "win-mod", "win-session"]
        self.assertEqual(sorted(got), names)
        self.assertTrue(all(c.status == PASS for cs in got.values() for c in cs), got)

    def test_fix_texts_point_at_shipped_docs(self) -> None:
        (self.bin / "DWrite.dll").unlink()
        (self.profile / "Mods" / "BG3AI.pak").unlink()
        got = self.checks()
        fixes = [c.fix for n in ("win-bg3se", "win-mod") for c in got[n]]
        self.assertTrue(fixes and all(fixes), got)
        for fix in fixes:
            for doc in re.findall(r"[\w./-]+\.md\b", fix):
                self.assertTrue((REPO / doc).is_file(), f"{doc} (in {fix!r}) is not in the repo")

    def test_a_crashing_check_is_a_fail(self) -> None:
        with mock.patch.object(D, "check_mod", side_effect=RuntimeError("boom")):
            c = self.checks()["win-mod"][0]
        self.assertEqual((c.status, "boom" in c.detail), (FAIL, True))


class DoctorPicksBySystem(DoctorFixture):
    def test_linux_runs_the_linux_checks_only(self):
        names = {c.name for c in doctor.doctor(self.dctx())}
        self.assertTrue({"screenshot", "shim", "display"} <= names)
        self.assertFalse(any(n.startswith("win-") for n in names))

    def test_windows_runs_the_windows_section_instead(self):
        fake = [doctor.Check("win-game", PASS, "x")]
        ctx = self.dctx()
        ctx.platform = "win32"
        with mock.patch.object(D, "windows_checks", return_value=fake) as wc:
            names = [c.name for c in doctor.doctor(ctx)]
        wc.assert_called_once()
        self.assertIn("win-game", names)
        self.assertFalse({"screenshot", "shim", "display"} & set(names))
        self.assertIn("ffmpeg", names)


if __name__ == "__main__":
    unittest.main()
