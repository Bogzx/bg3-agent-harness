#!/usr/bin/env python3
"""Finds the BG3 install (and Steam's sniper runtime) on this machine. Stdlib only, read-only.

    python3 tools/steam_paths.py game        # <library>/steamapps/common/Baldurs Gate 3
    python3 tools/steam_paths.py data        # .../Baldurs Gate 3/Data
    python3 tools/steam_paths.py sniper      # .../SteamLinuxRuntime_sniper
    python3 tools/steam_paths.py manifest    # .../steamapps/appmanifest_1086940.acf
    python3 tools/steam_paths.py buildid     # the installed buildid from that manifest
    python3 tools/steam_paths.py depots      # its InstalledDepots: one "<depot> <manifest id>" line each
    python3 tools/steam_paths.py offline     # exit 0 if Steam's last login was offline, else 3
    python3 tools/steam_paths.py launch-ok   # exit 0 if the game may launch: a Steam client runs (offline where
                                             # required), else 3
    python3 tools/steam_paths.py profile     # the game's Larian profile dir (~/.local/share/Larian Studios/Baldur's Gate 3)
    python3 tools/steam_paths.py saves       # <profile>/PlayerProfiles/Public/Savegames/Story
    python3 tools/steam_paths.py se          # <profile>/Script Extender (the mod's Ext.IO files live in BG3AI/ there)

Order, for the game: $BG3_DIR, then $BG3AI_GAME_DIR (older name), then the Steam library that
libraryfolders.vdf lists for app 1086940, then the old default ~/.local/share/Steam/steamapps/common.
The sniper runtime (app 1628350) can sit in a different library than the game: $BG3AI_SNIPER_DIR, then
libraryfolders.vdf, then next to the game. The Larian profile (saves, Script Extender files): $BG3AI_PROFILE_DIR,
else ~/.local/share/Larian Studios/Baldur's Gate 3 (where the native bg3le build keeps it; Windows:
%LOCALAPPDATA%/Larian Studios/Baldur's Gate 3); $BG3AI_SAVE_DIR and $BG3AI_SE_DIR override its two subfolders. Steam
on Windows: the registry's SteamPath, then %ProgramFiles(x86)%/Steam. The runner, launch_game.sh and the MCP server
(bg3ai/settings.py) all resolve the profile with the same function, bg3ai.hostos.profile_dir. Prints the path even when it does not exist (the caller
reports what is missing); exits 1 only for an unknown key.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath

from bg3ai import hostos

GAME_APPID = "1086940"
GAME_DIRNAME = "Baldurs Gate 3"
SNIPER_APPID = "1628350"
SNIPER_DIRNAME = "SteamLinuxRuntime_sniper"


def steam_roots(home: Path) -> list[Path]:
    """Steam install roots in the order Steam's own symlinks and common distros use (Windows: windows_steam_roots)."""
    if hostos.WINDOWS:
        roots = windows_steam_roots()
    else:
        roots = [home / ".steam/steam", home / ".steam/root", home / ".steam/debian-installation",
                 home / ".local/share/Steam", home / ".var/app/com.valvesoftware.Steam/.local/share/Steam"]
    if os.environ.get("STEAM_ROOT"):
        roots.insert(0, Path(os.environ["STEAM_ROOT"]))
    return roots


def windows_steam_roots(env: Mapping[str, str] = os.environ, registry: Callable[[], str | None] | None = None
                        ) -> list[Path]:
    """Windows: the SteamPath that Steam writes to HKCU\\Software\\Valve\\Steam, then the installer's default
    %ProgramFiles(x86)%/Steam."""
    roots: list[Path] = []
    got = (registry or registry_steam_path)()
    if got:
        roots.append(Path(got))
    default = Path(env.get("ProgramFiles(x86)") or "C:/Program Files (x86)") / "Steam"
    if default not in roots:
        roots.append(default)
    return roots


def registry_steam_path() -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value, _ = winreg.QueryValueEx(key, "SteamPath")
    except OSError:
        return None
    return value if isinstance(value, str) and value else None


def vdf_files(home: Path) -> list[Path]:
    out: list[Path] = []
    for root in steam_roots(home):
        for rel in ("config/libraryfolders.vdf", "steamapps/libraryfolders.vdf"):
            p = root / rel
            if p.is_file() and p.resolve() not in {q.resolve() for q in out}:
                out.append(p)
    return out


def parse_vdf(text: str) -> dict:
    """Minimal KeyValues (text VDF) parser: quoted keys/values and nested braces."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    stack: list[dict] = [{}]
    key = None
    for quoted, brace in tokens:
        if brace == "{":
            child: dict = {}
            stack[-1][key if key is not None else ""] = child
            stack.append(child)
            key = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        elif key is None:
            key = quoted
        else:
            stack[-1][key] = quoted.replace("\\\\", "\\")
            key = None
    return stack[0]


def libraries(home: Path) -> list[Path]:
    """Library folders from every libraryfolders.vdf found, plus the Steam roots themselves."""
    libs: list[Path] = []
    flavour = PureWindowsPath if hostos.WINDOWS else PurePosixPath  # D:\SteamLibrary on Windows, /path here
    for vdf in vdf_files(home):
        try:
            data = parse_vdf(vdf.read_text(errors="replace", encoding="utf-8"))
        except OSError:
            continue
        folders = data.get("libraryfolders") or data.get("LibraryFolders") or {}
        for v in folders.values():
            path = v.get("path") if isinstance(v, dict) else v  # old format: "1" "/path"
            if isinstance(path, str) and flavour(path).is_absolute():
                libs.append(Path(path))
    libs += [r for r in steam_roots(home) if (r / "steamapps").is_dir()]
    seen, out = set(), []
    for lib in libs:
        key = str(lib.resolve()) if lib.exists() else str(lib)
        if key not in seen:
            seen.add(key)
            out.append(lib)
    return out


def installdir(manifest: Path) -> str | None:
    try:
        return parse_vdf(manifest.read_text(encoding="utf-8", errors="replace")).get("AppState", {}).get("installdir")
    except OSError:
        return None


def find_app(appid: str, dirname: str, home: Path) -> Path | None:
    """The app's folder in the library whose appmanifest lists it, else any library holding dirname."""
    libs = libraries(home)
    for lib in libs:
        m = lib / "steamapps" / f"appmanifest_{appid}.acf"
        if m.is_file():
            return lib / "steamapps/common" / (installdir(m) or dirname)
    for lib in libs:
        if (lib / "steamapps/common" / dirname).is_dir():
            return lib / "steamapps/common" / dirname
    return None


def game_dir(env: Mapping[str, str] = os.environ, home: Path | None = None) -> Path:
    home = home or Path.home()
    for var in ("BG3_DIR", "BG3AI_GAME_DIR"):
        if env.get(var):
            return Path(env[var])
    return find_app(GAME_APPID, GAME_DIRNAME, home) or home / ".local/share/Steam/steamapps/common" / GAME_DIRNAME


def sniper_dir(env: Mapping[str, str] = os.environ, home: Path | None = None) -> Path:
    home = home or Path.home()
    if env.get("BG3AI_SNIPER_DIR"):
        return Path(env["BG3AI_SNIPER_DIR"])
    found = find_app(SNIPER_APPID, SNIPER_DIRNAME, home)
    return found or game_dir(env, home).parent / SNIPER_DIRNAME


def manifest(env: Mapping[str, str] = os.environ, home: Path | None = None) -> Path:
    return game_dir(env, home).parent.parent / f"appmanifest_{GAME_APPID}.acf"


def buildid(env: Mapping[str, str] = os.environ, home: Path | None = None) -> str:
    try:
        return parse_vdf(manifest(env, home).read_text(errors="replace", encoding="utf-8")).get("AppState", {}).get("buildid", "")
    except OSError:
        return ""


def depots(env: Mapping[str, str] = os.environ, home: Path | None = None) -> dict[str, str]:
    """{depot id: manifest id} of the installed build (docs/GAME-UPDATES.md records them per pinned build)."""
    try:
        got = parse_vdf(manifest(env, home).read_text(errors="replace", encoding="utf-8")).get("AppState", {}).get("InstalledDepots")
    except OSError:
        return {}
    return {d: v.get("manifest", "") for d, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}


SAVES_REL = Path("PlayerProfiles/Public/Savegames/Story")


def profile_dir(env: Mapping[str, str] = os.environ, home: Path | None = None) -> Path:
    """The game's Larian profile folder: $BG3AI_PROFILE_DIR, else the OS default (bg3ai.hostos.profile_dir: Linux
    ~/.local/share/Larian Studios/Baldur's Gate 3, Windows %LOCALAPPDATA%/Larian Studios/Baldur's Gate 3)."""
    return hostos.profile_dir(env, home)


def saves_dir(env: Mapping[str, str] = os.environ, home: Path | None = None) -> Path:
    """The Story save folders: $BG3AI_SAVE_DIR, else <profile>/PlayerProfiles/Public/Savegames/Story."""
    if env.get("BG3AI_SAVE_DIR"):
        return Path(env["BG3AI_SAVE_DIR"])
    return profile_dir(env, home) / SAVES_REL


def se_dir(env: Mapping[str, str] = os.environ, home: Path | None = None) -> Path:
    """Script Extender's per-profile folder (the mod's Ext.IO files are in BG3AI/): $BG3AI_SE_DIR, else
    <profile>/Script Extender."""
    if env.get("BG3AI_SE_DIR"):
        return Path(env["BG3AI_SE_DIR"])
    return profile_dir(env, home) / "Script Extender"


LOGIN_RE = re.compile(r"Start offline - (\d+)|Starting login")


def login_log(home: Path | None = None) -> Path | None:
    """The newest logs/steamui_login.txt among the Steam roots ($BG3AI_STEAM_LOGIN_LOG overrides)."""
    if os.environ.get("BG3AI_STEAM_LOGIN_LOG"):
        return Path(os.environ["BG3AI_STEAM_LOGIN_LOG"])
    found = {}
    for root in steam_roots(home or Path.home()):
        f = root / "logs" / "steamui_login.txt"
        if f.is_file():
            found[f.resolve()] = f.stat().st_mtime
    return max(found, key=found.get) if found else None


def steam_offline(home: Path | None = None) -> tuple[bool, str]:
    """(offline?, why) from the last Steam login in steamui_login.txt: 'Start offline - 1' is an offline start,
    'Starting login' (also written when Steam goes online from the menu) an online one. No log or no login
    line = not offline. Where the account is shared, Steam must stay offline so a running BG3 never kicks
    the other machine off; there (offline_required) the runner and launch_game.sh refuse to launch the game
    otherwise."""
    log = login_log(home)
    if log is None:
        return False, "no Steam logs/steamui_login.txt found"
    try:
        lines = log.read_text(errors="replace", encoding="utf-8").splitlines()
    except OSError as e:
        return False, f"can't read {log}: {e}"
    for line in reversed(lines):
        m = LOGIN_RE.search(line)
        if m:
            if m.group(1) == "1":
                return True, f"{log}: {line.strip()}"
            return False, f"last Steam login was online ({log}: {line.strip()})"
    return False, f"no login line in {log}"


def offline_marker(home: Path | None = None) -> Path:
    """This machine's "Steam must stay offline" marker: $BG3AI_CONFIG_DIR (default $XDG_CONFIG_HOME/bg3ai, else
    ~/.config/bg3ai; on Windows %LOCALAPPDATA%\\bg3ai, beside the recording encoder: QA Q1-06) /
    require-steam-offline. Its text, if any, is the reason (shown in refusals)."""
    base = os.environ.get("BG3AI_CONFIG_DIR")
    if base:
        return Path(base) / "require-steam-offline"
    if hostos.WINDOWS:
        local = os.environ.get("LOCALAPPDATA")
        root = Path(local) if local and home is None else (home or Path.home()) / "AppData" / "Local"
        return root / "bg3ai" / "require-steam-offline"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    root = Path(xdg) if xdg and home is None else (home or Path.home()) / ".config"
    return root / "bg3ai" / "require-steam-offline"


def old_offline_marker(home: Path | None = None) -> Path | None:
    """Where the Windows marker was before QA Q1-06 moved it (the Linux place, ~\\.config\\bg3ai, which the doctor's
    fix line used to name), or None off Windows and with $BG3AI_CONFIG_DIR set."""
    if not hostos.WINDOWS or os.environ.get("BG3AI_CONFIG_DIR"):
        return None
    xdg = os.environ.get("XDG_CONFIG_HOME")
    root = Path(xdg) if xdg and home is None else (home or Path.home()) / ".config"
    return root / "bg3ai" / "require-steam-offline"


def marker_in_use(home: Path | None = None) -> Path | None:
    """The marker file that is set: offline_marker(), else old_offline_marker() (a Windows machine set up before the
    move keeps its guard), else None."""
    for marker in (offline_marker(home), old_offline_marker(home)):
        if marker is not None and marker.is_file():
            return marker
    return None


def offline_required(home: Path | None = None) -> tuple[bool, str]:
    """(must Steam be offline before the game launches?, why). Off by default (RUN-11: a public user's Steam is
    online and that's fine). On for a machine that shares its Steam account with another one that plays (an online
    launch kicks the other player off), set explicitly by, first match wins:
    $BG3AI_REQUIRE_STEAM_OFFLINE=1|0; $BG3AI_ALLOW_STEAM_ONLINE=1 (the older override: off); the marker file
    marker_in_use() (on; the reason names a marker at the old Windows place and where to move it)."""
    env = os.environ.get("BG3AI_REQUIRE_STEAM_OFFLINE")
    if env in ("1", "0"):
        return env == "1", f"BG3AI_REQUIRE_STEAM_OFFLINE={env}"
    if os.environ.get("BG3AI_ALLOW_STEAM_ONLINE") == "1":
        return False, "BG3AI_ALLOW_STEAM_ONLINE=1"
    marker = marker_in_use(home)
    if marker is not None:
        try:
            note = marker.read_text(errors="replace", encoding="utf-8").strip().splitlines()
        except OSError:
            note = []
        moved = "" if marker == offline_marker(home) else f" [the old place: move it to {offline_marker(home)}]"
        return True, f"{marker}{moved}" + (f" ({note[0][:200]})" if note else "")
    return False, f"not required (no {offline_marker(home)}, no BG3AI_REQUIRE_STEAM_OFFLINE=1)"


def steam_running() -> bool:
    """A Steam client process runs (pgrep: `steam`, or the runtime's ubuntu12_32/steam, as launch_game.sh looks).
    Without one the game's libsteam_api starts Steam itself, maybe online."""
    return any(subprocess.run(["pgrep", *a], capture_output=True).returncode == 0
               for a in (["-x", "steam"], ["-f", "ubuntu12_32/steam"]))


def launch_ok() -> tuple[bool, str]:
    """(may launch_game.sh launch the game?, why): the runner's steam_ready policy (bg3harness.game.controller): a
    Steam client runs and, where offline_required, its last login was offline (live2: a stale offline login line
    with no Steam running said yes)."""
    req, req_why = offline_required()
    if req:
        ok, why = steam_offline()
        why = ("offline: " if ok else "NOT offline: ") + why + f" [required: {req_why}]"
    else:
        ok, why = True, f"Steam offline not required: {req_why}"
    if ok and not steam_running():
        return False, f"Steam isn't running ({why})"
    return ok, why


def main(argv: list[str]) -> int:
    what = argv[1] if len(argv) > 1 else "game"
    if what == "offline":
        ok, why = steam_offline()
        print(("offline: " if ok else "NOT offline: ") + why)
        return 0 if ok else 3
    if what == "launch-ok":   # launch_game.sh: 0 = launch, 3 = refuse
        ok, why = launch_ok()
        print(why)
        return 0 if ok else 3
    if what == "buildid":  # Windows walk 1216 #5: a download in progress printed buildid 0 with exit 0
        try:
            st = parse_vdf(manifest().read_text(errors="replace", encoding="utf-8")).get("AppState", {})
        except OSError:
            st = {}
        flags = st.get("StateFlags", "")
        if flags.isdigit() and (not int(flags) & 4 or int(flags) & 256):  # EAppState: fully installed, update running
            print(f"download not finished (StateFlags {flags}, buildid {st.get('buildid', '')}): let Steam finish",
                  file=sys.stderr)
            return 3
    fn = {"game": game_dir, "data": lambda: game_dir() / "Data", "sniper": sniper_dir,
          "manifest": manifest, "buildid": buildid, "profile": profile_dir, "saves": saves_dir,
          "se": se_dir, "depots": lambda: "\n".join(f"{d} {m}" for d, m in depots().items())}.get(what)
    if fn is None:
        print(f"usage: {argv[0]} game|data|sniper|manifest|buildid|depots|profile|saves|se|offline|launch-ok",
              file=sys.stderr)
        return 1
    print(fn())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
