"""The doctor's Windows section (bg3harness.doctor runs it instead of the Linux-only screenshot-layer, input-shim
and display checks when sys.platform is win32; on Linux it is not run, so the Linux doctor is unchanged).

  win-game      bin/bg3.exe (and bg3_dx11.exe) in the game dir, and its build against the pin (Steam's buildid, or the
                pinned build when the files match its Windows fingerprint, as the run pins and the launcher decide)
  win-bg3se     bg3se's DWrite.dll, its pinned ScriptExtenderUpdaterConfig.json, EnableLuaDebugger on our port
                (the same checks the Windows launcher refuses on: bg3harness.game.winlaunch)
  win-mod       one BG3AI*.pak in the profile's Mods folder, its module in modsettings.lsx and its build record
                matching the checkout's mod/ (the launcher's check)
  win-session   this shell is on the logged-in desktop (not session 0 / ssh): the game, the capture and SendInput
                need that desktop; from ssh the launcher goes through a scheduled task
  win-capture   a monitor is attached (DXGI duplication needs one), then one screenshot of the running game window
                (bg3ai.screen_win): backend, size, time, not black
  win-checkout  the checkout's mod/ files have LF line ends, so the pak and the run's mod pin match Linux's
ffmpeg (the recording's encoder and ddagrab) is the doctor's own ffmpeg check on both OSes, not repeated here.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from bg3ai import hostos

from bg3harness import game_fingerprint
from bg3harness.doctor import Check, Ctx
from bg3harness.game import winlaunch
from bg3harness.preflight import FAIL, PASS, WARN, pinned_build


def _session_id() -> int | None:
    from bg3ai import win32

    return win32.session_id()


def _game_running() -> bool:
    return bool(hostos.windows_processes(tuple(winlaunch.GAME_NAMES)))


def _grab() -> tuple[str, int, int, float, float]:
    """(backend, width, height, ms, black fraction) of one grab of the game window."""
    from bg3ai import screen_win

    cap = screen_win.default_capture()
    t0 = time.monotonic()
    img = cap.grab()
    return cap.backend.name, img.width, img.height, (time.monotonic() - t0) * 1000, screen_win.black_fraction(img)


def _monitors() -> int | None:
    """The monitors Windows lists as present (Get-PnpDevice -PresentOnly -Class Monitor); None: unknown."""
    cmd = "@(Get-PnpDevice -PresentOnly -Class Monitor -ErrorAction SilentlyContinue).Count"
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30, check=False)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    out = p.stdout.strip()
    return int(out) if p.returncode == 0 and out.isdigit() else None


@dataclass
class WinProbe:
    """The live Windows reads (stubbed in the tests)."""

    session_id: Callable[[], int | None] = _session_id
    game_running: Callable[[], bool] = _game_running
    grab: Callable[[], tuple[str, int, int, float, float]] = _grab
    dxcam_ok: Callable[[], bool] = field(default=lambda: _importable("dxcam"))
    monitors: Callable[[], int | None] = _monitors


def _importable(mod: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(mod) is not None


def check_game(ctx: Ctx) -> Check:
    game = winlaunch.game_dir(ctx.env)
    exes = [e for e in sorted(winlaunch.GAME_NAMES) if (game / "bin" / e).is_file()]
    if winlaunch.EXES["vulkan"] not in exes:
        linux = " (bin/bg3 is the Linux build)" if (game / "bin" / "bg3").is_file() else ""
        return Check("win-game", FAIL, f"no {game / 'bin' / 'bg3.exe'}{linux}",
                     "install BG3 with Steam on Windows (or Verify integrity over a copied folder); BG3_DIR names "
                     "another game dir")  # fmt: skip
    manifest = game.parent.parent / f"appmanifest_{winlaunch.APPID}.acf"
    try:
        state: Any = ctx.steam.parse_vdf(manifest.read_text(encoding="utf-8", errors="replace")).get("AppState", {})
    except OSError:
        state = {}
    listed, want = str(state.get("buildid") or ""), pinned_build(ctx.repo)
    # the run pins' answer, which the launcher's build check (tools/ci/game_build.py) shares: Steam's buildid, or the
    # pinned build when the files match its "<build>/windows" fingerprint (a download_depot copy)
    pins = ctx.repo / "tools" / "dev" / "game_fingerprints.json"
    build, how = game_fingerprint.installed_build(want, game, listed, pins, "win32")
    by = f", build {build} by its files' fingerprint" if how == "fingerprint" else ""
    detail = f"{', '.join(exes)} in {game / 'bin'}; buildid {listed or '?'}{by} (pin {want})"
    if build != want:
        return Check("win-game", WARN, detail, "install the pinned build (docs/GAME-UPDATES.md); the launcher "
                                               "refuses another build")  # fmt: skip
    return Check("win-game", PASS, detail)


def _from_checks(name: str, c: winlaunch.Checks, ok: str, fix: str) -> list[Check]:
    if not c.errors and not c.warnings:
        return [Check(name, PASS, ok)]
    return [Check(name, FAIL, m, fix) for _, m in c.errors] + [Check(name, WARN, w, fix) for w in c.warnings]


def check_bg3se(ctx: Ctx) -> list[Check]:
    bin_dir = winlaunch.game_dir(ctx.env) / "bin"
    port = int(ctx.env.get("BG3LE_DEBUG_PORT", "9998"))
    c = winlaunch.Checks()
    winlaunch.check_extender(bin_dir, port, ctx.env, c)
    fix = ("put bg3se's DWrite.dll (BG3SE-Updater zip) in bin\\, pin it in ScriptExtenderUpdaterConfig.json "
           "(TargetResourceDigest or TargetVersion, DisableUpdates true) and set EnableLuaDebugger true, "
           "SendCrashReports false in ScriptExtenderSettings.json (docs/WINDOWS.md section 2)")  # fmt: skip
    rows = _from_checks("win-bg3se", c, f"bg3se updater, pin and Lua debugger on {port} in {bin_dir}", fix)
    # QA Q1-07: a lone DisableUpdates WARN (expected on a fresh box: section 2 adds it after bg3se's first download)
    # got the whole setup as its fix
    only = (f'add "DisableUpdates": true to {bin_dir / "ScriptExtenderUpdaterConfig.json"} once bg3se has '
            "downloaded at a first start (docs/WINDOWS.md section 2)")  # fmt: skip
    return [replace(r, fix=only) if "DisableUpdates is not true" in r.detail else r for r in rows]


def check_mod(ctx: Ctx) -> list[Check]:
    profile = hostos.profile_dir(ctx.env)
    c = winlaunch.Checks()
    winlaunch.check_mod(profile, c, ctx.repo / "mod")
    fix = "install the mod from this checkout: uv run tools/install_mod.py (docs/WINDOWS.md section 3)"
    return _from_checks("win-mod", c, f"BG3AI pak and modsettings entry in {profile}", fix)


def check_session(ctx: Ctx, probe: WinProbe) -> Check:
    sid = probe.session_id()
    ssh = bool(ctx.env.get("SSH_CONNECTION") or ctx.env.get("SSH_CLIENT"))
    if sid == 0 or ssh:
        return Check("win-session", WARN, f"this shell is not on the desktop (session {sid}, ssh {ssh})",
                     "the launcher starts the game through a scheduled task; run the bridge/agent (screenshots, "
                     "SendInput) from a terminal on the desktop or through a scheduled task")  # fmt: skip
    return Check("win-session", PASS, f"on the interactive desktop (session {sid})")


def check_capture(probe: WinProbe) -> Check:
    if not probe.dxcam_ok():
        return Check("win-capture", FAIL, "no dxcam: no screenshots (DXGI Desktop Duplication needs it)",
                     "uv sync --locked installs dxcam")  # fmt: skip
    if probe.monitors() == 0:  # Windows walk 1216: a PC with its display off or unplugged; the grab only times out
        return Check("win-capture", FAIL, "no monitor attached: DXGI duplication gets no frames (screenshots and the "
                     "recording)", "turn the display on or use a dummy plug, then rerun the doctor")  # fmt: skip
    if not probe.game_running():
        return Check("win-capture", WARN, "the game is not running: capture not tried",
                     "start the game (winlaunch) and rerun the doctor")  # fmt: skip
    try:
        backend, w, h, ms, black = probe.grab()
    except Exception as e:
        return Check("win-capture", FAIL, f"grab failed: {e}", "see bg3ai.screen_win (window visible, not minimized)")
    detail = f"{backend} {w}x{h} in {ms:.0f} ms, {black:.0%} black"
    if black > 0.98:
        fix = "the grab shows the screen: bring the game window to the front, uncovered, not minimized"
        return Check("win-capture", FAIL, f"black frame: {detail}", fix)
    return Check("win-capture", PASS, detail)


def check_checkout(ctx: Ctx) -> Check:
    """QA Q1-09 (2026-12-04): a clone made before the repo had .gitattributes keeps CRLF files after a checkout or a
    pull (1479 there, mod/ included), so the mod's digest differs from Linux's and nothing said so. Every file in
    mod/ is LF text in the repo (git ls-files --eol: i/lf)."""
    mod = ctx.repo / "mod"
    files = (p for p in mod.rglob("*") if p.is_file())
    crlf = sorted(p.relative_to(ctx.repo).as_posix() for p in files if b"\r\n" in p.read_bytes())
    if not crlf:
        return Check("win-checkout", PASS, f"{mod}: LF line ends (the same mod digest as on Linux)")
    fix = ("clone the repo again (git ls-files --eol | Select-String w/crlf lists the files), then rebuild the pak "
           "with tools/install_mod.py")  # fmt: skip
    detail = f"{len(crlf)} file(s) in mod/ have CRLF line ends (e.g. {crlf[0]}): the mod digest differs from Linux's"
    return Check("win-checkout", WARN, detail, fix)


def windows_checks(ctx: Ctx, probe: WinProbe | None = None) -> list[Check]:
    probe = probe or WinProbe()
    out: list[Check] = []
    steps: list[tuple[str, Callable[[], Check | list[Check]]]] = [
        ("win-game", lambda: check_game(ctx)),
        ("win-bg3se", lambda: check_bg3se(ctx)),
        ("win-mod", lambda: check_mod(ctx)),
        ("win-session", lambda: check_session(ctx, probe)),
        ("win-capture", lambda: check_capture(probe)),
        ("win-checkout", lambda: check_checkout(ctx)),
    ]
    for name, step in steps:
        try:
            got = step()
        except Exception as e:  # one broken check must not hide the others
            got = Check(name, FAIL, f"check crashed: {e!r}", "a bug in bg3harness.doctor_windows: report it")
        out += got if isinstance(got, list) else [got]
    return out
