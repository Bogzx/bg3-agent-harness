#!/usr/bin/env python3
"""Move the game build pin to an installed build: the part of docs/GAME-UPDATES.md "When a new build comes out" step 8
that can be read off the install. Prints what it would change (a diff) and what is left for a person; --write applies
it. Offline: it reads the game dir, Steam's appmanifest and this repo, never Steam or the network.

    python3 tools/dev/pin_move.py --game DIR [--manifest ACF] [--platform linux|windows] [--write]
    python3 tools/dev/pin_move.py --game DIR --json > values.json   # on the machine that has the game
    python3 tools/dev/pin_move.py --values FILE [--write]           # anywhere, from that output

From the install it takes the buildid (AppState.buildid; refused unless the install is fully installed and idle:
StateFlags 4, no update pending, the byte counters done, no beta branch), the game version (the first "4.x.y.z" literal
in the executable whose last part is over 100000, the scan bg3le does at start; bg3le shows 4.1.1.7854485 as
v4.78.54.485), the file fingerprint (bg3harness.game_fingerprint make) and the depots with their manifest ids and sizes
(AppState.InstalledDepots). --values reads the same values back from --json's output, or from the first ```json block of
a Markdown file.

It writes: WANT_BUILD in tools/dev/first_launch.sh (every mention of the old buildid in that file), PINNED_BUILD in
bg3harness/preflight.py, the fingerprint under its pin_key in tools/dev/game_fingerprints.json, the build's rows in
GAME-UPDATES.md's depot table (Linux only; the release name cell is left as a TODO- marker), and in the docs that name
the build the markers for bg3le's version string and the fingerprint. It refuses, and writes nothing, when a value can't
be derived or contradicts one already recorded: another fingerprint, other manifest ids or another game version for the
same build, files or a game version already recorded as another build's, a build older than the pin or than the depot
table's newest, or a --values fingerprint that isn't the set `make` takes.
It never touches a release file: bench releases are built by bg3bench.submission.release (the command is printed).
--write writes every file to a temporary one beside it first, then renames them all, so a write that fails leaves the
repo as it was. A second run finds nothing to change. Exit 0: done (or nothing to do), 1: refused, 64: bad arguments.
"""

from __future__ import annotations

import argparse
import difflib
import json
import mmap
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
for _src in ("bridge/src", "packages/harness/src"):  # steam_paths imports bg3ai.hostos (stdlib only)
    if str(ROOT / _src) not in sys.path:
        sys.path.insert(0, str(ROOT / _src))
from bg3harness import game_fingerprint, steam_paths  # noqa: E402

PIN_FILE = "tools/dev/first_launch.sh"
PREFLIGHT = "packages/harness/src/bg3harness/preflight.py"
FINGERPRINTS = "tools/dev/game_fingerprints.json"
GAME_UPDATES = "docs/GAME-UPDATES.md"
RELEASES = "packages/bench/releases"
# The docs that name the pinned build (GAME-UPDATES.md "Where the pin lives", and the release notes).
DOCS = (
    "README.md",
    "CHANGELOG.md",
    "docs/SETUP.md",
    "docs/BENCHMARK.md",
    "docs/HUMAN-BASELINE.md",
    "docs/WINDOWS.md",
    "docs/QUICKSTART.md",
    GAME_UPDATES,
    "runner/README.md",
    "packages/bench/docs/SUBMIT.md",
)
PLATFORMS = {"linux": "linux", "windows": "win32"}  # --platform -> sys.platform's name (game_fingerprint takes that)
STATE_UPDATE_REQUIRED = 2  # EAppState bit (tools/ci/game_build.py)
STATE_FULLY_INSTALLED = "4"  # StateFlags of an install with every file in place and nothing pending or running
TABLE_HEAD = "| buildid | game version | depot | manifest id | size |"
VERSION = re.compile(rb"4\.(\d{1,9})\.(\d{1,9})\.(\d{1,10})")
MARKER = re.compile("TODO" + r"-[A-Z][A-Z0-9-]*")  # split so this file holds no marker (tools/ci/test_no_todo_markers)
BG3LE_VERSION_MARKER = "TODO" + "-BG3LE-VERSION"
FINGERPRINT_MARKER = "TODO" + "-FINGERPRINT"
RELEASE_NAME_MARKER = "TODO" + "-RELEASE-NAME"
DONE, REFUSED, USAGE = 0, 1, 64


@dataclass(frozen=True)
class Values:
    build: str
    platform: str  # linux / windows
    version: str  # the public one, 4.1.1.7854485
    fingerprint: dict[str, Any]
    depots: dict[str, dict[str, str]]  # {depot: {"manifest", "size"}}

    def as_json(self) -> dict[str, Any]:
        return {"buildid": self.build, "platform": self.platform, "version": self.version,
                "bg3le_version": bg3le_version(self.version), "depots": self.depots,
                "fingerprint": self.fingerprint}  # fmt: skip


@dataclass
class Plan:
    texts: dict[str, str] = field(default_factory=lambda: {})  # repo-relative path -> its text after the move
    what: list[str] = field(default_factory=lambda: [])
    refused: list[str] = field(default_factory=lambda: [])
    person: list[str] = field(default_factory=lambda: [])


def bg3le_version(version: str) -> str:
    """bg3le's form of a game version (third_party/bg3le src/ext_libs.cpp game_version_text): v4.76.31.656 for
    4.1.1.7631656."""
    major, packed = version.split(".")[0], int(version.split(".")[3])
    return f"v{major}.{packed // 100000}.{packed // 1000 % 100}.{packed % 1000}"


def exe_version(exe: Path) -> str | None:
    """The first 4.x.y.z literal in the executable whose last part is over 100000 (bg3le's scan), else None."""
    with exe.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        for hit in VERSION.finditer(cast(Any, m)):
            if int(hit.group(3)) > 100000:
                return hit.group(0).decode()
    return None


def size_text(size: int) -> str:
    """The depot table's size cell: 573 B, 334 MB, 155.0 GB (decimal units, as recorded so far)."""
    if size < 1000:
        return f"{size} B"
    return f"{round(size / 1e6)} MB" if size < 1e9 else f"{size / 1e9:.1f} GB"


def from_install(game: Path, manifest: Path, platform: str) -> tuple[Values | None, list[str]]:
    """The values of the build installed in game, or None and why not."""
    try:
        vdf: dict[str, Any] = steam_paths.parse_vdf(manifest.read_text(encoding="utf-8", errors="replace"))  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    except OSError as e:
        return None, [f"can't read the appmanifest {manifest}: {e.strerror}"]
    state = cast(dict[str, Any], vdf.get("AppState") if isinstance(vdf.get("AppState"), dict) else {})
    build = str(state.get("buildid", "") or "")
    refused: list[str] = []
    if not build.isdigit():
        refused.append(f"no buildid in {manifest}")
    target = str(state.get("TargetBuildID", "") or "")
    flags = str(state.get("StateFlags", "0") or "0")
    if (int(flags) if flags.isdigit() else 0) & STATE_UPDATE_REQUIRED or target not in ("", "0", build):
        refused.append(f"Steam has an update pending (StateFlags {flags}, TargetBuildID {target}): the files may not "
                       f"be build {build}'s; let it finish or take Steam offline, then run again")  # fmt: skip
    # missing or corrupt files, a paused or started update: first_launch.sh's install step refuses them too
    elif flags != STATE_FULLY_INSTALLED:
        refused.append(f"Steam's install is not fully installed and idle (StateFlags {flags}, not 4): the files may "
                       "not be the build's; let Steam finish or verify the files, then run again")  # fmt: skip
    for done, total, what in (("BytesDownloaded", "BytesToDownload", "downloaded"),
                              ("BytesStaged", "BytesToStage", "staged")):  # fmt: skip
        have, want = str(state.get(done, "0") or "0"), str(state.get(total, "0") or "0")
        if have != want and want != "0":
            refused.append(f"Steam has {what} {have} of {want} bytes ({done}, {total}): let it finish, then run again")
    for conf in ("UserConfig", "MountedConfig"):  # a Steam beta's buildid isn't the public build (H17)
        c = state.get(conf)
        beta = str(cast(dict[str, Any], c).get("BetaKey", "") or "") if isinstance(c, dict) else ""
        if beta:
            refused.append(f"the install is on Steam's beta branch {beta!r} ({conf}.BetaKey): pin only the public "
                           "build; leave the beta in Steam > BG3 > Properties > Betas, then run again")  # fmt: skip
    got = state.get("InstalledDepots")
    depots: dict[str, dict[str, str]] = {}
    for d, v in cast(dict[str, Any], got if isinstance(got, dict) else {}).items():
        v = cast(dict[str, Any], v if isinstance(v, dict) else {})
        depots[d] = {"manifest": str(v.get("manifest", "")), "size": str(v.get("size", ""))}
    refused += depot_problems(depots, str(manifest))
    exe = game / game_fingerprint.exe_for(PLATFORMS[platform])
    version = None
    try:
        version = exe_version(exe)
        if version is None:
            refused.append(f"no 4.x.y.z game version string in {exe}")
        fp = game_fingerprint.make(game, game_fingerprint.default_files(game, PLATFORMS[platform]))
    except (OSError, ValueError) as e:
        return None, [*refused, f"can't read {getattr(e, 'filename', None) or exe}: {e}"]
    if refused or version is None:
        return None, refused
    return Values(build, platform, version, fp, depots), []


def depot_problems(depots: dict[str, dict[str, str]], where: str) -> list[str]:
    if not depots:
        return [f"no InstalledDepots in {where}"]
    return [f"depot {d} in {where} has no manifest id or no size" for d, v in depots.items()
            if not (d.isdigit() and v.get("manifest", "").isdigit() and v.get("size", "").isdigit())]  # fmt: skip


def from_file(path: Path) -> tuple[Values | None, list[str]]:
    """The values in a --json output, or in the first ```json block of a Markdown file."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return None, [f"can't read {path}: {e}"]
    block = re.search(r"^```json\s*\n(.*?)^```", text, re.MULTILINE | re.DOTALL)
    try:
        data = json.loads(text if not block or text.lstrip().startswith("{") else block.group(1))
    except ValueError as e:
        return None, [f"{path} holds no values JSON (--json's output, or a ```json block): {e}"]
    if not isinstance(data, dict):
        return None, [f"{path}'s values are not a JSON object"]
    d = cast(dict[str, Any], data)
    build, platform, version = str(d.get("buildid", "")), str(d.get("platform", "")), str(d.get("version", ""))
    fp = cast(dict[str, Any], d.get("fingerprint") if isinstance(d.get("fingerprint"), dict) else {})
    got = cast(dict[str, Any], d.get("depots") if isinstance(d.get("depots"), dict) else {})
    depots = {str(k): {"manifest": str(x.get("manifest", "")), "size": str(x.get("size", ""))}
              for k, x in got.items() if isinstance(x, dict)}  # fmt: skip
    refused: list[str] = []
    if not build.isdigit():
        refused.append(f"no buildid in {path}")
    if platform not in PLATFORMS:
        refused.append(f"platform {platform!r} in {path} is not one of {', '.join(PLATFORMS)}")
    m = VERSION.fullmatch(version.encode())
    if not m or int(m.group(3)) <= 100000:
        refused.append(f"version {version!r} in {path} is not a game version (4.x.y.z, the last part over 100000)")
    elif "bg3le_version" in d and d["bg3le_version"] != bg3le_version(version):
        refused.append(f"bg3le_version {d['bg3le_version']} in {path} is not {version}'s ({bg3le_version(version)})")
    files = cast(list[dict[str, Any]], fp.get("files") or [])
    if not files or game_fingerprint.digest(files) != fp.get("sha256"):
        refused.append(f"the fingerprint in {path} is missing or malformed (its sha256 isn't its files' digest)")
    elif platform in PLATFORMS and game_fingerprint.exe_for(PLATFORMS[platform]) not in {f["path"] for f in files}:
        refused.append(f"the fingerprint in {path} has no {game_fingerprint.exe_for(PLATFORMS[platform])}")
    elif platform in PLATFORMS and (odd := fingerprint_problem({f["path"] for f in files}, PLATFORMS[platform])):
        refused.append(f"the fingerprint in {path} isn't one the tool makes (the executable, the main data paks and "
                       f"every Patch*.pak): {odd}")  # fmt: skip
    refused += depot_problems(depots, str(path)) if len(depots) == len(got) else [f"a depot in {path} is not an object"]
    if refused:
        return None, refused
    return Values(build, platform, version, fp, depots), []


def fingerprint_problem(paths: set[str], platform: str) -> str:
    """What makes a fingerprint's paths other than game_fingerprint.default_files' set ("": nothing)."""
    lacks = sorted(set(game_fingerprint.DATA_PAKS) - paths)
    other = sorted(p for p in paths - {game_fingerprint.exe_for(platform), *game_fingerprint.DATA_PAKS}
                   if not re.fullmatch(r"Data/Patch[^/]*\.pak", p))  # fmt: skip
    return "; ".join([*([f"no {', '.join(lacks)}"] if lacks else []), *([f"other files {', '.join(other)}"] if other
                                                                         else [])])  # fmt: skip


def recorded_as(pins: dict[str, Any], sha256: str, key: str) -> list[str]:
    """The keys other than `key` whose fingerprint has this sha256."""
    return [k for k, fp in pins.items() if k != key and isinstance(fp, dict) and cast(Any, fp).get("sha256") == sha256]


def depot_table(text: str) -> tuple[int, int, dict[str, tuple[str, dict[str, str]]], list[str]] | None:
    """(first row's line index, end line index, {build: (version cell, {depot: manifest})}, builds in order) of
    GAME-UPDATES.md's depot table, or None."""
    lines = text.split("\n")
    try:
        head = lines.index(TABLE_HEAD)
    except ValueError:
        return None
    start = end = head + 2
    builds: dict[str, tuple[str, dict[str, str]]] = {}
    order: list[str] = []
    cur = ""
    while end < len(lines) and lines[end].startswith("|"):
        cells = [c.strip() for c in lines[end].strip("|").split("|")]
        if cells[0]:
            cur = cells[0]
            order.append(cur)
            builds[cur] = (cells[1], {})
        if cur and len(cells) >= 4:
            builds[cur][1][cells[2]] = cells[3]
        end += 1
    return start, end, builds, order


def plan(repo: Path, v: Values) -> Plan:
    p = Plan()

    def text(rel: str) -> str | None:
        if rel not in p.texts:
            try:
                p.texts[rel] = (repo / rel).read_text(encoding="utf-8")
            except OSError:
                return None
        return p.texts[rel]

    pin_text = text(PIN_FILE) or ""
    m = re.search(r"^WANT_BUILD=(\d+)\s*$", pin_text, re.MULTILINE)
    old = m.group(1) if m else ""
    if not m:
        p.refused.append(f"no WANT_BUILD=<digits> line in {PIN_FILE}")
    elif int(v.build) < int(old):  # Steam buildids only grow
        p.refused.append(f"build {v.build} is older than the pinned {old}: the pin never moves back (a stale values "
                         "file, or an install still on the old build)")  # fmt: skip
    elif old != v.build:
        n = len(re.findall(rf"\b{old}\b", pin_text))
        p.texts[PIN_FILE] = re.sub(rf"\b{old}\b", v.build, pin_text)
        p.what.append(f"{PIN_FILE}: WANT_BUILD {old} -> {v.build} ({n} mentions of {old})")

    pre = text(PREFLIGHT) or ""
    m = re.search(r'^PINNED_BUILD = "(\d+)"', pre, re.MULTILINE)
    if not m:
        p.refused.append(f'no PINNED_BUILD = "<digits>" line in {PREFLIGHT}')
    elif m.group(1) != v.build:
        p.texts[PREFLIGHT] = pre[: m.start(1)] + v.build + pre[m.end(1) :]
        p.what.append(f"{PREFLIGHT}: PINNED_BUILD {m.group(1)} -> {v.build}")

    key = game_fingerprint.pin_key(v.build, PLATFORMS[v.platform])
    try:
        pins = cast(dict[str, Any], json.loads(text(FINGERPRINTS) or "{}"))
    except ValueError:
        pins = None
        p.refused.append(f"{FINGERPRINTS} is not JSON")
    if pins is not None and game_fingerprint.placeholder(pins.get(key)):  # its value comes with this install's
        pins = {k: x for k, x in pins.items() if k != key}
    if pins is not None and pins.get(key) not in (None, v.fingerprint):
        had, got = str(pins[key].get("sha256"))[:16], v.fingerprint["sha256"][:16]
        p.refused.append(f"{FINGERPRINTS} already has another fingerprint for {key} (sha256 {had}, this install's "
                         f"{got}): a person checks which copy is the build before either is used")  # fmt: skip
    elif pins is not None and (same := recorded_as(pins, v.fingerprint["sha256"], key)):
        p.refused.append(f"{FINGERPRINTS} already records these files as {same[0]}'s: the install holds that "
                         f"build's files, not {v.build}'s (a kept copy of the old folder with the new "
                         "appmanifest?)")  # fmt: skip
    elif pins is not None and key not in pins:
        p.texts[FINGERPRINTS] = json.dumps({**pins, key: v.fingerprint}, indent=1) + "\n"
        p.what.append(f"{FINGERPRINTS}: the fingerprint of {key} ({v.fingerprint['sha256'][:16]})")

    prev = old if old and old != v.build else ""
    prev_version = ""
    table = depot_table(text(GAME_UPDATES) or "")
    if table is None:
        p.refused.append(f"no depot table ({TABLE_HEAD}) in {GAME_UPDATES}")
    else:
        _, end, builds, order = table
        if not prev and v.build in order and order.index(v.build) > 0:
            prev = order[order.index(v.build) - 1]  # a second run: the pin already moved
        manifests = {d: x["manifest"] for d, x in v.depots.items()}
        recorded = builds[v.build][0].split()[:1] if v.build in builds else []
        others = [b for b, (cell, _) in builds.items() if b != v.build and cell.split()[:1] == [v.version]]
        if later := [b for b in order if b.isdigit() and int(b) > int(v.build)]:
            p.refused.append(f"{GAME_UPDATES}'s depot table records a later build than {v.build} ({later[-1]}): the "
                             "pin moves only to the newest build")  # fmt: skip
        if recorded and recorded != [v.version]:
            p.refused.append(f"{GAME_UPDATES}'s depot table records {v.build} as game version {recorded[0]}, not "
                             f"{v.version}: a person checks which is right")  # fmt: skip
        if others:
            p.refused.append(f"game version {v.version} is {others[0]}'s in the depot table, not {v.build}'s: the "
                             "files are that build's")  # fmt: skip
        if v.platform != "linux":
            p.person.append(f"the Windows depots of {v.build} ({manifests}): the table is the Linux build's; record "
                            "them in GAME-UPDATES.md's Windows section")  # fmt: skip
        elif v.build in builds and builds[v.build][1] != manifests:
            p.refused.append(f"{GAME_UPDATES}'s depot table names another depot set for {v.build} "
                             f"({builds[v.build][1]}) than this install ({manifests}): other manifest ids, or another "
                             "language's depots; a person checks which is right")  # fmt: skip
        elif v.build not in builds:
            first = f"{v.build} | {v.version} ({bg3le_version(v.version)} in bg3le, {RELEASE_NAME_MARKER})"
            rows = [f"| {first if i == 0 else '|'} | {d} | {v.depots[d]['manifest']} | "
                    f"{size_text(int(v.depots[d]['size']))} |"
                    for i, d in enumerate(sorted(v.depots, key=int))]  # fmt: skip
            lines = p.texts[GAME_UPDATES].split("\n")
            p.texts[GAME_UPDATES] = "\n".join([*lines[:end], *rows, *lines[end:]])
            p.what.append(f"{GAME_UPDATES}: {len(rows)} depot table rows for {v.build}")
        prev_version = builds[prev][0].split()[0] if prev in builds and builds[prev][0] else ""

    fills = {BG3LE_VERSION_MARKER: bg3le_version(v.version)}
    if v.platform == "linux":
        fills[FINGERPRINT_MARKER] = f"fingerprint {v.fingerprint['sha256'][:16]}"
    for rel in DOCS:
        t = text(rel)
        if t is None:
            continue
        for marker, value in fills.items():
            if marker in t:
                p.what.append(f"{rel}: {marker} -> {value} ({t.count(marker)}x)")
                t = t.replace(marker, value)
        p.texts[rel] = t
    left_for_person(repo, p, v, prev, prev_version)
    return p


def left_for_person(repo: Path, p: Plan, v: Values, prev: str, prev_version: str) -> None:
    for rel in DOCS:
        t = p.texts.get(rel)
        if t is None:
            continue
        for n, line in enumerate(t.split("\n"), 1):
            names_prev = (prev and re.search(rf"\b{prev}\b", line)) or (prev_version and prev_version in line)
            if names_prev and rel != "CHANGELOG.md" and not line.startswith("|"):
                p.person.append(f"{rel}:{n} names the old build ({prev}): update it, or keep it as history: "
                                f"{line.strip()[:100]}")  # fmt: skip
            p.person += [f"{rel}:{n} has {mk}: fill it in" for mk in MARKER.findall(line)]
    for rel in (PREFLIGHT, FINGERPRINTS):
        if p.texts.get(rel) not in (None, _read(repo / rel)):
            p.person.append(f"{rel} is in the code digest (pins.CODE_TREE): after --write the code_sha1 of every "
                            "release on this build moves, so rebuild them at the final HEAD")  # fmt: skip
    current = []
    for rf in sorted((repo / RELEASES).glob("*.json")):
        try:
            pins = cast(dict[str, Any], json.loads(rf.read_text(encoding="utf-8")).get("pins") or {})
        except (OSError, ValueError, AttributeError):
            continue
        if str(pins.get("game_build")) == v.build:
            current.append(rf.name)
            p.person += [f"{RELEASES}/{rf.name}: pins.{k} is {x}: rebuild the release once the live checks give it"
                         for k, x in pins.items() if MARKER.fullmatch(str(x))]  # fmt: skip
    if not current:
        p.person.append(f"no release in {RELEASES} pins game_build {v.build}: a new bench-v release, at the final "
                        "HEAD: uv run --project packages/bench python -m bg3bench.submission.release --suite "
                        f"<bench-vX.Y> --game-build {v.build} --bg3le-sha256 <step 3's libbg3le.so> --mod-sha1 <the "
                        "mod's> --condition rules --tickets")  # fmt: skip
    p.person += [
        f"the release name of {v.build} (Patch N Hotfix M, from the patch notes): the depot row and the docs above",
        "GAME-UPDATES.md step 3: tools/dev/first_launch.sh -- --continue on the new build, no 'WARNING: resolve:' "
        "line in bg3le's log (else bg3le's patches change, and patches/bg3le-prebuilt.toml with them)",
        "GAME-UPDATES.md step 4: python3 tools/dev/acceptance.py --check, bash tools/ci/lua_suites.sh, the offline "
        "suite, then the live python3 tools/dev/acceptance.py (without its saves: the substitute check, named at the "
        "top of that page, the CHANGELOG and the release notes)",
        "GAME-UPDATES.md steps 5-7 (fixtures, stress matrix, start saves), or the owner's decision to leave them out, "
        "named at the top of that page, in the CHANGELOG and in the release notes",
        "python3 tools/ci/game_build.py --game <the install> exits 0 after --write",
    ]
    if v.platform == "linux":
        p.person.append(f"Windows: {v.build}/windows's fingerprint (this tool with --platform windows on a Windows "
                        "install) and the release's Windows pins (python -m bg3harness.windows_pins)")  # fmt: skip


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def write_all(repo: Path, texts: dict[str, str]) -> None:
    """Every file to a temporary one beside it (LF newlines on every platform), then each renamed over its file: a
    write that fails removes the temporary ones and leaves the repo as it was."""
    tmps: list[Path] = []
    try:
        for rel, t in texts.items():
            tmp = repo / f"{rel}.pin_move.tmp"
            tmps.append(tmp)
            tmp.write_text(t, encoding="utf-8", newline="\n")
    except OSError:
        for tmp in tmps:
            tmp.unlink(missing_ok=True)
        raise
    for (rel, _), tmp in zip(texts.items(), tmps, strict=True):
        tmp.replace(repo / rel)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="pin_move.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--game", type=Path, help="the installed game dir (the one holding bin/ and Data/)")
    src.add_argument("--values", type=Path, help="a file with --json's output (or a Markdown file with it in ```json)")
    ap.add_argument("--manifest", type=Path, help="appmanifest_1086940.acf (default: two levels above --game)")
    ap.add_argument("--platform", choices=sorted(PLATFORMS), default="windows" if sys.platform == "win32" else "linux")
    ap.add_argument("--json", action="store_true", help="print the install's values as JSON and stop")
    ap.add_argument("--write", action="store_true", help="apply the changes (default: print them)")
    ap.add_argument("--repo", type=Path, default=ROOT, help=argparse.SUPPRESS)
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return USAGE if e.code else DONE
    if a.json and a.values:
        ap.print_usage(sys.stderr)
        return USAGE
    if a.game:
        game = cast(Path, a.game)
        manifest = cast(Path | None, a.manifest) or game.parent.parent / "appmanifest_1086940.acf"
        values, why = from_install(game, manifest, cast(str, a.platform))
    else:
        values, why = from_file(cast(Path, a.values))
    if values is None:
        print("refused, nothing written:\n" + "\n".join(f"- {w}" for w in why), file=sys.stderr)
        return REFUSED
    if a.json:
        print(json.dumps(values.as_json(), indent=1))
        return DONE
    repo = cast(Path, a.repo)
    p = plan(repo, values)
    print(f"build {values.build} ({values.platform}): game version {values.version}, bg3le "
          f"{bg3le_version(values.version)}, fingerprint {values.fingerprint['sha256'][:16]}")  # fmt: skip
    if p.refused:
        print("refused, nothing written:\n" + "\n".join(f"- {w}" for w in p.refused), file=sys.stderr)
        return REFUSED
    changed = {rel: t for rel, t in p.texts.items() if t != (repo / rel).read_text(encoding="utf-8")}
    for rel, t in changed.items():
        old = (repo / rel).read_text(encoding="utf-8").splitlines(keepends=True)
        sys.stdout.writelines(difflib.unified_diff(old, t.splitlines(keepends=True), f"a/{rel}", f"b/{rel}", n=0))
    if a.write and changed:
        try:
            write_all(repo, changed)
        except OSError as e:
            print(f"refused, nothing written: can't write {e.filename}: {e.strerror}", file=sys.stderr)
            return REFUSED
    if changed:
        print("written:" if a.write else "would change (--write applies it):", *p.what, sep="\n- ")
    else:
        print("nothing to change: the pin already names this build")
    print("left for a person:", *p.person, sep="\n- ")
    return DONE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
