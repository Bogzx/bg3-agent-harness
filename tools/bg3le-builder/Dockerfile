# Toolchain for third_party/bg3le/tools/build-sniper.sh.
#
# The host has no clang/cmake/ninja/bsdtar, so the whole build runs in here. The game-facing library is still built
# against the Steam Runtime 3 (sniper) SDK sysroot that build-sniper.sh unpacks; this image only supplies the
# compiler. build-sniper.sh fetches libc++ sources matching *this* clang's version and builds them against the
# sysroot, so the clang version here is what ends up statically linked into libbg3le.so.
#
# The docker CLI is included because build-sniper.sh pulls and exports the sniper SDK image itself; the host's
# docker socket is mounted in by tools/build_bg3le.sh.
#
# Pinned, so that the image built on any machine on any day has the same compiler, linker and build tools (a
# reproducible libbg3le.so, tools/build_bg3le.sh): the base image by digest (debian:trixie on 2026-12-13), the
# packages from snapshot.debian.org at one date, and every package named below at its exact version. Moving the
# toolchain means changing all three together, and the release's bg3le pin with them.
FROM debian:trixie@sha256:3cda3ca472ce45507a5109c6a3907093e24d9ae67d55954c9a07a45665dafba2

RUN printf '%s\n' \
        'Types: deb' \
        'URIs: http://snapshot.debian.org/archive/debian/20261213T000000Z' \
        'Suites: trixie trixie-updates' \
        'Components: main' \
        'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
        '' \
        'Types: deb' \
        'URIs: http://snapshot.debian.org/archive/debian-security/20261213T000000Z' \
        'Suites: trixie-security' \
        'Components: main' \
        'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
        > /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Check-Valid-Until=false update \
    && apt-get install -y --no-install-recommends \
        clang=1:19.0-63 clang-19=1:19.1.7-3+b1 libclang-cpp19=1:19.1.7-3+b1 \
        lld=1:19.0-63 lld-19=1:19.1.7-3+b1 \
        llvm=1:19.0-63 llvm-19=1:19.1.7-3+b1 libllvm19=1:19.1.7-3+b1 \
        libc++-dev=1:19.0-63 libc++abi-dev=1:19.0-63 \
        cmake=3.31.6-2 ninja-build=1.12.1-1 make=4.4.1-2 binutils=2.44-3 \
        git=1:2.47.3-0+deb13u1 curl=8.14.1-2+deb13u7 ca-certificates=20250419+deb13u1 \
        libarchive-tools=3.7.4-4+deb13u1 python3=3.13.5-1 file=1:5.46-5 docker-cli=26.1.5+dfsg1-9+deb13u1+b1 \
    && rm -rf /var/lib/apt/lists/*
