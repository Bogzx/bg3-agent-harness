"""Diagnostic for #152: the fixed write_private + is_private on windows-latest, in three kinds of folder."""

import importlib.util
import os
import subprocess
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("security", ".diag/security_fixed.py")
security = importlib.util.module_from_spec(spec)
spec.loader.exec_module(security)

cases = {
    "mkdtemp child (pytest tmp_path-like)": Path(tempfile.mkdtemp()) / "config" / "site-token",
    "makedirs default mode under the profile": Path(os.environ["USERPROFILE"]) / "diagdir" / "sub" / "site-token",
    "repo checkout folder (.env-like)": Path(".diag-out") / ".env",
}
ok = True
for label, f in cases.items():
    if "default" in label or "repo" in label:
        f.parent.mkdir(parents=True, exist_ok=True)
    security.write_private(f, "secret\n")
    out = subprocess.run(["icacls", str(f)], capture_output=True, text=True).stdout
    priv = security.is_private(f)
    ok &= priv
    print(f"=== {label}: is_private={priv} bytes={f.read_bytes()!r}\n{out}")
    security.write_private(f, "again\n")  # over an existing file
    print(f"    rewrite: is_private={security.is_private(f)} bytes={f.read_bytes()!r}")
print("ALL PRIVATE" if ok else "NOT ALL PRIVATE")
