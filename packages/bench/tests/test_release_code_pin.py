# pyright: basic
"""The checkout's code is the code the shipped release pins, and the pins earlier clones of the suite played stay
valid (QA Q7: submitters clone main, so a CODE_TREE change without a re-pin makes every new run fail validation, and
a re-pin without suite.json `code` makes the runs of earlier clones fail). Cheap and unmarked, unlike
test_submission_release's integration test, which rebuilds the whole release."""

from __future__ import annotations

import json

import pytest
from bg3harness import pins as harness_pins

from bg3bench import suite
from bg3bench.submission import release

# bench-v0.12's code pins before this one: from c89f3a3c until the Windows new-user fixes (main from dce90c49 to
# da97fc0e), then from those until the pinned-code fixes (main from e4fd394e to 7d9ed0f3; community-arena-v1's)
EARLIER_V012_CODES = ("d61932f9dc18c4a2435b78927f98a6460dcca1b0", "d27b20e60e4300907160d89e84d743547c568082")
# bench-v0.13's code pin before this one: its tag (d4d08e37; community-arena-v2's) and main up to 1f1a5997, until
# bench-v0.13.1 (#213's Windows game-window capture, #214's arena ending chip); then bench-v0.13.1's (its tag 0ea3bb64
# and main from 2a876140 to b96aa9ab) until bench-v0.13.2 (#220's opt-in machine guards)
EARLIER_V013_CODES = ("a07b81eac349e8c8caeab9504de3fa278b968838", "09ad270a4eb934a502764665f4b45d747db491cf")


def test_the_checkouts_code_is_the_code_the_shipped_release_pins():
    shipped = json.loads(release.default_path().read_text(encoding="utf-8"))
    code = harness_pins.code_digest(suite.PACKAGE_ROOT.parents[1])
    if code is None:
        pytest.skip("no git checkout to hash")
    pinned = {shipped["pins"]["code_sha1"], *(p["code_sha1"] for p in shipped.get("platform_pins", {}).values())}
    assert pinned == {code}, (
        f"HEAD's code ({', '.join(harness_pins.CODE_TREE)}) is {code[:8]}, {shipped['suite']} pins "
        f"{', '.join(sorted(p[:8] for p in pinned))}: leave those paths alone, or rebuild the release"
    )


def test_the_code_earlier_bench_v012_clones_played_still_counts():
    for code in EARLIER_V012_CODES:
        assert code in suite.code_exceptions("bench-v0.12"), code


def test_the_code_earlier_bench_v013_clones_played_still_counts():
    for code in EARLIER_V013_CODES:
        assert code in suite.code_exceptions("bench-v0.13"), code
