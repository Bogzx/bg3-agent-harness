"""P02 (the run's pins against the release's: Linux's pins, or for another platform such as Windows with bg3se the
release's platform_pins) and P03 (that platform's parity)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bg3bench import pins as bpins
from bg3bench import suite
from bg3bench.submission.release import CODE_PIN

if TYPE_CHECKING:
    from bg3bench.submission.validate import Release

Json = dict[str, Any]
Outcome = tuple[bool | None, str]

PLATFORM_NAMES = {"windows": "Windows"}


def platform(man: Json) -> Json:
    """The run's pins.platform (a manifest without it: Linux with bg3le)."""
    return bpins.platform_of(man.get("pins"))


def p02_pins(man: Json, release: Release) -> Outcome:
    pins: Json = man.get("pins") or {}
    osn = platform(man).get("os")
    if osn != "linux":
        return p02_platform(man, release, osn)
    bg3le: Json = pins.get("bg3le") or {}
    mod: Json = pins.get("mod") or {}
    repo: Json = pins.get("repo") or {}
    got: dict[str, Any] = {
        "game_build": pins.get("game_build"),
        "bg3le_sha256": bg3le.get("sha256"),
        "mod_sha1": mod.get("sha1"),
    }
    missing = [k for k, v in got.items() if v is None]
    if missing:
        return False, f"missing pins: {', '.join(missing)}"
    # suite.json `mod` lists the mod a suite's runs may cite besides its pin, each with its exception
    wrong = [
        k
        for k, v in got.items()
        if v != release.pins.get(k) and not (k == "mod_sha1" and v in suite.mod_exceptions(release.suite))
    ]
    if wrong:
        # QA Q2-09: both values, so a game update shows as one (hashes cut to 8 characters)
        said = [f"{k} (this run {str(got[k])[:8]}, the suite {str(release.pins.get(k))[:8]})" for k in wrong]
        return False, f"pins differ from the release: {'; '.join(said)}"
    if repo.get("dirty") is not False:
        return False, "the repo was dirty (or not recorded)"
    return code_check(repo.get(CODE_PIN), release.pins.get(CODE_PIN), release)


def code_check(code: Any, want: Any, release: Release) -> Outcome:
    """The run's repo.code_sha1 against the release's code pin for its platform. Releases before bench-v0.10 have no
    code pin; suite.json `code` lists the code a suite's runs may cite besides it, on any platform, each with its
    exception (suite.code_exceptions)."""
    if want and code != want and code not in suite.code_exceptions(release.suite):
        return False, f"the code differs from the release's (repo.code_sha1 {code})"
    return True, ""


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
    return code_check(repo.get(CODE_PIN), want.get(CODE_PIN), release)


def p03_parity(man: Json, release: Release) -> Outcome:
    """A run on another platform than Linux counts like Linux's once the release says the platform passed the parity
    test; until then it is listed with the parity_unchecked flag."""
    osn = str(platform(man).get("os"))
    name = PLATFORM_NAMES.get(osn, osn)
    want: Json = (release.platform_pins or {}).get(osn) or {}
    if want.get("parity") == "verified":
        return True, ""
    return False, f"{name} runs of {release.suite} are not parity-checked yet: listed, marked not verified"
