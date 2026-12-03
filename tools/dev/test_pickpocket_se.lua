-- Offline tests of ui.pickpocket's Steal on bg3se (Client/ServicesItems.lua). Live 22:15: StealBtn's command ran and
-- nothing came (as on bg3le, where the bridge clicks); the game's Enter key with the item selected stole. On bg3se
-- (Ext.UI.Defer) the press is Ext.Input.InjectKeyPress("RETURN"), a select-only refusal says steal_by_key, and a
-- window that closes after the key is reported closed. bg3le presses StealBtn as before.
--   lua tools/dev/test_pickpocket_se.lua mod/Mods/BG3AI/ScriptExtender/Lua
local LUA = arg[1] or "mod/Mods/BG3AI/ScriptExtender/Lua"
local pass, fail = 0, 0
local function ok(cond, name)
    if cond then pass = pass + 1; print("ok   " .. name) else fail = fail + 1; print("FAIL " .. name) end
end

local function obj(p)
    local o = { _p = p }
    function o.GetProperty(self, k) return self._p[k] end
    return o
end

local clock, ticks, keys, presses, open, roll, stale, rows2
local RPC

local function load(se)
    clock, ticks, keys, presses, open, stale = 1000, {}, {}, 0, true, 0
    roll = obj({ Chance = 0.54, DifficultyCheck = 12, Finished = false })
    Ext = {
        IsServer = function() return false end,
        UI = { GetRoot = function() return nil end, Defer = se and function(f) f() end or nil },
        Input = { InjectKeyPress = function(k) keys[#keys + 1] = k end },
        Utils = { MonotonicTime = function() return clock end, Print = function() end, PrintWarning = function() end },
        Events = { Tick = { Subscribe = function(_, f) ticks[#ticks + 1] = f end } },
        Json = { Parse = function() return nil end, Stringify = function(v) return v end },
    }
    BG3AI = { Util = {} }
    dofile(LUA .. "/Shared/RPC.lua")
    dofile(LUA .. "/Client/UI.lua")
    RPC = BG3AI.RPC
    local UI = BG3AI.UI
    local cmd = { CanExecute = function() return true end, Execute = function() presses = presses + 1 end }
    local btn = { Command = cmd, IsEnabled = true }
    -- a closed window's objects are freed widgets on bg3se: any touch after the close is counted (live 00:12: the
    -- game crashed on SetProperty through such a proxy)
    local lb = { SetProperty = function() if not open then stale = stale + 1 end end }
    local dc = obj({ Roll = roll, CanSteal = true })
    local get = dc.GetProperty
    function dc.GetProperty(self, k) if not open then stale = stale + 1 end return get(self, k) end
    UI.byName = function(_, name)
        if name == "StealBtn" then return btn end
        if name == "inventoryListBox" then return lb end
    end
    BG3AI.Services = { inner = {
        try = function(f) return f() end,
        visibleWidget = function() return open and { DataContext = dc } or nil end,
        memoized = function() return { lb = lb, rows = rows2 or { { i = 0, view = { name = "Ring" } } } } end,
        waitJob = function(kind, timeout_ms, fn)
            local j = RPC.start_job(kind, { timeout_ms = timeout_ms, on_tick = function(jb)
                local st, res, e = fn(jb)
                if st then RPC.finish_job(jb, st, res, e) end
            end })
            return { job = j.id }
        end } }
    dofile(LUA .. "/Client/ServicesItems.lua")
end

local function run(args, between)
    local j = RPC.jobs[RPC.ops["ui.pickpocket"](args).job]
    for _ = 1, 20 do
        if j.status ~= "running" then break end
        for _, f in ipairs(ticks) do f() end
        clock = clock + 150
        if between then between() end
    end
    return j
end

-- bg3se
load(true)
local j = run({ take = "Ring", min_chance = 101 })
ok(j.status == "failed" and j.result.steal_by_key == true and #keys == 0 and presses == 0,
   "bg3se select-only: refused below min_chance, says steal_by_key, nothing pressed")
j = run({ take = "Ring" }, function() if #keys > 0 then open = false end end)
ok(j.status == "done" and j.result.closed == true and j.result.chance == 54,
   "bg3se: a window gone after the key: closed")
ok(#keys == 1 and keys[1] == "RETURN" and presses == 0, "bg3se: Steal is the Enter key, StealBtn not pressed")
load(true)
j = run({ take = "Ring" }, function()
    if #keys > 0 then roll._p.Finished, roll._p.Success, roll._p.RolledNumber = true, true, 17 end
end)
ok(j.status == "done" and j.result.success == true and j.result.rolled == 17 and j.result.closed == nil,
   "bg3se: the roll read after the key, as before")

-- bg3se: the window closes while its pockets are listed (another call closed it): the job stops at once and
-- touches nothing of the closed window
rows2 = { { i = 0, view = { name = "Ring" } }, { i = 1, view = { name = "Dagger" } } }
load(true)
j = run({}, function() open = false end)
ok(j.status == "failed" and tostring(j.error):find("no pickpocket window", 1, true) ~= nil,
   "bg3se: a window closed during the listing fails 'no pickpocket window'")
ok(stale == 0, "bg3se: nothing of the closed window is read or set after it closed (" .. stale .. " touches)")
load(true)
j = run({})
ok(j.status == "done" and #j.result.items == 2 and stale == 0, "bg3se: an open window is listed as before")
rows2 = nil

-- bg3le: StealBtn's command, no key, no steal_by_key
load(false)
j = run({ take = "Ring", min_chance = 101 })
ok(j.status == "failed" and j.result.steal_by_key == nil, "bg3le select-only: no steal_by_key")
run({ take = "Ring" })
ok(presses == 1 and #keys == 0, "bg3le: StealBtn pressed, no key")

print(string.format("pickpocket_se: %d passed, %d failed", pass, fail))
if fail > 0 then os.exit(1) end
