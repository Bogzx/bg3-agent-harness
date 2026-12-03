#!/usr/bin/env bash
# Syntax-check Server/Scenario.lua and run the offline scenario setup tests in Lua 5.3 and 5.4 (Docker).
set -euo pipefail
cd "$(dirname "$0")/../.."
L=mod/Mods/BG3AI/ScriptExtender/Lua
for img in nickblah/lua:5.3 nickblah/lua:5.4; do
  echo "== $img"
  docker run --rm -v "$PWD":/repo:ro -w /repo "$img" sh -c "
    luac -p $L/Shared/Switches.lua $L/Server/Scenario.lua || exit 1
    lua tools/dev/test_scenario.lua $L"
done
