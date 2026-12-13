"""Check a YouTube link before `bg3bench submit` uploads, the way the site will check it after.

YouTube's public oEmbed endpoint answers 200 with the title for a public or unlisted video that can be embedded,
401/403 for a private one or one with embedding off, 404/400 for no such video (website src/checks/youtube.ts reads
it the same way). The site's rule on that answer is validate.video_rule: the video resolves, can be embedded, and its
title holds the run id (a bench run, E01) or the ticket's video code (an arena match, R53). Only the video's URL goes
to youtube.com. Any other answer (no network, a timeout, another status, a body that isn't oEmbed JSON) means the
link could not be checked here: `submit` says so in one line and goes on, the site checks it. One try, a few seconds.

BG3BENCH_SKIP_OEMBED=1 doesn't ask YouTube (the check can't run), as the staging site's SKIP_OEMBED: for test tools
that submit a stand-in video to a local site (tests/e2e_community/run_local.py).
"""

from __future__ import annotations

import http.client
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast
from urllib import request as urlrequest
from urllib.error import HTTPError
from urllib.parse import quote

from bg3bench.submission import validate

OEMBED = "https://www.youtube.com/oembed?format=json&url="
SKIP_ENV = "BG3BENCH_SKIP_OEMBED"
TIMEOUT_S = 5.0
MAX_BYTES = 64 * 1024

Get = Callable[[str, float], tuple[int, bytes]]  # (url, timeout) -> (HTTP status, body); OSError: no answer


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    """A redirect is an answer oEmbed doesn't give: not followed (the site fetches with redirect "manual")."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_get(url: str, timeout: float) -> tuple[int, bytes]:
    """GET `url` once: (status, body). OSError when nothing answers in `timeout` seconds."""
    opener = urlrequest.build_opener(_NoRedirect)
    try:
        with opener.open(urlrequest.Request(url, headers={"Accept": "application/json"}), timeout=timeout) as r:
            return r.status, r.read(MAX_BYTES)
    except HTTPError as e:
        return e.code, b""


@dataclass(frozen=True)
class Check:
    ok: bool | None  # None: the check couldn't run
    problem: str = ""  # what is wrong (ok False), or why it couldn't run (ok None)
    fix: str = ""  # what to change on YouTube (ok False)


def check(youtube_id: str, needle: str, what: str, title: str, get: Get, environ: Mapping[str, str]) -> Check:
    """The site's rule for the video `youtube_id` (`needle`: the run id or the video code, `what` names it; `title`:
    the title `bg3bench submit` printed for it)."""
    if environ.get(SKIP_ENV) == "1":
        return Check(None, f"{SKIP_ENV}=1: YouTube wasn't asked")
    link = f"https://www.youtube.com/watch?v={youtube_id}"
    try:
        status, body = get(OEMBED + quote(link, safe=""), TIMEOUT_S)
    except (OSError, http.client.HTTPException, ValueError) as e:
        return Check(None, f"no answer from YouTube: {e}")
    ans: dict[str, Any] | None = None
    if status == 200:
        try:
            doc: Any = json.loads(body)
        except ValueError:
            doc = None
        ans = cast("dict[str, Any]", doc) if isinstance(doc, dict) else {}
        if not isinstance(ans.get("title"), str):
            return Check(None, "YouTube's answer isn't the video's oEmbed data")
    elif status not in (400, 401, 403, 404):
        return Check(None, f"YouTube answered HTTP {status}")
    ok, _ = validate.video_rule(ans, needle, what)
    if ok:
        return Check(True)
    if ans is not None:
        return Check(
            False,
            f"the video's title on YouTube is {ans['title']!r}: it doesn't contain {what} {needle}",
            f"in YouTube Studio, change the video's title to exactly: {title}",
        )
    if status in (401, 403):
        return Check(
            False,
            f"YouTube says the video {link} can't be embedded (it is private, or embedding is off)",
            "in YouTube Studio, set the video's visibility to Unlisted or Public and tick Allow embedding "
            "(Details, Show more)",
        )
    return Check(
        False,
        f"YouTube finds no public or unlisted video {link} (it doesn't exist, it is private, or it is still processing)",
        "check the link, and in YouTube Studio set the video's visibility to Unlisted or Public (a video just uploaded"
        " may need a few minutes)",
    )


def gate(
    c: Check,
    say: Callable[..., None],
    *,
    needle: str,
    send_anyway: bool,
    site_then: str,
    again: str = "run the same command again",
) -> tuple[str, str] | None:
    """Say the check's outcome; the (error, next step) that stops the upload when it failed without --send-anyway.
    `site_then`: what the site does with a video that fails it; `again`: the command to run once the video is fixed."""
    if c.ok is None:
        say(f"The video link could not be checked here ({c.problem}): going on, the site checks it.")
        return None
    if c.ok:
        say(f"YouTube: the video is there, can be embedded, and its title holds {needle}.")
        return None
    if send_anyway:
        say(f"--send-anyway: sending it although {c.problem}; {site_then}.")
        return None
    say(f"Nothing was sent: with this video {site_then}.")
    return c.problem, f"{c.fix}, then {again}"
