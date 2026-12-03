-- Offline tests for Client/UI.lua's loca handle reads (F-live: on bg3se a view model's TranslatedString comes back as
-- its handle, "h86de77a5g...", for dialogue speakers and level-up spell/selector names, where bg3le gave the text):
-- on bg3se (Ext.UI.Defer) UI.clean reads a handle-shaped string as its text through Ext.Loca.GetTranslatedString; any
-- other string, every string where Ext.Loca is missing or has no text for the handle, and every string on bg3le, is as
-- before.
--   lua tools/dev/test_ui_loca.lua mod/Mods/BG3AI/ScriptExtender/Lua
local LUA = arg[1] or "mod/Mods/BG3AI/ScriptExtender/Lua"
local pass, fail = 0, 0
local function ok(cond, name)
    if cond then pass = pass + 1; print("ok   " .. name) else fail = fail + 1; print("FAIL " .. name) end
end

local H = "h5c7a28e3g1b2cg4d5eg8f90g1234567890ab"
local TEXT = { [H] = "<LSTag Type=\"Spell\" Tooltip=\"BurningHands\">Burning Hands</LSTag>",
    h86de77a5g0000g0000g0000g000000000000 = "Zevlor", h00000000g0000g0000g0000g000000000001 = "" }
local asked = {}
Ext = {
    UI = { GetRoot = function() return nil end },
    Utils = { MonotonicTime = function() return 0 end },
    Events = { Tick = { Subscribe = function() end } },
    Loca = { GetTranslatedString = function(h) asked[#asked + 1] = h return TEXT[h] or "" end },
}
BG3AI = { RPC = { register = function() end } }
dofile(LUA .. "/Client/UI.lua")
local UI = BG3AI.UI

-- bg3le (no Ext.UI.Defer): every string as before, handles too (bg3le's character creation shows the default
-- character name as a handle: published v0.11 transcripts), and Loca is never asked: Linux output byte-identical.
ok(UI.clean(H) == H and UI.clean("h86de77a5g0000g0000g0000g000000000000") == "h86de77a5g0000g0000g0000g000000000000"
   and UI.clean(H .. ";1") == H .. ";1" and #asked == 0, "bg3le: a handle stays the handle, Loca not asked")

Ext.UI.Defer = function(f) f() end -- bg3se from here on
ok(UI.clean(H) == "Burning Hands", "a spell name handle reads as its text, markup stripped: " .. tostring(UI.clean(H)))
ok(UI.clean("h86de77a5g0000g0000g0000g000000000000") == "Zevlor", "a speaker handle reads as the name")
ok(UI.clean(H .. ";1") == "Burning Hands" and asked[#asked] == H, "a versioned handle (;1) is asked without it")
asked = {}
ok(UI.clean("  Gale <i>of Waterdeep</i> ") == "Gale of Waterdeep" and #asked == 0, "text is as before, Loca not asked")
ok(UI.clean("h5c7a28e3 is not a handle") == "h5c7a28e3 is not a handle" and #asked == 0, "a handle-ish prefix: text")
ok(UI.clean("h00000000g0000g0000g0000g000000000001") == "h00000000g0000g0000g0000g000000000001",
   "a handle with no text stays the handle")
ok(UI.clean("ls::TranslatedStringRepository::s_HandleUnknown") == nil, "the unknown-handle marker is still nil")
Ext.Loca.GetTranslatedString = function() error("no such handle") end
ok(UI.clean(H) == H, "a Loca that raises: the handle")
Ext.Loca = nil
ok(UI.clean(H) == H, "no Ext.Loca: the handle, as before")
ok(UI.loca(42) == 42 and UI.clean(42) == nil, "non-strings pass through")

-- A ResStr_ key (bg3se's dialogue speaker, F-live 22:06): read on bg3se (Ext.UI.Defer) only; bg3le keeps it.
Ext.Loca = { GetTranslatedString = function(h) return ({ ResStr_2776820842 = "Shadowheart" })[h] or "" end }
Ext.UI.Defer = nil
ok(UI.clean("ResStr_2776820842") == "ResStr_2776820842", "bg3le (no Ext.UI.Defer): a ResStr_ key stays as it is")
Ext.UI.Defer = function(f) f() end
ok(UI.clean("ResStr_2776820842") == "Shadowheart", "bg3se: a ResStr_ speaker key reads as the name")
ok(UI.clean("ResStr_2776820842x") == "ResStr_2776820842x" and UI.clean("ResStr_1") == "ResStr_1",
   "bg3se: not a ResStr_ key, or one with no text: as before")

print(string.format("ui_loca: %d passed, %d failed", pass, fail))
if fail > 0 then os.exit(1) end
