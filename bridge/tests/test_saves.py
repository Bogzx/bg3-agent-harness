import json
import os
import struct
import tempfile
import time
import unittest
from pathlib import Path

from bg3ai import lsf, lspk, saves


def at(y, mo, d, h, mi) -> float:
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


RUN2 = "df58a4c1-2e2d-03f5-4828-ea5ef6460c6f"  # claude-run-2's GameSessionID
REAL_GROVE = (Path.home() / "bg3-start-saves" / "fight_act1_grove_gate" / "Tav-1522126493__SCN-fight_act1_grove_gate"
              / "SCN-fight_act1_grove_gate.lsv")  # fmt: skip


def meta_lsf(leader: str, saved: float, session: str | None = None) -> bytes:
    """meta.lsf as BG3 writes it: GameSessionID, LeaderName and SaveTime (u64 epoch) on MetaData/MetaData."""
    sid = [("GameSessionID", 22, 1, session.encode() + b"\0")] if session else []
    return lsf.build(
        [("MetaData", -1), ("MetaData", 0)],
        [("TimeStamp", 5, 1, struct.pack("<I", 10490)), *sid, ("LeaderName", 23, 1, leader.encode() + b"\0"),
         ("SaveTime", 24, 1, struct.pack("<Q", int(saved)))],
    )


def make_save(root: Path, folder: str, mtime: float, meta: bytes | None = None, method: str = "none") -> Path:
    """A save folder whose .lsv is a v18 package with meta.lsf (then a filler member), or junk without meta."""
    d = root / folder
    d.mkdir()
    lsv = d / f"{folder.split('__', 1)[-1]}.lsv"
    filler = ("StorySave.bin", b"\0" * 4096, "none")
    lsv.write_bytes(lspk.build([filler, ("meta.lsf", meta, method)]) if meta is not None else b"junk")
    os.utime(lsv, (mtime, mtime))
    return d


class SavesTest(unittest.TestCase):
    def test_owner_of(self):
        self.assertEqual(saves.owner_of("Claude-45912619919__S001-end"), "Claude")
        self.assertEqual(saves.owner_of("Claude-3291261994__S001-start"), "Claude")
        self.assertEqual(saves.owner_of("Tav-12912619935__QuickSave_1"), "Tav")
        self.assertEqual(saves.owner_of("Shadow-Heart-12__x"), "Shadow-Heart")

    def test_load_args_index_and_date(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base = time.mktime((2026, 10, 9, 22, 0, 0, 0, 0, -1))
            for name, minute in [("Claude-1__AutoSave_0", 29), ("Claude-2__S001-start", 32),
                                 ("Claude-3__S001-imps-done", 39), ("Claude-4__S001-end", 45),
                                 ("Tav-5__S002-end", 50)]:
                d = root / name
                d.mkdir()
                os.utime(d, (base + minute * 60, base + minute * 60))
            a = saves.load_args(root, "Claude-3__S001-imps-done")
            self.assertEqual(a["owner"], "Claude")
            self.assertEqual(a["index"], 2)  # newest Claude save first; Tav's newer save doesn't count
            self.assertEqual(a["date"], {"y": 2026, "m": 10, "d": 9, "H": 22, "M": 39})
            self.assertEqual(a["action"], "load")
            self.assertEqual(saves.load_args(root, "Claude-4__S001-end")["index"], 1)
            self.assertNotIn("index", saves.load_args(root, "Claude-9__gone"))

    def test_save_file_and_mtime_from_the_lsv(self):
        # 'Claude-4101260944__S017-pre-gut/S017-pre-gut.lsv': named after the label, not the folder
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d = root / "Claude-4101260944__S017-pre-gut"
            d.mkdir()
            lsv = d / "S017-pre-gut.lsv"
            lsv.write_bytes(b"x")
            self.assertEqual(saves.save_file(d), lsv)
            os.utime(lsv, (1000, 1000))
            os.utime(d, (5000, 5000))
            self.assertEqual(saves._mtime(d), 1000)
            odd = root / "Claude-1__x"
            odd.mkdir()
            (odd / "renamed.lsv").write_bytes(b"x")
            self.assertEqual(saves.save_file(odd).name, "renamed.lsv")
            empty = root / "Claude-2__y"
            empty.mkdir()
            self.assertFalse(saves.save_file(empty).exists())

    def test_read_meta(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            saved = at(2026, 10, 10, 9, 48)
            d = make_save(root, "Claude-1__S027-start", at(2026, 10, 21, 23, 8), meta_lsf("Claude", saved))
            self.assertEqual(saves.read_meta(saves.save_file(d)), ("Claude", saved, "Claude"))  # no session id
            sd = make_save(root, "Tav-5__SCN-x", 0, meta_lsf("Tav", saved, RUN2))
            self.assertEqual(saves.read_meta(saves.save_file(sd)), ("Tav", saved, RUN2))
            self.assertIsNone(saves.read_meta(saves.save_file(make_save(root, "Claude-2__junk", 0))))
            self.assertIsNone(saves.read_meta(root / "Claude-9__gone" / "gone.lsv"))
            no_leader = lsf.build([("MetaData", -1), ("MetaData", 0)], [("SaveTime", 24, 1, struct.pack("<Q", 5))])
            self.assertIsNone(saves.read_meta(saves.save_file(make_save(root, "Claude-3__x", 0, no_leader))))
            if lspk.zstd is not None:  # BG3 4.x stores meta.lsf with zstd
                z = make_save(root, "Claude-4__z", 0, meta_lsf("Tav", at(2026, 10, 1, 1, 1)), "zstd")
                self.assertEqual(saves.read_meta(saves.save_file(z)), ("Tav", at(2026, 10, 1, 1, 1), "Tav"))

    def test_load_args_from_meta_live5(self):
        # live5 §0.5: the page (sorted by SaveTime, grouped by LeaderName) had S027-start at 377, the mtime/prefix
        # count said 376: two probe copies with mtime 23:08 but saved 22:26/22:33, and a 'PROBE-…' folder whose
        # leader is Claude.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            copied = at(2026, 10, 21, 23, 8)
            make_save(root, "Claude-262112619943__PROBE-l3base", copied, meta_lsf("Claude", at(2026, 10, 21, 22, 26)))
            make_save(root, "Claude-332112619940__PROBE-l4seed", copied, meta_lsf("Claude", at(2026, 10, 21, 22, 33)))
            make_save(root, "PROBE-49111260919__S049-end", copied, meta_lsf("Claude", at(2026, 10, 11, 3, 49)))
            s030 = at(2026, 10, 10, 10, 14)
            make_save(root, "Claude-1__S030-end", s030, meta_lsf("Claude", s030))
            # an older save copied last (mtime newest of all): its meta date puts it last on the page
            make_save(root, "Claude-2__S027-start", at(2026, 10, 22, 1, 0), meta_lsf("Claude", at(2026, 10, 10, 9, 48)))
            make_save(root, "Tav-3__S002-end", at(2026, 10, 22, 2, 0), meta_lsf("Tav", at(2026, 10, 22, 2, 0)))
            a = saves.load_args(root, "Claude-2__S027-start")
            self.assertEqual((a["owner"], a["index"]), ("Claude", 5))
            self.assertEqual(a["date"], {"y": 2026, "m": 10, "d": 10, "H": 9, "M": 48})
            p = saves.load_args(root, "PROBE-49111260919__S049-end")
            self.assertEqual((p["owner"], p["index"]), ("Claude", 3))  # the page's group, not the folder prefix
            self.assertEqual(saves.load_args(root, "Claude-262112619943__PROBE-l3base")["index"], 2)
            # the old count (prefix + mtime) put S027-start first and left PROBE-… out of the group
            no_meta = saves.load_args(root, "Claude-2__S027-start", meta=lambda _: None)
            self.assertEqual(no_meta["index"], 1)

    def test_load_args_names_an_identical_copy(self):
        # live 2026-12-04 02:03/02:11 (Windows): with a hand-made copy of a save in another folder the game exited
        # while loading the original; with the copy removed the same save loaded. A copy holds the same meta
        # (leader, SaveTime, GameSessionID); a save made separately never does.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            m = meta_lsf("Claude", at(2026, 12, 4, 1, 7), "sess-1")
            make_save(root, "Claude-7__AutoSave_0", at(2026, 12, 4, 1, 7), m)
            make_save(root, "Claude-7__AutoSave_0dup", at(2026, 12, 4, 2, 2), m)
            other = meta_lsf("Claude", at(2026, 12, 4, 1, 7) + 1, "sess-1")
            make_save(root, "Claude-8__AutoSave_0", at(2026, 12, 4, 1, 7), other)
            make_save(root, "Claude-9__nometa", at(2026, 12, 4, 1, 7))
            make_save(root, "Claude-9__nometa2", at(2026, 12, 4, 1, 7))
            self.assertEqual(saves.load_args(root, "Claude-7__AutoSave_0")["copies"], ["Claude-7__AutoSave_0dup"])
            self.assertEqual(saves.load_args(root, "Claude-7__AutoSave_0dup")["copies"], ["Claude-7__AutoSave_0"])
            self.assertNotIn("copies", saves.load_args(root, "Claude-8__AutoSave_0"))   # 1 s apart: another save
            self.assertNotIn("copies", saves.load_args(root, "Claude-9__nometa"))       # same mtime, no meta: unknown

    def test_load_args_a_same_meta_save_with_other_bytes_is_no_copy(self):
        # W003 (2026-12-03 23:46, Windows) loaded and won a start save with three same-meta folders beside it (LSLib
        # copies with BG3AI in the module list, an LZ4-block rewrite); only a byte-identical copy made the game exit.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            m = meta_lsf("Tav", at(2026, 12, 3, 19, 44), "sess-1")
            make_save(root, "Tav-1__SCN-grove", at(2026, 12, 3, 19, 44), m)
            changed = make_save(root, "Tav-1__SCNM-grove", at(2026, 12, 3, 20, 33), m)
            lsv = saves.save_file(changed)
            lsv.write_bytes(lspk.build([("StorySave.bin", b"\1" * 4096, "none"), ("meta.lsf", m, "none")]))
            self.assertEqual(saves.read_meta(lsv), saves.read_meta(saves.save_file(root / "Tav-1__SCN-grove")))
            self.assertNotIn("copies", saves.load_args(root, "Tav-1__SCN-grove"))
            self.assertNotIn("copies", saves.load_args(root, "Tav-1__SCNM-grove"))
            make_save(root, "Tav-1__SCN-grove_dup", at(2026, 12, 4, 2, 2), m)   # byte-identical: still a copy
            self.assertEqual(saves.load_args(root, "Tav-1__SCN-grove")["copies"], ["Tav-1__SCN-grove_dup"])

    def test_load_args_mixes_meta_and_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make_save(root, "Claude-1__a", at(2026, 10, 9, 22, 0), meta_lsf("Claude", at(2026, 10, 9, 22, 0)))
            make_save(root, "Claude-2__unreadable", at(2026, 10, 9, 22, 30))  # no meta: folder prefix + mtime
            make_save(root, "Claude-3__b", at(2026, 10, 9, 21, 0), meta_lsf("Claude", at(2026, 10, 9, 23, 0)))
            self.assertEqual(saves.load_args(root, "Claude-2__unreadable")["index"], 2)
            self.assertEqual(saves.load_args(root, "Claude-3__b")["index"], 1)
            self.assertEqual(saves.load_args(root, "Claude-1__a")["index"], 3)

    def test_load_args_skips_a_save_folder_deleted_while_it_reads(self):
        # night: the game's autosave rotation deleted a folder between load_args' listing and its read; with its meta
        # unreadable the mtime fallback stat()ed the gone folder and FileNotFoundError killed the runner's load
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            def autosave() -> None:
                t = at(2026, 10, 9, 22, 30)
                make_save(root, "Claude-2__AutoSave_3", t, meta_lsf("Claude", t))

            make_save(root, "Claude-1__a", at(2026, 10, 9, 22, 0), meta_lsf("Claude", at(2026, 10, 9, 22, 0)))
            autosave()
            make_save(root, "Claude-3__b", at(2026, 10, 9, 23, 0), meta_lsf("Claude", at(2026, 10, 9, 23, 0)))

            def rotating(lsv: Path):
                if lsv.parent.name == "Claude-2__AutoSave_3":
                    lsv.unlink()
                    lsv.parent.rmdir()
                    return None  # the meta read found no file
                return saves.read_meta(lsv)

            a = saves.load_args(root, "Claude-1__a", rotating)
            self.assertEqual((a["owner"], a["index"]), ("Claude", 2))  # the gone autosave doesn't count
            autosave()
            gone = saves.load_args(root, "Claude-2__AutoSave_3", rotating)
            self.assertEqual(gone, {"action": "load", "name": "Claude-2__AutoSave_3", "owner": "Claude"})

    def test_load_args_counts_the_playthrough_live6(self):
        # live6 §1b: the page groups by playthrough (GameSessionID). Start saves made from claude-run-2 copies
        # under the leader Tav keep run 2's session and sit at the top of the Claude group; the LeaderName count
        # was 4 low (377 -> 381). Another playthrough's newer saves, Claude's or Tav's, don't count.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            def save(folder: str, leader: str, when: float, session: str) -> None:
                make_save(root, folder, when, meta_lsf(leader, when, session))

            for i, m in enumerate((34, 40, 45, 52)):
                save(f"Tav-{i}__SCN-s{i}", "Tav", at(2026, 10, 22, 6, m), RUN2)
            save("Claude-5__AutoSave_143", "Claude", at(2026, 10, 22, 6, 53), RUN2)
            save("Tav-6__S001-start", "Tav", at(2026, 10, 22, 7, 0), "0e4b554e-other")
            save("Claude-7__S001-start", "Claude", at(2026, 10, 22, 7, 0), "41ce6db9-other")
            save("Claude-8__S030-end", "Claude", at(2026, 10, 10, 10, 14), RUN2)
            save("Claude-9__S027-start", "Claude", at(2026, 10, 10, 9, 48), RUN2)
            a = saves.load_args(root, "Claude-9__S027-start")
            self.assertEqual((a["owner"], a["index"]), ("Claude", 7))  # 4 Tav + autosave + S030-end above it
            t = saves.load_args(root, "Tav-0__SCN-s0")
            self.assertEqual((t["owner"], t["index"]), ("Claude", 5))  # under run 2's heading, not the other Tav's
            self.assertEqual(saves.load_args(root, "Tav-6__S001-start")["index"], 1)

    def test_load_args_carry_the_saves_title_for_bg3se(self):
        """F-live row 7: the heading derived here ('Tav') wasn't the one the game showed ('Claude'); the bg3se load
        finds the save by the title the page shows, SaveInfo.json's "Save Name". No readable SaveInfo: no title (the
        mod falls back to the folder's part after '__'), and the bg3le arguments are as before."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            when = at(2026, 10, 22, 7, 15)
            d = root / "Tav-1522126493__SCN-fight_act1_grove_gate"
            d.mkdir()
            info = json.dumps({"Save Name": "SCN-fight_act1_grove_gate", "Current Level": "WLD_Main_A"}).encode()
            members = [("SaveInfo.json", info, "zlib"), ("meta.lsf", meta_lsf("Tav", when, RUN2), "none")]
            (d / "SCN-fight_act1_grove_gate.lsv").write_bytes(lspk.build(members))
            a = saves.load_args(root, d.name)
            self.assertEqual(a["title"], "SCN-fight_act1_grove_gate")
            self.assertEqual((a["owner"], a["index"]), ("Tav", 1))
            self.assertEqual(saves.save_name(saves.save_file(d)), "SCN-fight_act1_grove_gate")
            make_save(root, "Claude-2__S001-end", when, meta_lsf("Claude", when))
            self.assertNotIn("title", saves.load_args(root, "Claude-2__S001-end"))
            self.assertIsNone(saves.save_name(saves.save_file(make_save(root, "Claude-3__junk", 0))))

    @unittest.skipUnless(REAL_GROVE.is_file(), "no start saves on this machine")
    def test_save_name_of_a_real_start_save(self):
        self.assertEqual(saves.save_name(REAL_GROVE), "SCN-fight_act1_grove_gate")


if __name__ == "__main__":
    unittest.main()
