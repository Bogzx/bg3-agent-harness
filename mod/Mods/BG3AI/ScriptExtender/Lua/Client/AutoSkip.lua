-- AutoSkip (owner: worker "io"): skip movies, cinematics and voiced
-- dialogue lines, so the agent never waits on them. Optional (user
-- 2026-10-22), ON by default; a run's config turns it off with
-- ui.config{autoskip=false} (kept in memory only, not in bg3ai/config.json:
-- the next game process or mod reload starts on again).
--
-- How things look on the client (from Public/Game/GUI/StateMachine.xaml and
-- Mods/MainUI/GUI/Pages/Dialogue.xaml):
--   * Bink movies (intro, act transitions) push the UI state "Movie": only
--     AlwaysOnTopOverlay + ScreenFade are under ContentRoot, no HUD at all,
--     and the game state is Running (a loading screen is the widget "root"
--     with an ls.LoadingScreen DC). Skip: ESCAPE.
--   * Load-time movies (the New Game intro after "Venture Forth", LIVE BUG
--     2026-10-09: >2.5 min unskipped) play while the game state is
--     StartLoading/LoadLevel/...: GE.OnMovieShow pushes the same "Movie" state
--     (AlwaysOnTopOverlay, HideStatesBelow) over the Loading state, so the
--     loading screen "root" is still a child, hidden or under the overlay.
--     The engine game state "Movie" counts too. These get a shim ESCAPE every
--     LOAD_RETRY_MS for as long as they stay up (the intro needed two).
--   * Dialogues and cinematic (timeline) dialogues are the Dialogue page.
--     While a line plays without answers, the page binds UISkipDialog to
--     DC.SelectorSkipCommand(PlayerId); we run that command (parameter nil,
--     bg3le cannot box the id) and fall back to SPACE, the default
--     UISkipDialog key.
--
-- Safety rules (hard):
--   * Never act while answers, a continue prompt, a roll, a reaction prompt,
--     a popup or any other decision page is up.
--   * SPACE is only injected while the Dialogue page is visible, an
--     ActiveDialogue exists and no answers are shown. In our combat turn
--     (Space is End Turn on the HUD) only the engine SPACE in the same tick
--     as those checks (TURN_LINE_SPACE), never the shim SPACE.
--   * Each line or movie gets at most MAX_TRIES presses, RETRY_MS apart.
--   * A node without subtitle text (cinematic shots, a door opening, the
--     mind flayer's reveal: S002 sat ~20 s on these in TUT_Helm_MindflayerCall
--     because AutoSkip needed text) is only skipped while the game says the
--     line is playing (ActiveDialogue.ShowAnswers == false) with no answers or
--     continue prompt, after NOTEXT_GRACE_MS, every NOTEXT_RETRY_MS while it
--     lasts (up to NOTEXT_MAX_TRIES).
--
-- Every new dialogue line seen (skipped or not) is pushed as a client event
-- "dialogue_line" {speaker?, text, options?=n}, so the agent still reads all
-- of it; skipped movies push "movie_skipped".
--
-- Latency (se, the test machine): movies are probed every FAST_MS from the tick with
-- a cheap check (ContentRoot child names only, no DataContext reads), and at
-- once after a game-state change. A movie seen on two probes gets the engine
-- ESCAPE; if it is still up ENGINE_GRACE_MS later, a shim key is wanted.
-- The bridge's skipper (bridge/src/bg3ai/skipper.py) polls the cheap op
-- autoskip.status and sends that key through the input shim, so a movie is
-- gone within about half a second. Dialogue lines run every PERIOD_MS.

BG3AI = BG3AI or {}
local RPC = BG3AI.RPC
local UI = BG3AI.UI
local S = BG3AI.UIState
local A = BG3AI.UIActions
local K = BG3AI.AutoSkip or {}
BG3AI.AutoSkip = K

K.PERIOD_MS = 250       -- dialogue lines (was 500 after the S001 crash; bg3le now holds references)
K.FAST_MS = 100         -- movie probe
K.MOVIE_CONFIRM_MS = 100 -- a movie seen on two probes is real, not a transition
K.ENGINE_GRACE_MS = 200 -- after the engine ESCAPE, before asking the bridge for a shim key
K.RETRY_MS = 700        -- between shim keys, and between line skips
K.MAX_TRIES = 4
K.LINE_MAX_TRIES = 8    -- a text line: command, engine SPACE, then shim SPACE (see lineTick)
K.LINE_WANT_MS = 400    -- the skipper honours a line's shim-SPACE request only this fresh
K.LOAD_RETRY_MS = 2000  -- load-time movies: shim ESCAPE at most this often, while it lasts
K.LOAD_MAX_TRIES = 120  -- ~4 min of tries
K.STALE_MS = 500        -- no tick for this long (loading may stall it): autoskip.status probes itself
K.LINE_GRACE_MS = 250   -- let a new line render before skipping it
K.NOTEXT_GRACE_MS = 600 -- a text-less node: longer, so a line whose text is still rendering is not lost
K.NOTEXT_RETRY_MS = 1000
K.NOTEXT_MAX_TRIES = 60 -- text-less nodes chain under one key: keep skipping for about a minute
-- Our combat turn with a line playing (the Nautiloid helm cinematic): the skip command, and the engine SPACE on
-- every 2nd try (TURN_LINE_SPACE). Never the shim SPACE. Live revert: Mods.BG3AI.BG3AI.AutoSkip.TURN_LINE_SKIP = false
-- (back to: never skip in our turn), or only TURN_LINE_SPACE = false (command only).
K.TURN_LINE_SKIP = true
K.TURN_LINE_SPACE = true
K.stats = K.stats or { lines = 0, movies = 0, seen = 0 }
K.state = { next = 0, nextMovie = 0 }
-- What the bridge should press through the shim: {seq, key, reason, try, at}
-- while a movie stays up; nil otherwise. seq grows with every request.
K.want = nil
K.wantSeq = K.wantSeq or 0

local function try(f, ...)
    local ok, v = pcall(f, ...)
    if ok then return v end
    return nil
end

function K.enabled()
    return not (A and A.config and A.config.autoskip == false)
end

-- Pages that are decisions or menus: never skip anything while one is up.
local DECISION_PAGES = {
    ActiveRoll = true, ReactionDecisionPopup = true, Dialog_box = true, SaveGamePopup = true,
    ModalTutorial = true, TutorialPopup = true, CharacterLevelUp = true, Trade = true, Pickpocket = true,
    LongRest = true, MakeCamp = true, ContainerWidget = true, CharacterCreation = true,
    CharacterRespec = true, CharacterFullRespec = true, MainMenu = true, GameMenu = true,
    SaveGame = true, LoadGame = true, GameOptions = true, SplitItem = true, RewardPanel = true,
    LearnSpells = true, TadpolePowersTree = true, Book = true, DMSettings = true,
}

-- Widgets that may exist during a movie.
local MOVIE_OK = {
    AlwaysOnTopOverlay = true, ScreenFade = true, CrossplayOverlay = true, ModDownloadingWidget = true,
}

local function isOurCombatTurn(dc)
    -- Two named reads, not GetAllProperties of the whole player VM every tick.
    local p = UI.pick(UI.prop(dc, "CurrentPlayer"), { "IsCurrentTurn", "CanEndTurn" })
    return p.IsCurrentTurn == true or p.CanEndTurn == true
end

-- Game states during which the loading screen is up (a movie can play over it).
local LOAD_STATES = {
    StartLoading = true, StopLoading = true, LoadLevel = true, LoadModule = true, LoadSession = true,
    SwapLevel = true, PrepareRunning = true, Init = true, Idle = true,
}
K.LOAD_STATES = LOAD_STATES

-- What is on screen, from the names of ContentRoot's children and the game
-- state: "movie" (a Bink movie in a running game or the main menu: only
-- movie-safe widgets), "load" (a movie over a loading screen, or the engine
-- state Movie), or false. rootHidden() is only called when it decides.
function K.classify(names, gs, rootHidden)
    if gs == "Movie" then return "load" end
    if #names == 0 then return false end
    local overlay, root, other = false, false, false
    for _, n in ipairs(names) do
        if n == "AlwaysOnTopOverlay" then overlay = true end
        if n == "root" then root = true
        elseif not MOVIE_OK[n] then other = true end
    end
    if other then return false end
    if gs == "Running" or gs == "Menu" then
        return (not root) and "movie" or false
    end
    if LOAD_STATES[gs] then
        -- The Movie state's overlay, or the loading screen hidden by it.
        if overlay then return "load" end
        if root and rootHidden and rootHidden() then return "load" end
    end
    return false
end

-- The cheap probe: names of ContentRoot's children (plus the loading
-- screen's visibility while loading), no DataContext reads.
function K.probeMovie()
    local gs = tostring(try(Ext.Utils.GetGameState) or "")
    if gs == "Movie" then return "load" end
    local cr = UI.contentRoot()
    if not cr then return false end
    local names, rootEl = {}, nil
    for i = 1, UI.childCount(cr) do
        local w = UI.child(cr, i)
        if w then
            local n = UI.name(w) or "?"
            names[#names + 1] = n
            if n == "root" then rootEl = w end
        end
    end
    return K.classify(names, gs, function() return rootEl ~= nil and not UI.isVisible(rootEl) end)
end

local function press(key)
    local ok = pcall(Ext.Input.InjectKeyPress, key)
    return ok
end

local function want(key, reason, tries, now, line)
    K.wantSeq = K.wantSeq + 1
    K.want = { seq = K.wantSeq, key = key, reason = reason, try = tries, at = now, line = line }
    RPC.push("needs_skip_key", { key = key, reason = reason, try = tries, seq = K.wantSeq })
end

-- Movies: from the tick every FAST_MS. Returns true while one is showing.
function K.movieTick(now)
    local st = K.state
    local kind = K.probeMovie()
    if not kind then
        st.movie = nil
        if K.want and K.want.reason ~= "line" then K.want = nil end
        return false
    end
    local m = st.movie
    if not m or m.kind ~= kind then
        m = { since = now, tries = 0, last = 0, kind = kind }
        st.movie = m
        return true
    end
    local load = kind == "load"
    local maxTries = load and K.LOAD_MAX_TRIES or K.MAX_TRIES
    if now - m.since < K.MOVIE_CONFIRM_MS or m.tries >= maxTries then return true end
    if m.tries == 0 then
        -- 1st try: the engine's key injection (Bink may only react to real input).
        m.tries = 1
        m.last = now
        press("ESCAPE")
        K.stats.movies = K.stats.movies + 1
        RPC.push("movie_skipped", { kind = kind })
    elseif now - m.last >= (m.tries == 1 and K.ENGINE_GRACE_MS or (load and K.LOAD_RETRY_MS or K.RETRY_MS)) then
        -- Still up: the bridge sends ESCAPE through the SDL input shim (se
        -- verified it skips Bink movies); it re-checks autoskip.status first,
        -- since a stray ESCAPE in game opens the menu. A load-time movie may
        -- have several parts: keep asking every LOAD_RETRY_MS.
        m.tries = m.tries + 1
        m.last = now
        want("ESCAPE", load and "load_movie" or "movie", m.tries, now)
    end
    return true
end

function K.tick()
    local now = RPC.now_ms()
    local st = K.state
    K.lastTick = now
    if not K.enabled() then
        st.movie, K.want = nil, nil
        return
    end
    local fast = now >= st.nextMovie
    local slow = now >= st.next
    if not fast and not slow then return end
    -- Stay off the tree right after our own UI commands.
    if UI.quiet(3) then return end

    if fast then
        st.nextMovie = now + K.FAST_MS
        K.phase = "movie"
        if K.movieTick(now) then return end
    end
    if not slow then return end
    st.next = now + K.PERIOD_MS
    -- A line's shim-SPACE request lives one dialogue tick: re-made below only while that line still plays.
    if K.want and K.want.reason == "line" then K.want = nil end

    K.phase = "widgets"
    local widgets = UI.widgets()
    local wmap = {}
    for _, w in ipairs(widgets) do
        if UI.isVisible(w.el) then wmap[w.name] = wmap[w.name] or w end
        if w.name == "root" or w.dc == "ls.LoadingScreen" then return end -- loading
    end
    for name in pairs(wmap) do
        if DECISION_PAGES[name] then st.line = nil return end
    end

    -- Dialogue lines
    K.phase = "dialogue"
    local dw = wmap.Dialogue
    if not dw then st.line = nil return end
    local dc = try(function() return dw.el.DataContext end)
    if not dc or not S.activeDialogue(dc) then return end
    local d = S.dialogue({ Dialogue = dw })
    if not d or d.changing then st.line = nil return end
    local text = d.text
    if type(text) ~= "string" or not text:find("%S") then text = nil end
    -- No text: only a node the game reports as playing (ShowAnswers == false) and
    -- with nothing to choose. Anything else (opening, closing, answers coming) waits.
    if not text and not (d.listening and not d.options and not d.continue) then st.line = nil return end

    local key = text and ((d.speaker or "") .. "|" .. text) or "#notext"
    local line = st.line
    if not line or line.key ~= key then
        K.lineSeq = (K.lineSeq or 0) + 1
        line = { key = key, since = now, tries = 0, last = 0, notext = not text, id = K.lineSeq }
        st.line = line
        if text then
            K.stats.seen = K.stats.seen + 1
            line.ev = RPC.push("dialogue_line", { speaker = d.speaker, text = text, options = d.options and #d.options or nil })
        end
    end

    -- Choices are the agent's: answers or a continue prompt mean stop.
    if d.options or d.continue then return end
    -- A text line too only while the game says it plays (ShowAnswers == false: d.listening). Audit UI-7: with
    -- answer rows rendered but none texted yet, dialogueAnswers gives {} (no options), ShowAnswers is true and
    -- there is no continue: that skipped (command, SPACE, shim SPACE) into the answer list. Not also "no answer
    -- VMs": the next node's answers may exist while its lead-in line still plays.
    if not d.listening then return end
    -- Act only on a node seen unchanged on two consecutive ticks.
    local grace = line.notext and K.NOTEXT_GRACE_MS or K.LINE_GRACE_MS
    if now - line.since < math.max(grace, K.PERIOD_MS) then return end
    local maxTries = line.notext and K.NOTEXT_MAX_TRIES or K.LINE_MAX_TRIES
    local gap = line.notext and K.NOTEXT_RETRY_MS or K.RETRY_MS
    if line.tries >= maxTries then line.blocked = "tries" return end
    if now - line.last < gap then return end
    -- naut series (helm): the transponder cinematic plays during the party's shared combat turn, and this rule
    -- skipped nothing (~30-45 s a run). A player skips it with SPACE (the Dialogue page has the input; the HUD's
    -- End Turn is hidden): our turn now gets the page's skip command and the engine SPACE, sent in this tick
    -- right after the live checks above, never the shim SPACE (it lands a poll later, maybe on the HUD).
    local ourTurn = isOurCombatTurn(dc)
    if ourTurn and not K.TURN_LINE_SKIP then line.blocked = "our turn" return end
    line.blocked = nil

    line.tries = line.tries + 1
    line.last = now
    if ourTurn then
        line.turn = true
        local ok
        if line.tries % 2 == 1 or not K.TURN_LINE_SPACE then
            ok = UI.command(dc, "SelectorSkipCommand", nil, false)
        else
            ok = press("SPACE")
        end
        if ok and not line.counted then
            line.counted = true
            if line.notext then K.stats.cinematic = (K.stats.cinematic or 0) + 1
            else K.stats.lines = K.stats.lines + 1 end
        end
        return
    end
    -- Escalate while the same line stays up (S023: Mizora's and Halsin's cinematic lines played at voice
    -- pace: SelectorSkipCommand "succeeded" with no effect, so SPACE never came; ~4 min of waits): the
    -- page's skip command, then the engine's SPACE, then SPACE through the bridge's input shim (real input).
    local ok
    if line.tries == 1 or (line.notext and line.tries % 2 == 1) then
        ok = UI.command(dc, "SelectorSkipCommand", nil, false)
        if not ok then ok = press("SPACE") end
    elseif line.tries == 2 or line.notext then
        ok = press("SPACE")
    else
        want("SPACE", "line", line.tries, now, line.id)
        ok = true
    end
    if ok and not line.counted then
        line.counted = true
        if line.notext then K.stats.cinematic = (K.stats.cinematic or 0) + 1
        else K.stats.lines = K.stats.lines + 1 end
    end
end

-- Slow ticks (bg3le logs "Dispatching event Tick (AutoSkip.lua) took 907 ms" at loads, 6.6 s once): which
-- phase it was in, so the next one says whether it is ours. The load-time ones so far coincide with bg3le's
-- stats discovery after StatsLoaded (string table re-indexing), i.e. time charged to whichever Tick handler runs.
K.SLOW_MS = 50
function K.noteSlow(ms)
    if ms < K.SLOW_MS then return end
    local s = K.slow or { n = 0, max = 0 }
    K.slow = s
    s.n = s.n + 1
    if ms > s.max then
        s.max, s.phase, s.gs = math.floor(ms), K.phase, tostring(try(Ext.Utils.GetGameState) or "")
    end
    if s.n <= 20 then
        Ext.Utils.Print(string.format("[BG3AI] autoskip: slow tick %.0f ms in %s (gs %s)", ms,
            tostring(K.phase), tostring(try(Ext.Utils.GetGameState) or "")))
    end
end

function K.view()
    local cin = K.stats.cinematic or 0
    return { on = K.enabled(), skipped = K.stats.lines + K.stats.movies + cin, lines = K.stats.lines,
             movies = K.stats.movies, cinematic = cin > 0 and cin or nil }
end

-- A line's shim-SPACE request (want reason "line") is only good while that line still plays: the skipper's SPACE
-- lands up to a poll + LINE_WANT_MS later, when answers may be up or our combat turn may have begun (SPACE ends a
-- turn). Audit UI-7. Live re-check for the status poll: the same line (K.state.line, the tick's), the Dialogue
-- page's ShowAnswers still false, and not our turn. (ok, why).
function K.lineStillUp(w)
    local line = K.state.line
    if not line or line.id ~= w.line then return false, "another line" end
    if UI.quiet(3) then return false, "quiet" end
    local dw = UI.widget and UI.widget("Dialogue")
    if not dw or not UI.isVisible(dw) then return false, "no dialogue" end
    local dc = try(function() return dw.DataContext end)
    local ad = dc and S.activeDialogue(dc)
    if not ad then return false, "no dialogue" end
    if UI.pick(ad, { "ShowAnswers" }).ShowAnswers ~= false then return false, "answers" end
    if isOurCombatTurn(dc) then return false, "our turn" end
    return true
end

-- autoskip.status: the bridge's skipper polls this (cheap: no UI reads, except a few to confirm a line request).
-- -> {on, now, movie?={age, tries, kind}, want?={seq,key,reason,try,at}, stats}
-- {debug=true} adds {gs, widgets=[ContentRoot child names], probe} (for live checks).
RPC.register("autoskip.status", function(args)
    local now = RPC.now_ms()
    -- While loading, the client tick may not run: let the skipper's poll drive the movie probe.
    if K.enabled() and now - (K.lastTick or 0) > K.STALE_MS and now >= (K.state.nextMovie or 0) then
        K.state.nextMovie = now + K.FAST_MS
        local ok, err = pcall(K.movieTick, now)
        if not ok then K.errors = (K.errors or 0) + 1 end
        K.polled = (K.polled or 0) + 1
    end
    local m = K.state.movie
    local w, held = K.want, nil
    if w and w.reason == "line" then
        local ok, live, why = pcall(K.lineStillUp, w)
        if not ok or not live then w, held = nil, ok and why or "error" end
    end
    local res = {
        on = K.enabled(), now = now,
        movie = m and { age = now - m.since, tries = m.tries, kind = m.kind } or nil,
        want = w, held = held,
        line = K.state.line and { notext = K.state.line.notext or nil, tries = K.state.line.tries,
                                  age = now - K.state.line.since, id = K.state.line.id,
                                  turn = K.state.line.turn, blocked = K.state.line.blocked } or nil,
        stats = { lines = K.stats.lines, movies = K.stats.movies, seen = K.stats.seen, errors = K.errors or 0,
                  cinematic = K.stats.cinematic or 0, polled = K.polled },
        slow = K.slow,
    }
    if type(args) == "table" and args.debug then
        res.gs = tostring(try(Ext.Utils.GetGameState) or "")
        local names = {}
        local cr = UI.contentRoot()
        for i = 1, cr and UI.childCount(cr) or 0 do
            local w = UI.child(cr, i)
            if w then names[#names + 1] = UI.name(w) or "?" end
        end
        res.widgets = names
        res.probe = K.probeMovie() or false
    end
    return res
end)

if not K.subscribed then
    K.subscribed = true
    local function onTick()
        -- S086 hang: off the UI while it is busy (Client/UI.lua UI.busy); a tick that met it is no error
        if UI.busy and UI.busy() then return end
        K.phase = "enter"
        local t0 = Ext.Utils.MonotonicTime()
        local ok, err = pcall(K.tick)
        K.noteSlow(Ext.Utils.MonotonicTime() - t0)
        if not ok and not tostring(err):find("UI busy", 1, true) then
            K.errors = (K.errors or 0) + 1
            if K.errors <= 5 then Ext.Utils.PrintWarning("[BG3AI] autoskip: " .. tostring(err)) end
        end
    end
    -- It reads the UI tree: inside Ext.UI.Defer on bg3se (RPC.uiCall), in the game tick on bg3le as before.
    Ext.Events.Tick:Subscribe(function() RPC.uiCall("autoskip", onTick) end)
    -- Movies follow loads and level changes: probe on the next tick.
    pcall(function()
        Ext.Events.GameStateChanged:Subscribe(function() K.state.nextMovie = 0 end)
    end)
end

return K
