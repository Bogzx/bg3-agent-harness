-- Offline tests of Shared/RPC.lua's bg3se Noesis rule (Ext.UI.Defer): the client's job ticks run inside Defer, at most
-- one queued; BG3AI.rpc_defer / rpc_take run an op inside Defer behind a ticket; without Defer (bg3le, the server)
-- both run at once as before; sys.ui_defer turns it off.
--   lua tools/dev/test_rpc_defer.lua mod/Mods/BG3AI/ScriptExtender/Lua
local LUA = arg[1] or "mod/Mods/BG3AI/ScriptExtender/Lua"
local pass, fail = 0, 0
local function ok(cond, name)
    if cond then pass = pass + 1; print("ok   " .. name) else fail = fail + 1; print("FAIL " .. name) end
end

local queue, prints, ticks, requests
local function flush()
    local q = queue
    queue = {}
    for _, f in ipairs(q) do f() end
    return #q
end

-- server: a server context; defer: Ext.UI.Defer exists (bg3se's client); refuse: Defer raises
local function load(opts)
    queue, prints, ticks, requests = {}, {}, {}, {}
    Ext = {
        IsServer = function() return opts.server == true end,
        Utils = {
            MonotonicTime = function() return 1000 end,
            Print = function(m) prints[#prints + 1] = m end,
            PrintWarning = function(m) prints[#prints + 1] = "WARN " .. m end,
        },
        Events = { Tick = { Subscribe = function(_, f) ticks[#ticks + 1] = f end } },
        Json = { Parse = function(s) return requests[s] end, Stringify = function(v) return v end },
        UI = opts.defer and {
            Defer = function(f)
                if opts.refuse then error("no UI") end
                queue[#queue + 1] = f
            end,
        } or {},
    }
    BG3AI = {}
    dofile(LUA .. "/Shared/RPC.lua")
    return BG3AI.RPC
end

local function tick() for _, f in ipairs(ticks) do f() end end
local nreq = 0
local function req(op, args)
    nreq = nreq + 1
    local key = "req" .. nreq .. op
    requests[key] = { op = op, args = args or {} }
    return key
end

-- A job whose on_tick counts its runs (it would read the UI).
local function counting(RPC)
    local job = RPC.start_job("ui.x", {})
    job.runs = 0
    job.on_tick = function(j) j.runs = j.runs + 1 end
    return job
end

-- 1. bg3le's client (no Ext.UI.Defer): ticks run at once, rpc_defer answers at once
local RPC = load({})
ok(RPC.uiDefer == false, "bg3le: no Defer in use")
local job = counting(RPC)
tick()
ok(job.runs == 1 and #queue == 0, "bg3le: the job ticks in the game tick")
RPC.register("t.echo", function(a) return a.v end)
local t = BG3AI.rpc_defer(req("t.echo", { v = 7 }))
ok(t.ok and t.ticket == 1, "bg3le: a ticket")
local ans = BG3AI.rpc_take(1)
ok(ans.ok and ans.result == 7, "bg3le: answered at once")
ok(BG3AI.rpc_take(1).error == "no such ticket 1", "taken once")

-- 2. the server (bg3se or bg3le): never deferred
RPC = load({ server = true, defer = true })
ok(RPC.uiDefer == false, "server: no Defer")
job = counting(RPC)
tick()
ok(job.runs == 1 and #queue == 0, "server: ticks at once")

-- 3. bg3se's client: the job tick waits for the UI's update, one queued at a time
RPC = load({ defer = true })
RPC.register("t.echo", function(a) return a.v end)
ok(RPC.uiDefer == true, "bg3se client: Defer in use")
job = counting(RPC)
tick()
tick()
ok(job.runs == 0 and #queue == 1, "two game ticks before the UI updated: one deferred tick, nothing ran yet")
ok(flush() == 1 and job.runs == 1, "the UI update runs it")
tick()
ok(#queue == 1, "the next game tick queues again")
flush()
ok(job.runs == 2, "and it runs")

-- rpc_defer: pending until the UI update, then the op's answer, pushed
local seen
RPC.register("t.read", function(a)
    seen = "in defer"
    return a.v
end)
t = BG3AI.rpc_defer(req("t.read", { v = "x" }))
ok(t.ok and seen == nil, "the op waits for the UI")
ok(BG3AI.rpc_take(t.ticket).pending == true, "pending")
flush()
ans = BG3AI.rpc_take(t.ticket)
ok(seen == "in defer" and ans.ok and ans.result == "x", "the op's answer after the UI update")
ok(prints[#prints] == "BG3AI.rpc client " .. t.ticket, "pushed: " .. tostring(prints[#prints]))
RPC.register("t.fail", function() error("boom", 0) end)
t = BG3AI.rpc_defer(req("t.fail"))
flush()
ans = BG3AI.rpc_take(t.ticket)
ok(ans.ok == false and ans.error == "boom", "an op's error is its answer")
ok(BG3AI.rpc_take("nope").error == "no such ticket nope", "a bad ticket")

-- the cap: the oldest unanswered tickets drop, and their callbacks do nothing
local first = BG3AI.rpc_defer(req("t.echo", { v = 1 })).ticket
for i = 1, RPC.TICKET_CAP do BG3AI.rpc_defer(req("t.echo", { v = i })) end
ok(BG3AI.rpc_take(first).error ~= nil, "the oldest ticket dropped past the cap")
flush()
local n = 0
for _ in pairs(RPC.tickets) do n = n + 1 end
ok(n == RPC.TICKET_CAP, "exactly TICKET_CAP kept (" .. n .. ")")

-- sys.ui_defer: off = today's path (live A/B), on again
local r = RPC.ops["sys.ui_defer"]({ on = false })
ok(r.on == false and r.available == true, "turned off")
tick()
ok(#queue == 0 and job.runs == 3, "off: the job ticks in the game tick")
ans = BG3AI.rpc_take(BG3AI.rpc_defer(req("t.echo", { v = 9 })).ticket)
ok(ans.ok and ans.result == 9, "off: rpc_defer answers at once: " .. tostring(ans.error or ans.result))
r = RPC.ops["sys.ui_defer"]({ on = true })
tick()
ok(r.on and #queue == 1, "on again: deferred")

-- 4. Defer raises: the tick runs in the game tick (logged), the op answers with the refusal
RPC = load({ defer = true, refuse = true })
RPC.register("t.echo", function(a) return a.v end)
job = counting(RPC)
tick()
ok(job.runs == 1 and RPC.tickQueued == false, "a refused Defer: the job still ticks")
ok(prints[1]:find("Ext.UI.Defer refused the job tick", 1, true) ~= nil, "logged")
ans = BG3AI.rpc_take(BG3AI.rpc_defer(req("t.echo", { v = 1 })).ticket)
ok(ans.ok == false and ans.error:find("refused the op", 1, true), "a refused op says so")

-- 10. rpc_defer(fn): the bridge's synchronous client ops on bg3se (REVIEW-mod S2/S3). fn runs inside Defer (a press
-- in it runs at once: no deferNeeded), take(t, true) gives its result, "pending" before, and raises its error.
RPC = load({ defer = true })
local where
t = BG3AI.rpc_defer(function()
    where = { inside = RPC.inDefer, need = RPC.deferNeeded() }
    return '{"ok":true,"result":1}'
end)
ok(t.ok and where == nil and BG3AI.rpc_take(t.ticket, true) == "pending", "fn: waits for the UI, pending")
flush()
ok(where.inside == true and where.need == nil and RPC.inDefer == false, "fn: ran inside Defer, a press there runs now")
ok(BG3AI.rpc_take(t.ticket, true) == '{"ok":true,"result":1}', "fn: its result")
local okt, err = pcall(BG3AI.rpc_take, t.ticket, true)
ok(not okt and err == "no such ticket " .. t.ticket, "fn: taken once, then an error: " .. tostring(err))
t = BG3AI.rpc_defer(function() error("index a nil value", 0) end)
flush()
okt, err = pcall(BG3AI.rpc_take, t.ticket, true)
ok(not okt and err == "index a nil value", "fn: its error is raised by take, as a direct eval would")
local ran = false
t = BG3AI.rpc_defer(function() ran = true end)
BG3AI.rpc_drop(t.ticket)
flush()
ok(ran == false and RPC.tickets[t.ticket] == nil, "fn: dropped before the UI update: never runs")
RPC = load({})
t = BG3AI.rpc_defer(function() return RPC.inDefer and "deferred" or "now" end)
ok(BG3AI.rpc_take(t.ticket, true) == "now" and #queue == 0, "fn on bg3le: at once")
RPC = load({ defer = true, refuse = true })
t = BG3AI.rpc_defer(function() return "x" end)
okt, err = pcall(BG3AI.rpc_take, t.ticket, true)
ok(not okt and err:find("refused the op", 1, true) ~= nil, "fn with a refusing Defer: take raises the refusal")

-- 9. RPC.uiCall: client code that reads the UI on its own (AutoSkip's tick, the saved settings) runs inside Defer on
-- bg3se, at most one queued per key; bg3le runs it at once; a refusing Defer skips it with a warning.
RPC = load({})
local runs, inside = 0, nil
local function f() runs = runs + 1; inside = RPC.inDefer end
RPC.uiCall("k", f)
ok(runs == 1 and inside == false and #queue == 0, "uiCall on bg3le: at once")
RPC = load({ defer = true })
RPC.uiCall("k", f)
RPC.uiCall("k", f)
RPC.uiCall("other", f)
ok(runs == 1 and #queue == 2, "uiCall on bg3se: queued, one per key")
flush()
ok(runs == 3 and inside == true and RPC.inDefer == false, "uiCall on bg3se: runs inside Defer")
RPC.uiCall("k", f)
ok(#queue == 1, "uiCall on bg3se: queued again after it ran")
flush()
RPC.inDefer = true
RPC.uiCall("k", f)
RPC.inDefer = false
ok(runs == 5 and #queue == 0, "uiCall inside Defer already: at once")
RPC = load({ defer = true, refuse = true })
runs = 0
RPC.uiCall("k", f)
ok(runs == 0 and RPC.uiQueued.k == false and prints[#prints]:find("refused k", 1, true) ~= nil,
   "uiCall with a refusing Defer: skipped, warned, not stuck")

print(string.format("rpc_defer: %d passed, %d failed", pass, fail))
if fail > 0 then os.exit(1) end
