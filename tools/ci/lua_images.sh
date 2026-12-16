#!/usr/bin/env bash
# Puts the Lua images the suites and the Lua tests run in (nickblah/lua:5.3 and nickblah/lua:5.4) in the local docker
# store, pulled by digest, and tags them with those names. The digest pins the bytes whichever registry serves them:
# first mirror.gcr.io (Google's cache of Docker Hub, no login and no Docker Hub rate limit), then Docker Hub. On
# 2026-12-16 Docker Hub refused GitHub's runners ("unauthorized"), and every CI run failed at its pull.
# Exits 1 naming the image when no registry served it: CI fails there and never runs the suites without it.
#
#   bash tools/ci/lua_images.sh        # both
#   bash tools/ci/lua_images.sh 5.4    # one
set -uo pipefail

declare -A DIGEST=(
  [5.3]=sha256:318a3f1a48a4a508585b291fedf3b9fc1e94e3de321e6993ed1eceadfd275888
  [5.4]=sha256:42e801f11377fce163a243e721d867b46f08f54efd4ff736ba1d969e4636a8ca
)
REGISTRIES=(mirror.gcr.io/nickblah/lua docker.io/nickblah/lua)

tags=("$@")
[ $# -gt 0 ] || tags=(5.3 5.4)
for tag in "${tags[@]}"; do
  [ -n "${DIGEST[$tag]:-}" ] || { echo "no pinned digest for nickblah/lua:$tag" >&2; exit 2; }
  ref=
  for repo in "${REGISTRIES[@]}"; do
    if docker pull -q "$repo@${DIGEST[$tag]}" >/dev/null; then
      ref=$repo@${DIGEST[$tag]}
      break
    fi
    echo "nickblah/lua:$tag: $repo didn't serve ${DIGEST[$tag]}" >&2
  done
  if [ -z "$ref" ]; then
    echo "nickblah/lua:$tag (${DIGEST[$tag]}): no registry served it (${REGISTRIES[*]})" >&2
    [ -n "${GITHUB_ACTIONS:-}" ] && echo "::error::nickblah/lua:$tag could not be pulled"
    exit 1
  fi
  docker tag "$ref" "nickblah/lua:$tag" || exit 1
  echo "nickblah/lua:$tag = $ref"
done
