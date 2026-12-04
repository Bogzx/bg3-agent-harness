"""bg3harness.platform_pin and run_pins' platform: the OS, extender, game executable and host id a run's pins carry."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from bg3harness import pins as P  # noqa: N812
from bg3harness import platform_pin as PP  # noqa: N812

BG3LE = {"source": "v0.3.6", "local_changes": False, "commit": "abc", "sha256": "f" * 64, "patches": 16}
DIGEST = "10EFD553682357315C002B1F6BDEBA7EC97DAD1D0BDDE8136AEFD5B60F66DF2D"


def _mid(osn: str) -> str | None:
    return {"linux": "0123456789abcdef0123456789abcdef", "windows": "4c4c4544-0000-1000-8000-b4c04f4e3332"}.get(osn)


class Describe(unittest.TestCase):
    def setUp(self) -> None:
        self.game = Path(tempfile.mkdtemp(prefix="bg3ai-pp-"))
        (self.game / "bin").mkdir()

    def test_linux_is_bg3le_with_its_pin_and_the_elf(self) -> None:
        (self.game / "bin" / "bg3").write_bytes(b"elf")
        got = PP.describe(self.game, BG3LE, "linux", env={}, machine_id=_mid)
        self.assertEqual(got["os"], "linux")
        self.assertEqual(got["extender"], {"name": "bg3le", "version": "v0.3.6", "digest": "f" * 64})
        self.assertEqual(got["game_exe"], {"path": "bin/bg3", "sha256": hashlib.sha256(b"elf").hexdigest()})
        self.assertEqual(len(got["host"]), 16)

    def test_windows_is_bg3se_from_the_updater_config(self) -> None:
        (self.game / "bin" / "bg3.exe").write_bytes(b"MZ")
        cfg = {"UpdateChannel": "Release", "TargetResourceDigest": DIGEST, "TargetVersion": "33.0.0.0"}
        (self.game / PP.SE_UPDATER_CONFIG).write_text("﻿" + json.dumps(cfg), encoding="utf-8")  # a BOM: notepad
        got = PP.describe(self.game, BG3LE, "win32", env={}, machine_id=_mid)
        self.assertEqual(got["os"], "windows")
        self.assertEqual(got["extender"], {"name": "bg3se", "version": "33.0.0.0", "digest": DIGEST.lower()})
        self.assertEqual(got["game_exe"], {"path": "bin/bg3.exe", "sha256": hashlib.sha256(b"MZ").hexdigest()})
        self.assertNotEqual(got["host"], PP.describe(self.game, BG3LE, "linux", env={}, machine_id=_mid)["host"])

    def test_windows_unpinned_updater_and_another_exe(self) -> None:
        (self.game / "bin" / "bg3_dx11.exe").write_bytes(b"dx")
        (self.game / PP.SE_UPDATER_CONFIG).write_text('{"UpdateChannel": "Release"}')
        got = PP.describe(self.game, BG3LE, "win32", env={"BG3AI_RENDERER": "dx11"}, machine_id=_mid)
        self.assertEqual(got["extender"], {"name": "bg3se", "version": None, "digest": None})
        self.assertEqual(got["game_exe"]["path"], "bin/bg3_dx11.exe")

    def test_the_pinned_exe_is_the_one_the_renderer_launches(self) -> None:
        """REVIEW-parity S2: a dx11 run recorded bin/bg3.exe's hash, the Vulkan exe it didn't run."""
        (self.game / "bin" / "bg3.exe").write_bytes(b"MZ")
        (self.game / "bin" / "bg3_dx11.exe").write_bytes(b"dx")

        def exe(env: dict[str, str]) -> dict[str, str] | None:
            return PP.describe(self.game, BG3LE, "win32", env=env, machine_id=_mid)["game_exe"]

        self.assertEqual(exe({"BG3AI_RENDERER": "dx11"}),
                         {"path": "bin/bg3_dx11.exe", "sha256": hashlib.sha256(b"dx").hexdigest()})  # fmt: skip
        vulkan = exe({})
        self.assertEqual(vulkan["path"] if vulkan else None, "bin/bg3.exe")  # vulkan, the launcher's default
        self.assertIsNone(exe({"BG3AI_RENDERER": "metal"}))  # the launcher refuses it: nothing ran
        self.assertIsNone(exe({"BG3AI_GAME_EXE": "C:/Users/me/x.exe", "BG3AI_RENDERER": "metal"}))  # no override

    def test_nothing_readable_is_null_never_an_error(self) -> None:
        got = PP.describe(self.game / "missing", {}, "win32", env={}, machine_id=lambda osn: None)
        self.assertEqual(got, {"os": "windows", "extender": {"name": "bg3se", "version": None, "digest": None},
                               "game_exe": None, "host": None})  # fmt: skip
        (self.game / PP.SE_UPDATER_CONFIG).write_text("[1]")
        self.assertIsNone(PP.bg3se_pin(self.game)["digest"])

    def test_host_id_is_a_salted_hash(self) -> None:
        mid = _mid("linux") or ""
        self.assertEqual(PP.host_id("linux", _mid), hashlib.sha256(b"bg3bench-host\0" + mid.encode()).hexdigest()[:16])
        self.assertNotIn(mid[:8], PP.host_id("linux", _mid) or "")


class RunPins(unittest.TestCase):
    def test_platform_only_with_the_game_dir(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="bg3ai-pp-"))
        (tmp / "dist").mkdir()

        def git(cwd: Path, *args: str) -> str | None:
            return None

        bare = P.run_pins(tmp, "25605617", tmp / "dist", tmp / "meta.lsx", {}, git)
        self.assertNotIn("platform", bare)
        with_game = P.run_pins(tmp, "25605617", tmp / "dist", tmp / "meta.lsx", {}, git, game=tmp / "game")
        self.assertEqual(with_game["platform"]["os"], PP.os_name())
        self.assertEqual({k: v for k, v in with_game.items() if k != "platform"}, bare)


if __name__ == "__main__":
    unittest.main()
