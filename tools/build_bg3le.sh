#!/bin/bash
#
# Builds the portable libbg3le.so from third_party/bg3le (pinned submodule) with bg3le's own
# tools/build-sniper.sh, inside a throwaway toolchain container (tools/bg3le-builder).
#
# Outputs (gitignored):
#   build/bg3le/sniper/bg3le/libbg3le.so   the LD_PRELOAD library (Lua builtins are compiled into it)
#   build/bg3le/sniper/...                 sysroot, libc++, abseil, protobuf (cached; delete to rebuild)
#   build/bg3le/dist/libbg3le.so           copy of the library that runner/launch_game.sh uses
#   build/bg3le/dist/bg3lua                bg3le's console/debugger client (Python script)
#   build/bg3le/dist/BUILDINFO             commit, clang version, glibc check
# Instead of building, tools/bg3le_prebuilt.py fetch installs a verified prebuilt package into build/bg3le/dist.
# Fetched third-party sources land in third_party/bg3le/external/third_party/ (gitignored by bg3le); the five that
# bg3le's fetch-externals.sh leaves unpinned are fetched and checked here at pinned commits (EXTERNALS below).
#
# Our fixes to bg3le live in patches/bg3le/*.patch (git diffs against the pinned commit, applied in
# name order) to the submodule's working tree, unless they are already there, so re-running is safe;
# the submodule's commit never changes. `--unpatch` reverts them.
#
# Usage: tools/build_bg3le.sh            # incremental
#        tools/build_bg3le.sh --clean    # wipe build/bg3le first
#        tools/build_bg3le.sh --patch    # apply patches/bg3le and exit (no build)
#        tools/build_bg3le.sh --unpatch  # revert patches/bg3le from the submodule and exit
# BG3LE_SRC overrides the source tree (tools/test_bg3le_patches.py uses it on a scratch copy).
# The build refuses to run while bg3 does (RAM), unless BG3LE_BUILD_WHILE_GAME=1.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${BG3LE_SRC:-$REPO/third_party/bg3le}"
OUT="$REPO/build/bg3le"
IMAGE="bg3ai/bg3le-builder:trixie"
PATCHES="$REPO/patches/bg3le"

[ -f "$SRC/CMakeLists.txt" ] || { echo "submodule missing: git submodule update --init --recursive" >&2; exit 1; }

shopt -s nullglob
patches=("$PATCHES"/*.patch)

# The files the series touches, and what they look like after each patch of the series is applied
# to the pinned commit (built in scratch copies). The submodule's copies must match the commit, the
# whole series (already applied), or a prefix of it (a patch was added since the last build: the
# rest is applied); anything else is a stop, since it means the submodule moved or someone edited it
# by hand. (git apply cannot check overlapping patches as a series.)
touched=()
if [ ${#patches[@]} -gt 0 ]; then
    mapfile -t touched < <(sed -n 's|^+++ b/||p' "${patches[@]}" | sort -u)
fi
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
matches_scratch() {
    local f
    for f in "${touched[@]}"; do
        cmp -s "$SRC/$f" "$scratch/$f" || return 1
    done
}
# applied = how many patches of the series the submodule has (0..n), or -1 for something else
applied=-1
if [ ${#touched[@]} -gt 0 ]; then
    git -C "$SRC" archive HEAD -- "${touched[@]}" | tar -x -C "$scratch"
    git -C "$scratch" init -q
    git -C "$SRC" diff --quiet HEAD -- "${touched[@]}" && applied=0
    for i in "${!patches[@]}"; do
        p="${patches[$i]}"
        git -C "$scratch" apply "$p" || { echo "patch does not apply to the pinned commit: $p" >&2; exit 1; }
        matches_scratch && applied=$((i + 1))
    done
fi

if [ ${#touched[@]} -gt 0 ]; then
    n=${#patches[@]}
    if [ "${1:-}" = "--unpatch" ]; then
        if [ $applied = 0 ]; then
            echo "not patched"
        elif [ $applied -gt 0 ]; then
            git -C "$SRC" checkout -- "${touched[@]}"; echo "reverted $applied patch(es)"
        else
            echo "refusing to revert: $SRC has edits that are not patches/bg3le" >&2; exit 1
        fi
        exit 0
    fi
    if [ $applied = "$n" ]; then
        echo "patches already applied: $n"
    elif [ $applied -ge 0 ]; then
        [ $applied -gt 0 ] && echo "patches already applied: $applied of $n"
        for p in "${patches[@]:$applied}"; do git -C "$SRC" apply "$p"; echo "patch applied: $(basename "$p")"; done
    else
        echo "patch does not apply to $SRC (pinned commit changed, or local edits):" >&2
        git -C "$SRC" diff --stat HEAD -- "${touched[@]}" >&2
        exit 1
    fi
elif [ "${1:-}" = "--unpatch" ]; then
    exit 0
fi
if [ "${1:-}" = "--patch" ]; then exit 0; fi

# bg3le's tools/fetch-externals.sh clones these five at their default branch's HEAD, which moves: Norbyte/imgui's
# 0c44880 (2026-11-11) no longer compiles with bg3se's IMGUI/Vulkan.inl. Pinned here to the commits the released
# libbg3le.so was built with (2026-11-06). A missing one is fetched at its pin before the build (fetch-externals.sh
# then finds it present); one at any other commit is a stop.
EXTERNALS=(
    "imgui https://github.com/Norbyte/imgui f0e177b80ed7525cf60fdbd552cebb7c58f8320f"
    "lua https://github.com/Norbyte/lua-dos 4fff4e19954f927a0478055306dadaf71bba02b2"
    "rapidjson https://github.com/tencent/rapidjson 24b5e7a8b27f42fa16b96fc70aade9106cf7102f"
    "tinycrypt https://github.com/intel/tinycrypt cf24c907a61c01bc2c4e1ee0ae24457c27a840a2"
    "optick https://github.com/Norbyte/optick a84a9ac6b23a4cf4ab21ac3d98e05aa475dab34c"
)
EXT="$SRC/external/third_party"
mkdir -p "$EXT"
for e in "${EXTERNALS[@]}"; do
    read -r name url commit <<< "$e"
    if [ ! -e "$EXT/$name" ]; then
        git init -q "$scratch/$name"
        git -C "$scratch/$name" remote add origin "$url"
        git -C "$scratch/$name" fetch -q --depth 1 origin "$commit" \
            || { echo "could not fetch $url at $commit" >&2; exit 1; }
        git -C "$scratch/$name" checkout -q --detach FETCH_HEAD
        mv "$scratch/$name" "$EXT/$name"
        echo "external fetched: $name $commit"
    fi
    have="$( [ -e "$EXT/$name/.git" ] && git -C "$EXT/$name" rev-parse -q --verify HEAD || echo "not a git checkout")"
    if [ "$have" != "$commit" ]; then
        echo "$EXT/$name is at $have, not at the pinned $commit ($url): bg3le does not build against" \
            "another commit. Move that folder aside and rerun; this script fetches the pinned one." >&2
        exit 1
    fi
done

# The build needs most of the RAM a running game uses (15 GB machines): not both at once.
if pgrep -x bg3 >/dev/null && [ "${BG3LE_BUILD_WHILE_GAME:-0}" != 1 ]; then
    echo "bg3 is running; not building (set BG3LE_BUILD_WHILE_GAME=1 to override)" >&2
    exit 1
fi

if [ "${1:-}" = "--clean" ]; then rm -rf "$OUT"; fi
mkdir -p "$OUT/sniper" "$OUT/dist" "$OUT/home"

docker build -q -t "$IMAGE" "$REPO/tools/bg3le-builder" >/dev/null

# Compile jobs are capped (BG3LE_JOBS, default 6): each clang job can take 1-2 GB, and nproc+2 jobs
# could run a 16 GB machine out of RAM. Docker itself costs almost nothing on Linux (no VM).
# Same absolute path inside as outside, so CMake caches and the printed paths stay valid on the host.
# Runs as the calling user (files stay ours); the docker group lets build-sniper.sh drive the host daemon.
docker run --rm \
    --user "$(id -u):$(id -g)" \
    --group-add "$(stat -c %g /var/run/docker.sock)" \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v "$REPO:$REPO" \
    -w "$SRC" \
    -e HOME="$OUT/home" \
    -e CMAKE_BUILD_PARALLEL_LEVEL="${BG3LE_JOBS:-6}" \
    -e BG3LE_SNIPER_BUILD="$OUT/sniper" \
    -e BG3LE_VERSION="$(git -C "$SRC" describe --tags --always 2>/dev/null || git -C "$SRC" rev-parse --short HEAD)" \
    "$IMAGE" \
    bash -c 'git config --global --add safe.directory "*" && tools/build-sniper.sh' 2>&1 | tee "$scratch/build.log" \
    || { rc=$?
         first="$(grep -m1 -E 'error:|Error [0-9]|No space left' "$scratch/build.log" || echo "none found")"
         echo "bg3le build failed (rc $rc); the first error above: $first." \
              "An error in src/vendor or external/ usually means an external or the SDK image moved (docs/SETUP.md," \
              "section 3); 'No space left' or a killed clang means disk or RAM (BG3LE_JOBS=2)." >&2
         exit "$rc"; }

LIB="$OUT/sniper/bg3le/libbg3le.so"
# A local build replaces a downloaded prebuilt (tools/bg3le_prebuilt.py): its manifest would no longer match
rm -f "$OUT/dist/PREBUILT.json"
install -m 0755 "$LIB" "$OUT/dist/libbg3le.so"
install -m 0755 "$SRC/client/bg3lua" "$OUT/dist/bg3lua"
{
    echo "bg3le commit: $(git -C "$SRC" rev-parse HEAD)"
    for p in "${patches[@]}"; do echo "patch: $(basename "$p") $(sha256sum "$p" | cut -c1-16)"; done
    echo "built: $(date -Is)"
    echo "clang: $(docker run --rm "$IMAGE" clang --version | head -1)"
    echo "sha256: $(sha256sum "$LIB" | cut -d' ' -f1)"
    echo "newest glibc: $(objdump -T "$LIB" | grep -oE 'GLIBC_[0-9]+\.[0-9]+' | sort -V | tail -1)"
    echo "needed: $(readelf -d "$LIB" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | tr '\n' ' ')"
} > "$OUT/dist/BUILDINFO"
cat "$OUT/dist/BUILDINFO"
