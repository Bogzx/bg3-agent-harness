"""tools/ci/lua_images.sh with a fake docker on PATH: an image comes from mirror.gcr.io, else from Docker Hub by the
same digest, is saved to $LUA_IMAGES_CACHE and loaded from there next time without a pull; with neither registry and
no cache the script fails naming the image (2026-12-16: Docker Hub refused CI's pulls, then the mirror's quota ran out).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("lua_images.sh")
DIGEST_54 = "sha256:42e801f11377fce163a243e721d867b46f08f54efd4ff736ba1d969e4636a8ca"

# Logs each call; `pull` fails for a registry named in $FAKE_DOWN; `save -o F` writes F; `load -i F` needs F.
FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
case $1 in
  pull) for down in $FAKE_DOWN; do
          case $3 in "$down"/*) echo "toomanyrequests: $down" >&2; exit 1 ;; esac
        done ;;
  save) echo image > "$3" ;;
  load) [ -f "$4" ] || exit 1 ;;
esac
exit 0
"""


def run(tmp_path: Path, down: str, *tags: str) -> tuple[int, str, list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_LOG": str(log),
        "FAKE_DOWN": down,
        "LUA_IMAGES_CACHE": str(tmp_path / "cache"),
    }
    env.pop("GITHUB_ACTIONS", None)
    r = subprocess.run(["bash", str(SCRIPT), *tags], env=env, capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout + r.stderr, log.read_text().splitlines()


@pytest.mark.integration
def test_the_mirror_serves_and_the_image_is_cached_then_loaded_without_a_pull(tmp_path: Path) -> None:
    rc, out, calls = run(tmp_path, "", "5.4")
    assert rc == 0, out
    assert calls[0] == f"pull -q mirror.gcr.io/nickblah/lua@{DIGEST_54}"
    assert f"tag mirror.gcr.io/nickblah/lua@{DIGEST_54} nickblah/lua:5.4" in calls
    tar = tmp_path / "cache" / f"5.4-{DIGEST_54.removeprefix('sha256:')}.tar"
    assert tar.is_file() and not tar.with_name(tar.name + ".part").exists()

    rc, out, calls = run(tmp_path, "mirror.gcr.io docker.io", "5.4")  # no registry at all: the cache is enough
    assert rc == 0, out
    assert calls == [f"load -q -i {tar}"]
    assert f"nickblah/lua:5.4 = {tar}" in out


@pytest.mark.integration
def test_docker_hub_serves_the_same_digest_when_the_mirror_refuses(tmp_path: Path) -> None:
    rc, out, calls = run(tmp_path, "mirror.gcr.io", "5.4")
    assert rc == 0, out
    assert calls[:2] == [
        f"pull -q mirror.gcr.io/nickblah/lua@{DIGEST_54}",
        f"pull -q docker.io/nickblah/lua@{DIGEST_54}",
    ]
    assert f"tag docker.io/nickblah/lua@{DIGEST_54} nickblah/lua:5.4" in calls
    assert "nickblah/lua:5.4: mirror.gcr.io/nickblah/lua didn't serve" in out


@pytest.mark.integration
def test_with_no_registry_and_no_cache_it_fails_naming_the_image_and_tags_nothing(tmp_path: Path) -> None:
    rc, out, calls = run(tmp_path, "mirror.gcr.io docker.io", "5.4.9-luarocks")
    assert rc == 1
    assert "nickblah/lua:5.4.9-luarocks (sha256:c9ccaeb9" in out and "no registry served it" in out
    assert not [c for c in calls if c.startswith(("tag", "save"))]


@pytest.mark.integration
def test_an_unpinned_tag_is_refused_before_any_docker_call(tmp_path: Path) -> None:
    rc, out, calls = run(tmp_path, "", "5.1")
    assert rc == 2 and "no pinned digest for nickblah/lua:5.1" in out and calls == []
