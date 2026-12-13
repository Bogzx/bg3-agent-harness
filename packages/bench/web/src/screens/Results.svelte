<script lang="ts">
  // Finished runs on this machine (result.json + manifest.json): verdict or score, time, cost, validity, the
  // attempt number within the run's cell, and the size of its kept saves. Validate packs and checks a run locally and
  // shows the verdict and the exact files before Upload sends them; Render video makes the evidence video, which the
  // user uploads to YouTube and links here (Add video puts the link into bundle.json); only then is Upload offered.
  // For the upload the box shows the title and description, opens YouTube's upload page and the video's folder and
  // copies the title; Check link asks YouTube about the linked video as `bg3bench submit` does (the server's
  // /submit/check), and Upload runs that check again before it sends: a failed check stops it unless Send anyway.
  import { onMount } from "svelte";
  import TableWrap from "../lib/TableWrap.svelte";
  import { api } from "../lib/api";
  import { usd } from "../lib/format";
  import {
    attempts, bytes, minutes, relaunches, renderNote, ticketLine, uploadProblem, validateProblem, verdict,
    videoProblem, wantsVideo,
  } from "../lib/run";
  import type { Prepared, RenderState, RunRow, Submission, VideoCheck, VideoTodo } from "../lib/types";

  let rows = $state<RunRow[] | null>(null);
  let error = $state<string | null>(null);
  const n = $derived(attempts(rows ?? []));
  let subs = $state<Record<string, { prepared: Prepared | null; submission: Submission | null }>>({});
  let siteToken = $state(false);
  let render = $state<RenderState | null>(null);
  let open = $state<string | null>(null); // the run dir whose Submit box is open
  let youtubeUrl = $state("");
  let busy = $state(false);
  let actionError = $state<string | null>(null);
  let todo = $state<VideoTodo[]>([]); // the rendered runs waiting for their link: title and description
  let uploadPage = $state<string | null>(null);
  let copied = $state<string | null>(null);
  let folderNote = $state<string | null>(null);
  let check = $state<{ sha: string; result: VideoCheck } | null>(null); // the last Check link, for that bundle
  let sendAnyway = $state(false);
  let said = $state<string[]>([]); // what the check said at the last upload

  const prepared = $derived(open ? (subs[open]?.prepared ?? null) : null);
  const submission = $derived(open ? (subs[open]?.submission ?? null) : null);
  const shownCheck = $derived(check && check.sha === prepared?.bundle_sha256 ? check.result : null);
  const uploadWhy = $derived(
    uploadProblem(prepared, siteToken) ??
      (shownCheck?.refused && !sendAnyway ? "the video link fails the check: fix it, or tick Send anyway" : null),
  );
  const openTodo = $derived(todo.find((t) => t.run === open) ?? null);
  const videoWhy = $derived(videoProblem(prepared, youtubeUrl));
  const openRunId = $derived(rows?.find((r) => r.dir === open)?.run_id ?? open);

  function loadSubs() {
    Promise.all([api.submissions(), api.settings(), api.renderState(), api.videos()])
      .then(([s, st, r, v]) => {
        subs = s.submissions;
        siteToken = st.site_token !== null;
        render = r.render;
        todo = v.videos;
        uploadPage = v.upload_page;
      })
      .catch((e: Error) => (actionError = e.message));
  }

  onMount(() => {
    api.results().then((r) => (rows = r.runs)).catch((e: Error) => (error = e.message));
    loadSubs();
    const t = setInterval(loadSubs, 5000); // a finished render changes the bundle (its hash and files)
    return () => clearInterval(t);
  });

  async function act(fn: () => Promise<unknown>) {
    busy = true;
    actionError = null;
    try {
      await fn();
    } catch (e) {
      actionError = (e as Error).message;
    } finally {
      busy = false;
      loadSubs();
    }
  }

  const validate = (dir: string) => act(async () => {
    open = dir;
    [said, copied, folderNote] = [[], null, null];
    const p = await api.prepare(dir);
    subs = { ...subs, [dir]: { prepared: p, submission: null } };
  });
  const addVideo = () => act(async () => {
    const p = await api.addVideo(open!, prepared!.bundle_sha256, youtubeUrl);
    subs = { ...subs, [open!]: { prepared: p, submission: null } };
    youtubeUrl = "";
    sendAnyway = false;
    check = { sha: p.bundle_sha256, result: await api.checkVideo(open!, p.bundle_sha256) };
  });
  const checkLink = () => act(async () => {
    const sha = prepared!.bundle_sha256;
    check = { sha, result: await api.checkVideo(open!, sha) };
  });
  const openFolder = () => act(async () => {
    folderNote = null;
    folderNote = `opened ${(await api.openFolder(open!)).folder}`;
  });
  async function copyTitle(title: string) {
    try {
      await navigator.clipboard.writeText(title);
      copied = "copied: paste it as the video's title";
    } catch (e) {
      copied = `couldn't copy (${(e as Error).message}): select the title and copy it`;
    }
  }
  const upload = () => act(async () => (said = (await api.upload(open!, prepared!.bundle_sha256, sendAnyway)).video_check ?? []));
  const refresh = () => act(() => api.submissionStatus(open!));
  const doRender = (dir: string) => act(async () => (render = (await api.render(dir)).render));
</script>

<section class="panel">
  <h2>Results</h2>
  {#if error}
    <div class="error">{error}</div>
  {:else if !rows}
    <div class="empty">Loading…</div>
  {:else if !rows.length}
    <div class="empty">No finished run yet.</div>
  {:else}
    <TableWrap label="Finished runs">
      <table>
        <thead><tr><th>run</th><th>scenario</th><th>model</th><th>verdict</th><th class="num">wall</th>
          <th class="num">cost</th><th class="num">luck z</th><th class="num">attempt</th><th class="num">saves</th><th></th></tr></thead>
        <tbody>
          {#each rows as r (r.dir)}
            {@const a = n.get(r.dir)}
            {@const why = validateProblem(r)}
            {@const ticket = ticketLine(r.ticket)}
            <tr>
              <td><code>{r.run_id ?? r.dir}</code>{#if r.pilot.length}<div class="faint">pilot</div>{/if}
                {#if ticket}<div class="faint">{ticket}</div>{/if}</td>
              <td>{r.scenario ?? "–"}</td>
              <td>{r.model ?? "–"}<div class="faint">{r.client ?? ""} · {r.condition ?? ""}</div></td>
              <td><span class="st {r.valid === false ? 'FAIL' : r.passed === true ? 'PASS' : 'none'}">{verdict(r)}</span>
                {#if r.t_pass_s !== null}<div class="faint">at {minutes(r.t_pass_s)}</div>{/if}
                {#if relaunches(r)}<div class="faint" title={r.recovered_launches.map((l) => l.error ?? "?").join("\n")}>{relaunches(r)}</div>{/if}</td>
              <td class="num">{minutes(r.wall_s)}</td>
              <td class="num">{usd(r.cost_usd)}</td>
              <td class="num">{r.luck_z === null ? "–" : r.luck_z.toFixed(2)}</td>
              <td class="num">{a ? `${a[0]} of ${a[1]}` : "–"}</td>
              <td class="num">{r.saves_bytes ? bytes(r.saves_bytes) : "–"}</td>
              <td>
                {#if subs[r.dir]?.submission}
                  <button class="plain" onclick={() => (open = r.dir)}>{subs[r.dir]?.submission?.status}</button>
                {:else if why}
                  <button class="plain" disabled title={why}>Validate</button><div class="faint">{why}</div>
                {:else}
                  <button class="plain" disabled={busy} onclick={() => validate(r.dir)}>Validate</button>
                {/if}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </TableWrap>
  {/if}
  {#if actionError && !open}<div class="note bad">{actionError}</div>{/if}
</section>

{#if open}
  <section class="panel" aria-label="Submit">
    <h2>Submit {open} <button class="plain right" onclick={() => (open = null)}>Close</button></h2>
    <div class="body">
      {#if actionError}<div class="note bad">{actionError}</div>{/if}
      {#if submission}
        <p>Submission <code>{submission.id}</code>: <b>{submission.status}</b>
          {#if submission.flags?.length}<span class="faint">({submission.flags.join(", ")})</span>{/if}
          {#if submission.run_url}· <a href={submission.run_url} target="_blank" rel="noreferrer">run page</a>{/if}</p>
        {#each (submission.checks ?? []).filter((c) => c.ok === false) as c (c.code)}
          <div class="faint">{c.code}: {c.detail ?? ""}</div>
        {/each}
        {#each said as line (line)}<div class="faint">{line}</div>{/each}
        <button class="plain" disabled={busy} onclick={refresh}>Refresh status</button>
      {:else if prepared}
        <p>Bundle <code>{prepared.bundle_sha256.slice(0, 12)}</code> · attempt {prepared.attempt.n} of its cell
          {#if prepared.attempt.unsubmitted_valid}· {prepared.attempt.unsubmitted_valid} earlier valid run(s) of the
            cell not submitted (submit every valid run of a cell, or none){/if}</p>
        <p><span class="st {prepared.verdict.accepted ? 'PASS' : 'FAIL'}">{prepared.verdict.accepted ? "accepted" :
          "rejected"}</span> by the local validator{prepared.final ? "" : " (the record only: render the video for the final check)"}</p>
        {#each prepared.verdict.checks.filter((c) => c.ok === false) as c (c.code)}
          <div class="faint">{c.code} ({c.severity ?? "?"}): {c.detail ?? ""}</div>
        {/each}
        <TableWrap label="Bundle files">
          <table aria-label="Files to upload">
            <thead><tr><th>file</th><th class="num">size</th></tr></thead>
            <tbody>
              {#each prepared.files as f (f.name)}<tr><td><code>{f.name}</code></td><td class="num">{bytes(f.bytes)}</td></tr>{/each}
            </tbody>
          </table>
        </TableWrap>
        <div class="row">
          <button class="plain" disabled={busy || (render?.running ?? false)} onclick={() => doRender(open!)}>Render video</button>
          <span class="faint">expect 1-2 GB per hour of run; upload it to YouTube yourself (public or unlisted)</span>
        </div>
        {#if render && render.run === open}
          <div class="faint">{render.running ? "rendering…" : render.video ?
            `video ${render.video} (${bytes(render.video_bytes ?? 0)}); ${renderNote(prepared?.render, render.out)}` :
            `render ended (exit ${render.returncode ?? "?"}); see ${render.log}`}</div>
        {/if}
        {#if wantsVideo(prepared)}
          <p class="note">Next: upload <code>{prepared.render?.dir}/evidence.mp4</code> to YouTube (public or unlisted,
            with <code>{openRunId}</code> in its title), then paste the video's link or id here.</p>
          {#if openTodo}
            <p>Title <code>{openTodo.title}</code>
              <button class="plain" onclick={() => copyTitle(openTodo.title)}>Copy title</button>
              {#if copied}<span class="faint">{copied}</span>{/if}</p>
            <p class="faint">Description: {openTodo.description}</p>
          {/if}
          <div class="row">
            {#if uploadPage}<a class="plain" href={uploadPage} target="_blank" rel="noreferrer">Open YouTube upload page</a>{/if}
            <button class="plain" disabled={busy} onclick={openFolder}>Open video folder</button>
            {#if folderNote}<span class="faint">{folderNote}</span>{/if}
          </div>
          <div class="row">
            <label>YouTube URL <input type="url" bind:value={youtubeUrl} placeholder="https://youtu.be/… or the video id" size="40" /></label>
            <button class="plain" disabled={busy || videoWhy !== null} onclick={addVideo}>Add video</button>
          </div>
        {:else if prepared.video}
          <p>Video <a href={`https://www.youtube.com/watch?v=${prepared.video.youtube_id}`} target="_blank"
            rel="noreferrer"><code>{prepared.video.youtube_id}</code></a> is in bundle.json.
            <button class="plain" disabled={busy} onclick={checkLink}>Check link</button></p>
          {#if shownCheck}
            <div aria-label="Video check">
              {#each shownCheck.lines as line (line)}
                <p><span class="st {shownCheck.ok === true ? 'ok' : shownCheck.ok === false ? 'bad' : 'none'}">
                  {shownCheck.ok === true ? "ok" : shownCheck.ok === false ? "fails" : "not checked"}</span> {line}</p>
              {/each}
              {#if shownCheck.refused}
                <p class="note bad">{shownCheck.refused[0]}. Next: {shownCheck.refused[1]}.</p>
                <label class="row"><input type="checkbox" bind:checked={sendAnyway} /> Send anyway</label>
              {/if}
            </div>
          {/if}
        {/if}
        <div class="row">
          <button class="primary" disabled={busy || uploadWhy !== null} onclick={upload}>Upload</button>
          {#if uploadWhy}<span class="faint">{uploadWhy}</span>{/if}
          <button class="plain" disabled={busy} onclick={() => validate(open!)}>Validate again</button>
        </div>
      {:else}
        <div class="empty">{busy ? "Packing and validating…" : "Not validated yet."}</div>
      {/if}
    </div>
  </section>
{/if}
