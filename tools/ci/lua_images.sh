#!/usr/bin/env bash
# Puts the Lua images the suites and the Lua tests run in (nickblah/lua:5.3 and nickblah/lua:5.4) and luacheck's base
# (nickblah/lua:5.4.9-luarocks, tools/ci/luacheck.Dockerfile) in the local docker store under those names, each the
# image of its pinned digest. With $LUA_IMAGES_CACHE (a folder: CI keeps it with actions/cache) an image saved there by
# an earlier run is loaded and no registry is asked. Otherwise it is pulled by digest, so the bytes are the same
# whichever registry serves it: first mirror.gcr.io (Google's cache of Docker Hub, no login), then Docker Hub, and then
# saved to the cache folder. On 2026-12-16 Docker Hub refused GitHub's runners ("unauthorized") and mirror.gcr.io ran
# out of quota ("toomanyrequests"), each failing CI runs at their pulls.
# Exits 1 naming the image when it was neither cached nor served: CI fails there and never runs without it.
#
#   bash tools/ci/lua_images.sh                    # 5.3 and 5.4
#   bash tools/ci/lua_images.sh 5.4 5.4.9-luarocks # these
set -uo pipefail

declare -A DIGEST=(
  [5.3]=sha256:318a3f1a48a4a508585b291fedf3b9fc1e94e3de321e6993ed1eceadfd275888
  [5.4]=sha256:42e801f11377fce163a243e721d867b46f08f54efd4ff736ba1d969e4636a8ca
  [5.4.9-luarocks]=sha256:c9ccaeb9589bb0725f926713a1ad42ca2c877bfa6e1f0a1e6d7efc58d564640c
)
REGISTRIES=(mirror.gcr.io/nickblah/lua docker.io/nickblah/lua)
CACHE=${LUA_IMAGES_CACHE:-}

tags=("$@")
[ $# -gt 0 ] || tags=(5.3 5.4)
for tag in "${tags[@]}"; do
  [ -n "${DIGEST[$tag]:-}" ] || { echo "no pinned digest for nickblah/lua:$tag" >&2; exit 2; }
  name=nickblah/lua:$tag
  digest=${DIGEST[$tag]}
  tar=${CACHE:+$CACHE/$tag-${digest#sha256:}.tar}
  if [ -n "$tar" ] && [ -f "$tar" ]; then
    if docker load -q -i "$tar" >/dev/null; then
      echo "$name = $tar"
      continue
    fi
    echo "$name: $tar didn't load" >&2
  fi
  ref=
  for repo in "${REGISTRIES[@]}"; do
    if docker pull -q "$repo@$digest" >/dev/null; then
      ref=$repo@$digest
      break
    fi
    echo "$name: $repo didn't serve $digest" >&2
  done
  if [ -z "$ref" ]; then
    echo "$name ($digest): not cached, and no registry served it (${REGISTRIES[*]})" >&2
    [ -n "${GITHUB_ACTIONS:-}" ] && echo "::error::$name could not be pulled"
    exit 1
  fi
  docker tag "$ref" "$name" || exit 1
  echo "$name = $ref"
  if [ -n "$tar" ]; then
    mkdir -p "$CACHE" && docker save -o "$tar.part" "$name" && mv "$tar.part" "$tar" \
      || echo "$name: not saved to $CACHE" >&2
  fi
done
