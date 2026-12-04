"""Diagnostic for #152: what icacls and whoami print on the GitHub Windows runner for a write_private file."""

import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("security", "packages/bench/src/bg3bench/serve/security.py")
security = importlib.util.module_from_spec(spec)
spec.loader.exec_module(security)


def raw(cmd):
    p = subprocess.run(cmd, capture_output=True)
    print(f"$ {cmd} -> rc {p.returncode}")
    print("  stdout bytes:", repr(p.stdout))
    print("  stderr bytes:", repr(p.stderr))


print("python", sys.version, "stdout enc", sys.stdout.encoding)
raw(["cmd", "/c", "chcp"])
raw(["whoami"])
raw(["whoami", "/user", "/fo", "csv", "/nh"])
print("_whoami():", repr(security._whoami()))
root = Path(tempfile.mkdtemp()) / "config"
f = root / "site-token"
security.write_private(f, "bgb_x\n")
raw(["icacls", str(root)])
raw(["icacls", str(f)])
print("_run icacls:", repr(security._run(["icacls", str(f)])))
listing = security._run(["icacls", str(f)]).split("\n\n")[0].replace(str(f), "", 1)
print("listing:", repr(listing))
print("names:", [ace.strip().rsplit(":", 1)[0].lower() for ace in listing.splitlines() if ace.strip()])
print("is_private:", security.is_private(f))
