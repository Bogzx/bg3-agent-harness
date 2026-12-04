"""Diagnostic for #152: the file's ACL after each step of write_private on windows-latest."""

import os
import subprocess
import tempfile
from pathlib import Path


def acl(label, p):
    out = subprocess.run(["icacls", str(p)], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    print(f"--- {label}:", repr(out.split(chr(10) + chr(10))[0].replace(str(p), "", 1)))


sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True).stdout.strip().split(",")[-1].strip('"')
for mk in ("mkdir 0o700", "mkdir default"):
    root = Path(tempfile.mkdtemp()) / "config"
    root.mkdir(mode=0o700) if mk == "mkdir 0o700" else root.mkdir()
    print("=====", mk)
    acl("dir", root)
    tmp = root / ".t.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    acl("after os.open", tmp)
    r = subprocess.run(["icacls", str(tmp), "/inheritance:r", "/grant:r", f"*{sid}:F"], capture_output=True, text=True)
    print("icacls rc", r.returncode, repr(r.stdout), repr(r.stderr))
    acl("after icacls inheritance:r grant:r", tmp)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write("x\n")
    acl("after write+close", tmp)
    os.chmod(tmp, 0o600)
    acl("after chmod", tmp)
    dst = root / "t"
    os.replace(tmp, dst)
    acl("after replace", dst)
    t2 = root / "t2"
    t2.write_text("y")
    r = subprocess.run(["icacls", str(t2), "/inheritance:r"], capture_output=True, text=True)
    acl("t2 inheritance:r only", t2)
    r = subprocess.run(["icacls", str(t2), "/grant:r", f"*{sid}:F"], capture_output=True, text=True)
    acl("t2 then grant:r", t2)
