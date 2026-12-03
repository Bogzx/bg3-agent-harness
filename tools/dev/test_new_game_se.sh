#!/usr/bin/env bash
# Offline test of ui.new_game over bg3se-like one-tick proxies (Client/ProgressionCC.lua), in Lua 5.3 and 5.4 (Docker).
set -euo pipefail
cd "$(dirname "$0")/../.."
L=mod/Mods/BG3AI/ScriptExtender/Lua
for img in nickblah/lua:5.3 nickblah/lua:5.4; do
  echo "== $img"
  docker run --rm -v "$PWD":/repo:ro -w /repo "$img" sh -c "
    luac -p $L/Client/Progression*.lua || exit 1
    lua tools/dev/test_new_game_se.lua $L"
done
