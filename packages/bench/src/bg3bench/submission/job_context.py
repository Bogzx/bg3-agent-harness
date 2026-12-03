"""The validation job's outside data as a validate.Context, from `python -m bg3bench.submission.validate`'s flags:
--video-duration-s (E02), --reference (X07) and --near-copy-index (D02). The file formats are
bg3bench.submission.lookups'.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from bg3bench.submission import lookups
from bg3bench.submission.validate import Context

Json = dict[str, Any]


def cli_context(duration_s: float | None, reference: Path | None, near_copy_index: Path | None) -> Context:
    """The Context the job's flags give: E02's duration (YouTube's, for the bundle's one video), X07's reference and
    D02's index (lookups). What isn't given stays None, so its check reports null. ValueError naming a bad file."""

    def load(path: Path | None, make: Callable[[Json], Any]) -> Any:
        if path is None:
            return None
        try:
            return make(lookups.read_json(path))
        except ValueError as e:
            raise ValueError(f"{path}: {e}") from None

    if duration_s is not None and not 0 <= duration_s < float("inf"):
        raise ValueError(f"--video-duration-s {duration_s} is not a duration")
    ref = load(reference, lookups.reference_lookup)
    near = load(near_copy_index, lookups.near_copy_lookup)
    return Context(
        near_copy=near,
        reference=ref,
        duration=None if duration_s is None else (lambda _vid: duration_s),
    )
