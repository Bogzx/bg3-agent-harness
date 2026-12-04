"""Save-folder helpers for loading a named save through the in-game Load page.

The Load page groups saves by playthrough and lists them newest first, but the mod cannot read a save's title
there. So the caller tells it where to look: the playthrough's heading, the save's position in that playthrough's
list and the save time, which the mod checks against the page's info pane before pressing Load. The page groups by
the save's GameSessionID and sorts by its SaveTime (meta.lsf), so those come from the save itself (read_meta); a
save whose meta can't be read counts by its folder prefix and .lsv mtime. live5: copies whose mtime wasn't their
save time, or whose folder prefix wasn't their leader, shifted the mtime order by one and every load of an older
save timed out. live6: saves made from claude-run-2 copies under another leader (Tav-…__SCN-*) keep its
GameSessionID and sit in the Claude group, so a LeaderName count was 4 low.
"""

from __future__ import annotations

import hashlib
import json
import struct
import time
from collections.abc import Callable
from pathlib import Path

from bg3ai import lsf, lspk


def owner_of(folder: str) -> str:
    """'Claude-45912619919__S001-end' -> 'Claude' (the playthrough heading on the Load page)."""
    head = folder.split("__", 1)[0]
    return head.rsplit("-", 1)[0] if "-" in head else head


def save_file(d: Path) -> Path:
    """The .lsv in a save folder: 'Claude-4101260944__S017-pre-gut/S017-pre-gut.lsv' (named after the part
    after '__', not after the folder); any .lsv there if that one is missing."""
    want = d / f"{d.name.split('__', 1)[-1]}.lsv"
    if want.exists():
        return want
    return next(iter(sorted(d.glob("*.lsv"))), want)


def _mtime(d: Path) -> float | None:
    """The save file's mtime, else the folder's; None once the folder is gone (deleted after the listing: the
    game's autosave rotation)."""
    for p in (save_file(d), d):
        try:
            return p.stat().st_mtime
        except OSError:
            continue
    return None


def _member(lsv: Path, member: str) -> bytes | None:
    """One member of a save package, uncompressed; None when it can't be read (not a v18 package, no such member).
    Reads the header, the file list and that one member only. Raises OSError, ValueError, struct.error ..."""
    with lsv.open("rb") as f:
        head = f.read(lspk.HEADER.size)
        magic, version, list_off, _, flags, priority, _, parts = lspk.HEADER.unpack(head)
        if magic != lspk.MAGIC or version != 18:
            return None
        f.seek(list_off)
        count, csize = struct.unpack("<II", f.read(8))
        table = lspk.lz4_block(f.read(csize), count * lspk.ENTRY.size)
        for k in range(count):
            name, off1, off2, part, eflags, on_disk, size = lspk.ENTRY.unpack_from(table, k * lspk.ENTRY.size)
            if name.split(b"\0", 1)[0].lower() == member.lower().encode():
                break
        else:
            return None
        f.seek(off1 | (off2 << 32))
        entry = lspk.Entry(member, 0, part, eflags, on_disk, size)
        return lspk.Package(version, flags, priority, parts, (entry,), f.read(on_disk)).read(entry)


def read_meta(lsv: Path) -> tuple[str, float, str] | None:
    """(LeaderName, SaveTime, playthrough) from the save's meta.lsf, or None when it can't be read (zstd before
    Python 3.14, not a v18 package, no such fields). The playthrough is the GameSessionID (the Load page's group),
    else the LeaderName. Reads the header, the file list and that one member only."""
    try:
        body = _member(lsv, "meta.lsf")
        if body is None:
            return None
        fields = {a.name: a.value for a in lsf.attributes(body) if a.path == "MetaData/MetaData"}
    except (OSError, ValueError, struct.error, IndexError, KeyError):  # LspkError/LsfError are ValueErrors
        return None
    leader, saved, session = fields.get("LeaderName"), fields.get("SaveTime"), fields.get("GameSessionID")
    if not isinstance(leader, str) or not leader or not isinstance(saved, int) or saved <= 0:
        return None
    return leader, float(saved), session if isinstance(session, str) and session else leader


def save_name(lsv: Path) -> str | None:
    """The title the Load page shows for the save: SaveInfo.json's "Save Name" (the folder's part after '__' for our
    saves, "QuickSave_0" for a quicksave), None when it can't be read."""
    try:
        body = _member(lsv, "SaveInfo.json")
        info = json.loads(body) if body is not None else None
    except (OSError, ValueError, struct.error, IndexError, KeyError):
        return None
    name = info.get("Save Name") if isinstance(info, dict) else None
    return name if isinstance(name, str) and name else None


def saved_at(d: Path) -> float | None:
    """When the game wrote the save in folder d: its meta.lsf SaveTime (read_meta), None when that can't be read.
    Not a file's mtime: Steam's local cloud restores a moved-aside save folder at each launch with mtime = the
    launch (bench B3, research/fix/live.md), and only the save's own SaveTime still says when it was made."""
    m = read_meta(save_file(d))
    return m[1] if m else None


def load_args(save_dir: Path, folder: str, meta: Callable[[Path], tuple[str, float, str] | None] = read_meta) -> dict:
    """Arguments for ui.menu {action: "load"}: name, owner (the playthrough's heading), index (1 = newest of its
    playthrough), date, and title (SaveInfo "Save Name", when readable: the bg3se load finds the save by it in the
    page's model, since the heading this machine derives can differ from the one the game shows: F-live row 7).
    Each save's leader, time and playthrough come from its meta, else its folder prefix (as
    leader and playthrough) and .lsv mtime. The heading is the leader of the playthrough's oldest save, not the
    newest's: live6 loaded under 'Claude' with a Tav-…__SCN save on top of run 2's group. A save folder deleted
    while this reads the dir isn't listed (no index or date when it is the named one).
    copies: the other folders holding a byte-identical save file, when any (same meta first: leader, SaveTime,
    GameSessionID; then the .lsv's sha256). Live 2026-12-04 02:03/02:11 (Windows): with a byte-identical copy in
    another folder the game exited while loading the original; with the copy gone the same save loaded. Same-meta
    saves with other bytes are not copies: W003 (2026-12-03 23:46) loaded and won a start save with three such
    folders beside it (LSLib copies with BG3AI added to the module list, and an LZ4-block rewrite)."""
    metas: dict[str, tuple[str, float, str]] = {}

    def key(d: Path) -> tuple[str, float, str] | None:
        prefix = owner_of(d.name)
        found = meta(save_file(d))
        if found is not None:
            metas[d.name] = found
        elif (mtime := _mtime(d)) is not None:
            found = (prefix, mtime, prefix)
        return found

    listed = [d for d in save_dir.iterdir() if d.is_dir()] if save_dir.is_dir() else []
    keys = {d.name: k for d in listed if (k := key(d)) is not None}
    owner, _, group = keys.get(folder) or (owner_of(folder), 0.0, owner_of(folder))
    same = sorted(((t, n, o) for n, (o, t, g) in keys.items() if g == group), reverse=True)
    args: dict = {"action": "load", "name": folder, "owner": same[-1][2] if same else owner}
    if title := save_name(save_file(save_dir / folder)):
        args["title"] = title
    for i, (when, name, _) in enumerate(same, 1):
        if name == folder:
            t = time.localtime(when)
            args["index"] = i
            args["date"] = {"y": t.tm_year, "m": t.tm_mon, "d": t.tm_mday, "H": t.tm_hour, "M": t.tm_min}
            break
    if folder in metas and (same_meta := sorted(n for n, m in metas.items() if n != folder and m == metas[folder])):
        mine = _sha256(save_file(save_dir / folder))
        if copies := [n for n in same_meta if mine is not None and _sha256(save_file(save_dir / n)) == mine]:
            args["copies"] = copies
    return args


def _sha256(lsv: Path) -> str | None:
    """The save file's sha256; None when it can't be read (gone after the listing, locked)."""
    try:
        with lsv.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError:
        return None
