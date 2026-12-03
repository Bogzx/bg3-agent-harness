-- Offline test: ui.new_game (Client/ProgressionCC.lua) over a fake main menu, difficulty page (DMSettings) and
-- character creation whose Noesis proxies live for one game tick, as bg3se's do: a preset read in one tick and
-- used in a later one fails "lifetime has expired" (F-live 22:19: new_game failed at "start" with UI.lua:628 "Param
-- 1: got Noesis::BaseComponent whose lifetime has expired"). Run: tools/dev/test_new_game_se.sh
local L = arg[1] or "mod/Mods/BG3AI/ScriptExtender/Lua"
local fails = 0
local function check(cond, what)
    if not cond then fails = fails + 1 print("FAIL " .. what) else print("ok   " .. what) end
end

local now, tick = 0, 0
local EXPIRED = "Param 1: got Noesis::BaseComponent whose lifetime has expired"

-- A proxy made in this tick; any use in a later tick raises like bg3se.
local function proxy(type_, props)
    local o = { _t = type_, _p = props, _tick = tick }
    function o.alive(self) return self._tick == tick end
    function o.GetProperty(self, k)
        if not self:alive() then error(EXPIRED) end
        return self._p[k]
    end
    function o.SetProperty(self, k, v)
        if not self:alive() then error(EXPIRED) end
        self._p[k] = v
    end
    return o
end

local TITLES = { "Explorer", "Balanced", "Tactician", "Honour", "Custom" }
local G
local function reset()
    G = { page = "MainMenu", commands = {}, selected = nil }
end

-- Every read of a widget's DataContext gives this tick's proxies (bg3se pushes a new one per read).
local function dataContext(name)
    if name == "MainMenu" then return proxy("gui::DCMainMenu", {}) end
    if name == "DMSettings" then
        local presets = {}
        for i, t in ipairs(TITLES) do
            presets[i] = proxy("ls.VMDifficultyPreset", { Title = t, IsCustom = t == "Custom" })
        end
        return proxy("gui::DCDMSettings", { Presets = presets, PresetSelectedIndex = G.selected })
    end
    if name == "CharacterCreation" then
        return proxy("gui::DCCharacterCreation", { SelectableOrigins = { proxy("ls.VM", { Name = "Custom" }) } })
    end
end

local function widgetEl(name)
    local el = { name = name }
    return setmetatable(el, { __index = function(_, k) if k == "DataContext" then return dataContext(name) end end })
end

BG3AI = {}
local handlers, jobs = {}, {}
BG3AI.RPC = {
    register = function(n, f) handlers[n] = f end,
    now_ms = function() return now end,
    start_job = function(kind) local j = { id = #jobs + 1, kind = kind } jobs[#jobs + 1] = j return j end,
    finish_job = function(j, st, res, err) j.status, j.result, j.error = st, res, err end,
}
BG3AI.UI = {
    pcall = pcall,
    prop = function(o, k) if o == nil then return nil end return o:GetProperty(k) end,
    props = function(o) return o and o._p or {} end,
    path = function(o, p) if o == nil then return nil end return o:GetProperty(p) end,
    typeName = function(o) return type(o) == "table" and o._t or nil end,
    clean = function(s) return s end,
    widgets = function() return { { name = G.page, el = widgetEl(G.page) } } end,
    widget = function(n) return n == G.page and widgetEl(n) or nil end,
    isVisible = function() return true end,
    findAll = function() return {} end,
    byName = function() return nil end,
    items = function(coll)
        local i = 0
        return function()
            i = i + 1
            if type(coll) == "table" and coll[i] ~= nil then return i, coll[i] end
            return nil
        end
    end,
    count = function(coll) return type(coll) == "table" and #coll or 0 end,
    -- UI.execute's own check of a Noesis parameter (UI.lua isNoesis) raises on an expired proxy.
    command = function(o, n, arg)
        if not o:alive() then error(EXPIRED) end
        if type(arg) == "table" and arg.alive and not arg:alive() then error(EXPIRED) end
        G.commands[#G.commands + 1] = { n, arg and arg._p.Title }
        if n == "StartGameCommand" then G.page = "DMSettings" end
        if n == "StartNewGame" or n == "StartNewCustomGame" then G.page = "CharacterCreation" end
        return true
    end,
}
Ext = { Require = function(p) return dofile(L .. "/" .. p) end }
dofile(L .. "/Client/Progression.lua")

local function newGame(args)
    reset()
    local j = jobs[handlers["ui.new_game"](args).job]
    for _ = 1, 4000 do
        if j.status then break end
        now, tick = now + 16, tick + 1
        j.on_tick(j)
    end
    return j
end

-- 1. Explorer: the preset used by Start is read in Start's own tick, not kept from the difficulty step.
local j = newGame({ difficulty = "Explorer" })
check(j.status == "done", "explorer: done (" .. tostring(j.error) .. ")")
check(j.result and j.result.difficulty == "Explorer", "explorer: result.difficulty = Explorer")
local start = G.commands[#G.commands]
check(start and start[1] == "StartNewGame" and start[2] == "Explorer",
    "explorer: StartNewGame with the Explorer preset (" .. tostring(start and start[1]) .. ", "
    .. tostring(start and start[2]) .. ")")

-- 2. Tactician (index 3): the right preset by index, not the first one.
j = newGame({ difficulty = "Tactician" })
start = G.commands[#G.commands]
check(j.status == "done" and start[2] == "Tactician", "tactician: StartNewGame with the Tactician preset ("
    .. tostring(start[2]) .. ", " .. tostring(j.error) .. ")")

-- 3. Custom: StartNewCustomGame with the custom preset.
j = newGame({ difficulty = "Custom" })
start = G.commands[#G.commands]
check(j.status == "done" and start[1] == "StartNewCustomGame" and start[2] == "Custom", "custom: StartNewCustomGame ("
    .. tostring(start[1]) .. ", " .. tostring(start[2]) .. ", " .. tostring(j.error) .. ")")

print(fails == 0 and "ALL OK" or (fails .. " FAILED"))
os.exit(fails == 0 and 0 or 1)
