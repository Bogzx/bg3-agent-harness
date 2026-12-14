import { describe, expect, it } from "vitest";
import {
  attempts, autoSummary, bytes, choicesLine, formProblems, matrixState, minutes, renderNote, saveChip, startProblem,
  pairLinks, relaunches, ticketLine, ticketNote, uploadProblem, validateProblem, verdict, videoProblem, wantsVideo,
  youtubeId, youtubeNote,
} from "./run";
import type { Plan, VideoTodo, PlanForm, Prepared, ProfileRow, RunChoices, RunRow, ScenarioRow } from "./types";

const form: PlanForm = {
  profiles: ["deepseek-flash"], scenarios: ["act1_get_item"], condition: "rules", repeats: 1, max_cost_usd: 2,
  allow_unverified: false,
};
const prof: ProfileRow = {
  name: "deepseek-flash", client: "pi", paid: true, api_key_env: "DEEPSEEK_API_KEY", key_set: true, offered: true,
  why: null,
};

function run(over: Partial<RunRow>): RunRow {
  return {
    run_id: "r", dir: "d", series: null, scenario: "s", model: "m", condition: "rules", client: "pi",
    created: null, passed: null, score: null, outcome: null, t_pass_s: null, wall_s: null, cost_usd: null,
    valid: true, invalid_reason: null, pilot: [], recovered_launches: [], luck_z: null, saves_bytes: 0, ticket: null,
    ...over,
  };
}

describe("ticketNote", () => {
  const t = { required: true, token: true, site: true, will: true };
  it("says nothing for a suite without tickets", () => {
    expect(ticketNote({ required: false, token: true, site: true, will: false })).toBeNull();
  });
  it("says what is sent when runs take a ticket, unsubmitted ones too", () => {
    const note = ticketNote(t) ?? "";
    expect(note).toMatch(/also for runs you never submit/);
    expect(note).toMatch(/no game text, score or cost/);
  });
  it("says a run without a token or a site still plays and goes to review", () => {
    expect(ticketNote({ ...t, token: false, will: false })).toMatch(/^Without a site token.*can still be submitted.*reviews/);
    expect(ticketNote({ ...t, site: false, will: false })).toMatch(/^Without a site URL.*can still be submitted.*reviews/);
  });
  it("says Start refuses a token saved for another site (review-201 F1)", () => {
    const other = "the token in cfg/site-token is for https://b.example, not https://a.example; next: run it";
    expect(ticketNote({ ...t, will: false, other_site: other })).toBe(`Start refuses: ${other}.`);
  });
  it("says a site that can't be reached doesn't stop the run", () => {
    expect(ticketNote(t)).toMatch(/plays without a ticket\.$/);
  });
});

describe("ticketLine", () => {
  const t = {
    id: "i", issued_at: 1, expires_at: 2, beats_sent: 45, beats_landed: 44, beats_stopped: null,
    end: { outcome: "valid", reason: null, delivered: true },
  };
  it("shows the beats and whether the end landed", () => {
    expect(ticketLine(null)).toBeNull();
    expect(ticketLine(t)).toBe("ticket: 44 of 45 beats, end delivered");
    expect(ticketLine({ ...t, end: { ...t.end, delivered: false } })).toMatch(/end not delivered: Validate and Upload/);
    expect(ticketLine({ ...t, end: null })).toBe("ticket: 44 of 45 beats, no end sent");
  });
  it("says a ticket the site closed can't be submitted", () => {
    expect(ticketLine({ ...t, beats_stopped: 410 })).toMatch(/HTTP 410.*can't be submitted/);
  });
});

describe("youtubeNote", () => {
  it("warns about long scenarios unless the account is verified", () => {
    expect(youtubeNote({ verified: null, long_scenarios: ["a"], warn: true })).toMatch(/^a: .*15 minutes.*Settings/);
    expect(youtubeNote({ verified: false, long_scenarios: ["a", "b"], warn: true })).toMatch(/^a, b: /);
    expect(youtubeNote({ verified: true, long_scenarios: ["a"], warn: false })).toBeNull();
    expect(youtubeNote({ verified: null, long_scenarios: [], warn: false })).toBeNull();
  });
});

describe("formProblems", () => {
  it("accepts a complete form", () => {
    expect(formProblems(form, [prof])).toEqual([]);
  });
  it("names what's missing", () => {
    expect(formProblems({ ...form, profiles: [], scenarios: [] }, [prof])).toEqual([
      "pick a model profile", "pick at least one scenario",
    ]);
    expect(formProblems({ ...form, max_cost_usd: null }, [prof])).toEqual(["a paid model needs a max cost per run"]);
    expect(formProblems({ ...form, repeats: 0 }, [prof])).toEqual(["repeats: 1 to 20"]);
    expect(formProblems(form, [{ ...prof, key_set: false }])).toEqual(["DEEPSEEK_API_KEY is not set (Settings)"]);
  });
});

describe("verdict", () => {
  it("says pass, fail, score or why invalid", () => {
    expect(verdict(run({ passed: true }))).toBe("pass");
    expect(verdict(run({ passed: false }))).toBe("fail");
    expect(verdict(run({ score: 12 }))).toBe("score +12");
    expect(verdict(run({ score: -3 }))).toBe("score -3");
    expect(verdict(run({ valid: false, invalid_reason: "operator" }))).toBe("invalid: operator");
    expect(verdict(run({ outcome: "timeout" }))).toBe("timeout");
  });
});

describe("attempts", () => {
  it("numbers the runs of a cell oldest first", () => {
    const rs = [
      run({ dir: "b", created: 1792953630.85 }), // epoch seconds, as the server sends them
      run({ dir: "a", created: 999 }), // older: as text "999" would sort after "1792..."
      run({ dir: "c", created: 999, model: "other" }),
    ];
    const n = attempts(rs);
    expect(n.get("a")).toEqual([1, 2]);
    expect(n.get("b")).toEqual([2, 2]);
    expect(n.get("c")).toEqual([1, 1]);
  });
});

describe("formatters", () => {
  it("formats sizes and minutes", () => {
    expect(bytes(500)).toBe("500 B");
    expect(bytes(15 * 1024 * 1024)).toBe("15 MB");
    expect(bytes(1.5 * 1024 ** 3)).toBe("1.5 GB");
    expect(minutes(2700)).toBe("45 min");
    expect(minutes(null)).toBe("–");
  });
});

const okPlan: Plan = {
  jobs: [{ id: "j", model: "m", client: "pi", profile: "p", scenario: "s", condition: "rules", repeat: 1, max_cost: 1 }],
  reserve_usd: 1, budget: { file: "b", cap: 5, spent: 0, error: null }, fits_budget: true, needs_max_cost: [],
  skipped: {}, gaps: { p: [] }, youtube: { verified: true, long_scenarios: [], warn: false },
  ticket: { required: false, token: false, site: true, will: false },
};

describe("startProblem", () => {
  it("allows a plan that fits and refuses the rest", () => {
    expect(startProblem(okPlan, false)).toBeNull();
    expect(startProblem(okPlan, true)).toMatch(/running/);
    expect(startProblem(null, false)).toBe("plan first");
    expect(startProblem({ ...okPlan, jobs: [] }, false)).toBe("no job to run");
    expect(startProblem({ ...okPlan, needs_max_cost: ["s"] }, false)).toMatch(/max cost for s/);
    expect(startProblem({ ...okPlan, budget: { ...okPlan.budget, error: "gone" } }, false)).toMatch(/budget file/);
    expect(startProblem({ ...okPlan, fits_budget: false }, false)).toMatch(/doesn't fit/);
    expect(startProblem({ ...okPlan, gaps: { p: ["memory"] } }, false)).toMatch(/pilot/);
  });
});

describe("youtubeId and uploadProblem", () => {
  const id = "dQw4w9WgXcQ";
  it("reads the id itself and the three URL shapes only", () => {
    for (const u of [id, ` ${id} `, `https://www.youtube.com/watch?v=${id}`, `https://youtu.be/${id}`, `https://m.youtube.com/shorts/${id}`]) {
      expect(youtubeId(u)).toBe(id);
    }
    for (const u of ["", `${id}x`, `https://evil.example/watch?v=${id}`, `ftp://youtu.be/${id}`, "https://youtu.be/short"]) {
      expect(youtubeId(u)).toBeNull();
    }
  });
  const p: Prepared = {
    run: "r", bundle_sha256: "ab", bundle_dir: "d", files: [], attempt: { n: 1, unsubmitted_valid: 0 },
    verdict: { accepted: true, checks: [] }, final: true, render: { dir: "d/render-1", added: 1 },
    video: { youtube_id: id },
  };
  it("asks for the video's link once the render is in the bundle, and only then", () => {
    const rendered = { ...p, video: undefined };
    expect(wantsVideo(rendered)).toBe(true);
    expect(videoProblem(rendered, `https://youtu.be/${id}`)).toBeNull();
    expect(videoProblem(rendered, "https://vimeo.com/1")).toMatch(/YouTube URL/);
    expect(wantsVideo(p)).toBe(false); // added already
    expect(wantsVideo({ ...rendered, final: false })).toBe(false);
    expect(wantsVideo({ ...rendered, render: { dir: "d/render-1", error: "refused" } })).toBe(false);
    expect(wantsVideo(null)).toBe(false);
    expect(videoProblem({ ...rendered, final: false }, `https://youtu.be/${id}`)).toMatch(/render the evidence video/);
  });
  it("needs a rendered, accepted bundle with its video in bundle.json and the site token", () => {
    expect(uploadProblem(p, true)).toBeNull();
    expect(uploadProblem({ ...p, final: false }, true)).toMatch(/render the evidence video/);
    expect(uploadProblem({ ...p, video: undefined }, true)).toMatch(/YouTube link/);
    expect(uploadProblem(null, true)).toBe("validate first");
    expect(uploadProblem({ ...p, verdict: { accepted: false, checks: [] } }, true)).toMatch(/rejects/);
    expect(uploadProblem(p, false)).toMatch(/site token/);
  });
});

describe("validateProblem", () => {
  it("refuses a pilot run with its reasons", () => {
    expect(validateProblem(run({ pilot: [] }))).toBeNull();
    expect(validateProblem(run({ pilot: ["claude reads play/CLAUDE.md"] }))).toBe(
      "a pilot run can't be submitted: claude reads play/CLAUDE.md",
    );
  });
});

describe("choicesLine and autoSummary", () => {
  const c: RunChoices = { name: "m", record: true, submit_when_done: true, auto: {} };
  it("names the choices", () => {
    expect(choicesLine(c)).toBe("Record on · Submit when done on");
    expect(choicesLine({ ...c, record: false, submit_when_done: false })).toBe("Record off · Submit when done off");
    expect(choicesLine(null)).toBeNull();
  });
  it("counts what Submit when done did", () => {
    expect(autoSummary(c)).toBeNull();
    expect(autoSummary(undefined)).toBeNull();
    const auto = {
      d1: { t: 1, bundle_sha256: "ab", accepted: true },
      d2: { t: 2, bundle_sha256: "cd", accepted: false },
      d3: { t: 3, error: "pack refused it" },
    };
    expect(autoSummary({ ...c, auto })).toBe("2 validated (1 accepted), 1 failed: pack refused it");
    expect(autoSummary({ ...c, auto: { d1: auto.d1 } })).toBe("1 validated (1 accepted)");
  });
});

describe("renderNote", () => {
  it("says whether the render is in the bundle", () => {
    expect(renderNote(undefined, "/r/render-1")).toMatch(/^adding/);
    expect(renderNote({ dir: "/r/render-1", added: 1 }, "/r/render-2")).toMatch(/^adding/);
    expect(renderNote({ dir: "/r/render-1", added: 1 }, "/r/render-1")).toMatch(/are in the bundle/);
    expect(renderNote({ dir: "/r/render-1", error: "too big" }, "/r/render-1")).toMatch(/weren't added.*too big/);
  });
});

describe("saveChip", () => {
  const row: ScenarioRow = {
    name: "s", title: null, task: null, family: null, holdout: false, save: "Tav__SCN-s", save_sha1: null, seed: 1,
    difficulty: null, goal: null, cap_s: 600, max_cost: null, conditions: [], not_ready: null,
    save_status: { status: "installed", detail: "folder present" },
  };
  it("shows the save's status", () => {
    expect(saveChip(row)).toEqual({ label: "installed", cls: "PASS", title: "folder present" });
    expect(saveChip({ ...row, save_status: { status: "missing", detail: "d" } }).cls).toBe("FAIL");
  });
  it("says not ready, never installed, for a scenario that isn't ready", () => {
    expect(saveChip({ ...row, not_ready: "still being checked" })).toEqual({
      label: "not ready", cls: "WARN", title: "still being checked",
    });
  });
});

describe("matrixState", () => {
  it("adds the stop reason only when it says more", () => {
    expect(matrixState({ matrix: "m", state: "finished", stop_reason: "finished" })).toBe("finished");
    expect(matrixState({ matrix: "m", state: "stopped", stop_reason: "budget" })).toBe("stopped (budget)");
    expect(matrixState({ matrix: "m" })).toBe("?");
  });
});

describe("pairLinks", () => {
  const todo = (n: string): VideoTodo => ({
    run: `d${n}`, run_id: `r${n}`, bundle_sha256: `h${n}`, path: "/x", bytes: 1, title: "t", description: "d",
  });
  const A = "dQw4w9WgXcQ";
  const B = "https://youtu.be/abcdefghijk";
  it("gives bare links to the runs in list order", () => {
    const { items, unmatched } = pairLinks([todo("1"), todo("2")], `${A}\n\n${B}\n`);
    expect(items).toEqual([
      { run: "d1", bundle_sha256: "h1", youtube_url: A }, { run: "d2", bundle_sha256: "h2", youtube_url: B },
    ]);
    expect(unmatched).toEqual([]);
  });
  it("lets a named line take its run and the bare ones fill the rest", () => {
    const { items } = pairLinks([todo("1"), todo("2")], `r1 ${B}\n${A}`);
    expect(items).toEqual([
      { run: "d1", bundle_sha256: "h1", youtube_url: B }, { run: "d2", bundle_sha256: "h2", youtube_url: A },
    ]);
    expect(pairLinks([todo("1"), todo("2")], `r2 ${A}`).items.map((i) => i.run)).toEqual(["d2"]);
  });
  it("reports lines it can't use", () => {
    const { items, unmatched } = pairLinks([todo("1")], `nope ${A}\nnot a link\n${A}\n${B}`);
    expect(items.map((i) => i.run)).toEqual(["d1"]);
    expect(unmatched).toEqual([`nope ${A}`, "not a link", B]);
  });
});

describe("relaunches", () => {
  it("discloses a valid run's relaunches before its start (result.json recovered_launches)", () => {
    const l = { t: 1, attempt: 1, save: "Tav-1__SCN-x", error: "LinuxCrashReporter" };
    expect(relaunches(run({}))).toBe("");
    expect(relaunches(run({ recovered_launches: [l] }))).toBe("1 relaunch before its start");
    expect(relaunches(run({ recovered_launches: [l, { ...l, attempt: 2 }] }))).toBe("2 relaunches before its start");
  });
});
