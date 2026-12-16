#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["lz4>=4.0", "zstandard>=0.22"]
# ///
"""Install the BG3AI mod as a pak for Norbyte's Script Extender (Windows; works on any OS with --larian-dir).

    uv run tools/install_mod.py --dry-run          # what it would do, nothing written
    uv run tools/install_mod.py                    # build mod/ into a pak, copy it, enable it
    uv run tools/install_mod.py --pak BG3AI.pak    # install a pak built elsewhere (e.g. on Linux, LF line ends)

1. The pak: `mod/` (Mods/BG3AI/meta.lsx + ScriptExtender/) packed by tools/pak.py, copied to
   <larian>/Mods/BG3AI.pak (an older BG3AI.pak there is replaced), with its build record BG3AI.pak.json beside it:
   {"mod_sha1": the mod pin's tree digest over the packed files, "pak_sha256": the pak's sha256}. The Windows
   launcher (bg3harness.game.winlaunch) refuses a pak whose record is missing, stale or names other mod files than
   the run's mod tree, since a run's mod pin hashes that tree while bg3se runs the pak.
2. The load order: <larian>/PlayerProfiles/Public/modsettings.lsx gets a ModuleShortDesc for BG3AI (from meta.lsx:
   Folder, Name, UUID, Version64) under Mods, and a Module entry under ModOrder when the file has one (pre-Patch 7).
   Every other entry stays. The old file is copied to modsettings.lsx.bak-<time> first. Nothing changes when BG3AI
   is already listed. No modsettings.lsx (the game writes it on its first start): refused, start the game once
   (on Windows `python -m bg3harness.game.winlaunch --first-start` starts it without the mod).

<larian> = --larian-dir, else %LOCALAPPDATA%\\Larian Studios\\Baldur's Gate 3 on Windows, else the harness's
profile folder (steam_paths.profile_dir). Exit 0 done or dry run, 1 refused.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
sys.path.insert(0, str(TOOLS))
import pak  # noqa: E402

MOD_SRC = REPO / "mod"
META = MOD_SRC / "Mods" / "BG3AI" / "meta.lsx"
PAK_NAME = "BG3AI.pak"
SETTINGS_REL = Path("PlayerProfiles") / "Public" / "modsettings.lsx"
DESC_ATTRS = ("Folder", "MD5", "Name", "PublishHandle", "UUID", "Version64")  # a ModuleShortDesc, Patch 8 order
DESC_TYPES = {"Folder": "LSString", "MD5": "LSString", "Name": "LSString", "PublishHandle": "uint64",
              "UUID": "guid", "Version64": "int64"}  # fmt: skip


class Refused(Exception):  # noqa: N818 - the CLI's word for it
    pass


def larian_dir(arg: str | None, env: dict[str, str] | None = None, nt: bool | None = None) -> Path:
    env = dict(os.environ) if env is None else env
    if arg:
        return Path(arg)
    if (os.name == "nt") if nt is None else nt:
        if not env.get("LOCALAPPDATA"):
            raise Refused("LOCALAPPDATA is unset: pass --larian-dir")
        return Path(env["LOCALAPPDATA"]) / "Larian Studios" / "Baldur's Gate 3"
    import steam_paths

    return steam_paths.profile_dir(env)


def attrs(node: ET.Element) -> dict[str, str]:
    return {a.get("id", ""): a.get("value", "") for a in node.findall("attribute")}


def module_info(meta: Path = META) -> dict[str, str]:
    """meta.lsx's ModuleInfo attributes (id -> value)."""
    info = ET.parse(meta).getroot().find(".//node[@id='ModuleInfo']")
    if info is None:
        raise Refused(f"{meta}: no ModuleInfo node")
    a = attrs(info)
    for k in ("Folder", "Name", "UUID", "Version64"):
        if not a.get(k):
            raise Refused(f"{meta}: ModuleInfo has no {k}")
    return a


def listed(root: ET.Element, uuid: str) -> bool:
    return any(attrs(d).get("UUID") == uuid for d in root.iter("node") if d.get("id") == "ModuleShortDesc")


def _children(node: ET.Element) -> ET.Element:
    ch = node.find("children")
    return ch if ch is not None else ET.SubElement(node, "children")


def add_module(text: str, info: dict[str, str]) -> str | None:
    """modsettings.lsx text with BG3AI added; None when it is listed already. Raises Refused on a file without a
    Mods node."""
    root = ET.fromstring(text)
    if listed(root, info["UUID"]):
        return None
    mods = root.find(".//node[@id='Mods']")
    if mods is None:
        raise Refused("modsettings.lsx has no Mods node: not a file this tool knows")
    existing = next((d for d in mods.iter("node") if d.get("id") == "ModuleShortDesc"), None)
    types = dict(DESC_TYPES)
    if existing is not None:  # the file's own attribute types (UUID is FixedString in older files)
        types.update({a.get("id", ""): a.get("type", "") for a in existing.findall("attribute")})
    desc = ET.SubElement(_children(mods), "node", id="ModuleShortDesc")
    values = {"Folder": info["Folder"], "MD5": "", "Name": info["Name"], "PublishHandle": "0",
              "UUID": info["UUID"], "Version64": info["Version64"]}  # fmt: skip
    for k in DESC_ATTRS:
        ET.SubElement(desc, "attribute", id=k, type=types[k], value=values[k])
    order = root.find(".//node[@id='ModOrder']")
    if order is not None:
        ET.SubElement(ET.SubElement(_children(order), "node", id="Module"), "attribute", id="UUID",
                      type="FixedString", value=info["UUID"])  # fmt: skip
    ET.indent(root, space="    ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def entries(text: str) -> list[tuple[tuple[str, str], ...]]:
    """Every ModuleShortDesc and ModOrder Module as a sorted attribute tuple (the no-entry-lost check)."""
    root = ET.fromstring(text)
    return sorted(
        tuple(sorted(attrs(d).items())) for d in root.iter("node") if d.get("id") in ("ModuleShortDesc", "Module")
    )


def pak_record(pak_file: Path) -> dict[str, str]:
    """The build record of pak_file. mod_sha1 is bg3harness.pins.tree_digest over the packed files hashed as
    runner.codewatch.mod_tree_hashes hashes the mod tree (sha1 of each file keyed by its "/" path), so a pak built
    from a tree has that tree's mod pin; pak_sha256 ties the record to this pak file."""
    pkg = pak.Package(pak_file)
    hashes = {e.name: hashlib.sha1(pkg.read(e)).hexdigest() for e in pkg.entries}
    digest = hashlib.sha1("".join(f"{k}\0{v}\n" for k, v in sorted(hashes.items())).encode()).hexdigest()
    return {"mod_sha1": digest, "pak_sha256": hashlib.sha256(pak_file.read_bytes()).hexdigest()}


def install(larian: Path, pak_file: Path | None, dry_run: bool, out=print, now=time.strftime) -> int:
    info = module_info()
    settings = larian / SETTINGS_REL
    dest = larian / "Mods" / PAK_NAME
    if not settings.is_file():
        raise Refused(
            f"{settings} doesn't exist: start the game once (it writes the file), then run this again; on Windows, "
            "if Steam's start fails (Larian's launcher needs the .NET 6 Desktop Runtime), `uv run python -m "
            "bg3harness.game.winlaunch --first-start` starts the game without the mod"
        )
    old = settings.read_text(encoding="utf-8")
    new = add_module(old, info)
    if new is not None:
        before, after = entries(old), entries(new)
        if any(e not in after for e in before):
            raise Refused("internal error: an existing modsettings entry would be lost; nothing written")

    with tempfile.TemporaryDirectory() as tmp:
        if pak_file is None:
            pak_file = Path(tmp) / PAK_NAME
            pak.create(MOD_SRC, pak_file)
            out(f"built {pak_file.name} from {MOD_SRC}: {len(pak.Package(pak_file).entries)} files")
        pkg = pak.Package(pak_file)
        names = {e.name for e in pkg.entries}
        for need in ("Mods/BG3AI/meta.lsx", "Mods/BG3AI/ScriptExtender/Config.json",
                     "Mods/BG3AI/ScriptExtender/Lua/BootstrapServer.lua",
                     "Mods/BG3AI/ScriptExtender/Lua/BootstrapClient.lua"):  # fmt: skip
            if need not in names:
                raise Refused(f"{pak_file} has no {need}")
        crlf = [e.name for e in pkg.entries if e.name.endswith(".lua") and b"\r\n" in pkg.read(e)]
        if crlf:
            out(
                f"warning: {len(crlf)} Lua files have CRLF line ends (a Windows checkout with core.autocrlf): the pak "
                "differs from Linux's; .gitattributes keeps mod/ at LF for a fresh checkout"
            )
        record = pak_record(pak_file)
        verb = "would copy" if dry_run else "copying"
        # QA Q1-10: a pak built here lives in a temp dir that is gone after the run; name it by what it is
        src = f"the built {pak_file.name}" if pak_file.parent == Path(tmp) else str(pak_file)
        out(f"{verb} {src} -> {dest}" + (" (replacing the old one)" if dest.exists() else ""))
        out(f"{'would write' if dry_run else 'writing'} {dest.name}.json: mod_sha1 {record['mod_sha1']}")
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pak_file, dest)
            tmp_rec = dest.with_name(dest.name + ".json.tmp")
            tmp_rec.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_rec, dest.with_name(dest.name + ".json"))

    if new is None:
        out(f"{settings}: BG3AI ({info['UUID']}) is listed already, unchanged")
        return 0
    backup = settings.with_name(f"{settings.name}.bak-{now('%Y%m%d-%H%M%S')}")
    if dry_run:
        out(f"would back up {settings} -> {backup.name} and add BG3AI:")
        out("".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "modsettings.lsx", "new")))
        return 0
    shutil.copy2(settings, backup)
    tmp_settings = settings.with_name(settings.name + ".tmp")
    tmp_settings.write_text(new, encoding="utf-8")
    os.replace(tmp_settings, settings)
    out(f"backed up {settings} -> {backup.name}; added BG3AI ({info['UUID']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install the BG3AI mod as a pak for the Script Extender.")
    ap.add_argument("--larian-dir", help="the game's Larian folder (holds Mods/ and PlayerProfiles/)")
    ap.add_argument("--pak", type=Path, help="install this pak instead of building mod/")
    ap.add_argument("--dry-run", action="store_true", help="print what would change, write nothing")
    a = ap.parse_args(argv)
    try:
        return install(larian_dir(a.larian_dir), a.pak, a.dry_run)
    except (Refused, pak.PakError, ET.ParseError, OSError) as e:
        print(f"install_mod: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
