-- Part of test_act_lua.lua (split for the 1000-line cap): forced hits (ops/logs/arena-dice.md "H4 cast path").
-- A cast an Osiris UseSpell / UseSpellAtPosition starts carries IgnoreSpellRolls in its SpellCastState.CastOptions,
-- so its attack roll or save was skipped (live 2026-11-03: 8/8 hits at AC 35, Sacred Flame never saved). The order
-- marks the caster; at the cast state's OnCreate the flag is dropped from the name table and read back (live rerun:
-- 6/6 misses at AC 35, 2/6 saves made). A write that doesn't take, or a CastedSpell with no state seen, fails it.
-- The stubs' UseSpell plays the game's side (cast_opts, cast_sticky, cast_seen, last_cast in test_act_lua.lua).
-- test_act_lua.lua runs it after its stubs and helpers, which it shares as globals.

local function bolt()
    spell("Projectile_Bolt", { TargetRadius = "18", SpellType = "Projectile", UseCosts = "ActionPoint:1", Level = 0 })
end
-- window 7: the check flags go too (CAST_DROP_CHECKS); IgnoreHasSpell stays
local KEPT = "IgnoreHasSpell,NoMovement,AvoidDangerousAuras"
local function opts() return table.concat(last_cast.CastOptions, ",") end

test("cast rolls: the cast state loses IgnoreSpellRolls and the check flags, its other flags stay (H4, w7)",
    function()
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(j.status, "running", "status " .. tostring(j.error))
    eq(opts(), KEPT, "flags"); eq(j.roll.state, "cleared", "cleared")
    A.dispatch("CastedSpell", { P1, "Projectile_Bolt" })
    tick(math.ceil(A.PROJECTILE_SETTLE_MS / 60) + 5) -- a projectile's hits may land after CastedSpell
    eq(j.status, "done", "done " .. tostring(j.error))
    eq(#called("PurgeOsirisQueue"), 0, "no purge")
end)

test("cast rolls: a cast without the flag is left as it is", function()
    cast_opts = { "NoMovement" }
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(opts(), "NoMovement", "unchanged"); eq(j.roll.state, "cleared", "nothing to clear")
end)

test("cast rolls: UseSpellAtPosition's cast too", function()
    spell("Target_Thing", { TargetRadius = "18", SpellType = "Target", UseCosts = "ActionPoint:1", Level = 0 })
    local j = job(op("cast", { char = P1, spell = "Target_Thing", pos = { 5, 0, 0 } }))
    eq(j.status, "running", "status " .. tostring(j.error)); eq(opts(), KEPT, "flags")
end)

test("cast rolls: a flag that won't clear -> purged; no cast after it: failed as stopped (audit S2 b)", function()
    cast_sticky = true
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(#called("PurgeOsirisQueue"), 1, "the queue purged at once")
    eq(j.status, "running", "waits to see whether the purge stopped it")
    tick(math.ceil(A.ROLL_STOP_MS / 60) - 2)
    eq(j.status, "running", "still waiting")
    tick(3)
    eq(j.status, "failed", "status")
    assert(j.error:find("would have cast it without its roll (IgnoreSpellRolls stayed set: ", 1, true), j.error)
    assert(j.error:find("stopped, nothing cast", 1, true), j.error)
    eq(#called("PurgeOsirisQueue"), 1, "no second purge")
end)

test("cast rolls: a flag that won't clear and the cast resolves anyway -> done, marked unrolled (F7)", function()
    cast_sticky = true
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    tick(10)
    A.dispatch("CastSpell", { P1, "Projectile_Bolt" })
    A.dispatch("CastedSpell", { P1, "Projectile_Bolt" })
    tick(math.ceil(A.PROJECTILE_SETTLE_MS / 60) + 5)
    eq(j.status, "done", "status " .. tostring(j.error))
    local why = tostring(j.result.unrolled)
    assert(why:find("without its roll (IgnoreSpellRolls stayed set", 1, true), why)
end)

test("cast rolls: CastOptions that don't read as names fail the cast", function()
    cast_opts = nil
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    local st = { Caster = { Uuid = { EntityUuid = P1 } }, CastOptions = 7 }
    create_hooks.SpellCastState({ SpellCastState = st })
    tick(math.ceil(A.ROLL_STOP_MS / 60) + 1)
    eq(j.status, "failed", "status"); assert(j.error:find("don't read as flag names", 1, true), j.error)
end)

-- win-live 2026-12-03 (W001): on bg3se every Osiris cast was "refused (no reason given)": CastOptions is a bitfield
-- cpp object there (names only through __Labels), so the clear read no names and purged the cast. Plain Lua can't
-- make a non-table object; this one has nothing but __Labels, as bg3se's has no array part.
test("cast rolls: a bg3se bitfield (names under __Labels) is read and cleared", function()
    cast_opts = nil
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    local cur = USESPELL_OPTS
    local function bitfield(names)
        return setmetatable({}, { __index = function(_, k) if k == "__Labels" then return names end end })
    end
    local st = setmetatable({ Caster = { Uuid = { EntityUuid = P1 } }, SpellId = { OriginatorPrototype =
        "Projectile_Bolt" } }, { __index = function(_, k) if k == "CastOptions" then return bitfield(cur) end end,
        __newindex = function(_, k, val) assert(k == "CastOptions" and type(val) == "table"); cur = val end })
    create_hooks.SpellCastState({ SpellCastState = st })
    eq(table.concat(cur, ","), KEPT, "flags"); eq(j.roll.state, "cleared", "cleared")
    tick(math.ceil(A.ROLL_STOP_MS / 60) + 1)
    eq(#called("PurgeOsirisQueue"), 0, "no purge")
end)

test("cast rolls: CastedSpell with no cast state seen -> done, marked unrolled (F7)", function()
    cast_seen = "none"
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(j.status, "running", "status " .. tostring(j.error)); eq(j.roll.state, "pending", "pending")
    A.dispatch("CastedSpell", { P1, "Projectile_Bolt" })
    tick(math.ceil(A.PROJECTILE_SETTLE_MS / 60) + 5)
    eq(j.status, "done", "status " .. tostring(j.error))
    assert(tostring(j.result.unrolled):find("saw no cast state for it", 1, true), j.result.unrolled)
end)

test("cast rolls: another caster's cast state is not touched", function()
    bolt()
    job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    cast_opts = USESPELL_OPTS
    local other = { Caster = { Uuid = { EntityUuid = GOB } }, CastOptions = { "IgnoreSpellRolls" } }
    A.roll_wait[G.guid(GOB)] = nil
    create_hooks.SpellCastState({ SpellCastState = other })
    eq(other.CastOptions[1], "IgnoreSpellRolls", "untouched")
end)

test("cast rolls: after the walk into range, the order's cast is cleared too", function()
    spell("Target_Help", { TargetRadius = "1.5", SpellType = "Target", UseCosts = "ActionPoint:1", Level = 0,
        SpellFlags = {} })
    world[NPC].pos = { 6, 0, 0 }
    local j = job(op("cast", { char = P1, spell = "Target_Help", target = NPC }))
    eq(last_cast, nil, "no cast before arriving")
    local mv = called("CharacterMoveToPosition")
    arrive(j, { mv[1][3], mv[1][4], mv[1][5] })
    eq(opts(), KEPT, "flags"); eq(j.roll.state, "cleared", "cleared")
end)

test("cast rolls: sneak's Hide is cleared; a flag that won't clear fails the sneak", function()
    spell("Shout_Hide", { SpellType = "Shout", UseCosts = "BonusActionPoint:1", Level = 0 })
    local j = job(op("sneak", { char = P1, on = true }))
    eq(j.status, "running", "status " .. tostring(j.error)); eq(opts(), KEPT, "flags")
    reset()
    cast_sticky = true
    spell("Shout_Hide", { SpellType = "Shout", UseCosts = "BonusActionPoint:1", Level = 0 })
    j = job(op("sneak", { char = P1, on = true }))
    eq(j.status, "running", "waits to see whether the purge stopped it")
    tick(math.ceil(A.ROLL_STOP_MS / 60) + 1)
    eq(j.status, "failed", "status"); assert(j.error:find("stopped, nothing cast", 1, true), j.error)
    -- the hide went through anyway: SNEAKING came after the purge
    reset()
    cast_sticky = true
    spell("Shout_Hide", { SpellType = "Shout", UseCosts = "BonusActionPoint:1", Level = 0 })
    j = job(op("sneak", { char = P1, on = true }))
    osiv[key("HasActiveStatus", P1, "SNEAKING")] = 1
    tick(1)
    eq(j.status, "done", "sneaking anyway")
    assert(tostring(j.result.unrolled):find("without its roll", 1, true), j.result.unrolled)
    osiv[key("HasActiveStatus", P1, "SNEAKING")] = nil
end)

-- v011-pilot act1_gold_max S001 21:33:21 and 21:33:44: two orders for Hide came to nothing (no cast event, no status)
-- and the job ran out as a plain timeout, which the run's record counts as a harness failure: it voided the run.
local function hide()
    spell("Shout_Hide", { SpellType = "Shout", UseCosts = "BonusActionPoint:1", Level = 0 })
    return job(op("sneak", { char = P1, on = true }))
end

test("sneak: no cast by the no-start bound fails saying so and purges the order, not a timeout", function()
    local j = hide()
    assert(j.deadline - RPC.now_ms() > A.CAST_NO_START_MS + 500, "the job's own timeout must come after the bound")
    tick(math.floor(A.CAST_NO_START_MS / 60) - 2)
    eq(j.status, "running", "still inside the bound")
    tick(12)
    eq(j.status, "failed", "status")
    eq(j.error, "the game never started it (8 s, no cast)", "words")
    eq(#called("PurgeOsirisQueue"), 1, "the order doesn't stay queued")
end)

test("sneak: the game's refusal ends it at once with its reason; another spell's or character's doesn't", function()
    cast_outcome = "CantCast"
    local j = hide()
    A.dispatch("CastSpellFailed", { NPC, "Shout_Hide", "Shout", "None", 0 })
    A.dispatch("CastSpellFailed", { P1, "Target_Other", "Target", "None", 0 })
    eq(j.status, "running", "not this order's")
    A.dispatch("CastSpell", { P1, "Shout_Hide", "Shout", "None", 0 })
    A.dispatch("CastSpellFailed", { P1, "Shout_Hide", "Shout", "None", 0 })
    eq(j.status, "failed", "status")
    assert(j.error:find("the game refused the cast: it can't be cast now", 1, true), j.error)
end)

test("sneak: begun but never landed, and landed with no status, say which and leave the cast alone", function()
    local j = hide()
    A.dispatch("CastSpell", { P1, "Shout_Hide", "Shout", "None", 0 })
    tick(math.ceil(A.CAST_NO_START_MS / 60) + 12)
    eq(j.status, "failed", "status")
    eq(j.error, "the game began the cast but it didn't land (8 s)", "begun")
    eq(#called("PurgeOsirisQueue"), 0, "a begun cast isn't purged")
    reset()
    j = hide()
    A.dispatch("CastSpell", { P1, "Shout_Hide", "Shout", "None", 0 })
    A.dispatch("CastedSpell", { P1, "Shout_Hide", "Shout", "None", 0 })
    tick(math.ceil(A.CAST_NO_START_MS / 60) + 12)
    eq(j.status, "failed", "status")
    eq(j.error, "Hide was cast but the character isn't sneaking (8 s after the order)", "landed")
    reset()
    j = hide()
    A.dispatch("CastedSpell", { P1, "Shout_Hide", "Shout", "None", 0 })
    osiv[key("HasActiveStatus", P1, "SNEAKING")] = 1
    tick(math.ceil(A.CAST_NO_START_MS / 60) - 10)
    eq(j.status, "done", "the status in time")
    eq(j.result.sneaking, true, "says so")
    osiv[key("HasActiveStatus", P1, "SNEAKING")] = nil
end)

-- Live window 5 (ops/logs/live.md, melee-swap A/B): the cast state was made at 70-270 ms, then Karlach's own
-- reaction prompt (Reckless Attack) paused the cast; the 3 s no-start check said "never started" and its purge
-- cancelled the cast. The state's creation is the start; a pause held CAST_PAUSED_MS is reported, nothing purged.
local PAUSED = "ls::anubis::PausedComponent"
local function swing()
    combat_setup(9)
    spell("Target_Swing", { TargetRadius = "1.5", SpellType = "Target", UseCosts = "ActionPoint:1", Level = 0 })
    world[NPC].pos = { 1.5, 0, 0 }
    return job(op("cast", { char = P1, spell = "Target_Swing", target = NPC }))
end

test("cast start: a cast whose state was made is not 'never started' after 3 s (window 5)", function()
    local j = swing()
    eq(j.status, "running", "started " .. tostring(j.error))
    tick(60) -- 3.6 s: no CastSpell, no step, no pause read
    eq(j.status, "running", "still running " .. tostring(j.error))
    eq(#called("PurgeOsirisQueue"), 0, "not purged")
    A.dispatch("CastSpell", { P1, "Target_Swing", "Target", "None", 0 })
    A.dispatch("CastedSpell", { P1, "Target_Swing", "Target", "None", 0 })
    tick(10)
    eq(j.status, "done", "done " .. tostring(j.error))
end)

test("cast start: a cast held paused for a reaction is reported as paused, its task kept (window 5)", function()
    local j = swing()
    tick(15) -- 0.9 s: the interrupt pauses it
    world[P1].comp_names = { "eoc::interrupt::ZoneParticipantComponent", PAUSED }
    tick(10) -- 0.6 s paused: an enemy's quick reaction looks the same, wait
    eq(j.status, "running", "short pause " .. tostring(j.error))
    tick(10) -- 1.2 s paused
    eq(j.status, "interrupted", "status " .. tostring(j.error))
    eq(j.error, A.CAST_PAUSED, "says paused")
    -- S6 L5: 4 of 9 such casts were countered, one with no event at all: it promises neither that it goes on nor events
    eq(j.error:find("goes on", 1, true), nil, "no promise the cast goes on")
    eq(j.error:find("shows in the events", 1, true), nil, "no promise of an event")
    assert(j.error:find("can change or stop the cast", 1, true), j.error)
    assert(j.error:find("the state here is from before it", 1, true), j.error)
    eq(j.result.began, true, "began"); eq(j.result.paused, true, "paused")
    eq(#called("PurgeOsirisQueue"), 0, "the held cast is not purged")
    world[P1].comp_names = nil
end)

-- Live s5-rx-2 at 117.9 s: Blue Ash's order went in 1 s before its own Riposte's pause. No state came of it, the
-- no-start waited out CAST_REACT_HOLD_MS and purged, and the Riposte (rolled 20 v 17) went with its reaction and die
-- spent, the prompt closed with nobody answering.
local PAUSED_NAMES = { "eoc::interrupt::ZoneParticipantComponent", PAUSED }

test("cast start: an order still unstarted when the game pauses is reported as held, nothing purged (s5-rx-2)",
    function()
    cast_seen = "none"
    local j = swing()
    tick(15) -- 0.9 s
    world[P1].comp_names = PAUSED_NAMES
    tick(10)
    eq(j.status, "running", "short pause " .. tostring(j.error))
    tick(10)
    eq(j.status, "interrupted", "status " .. tostring(j.error))
    eq(j.error, A.ORDER_PAUSED, "says the order hadn't started")
    -- live.md 05:52:45, 06:36:33, 06:38:40, 06:39:40: none of 4 ran after the answer: what was read, no promise
    eq(j.error:find("wasn't cancelled", 1, true), nil, "no claim on the order's task: act.stop counts, doesn't name")
    eq(j.error:find("shows in the events", 1, true), nil, "no promise of an event")
    assert(j.error:find("read live, an order held this way didn't run after the answer", 1, true), j.error)
    assert(j.error:find("and its action stayed", 1, true), j.error)
    eq(j.result.began, nil, "not begun"); eq(j.result.paused, true, "paused")
    eq(#called("PurgeOsirisQueue"), 0, "the paused cast is not purged")
    world[P1].comp_names = nil
end)

test("cast start: a pause just before the no-start's end keeps the purge off (s5-rx-2)", function()
    cast_seen = "none"
    local j = swing()
    tick(47) -- 2.8 s: the no-start's end is at 3 s
    world[P1].comp_names = PAUSED_NAMES
    tick(8) -- 3.3 s, 0.5 s paused
    eq(j.status, "running", "not 'never started' " .. tostring(j.error))
    eq(#called("PurgeOsirisQueue"), 0, "not purged at the no-start's end")
    tick(12)
    eq(j.status, "interrupted", "status " .. tostring(j.error))
    world[P1].comp_names = nil
end)

test("cast start: a pause that ended lets the no-start run again, purge and all", function()
    cast_seen = "none"
    local j = swing()
    tick(5)
    world[P1].comp_names = PAUSED_NAMES
    tick(5) -- 0.3 s paused: a quick reaction, over
    world[P1].comp_names = nil
    tick(50) -- 3.6 s
    eq(j.status, "failed", "status " .. tostring(j.error))
    assert(j.error:find("never started"), j.error)
    eq(#called("PurgeOsirisQueue") > 0, true, "the dead order purged")
end)

test("a failed cast's leftover task isn't purged while the game is paused, and is once it isn't (s5-rx-2)", function()
    for _, held in ipairs({ true, false }) do
        reset()
        cast_outcome = "CantCast"
        local j = swing()
        world[P1].comps.ServerCharacter = { OsirisController = { Tasks = { { Type = "Spell" } } } }
        world[P1].comp_names = held and PAUSED_NAMES or nil
        A.dispatch("CastSpellFailed", { P1, "Target_Swing", "Target", "None", 0 })
        eq(j.status, "failed", "status " .. tostring(j.error))
        eq(#called("PurgeOsirisQueue"), held and 0 or 1, "purges, held " .. tostring(held))
        world[P1].comp_names = nil
    end
end)

test("combat move_to: a walk that never starts while the game is paused purges nothing (s5-rx-2)", function()
    combat_setup(12)
    local j = job(op("move_to", { char = P1, target = NPC }))
    eq(j.status, "running", "ordered " .. tostring(j.error))
    world[P1].comp_names = PAUSED_NAMES
    tick(43)
    eq(j.status, "failed", "status")
    assert(j.error:find("never started moving", 1, true), j.error)
    eq(#called("PurgeOsirisQueue"), 0, "the mover's paused cast is not purged")
    world[P1].comp_names = nil
end)

test("combat move_to: a walk stopped 5 s by a pause purges nothing (s5-rx-2)", function()
    combat_setup(12)
    local j = job(op("move_to", { char = P1, target = NPC }))
    eq(j.status, "running", "ordered " .. tostring(j.error))
    tick(2)
    world[P1].pos = { 1, 0, 0 } -- it set off: an attack that missed it raised its own Riposte, and the game paused
    tick(2)
    world[P1].comp_names = PAUSED_NAMES
    tick(90)
    eq(j.status, "failed", "status")
    assert(j.error:find("no path to the destination", 1, true), j.error)
    eq(#called("PurgeOsirisQueue"), 0, "the walker's paused cast is not purged")
    world[P1].comp_names = nil
end)

-- Live s5-rx-2 at 116 s and 126 s, and live.md's Riposte read: the swing rolled and missed, the Riposte came, the
-- action was gone, and the tool said "the game refused the cast".
test("cast: a Canceled after the game took the cost says that, not a refusal, and purges nothing (s5-rx-2)", function()
    cast_outcome = "Canceled"
    local j = swing()
    world[P1].comps.ServerCharacter = { OsirisController = { Tasks = { { Type = "Spell" } } } }
    world[P1].comps.ActionResources.Resources.ActionPoint[1].Amount = 0
    A.dispatch("CastSpellFailed", { P1, "Target_Swing", "Target", "None", 0 })
    eq(j.status, "failed", "status " .. tostring(j.error))
    eq(j.error, string.format(A.CAST_CANCELED_SPENT, "action"), "says the cost went")
    assert(not j.error:find("refused the cast", 1, true), j.error)
    eq(#called("PurgeOsirisQueue"), 0, "its task may still be resolving")
end)

test("cast: a Canceled with nothing spent, or another reason with the cost gone, keeps the game's words", function()
    cast_outcome = "Canceled"
    local j = swing()
    A.dispatch("CastSpellFailed", { P1, "Target_Swing", "Target", "None", 0 })
    eq(j.error, "the game refused the cast: the cast was cancelled (the game's Canceled)", "nothing spent")
    reset()
    cast_outcome = "CantCast"
    j = swing()
    world[P1].comps.ActionResources.Resources.ActionPoint[1].Amount = 0
    A.dispatch("CastSpellFailed", { P1, "Target_Swing", "Target", "None", 0 })
    assert(j.error:find("the game refused the cast: it can't be cast now", 1, true), j.error)
end)

test("cast: a free Extra Attack's Canceled reads its status, gone with the cast (s5-rx-2)", function()
    for _, gone in ipairs({ true, false }) do
        reset()
        cast_outcome = "Canceled"
        combat_setup(9)
        world[P1].comps.ActionResources.Resources.ActionPoint = { { Level = 0, Amount = 0 } }
        world[NPC].pos = { 1.5, 0, 0 }
        spell("Target_MainHandAttack", { TargetRadius = "1.5", SpellType = "Target", UseCosts = "ActionPoint:1",
            Level = 0, SpellFlags = { "IsMelee", "IsHarmful", "IsAttack" },
            SpellRoll = { Default = "Attack(AttackType.MeleeWeaponAttack)" } })
        osiv[key("HasActiveStatus", P1, "EXTRA_ATTACK")] = 1
        local j = job(op("cast", { char = P1, spell = "Target_MainHandAttack", target = NPC }))
        eq(j.status, "running", "ordered " .. tostring(j.error))
        if gone then osiv[key("HasActiveStatus", P1, "EXTRA_ATTACK")] = nil end
        A.dispatch("CastSpellFailed", { P1, "Target_MainHandAttack", "Target", "None", 0 })
        eq(j.error, gone and string.format(A.CAST_CANCELED_SPENT, "extra attack")
            or "the game refused the cast: the cast was cancelled (the game's Canceled)", "gone " .. tostring(gone))
        osiv[key("HasActiveStatus", P1, "EXTRA_ATTACK")] = nil
    end
end)

-- L5 scratch 00:39:40: the released cast healed and its slot stayed 4/4: the job had ended `interrupted`, so nothing
-- audited the landing. Not an arena case: nothing here has a side.
local function held_heal(amount)
    combat_setup(9)
    spell("Target_HeldHeal", { TargetRadius = "18", SpellType = "Target", Level = 1,
        UseCosts = "BonusActionPoint:1;SpellSlotsGroup:1:1:1" })
    local res = world[P1].comps.ActionResources.Resources
    res.BonusActionPoint = { { Level = 0, Amount = 1 } }
    res.SpellSlot = { { Level = 1, Amount = amount } }
    world[NPC].pos = { 1.5, 0, 0 }
    local j = job(op("cast", { char = P1, spell = "Target_HeldHeal", target = NPC }))
    eq(j.status, "running", "started " .. tostring(j.error))
    tick(15)
    world[P1].comp_names = { PAUSED }
    tick(20)
    eq(j.status, "interrupted", "held " .. tostring(j.error))
    world[P1].comp_names = nil
    return res
end

test("cast start: a paused cast that lands afterwards pays what the game didn't, once (L5 scratch)", function()
    local res = held_heal(4)
    eq(res.SpellSlot[1].Amount, 4, "nothing paid while it is held")
    res.BonusActionPoint[1].Amount = 0 -- the game pays the bonus action, not the slot
    A.dispatch("CastedSpell", { P1, "Target_HeldHeal", "Target", "None", 0 })
    tick(10)
    eq(res.SpellSlot[1].Amount, 3, "the slot is paid")
    eq(res.BonusActionPoint[1].Amount, 0, "the bonus isn't paid twice")
    A.dispatch("CastedSpell", { P1, "Target_HeldHeal", "Target", "None", 0 })
    tick(10)
    eq(res.SpellSlot[1].Amount, 3, "one landing, one payment")
end)

test("cast start: a paused cast that never lands pays nothing, and a later one pays once (L5 scratch)", function()
    local res = held_heal(4)
    tick(math.ceil(A.HELD_RESOLVE_MS / 60) + 5) -- nothing charged here, so the next order waits for the bound
    eq(res.SpellSlot[1].Amount, 4, "a lost cast is free")
    res.BonusActionPoint[1].Amount = 1
    local j = job(op("cast", { char = P1, spell = "Target_HeldHeal", target = NPC }))
    eq(j.status, "running", "cast again " .. tostring(j.error))
    A.dispatch("CastSpell", { P1, "Target_HeldHeal", "Target", "None", 0 })
    A.dispatch("CastedSpell", { P1, "Target_HeldHeal", "Target", "None", 0 })
    tick(20)
    eq(j.status, "done", "done " .. tostring(j.error))
    eq(res.SpellSlot[1].Amount, 3, "one slot for the one cast that landed")
end)

test("cast start: a lost cast's audit expires: a rest and a later cast pay for that cast only (M1)", function()
    local res = held_heal(2)
    tick(math.ceil(A.HELD_RESOLVE_MS / 60) + 5) -- unpaused past HELD_LANDS_MS and the order's bound: the cast is lost
    res.SpellSlot[1].Amount, res.BonusActionPoint[1].Amount = 4, 1 -- a rest
    local j = job(op("cast", { char = P1, spell = "Target_HeldHeal", target = NPC }))
    eq(j.status, "running", "cast again " .. tostring(j.error))
    A.dispatch("CastSpell", { P1, "Target_HeldHeal", "Target", "None", 0 })
    A.dispatch("CastedSpell", { P1, "Target_HeldHeal", "Target", "None", 0 })
    tick(20)
    eq(res.SpellSlot[1].Amount, 3, "one slot, not the old snapshot's difference")
end)

test("cast start: a lost cast's audit doesn't charge a later free cast of the spell (M1)", function()
    local res = held_heal(4)
    tick(100)
    A.dispatch("CastedSpell", { P1, "Target_HeldHeal", "Target", "None", 0 }) -- a scroll's: no order of ours
    tick(20)
    eq(res.SpellSlot[1].Amount, 4, "nothing owed")
end)

test("cast start: a cast still held past the expiry keeps its audit, and a landing inside the grace pays", function()
    local res = held_heal(4)
    world[P1].comp_names = { PAUSED }
    tick(200) -- 12 s more of hold: the clock only runs unpaused
    world[P1].comp_names = nil
    tick(30) -- 1.8 s to land
    A.dispatch("CastedSpell", { P1, "Target_HeldHeal", "Target", "None", 0 })
    tick(10)
    eq(res.SpellSlot[1].Amount, 3, "paid")
end)

-- Section 16 read A (live.md, 08:03:05): after a Counterspell the caster read Action 1/1 until about +6 s. An order
-- sent at +1 s ran after the hold: one action bought the countered cast and a full second cast. The pause component had
-- gone with the answer and the job had ended, so nothing held it; a player can't order there, as the game's UI is busy.
local function held_order() return op("cast", { char = P1, spell = "Target_HeldHeal", target = NPC }) end
-- an op's refusal comes back as a failed job
local function failed_with(r, pat)
    local j = job(r)
    eq(j.status, "failed", "refused " .. tostring(j.error))
    assert(tostring(j.error):find(pat, 1, true), j.error)
end

test("held cast: an order 1 s after the answer is refused, nothing ordered (section 16 read A)", function()
    held_heal(4)
    tick(16) -- +1 s, unpaused, nothing charged yet
    local orders = #called("UseSpell")
    failed_with(held_order(), "still resolving")
    eq(#called("UseSpell"), orders, "no second order reached the game")
end)

test("held cast: a walk or another spell of that character waits for it too; the words hold no promise", function()
    held_heal(4)
    tick(16)
    spell("Target_Other", { TargetRadius = "18", SpellType = "Target", Level = 0, UseCosts = "BonusActionPoint:1" })
    failed_with(op("cast", { char = P1, spell = "Target_Other", target = NPC }), "still resolving")
    failed_with(op("move_to", { char = P1, target = NPC }), "still resolving")
    assert(A.CAST_UNRESOLVED:find("its cost may not show yet", 1, true), A.CAST_UNRESOLVED)
end)

test("held cast: once the game charges a countered cast, the refusal is the plain one, nothing wedged", function()
    local res = held_heal(4)
    tick(16)
    res.BonusActionPoint[1].Amount = 0 -- the game's charge: live, between +4 s and +6 s
    failed_with(held_order(), "not enough")
    spell("Target_Act", { TargetRadius = "18", SpellType = "Target", Level = 0, UseCosts = "ActionPoint:1" })
    local j = job(op("cast", { char = P1, spell = "Target_Act", target = NPC }))
    eq(j.status, "running", "the action is still its own " .. tostring(j.error))
    eq(res.SpellSlot[1].Amount, 4, "a countered cast keeps its slot, as read")
end)

test("held cast: a cast the game never charges can't wedge its caster: past the bound the order runs", function()
    held_heal(4)
    tick(math.floor((A.HELD_RESOLVE_MS - 200) / 60))
    failed_with(held_order(), "still resolving")
    tick(10)
    local j = job(held_order())
    eq(j.status, "running", "ran " .. tostring(j.error))
end)

test("held cast: a landing lifts it and pays once; the clock stops and a charge doesn't count while paused", function()
    local res = held_heal(4)
    world[P1].comp_names = { PAUSED } -- the next prompt of the same cast
    tick(math.floor(A.HELD_RESOLVE_MS / 60) + 20)
    res.BonusActionPoint[1].Amount = 0
    failed_with(held_order(), "still resolving")
    res.BonusActionPoint[1].Amount = 1
    world[P1].comp_names = nil
    tick(16)
    failed_with(held_order(), "still resolving")
    res.BonusActionPoint[1].Amount = 0
    A.dispatch("CastedSpell", { P1, "Target_HeldHeal", "Target", "None", 0 })
    tick(10)
    eq(res.SpellSlot[1].Amount, 3, "paid once")
    res.BonusActionPoint[1].Amount = 1
    local j = job(held_order())
    eq(j.status, "running", "lifted " .. tostring(j.error))
end)

-- live.md 01:11:51, Counterspell always: no prompt, no pause, `reason Countered`, action 1 after.
local function countered_no_prompt()
    combat_setup(9)
    spell("Target_Bolt", { TargetRadius = "18", SpellType = "Target", Level = 0, UseCosts = "ActionPoint:1" })
    world[NPC].pos = { 1.5, 0, 0 }
    cast_outcome = "Countered"
    local j = job(op("cast", { char = P1, spell = "Target_Bolt", target = NPC }))
    eq(j.status, "running", "started " .. tostring(j.error))
    A.dispatch("CastSpellFailed", { P1, "Target_Bolt", "Target", "None", 0 })
    eq(j.status, "failed", "ended " .. tostring(j.error))
    assert(j.error:find("a reaction countered it", 1, true), j.error)
    cast_outcome = nil
    return world[P1].comps.ActionResources.Resources
end
local function next_order() return op("cast", { char = P1, spell = "Target_Bolt", target = NPC }) end

test("held cast: a cast countered with no prompt holds its caster's next order too (Counterspell always)", function()
    local res = countered_no_prompt()
    tick(16)
    local orders = #called("UseSpell")
    failed_with(next_order(), "still resolving")
    eq(#called("UseSpell"), orders, "no second order reached the game")
    res.ActionPoint[1].Amount = 0 -- the game's charge
    failed_with(next_order(), "still resolving") -- its audit hasn't run: an order here would read its deduction as paid
    tick(10)
    failed_with(next_order(), "not enough")
end)

test("held cast: a cast countered with no prompt can't wedge its caster either", function()
    countered_no_prompt()
    tick(math.ceil(A.HELD_RESOLVE_MS / 60) + 5)
    eq(job(next_order()).status, "running", "past the bound")
end)

test("held cast: a paused cast whose cost went, with no landing or Countered read, pays no more (D15)", function()
    local res = held_heal(4)
    res.BonusActionPoint[1].Amount = 0 -- the game's, as a Canceled's
    tick(math.ceil(A.HELD_RESOLVE_MS / 60) + 5)
    eq(res.SpellSlot[1].Amount, 4, "not read as countered, so not charged")
end)

test("held cast: another refusal holds nothing back", function()
    combat_setup(9)
    spell("Target_Bolt", { TargetRadius = "18", SpellType = "Target", Level = 0, UseCosts = "ActionPoint:1" })
    world[NPC].pos = { 1.5, 0, 0 }
    cast_outcome = "InvalidTarget"
    job(op("cast", { char = P1, spell = "Target_Bolt", target = NPC }))
    A.dispatch("CastSpellFailed", { P1, "Target_Bolt", "Target", "None", 0 })
    cast_outcome = nil
    eq(job(next_order()).status, "running", "not gated")
end)

test("held cast: an Extra Attack whose status went has resolved: no cost to read, no wait", function()
    osiv[key("HasActiveStatus", P1, "EXTRA_ATTACK")] = 1
    local h = { began = true, char = P1, check = { extra_attack = true, extra_status = "EXTRA_ATTACK" } }
    A.held_audits = { h }
    eq(A.cast_unresolved(P1), true, "status still on")
    osiv[key("HasActiveStatus", P1, "EXTRA_ATTACK")] = nil
    eq(A.cast_unresolved(P1), false, "status gone")
end)

test("held cast: end_turn isn't held, and the refusal says so", function()
    held_heal(4)
    tick(16)
    failed_with(held_order(), "still resolving")
    assert(A.CAST_UNRESOLVED:find("no order but end_turn starts for this character", 1, true), A.CAST_UNRESOLVED)
    eq(job(op("end_turn", { char = P1 })).status, "running", "the turn can end inside the window")
end)

test("held cast: another character's order in the window runs: only the caster is held", function()
    held_heal(4)
    tick(16)
    osiv[key("IsCharacter", P2)] = 1
    osiv[key("IsOnStage", P2)] = 1
    osiv[key("IsInCombat", P2)] = 1
    world[P2] = { pos = { -1, 0, 0 }, comps = { TurnBased = { IsActiveCombatTurn = true }, ActionResources = {
        Resources = { Movement = { { Level = 0, Amount = 9 } } } } } }
    local saved = Osi.DB_PartyMembers
    Osi.DB_PartyMembers = { Get = function() return { { "S_Player_" .. P1 }, { "S_Player_" .. P2 } } end }
    local j = job(op("move_to", { char = P2, target = NPC }))
    Osi.DB_PartyMembers = saved
    eq(j.status, "running", "not held " .. tostring(j.error))
    failed_with(held_order(), "still resolving")
end)

test("held cast: a new prompt on the cast starts the bound again", function()
    held_heal(4)
    tick(134) -- 8 s unpaused
    world[P1].comp_names = { PAUSED }
    tick(5)
    world[P1].comp_names = nil
    tick(84) -- 5 s since that prompt closed, 13 s since the first
    failed_with(held_order(), "still resolving")
end)

test("held cast: the refusal's words state the bound in the constant", function()
    local bound = math.floor(A.HELD_RESOLVE_MS / 1000) .. " s"
    assert(A.CAST_UNRESOLVED:find(bound, 1, true), A.CAST_UNRESOLVED)
end)

test("held cast: a hotbar cast countered with no prompt holds nothing: the game's own UI orders there", function()
    combat_setup(9)
    spell("Target_Bolt", { TargetRadius = "18", SpellType = "Target", Level = 0, UseCosts = "ActionPoint:1" })
    world[NPC].pos = { 1.5, 0, 0 }
    local j = job(op("cast", { char = P1, spell = "Target_Bolt", target = NPC, ui = true }))
    eq(j.status, "running", "started " .. tostring(j.error))
    A.dispatch("CastSpell", { P1, "Target_Bolt", "Target", "None", 0 })
    j.cast_entity = { SpellCastOutcome = { Result = "Countered" } }
    A.dispatch("CastSpellFailed", { P1, "Target_Bolt", "Target", "None", 0 })
    eq(j.status, "failed", "ended " .. tostring(j.error))
    assert(j.error:find("a reaction countered it", 1, true), j.error)
    eq(#A.held_audits, 0, "no entry")
end)

test("held cast: an order that never began holds nothing back: read live, it doesn't run later", function()
    cast_seen = "none"
    local j = swing()
    tick(15)
    world[P1].comp_names = PAUSED_NAMES
    tick(20)
    eq(j.status, "interrupted", "status " .. tostring(j.error))
    eq(j.error, A.ORDER_PAUSED, "held before it started")
    world[P1].comp_names = nil
    tick(16)
    cast_seen = "state"
    local k = job(op("cast", { char = P1, spell = "Target_Swing", target = NPC }))
    eq(k.status, "running", "not gated " .. tostring(k.error))
end)

test("cast start: a short pause that clears lets the cast finish as usual", function()
    local j = swing()
    world[P1].comp_names = { PAUSED }
    tick(12) -- 0.72 s
    world[P1].comp_names = nil
    tick(8)
    world[P1].comp_names = { PAUSED } -- a second short pause: the clock starts again
    tick(12)
    world[P1].comp_names = nil
    eq(j.status, "running", "not reported " .. tostring(j.error))
    A.dispatch("CastedSpell", { P1, "Target_Swing", "Target", "None", 0 })
    tick(10)
    eq(j.status, "done", "done " .. tostring(j.error))
end)

-- REVIEW-5 F2: the order's stamp outlives its job; every Osiris cast state of the caster loses IgnoreSpellRolls; only
-- the awaited spell marks the job; a late or second cast is a late_cast event.
local pushed_events -- RPC.push calls since a test cleared it
local real_push = RPC.push
RPC.push = function(kind, data)
    if pushed_events then pushed_events[#pushed_events + 1] = { kind = kind, data = data } end
    return real_push(kind, data)
end
local function pushes(kind)
    local out = {}
    for _, p in ipairs(pushed_events or {}) do if p.kind == kind then out[#out + 1] = p.data end end
    return out
end
local function state_of(caster, sp, names)
    local st = { Caster = { Uuid = { EntityUuid = caster } }, SpellId = { Prototype = sp }, CastOptions = names }
    create_hooks.SpellCastState({ SpellCastState = st })
    return st
end

test("late cast: a state after the job gave up is cleared and told as late_cast (F2)", function()
    cast_seen = "none"
    combat_setup(9)
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    tick(60) -- 3.6 s: never started
    eq(j.status, "failed", "gave up " .. tostring(j.error))
    pushed_events = {}
    local st = state_of(P1, "Projectile_Bolt", { "IgnoreSpellRolls", "NoMovement" })
    eq(table.concat(st.CastOptions, ","), "NoMovement", "cleared")
    local late = pushes("late_cast")
    eq(#late, 1, "late_cast"); eq(late[1].spell, "Projectile_Bolt", "spell")
    assert(late[1].note:find("an earlier order went off", 1, true), late[1].note)
end)

test("late cast: two states for one order are both cleared; the second is a late_cast (F2)", function()
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(j.roll.state, "cleared", "first cleared")
    pushed_events = {}
    local st = state_of(P1, "Projectile_Bolt", { "IgnoreSpellRolls" })
    eq(#st.CastOptions, 0, "second cleared")
    local late = pushes("late_cast")
    eq(#late, 1, "late_cast"); assert(late[1].note:find("a second cast for one order", 1, true), late[1].note)
end)

test("late cast: another spell's state leaves the job pending; the player's own cast is left alone (F2)", function()
    cast_seen = "none"
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    pushed_events = {}
    local react = state_of(P1, "Target_OpportunityAttack", { "IsReaction", "IsInterrupt" })
    eq(j.roll.state, "pending", "still pending"); eq(#react.CastOptions, 2, "untouched")
    local other = state_of(P1, "Target_Other", { "IgnoreSpellRolls" })
    eq(#other.CastOptions, 0, "an Osiris cast of another spell still loses the flag")
    eq(j.roll.state, "pending", "pending")
    eq(#pushes("late_cast"), 0, "no late_cast for another spell")
    A.dispatch("CastedSpell", { P1, "Projectile_Bolt" }) -- end the job
    tick(40)
    pushed_events = {}
    local hotbar = state_of(P1, "Projectile_Bolt", { "FromClient", "NoUnsheath" })
    eq(#hotbar.CastOptions, 2, "the hotbar cast untouched"); eq(#pushes("late_cast"), 0, "no late_cast for it")
end)

test("late cast: the stamp expires after ROLL_STAMP_MS (F2)", function()
    bolt()
    job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    clock = clock + A.ROLL_STAMP_MS + 1
    local st = state_of(P1, "Projectile_Bolt", { "IgnoreSpellRolls" })
    eq(#st.CastOptions, 1, "not touched"); eq(A.roll_wait[G.guid(P1)], nil, "stamp gone")
end)

test("check flags (window 7): dropped by default; the probe switch picks them; a reaction keeps its flags", function()
    bolt()
    job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(opts(), KEPT, "default: IgnoreCastChecks and IgnoreTargetChecks dropped with IgnoreSpellRolls")
    local react = state_of(P1, "Target_OpportunityAttack", { "IgnoreCastChecks", "IsReaction" })
    eq(#react.CastOptions, 2, "a reaction keeps its flags")
    reset()
    A.CAST_DROP_EXTRA = false -- probe "off": the old flags
    bolt()
    job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(opts(), "IgnoreHasSpell,IgnoreCastChecks,NoMovement,IgnoreTargetChecks,AvoidDangerousAuras", "off")
    reset()
    A.CAST_DROP_EXTRA = true
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(opts(), "NoMovement,AvoidDangerousAuras", "all three"); eq(j.roll.state, "cleared", "ok")
    reset()
    A.CAST_DROP_EXTRA = { "IgnoreTargetChecks" }
    bolt()
    job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    eq(opts(), "IgnoreHasSpell,IgnoreCastChecks,NoMovement,AvoidDangerousAuras", "only IgnoreTargetChecks dropped")
end)

test("check flags (audit S2-1): one that stays set is a done cast marked unchecked + a cast_unchecked row", function()
    local warned, rows = {}, {}
    local pw, ref = Ext.Utils.PrintWarning, BG3AI.Referee
    Ext.Utils.PrintWarning = function(m) warned[#warned + 1] = m end
    BG3AI.Referee = { record = function(ev, d) rows[#rows + 1] = { ev = ev, d = d } end }
    G.rules_unread = {}
    cast_sticky = { "IgnoreTargetChecks" }
    spell("Projectile_Odd", { TargetRadius = "18", SpellType = "Projectile", UseCosts = "ActionPoint:1", Level = 0,
        TargetConditions = "MysteryTerm()" })
    local j = job(op("cast", { char = P1, spell = "Projectile_Odd", target = NPC }))
    eq(j.roll.state, "cleared", "the roll flag went: not failed"); eq(#called("PurgeOsirisQueue"), 0, "no purge")
    eq(opts(), "IgnoreHasSpell,NoMovement,AvoidDangerousAuras,IgnoreTargetChecks", "IgnoreTargetChecks stayed")
    A.dispatch("CastedSpell", { P1, "Projectile_Odd" })
    tick(math.ceil(A.PROJECTILE_SETTLE_MS / 60) + 5)
    eq(j.status, "done", "status " .. tostring(j.error))
    eq(j.result.unchecked, "the game cast it without checking its own rules (IgnoreTargetChecks stayed set)", "field")
    eq(#rows, 1, "one referee row"); eq(rows[1].ev, "cast_unchecked", "event")
    eq(rows[1].d.uuid, G.guid(P1), "uuid"); eq(rows[1].d.spell, "Projectile_Odd", "spell")
    eq(rows[1].d.flags, "IgnoreTargetChecks", "flags")
    -- the guard leaves TargetConditions to the engine (window 9 R3): with IgnoreTargetChecks kept, nothing checked
    -- them; the row carries the guard's reading of them at that target
    eq(rows[1].d.rules_unread, nil, "no caster terms unread")
    eq(rows[1].d.target_rules, "Projectile_Odd needs, at this target: MysteryTerm() (not read)", "target_rules")
    local said = table.concat(warned, "\n")
    assert(said:find("IgnoreTargetChecks stayed set", 1, true), said)
    assert(said:find("Projectile_Odd TargetConditions: term MysteryTerm not read", 1, true), said) -- the fallback read
    -- a late cast whose flags won't clear: both rows
    rows = {}
    local late = setmetatable({ Caster = { Uuid = { EntityUuid = P1 } }, SpellId = { Prototype = "Projectile_Odd" } },
        { __index = function(_, k)
            if k == "CastOptions" then return { "IgnoreSpellRolls", "IgnoreTargetChecks" } end
        end, __newindex = function() end })
    create_hooks.SpellCastState({ SpellCastState = late })
    Ext.Utils.PrintWarning, BG3AI.Referee = pw, ref
    eq(#rows, 2, "rows"); eq(rows[1].ev, "cast_unchecked", "late unchecked"); eq(rows[2].ev, "cast_unrolled", "late")
end)

test("engine refusal (window 7): CastSpellFailed says the game's own reason when the cast entity has one", function()
    cast_outcome = "CantCast"
    bolt()
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    A.dispatch("CastSpellFailed", { P1, "Projectile_Bolt" })
    eq(j.status, "failed", "status")
    assert(j.error:find("the game refused the cast: it can't be cast now (its requirements aren't met) (the game's"
        .. " CantCast)", 1, true), j.error)
    reset()
    cast_outcome = "None" -- nothing read: the old words
    bolt()
    j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    A.dispatch("CastSpellFailed", { P1, "Projectile_Bolt" })
    assert(j.error:find("the game refused the cast (no reason given)", 1, true), j.error)
end)

test("R3 fail closed: IgnoreTargetChecks stuck + the guard reads the target as ruled out -> the cast is stopped",
    function()
    local rows = {}
    local pw, ref = Ext.Utils.PrintWarning, BG3AI.Referee
    Ext.Utils.PrintWarning = function() end
    BG3AI.Referee = { record = function(ev, d) rows[#rows + 1] = { ev = ev, d = d } end }
    cast_sticky = { "IgnoreTargetChecks" }
    osiv[key("IsDead", NPC)] = 1
    spell("Projectile_Odd", { TargetRadius = "18", SpellType = "Projectile", UseCosts = "ActionPoint:1", Level = 0,
        TargetConditions = "not Dead()" })
    local j = job(op("cast", { char = P1, spell = "Projectile_Odd", target = NPC }))
    eq(#called("UseSpell"), 1, "ordered: the guard doesn't pre-check targets")
    eq(#called("PurgeOsirisQueue"), 1, "stopped at the cast state: the engine won't check the target")
    eq(rows[1].ev, "cast_unchecked", "row"); eq(rows[1].d.flags, "IgnoreTargetChecks", "flags")
    eq(rows[1].d.target_refused, "Projectile_Odd can't target that: the target is dead", "the guard's verdict")
    tick(math.ceil(A.ROLL_STOP_MS / 60) + 2)
    eq(j.status, "failed", "nothing came of it")
    eq(j.error, "Projectile_Odd can't target that: the target is dead (the game wouldn't check the target:"
        .. " IgnoreTargetChecks stayed set): stopped, nothing cast (the queue purged, no cast in 2.5 s)", "words")
    -- the purge didn't stop it: the game cast it anyway; said in the result and recorded
    reset()
    rows = {}
    cast_sticky = { "IgnoreTargetChecks" }
    osiv[key("IsDead", NPC)] = 1
    spell("Projectile_Odd", { TargetRadius = "18", SpellType = "Projectile", UseCosts = "ActionPoint:1", Level = 0,
        TargetConditions = "not Dead()" })
    j = job(op("cast", { char = P1, spell = "Projectile_Odd", target = NPC }))
    A.dispatch("CastedSpell", { P1, "Projectile_Odd" })
    tick(math.ceil(A.PROJECTILE_SETTLE_MS / 60) + 5)
    eq(j.status, "done", "it went: " .. tostring(j.error))
    assert(j.result.target_unchecked:find("the target is dead", 1, true), j.result.target_unchecked)
    eq(rows[#rows].ev, "cast_target_unchecked", "recorded")
    -- the target read as allowed (or unread): the cast goes on, only the row
    reset()
    rows = {}
    cast_sticky = { "IgnoreTargetChecks" }
    osiv[key("IsDead", NPC)] = 0
    spell("Projectile_Odd", { TargetRadius = "18", SpellType = "Projectile", UseCosts = "ActionPoint:1", Level = 0,
        TargetConditions = "not Dead()" })
    job(op("cast", { char = P1, spell = "Projectile_Odd", target = NPC }))
    eq(#called("PurgeOsirisQueue"), 0, "not stopped"); eq(rows[1].d.target_refused, nil, "no verdict")
    Ext.Utils.PrintWarning, BG3AI.Referee, cast_sticky = pw, ref, false
end)

test("self-check: a hook that doesn't register is said loudly at load (REVIEW-5)", function()
    local said = {}
    local onc, pe, pw, hook = Ext.Entity.OnCreate, Ext.Utils.PrintError, Ext.Utils.PrintWarning, A.roll_hook
    Ext.Entity.OnCreate = function() error("no OnCreate on this build") end
    Ext.Utils.PrintError = function(m) said[#said + 1] = m end
    A.roll_hook = nil
    dofile(LUA .. "/Server/ActionsRolls.lua")
    Ext.Entity.OnCreate, Ext.Utils.PrintError, Ext.Utils.PrintWarning = onc, pe, pw
    eq(A.roll_hook, false, "not registered")
    eq(#said, 1, "said once"); assert(said[1]:find("SELF-CHECK FAILED", 1, true), said[1])
    A.roll_hook = hook
end)

test("engine refusal (audit S3-2): at a ground point, target reasons are said neutrally", function()
    spell("Target_Spot", { TargetRadius = "18", SpellType = "Target", UseCosts = "ActionPoint:1", Level = 0 })
    for _, r in ipairs({ "MissingTarget", "TooFewTargets", "InvalidTarget" }) do
        reset()
        spell("Target_Spot", { TargetRadius = "18", SpellType = "Target", UseCosts = "ActionPoint:1", Level = 0 })
        cast_outcome = r
        local j = job(op("cast", { char = P1, spell = "Target_Spot", pos = { 5, 0, 0 } }))
        A.dispatch("CastSpellFailed", { P1, "Target_Spot" })
        eq(j.status, "failed", "status")
        assert(j.error:find("the game refused the cast: it can't be cast at that spot", 1, true), j.error)
        assert(not j.error:find(r, 1, true), "no engine code: " .. j.error)
    end
    -- a creature target keeps the game's reason (the guard checked it is in view first)
    reset()
    bolt()
    cast_outcome = "InvalidTarget"
    local j = job(op("cast", { char = P1, spell = "Projectile_Bolt", target = NPC }))
    A.dispatch("CastSpellFailed", { P1, "Projectile_Bolt" })
    assert(j.error:find("the target isn't a valid target for it (the game's InvalidTarget)", 1, true), j.error)
    -- other reasons at a point stay
    reset()
    spell("Target_Spot", { TargetRadius = "18", SpellType = "Target", UseCosts = "ActionPoint:1", Level = 0 })
    cast_outcome = "CantCast"
    j = job(op("cast", { char = P1, spell = "Target_Spot", pos = { 5, 0, 0 } }))
    A.dispatch("CastSpellFailed", { P1, "Target_Spot" })
    assert(j.error:find("(the game's CantCast)", 1, true), j.error)
end)

-- Weapon sets (live w10 "Sneak cast probe load"): Sneak Attack (Melee) ordered by Osiris with the bow drawn was
-- refused InvalidTarget; the hotbar pick draws the melee weapons first. The stub game draws the set the WeaponSet
-- write names only when the test says so (draw()).
local function sneak(sheathing)
    spell("Target_Sneak", { TargetRadius = "18", SpellType = "Target", UseCosts = "ActionPoint:1", Level = 0,
        Sheathing = sheathing })
end
local function armed(set, drawn)
    world[P1].comps.WeaponSet = { WeaponSet = set }
    world[P1].comps.Unsheath = { State = drawn }
end
local function draw(state) world[P1].comps.Unsheath.State = state end
Osi.SetWeaponUnsheathed = record("SetWeaponUnsheathed")

test("weapon set: a melee spell with the bow drawn switches to the melee set, then is ordered once it is drawn",
    function()
    sneak("Melee")
    armed("Ranged", "Ranged")
    local j = job(op("cast", { char = P1, spell = "Target_Sneak", target = NPC }))
    eq(j.status, "running", "status " .. tostring(j.error))
    eq(world[P1].comps.WeaponSet.WeaponSet, "Melee", "the set switched, as the player's toggle does")
    local un = called("SetWeaponUnsheathed")
    eq(#un, 2, "sheathed and drawn again"); eq(un[1][3], 0, "sheathe first"); eq(un[2][3], 1, "then draw")
    eq(#called("UseSpell"), 0, "not ordered while the bow is still drawn")
    tick(2)
    eq(#called("UseSpell"), 0, "still not")
    draw("Melee")
    tick(2)
    eq(#called("UseSpell"), 1, "ordered once the melee weapons are drawn")
    eq(j.status, "running", "the cast runs on " .. tostring(j.error))
end)

test("weapon set: the redraw after the set write draws the selected set, so the cast is ordered (live w10 L4: the "
    .. "write alone left the bow drawn)", function()
    -- the stub plays the engine as L4 read it: the WeaponSet write alone leaves Unsheath on the old set; drawing again
    -- (SetWeaponUnsheathed(C, 1, _)) draws the selected set
    local plain = Osi.SetWeaponUnsheathed
    Osi.SetWeaponUnsheathed = function(c, on, instant)
        record("SetWeaponUnsheathed")(c, on, instant)
        if on == 1 then draw(world[c].comps.WeaponSet.WeaponSet) end
    end
    sneak("Melee")
    armed("Ranged", "Ranged")
    local j = job(op("cast", { char = P1, spell = "Target_Sneak", target = NPC }))
    tick(2)
    Osi.SetWeaponUnsheathed = plain
    eq(world[P1].comps.Unsheath.State, "Melee", "the melee weapons drawn")
    eq(#called("UseSpell"), 1, "ordered without anything else drawing the swords")
    eq(j.status, "running", "the cast runs on " .. tostring(j.error))
end)

test("weapon set: the reverse, a ranged spell with the swords drawn switches to the ranged set", function()
    sneak("Ranged")
    armed("Melee", "Melee")
    local j = job(op("cast", { char = P1, spell = "Target_Sneak", target = NPC }))
    eq(world[P1].comps.WeaponSet.WeaponSet, "Ranged", "switched")
    draw("Ranged")
    tick(2)
    eq(#called("UseSpell"), 1, "ordered")
    eq(j.status, "running", "runs")
end)

test("weapon set: a switch that doesn't take fails the cast with what was read, nothing ordered", function()
    sneak("Melee")
    armed("Ranged", "Ranged")
    local j = job(op("cast", { char = P1, spell = "Target_Sneak", target = NPC }))
    tick(math.ceil(A.WEAPON_SWITCH_MS / 60) + 2)
    eq(j.status, "failed", "status")
    eq(j.error, "the switch to the melee weapons didn't take (weapon set Melee, Ranged drawn after 1.5 s): not cast",
        "why")
    eq(#called("UseSpell"), 0, "never ordered")
end)

test("weapon set: the right set, a sheathed caster on the right set, a spell naming no set or a caster without "
    .. "weapon sets: ordered at once, nothing written", function()
    for _, c in ipairs({ { "Melee", "Melee", "Melee" }, { "Melee", "Melee", "Sheathed" },
        { "DontChange", "Ranged", "Ranged" }, { "Melee" } }) do
        reset()
        sneak(c[1])
        if c[2] then armed(c[2], c[3]) end
        local before = c[2]
        op("cast", { char = P1, spell = "Target_Sneak", target = NPC })
        eq(#called("UseSpell"), 1, c[1] .. "/" .. tostring(c[2]) .. "/" .. tostring(c[3]) .. ": ordered at once")
        eq(world[P1].comps.WeaponSet and world[P1].comps.WeaponSet.WeaponSet, before, "the set left as it was")
    end
end)
