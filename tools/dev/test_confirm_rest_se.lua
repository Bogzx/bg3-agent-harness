-- long_rest's supply step on bg3se (H9 rerun 2026-12-03): AutoSelectCommand can't take its collection there, so the
-- job selects SuppliesView's rows (IsSelected, a player's click) one per pass until the requirement is met; a pick
-- that changes nothing fails saying so (not "get food"); bg3le keeps Auto-Select. Part of test_confirm.lua's stubs.

local U = BG3AI.UI
local saved = { byName = U.byName, findAll = U.findAll, prop = U.prop, path = U.path, command = U.command,
                typeName = U.typeName, get = U.get, ui = Ext.UI }

-- rows = supply values; works=false: selecting a row changes nothing (the trigger never reaches the screen);
-- fill_at: the clock at which the list has its rows (before it the list is empty, as right after the screen shows)
local function restScreen(rows, works, fill_at)
    local mdc = { dc = "MakeCamp", amount = 0, cmds = {} }
    local sv = { name = "SuppliesView", rows = {} }
    for i, v in ipairs(rows) do
        local r = { Type = "ls.LSListBoxItem", id = i }
        function r.SetProperty(self, k, val)
            if k ~= "IsSelected" or val ~= true or self.IsSelected then return end
            self.IsSelected = true
            mdc.picked = (mdc.picked or 0) + 1
            if works ~= false then mdc.amount = mdc.amount + v end
        end
        sv.rows[i] = r
    end
    widgets = {}
    W("MakeCamp", {}, {}).DataContext = mdc
    U.byName = function(el, name) if el == widgets.MakeCamp and name == "SuppliesView" then return sv end return nil end
    U.findAll = function(el, pred, opts)
        if el ~= sv then return saved.findAll(el, pred, opts) end
        local out = {}
        if fill_at and clock < fill_at then return out end
        for _, r in ipairs(sv.rows) do if pred(r) then out[#out + 1] = r end end
        return out
    end
    U.typeName = function(e) return type(e) == "table" and e.Type or nil end
    U.get = function(e, k) return type(e) == "table" and e[k] or nil end
    U.prop = function(e, k)
        if e == mdc and k == "SelectedSuppliesAmount" then return mdc.amount end
        return saved.prop(e, k)
    end
    U.path = function(dc, p)
        if dc == mdc and p == "CurrentPlayer.RequiredPartySupplies" then return 40 end
        return saved.path(dc, p)
    end
    U.command = function(dc, name, param, dry)
        if dc == mdc then
            mdc.cmds[#mdc.cmds + 1] = name
            if name == "ProcessRestCommand" and not dry then widgets.MakeCamp = nil end
            return true
        end
        return saved.command(dc, name, param, dry)
    end
    return mdc, sv
end

local function has(list, x) for _, v in ipairs(list) do if v == x then return true end end return false end

Ext.UI = { Defer = function(f) f() end }

-- 75 carried in 3 rows of 25: two rows reach 40, the third stays unselected; Rest pressed, no Auto-Select
do
    clock = clock + 60000
    local mdc, sv = restScreen({ 25, 25, 25 })
    local j = run(ops["ui.long_rest"]({}).job, 30000)
    ok(j.status == "done" and j.result.rest == "full" and j.result.supplies_used == 50,
        "bg3se: rows selected up to the requirement, full rest: " .. tostring(j.status) .. " " .. tostring(j.error))
    ok(not has(mdc.cmds, "AutoSelectCommand") and mdc.cmds[#mdc.cmds] == "ProcessRestCommand",
        "bg3se: no Auto-Select, Rest pressed: " .. table.concat(mdc.cmds, ","))
    ok(sv.rows[1].IsSelected and sv.rows[2].IsSelected and not sv.rows[3].IsSelected,
        "bg3se: one row per pass, none past the requirement")
end

-- the list fills 600 ms after the screen shows (live 23:57, 00:03: "no rows" 2/2 with 7 supplies on screen): the
-- same call waits for the rows and rests; a list that never fills still fails "no rows", after the wait
do
    clock = clock + 60000
    local mdc = restScreen({ 25, 25, 25 }, true, clock + 600)
    local j = run(ops["ui.long_rest"]({}).job, 30000)
    ok(j.status == "done" and j.result.rest == "full" and j.result.supplies_used == 50
        and mdc.cmds[#mdc.cmds] == "ProcessRestCommand",
        "bg3se: rows that fill after the screen shows are waited for: " .. tostring(j.status) .. " "
        .. tostring(j.error))
    clock = clock + 60000
    mdc = restScreen({ 25 }, true, clock + 10 ^ 9)
    j = run(ops["ui.long_rest"]({}).job, 30000)
    ok(j.status == "failed" and tostring(j.error):find("shows no rows", 1, true)
        and not has(mdc.cmds, "ProcessRestCommand"),
        "bg3se: a list that never fills fails 'no rows' after the wait: " .. tostring(j.status) .. " "
        .. tostring(j.error))
end

-- the pick changes nothing (H9's 0/40 with 75 carried): fails saying so, Rest never pressed, one row tried
do
    clock = clock + 60000
    local mdc = restScreen({ 25, 25, 25 }, false)
    local j = run(ops["ui.long_rest"]({}).job, 30000)
    ok(j.status == "failed" and j.result.select_failed and j.result.select_via == "rows" and mdc.picked == 1
        and tostring(j.error):find("didn't change the selected amount", 1, true)
        and not tostring(j.error):find("Get food", 1, true) and not has(mdc.cmds, "ProcessRestCommand"),
        "bg3se: a pick that takes nothing fails as a selection failure: " .. tostring(j.status) .. " "
        .. tostring(mdc.picked) .. " " .. tostring(j.error))
end

-- too little food: every row selected, then the partial refusal as on bg3le, marked select_via for the bridge
do
    clock = clock + 60000
    local mdc, sv = restScreen({ 10, 8 })
    local j = run(ops["ui.long_rest"]({}).job, 30000)
    ok(j.status == "failed" and j.result.partial_refused and j.result.select_via == "rows"
        and j.result.supplies_used == 18 and sv.rows[1].IsSelected and sv.rows[2].IsSelected
        and not has(mdc.cmds, "ProcessRestCommand"),
        "bg3se: all rows selected, 18/40 refused as partial: " .. tostring(j.status) .. " " .. tostring(j.error))
end

-- bg3le (no Ext.UI.Defer): Auto-Select as before, no row touched
Ext.UI = saved.ui
do
    clock = clock + 60000
    local mdc, sv = restScreen({ 25, 25 })
    local j = run(ops["ui.long_rest"]({ partial = true }).job, 30000)
    ok(mdc.cmds[1] == "AutoSelectCommand" and not sv.rows[1].IsSelected and j.result and j.result.select_via == nil,
        "bg3le: Auto-Select, rows untouched: " .. table.concat(mdc.cmds, ",") .. " " .. tostring(j.status))
end

U.byName, U.findAll, U.prop, U.path, U.command, U.typeName, U.get =
    saved.byName, saved.findAll, saved.prop, saved.path, saved.command, saved.typeName, saved.get
widgets = {}
