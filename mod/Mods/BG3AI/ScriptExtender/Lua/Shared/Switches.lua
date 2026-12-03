-- The harness's launch switches (BG3AI_SCENARIO_SETUP, BG3AI_ARENA, BG3AI_STATUS_LOG), both contexts.
--
-- bg3le (Linux): the game process's environment, read per call through os.getenv or bg3le's Ext._Internal.Getenv,
-- exactly as before; the file below is never read there.
-- bg3se (Windows): its sandbox has no `os` and no Ext._Internal.Getenv, so the runner writes the launch's switches
-- to BG3AI/switches.json in the Script Extender folder before every launch (bg3harness.game.switches) and this reads
-- it once per Lua state (a save load rebuilds the state and reads it again; a relaunch rewrites the file first).
-- Fails closed: no file, an unreadable file, a non-table or a non-string value = the switch is off.

BG3AI = BG3AI or {}
local W = BG3AI.Switches or {}
BG3AI.Switches = W

W.FILE = "BG3AI/switches.json"

-- The environment getter, nil on bg3se.
function W.envGetter()
    return (os and os.getenv) or (Ext._Internal and Ext._Internal.Getenv)
end

-- {name = "value"} from the runner's file; {} when there is none or it doesn't parse. Cached in W.cache, and the
-- launch stamp the runner wrote with it in W.stamp (nil: no file, or none in it).
function W.file()
    if W.cache == nil then
        local out = {}
        local ok, txt = pcall(Ext.IO.LoadFile, W.FILE)
        if ok and type(txt) == "string" and txt ~= "" then
            local pok, rec = pcall(Ext.Json.Parse, txt)
            local sw = pok and type(rec) == "table" and rec.switches or nil
            W.stamp = pok and type(rec) == "table" and type(rec.stamp) == "string" and rec.stamp or nil
            if type(sw) == "table" then
                for k, v in pairs(sw) do
                    if type(k) == "string" and type(v) == "string" then out[k] = v end
                end
            end
        end
        W.cache = out
    end
    return W.cache
end

-- Where the switches come from in this game: "env" (bg3le) or "file" (bg3se).
function W.source() return W.envGetter() and "env" or "file" end

-- For the context's ready line: "" on bg3le; on bg3se the file's launch stamp and its switches, so a stale file (an
-- older launch's stamp) shows in the log. Reads the file (once per Lua state).
function W.describe()
    if W.source() == "env" then return "" end
    local names = {}
    for k, v in pairs(W.file()) do names[#names + 1] = k .. "=" .. v end
    table.sort(names)
    return " (switches.json stamp " .. tostring(W.stamp) .. ": " .. (#names > 0 and table.concat(names, " ") or "none")
        .. ")"
end

function W.get(name)
    local get = W.envGetter()
    if get then
        local ok, v = pcall(get, name)
        return ok and v or nil
    end
    return W.file()[name]
end
