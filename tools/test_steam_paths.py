#!/usr/bin/env python3
"""Tests for tools/steam_paths.py against fake Steam layouts.  Run: python3 -m unittest tools/test_steam_paths.py"""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steam_paths as sp  # noqa: E402
from bg3ai import hostos  # noqa: E402
from bg3ai.settings import from_env  # noqa: E402

VDF = """"libraryfolders"
{
\t"0"
\t{
\t\t"path"\t\t"%(root)s"
\t\t"apps"
\t\t{
\t\t\t"1628350"\t\t"0"
\t\t}
\t}
\t"1"
\t{
\t\t"path"\t\t"%(lib)s"
\t\t"apps"
\t\t{
\t\t\t"1086940"\t\t"0"
\t\t}
\t}
}
"""


def manifest(path: Path, appid: str, installdir: str, buildid: str = "25605617"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"installdir"\t\t"{installdir}"\n'
                    f'\t"buildid"\t\t"{buildid}"\n\t"InstalledDepots"\n\t{{\n\t}}\n}}\n')


# Windows reads Steam's root from the registry and %ProgramFiles(x86)% and the profile from %LOCALAPPDATA%, and a
# symlink needs Developer Mode there: the ~/.steam / ~/.local/share layout tests are Linux's.
LINUX_LAYOUT = unittest.skipIf(sys.platform == "win32", "the Linux Steam layout (~/.steam symlinks, ~/.local/share)")


class SteamPathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def debian_layout(self):
        """Debian's steam-installer: ~/.steam/steam -> ~/.steam/debian-installation, game in a 2nd library."""
        root = self.home / ".steam/debian-installation"
        lib = Path(self.tmp.name) / "SteamLibrary"
        (root / "config").mkdir(parents=True)
        (root / "steamapps/common/SteamLinuxRuntime_sniper").mkdir(parents=True)
        manifest(root / "steamapps/appmanifest_1628350.acf", "1628350", "SteamLinuxRuntime_sniper")
        manifest(lib / "steamapps/appmanifest_1086940.acf", "1086940", "Baldurs Gate 3")
        (lib / "steamapps/common/Baldurs Gate 3").mkdir(parents=True)
        (root / "config/libraryfolders.vdf").write_text(VDF % {"root": root, "lib": lib})
        (self.home / ".steam/steam").symlink_to(root)
        return root, lib

    def test_parse_vdf(self):
        d = sp.parse_vdf('"a"\n{\n\t"b"\t"c"\n\t"d"\n\t{\n\t\t"e"\t"f\\\\g"\n\t}\n}\n')
        self.assertEqual(d, {"a": {"b": "c", "d": {"e": "f\\g"}}})

    @LINUX_LAYOUT
    def test_libraryfolders_second_library(self):
        root, lib = self.debian_layout()
        self.assertEqual(sp.game_dir({}, self.home), lib / "steamapps/common/Baldurs Gate 3")
        self.assertEqual(sp.sniper_dir({}, self.home), root / "steamapps/common/SteamLinuxRuntime_sniper")
        self.assertEqual(sp.manifest({}, self.home), lib / "steamapps/appmanifest_1086940.acf")
        self.assertEqual(sp.buildid({}, self.home), "25605617")

    @LINUX_LAYOUT
    def test_depots(self):
        _, lib = self.debian_layout()
        acf = lib / "steamapps/appmanifest_1086940.acf"
        acf.write_text(acf.read_text().replace('\t"InstalledDepots"\n\t{\n\t}',
                                               '\t"InstalledDepots"\n\t{\n\t\t"2378501"\n\t\t{\n'
                                               '\t\t\t"manifest"\t\t"3452110053832236087"\n\t\t}\n\t}'))
        self.assertEqual(sp.depots({}, self.home), {"2378501": "3452110053832236087"})
        acf.unlink()
        self.assertEqual(sp.depots({}, self.home), {})

    @LINUX_LAYOUT
    def test_env_overrides(self):
        self.debian_layout()
        self.assertEqual(sp.game_dir({"BG3_DIR": "/g"}, self.home), Path("/g"))
        self.assertEqual(sp.game_dir({"BG3AI_GAME_DIR": "/h"}, self.home), Path("/h"))
        self.assertEqual(sp.game_dir({"BG3_DIR": "/g", "BG3AI_GAME_DIR": "/h"}, self.home), Path("/g"))
        self.assertEqual(sp.sniper_dir({"BG3AI_SNIPER_DIR": "/s"}, self.home), Path("/s"))

    @LINUX_LAYOUT
    def test_steamapps_vdf_location(self):
        """~/.steam/steam/steamapps/libraryfolders.vdf (written by Steam alongside config/)."""
        lib = Path(self.tmp.name) / "lib2"
        root = self.home / ".local/share/Steam"
        (root / "steamapps").mkdir(parents=True)
        manifest(lib / "steamapps/appmanifest_1086940.acf", "1086940", "Baldurs Gate 3")
        (root / "steamapps/libraryfolders.vdf").write_text(VDF % {"root": root, "lib": lib})
        self.assertEqual(sp.game_dir({}, self.home), lib / "steamapps/common/Baldurs Gate 3")
        # no sniper manifest anywhere: next to the game
        self.assertEqual(sp.sniper_dir({}, self.home), lib / "steamapps/common/SteamLinuxRuntime_sniper")

    @LINUX_LAYOUT
    def test_default_when_nothing(self):
        self.assertEqual(sp.game_dir({}, self.home),
                         self.home / ".local/share/Steam/steamapps/common/Baldurs Gate 3")
        self.assertEqual(sp.buildid({}, self.home), "")

    @LINUX_LAYOUT
    def test_dir_without_manifest(self):
        root = self.home / ".local/share/Steam"
        (root / "steamapps/common/Baldurs Gate 3").mkdir(parents=True)
        self.assertEqual(sp.game_dir({}, self.home), root / "steamapps/common/Baldurs Gate 3")

    @LINUX_LAYOUT
    def test_profile_saves_se(self):
        prof = self.home / ".local/share/Larian Studios/Baldur's Gate 3"
        self.assertEqual(sp.profile_dir({}, self.home), prof)
        self.assertEqual(sp.saves_dir({}, self.home), prof / "PlayerProfiles/Public/Savegames/Story")
        self.assertEqual(sp.se_dir({}, self.home), prof / "Script Extender")
        env = {"BG3AI_PROFILE_DIR": "/p"}
        self.assertEqual(sp.saves_dir(env, self.home), Path("/p/PlayerProfiles/Public/Savegames/Story"))
        self.assertEqual(sp.se_dir(env, self.home), Path("/p/Script Extender"))
        env |= {"BG3AI_SAVE_DIR": "/s", "BG3AI_SE_DIR": "/e"}
        self.assertEqual((sp.saves_dir(env, self.home), sp.se_dir(env, self.home)), (Path("/s"), Path("/e")))

    def test_mirrors_agree(self):
        """bg3ai/settings.py (no import of tools/) and launch_game.sh resolve the profile like profile_dir()."""
        repo = Path(__file__).resolve().parents[1]
        server = (repo / "bridge/src/bg3ai/settings.py").read_text()
        for needle in ("BG3AI_SAVE_DIR", "hostos.profile_dir(env, home)", sp.SAVES_REL.as_posix()):
            self.assertIn(needle, server)
        self.assertIn("steam_paths.py\" profile", (repo / "runner/launch_game.sh").read_text())

    def test_windows_profile_saves_se(self):
        with mock.patch.object(hostos, "WINDOWS", True):
            local = Path("C:/Users/me/AppData/Local")
            prof = local / "Larian Studios/Baldur's Gate 3"
            self.assertEqual(sp.profile_dir({"LOCALAPPDATA": str(local)}, self.home), prof)
            self.assertEqual(sp.saves_dir({"LOCALAPPDATA": str(local)}, self.home),
                             prof / "PlayerProfiles/Public/Savegames/Story")
            self.assertEqual(sp.se_dir({"LOCALAPPDATA": str(local)}, self.home), prof / "Script Extender")
            self.assertEqual(sp.profile_dir({}, self.home),
                             self.home / "AppData/Local/Larian Studios/Baldur's Gate 3")
            self.assertEqual(sp.profile_dir({"BG3AI_PROFILE_DIR": "/p", "LOCALAPPDATA": str(local)}), Path("/p"))
            settings = from_env({"LOCALAPPDATA": str(local)}, Path("/r"), self.home)
            self.assertEqual(settings.save_dir, prof / "PlayerProfiles/Public/Savegames/Story")

    def test_windows_steam_roots(self):
        self.assertEqual(sp.windows_steam_roots({}, lambda: "E:/Steam"),
                         [Path("E:/Steam"), Path("C:/Program Files (x86)/Steam")])
        self.assertEqual(sp.windows_steam_roots({"ProgramFiles(x86)": "D:/PF86"}, lambda: None),
                         [Path("D:/PF86/Steam")])
        self.assertEqual(sp.windows_steam_roots({}, lambda: "C:/Program Files (x86)/Steam"),
                         [Path("C:/Program Files (x86)/Steam")])
        if sys.platform != "win32":
            self.assertIsNone(sp.registry_steam_path())  # not Windows: no registry
        with mock.patch.object(hostos, "WINDOWS", True), \
                mock.patch.object(sp, "registry_steam_path", return_value="E:/Steam"), \
                mock.patch.dict(sp.os.environ, {"STEAM_ROOT": "/sr"}):
            self.assertEqual(sp.steam_roots(self.home)[:2], [Path("/sr"), Path("E:/Steam")])
            self.assertNotIn(self.home / ".local/share/Steam", sp.steam_roots(self.home))

    def test_windows_library_paths(self):
        """Windows' libraryfolders.vdf holds drive paths (D:\\SteamLibrary): they are libraries, as / paths on Linux."""
        root = self.home / "Steam"
        (root / "config").mkdir(parents=True)
        (root / "config/libraryfolders.vdf").write_text(VDF % {"root": "C:\\\\Program Files (x86)\\\\Steam",
                                                               "lib": "D:\\\\SteamLibrary"})
        with mock.patch.object(sp, "steam_roots", return_value=[root]):
            with mock.patch.object(hostos, "WINDOWS", False):
                self.assertNotIn(Path("D:\\SteamLibrary"), sp.libraries(self.home))  # not a Linux path
            with mock.patch.object(hostos, "WINDOWS", True):
                self.assertEqual(sp.libraries(self.home)[:2],
                                 [Path("C:\\Program Files (x86)\\Steam"), Path("D:\\SteamLibrary")])

    def test_cli_buildid_says_a_download_isnt_finished(self):
        """Windows walk 1216 #5: during the first download the manifest's buildid is 0 and `steam_paths.py buildid`
        printed `0` with exit 0, where WINDOWS.md step 2 says it prints the pinned build. It now says the download
        isn't finished and exits 3; a finished install prints the number as before."""
        game = Path(self.tmp.name) / "lib/steamapps/common/Baldurs Gate 3"
        acf = game.parent.parent / "appmanifest_1086940.acf"
        acf.parent.mkdir(parents=True)

        def cli(flags: str, build: str) -> tuple[int, str, str]:
            acf.write_text(f'"AppState"\n{{\n\t"StateFlags"\t\t"{flags}"\n\t"buildid"\t\t"{build}"\n}}\n')
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict("os.environ", {"BG3AI_GAME_DIR": str(game)}), redirect_stdout(out), \
                    redirect_stderr(err):
                rc = sp.main(["steam_paths.py", "buildid"])
            return rc, out.getvalue(), err.getvalue()

        rc, out, err = cli("1026", "0")  # a download: 4 (fully installed) unset
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("download not finished (StateFlags 1026", err)
        self.assertEqual(cli("4", "27290467"), (0, "27290467\n", ""))

    @LINUX_LAYOUT
    def test_cli(self):
        """The CLI launch_game.sh runs (`python3 tools/steam_paths.py ...`, -I: nothing but the shim's own paths)."""
        root, lib = self.debian_layout()
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        cli = str(Path(__file__).resolve().parent / "steam_paths.py")
        out = subprocess.run([sys.executable, "-I", cli, "data"], env=env,
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, str(lib / "steamapps/common/Baldurs Gate 3/Data"))
        out = subprocess.run([sys.executable, "-I", cli, "saves"], env=env | {"BG3AI_PROFILE_DIR": "/p"},
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, "/p/PlayerProfiles/Public/Savegames/Story")


if __name__ == "__main__":
    unittest.main()
