#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["lz4>=4.0", "zstandard>=0.22"]
# ///
"""Tests for tools/install_mod.py (no game: a temp Larian folder).  Run: python3 -m pytest tools/test_install_mod.py"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install_mod as I  # noqa: N812
import pak

GUSTAV = (
    '            <node id="ModuleShortDesc">\n'
    '              <attribute id="Folder" type="LSString" value="GustavX"/>\n'
    '              <attribute id="MD5" type="LSString" value=""/>\n'
    '              <attribute id="Name" type="LSString" value="GustavX"/>\n'
    '              <attribute id="PublishHandle" type="uint64" value="0"/>\n'
    '              <attribute id="UUID" type="guid" value="cb555efe-2d9e-131f-8195-a89329d218ea"/>\n'
    '              <attribute id="Version64" type="int64" value="145100779997082625"/>\n'
    "            </node>\n"
)
OTHER = GUSTAV.replace("GustavX", "SomeUserMod").replace(
    "cb555efe-2d9e-131f-8195-a89329d218ea", "11111111-0000-0000-0000-222222222222"
)
PATCH8 = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<save>\n  <version major="4" minor="8" revision="0" build="10"/>\n'
    '  <region id="ModuleSettings">\n    <node id="root">\n      <children>\n        <node id="Mods">\n'
    "          <children>\n" + GUSTAV + OTHER + "          </children>\n        </node>\n      </children>\n"
    "    </node>\n  </region>\n</save>\n"
)
PATCH6 = PATCH8.replace(
    '        <node id="Mods">',
    '        <node id="ModOrder">\n          <children>\n            <node id="Module">\n'
    '              <attribute id="UUID" type="FixedString" value="cb555efe-2d9e-131f-8195-a89329d218ea"/>\n'
    "            </node>\n          </children>\n        </node>\n"
    '        <node id="Mods">',
).replace('type="guid"', 'type="FixedString"')
UUID = "65734c81-edd1-4b6f-b10e-663fec0e768e"


class Install(unittest.TestCase):
    def setUp(self) -> None:
        self.larian = Path(tempfile.mkdtemp(prefix="bg3ai-inst-"))
        self.settings = self.larian / I.SETTINGS_REL
        self.settings.parent.mkdir(parents=True)
        self.out: list[str] = []

    def run_install(self, text: str | None, dry: bool = False, pak_file: Path | None = None) -> int:
        if text is not None:
            self.settings.write_text(text, encoding="utf-8")
        return I.install(self.larian, pak_file, dry, out=self.out.append, now=lambda fmt: "20261203-200000")

    def test_adds_bg3ai_keeps_every_entry_and_backs_up(self) -> None:
        self.assertEqual(self.run_install(PATCH8), 0)
        new = self.settings.read_text(encoding="utf-8")
        for e in I.entries(PATCH8):
            self.assertIn(e, I.entries(new))
        ours = [e for e in I.entries(new) if ("UUID", UUID) in e]
        self.assertEqual(ours, [(("Folder", "BG3AI"), ("MD5", ""), ("Name", "BG3AI"), ("PublishHandle", "0"),
                                 ("UUID", UUID), ("Version64", "36028797018963968"))])  # fmt: skip
        self.assertEqual(len(I.entries(new)), 3)
        backup = self.settings.with_name("modsettings.lsx.bak-20261203-200000")
        self.assertEqual(backup.read_text(encoding="utf-8"), PATCH8)
        # the order: BG3AI after the existing mods
        self.assertLess(new.index("SomeUserMod"), new.index('value="BG3AI"'))
        self.assertIn('type="guid" value="' + UUID, new)
        names = {e.name for e in pak.Package(self.larian / "Mods" / "BG3AI.pak").entries}
        self.assertIn("Mods/BG3AI/ScriptExtender/Lua/Shared/Switches.lua", names)
        self.assertIn("Mods/BG3AI/meta.lsx", names)

    def test_the_build_record_ties_the_pak_to_the_mod_pin(self) -> None:
        # the Windows launcher compares BG3AI.pak.json with the run's mod pin (the digest of the mod tree it hashes)
        from bg3harness import pins
        from bg3harness.runner import codewatch

        self.assertEqual(self.run_install(PATCH8), 0)
        dest = self.larian / "Mods" / "BG3AI.pak"
        record = json.loads((self.larian / "Mods" / "BG3AI.pak.json").read_text(encoding="utf-8"))
        self.assertEqual(record["pak_sha256"], hashlib.sha256(dest.read_bytes()).hexdigest())
        self.assertEqual(record["mod_sha1"], pins.tree_digest(codewatch.mod_tree_hashes(I.MOD_SRC)))
        self.assertTrue(any("writing BG3AI.pak.json" in line for line in self.out))

    def test_a_pak_built_elsewhere_gets_the_record_of_its_own_files(self) -> None:
        src = Path(tempfile.mkdtemp(prefix="bg3ai-inst-src-"))
        shutil.copytree(I.MOD_SRC, src / "mod")
        (src / "mod" / "Mods" / "BG3AI" / "ScriptExtender" / "Lua" / "extra.lua").write_bytes(b"-- newer\n")
        built = src / "BG3AI.pak"
        pak.create(src / "mod", built)
        self.assertEqual(self.run_install(PATCH8, pak_file=built), 0)
        record = json.loads((self.larian / "Mods" / "BG3AI.pak.json").read_text(encoding="utf-8"))
        self.assertEqual(record, I.pak_record(built))
        tree = {p.relative_to(src / "mod").as_posix(): hashlib.sha1(p.read_bytes()).hexdigest()
                for p in (src / "mod").rglob("*") if p.is_file()}  # fmt: skip
        want = hashlib.sha1("".join(f"{k}\0{v}\n" for k, v in sorted(tree.items())).encode()).hexdigest()
        self.assertEqual(record["mod_sha1"], want)

    def test_a_second_run_changes_nothing(self) -> None:
        self.run_install(PATCH8)
        first = self.settings.read_text(encoding="utf-8")
        self.out.clear()
        self.run_install(None)
        self.assertEqual(self.settings.read_text(encoding="utf-8"), first)
        self.assertTrue(any("listed already" in line for line in self.out))

    def test_dry_run_writes_nothing(self) -> None:
        self.assertEqual(self.run_install(PATCH8, dry=True), 0)
        self.assertEqual(self.settings.read_text(encoding="utf-8"), PATCH8)
        self.assertFalse((self.larian / "Mods").exists())
        self.assertEqual([p.name for p in self.settings.parent.iterdir()], ["modsettings.lsx"])
        self.assertTrue(any("+" in line and UUID in line for line in self.out))
        # QA Q1-10: the pak built for the dry run sat in a temp dir gone after it, and the line named that path
        copy = next(line for line in self.out if line.startswith("would copy"))
        self.assertEqual(copy.split(" -> ")[0], f"would copy the built {I.PAK_NAME}")

    def test_old_format_gets_a_modorder_entry_and_its_types(self) -> None:
        self.run_install(PATCH6)
        new = self.settings.read_text(encoding="utf-8")
        self.assertEqual(len(I.entries(new)), len(I.entries(PATCH6)) + 2)  # the desc and the ModOrder Module
        self.assertIn('<attribute id="UUID" type="FixedString" value="' + UUID, new)
        self.assertNotIn('type="guid"', new)

    def test_no_settings_file_is_refused(self) -> None:
        # Windows walk 1216: with Steam's start failing (Larian's launcher needs .NET 6), "start the game once" was a
        # dead end; the refusal names winlaunch's start without the mod
        with self.assertRaisesRegex(I.Refused, "start the game once.*winlaunch --first-start"):
            self.run_install(None)
        self.assertFalse((self.larian / "Mods").exists())

    def test_a_file_without_mods_is_refused_untouched(self) -> None:
        text = '<?xml version="1.0"?><save><region id="ModuleSettings"><node id="root"/></region></save>'
        with self.assertRaisesRegex(I.Refused, "no Mods node"):
            self.run_install(text)
        self.assertEqual(self.settings.read_text(encoding="utf-8"), text)

    def test_a_pak_without_the_mod_is_refused(self) -> None:
        src = Path(tempfile.mkdtemp(prefix="bg3ai-inst-src-"))
        (src / "Mods" / "Other").mkdir(parents=True)
        (src / "Mods" / "Other" / "meta.lsx").write_text("x")
        bad = src / "bad.pak"
        pak.create(src / "Mods", bad)
        with self.assertRaisesRegex(I.Refused, "has no Mods/BG3AI/meta.lsx"):
            self.run_install(PATCH8, pak_file=bad)
        self.assertEqual(self.settings.read_text(encoding="utf-8"), PATCH8)


class Paths(unittest.TestCase):
    def test_windows_default(self) -> None:
        got = I.larian_dir(None, {"LOCALAPPDATA": "C:/Users/A/AppData/Local"}, nt=True)
        self.assertEqual(got, Path("C:/Users/A/AppData/Local") / "Larian Studios" / "Baldur's Gate 3")

    def test_windows_without_localappdata(self) -> None:
        with self.assertRaises(I.Refused):
            I.larian_dir(None, {}, nt=True)

    def test_explicit_and_posix(self) -> None:
        self.assertEqual(I.larian_dir("/x", {}, nt=True), Path("/x"))
        self.assertEqual(I.larian_dir(None, {"BG3AI_PROFILE_DIR": "/p"}, nt=False), Path("/p"))


if __name__ == "__main__":
    unittest.main()
