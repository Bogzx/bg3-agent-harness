"""P02 and P03 for a run on another platform than Linux (Windows with bg3se): the release's platform_pins."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bg3bench import pins as bpins
from bg3bench.submission.release import CODE_PIN

if TYPE_CHECKING:
    from bg3bench.submission.validate import Release

Json = dict[str, Any]
Outcome = tuple[bool | None, str]

PLATFORM_NAMES = {"windows": "Windows"}


def platform(man: Json) -> Json:
    """The run's pins.platform (a manifest without it: Linux with bg3le)."""
    return bpins.platform_of(man.get("pins"))


def p02_platform(man: Json, release: Release, osn: Any) -> Outcome:
    """P02 for a run on another platform: the release's pins for it (bg3se's digest where Linux pins bg3le's)."""
    name = PLATFORM_NAMES.get(str(osn), str(osn))
    want: Json | None = (release.platform_pins or {}).get(str(osn))
    if not want:
        return False, f"no {name} pins in {release.suite}: not a counted run"
    pins: Json = man.get("pins") or {}
    plat = platform(man)
    ext: Json = plat.get("extender") or {}
    exe: Json = plat.get("game_exe") or {}
    mod: Json = pins.get("mod") or {}
    repo: Json = pins.get("repo") or {}
    got: dict[str, Any] = {
        "game_build": pins.get("game_build"),
        "extender_digest": ext.get("digest") if ext.get("name") == "bg3se" else None,
        "mod_sha1": mod.get("sha1"),
    }
    if want.get("game_exe_sha256"):
        got["game_exe_sha256"] = exe.get("sha256")
    if missing := [k for k, v in got.items() if v is None]:
        return False, f"missing {name} pins: {', '.join(missing)}"
    if wrong := [k for k, v in got.items() if v != want.get(k)]:
        return False, f"{name} pins differ from the release: {', '.join(wrong)}"
    if repo.get("dirty") is not False:
        return False, "the repo was dirty (or not recorded)"
    if want.get(CODE_PIN) and repo.get(CODE_PIN) != want[CODE_PIN]:
        return False, f"the code differs from the release's (repo.code_sha1 {repo.get(CODE_PIN)})"
    return True, ""


def p03_parity(man: Json, release: Release) -> Outcome:
    """A run on another platform than Linux counts like Linux's once the release says the platform passed the parity
    test; until then it is listed with the parity_unchecked flag."""
    osn = str(platform(man).get("os"))
    name = PLATFORM_NAMES.get(osn, osn)
    want: Json = (release.platform_pins or {}).get(osn) or {}
    if want.get("parity") == "verified":
        return True, ""
    return False, f"{name} runs of {release.suite} are not parity-checked yet: listed, marked not verified"
