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
# The build refuses to run while bg3 does (RAM), unless BG3LE_BUILD_WHILE_GAME=1. BG3LE_MEMORY caps the build
# container (docker run --memory, e.g. 3g; a systemd scope's MemoryMax doesn't reach it).
#
# Reproducible (bench-v0.13 on): the same sources give the same libbg3le.so bytes at any checkout path, on any machine.
# Every input is pinned: the toolchain image (tools/bg3le-builder: base by digest, packages from one snapshot.debian.org
# date at exact versions), the sniper SDK by digest (SNIPER_REF), the externals by commit and the Noesis SDK zip by
# sha256; the repo is mounted at the same path in every build (MOUNT) and the compiler's date is the bg3le commit's
# (SOURCE_DATE_EPOCH). The version compiled in is a constant from the bg3le commit and the patch series (BG3LE_VERSION,
# patches/bg3le/0017), not git describe's. The build container is named and killed when this script ends, so a `timeout`
# around it stops the build too.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${BG3LE_SRC:-$REPO/third_party/bg3le}"
OUT="$REPO/build/bg3le"
IMAGE="bg3ai/bg3le-builder:trixie-20261213"  # tools/bg3le-builder, pinned (its own tag: older checkouts build :trixie)
PATCHES="$REPO/patches/bg3le"
MOUNT="/bg3ai"
# Steam Runtime 3 (sniper) SDK 3.0.20260805.254768, the one the released libbg3le.so of bench-v0.12 was built
# against; its manifest digest is the image id under containerd's image store, its config digest under the classic
# one (build-sniper.sh writes that id to sysroot/.image).
SNIPER_REF="registry.gitlab.steamos.cloud/steamrt/sniper/sdk@sha256:1c33c507bc75d012e77df5727f93b0d5b8c3f7c8d4142ba5f7a16882cc92e014"
SNIPER_IDS=(
    "sha256:1c33c507bc75d012e77df5727f93b0d5b8c3f7c8d4142ba5f7a16882cc92e014"
    "sha256:901b229c92b4743f77f7ffe02e604e035f656cacd1352ea644d680317d4db916"
)
NOESIS_URL="https://bg3se-updates.norbyte.dev/Stuff/NoesisGUI-NativeSDK-win-3.1.7-Indie.zip"
NOESIS_SHA256="0a23696db368dd8e9fe9ccacc628d4b168c76060ba503cf4e0ec1c0de9528c2a"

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
CNAME="bg3le-build-$$"
started=0
cleanup() {
    if [ "$started" = 1 ]; then docker kill "$CNAME" >/dev/null 2>&1 || true; fi
    rm -rf "$scratch"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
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
# The ones it clones by tag or branch, pinned to what those named on 2026-12-13 (and the released build used): a tag
# can be moved, and vulkan-sdk-1.4.357 is a branch. protobuf brings its submodules, as fetch-externals.sh's clone.
TAGGED=(
    "glm https://github.com/g-truc/glm 8d1fd52e5ab5590e2c81768ace50c72bae28f2ed"
    "Vulkan https://github.com/KhronosGroup/Vulkan-Headers e3b1eec08173d6b825cd3ac88c885a63b621504a"
    "abseil https://github.com/abseil/abseil-cpp 2065f4ded0558c6f89fee67c8e5228feb4eb960e"
    "protobuf https://github.com/protocolbuffers/protobuf f377bfefc5e2cfab68b816903c25b23e091c439d"
)
EXT="$SRC/external/third_party"
mkdir -p "$EXT"
for e in "${EXTERNALS[@]}" "${TAGGED[@]}"; do
    read -r name url commit <<< "$e"
    if [ ! -e "$EXT/$name" ]; then
        git init -q "$scratch/$name"
        git -C "$scratch/$name" remote add origin "$url"
        git -C "$scratch/$name" fetch -q --depth 1 origin "$commit" \
            || { echo "could not fetch $url at $commit" >&2; exit 1; }
        git -C "$scratch/$name" checkout -q --detach FETCH_HEAD
        if [ "$name" = protobuf ]; then
            git -C "$scratch/$name" submodule update -q --init --recursive --depth 1 \
                || { echo "could not fetch $url's submodules at $commit" >&2; exit 1; }
        fi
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

# The Noesis SDK headers: fetch-externals.sh downloads the zip over plain http with no checksum. Fetched here over
# https and checked by sha256 first; NOESIS_STAMP records which zip a folder came from (one without it is a stop).
# bg3le's fetch-externals.sh then finds every external present and isn't run.
NOESIS_STAMP="$EXT/Noesis/.bg3ai-zip-sha256"
if [ ! -e "$EXT/Noesis" ]; then
    curl -fsSL "$NOESIS_URL" -o "$scratch/noesis.zip" || { echo "could not download $NOESIS_URL" >&2; exit 1; }
    got="$(sha256sum "$scratch/noesis.zip" | cut -d' ' -f1)"
    if [ "$got" != "$NOESIS_SHA256" ]; then
        echo "$NOESIS_URL has sha256 $got, not the pinned $NOESIS_SHA256: not using it" >&2; exit 1
    fi
    python3 -I -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' \
        "$scratch/noesis.zip" "$scratch/Noesis"
    # fetch-externals.sh's own edit for clang (it runs only while abseil or protobuf is missing, so not after this)
    sed -i "s|void Get(const void\* ptr, void\* dest) const override;|void Get(const void* ptr, void* dest) const;|" \
        "$scratch/Noesis/NoesisGUI-NativeSDK-win-3.1.7-Indie/Include/NsCore/TypePropertyImpl.h"
    echo "$NOESIS_SHA256" > "$scratch/Noesis/.bg3ai-zip-sha256"
    mv "$scratch/Noesis" "$EXT/Noesis"
    echo "external fetched: Noesis $NOESIS_SHA256"
fi
if [ "$(cat "$NOESIS_STAMP" 2>/dev/null || true)" != "$NOESIS_SHA256" ]; then
    echo "$EXT/Noesis was not unpacked by this script from the pinned zip (sha256 $NOESIS_SHA256). Move that" \
        "folder aside and rerun; this script fetches the pinned one." >&2
    exit 1
fi

# bg3le's CMakeLists.txt refuses to configure without the stamp fetch-externals.sh writes of the libc++ ABI flags
# abseil and protobuf were built with. fetch-externals.sh isn't run here; build-sniper.sh builds the abseil and
# protobuf this library links with its LIBCXX_ABI_FLAGS, so a missing stamp gets those.
ABI_STAMP="$EXT/.libcxx-abi-flags"
if [ ! -f "$ABI_STAMP" ]; then
    flags="$(sed -n 's/^LIBCXX_ABI_FLAGS="\(.*\)"$/\1/p' "$SRC/tools/build-sniper.sh")"
    [ -n "$flags" ] || { echo "no LIBCXX_ABI_FLAGS in $SRC/tools/build-sniper.sh" >&2; exit 1; }
    echo "$flags" > "$ABI_STAMP"
fi

# The sysroot is reused while build/bg3le/sniper/sysroot/.image exists, whatever image it came from.
if [ -f "$OUT/sniper/sysroot/.image" ] && ! grep -qxF -e "${SNIPER_IDS[0]}" -e "${SNIPER_IDS[1]}" \
        "$OUT/sniper/sysroot/.image"; then
    echo "$OUT/sniper/sysroot was unpacked from $(cat "$OUT/sniper/sysroot/.image"), not the pinned sniper SDK" \
        "($SNIPER_REF): rerun with --clean (or move $OUT aside)." >&2
    exit 1
fi

# The build needs most of the RAM a running game uses (15 GB machines): not both at once.
if pgrep -x bg3 >/dev/null && [ "${BG3LE_BUILD_WHILE_GAME:-0}" != 1 ]; then
    echo "bg3 is running; not building (set BG3LE_BUILD_WHILE_GAME=1 to override)" >&2
    exit 1
fi

if [ "${1:-}" = "--clean" ]; then rm -rf "$OUT"; fi
mkdir -p "$OUT/sniper" "$OUT/dist" "$OUT/home"

# Build dirs configured at another path (before MOUNT, or BG3LE_SRC elsewhere) hold that path in their CMake caches
# and archives: rebuilt here. The sysroot and the LLVM sources don't depend on the path and are kept.
for d in libcxx-build abseil-build protobuf-build bg3le; do
    c="$OUT/sniper/$d/CMakeCache.txt"
    if [ -f "$c" ] && ! grep -q "^CMAKE_HOME_DIRECTORY:INTERNAL=$MOUNT/" "$c"; then
        echo "$OUT/sniper was built at another path: rebuilding libc++, abseil, protobuf and bg3le under $MOUNT"
        rm -rf "${OUT:?}/sniper/libcxx-build" "${OUT:?}/sniper/libcxx" "${OUT:?}/sniper/abseil-build" \
            "${OUT:?}/sniper/abseil" "${OUT:?}/sniper/protobuf-build" "${OUT:?}/sniper/bg3le"
        break
    fi
done

echo "building the bg3le-builder image $IMAGE (quiet; 1-2.5 min the first time, seconds once it is cached)"
docker build -q -t "$IMAGE" "$REPO/tools/bg3le-builder" >/dev/null
had_sdk=0
docker image inspect "$SNIPER_REF" >/dev/null 2>&1 && had_sdk=1

# Compile jobs are capped (BG3LE_JOBS, default 6): each clang job can take 1-2 GB, and nproc+2 jobs
# could run a 16 GB machine out of RAM. Docker itself costs almost nothing on Linux (no VM).
# The repo is mounted at MOUNT (and the bg3le sources at MOUNT/third_party/bg3le), not at its own path: every path
# compiled into the library (__FILE__ in asserts and source locations, in bg3le and in the libc++, abseil and
# protobuf archives) is then the same on every machine. SOURCE_DATE_EPOCH makes __DATE__/__TIME__ the bg3le
# commit's. Runs as the calling user (files stay ours); the docker group lets build-sniper.sh drive the host daemon.
# The version bg3le compiles in (plugins see it in bg3le_host): a constant from the pinned sources, the bg3le commit
# and the patch series' sha256, the same however the repo was cloned. bg3le's own `git describe` in the container
# said "unknown" for a submodule with borrowed objects and "v0.3.6-dirty" for a plain clone (patches/bg3le/0017).
series="$(cat /dev/null "${patches[@]}" | sha256sum | cut -c1-12)"
BG3LE_VERSION="$(git -C "$SRC" rev-parse HEAD | cut -c1-12)+bg3ai.$series"
# In the background and waited for, so the TERM/INT traps run (and kill the container) while it builds; the subshell
# runs the pipeline with pipefail, so its status is the build's, not tee's.
started=1
( docker run --rm --name "$CNAME" ${BG3LE_MEMORY:+--memory="$BG3LE_MEMORY"} \
    --user "$(id -u):$(id -g)" \
    --group-add "$(stat -c %g /var/run/docker.sock)" \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v "$REPO:$MOUNT" \
    -v "$SRC:$MOUNT/third_party/bg3le" \
    -w "$MOUNT/third_party/bg3le" \
    -e HOME="$MOUNT/build/bg3le/home" \
    -e CMAKE_BUILD_PARALLEL_LEVEL="${BG3LE_JOBS:-6}" \
    -e BG3LE_SNIPER_BUILD="$MOUNT/build/bg3le/sniper" \
    -e BG3LE_SNIPER_IMAGE="$SNIPER_REF" \
    -e SOURCE_DATE_EPOCH="$(git -C "$SRC" log -1 --format=%ct HEAD)" \
    -e BG3LE_VERSION="$BG3LE_VERSION" \
    "$IMAGE" \
    bash -c 'git config --global --add safe.directory "*" && tools/build-sniper.sh' 2>&1 | tee "$scratch/build.log" ) &
wait $! || { rc=$?
     first="$(grep -m1 -E 'error:|Error [0-9]|No space left' "$scratch/build.log" || echo "none found")"
     echo "bg3le build failed (rc $rc); the first error above: $first." \
          "An error in src/vendor or external/ usually means an external or the SDK image moved (docs/SETUP.md," \
          "section 3); 'No space left' or a killed clang means disk or RAM (BG3LE_JOBS=2)." >&2
     exit "$rc"; }
started=0

# build-sniper.sh clones the LLVM runtimes by tag (llvmorg-<the builder's clang>): checked before the library is used
LLVM_COMMIT="cd708029e0b2869e80abe31ddb175f7c35361f90"  # llvmorg-19.1.7
have="$(git -C "$OUT/sniper/llvm-project" rev-parse -q --verify HEAD 2>/dev/null || echo "not a git checkout")"
if [ "$have" != "$LLVM_COMMIT" ]; then
    echo "$OUT/sniper/llvm-project is at $have, not llvmorg-19.1.7 ($LLVM_COMMIT): rerun with --clean" >&2
    exit 1
fi
# The SDK image is only needed to unpack the sysroot (5.4 GB in Docker's store): removed if this run pulled it.
if [ "$had_sdk" = 0 ]; then docker image rm "$SNIPER_REF" >/dev/null 2>&1 || true; fi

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
    # not the image id: a rebuild from the same pinned Dockerfile, every step cached, gets a new one (seen 2026-12-14)
    echo "builder: $IMAGE, packages sha256 $(docker run --rm "$IMAGE" dpkg-query -W -f '${Package}=${Version}\n' \
        | LC_ALL=C sort | sha256sum | cut -c1-16)"
    echo "version: $BG3LE_VERSION"
    echo "sniper sdk: $SNIPER_REF (sysroot $(cat "$OUT/sniper/sysroot/.image"))"
    echo "source date epoch: $(git -C "$SRC" log -1 --format=%ct HEAD)"
    echo "sha256: $(sha256sum "$LIB" | cut -d' ' -f1)"
    echo "newest glibc: $(objdump -T "$LIB" | grep -oE 'GLIBC_[0-9]+\.[0-9]+' | sort -V | tail -1)"
    echo "needed: $(readelf -d "$LIB" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | tr '\n' ' ')"
} > "$OUT/dist/BUILDINFO"
cat "$OUT/dist/BUILDINFO"
