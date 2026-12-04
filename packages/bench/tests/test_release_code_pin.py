# pyright: basic
"""The checkout's code is the code the shipped release pins (QA Q7: a public change to a CODE_TREE path makes every
run of the suite fail validation, since submitters clone main). Cheap and unmarked, unlike
test_submission_release's integration test, which rebuilds the whole release."""

from __future__ import annotations

import json

import pytest
from bg3harness import pins as harness_pins

from bg3bench import suite
from bg3bench.submission import release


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
