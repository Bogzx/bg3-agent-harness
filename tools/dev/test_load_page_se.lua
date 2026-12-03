-- Offline tests for Client/UIActionsMenu.lua's bg3se load (Ext.UI.Defer present: Windows). F-live 19:56 / row 7 /
-- 20:48: Steam Cloud put the owner's ~110 saves above ours on a virtualized page, and the game filed our save under
-- 'Claude' while the caller asked for 'Tav' (the LeaderName); a menu load of the unmodified save keeps BG3AI after the
-- Mod Verification box's Start Game. So on bg3se the save is found by its title in DCSavegames.ExistingSaves (drawn or
-- not), selected as the page's SelectedSave, then LoadSaveBtn and StartGameButton are pressed. MENU.load's tick is
-- driven through stubbed UI calls on a fake Load page. Live 2026-12-04 01:36: the pane and the Load button follow
-- DCSavegames.SelectedSave (the newest save when the page opens); a view model's IsSelected=true moved neither, so
-- load_game failed "the info pane did not show the selected save" and a Load press loaded the newest save.
--   lua tools/dev/test_load_page_se.lua mod/Mods/BG3AI/ScriptExtender/Lua
local LUA = arg[1] or "mod/Mods/BG3AI/ScriptExtender/Lua"
local pass, fail = 0, 0
local function ok(cond, name)
    if cond then pass = pass + 1; print("ok   " .. name) else fail = fail + 1; print("FAIL " .. name) end
end

-- the fake game
local clock, state, tick, registered = 0, "Menu", nil, {}
local pageOpensAt, pageUp, mvAt, mvUp, mvDelay, startLoads, presses, sets, loaded
local saves, dc, page, mv
local function vm(title, time)
    local v = { Title = title, TimeString = time, Validity = "Valid", IsSelected = false }
    v.SetProperty = function(self, k, val)
        sets[#sets + 1] = { vm = self, k = k, v = val }
        self[k] = val
    end
    return v
end
local function button(name, onPress) return { Name = name, onPress = onPress } end
page = { Name = "LoadGame" }
page.load = button("LoadSaveBtn", function()
    loaded = dc.SelectedSave   -- the game loads the page's selected save
    pageUp = false
    mvAt = clock + mvDelay
end)
mv = { Name = "ModVerification" }
mv.start = button("StartGameButton", function()
    if startLoads then state = "LoadLevel" end
    mvUp = false
end)
local paneDateEl = { Name = "Date" }

Ext = {
    Utils = { MonotonicTime = function() return clock end, Print = function() end, PrintWarning = function() end,
        GetGameState = function() return state end },
    Input = { InjectKeyPress = function(k) presses[#presses + 1] = "key:" .. k end },
    UI = { Defer = function(f) f() end },
}
local UI = {
    widget = function(n)
        if n == "LoadGame" and pageUp and pageOpensAt and clock >= pageOpensAt then return page end
        if n == "ModVerification" and (mvUp or (mvAt and clock >= mvAt and mvUp == nil)) then
            mvUp = true
            return mv
        end
    end,
    widgets = function() return {} end,
    isVisible = function() return true end,
    pcall = function(f, ...) return pcall(f, ...) end,
    dc = function(n) if n == "LoadGame" then return dc end return {} end,
    get = function(o, k) if type(o) == "table" then return o[k] end end,
    count = function(c) return c and #c or 0 end,
    at = function(c, i) return c and c[i] end,
    anyDC = function() return {} end,
    command = function(_, cmd)
        if cmd == "OpenLoadGameDialog" then pageOpensAt, pageUp = clock + 200, true end
        return true
    end,
    byName = function(el, n)
        if el == page and n == "LoadSaveBtn" then return page.load end
        if el == mv and n == "StartGameButton" then return mv.start end
    end,
    press = function(b)
        if not b then return false, "no element" end
        presses[#presses + 1] = b.Name
        b.onPress()
        return true
    end,
    -- the info pane shows the selected save's time
    find = function(_, pred)
        if pred(paneDateEl) then return paneDateEl end
    end,
    name = function(e) return e.Name end,
    typeName = function(e) return e == paneDateEl and "TextBlock" or nil end,
    text = function(e)
        if e ~= paneDateEl then return nil end
        return dc.SelectedSave and dc.SelectedSave.TimeString
    end,
    findAll = function() error("bg3se must not walk the drawn page") end,
}
BG3AI = { RPC = { register = function(n, f) registered[n] = f end, now_ms = function() return clock end }, UI = UI,
    UIActions = { inner = { check = function() end,
        try = function(f, ...) local okc, r = pcall(f, ...) if okc then return r end end,
        waitJob = function(_, _, fn) tick = fn return {} end } } }
dofile(LUA .. "/Client/UIActionsMenu.lua")
local A = BG3AI.UIActions
A.LOAD_ENABLED = true

-- 110 owner saves (PROMPTIUS, Claude) and ours at #66, as on the test machine
local function ownerSaves(n)
    local out = {}
    for i = 1, n do
        out[i] = vm((i % 2 == 0 and "PROMPTIUS " or "Claude ") .. i, string.format("01/11/2026 10:%02d", i % 60))
    end
    return out
end
local function setup(list, opts)
    opts = opts or {}
    clock, state, pageOpensAt, pageUp, mvAt, mvUp = 0, "Menu", nil, false, nil, nil
    mvDelay, startLoads = opts.mvDelay or 300, opts.startLoads ~= false
    presses, sets, loaded = {}, {}, nil
    saves = list
    dc = { ExistingSaves = saves, SelectedSave = saves[1] }   -- the newest is selected when the page opens
    dc.SetProperty = function(self, k, val)
        sets[#sets + 1] = { vm = self, k = k, v = val }
        self[k] = val
    end
end
local function runLoad(args)
    registered["ui.menu"](args)
    local job = {}
    while clock <= 30000 do
        local status, res = tick(job)
        if status then return { status = status, res = res or {}, job = job, t = clock } end
        clock = clock + 80
    end
    return { status = "timeout", res = {}, job = job, t = clock }
end
local GROVE = "Tav-1522126493__SCN-fight_act1_grove_gate"
local AT = { y = 2026, m = 10, d = 22, H = 7, M = 15 }

-- 1. our save at #66 behind 110 owner saves, asked for under 'Tav' (the game files it under 'Claude')
local list = ownerSaves(110)
table.insert(list, 66, vm("SCN-fight_act1_grove_gate", "22/10/2026 07:15"))
setup(list)
local r = runLoad({ action = "load", name = GROVE, owner = "Tav", index = 1, date = AT })
ok(r.status == "done" and r.res.loading == true and r.res.picked == 66,
    "found by title at #66 and loading (" .. r.status .. ": " .. tostring(r.res.error or r.res.picked) .. ")")
ok(table.concat(presses, ",") == "LoadSaveBtn,StartGameButton",
    "pressed Load, then Start Game: " .. table.concat(presses, ","))
ok(#sets == 1 and sets[1].vm == dc and sets[1].k == "SelectedSave" and sets[1].v == list[66],
    "only the page's SelectedSave was set, to our save (" .. #sets .. " sets)")
ok(loaded == list[66], "the Load press loaded our save, not the newest (" .. tostring(loaded and loaded.Title) .. ")")
for i, s in ipairs(list) do if i ~= 66 and s.IsSelected then ok(false, "owner save #" .. i .. " selected") end end

-- 2. the Mod Verification box comes up 1 s after the page closed: still pressed, not "done" early
setup(list, { mvDelay = 1000 })
r = runLoad({ action = "load", name = GROVE, date = AT })
ok(r.status == "done" and table.concat(presses, ",") == "LoadSaveBtn,StartGameButton",
    "a late Mod Verification box is still answered: " .. table.concat(presses, ","))

-- 3. a save the game loads without the box (it lists BG3AI): done once nothing is up for 2 s
setup(list, { mvDelay = 1e9 })
r = runLoad({ action = "load", name = GROVE, date = AT })
ok(r.status == "done" and table.concat(presses, ",") == "LoadSaveBtn", "no box: done after the Load press")

-- 4. two saves with our title: the date picks one; without a date it refuses to guess and selects nothing
list = ownerSaves(20)
list[5] = vm("SCN-fight_act1_grove_gate", "21/10/2026 09:00")
list[12] = vm("SCN-fight_act1_grove_gate", "22/10/2026 07:15")
setup(list)
r = runLoad({ action = "load", name = GROVE, date = AT })
ok(r.status == "done" and r.res.picked == 12, "the date picks #12 of two (" .. tostring(r.res.picked) .. ")")
setup(list)
r = runLoad({ action = "load", name = GROVE })
ok(r.status == "failed" and tostring(r.res.error):find("2 saves titled", 1, true) ~= nil and #sets == 0,
    "two matches, no date: refused, nothing selected (" .. tostring(r.res.error) .. ")")

-- 5. absent: fails once the model's count settled, with the facts
setup(ownerSaves(110))
r = runLoad({ action = "load", name = GROVE, date = AT })
local absent = "no save titled 'SCN-fight_act1_grove_gate' at that time"
ok(r.status == "failed" and tostring(r.res.error):find(absent, 1, true)
    and tostring(r.res.error):find("110 saves", 1, true) ~= nil and r.t < 6000 and #presses == 0,
    "absent: the facts error, nothing pressed (" .. tostring(r.res.error) .. ", " .. r.t .. " ms)")

-- 6. an explicit title wins over the folder's suffix
list = ownerSaves(10)
list[3] = vm("QuickSave 4", "22/10/2026 07:15")
setup(list)
r = runLoad({ action = "load", name = "Claude-1__QuickSave_4", title = "QuickSave 4", date = AT })
ok(r.status == "done" and r.res.picked == 3, "args.title is the title searched")

-- 6b. no date: verified by the page's SelectedSave (title and time), loaded
list = ownerSaves(30)
list[17] = vm("SCN-fight_act1_grove_gate", "22/10/2026 07:15")
setup(list)
r = runLoad({ action = "load", name = GROVE })
ok(r.status == "done" and r.res.picked == 17 and loaded == list[17], "no date: selected and loaded #17 ("
    .. r.status .. ": " .. tostring(r.res.error or (loaded and loaded.Title)) .. ")")

-- 7. Start Game pressed and the game doesn't load: a clear failure, not a timeout
list = ownerSaves(10)
list[7] = vm("SCN-fight_act1_grove_gate", "22/10/2026 07:15")
setup(list, { startLoads = false })
mv.start.onPress = function() end -- the box stays up
r = runLoad({ action = "load", name = GROVE, date = AT })
ok(r.status == "failed" and tostring(r.res.error):find("Start Game", 1, true) ~= nil
    and select(2, table.concat(presses, ","):gsub("StartGameButton", "")) == 2,
    "Start Game twice, then a failure naming it (" .. tostring(r.res.error) .. ")")

print(string.format("load_page_se: %d passed, %d failed", pass, fail))
if fail > 0 then os.exit(1) end
