"""The benchmark's local panel (stdlib HTTP): a JSON API over the bench's own modules and the built web app.

    uv run --project packages/bench bg3bench-serve [--port 8790]

While it runs, a ticker thread packs and validates the valid runs of the matrices started with Submit when done
(auto.py) every TICK_S seconds (it never uploads), sends Stop's SIGTERM fallback (launch.STOP_GRACE_S) and adds a
finished render to its bundle (submit.add_render).

Binds 127.0.0.1 only (there is no --host). Every request must name the panel as `127.0.0.1:<port>` or
`localhost:<port>` in its Host (else 421); every non-GET request needs the write token in X-Panel-Token and a JSON
body (security.py). The token is new at each start, saved to <config>/panel-token (private: security.write_private) and put into the served
index.html; no response carries CORS headers. Request bodies are never logged.

GET (JSON, Cache-Control: no-store):
    /api/v1/about        versions, the suite, the not-affiliated line
    /api/v1/preflight    bg3bench.preflight's checks + the panel's (ffmpeg, display, disk)
    /api/v1/scenarios    the suite's scenarios with their start save's status
    /api/v1/profiles     client profiles; which ones the panel offers and why not
    /api/v1/queue        runtime/matrix/*/progress.json; one that says running with no live process is "unknown"
    /api/v1/results      finished runs (runtime/sessions/*/{manifest,result}.json)
    /api/v1/settings     key names with masked values, the site token masked, preferences
    /api/v1/run          the matrix this panel started (launch.Runner state) with its Record/Submit choices, and
                         `found`: a matrix playing that this panel didn't start (launch.found), each or null
    /api/v1/doctor       bg3harness.doctor's report: can this machine run the harness, each failure with its fix
    /api/v1/submissions  per run dir: its prepared bundle and the site's last answer (submit.py)
    /api/v1/render       the last video render (video.Renderer state), or null
    /api/v1/videos       the rendered runs without a YouTube link yet: evidence.mp4, size, the title and description
                         to upload it with (submit.videos_todo), and YouTube's upload page (bg3bench.guided)
POST (JSON body, token):
    /api/v1/plan                 a New run form -> the jobs Start would queue (nothing is written or launched)
    /api/v1/run/start            the same form + "record", "submit_when_done": write its matrix file, start it
    /api/v1/run/stop             end the run playing now, start no new one (this panel's matrix or the found one)
    /api/v1/submit/prepare       {"run"}: pack and validate a finished run (not a matrix attempt its queue didn't
                                 accept: accepted.refusal); the verdict and the exact files
    /api/v1/submit/video         {"run", "bundle_sha256", "youtube_url"}: after Render, the user's YouTube upload of
                                 evidence.mp4 into bundle.json's video (submit.add_video); validated again
    /api/v1/submit/videos        {"items": [{"run", "bundle_sha256", "youtube_url"}]}: /submit/video for each, one result per item
    /api/v1/submit/check         {"run", "bundle_sha256"}: ask YouTube about the bundle's video as bg3bench submit
                                 does (submit.check: the site's rule E01); nothing goes to the site
    /api/v1/submit/folder        {"run"}: open the folder holding the run's rendered evidence.mp4 (bg3bench.guided)
    /api/v1/submit/upload        {"run", "bundle_sha256", "send_anyway"?}: send that bundle (with its video) with the
                                 site token; the video check runs first and a failed one stops it unless send_anyway
    /api/v1/submit/status        {"run"}: the submission's status from the site
    /api/v1/render               {"run"}: render the run's evidence video from its prepared bundle and recording
    /api/v1/settings/key         {"name", "value"}: write a profile's API key to the repo's .env; returns it masked
    /api/v1/settings/site-token  {"value"}: the site token, to <config>/site-token
    /api/v1/settings/prefs       {"youtube_verified"?, "record_cap_gb"?}
"""

from __future__ import annotations

import argparse
import contextlib
import json
import mimetypes
import os
import shutil
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote, urlparse

from bg3harness import bg3le_buildinfo, steam_paths
from bg3harness.client_setup import read_dotenv

from bg3bench import __version__, accepted, guided, preflight, suite, tickets, youtube_check
from bg3bench.adapters.legacy_cli import REPO
from bg3bench.serve import auto, launch, panel, security, submit, video
from bg3bench.serve.settings import Settings, SettingsError
from bg3bench.submission import pack

API_VERSION = 1
HOST = "127.0.0.1"
DEFAULT_PORT = 8790
MAX_BODY = 16 * 1024
TICK_S = 10.0
DEFAULT_WEB = Path(__file__).resolve().parents[3] / "web" / "dist"
SCENARIOS = Path(__file__).resolve().parents[3] / "scenarios"
TOKEN_SLOT = "__BG3BENCH_PANEL_TOKEN__"  # index.html's <meta name="bg3bench-panel-token" content="...">
NOT_AFFILIATED = (
    "BG3 bench is unofficial Fan Content permitted under the Fan Content Policy. Not approved/endorsed by Wizards. "
    "Portions of the materials used are property of Wizards of the Coast. ©Wizards of the Coast LLC. Baldur's Gate 3 "
    "is made by Larian Studios. Not affiliated with Larian Studios."
)


class App:
    def __init__(
        self,
        *,
        token: str,
        repo: Path,
        runtime: Path,
        settings: Settings,
        saves: panel.SavesSource,
        checks: Callable[[], Sequence[panel.Check]],
        scenarios_dir: Path = SCENARIOS,
        web_dir: Path | None = DEFAULT_WEB,
        site: str | None = None,
        saved_site: Callable[[], str | None] = lambda: None,
        runner: launch.Runner | None = None,
        bundler: submit.Bundler | None = None,
        site_client: Callable[[str], submit.Site] = submit.HttpSite,
        ticket_client: Callable[[str], tickets.Site] = lambda base: tickets.http_site(base, os.environ),
        release: Path | None = None,
        renderer: video.Renderer | None = None,
        now: Callable[[], float] = time.time,
        proc: launch.ProcReader = launch.read_proc,
        doctor: Callable[[], dict[str, Any]] = panel.harness_doctor,
        youtube: youtube_check.Get = lambda url, timeout: youtube_check.http_get(url, timeout),
        open_folder: Callable[[Path], None] = lambda folder: guided.open_folder(folder),
        environ: Mapping[str, str] = os.environ,
    ):
        self.token, self.repo, self.runtime, self.settings = token, repo, runtime, settings
        self.saves, self.checks, self.scenarios_dir, self.web_dir = saves, checks, scenarios_dir, web_dir
        self.site = site  # the submissions site's URL (--site or $BG3BENCH_SITE)
        self.saved_site = saved_site  # else the one `bg3bench login` saved, read when used, as the token is
        self.runner, self.now = runner, now  # runner None: this panel starts no run
        self.bundler, self.site_client, self.renderer = bundler, site_client, renderer
        self.ticket_client, self.release = ticket_client, release
        self.proc, self.doctor = proc, doctor
        self.youtube, self.open_folder, self.environ = youtube, open_folder, environ  # the guided submit's helpers
        self.prepare_lock = threading.Lock()  # the ticker and a Validate click never pack the same run at once
        self.port = 0  # set once bound (serve)

    @property
    def site(self) -> str | None:
        """The site's URL: the one named at startup, else the saved one as it is now. Read at each use, like the
        token (Settings.site_token), so a `bg3bench login` to another site while the panel runs never sends the new
        token to the old site (review-200 F1)."""
        return self.fixed_site or self.saved_site()

    @site.setter
    def site(self, value: str | None) -> None:
        self.fixed_site = value

    def profiles_dir(self) -> Path:
        return self.repo / "profiles"

    def key_names(self) -> list[str]:
        return [
            r["api_key_env"] for r in panel.profile_rows(self.profiles_dir(), lambda _: False) if r.get("api_key_env")
        ]

    def get(self, path: str) -> dict[str, Any] | None:
        if path == "/api/v1/about":
            return {
                "bench_version": __version__,
                "suite": suite.suite_version(),
                "not_affiliated": NOT_AFFILIATED,
                "site": self.site,
            }
        if path == "/api/v1/preflight":
            return panel.preflight_view(self.checks())
        if path == "/api/v1/scenarios":
            scs = panel.load_scenarios(self.scenarios_dir)
            return {"scenarios": [panel.scenario_row(n, sc, self.saves) for n, sc in scs.items()]}
        if path == "/api/v1/profiles":
            env = read_dotenv(self.settings.dotenv)

            def has(name: str) -> bool:
                return bool(os.environ.get(name) or env.get(name))

            return {"profiles": panel.profile_rows(self.profiles_dir(), has), "offered_clients": panel.OFFERED_CLIENTS}
        if path == "/api/v1/queue":
            return {"matrices": panel.queue(self.runtime / "matrix", self.live())}
        if path == "/api/v1/results":
            return {"runs": panel.results(self.runtime / "sessions")}
        if path == "/api/v1/settings":
            return self.settings.view()
        if path == "/api/v1/run":
            return self.run_view()
        if path == "/api/v1/doctor":
            try:
                return {"report": self.doctor(), "error": None}
            except panel.PanelError as e:
                return {"report": None, "error": str(e)}
        if path == "/api/v1/submissions":
            root = self.submissions()
            runs = sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
            return {"submissions": {r: submit.state(root, r) for r in runs}, "site": self.site}
        if path == "/api/v1/render":
            return {"render": self.renderer.state() if self.renderer else None}
        if path == "/api/v1/videos":
            return {"videos": submit.videos_todo(self.submissions()), "upload_page": guided.UPLOAD_PAGE}
        return None

    def submissions(self) -> Path:
        return self.runtime / submit.SUBMISSIONS

    def own_run(self) -> dict[str, Any] | None:
        st = self.runner.state() if self.runner else None
        return {**st, "choices": launch.read_choices(self.runtime, st["name"])} if st else None

    def found(self) -> dict[str, Any] | None:
        """A matrix playing now that this panel's runner isn't running."""
        own = self.runner.state() if self.runner else None
        return None if own and own["running"] else launch.found(self.runtime, self.proc)

    def live(self) -> set[str]:
        """The matrices a live process plays now: this panel's and the one found from runtime/runner.lock."""
        own, other = self.runner.state() if self.runner else None, launch.found(self.runtime, self.proc)
        return {m["name"] for m in (own, other) if m and m["running"]}

    def run_view(self) -> dict[str, Any]:
        return {"run": self.own_run(), "found": self.found(), "can_start": self.runner is not None}

    def stop(self) -> dict[str, Any]:
        own = self.runner.state() if self.runner else None
        if self.runner and own and own["running"]:
            self.runner.stop()
        elif other := launch.found(self.runtime, self.proc):
            if other["stopping"]:
                raise panel.PanelError("stopping already: the run playing now ends and is recorded")
            launch.request_stop(self.runtime, self.now())
        else:
            raise panel.PanelError("no matrix is running")
        return self.run_view()

    def tick(self) -> list[dict[str, Any]]:
        """One Submit-when-done pass (auto.tick)."""
        root = self.submissions()
        return auto.tick(
            self.runtime,
            panel.results(self.runtime / "sessions"),
            prepared=lambda run: bool(submit.state(root, run)["prepared"]),
            prepare=lambda run: self.prepare({"run": run}),
            now=self.now(),
        )

    def finish_render(self) -> dict[str, Any] | None:
        """The last render, once it ended well and isn't in its bundle yet: submit.add_render; the new prepared view."""
        st = self.renderer.state() if self.renderer else None
        if not st or st["running"] or st["returncode"] != 0:
            return None
        prepared: dict[str, Any] = submit.state(self.submissions(), st["run"])["prepared"] or {}
        render: dict[str, Any] = prepared.get("render") or {}
        if render.get("dir") == st["out"]:
            return None  # added (or refused) already
        with self.prepare_lock:
            return submit.add_render(
                self.submissions(),
                st["run"],
                self.need(self.bundler, "bundler"),
                bundle_dir=Path(st["source"]),
                render_dir=Path(st["out"]),
                literals=self.literals(),
                now=self.now(),
            )

    def housekeep(self) -> list[str]:
        """The ticker's other jobs: reaping finished children, Stop's SIGTERM fallback and putting a finished render into its bundle."""
        out: list[str] = []
        for proc in (self.runner, self.renderer):
            if proc:
                proc.state()  # polls the child, which reaps it as soon as it exits instead of at the next GET
        if self.runner and self.runner.escalate():
            out.append("stop: runtime/STOP didn't end the matrix in time, sent it SIGTERM")
        try:
            view = self.finish_render()
        except panel.PanelError as e:
            out.append(f"render: {e}")
        else:
            if view:
                r = view["render"]
                out.append(
                    f"render: {view['run']}: " + (r["error"] if "error" in r else f"bundle {view['bundle_sha256']}")
                )
        return out

    def finished_run(self, body: dict[str, Any]) -> tuple[Path, list[dict[str, Any]]]:
        run = body.get("run")
        rows = panel.results(self.runtime / "sessions")
        if not isinstance(run, str) or not any(r["dir"] == run for r in rows):
            raise panel.PanelError(f"no finished run {run!r}")
        return self.runtime / "sessions" / run, rows

    def literals(self) -> list[str]:
        """Values the pack scrubs verbatim and the validator must not find: the .env values and the site token."""
        return tickets.literals(self.settings.dotenv, self.settings.site_token())

    def login_env(self) -> dict[str, str]:
        """The environment tickets.saved_login judges this panel's token in: its config dir and its --site."""
        given = {tickets.SITE_ENV: self.fixed_site} if self.fixed_site else {}
        return {tickets.CONFIG_ENV: str(self.settings.config_dir), **given}

    def sent_login(self) -> tuple[str | None, str | None]:
        """The site Upload, Status and resend_end send to and the token they send, read together once, so a login
        between two reads never sends one site's token to another (review-202 N1): PanelError naming both sites when
        the token was saved for another (tickets.OtherSite, #201's rule for the matrix). With no usable site this
        panel's site and the saved token, as before: Upload and Status refuse that site themselves."""
        try:
            return tickets.saved_login(self.login_env())
        except tickets.OtherSite as e:
            raise panel.PanelError(f"refusing: {e}; next: {e.fix}") from None
        except ValueError:
            return self.site, self.settings.site_token()

    def ticket_view(self) -> dict[str, Any]:
        """What New run says: the suite's runs need a ticket, and whether Start gives them one (a token and a site).
        `other_site`: the saved token is for another site than this panel's --site, so Start refuses, as its matrix
        would (tickets.OtherSite, review-201 F1); None: it isn't."""
        required = self.release is not None and pack.requires_ticket(self.release.stem, self.release.parent)
        ready = bool(self.settings.site_token() and self.site)
        token, site = bool(self.settings.site_token()), bool(self.site)
        other = tickets.other_site(self.login_env())
        return {
            "required": required,
            "token": token,
            "site": site,
            "will": required and ready and other is None,
            "other_site": f"{other}; next: {other.fix}" if other else None,
        }

    def resend_end(self, run: str) -> None:
        """A ticketed run's end the site never got: one more try. It never stands in the way of the panel's step."""
        try:
            base, token = self.sent_login()
        except panel.PanelError:  # the token is another site's: nothing is sent, Upload says why
            return
        try:
            client = self.ticket_client(tickets.base_url(base))
        except ValueError:  # no usable site URL: Upload says so
            return
        tickets.deliver_end(self.runtime / "sessions" / run, client, token, self.literals(), self.now)

    def need(self, what: Any, name: str) -> Any:
        if what is None:
            raise panel.PanelError(f"this panel has no {name}")
        return what

    def prepare(self, body: dict[str, Any]) -> dict[str, Any]:
        run_dir, rows = self.finished_run(body)
        if why := accepted.refusal(run_dir, self.runtime / "matrix"):
            raise panel.PanelError(why)
        root = self.submissions()
        with self.prepare_lock:
            n, unsubmitted = submit.attempt(rows, run_dir.name, lambda d: submit.submitted(root, d))
            return submit.prepare(
                run_dir,
                root,
                self.need(self.bundler, "bundler"),
                attempt_n=n,
                unsubmitted_valid=unsubmitted,
                literals=self.literals(),
                resend_end=self.resend_end,
            )

    def folder(self, body: dict[str, Any]) -> dict[str, Any]:
        """Open the folder holding the run's rendered evidence.mp4 on this machine (the panel is on localhost)."""
        run = body.get("run")
        prepared: dict[str, Any] = (
            submit.state(self.submissions(), run)["prepared"] if isinstance(run, str) else None
        ) or {}
        render: dict[str, Any] = prepared.get("render") or {}
        if "added" not in render:
            raise panel.PanelError(f"{run}: no rendered evidence video: render it first")
        mp4 = Path(render["dir"]) / video.VIDEO
        try:
            self.open_folder(mp4.parent)
        except Exception as e:  # noqa: BLE001 (any failure is one line: the path is on the screen)
            raise panel.PanelError(f"couldn't open the folder ({e}): the video is {mp4}") from None
        return {"folder": str(mp4.parent)}

    def upload(self, body: dict[str, Any]) -> dict[str, Any]:
        """submit.upload, with the video check (submit.video_check) just before the POST."""
        said: list[str] = []

        def gate(bundle_dir: Path) -> None:
            checked = submit.video_check(
                bundle_dir, self.youtube, self.environ, send_anyway=body.get("send_anyway") is True
            )
            if checked["refused"]:
                raise panel.PanelError(submit.refusal(checked))
            said.extend(checked["lines"])

        base, token = self.sent_login()
        doc = submit.upload(
            self.submissions(),
            body.get("run"),  # type: ignore[arg-type] - submit checks it
            bundle_sha256=body.get("bundle_sha256"),
            token=token,
            site=self.site_client(submit.site_url(base)),
            resend_end=self.resend_end,
            before_send=gate,
        )
        return {**doc, "video_check": said}

    def render(self, body: dict[str, Any]) -> dict[str, Any]:
        run_dir, _ = self.finished_run(body)
        renderer = self.need(self.renderer, "renderer")
        prepared: dict[str, Any] | None = submit.state(self.submissions(), run_dir.name)["prepared"]
        if not prepared:
            raise panel.PanelError("validate the run first: the video shows the packed record and its run hash")
        done: dict[str, Any] = prepared.get("render") or {}
        if "added" in done:
            raise panel.PanelError("this bundle has its video's render already: validate again for a new bundle")
        man, res = (json.loads((run_dir / f).read_text(encoding="utf-8")) for f in ("manifest.json", "result.json"))
        scenario_of: dict[str, Any] = man.get("scenario") or {}
        sc = panel.load_scenarios(self.scenarios_dir).get(str(scenario_of.get("name")))
        bundle_dir = Path(prepared["bundle_dir"])
        job = video.job_for(
            run_dir, man, res, sc, source=bundle_dir, out=video.out_dir(bundle_dir), run_hash=video.run_hash(bundle_dir),
            site=self.site,
        )  # fmt: skip
        renderer.start(job)
        return {"render": renderer.state()}

    def plan(self, body: dict[str, Any]) -> dict[str, Any]:
        plan = panel.plan_run(
            body,
            scenarios=panel.load_scenarios(self.scenarios_dir),
            prof_dir=self.profiles_dir(),
            budget=self.budget(),
            youtube_verified=self.settings.prefs()["youtube_verified"],
        )
        return {**plan, "ticket": self.ticket_view()}

    def budget(self) -> Path:
        return self.runtime / "budget.json"

    def run_control(self) -> launch.Runner:
        if self.runner is None:
            raise panel.PanelError("this panel starts no run (started without a runner)")
        return self.runner

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any] | None:
        if path == "/api/v1/plan":
            return self.plan(body)
        if path == "/api/v1/run/start":
            runner = self.run_control()
            plan = self.plan(body)
            if plan["ticket"]["required"] and plan["ticket"]["other_site"]:
                raise panel.PanelError(f"refusing: {plan['ticket']['other_site']}")
            return launch.start(
                runner,
                plan,
                runtime=self.runtime,
                budget=self.budget(),
                allow_unverified=body.get("allow_unverified") is True,
                now=self.now(),
                record=launch.flag(body, "record", True),
                submit_when_done=launch.flag(body, "submit_when_done", False),
                proc=self.proc,
            )
        if path == "/api/v1/run/stop":
            return self.stop()
        if path == "/api/v1/submit/prepare":
            return self.prepare(body)
        if path == "/api/v1/submit/video":
            with self.prepare_lock:
                return submit.add_video(
                    self.submissions(),
                    body.get("run"),  # type: ignore[arg-type] - submit checks it
                    self.need(self.bundler, "bundler"),
                    bundle_sha256=body.get("bundle_sha256"),
                    youtube_url=body.get("youtube_url"),
                    literals=self.literals(),
                )
        if path == "/api/v1/submit/videos":
            with self.prepare_lock:
                return {
                    "results": submit.add_videos(
                        self.submissions(),
                        body.get("items"),
                        self.need(self.bundler, "bundler"),
                        literals=self.literals(),
                    )
                }
        if path == "/api/v1/submit/check":
            return submit.check(
                self.submissions(),
                body.get("run"),  # type: ignore[arg-type] - submit checks it
                bundle_sha256=body.get("bundle_sha256"),
                get=self.youtube,
                environ=self.environ,
            )
        if path == "/api/v1/submit/folder":
            return self.folder(body)
        if path == "/api/v1/submit/upload":
            return self.upload(body)
        if path == "/api/v1/submit/status":
            base, token = self.sent_login()
            return submit.poll(
                self.submissions(),
                body.get("run"),  # type: ignore[arg-type]
                token=token,
                site=self.site_client(submit.site_url(base)),
            )
        if path == "/api/v1/render":
            return self.render(body)
        if path == "/api/v1/settings/key":
            return self.settings.set_key(body.get("name"), body.get("value"))
        if path == "/api/v1/settings/site-token":
            return self.settings.set_site_token(body.get("value"), self.site)
        if path == "/api/v1/settings/prefs":
            return self.settings.set_prefs(body)
        return None

    def index_html(self, path: Path) -> bytes:
        return path.read_bytes().replace(TOKEN_SLOT.encode(), self.token.encode())

    def static(self, path: str) -> Path | None:
        if self.web_dir is None or not self.web_dir.is_dir():
            return None
        root = self.web_dir.resolve()
        p = (root / unquote(path).lstrip("/")).resolve()
        if p.is_relative_to(root) and p.is_file():
            return p
        index = root / "index.html"
        return index if index.is_file() and "." not in path.rsplit("/", 1)[-1] else None


def make_handler(app: App, verbose: bool = False) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "bg3bench/1"
        protocol_version = "HTTP/1.1"

        def handle(self) -> None:
            with contextlib.suppress(ConnectionResetError):
                super().handle()

        def log_message(self, format: str, *args: object) -> None:
            if verbose:  # the request line and status only: never a body (it can hold a key)
                super().log_message(format, *args)

        def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj: dict[str, Any], code: int = 200) -> None:
            body = json.dumps({"v": API_VERSION, **obj}, ensure_ascii=False, default=str).encode()
            self._send(code, body, "application/json")

        def _host_refused(self) -> bool:
            if security.host_ok(self.headers.get("Host"), app.port):
                return False
            self.close_connection = True
            self._json({"error": "this panel answers only 127.0.0.1 or localhost on its port"}, 421)
            return True

        def do_GET(self) -> None:
            if self._host_refused():
                return None
            url = urlparse(self.path)
            try:
                if url.path.startswith("/api/"):
                    payload = app.get(url.path)
                    if payload is None:
                        return self._json({"error": "not found"}, 404)
                    return self._json(payload)
                f = app.static(url.path)
                if f is None:
                    return self._send(
                        404, b"not found (build the web app: npm run build in packages/bench/web)", "text/plain"
                    )
                if f.name == "index.html":
                    return self._send(200, app.index_html(f), "text/html; charset=utf-8")
                ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                cache = "public, max-age=31536000, immutable" if "/assets/" in url.path else "no-cache"
                return self._send(200, f.read_bytes(), ctype, cache)
            except (BrokenPipeError, ConnectionResetError):
                return None
            except (OSError, ValueError) as e:
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_POST(self) -> None:
            if self._host_refused():
                return None
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                self.close_connection = True  # the body stays unread
                return self._json({"error": "bad or too large body"}, 413)
            raw = self.rfile.read(n) if n else b""
            why = security.write_refusal(self.headers, app.token, app.port)
            if why:
                return self._json({"error": why}, 403)
            try:
                body: Any = json.loads(raw) if raw else {}
            except ValueError:
                return self._json({"error": "the body is not JSON"}, 400)
            if not isinstance(body, dict):
                return self._json({"error": "the body is not a JSON object"}, 400)
            try:
                payload = app.post(urlparse(self.path).path, cast(dict[str, Any], body))
            except (panel.PanelError, SettingsError) as e:
                return self._json({"error": str(e)}, 400)
            if payload is None:
                return self._json({"error": "not found"}, 404)
            return self._json(payload)

        def _no_method(self) -> None:
            if self._host_refused():
                return
            self.send_response(405)
            self.send_header("Allow", "GET, HEAD, POST")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_OPTIONS = do_PUT = do_PATCH = do_DELETE = _no_method

    return Handler


def serve(app: App, port: int, verbose: bool = False) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((HOST, port), make_handler(app, verbose))
    srv.daemon_threads = True
    app.port = srv.server_address[1]
    return srv


def ticker(app: App, stop: threading.Event, every: float = TICK_S) -> threading.Thread:
    """A daemon thread running app.tick every `every` seconds until `stop` is set; each run it prepared is printed."""

    def loop() -> None:
        while not stop.wait(every):
            for line in app.housekeep():
                print(line, flush=True)
            for d in app.tick():
                what = d["error"] if "error" in d else f"validated, accepted={d['accepted']}"
                print(f"submit when done: {d['run']}: {what}", flush=True)

    t = threading.Thread(target=loop, name="bg3bench-auto", daemon=True)
    t.start()
    return t


def default_checks(repo: Path, runtime: Path) -> Callable[[], list[panel.Check]]:
    def disk_free() -> int:
        where = runtime  # a fresh clone has no runtime/ yet: measure the nearest folder that exists, as the doctor does
        while not where.exists() and where != where.parent:
            where = where.parent
        return shutil.disk_usage(where).free

    def run() -> list[panel.Check]:
        ctx = preflight.Ctx(repo=repo, steam=steam_paths, bg3le=bg3le_buildinfo)
        return preflight.preflight(ctx) + panel.panel_checks(which=shutil.which, env=os.environ, disk_free=disk_free)

    return run


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port on 127.0.0.1 (default {DEFAULT_PORT})")
    ap.add_argument("--repo", type=Path, default=REPO, help="the harness checkout (profiles/, .env, runtime/)")
    ap.add_argument("--runtime", type=Path, help="default <repo>/runtime")
    ap.add_argument(
        "--config-dir", type=Path, help="default $BG3BENCH_CONFIG_DIR, else ~/.config/bg3bench (where login saves)"
    )
    ap.add_argument("--web", type=Path, default=DEFAULT_WEB, help="the built web app (packages/bench/web/dist)")
    ap.add_argument(
        "--site",
        help="the submissions site's URL (default $BG3BENCH_SITE, else the one `bg3bench login` saved in --config-dir)",
    )
    ap.add_argument(
        "--release",
        type=Path,
        default=suite.PACKAGE_ROOT / "releases" / f"{suite.suite_version()}.json",
        help="the suite's release file, what Validate checks a run against (default packages/bench/releases/<suite>.json)",
    )
    ap.add_argument("--verbose", action="store_true", help="log request lines (never bodies)")
    return ap


def main(argv: list[str] | None = None) -> int:
    opt = parser().parse_args(argv)
    repo = opt.repo.absolute()
    runtime = (opt.runtime or repo / "runtime").absolute()
    config_dir = (opt.config_dir or tickets.config_dir(os.environ)).absolute()
    token = security.issue_token(config_dir)
    # the matrix process gets $BG3BENCH_SITE only from --site (or its own environment); without either it reads the
    # saved site with the saved token at each run, as `bench run` from a terminal does (review-200 F1)
    run_env = {**os.environ, tickets.CONFIG_ENV: str(config_dir), **({tickets.SITE_ENV: opt.site} if opt.site else {})}
    app = App(
        token=token,
        repo=repo,
        runtime=runtime,
        settings=Settings(repo / ".env", config_dir, lambda: app.key_names()),
        saves=panel.StorySaves(steam_paths.saves_dir()),
        checks=default_checks(repo, runtime),
        web_dir=opt.web,
        site=opt.site or os.environ.get(tickets.SITE_ENV) or None,
        saved_site=lambda: tickets.read_token(config_dir / tickets.SITE_FILE),
        runner=launch.MatrixProcess(repo, runtime=runtime, environ=run_env),
        bundler=submit.BenchSubmission(opt.release, __version__),
        release=opt.release,
        renderer=video.VideoProcess(),
    )
    srv = serve(app, opt.port, opt.verbose)
    stop = threading.Event()
    ticker(app, stop)
    print(f"bg3bench panel: http://{HOST}:{app.port}/  (write token in {config_dir / security.TOKEN_FILE})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
