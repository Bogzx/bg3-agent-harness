-- Part of Server/Actions.lua (split for the 1000-line cap): the rolls of the casts the harness orders, and when a
-- cast has started. Loaded before ActionsCast.lua, which calls these at its order, CastedSpell and on_tick.
--
-- Forced hits (ops/logs/arena-dice.md "H4 cast path"; live 2026-11-03: Osi.UseSpell casts hit 8/8 at AC 35 and
-- Sacred Flame never rolled a save, while the hotbar route missed 9/9): a cast an Osiris UseSpell /
-- UseSpellAtPosition starts carries IgnoreSpellRolls in its SpellCastState.CastOptions, so its SpellRoll (attack
-- roll, saving throw) was skipped and its success applied. A player's cast rolls. The order stamps the caster, and
-- when the cast entity is made (SpellCastState OnCreate, before the roll) the flag is dropped and read back. Live
-- (cast-rolls probe rerun): CastOptions reads and writes as a Lua table of flag names, and the write there gave 6/6
-- misses at AC 35 and 2/6 saves made; the cast's start request is too late.
--
-- REVIEW-5 F2: the stamp outlives the job (ROLL_STAMP_MS). Every cast state of a stamped caster that carries
-- IgnoreSpellRolls (only an Osiris order makes one: the game's own casts and the player's hotbar clicks never carry
-- it, live) is cleared, whatever its job did: a cast that starts after its job gave up, or a second cast for one
-- order. Only a state of the awaited spell marks the job's cast; a late or second one is a late_cast event, so the
-- agent hears that an earlier attack went off. F7: a cast that went through without its roll is reported done with
-- unrolled = true (and a referee record), never as failed: the agent must not order it again.

local RPC = BG3AI.RPC
local U = BG3AI.Util
local G = BG3AI.Guard
local A = BG3AI.Actions

A.ROLL_STAMP_MS = 20000
A.ROLL_STOP_MS = 2500 -- a failed clear: no CastedSpell this long after the purge = stopped
A.roll_wait = A.roll_wait or {} -- caster guid -> {job, spell, t}: the last order's stamp, kept past its job

-- The flags the write drops. CAST_DROP: the roll flag; a cast that keeps it is stopped or marked unrolled.
-- CAST_DROP_EXTRA: check flags the cast loses as well, so the engine checks the spell's own rules as for a player
-- (Requirements, RequirementConditions, TargetConditions). Default CAST_DROP_CHECKS (window 7 per-flag probe: with
-- either one dropped the control cast still went, and without IgnoreCastChecks the engine refused Rage out of
-- combat itself). IgnoreHasSpell stays: dropping it refused every cast (window 6/7). The guard's own rule check of
-- the caster (GuardRules.lua: Requirements, RequirementConditions) still runs first; TargetConditions are the
-- engine's alone (window 9 R3). A check flag that won't clear only warns and is recorded for the referee (with the
-- guard's reading of the target conditions when IgnoreTargetChecks stayed). Probe switch
-- (tools/dev/probe_cast_checks.py): false = none, a list = those flags, true = all of CAST_DROP_PROBE.
A.CAST_DROP = { "IgnoreSpellRolls" }
A.CAST_DROP_CHECKS = { "IgnoreCastChecks", "IgnoreTargetChecks" }
A.CAST_DROP_PROBE = { "IgnoreCastChecks", "IgnoreTargetChecks", "IgnoreHasSpell" }
if A.CAST_DROP_EXTRA == nil then A.CAST_DROP_EXTRA = A.CAST_DROP_CHECKS end

-- At the order (right before the Osiris call): the cast it becomes must lose IgnoreSpellRolls.
function A.cast_rolls(job, char, spell, target)
    job.roll = { spell = spell, state = "pending", target = target }
    A.roll_wait[G.guid(char)] = { job = job, spell = spell, t = RPC.now_ms() }
end

-- The referee ring (hidden from the agent): a cast that went through without its roll.
local function referee(ev, data)
    local R = BG3AI.Referee
    if R and R.record then pcall(R.record, ev, data) end
end

-- A clear that fails at the cast state's creation purges the queue after the cast entity exists. Live (window 5) a
-- purge cancelled a started, paused cast, but that it always stops one is not shown: the job reports once it is
-- known (A.roll_stop_tick). resolved: called at the cast's CastedSpell (no cast state was seen): it went through.
local function roll_failed(job, why, resolved)
    job.roll.state, job.roll.why = "failed", why
    if resolved then
        job.roll.unrolled = true
        referee("cast_unrolled", { uuid = job.char, spell = job.roll.spell, why = why })
        return
    end
    job.stopping = true -- the purge is ours; on_finish purges no more
    pcall(G.osi, "PurgeOsirisQueue", job.char)
    job.roll.failed_ms = RPC.now_ms()
end

-- Fail closed (R3): IgnoreTargetChecks stayed set, so the engine won't check this cast's target, and the guard's
-- reading of its TargetConditions is false: the cast is stopped as a failed roll clear is (purged, reported once
-- nothing came of it). why = the guard's refusal words.
local function target_stop(job, why)
    job.roll.state, job.roll.why, job.roll.target_stop = "failed", why, true
    job.stopping = true
    pcall(G.osi, "PurgeOsirisQueue", job.char)
    job.roll.failed_ms = RPC.now_ms()
end

-- A cast stopped by target_stop that the game cast all the same (the purge didn't stop it): said, and recorded.
local function target_went(r, uuid)
    r.went = true
    referee("cast_target_unchecked", { uuid = uuid, spell = r.spell, why = r.why })
end

-- A job's on_tick, first: while its clear has failed and nothing came of it yet, nothing else of it runs.
-- went: the job's own sign that the cast resolved (sneak: SNEAKING came); a cast's sign is its CastedSpell.
function A.roll_stop_tick(job, went)
    local r = job.roll
    if not r or r.state ~= "failed" or r.unrolled or r.went or job.status ~= "running" then return false end
    if went then
        if r.target_stop then
            target_went(r, job.char)
            return false
        end
        r.unrolled = true
        referee("cast_unrolled", { uuid = job.char, spell = r.spell, why = r.why })
        return false
    end
    if RPC.now_ms() - r.failed_ms >= A.ROLL_STOP_MS then
        local stopped = string.format(" nothing cast (the queue purged, no cast in %.1f s)", A.ROLL_STOP_MS / 1000)
        if r.target_stop then
            RPC.finish_job(job, "failed", nil, r.why .. " (the game wouldn't check the target: IgnoreTargetChecks"
                .. " stayed set): stopped," .. stopped)
        else
            RPC.finish_job(job, "failed", nil, "the game would have cast it without its roll (" .. r.why .. "):"
                .. " stopped," .. stopped)
        end
    end
    return true
end

-- What a done result says of a cast that went through without its roll.
function A.unrolled_result(job, res)
    if job.roll and job.roll.unrolled then
        res.unrolled = "the game cast it without its roll (" .. tostring(job.roll.why) .. ")"
    end
    if job.roll and job.roll.went then
        res.target_unchecked = "the game cast it at a target the guard reads as not allowed (" .. job.roll.why
            .. "): IgnoreTargetChecks stayed set and the stop didn't take"
    end
    if job.roll and job.roll.unchecked then
        res.unchecked = "the game cast it without checking its own rules (" .. table.concat(job.roll.unchecked, ",")
            .. " stayed set)"
    end
    return res
end

-- CastOptions as a list of flag names, or nil.
-- bg3se (Windows) gives a bitfield as a cpp object, not a table: its __Labels is the table of the set flags' names
-- (BitfieldValueMetatable::Index); a write still takes a table of names. bg3le gives the table itself.
local function flag_names(v)
    local okl, labels = pcall(function() return v.__Labels end)
    if okl and type(labels) == "table" then v = labels end
    if type(v) ~= "table" then return nil end
    local out = {}
    for _, n in ipairs(v) do out[#out + 1] = tostring(n) end
    return out
end

local function has(names, flag)
    for _, n in ipairs(names) do if n == flag then return true end end
    return false
end

local function state_spell(st)
    local ok, sid = pcall(function() return st.SpellId end)
    if not ok or sid == nil then return nil, nil end
    local okp, p = pcall(function() return sid.Prototype end)
    local oko, o = pcall(function() return sid.OriginatorPrototype end)
    return okp and p or nil, oko and o or nil
end

-- Drops `drop` from the state's CastOptions; returns the names after (nil = unread) and the flags that stayed.
local function strip(st, names, drop)
    local keep, any = {}, false
    for _, n in ipairs(names) do
        if has(drop, n) then any = true else keep[#keep + 1] = n end
    end
    if any then st.CastOptions = keep end
    local after = flag_names(st.CastOptions)
    local stuck, kept = {}, {}
    for _, f in ipairs(drop) do
        if not after or has(after, f) then
            if has(A.CAST_DROP, f) then stuck[#stuck + 1] = f else kept[#kept + 1] = f end
        end
    end
    if #kept > 0 then
        Ext.Utils.PrintWarning("[BG3AI] cast checks: " .. table.concat(kept, ",") .. " stayed set (the engine won't"
            .. " check those rules for this cast; the guard checked only the caster's before the order)")
    end
    return after, stuck, kept
end

-- Audit S2-1: a check flag that stayed set = a cast the engine didn't check. Not refused (a stuck write was never
-- seen live, and a purge after the cast state exists doesn't surely stop it, audit S2 b): recorded for the referee
-- with the caster's terms the guard couldn't read for it (nothing checked those), and the done result says it. With
-- IgnoreTargetChecks kept, nothing checked the target conditions either (the guard leaves them to the engine, window
-- 9 R3): target_rules is the guard's reading of them at that target (G.explain_target), for the referee.
-- Returns the guard's refusal words when it reads the target conditions as false (R3: fail closed, the caller stops
-- the cast), else nil.
local function unchecked(caster, spell, kept, target)
    local last = G.rules_last and G.rules_last[caster]
    local tc, refused
    if target and has(kept, "IgnoreTargetChecks") then
        local ok, w = pcall(G.explain_target, caster, spell, target)
        tc = ok and w or nil
        local okr, r = pcall(G.target_refusal, caster, spell, target)
        refused = okr and r or nil
    end
    referee("cast_unchecked", { uuid = caster, spell = spell, flags = table.concat(kept, ","),
        rules_unread = last and last.spell == spell and #last.terms > 0 and table.concat(last.terms, "; ") or nil,
        target_rules = tc, target_refused = refused })
    return refused
end

-- The roll flag plus the check flags of CAST_DROP_EXTRA.
local function drop_list()
    local extra = A.CAST_DROP_EXTRA == true and A.CAST_DROP_PROBE or type(A.CAST_DROP_EXTRA) == "table"
        and A.CAST_DROP_EXTRA or {}
    local drop = {}
    for _, f in ipairs(A.CAST_DROP) do drop[#drop + 1] = f end
    for _, f in ipairs(extra) do drop[#drop + 1] = f end
    return drop
end

-- The engine's own reason for refusing the job's cast (SpellCastOutcome.Result on the cast entity, bg3se
-- SpellCastFailReason), in plain words, and the game's code; nil when it doesn't read.
A.FAIL_REASONS = {
    Canceled = "the cast was cancelled", InvalidSpell = "the action isn't valid for this character",
    MissingTarget = "it has no target", CantCast = "it can't be cast now (its requirements aren't met)",
    InvalidTarget = "the target isn't a valid target for it", CantUseSource = "the caster can't use its source",
    CantSpendUseCosts = "its cost can't be paid", MissingAnimations = "the game has no animation for it",
    MissingTargetPosition = "it has no target position", TooManyTargets = "too many targets",
    TooFewTargets = "too few targets", MissingCaster = "no caster", DeadTarget = "the target is dead",
    EqualTargets = "the same target was picked twice", CantFindCastPosition = "no spot to cast it from",
    BlockedRequiredMove = "the move it needs is blocked", InvalidCastPosition = "the cast position isn't valid",
    CantMove = "the caster can't move", MovementFailed = "the move to cast it failed",
    ServerTimeout = "the game timed out", Countered = "a reaction countered it",
}
A.SPOT_REASONS = { MissingTarget = true, TooFewTargets = true, InvalidTarget = true }
function A.engine_refusal(job)
    local e = job and job.cast_entity
    if not e then return nil end
    local ok, r = pcall(function() return e.SpellCastOutcome.Result end)
    if not ok or r == nil then return nil end
    r = tostring(r)
    if r == "None" or r == "0" then return nil end
    -- audit S3-2: at a ground point these depend on which creatures the engine finds there, hidden ones too; a
    -- player's cursor at that spot shows none of it
    if job.cast_at_pos and A.SPOT_REASONS[r] then return "it can't be cast at that spot", r end
    return (A.FAIL_REASONS[r] or "reason " .. r) .. " (the game's " .. r .. ")", r
end

-- live.md Stray row read: an order starting cancels the caster's live hover preview, and that CastSpellFailed names the
-- preview's spell, with nothing to tell it from the order's. Its own cast alive with no outcome, and not yet begun, the
-- job didn't fail (every real failure on record reads an outcome): with this ended, our purge took a live swing, read
-- on p4a-6 and b1; dropped, the swing landed 2 of 2. A real one with no outcome ends at the bound, in the same words.
function A.failed_not_own(job, why)
    if not job.cast_entity or job.spell_begun then return false end
    local ok, outcome = pcall(function() return job.cast_entity.SpellCastOutcome end)
    if not ok or outcome ~= nil then return false end
    job.not_own_failed = job.not_own_failed or { t = RPC.now_ms(), why = why }
    return true
end

function A.not_own_bound(job, ms)
    local f = job.not_own_failed
    if not f or job.spell_begun or job.casted or job.paused_ms or RPC.now_ms() - f.t < ms then return false end
    RPC.finish_job(job, "failed", nil, f.why)
    return true
end

-- SpellCastState OnCreate of a stamped caster.
function A.roll_cast_state(entity)
    if not next(A.roll_wait) then return end
    local st = entity.SpellCastState
    local ok, u = pcall(function() return st.Caster.Uuid.EntityUuid end)
    local caster = ok and G.guid(u) or nil
    local w = caster and A.roll_wait[caster]
    if not w then return end
    if RPC.now_ms() - w.t > A.ROLL_STAMP_MS then
        A.roll_wait[caster] = nil
        return
    end
    local job, names = w.job, flag_names(st.CastOptions)
    -- live.md Stray row read: the client's hover preview is a cast state on the caster, of any spell it hovers
    if names and has(names, "IsPreview") then return end
    local p, o = state_spell(st)
    local same = (p == nil and o == nil) or p == w.spell or o == w.spell
    if same and job.status == "running" and job.roll.state == "pending" then -- the awaited cast
        if not names then return roll_failed(job, "its CastOptions don't read as flag names") end
        job.cast_entity = entity -- its SpellCastOutcome says why the engine refused it (A.engine_refusal)
        local after, stuck, kept = strip(st, names, drop_list())
        local refused
        if #kept > 0 then
            job.roll.unchecked = kept
            refused = unchecked(caster, w.spell, kept, job.roll.target)
        end
        if refused and #stuck == 0 then
            job.cast_entity = entity
            return target_stop(job, refused)
        end
        if #stuck > 0 then
            return roll_failed(job, table.concat(stuck, ",") .. " stayed set: "
                .. (after and table.concat(after, ",") or "unread"))
        end
        job.roll.state, job.roll.options = "cleared", after
        job.state_ms = RPC.now_ms() -- the cast exists: it started (on_tick's no-start check counts it)
        return
    end
    -- Not the awaited cast: only an Osiris order's cast carries the flag; it rolls and is checked too.
    if not names or not has(names, "IgnoreSpellRolls") then return end
    local _, stuck, kept = strip(st, names, drop_list())
    if #kept > 0 then unchecked(caster, p or o or w.spell, kept) end
    if same then
        RPC.push("late_cast", { uuid = caster, spell = w.spell,
            note = (job.status == "running" and "a second cast for one order" or "an earlier order went off after its"
                .. " result") .. (#stuck > 0 and ", without its roll" or "") })
    end
    if #stuck > 0 then referee("cast_unrolled", { uuid = caster, spell = p or o or w.spell, why = "late cast" }) end
end

-- Live window 5 (ops/logs/live.md, melee-swap A/B): 3 of 10 Main Hand Attacks "never started" although their cast
-- state was made at 70-270 ms: Karlach's own reaction prompt (Reckless Attack, "needs 15 to hit") paused the cast
-- (ls::anubis::PausedComponent on the caster from ~0.8-1.4 s) and the 3 s no-start check purged it. A started cast
-- the game holds paused this long is reported as paused, its tasks kept: the answer decides what comes of it (S6 L5:
-- 4 of 9 were countered, and a Magic Missile countered from out of sight left no event for its caster).
A.CAST_PAUSED_COMP = "ls::anubis::PausedComponent"
A.CAST_PAUSED_MS = 1000
A.CAST_PAUSED = "the cast started and the game paused it for a reaction decision (a reaction prompt is open):"
    .. " answer it (react) if it is yours; the answer can change or stop the cast, and the state here is from before it"
A.ORDER_PAUSED = "the game paused for a reaction decision before this order started (a reaction prompt is open):"
    .. " answer it (react) if it is yours; read live, an order held this way didn't run after the answer and its action"
    .. " stayed"

function A.cast_paused(char)
    local ok, names = pcall(function() return Ext.Entity.Get(char):GetAllComponentNames() end)
    if not ok or type(names) ~= "table" then return false end
    for _, n in ipairs(names) do if n == A.CAST_PAUSED_COMP then return true end end
    return false
end

-- L5 scratch (ops/logs/live.md, 00:39:40): a paused cast's job ends `interrupted`, so on_finish's resource audit never
-- saw it land: Blue Birch's released Healing Word healed and left its slots at 4/4. Normal play goes the same way. The
-- job leaves its audit here, and the cast's CastedSpell runs it once the game has settled, as a finished job's does.
-- A lost cast's entry has to expire (REVIEW-reactions.md M1): its snapshot is the old order's, so a rest and a later
-- cast of the spell would read as slots owed. It goes once the caster has stood unpaused for HELD_LANDS_MS. Too short
-- leaves a slow landing unpaid; too long only keeps an entry through an immediate recast, which regains nothing.
A.HELD_LANDS_MS = 5000
A.held_audits = A.held_audits or {}

-- Section 16 read A (live.md 08:01:41, 08:03:05): a countered Magic Missile read Action 1/1 until between +4 s and +6 s
-- after the answer, when the game charged it. An order sent at +1 s passed everything: the pause component had gone
-- with the answer, the job had ended, and the guard read the action as there. It ran after the hold, and one action
-- bought the countered cast and a full Scorching Ray. A player can't order there: the game's UI is busy with the cast.
-- So a cast that began and was paused holds its character's orders until it has resolved: it landed, the game took its
-- cost (a countered cast never lands), or it stood unpaused for HELD_RESOLVE_MS, so no read can wedge the character.
A.HELD_RESOLVE_MS = 10000
A.CAST_UNRESOLVED = "this character's last cast is still resolving after a reaction: its cost may not show yet, and no"
    .. " order but end_turn starts for this character until it has (at most 10 s after any prompt closes)"

function A.hold_audit(job, char, matches, audit, check, spell)
    local st = spell and Ext.Stats.Get(spell)
    A.held_audits[#A.held_audits + 1] = { char = char, matches = matches, audit = audit, side = job.side,
        began = job.began and true or nil, check = check, entity = job.cast_entity,
        gives_free = st and G.extra_attack_spell(spell, st) or nil }
end

-- Before the jobs in A.dispatch, so A.held_landing can tell them this CastedSpell is a held cast's.
function A.held_cast_landed(caster, spell)
    A.held_claimed = false
    local now = RPC.now_ms()
    for _, h in ipairs(A.held_audits) do
        local lost = h.free_ms and now - h.free_ms >= A.HELD_LANDS_MS
        if not lost and not h.landed_ms and h.matches({ caster, spell }) then
            h.landed_ms = now
            A.held_claimed = true
            return
        end
    end
end

-- s5-rx-3 312.7, 467.7: an Extra Attack ordered after the game charged a held attack and before it landed took that
-- landing as its own: done, no_damage, "without its roll", then its real swing went. A job with no cast state yet
-- hasn't started, so a landing a held cast claims isn't its. With a state it is, whatever the entry says: a held cast
-- that was lost still has an entry for HELD_LANDS_MS.
function A.held_landing(job)
    return A.held_claimed and job.roll and job.roll.state == "pending"
end

-- Live, held-claim read gapranged3: a held arrow's hit at +351 ms, after its CastedSpell at +150, counted in the order
-- queued behind it, whose own CastSpell came at +1081. AttackedBy has no cast id, but an order behind a held cast
-- hasn't swung before its own CastSpell. Not its cast state: that comes about 930 ms earlier (a30-read c1-1..3), so by
-- these reads before the held hit. Only behind a held entry: 33 of 33 own hits read came after a CastSpell, but
-- elsewhere it isn't needed, and a cast with none would lose its hit. A held hit after that CastSpell counts as own.
function A.order_unstarted(job)
    return job.behind_held and job.roll and not job.spell_begun and not job.casted
end

function A.held_for(char)
    for _, h in ipairs(A.held_audits) do
        if G.same(h.char, char) then return true end
    end
    return false
end

-- live.md 01:11:51: a Counterspell set to always raises no prompt and no pause, and the cast ends failed, reason
-- Countered, with action 1 after. An enemy's reaction has no prompt either. The cost comes later here too, so the same
-- hold. It never lands, so its audit (set by on_finish) waits for the game's charge instead: a30-read, by hotbar a
-- countered Haste paid Action and L3, by Osiris Action alone, as the game doesn't charge an Osiris cast's slot.
-- Outcome Countered only: a Canceled is unread on the player's route. With no cost read by the bound: nothing.
function A.hold_countered(job, char, check)
    local function never() return false end
    A.hold_audit({ side = job.side, began = true }, char, never, nil, check)
    local h = A.held_audits[#A.held_audits]
    h.free_ms, h.countered = RPC.now_ms(), true
    return h
end

-- What the game itself charges an Osiris cast (bonus at +1.2 s on a landed Divine Favour, charged_by_guard the slot),
-- so a countered cast's audit leaves it, whenever it comes.
A.TURN_RESOURCES = { ActionPoint = true, BonusActionPoint = true, ReactionActionPoint = true, Movement = true }

-- live.md 05:50, countered-read part 4: a Riposte's Canceled comes on a swing that rolled and missed: 10 of 10 dice
-- read in the handler were below the dc. As a player sees: a miss. No die read, one at or over its dc, or a natural 20:
-- not called a miss.
function A.cast_missed(job)
    local L = BG3AI.RollLog
    local any = false
    for _, d in pairs(job.cast_entity and L and L.castDice and L.castDice(job.cast_entity) or {}) do
        if not (d.type:find("Attack") and d.total and d.dc and d.total < d.dc and d.natural ~= 20) then return false end
        any = true
    end
    return any
end

-- A cast's hits (AttackedBy) and statuses into its done result res: a finished cast's, and one the game Canceled after
-- its hit landed (H10). Returns res.
function A.hits_into(res, job)
    if #job.hits > 0 then
        local total = 0
        for _, h in ipairs(job.hits) do total = total + (h.amount or 0) end
        res.damage, res.total_damage = job.hits, total
    end
    if #job.statuses > 0 then res.statuses = job.statuses end
    return res
end

-- countered-read part 1 (live.md, 2 of 2): countered on a prompt, the cast's CastSpellFailed comes after its job has
-- ended, about +4.9 s from the answer, and its outcome reads Countered at that moment only: nil before and after. A
-- decline has no such failed. From here the entry goes as hold_countered's does: its audit waits for the game's charge.
function A.held_cast_failed(caster, spell)
    for _, h in ipairs(A.held_audits) do
        local why = h.entity and not h.landed_ms and not h.countered and h.matches({ caster, spell })
            and select(2, A.engine_refusal({ cast_entity = h.entity }))
        if why == "Countered" then
            h.countered = true
            return
        elseif why then
            h.failed = true
        end
    end
end

-- A held cast that still holds its character's orders.
local function held_open(h, now)
    if not h.began or h.resolved then return false end
    if A.cast_paused(h.char) then return true end
    -- until its audit has run: an order here would read the audit's deduction as its own, and pay nothing itself
    if h.countered and A.cost_taken(h.char, h.check) then return true end
    if A.cost_taken(h.char, h.check) or (h.free_ms and now - h.free_ms >= A.HELD_RESOLVE_MS) then
        h.resolved = true
        return false
    end
    return true
end

-- live.md "L12 on main 807dce16", rows 389, 871: the charge lifts the gate, then for about 100-200 ms a Fighter's free
-- status isn't on (t1, m1, EXTRA_ATTACK_2, _Q, EXTRA_ATTACK), so a swing sent 104-118 ms before the held cast's
-- CastedSpell read "not enough action", while a free attack came. The status reads on before CastedSpell (t1, m1).
-- Words only: an order that passes today still passes (#120). Only a held weapon attack with an Action cost: nothing
-- else brings the status (ExtraAttackSpellCheck, HasUseCosts in Passive.txt).
A.CAST_UNLANDED = "not enough action yet: this character's last cast is still resolving after a reaction, and any free"
    .. " attack it gives shows by its landing"
function A.cast_unlanded(char)
    local now = RPC.now_ms()
    for _, h in ipairs(A.held_audits) do
        if G.same(h.char, char) and h.began and h.gives_free and not h.landed_ms and not h.countered and not h.failed
            and not (h.free_ms and now - h.free_ms >= A.HELD_LANDS_MS) then
            return true
        end
    end
    return false
end

function A.cast_unresolved(char)
    local now = RPC.now_ms()
    for _, h in ipairs(A.held_audits) do
        if G.same(h.char, char) and held_open(h, now) then return true end
    end
    return false
end

function A.held_audit_tick()
    for i = #A.held_audits, 1, -1 do
        local h = A.held_audits[i]
        if h.landed_ms then
            if RPC.now_ms() - h.landed_ms >= A.CAST_SETTLE_MS then
                table.remove(A.held_audits, i)
                U.with_side(h.side, h.audit, h.countered and A.TURN_RESOURCES or nil)
            end
        elseif A.cast_paused(h.char) then
            h.free_ms = nil
        else
            local now = RPC.now_ms()
            h.free_ms = h.free_ms or now
            if h.countered and A.cost_taken(h.char, h.check) then
                h.landed_ms = now -- settles as a landing does, so a charge of the game's own comes first
            elseif now - h.free_ms >= A.HELD_LANDS_MS and not held_open(h, now) then
                table.remove(A.held_audits, i)
            end
        end
    end
end

if not A.held_audit_subscribed then
    A.held_audit_subscribed = true
    Ext.Events.Tick:Subscribe(function()
        local ok, err = pcall(A.held_audit_tick)
        if not ok then Ext.Utils.PrintWarning("[BG3AI] held cast audit: " .. tostring(err)) end
    end)
end

-- CastedSpell of the job's cast: true = report it as cast. A cast whose state was never seen, or whose clear failed
-- and still resolved, went through without its roll: done, marked unrolled.
function A.roll_checked(job)
    local r = job.roll
    if r and r.state == "pending" then
        roll_failed(job, "the mod saw no cast state for it", true)
    elseif r and r.target_stop then
        if not r.went then target_went(r, job.char) end
    elseif r and r.state == "failed" and not r.unrolled then
        r.unrolled = true
        referee("cast_unrolled", { uuid = job.char, spell = r.spell, why = r.why })
    end
    return true
end

-- Startup self-check (REVIEW-5): without the hook no cast of the harness rolls; every CastedSpell would report
-- "unrolled". Say so loudly at load.
if A.roll_hook == nil then
    A.roll_hook = pcall(Ext.Entity.OnCreate, "SpellCastState", function(e)
        local ok, err = pcall(A.roll_cast_state, e)
        if not ok then Ext.Utils.PrintWarning("[BG3AI] cast roll: " .. tostring(err)) end
    end)
    if not A.roll_hook then
        local say = Ext.Utils.PrintError or Ext.Utils.PrintWarning
        say("[BG3AI] SELF-CHECK FAILED: the SpellCastState OnCreate hook did not register: every cast the harness"
            .. " orders goes WITHOUT its attack roll or saving throw (forced hits). Do not run a bench or arena match.")
    end
end
