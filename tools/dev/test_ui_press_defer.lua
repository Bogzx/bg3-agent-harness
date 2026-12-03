-- Offline tests of the bg3se command path (F-live 20:12: a command's Execute from the bridge's eval returned OK and
-- the game did nothing; inside Ext.UI.Defer it worked): Client/UI.lua's execute() queues the Execute in Defer when
-- our code is not already inside a Defer callback (Shared/RPC.lua RPC.deferNeeded), runs it at once inside one (job
-- ticks, rpc_defer) and on bg3le (no Defer); ui.dismiss closes a one-button box through DataContext.Actions[1] on
-- bg3se and presses the button on bg3le.
--   lua tools/dev/test_ui_press_defer.lua mod/Mods/BG3AI/ScriptExtender/Lua
local LUA = arg[1] or "mod/Mods/BG3AI/ScriptExtender/Lua"
local pass, fail = 0, 0
local function ok(cond, name)
    if cond then pass = pass + 1; print("ok   " .. name) else fail = fail + 1; print("FAIL " .. name) end
end

local queue, prints, ticks, requests
local boxes = 0
local function flush()
    local q = queue
    queue = {}
    for _, f in ipairs(q) do f() end
    return #q
end

-- defer: Ext.UI.Defer exists (bg3se's client); refuse: Defer raises
local function load(opts)
    queue, prints, ticks, requests = {}, {}, {}, {}
    Ext = {
        IsServer = function() return false end,
        Utils = {
            MonotonicTime = function() return 1000 end,
            Print = function(m) prints[#prints + 1] = m end,
            PrintWarning = function(m) prints[#prints + 1] = "WARN " .. m end,
            GetGameState = function() return "Running" end,
        },
        Events = { Tick = { Subscribe = function(_, f) ticks[#ticks + 1] = f end } },
        Json = { Parse = function(s) return requests[s] end, Stringify = function(v) return v end },
        UI = opts.defer and {
            Defer = function(f)
                if opts.refuse then error("no UI") end
                queue[#queue + 1] = f
            end,
            GetRoot = function() return nil end,
            -- bg3se's Ext.UI.Box: a box per call (frame = the box's frame); an integer out of Int32 raises
            Box = function(v)
                if type(v) == "number" and v > 2147483647 then error("integer out of range") end
                boxes = boxes + 1
                return { Type = "BoxedValue", v = v, n = boxes }
            end,
        } or { GetRoot = function() return nil end },
    }
    BG3AI = {}
    dofile(LUA .. "/Shared/RPC.lua")
    dofile(LUA .. "/Client/UI.lua")
    return BG3AI.RPC, BG3AI.UI
end

local function tick() for _, f in ipairs(ticks) do f() end end
local nreq = 0
local function req(op, args)
    nreq = nreq + 1
    local key = "req" .. nreq .. op
    requests[key] = { op = op, args = args or {} }
    return key
end

-- An ICommand: runs = the params Execute got; can = CanExecute's answer.
local function command(can)
    local c = { runs = {}, can = can ~= false }
    function c.CanExecute(self, _) return self.can end
    function c.Execute(self, p)
        if self.boom then error("engine said no", 0) end
        self.runs[#self.runs + 1] = p or "nil"
    end
    return c
end
local PARAM = { Type = "ls::BoxedValue" } -- a Noesis object (UI.typeName reads its Type)

-- 1. bg3le's client (no Defer): Execute runs at once, as before
local RPC, UI = load({})
ok(RPC.deferNeeded and RPC.deferNeeded() == nil, "bg3le: no Defer needed")
local c = command()
local r, err = UI.execute(c, PARAM)
ok(r == true and err == nil and #c.runs == 1 and c.runs[1] == PARAM and #queue == 0, "bg3le: executed at once")

-- 2. bg3se, a direct op (outside Defer): queued for the UI's update, then executed once with its parameter
RPC, UI = load({ defer = true })
ok(RPC.deferNeeded and RPC.deferNeeded() == Ext.UI.Defer, "bg3se outside Defer: Defer needed")
c = command()
UI.frame = 5
r, err = UI.execute(c, PARAM)
ok(r == true and err == nil, "bg3se: answered ok (queued)")
ok(#c.runs == 0 and #queue == 1, "bg3se: nothing executed before the UI's update")
ok(UI.lastCommandFrame == 5, "the quiet window starts at the call")
flush()
ok(#c.runs == 1 and c.runs[1] == PARAM, "bg3se: executed in the Defer callback with its parameter")
flush()
ok(#c.runs == 1, "and only once")

-- dry and CanExecute false queue nothing
c = command()
r = UI.execute(c, PARAM, true)
ok(r == true and #queue == 0 and #c.runs == 0, "dry: CanExecute only, nothing queued")
c = command(false)
r, err = UI.execute(c, nil)
ok(r == false and err == "command cannot execute now" and #queue == 0, "CanExecute false: refused, nothing queued")

-- the deferred Execute's own failure is logged
c = command()
c.boom = true
r = UI.execute(c, nil)
flush()
ok(r == true and prints[#prints]:find("deferred Execute failed: engine said no", 1, true) ~= nil,
   "a deferred Execute that raises is logged: " .. tostring(prints[#prints]))

-- 3. bg3se inside our own Defer callbacks: a job tick and an rpc_defer op execute at once (no second hop)
c = command()
local job = RPC.start_job("ui.x", {})
job.on_tick = function() UI.execute(c, nil) end
tick()
ok(#c.runs == 0 and #queue == 1, "the job tick itself waits for the UI")
flush()
ok(#c.runs == 1 and #queue == 0, "inside the deferred job tick: executed at once")
ok(RPC.inDefer == false, "inDefer reset after the tick")
c = command()
RPC.register("t.press", function() return UI.execute(c, nil) end)
local t = BG3AI.rpc_defer(req("t.press"))
flush()
local ans = BG3AI.rpc_take(t.ticket)
ok(ans.ok and #c.runs == 1 and #queue == 0, "inside an rpc_defer op: executed at once")

-- an op that raises inside Defer still resets inDefer
RPC.register("t.raise", function() error("bad", 0) end)
t = BG3AI.rpc_defer(req("t.raise"))
flush()
ok(RPC.inDefer == false and BG3AI.rpc_take(t.ticket).error == "bad", "inDefer reset after an op that raised")

-- 4. sys.ui_defer off: today's path (live A/B)
RPC.ops["sys.ui_defer"]({ on = false })
c = command()
UI.execute(c, nil)
ok(#c.runs == 1 and #queue == 0, "ui_defer off: executed at once")
RPC.ops["sys.ui_defer"]({ on = true })

-- 5. Defer refuses: the command is refused (nothing ran)
UI = select(2, load({ defer = true, refuse = true }))
c = command()
r, err = UI.execute(c, nil)
ok(r == false and err:find("Ext.UI.Defer refused the command", 1, true) ~= nil and #c.runs == 0,
   "a refused Defer: refused, said so")

-- 5b. a plain (string/number/boolean) parameter: bg3le refuses it as before; bg3se boxes it (Ext.UI.Box) where the
-- command runs: in the Defer callback when deferred, so the box is of that frame
UI = select(2, load({}))
c = command()
r, err = UI.execute(c, "CloseGameMenu")
ok(r == false and err:find("bg3le can only pass Noesis objects", 1, true) ~= nil and #c.runs == 0,
   "bg3le: a string parameter is refused as before")
RPC, UI = load({ defer = true })
c = command()
local seen
c.CanExecute = function(_, p) seen = p return true end
r = UI.execute(c, "CloseGameMenu")
ok(r == true and seen and seen.Type == "BoxedValue" and seen.v == "CloseGameMenu", "bg3se: CanExecute gets a box")
ok(#c.runs == 0 and #queue == 1, "bg3se: queued")
local before = boxes
flush()
ok(#c.runs == 1 and c.runs[1].v == "CloseGameMenu" and c.runs[1].n == before + 1,
   "bg3se: Execute gets a box made in the Defer callback (not the one from the call's frame)")
c = command()
job = RPC.start_job("ui.y", {})
job.on_tick = function() UI.execute(c, 3) end
tick()
flush()
ok(#c.runs == 1 and c.runs[1].Type == "BoxedValue" and c.runs[1].v == 3, "inside a deferred job tick: boxed, at once")
c = command()
r, err = UI.execute(c, 2 ^ 40)
ok(r == false and err:find("Ext.UI.Box refused", 1, true) ~= nil and #queue == 0 and #c.runs == 0,
   "a value Box refuses: refused, nothing queued")
r, err = UI.execute(command(), {})
ok(r == false and err:find("Noesis objects", 1, true) ~= nil, "a Lua table is never boxed")
-- SE v33 Release has Defer but no Box (live 22:06): refused, and the reason names the missing Box, not bg3le
RPC, UI = load({ defer = true })
Ext.UI.Box = nil
c = command()
r, err = UI.execute(c, "CloseWidget")
ok(r == false and err:find("no Ext.UI.Box", 1, true) ~= nil and #queue == 0 and #c.runs == 0,
   "bg3se without Box: a string parameter is refused, saying Box is missing")

-- 6. ui.dismiss on a one-button box (the tamper box: one Accept)
-- A mock view model / element: GetProperty reads its fields; a collection has Count + At (bg3le's shape).
local function vm(fields)
    fields.GetProperty = function(self, n) return rawget(self, n) end
    return fields
end
local function coll(items)
    return {
        At = function(_, i) return items[i] end,
        GetProperty = function(_, n) if n == "Count" then return #items end end,
    }
end
local function dismissWith(opts)
    RPC, UI = load({ defer = opts.defer })
    local action = command()
    local buttonCmd = command()
    local dc = vm({ Type = "gui::DCMessageBox" })
    if opts.actions ~= false then
        dc.Actions = coll({ vm({ Type = "ls::VMAction", ActionCommand = action, ActionCommandParameter = PARAM }) })
    end
    local btn = { Type = "ls::LSButton", Command = buttonCmd, IsEnabled = true }
    local box = vm({ Type = "ls::UIWidget", IsVisible = true, DataContext = dc })
    UI.widgetMap = function() return { Dialog_box = { name = "Dialog_box", el = box } } end
    UI.findAll = function(_, pred) return pred == UI.isButton and { btn } or {} end
    UI.allText = function(e) return e == btn and "Accept" or nil end
    BG3AI.UIState = { popup = function() return { title = "Warning!", buttons = { "Accept" } } end }
    BG3AI.UIActions = {}
    dofile(LUA .. "/Client/UISettings.lua")
    local res = RPC.ops["ui.dismiss"]({})
    flush()
    return res, action, buttonCmd
end

local res, action, buttonCmd = dismissWith({ defer = true })
ok(res.closed and res.closed[1] and res.closed[1].how == "action:1", "bg3se: closed through Actions[1]")
ok(#action.runs == 1 and action.runs[1] == PARAM and #buttonCmd.runs == 0,
   "bg3se: the action's command ran (deferred) with its parameter; the button's did not")

res, action, buttonCmd = dismissWith({ defer = false })
ok(res.closed and res.closed[1] and res.closed[1].how == "press:Accept", "bg3le: pressed the button")
ok(#buttonCmd.runs == 1 and #action.runs == 0, "bg3le: the button's command ran, as before")

local res3, _, button3 = dismissWith({ defer = true, actions = false })
ok(res3.closed and res3.closed[1] and res3.closed[1].how == "press:Accept" and #button3.runs == 1,
   "bg3se without Actions on the box: the button (deferred)")

print(string.format("ui_press_defer: %d passed, %d failed", pass, fail))
if fail > 0 then os.exit(1) end
