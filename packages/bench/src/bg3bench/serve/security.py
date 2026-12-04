"""The panel's request checks and secret handling: pure functions over headers and strings, plus the token file.

The panel holds model API keys and a token that submits in the user's name, so:

- it binds 127.0.0.1 only and answers only a Host of `127.0.0.1:<port>` or `localhost:<port>` (else 421): a page on
  another name that resolves to 127.0.0.1 (DNS rebinding) sends its own name as the Host;
- every non-GET request carries the write token in `X-Panel-Token` (never a cookie, so a cross-site form has none)
  and `Content-Type: application/json` (a cross-origin page can't send that without a CORS preflight, and the panel
  sends no CORS headers at all);
- a key is shown masked (`mask`), never returned whole.
"""

from __future__ import annotations

import functools
import hmac
import os
import secrets
import stat
import subprocess
import sys
from pathlib import Path
from typing import Protocol

TOKEN_HEADER = "X-Panel-Token"
TOKEN_FILE = "panel-token"
JSON = "application/json"


class Headers(Protocol):
    def get(self, name: str, /) -> str | None: ...


def allowed_hosts(port: int) -> frozenset[str]:
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


def host_ok(host: str | None, port: int) -> bool:
    """The Host header names this panel by its loopback name and port, exactly (case-insensitive name)."""
    return host is not None and host.strip().lower() in allowed_hosts(port)


def write_refusal(headers: Headers, token: str, port: int) -> str | None:
    """Why a write is refused (None: allowed). The Host was already checked; this adds the token, the JSON
    content type and, when the browser sends one, an Origin of this panel."""
    origin = headers.get("Origin")
    if origin is not None and origin.lower() not in {f"http://{h}" for h in allowed_hosts(port)}:
        return "cross-origin write"
    sent = headers.get(TOKEN_HEADER) or ""
    if not hmac.compare_digest(sent.encode(), token.encode()):
        return f"bad or missing {TOKEN_HEADER}"
    ctype = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != JSON:
        return f"writes need Content-Type: {JSON}"
    return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


# A folder made with mode 0o700 on Windows (Python 3.13+: os.mkdir and tempfile.mkdtemp, so this module's own config
# dir and pytest's tmp_path) gives a file created in it SYSTEM, Administrators and OWNER RIGHTS as explicit entries,
# not inherited ones, so /inheritance:r leaves them (seen on GitHub's windows-latest runner, 2026-12-04)
_FOLDER_0700_SIDS = ("*S-1-5-18", "*S-1-5-32-544", "*S-1-3-4")


def write_private(path: Path, text: str) -> None:
    """Write `text` to `path` so only this user can read it, from the first byte (the file is created private, then
    renamed over). POSIX: mode 600. Windows has no POSIX modes, and a file inherits its folder's ACL, which outside the
    user profile (a config dir from $BG3BENCH_CONFIG, the repo's .env) can let other users read it: the empty file's
    ACL is set to this user alone, inheritance off and a 0o700 folder's explicit entries removed, before the text goes
    in."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    if sys.platform == "win32":
        try:
            _run(
                ["icacls", str(tmp), "/inheritance:r", "/remove:g", *_FOLDER_0700_SIDS, "/grant:r", f"*{_user_sid()}:F"]
            )
        except BaseException:
            os.close(fd)
            raise
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:  # these bytes on every OS (Windows wrote CRLF)
        f.write(text)
    os.chmod(tmp, 0o600)  # an older tmp file keeps its mode through O_TRUNC
    os.replace(tmp, path)


def _run(cmd: list[str]) -> str:
    # Windows' console tools (whoami, icacls) write the console code page: decode UTF-8 by name, errors replaced (the
    # SIDs and ACL lines are ASCII), as the harness reads tasklist and schtasks
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout


@functools.cache
def _whoami() -> list[str]:
    """This process's Windows user, [name, SID] (whoami /user's CSV: "domain\\name","S-1-5-...")."""
    return [f.strip('"') for f in _run(["whoami", "/user", "/fo", "csv", "/nh"]).strip().split(",")]


def _user_sid() -> str:
    return _whoami()[-1]


def is_private(path: Path) -> bool:
    """What write_private promises: POSIX, mode 600; Windows, an ACL whose only entries are this user's (read with
    icacls, the tool that set it: "<path> <name>:(<rights>)", one entry per line, then a blank line and a summary)."""
    if sys.platform != "win32":
        return stat.S_IMODE(path.stat().st_mode) == 0o600
    listing = _run(["icacls", str(path)]).split("\n\n")[0].replace(str(path), "", 1)
    names = [ace.strip().rsplit(":", 1)[0].lower() for ace in listing.splitlines() if ace.strip()]
    return bool(names) and set(names) == {_whoami()[0].lower()}


def issue_token(config_dir: Path) -> str:
    """A fresh write token, saved to <config_dir>/panel-token (private: write_private) for tools that call the panel."""
    token = new_token()
    write_private(config_dir / TOKEN_FILE, token + "\n")
    return token


def mask(value: str | None) -> str | None:
    """What the panel shows of a secret: None when unset, the last 4 characters of a long one, else only that it is
    set. Never more than 4 characters of it."""
    if not value:
        return None
    return f"…{value[-4:]}" if len(value) >= 16 else "set"
