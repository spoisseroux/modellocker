"""Web UI and JSON API."""
from __future__ import annotations

import hashlib
import secrets
import json
from datetime import datetime, timedelta, timezone
import logging
import re
import shlex
from pathlib import PurePosixPath
from pathlib import Path
from typing import Any, Callable
import threading

from . import netguard

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; form-action 'self'; object-src 'none'",
}
from urllib.parse import quote, unquote, urlencode, urlparse

import httpx
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, fetch, prune, recovery, sources
from . import fetch as fetchmod
from . import __version__
from .config import ACCENTS, CATEGORIES, EVAL_MODES, PRIORITIES, STATUSES, SYSTEM_STATUSES, VARIANTS, Settings
from .worker import Worker
from . import benchmarks as benchmod
from . import appsettings, finder, glossary
from . import evals as evalmod
from . import ollama as ollamamod
from . import serve
from . import selfupdate
from . import watch as watchmod
from . import sourcekeys
from . import hfapi
from . import agent as agentmod
from . import registry as registrymod
from . import fit as fitmod
from . import machines as machinesmod
from . import comfy as comfymod
from . import visuals as visualsmod
from . import explore as exploremod
from . import importer as importmod
from . import review as reviewmod
from . import errors as errmod
from . import collections as collmod
from . import policies as policymod
from . import quarantine as quarantinemod

HERE = Path(__file__).parent
EDITABLE = ["name", "category", "publisher", "base_model", "variant", "modality", "license", "params",
            "active_params", "context_len", "quant", "est_memory", "engines", "limitations", "priority",
            "status", "retention_reason", "notes", "include_patterns", "eval_mode", "location"]
log = logging.getLogger("modellocker.web")


def _short(value: Any, n: int = 60) -> str:
    """A field value for a History line: redacted, on one line, shortened."""
    s = db.redact_text(" ".join(str(value or "").split()))
    return repr(s if len(s) <= n else s[:n - 1] + "…")
SET_A_PASSWORD = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>ModelLocker: set a password</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" type="image/png" href="/static/favicon.png">
<style>@font-face{font-family:Inter;src:url(/static/inter-regular.woff2) format("woff2")}
body{font:16px/1.55 Inter,system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1.2rem;color:#16171a;background:#f7f6f2}
h1{font-weight:600;letter-spacing:-.01em}a{color:inherit}code{background:#e9e8e3;padding:.1rem .3rem;border-radius:4px}@media(prefers-color-scheme:dark){body{color:#ecebe7;background:#131312}
code{background:#2a2a27}}</style></head><body><h1>Set a password first</h1>
<p>This ModelLocker is reachable from your whole network, and without a password anyone on it could change or delete
the archive. Set <code>MODELLOCKER_PASSWORD</code> in the container's settings and restart it; you sign in with that
password.</p><p>If everyone who can reach this port is trusted, set <code>MODELLOCKER_OPEN=1</code> instead.</p>
<p><a href="https://github.com/spoisseroux/modellocker/blob/main/docs/security.md">Security and sign-in</a></p></body></html>"""
NEWS = ("new-revision", "license-change", "corrupt", "alias-upgrade-available", "alias-upgraded", "discovered",
        "modellocker-update", "prune-report", "prune-skipped", "pruned", "snapshot-failed", "auto-update-queued",
        "auto-updated", "auto-update-held", "auto-update-skipped", "auto-update-failed", "upstream-renamed",
        "upstream-removed", "upstream-gated", "upstream-disabled", "upstream-back")



class _Static(StaticFiles):
    """Static files that browsers may keep. A fingerprinted URL (asset() below) never changes content, so it is cached
    for a year; anything else (fonts and icons the stylesheet names) for a day. Without this, Firefox re-asks for the
    stylesheet on every page and shows a blank frame while it waits."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code == 200:
            fresh = b"v=" in (scope.get("query_string") or b"")
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if fresh else "public, max-age=86400"
        return resp


_ASSETS: dict[str, str] = {}


def asset(name: str) -> str:
    """/static/<name>?v=<content hash>: a new URL whenever the file changes, so it can be cached for good."""
    if name not in _ASSETS:
        _ASSETS[name] = hashlib.sha256((HERE / "static" / name).read_bytes()).hexdigest()[:10]
    return f"/static/{name}?v={_ASSETS[name]}"

def when(iso: str | None) -> str:
    """A readable local-ish time: 'today 07:08', 'yesterday 18:20', 'Dec 3, 07:08', 'Dec 3 2025'."""
    if not iso:
        return ""
    try:
        t = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    days = (now.date() - t.date()).days
    hm = t.strftime("%H:%M")
    if days == 0:
        return f"today {hm}"
    if days == 1:
        return f"yesterday {hm}"
    if t.year == now.year:
        return f"{t.strftime('%b')} {t.day}, {hm}"
    return f"{t.strftime('%b')} {t.day} {t.year}"


def ago(iso: str | None) -> str:
    """'today', '3 days ago', '2 months ago' for an ISO time or date."""
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    days = (datetime.now(timezone.utc) - dt).days
    if days < 1:
        return "today"
    if days < 2:
        return "yesterday"
    if days < 45:
        return f"{days} days ago"
    if days < 365:
        return f"{round(days / 30)} months ago"
    return f"{days // 365} year{'s' if days >= 730 else ''} ago"


def human(n: int | float | None) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


class ThreadConn:
    """One SQLite connection per thread (request handlers run in a thread pool)."""

    def __init__(self, path: Path):
        self.path = path
        self.local = threading.local()
        db.connect(path).close()

    def __getattr__(self, name: str):
        c = getattr(self.local, "c", None)
        if c is None:
            c = self.local.c = db.connect(self.path)
        return getattr(c, name)


def default_notify(settings: Settings) -> Callable[[str], None]:
    """Posts to the webhook set now (the Settings page can change it while running), through the address guard."""
    def send(text: str) -> None:
        if not settings.notify_url:
            return
        try:
            with httpx.Client(timeout=15, event_hooks={"request": [netguard.check_request]}) as client:
                client.post(settings.notify_url, json={"text": text, "content": text})
        except Exception:
            log.exception("notify failed")
    return send


def create_app(settings: Settings, *, start_worker: bool = True, api_factory: Callable | None = None,
               download: Callable | None = None, http_factory: Callable | None = None,
               gateway_client: Callable | None = None) -> FastAPI:
    settings.ensure_dirs()
    recovery.before_upgrade(settings)          # a copy of the registry before this version migrates it
    conn = ThreadConn(settings.db_path)
    db.kv_set(conn, "app_version", __version__)
    machinesmod.ensure(conn, settings)
    visualsmod.ensure(conn)
    sourcekeys.apply(conn, settings)
    appsettings.apply(conn, settings)          # values saved on the Settings page (environment variables win)
    # The schema only: FastAPI's docs pages load scripts from a CDN, and pages here load nothing from other sites.
    app = FastAPI(title="ModelLocker", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url="/api/openapi.json")
    app.mount("/static", _Static(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["human"] = human
    templates.env.globals.update(CATEGORIES=CATEGORIES, STATUSES=STATUSES, SYSTEM_STATUSES=SYSTEM_STATUSES, PRIORITIES=PRIORITIES, VARIANTS=VARIANTS, EVAL_MODES=EVAL_MODES,
                                 EVAL_DEFAULT=settings.evals)
    templates.env.globals.update(upstream_url=sources.upstream_url, source_label=sources.label, source_org=sources.org,
                                 SOURCE_NAMES=sources.NAMES, LOCATIONS=list(settings.all_locations()),
                                 S3_ON=bool(settings.s3_url))
    templates.env.globals.update(kind_of=visualsmod.kind, logo_of=lambda m: visualsmod.logo(conn, m),
                                 watching=lambda org: org.lower() in {a.lower() for a in settings.watch_authors},
                                 WATCH_LOCKED=appsettings.locked(appsettings.BY_ENV["MODELLOCKER_WATCH_AUTHORS"]),
                                 ago=ago, when=when, term=lambda key, text=None: glossary.term(lambda: settings.hints, key, text),
                                 accent_default=lambda: settings.accent, ACCENTS=ACCENTS, asset=asset,
                                 machines_configured=lambda: conn.execute(
                                     "SELECT 1 FROM machines WHERE source!='settings'").fetchone() is not None,
                                 specs_of=lambda m: visualsmod.specs(conn, m))

    def runner_for(request: Request | None = None) -> fitmod.Runner:
        """The machine whose fit marks this page shows: the one picked in the sidebar, else the default."""
        return machinesmod.runner(machinesmod.current(conn, request))

    if api_factory is None:
        from huggingface_hub import HfApi, hf_hub_download
        api_factory = HfApi
        download = hf_hub_download
    if http_factory is None:
        http_factory = lambda: httpx.Client(headers={"User-Agent": "modellocker/1.0"},  # noqa: E731
                                            event_hooks={"request": [netguard.check_request]})

    from .worker import MAX_PARALLEL, parallel, requeue_interrupted, sweep_staging
    workers = [Worker(settings, api_factory, download, http_factory, default_notify(settings) if i == 0 else None, index=i)
               for i in range(MAX_PARALLEL)]
    worker = workers[0]
    pusher = Worker(settings, api_factory, download, http_factory, push_lane=True)
    app.state.worker = worker
    app.state.workers = workers
    app.state.pusher = pusher
    app.state.conn = conn
    if start_worker:
        requeue_interrupted(conn)
        try:
            n = sweep_staging(settings, conn)
            if n:
                log.info("removed %d staging folders no job can resume", n)
        except OSError:
            log.exception("staging sweep failed")
        for w in workers:
            w.start()
        pusher.start()

    @app.middleware("http")
    async def needs_a_password(request: Request, call_next):
        # The NAS templates open the port to the whole network. Until a password is set (or MODELLOCKER_OPEN=1 says
        # "no password on purpose") nothing but this page answers, so nobody on the LAN can change the archive.
        if (settings.require_password and not settings.password_hash and not settings.open_network
                and request.url.path != "/healthz" and not request.url.path.startswith("/static/")):
            return HTMLResponse(SET_A_PASSWORD, status_code=503)
        return await call_next(request)

    @app.middleware("http")
    async def known_hosts(request: Request, call_next):
        # Without a password, a web page on a name its owner controls could point that name at this server
        # (DNS rebinding) and use it as if it were you. Only answer to names that can't be bought.
        if (not settings.password_hash and request.url.path != "/healthz"
                and not netguard.host_allowed(request.headers.get("host", ""), settings.public_url)):
            return PlainTextResponse(netguard.HOST_REFUSED, status_code=421)
        resp = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp

    @app.middleware("http")
    async def same_origin_posts(request: Request, call_next):
        # A browser sends its cookie on cross-site requests too, so POSTs from other origins are refused.
        # Agents and scripts (no Origin/Referer) may POST to the machine endpoints; browsers always send Origin.
        if request.method == "POST":
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            host = request.headers.get("host", "")
            machine = request.url.path == "/mcp" or request.url.path.startswith(("/api/", "/v1/"))
            if (origin or not machine) and urlparse(origin).netloc != host:
                if not origin:
                    return JSONResponse({"error": f"{request.url.path} is a form for this app's own pages. Scripts "
                                                  "use the API instead: POST /api/models (JSON) to add a model, or the "
                                                  "MCP server at /mcp. See docs/agents.md."}, status_code=403)
                return PlainTextResponse("cross-origin request refused", status_code=403)
        return await call_next(request)

    def render(request: Request, name: str, **ctx: Any) -> HTMLResponse:
        # the Updates badge counts news from upstream and from the archive's own checks, not what you just did
        unseen = conn.execute(f"SELECT COUNT(*) FROM events WHERE seen=0 AND (kind LIKE 'upstream-%' OR kind IN "
                              f"({','.join('?' * len(NEWS))}))", NEWS).fetchone()[0]
        running = conn.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
        found = conn.execute("SELECT COUNT(*) FROM models WHERE status='discovered'").fetchone()[0]
        here = machinesmod.current(conn, request)
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        ctx.setdefault("OPEN_TO_NETWORK", not settings.password_hash and not settings.open_network
                       and host not in ("localhost", "127.0.0.1", "::1"))
        ctx.setdefault("RUNNER", here["name"] if here else "my-pc")
        ctx.setdefault("AUTO_DEFAULT", settings.auto_update_default)
        ctx.setdefault("RUNNER_SPEC", machinesmod.spec(here))
        ctx.setdefault("MACHINES", machinesmod.all_machines(conn))
        resp = templates.TemplateResponse(request, name, {"unseen": unseen, "running_jobs": running, "discovered_count": found,
                                                          "side_usage": prune.usage(conn, settings),
                                                          "side": collmod.sidebar(conn),
                                                          "SELF": selfupdate.status(conn, settings.update_check), **ctx})
        resp.headers.setdefault("Cache-Control", "no-cache")
        return resp

    from fastapi.exceptions import RequestValidationError
    from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
    from starlette.exceptions import HTTPException as StarletteHTTPException
    MACHINE_PATHS = ("/api/", "/v1/", "/v2/", "/hf/", "/mcp", "/files/", "/dl/", "/comfyui/", "/visual/")

    def wants_page(request: Request) -> bool:
        return (request.method == "GET" and not request.url.path.startswith(MACHINE_PATHS)
                and "text/html" in request.headers.get("accept", ""))

    def browser_form(request: Request) -> bool:
        """A form posted from a page: it gets a page back, never raw JSON."""
        return (request.method == "POST" and not request.url.path.startswith(MACHINE_PATHS)
                and "text/html" in request.headers.get("accept", ""))

    def problem_page(request: Request, message: str, status: int) -> HTMLResponse:
        resp = render(request, "error.html", message=message)
        resp.status_code = status
        return resp

    @app.exception_handler(StarletteHTTPException)
    async def not_found_page(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404 and wants_page(request):
            resp = render(request, "404.html")
            resp.status_code = 404
            return resp
        if 400 <= exc.status_code < 500 and browser_form(request):
            detail = exc.detail if isinstance(exc.detail, str) else "The form couldn't be used as sent."
            if exc.status_code == 404:
                detail = "What this form acts on no longer exists. It may have been deleted in another tab"
            return problem_page(request, detail, exc.status_code)
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def bad_address_page(request: Request, exc: RequestValidationError):
        if wants_page(request):              # e.g. /model/not-a-number: a page that doesn't exist
            resp = render(request, "404.html")
            resp.status_code = 404
            return resp
        if browser_form(request):            # a field left empty or not a number
            fields = sorted({str(e["loc"][-1]).replace("_", " ") for e in exc.errors() if e.get("loc")})
            return problem_page(request, "Missing or not valid: " + (", ".join(fields) or "a field"), 422)
        return await request_validation_exception_handler(request, exc)

    from . import auth as authmod
    authmod.install(app, conn, settings, render)
    templates.env.globals.update(AUTH_ON=bool(settings.password_hash))

    def model_or_404(model_id: int):
        m = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if m is None:
            raise HTTPException(404)
        return m

    def queue(kind: str, model_id: int | None, revision: str = "", revision_id: int | None = None,
              params: dict | None = None) -> int:
        if kind == "download" and model_id is not None and revision_id is None:
            return db.queue_download(conn, model_id, revision, params)
        return conn.execute("INSERT INTO jobs(kind, model_id, revision_id, requested_revision, params, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?)", (kind, model_id, revision_id, revision, json.dumps(params) if params else "",
                                               db.now(), db.now())).lastrowid

    def base_url(request: Request) -> str:
        return settings.public_url or str(request.base_url).rstrip("/")

    def ollama_host(base: str) -> str:
        # Ollama dials "localhost" over IPv6 first and its blob downloads don't fall back, while the default install
        # only listens on 127.0.0.1: same-computer pulls failed halfway. Print the address that works.
        netloc = urlparse(base).netloc
        return "127.0.0.1" + netloc[len("localhost"):] if netloc.split(":")[0] == "localhost" else netloc

    def file_url(request: Request, rev_id: int, relpath: str) -> str:
        return f"{base_url(request)}/files/{rev_id}/{quote(relpath)}"

    def network_info(request: Request, rev, category: str) -> dict:
        """What another machine needs to load this revision: main file, projector, URLs."""
        files = serve.revision_files(conn, rev["id"])
        main = serve.primary_file(category, files)
        proj = serve.projector_file(files) if category.startswith("llm") else None
        info = {"main": main, "projector": proj, "url": file_url(request, rev["id"], main) if main else "",
                "projector_url": file_url(request, rev["id"], proj) if proj else "",
                "gguf": bool(main and main.lower().endswith(".gguf")), "sharded": bool(main and serve.is_sharded(main))}
        info["ollama_ok"] = info["gguf"] and not info["sharded"]
        return info

    def model_fit(m, runner: fitmod.Runner | None = None) -> dict:
        rev = conn.execute("SELECT id FROM revisions WHERE model_id=? AND status!='deleted' ORDER BY id DESC LIMIT 1",
                           (m["id"],)).fetchone()
        files = conn.execute("SELECT relpath, size FROM files WHERE revision_id=?", (rev["id"],)).fetchall() if rev else []
        try:
            est = float(m["est_memory"]) if m["est_memory"] else None
        except ValueError:
            est = None
        ratio = fitmod.active_ratio(m["params"] or "", m["active_params"] or "", m["name"] or "")
        return fitmod.assess(m["category"], [(f["relpath"], f["size"]) for f in files], est, runner or runner_for(), ratio)

    def model_bench(m, fit: dict, rows) -> dict:
        ev = evalmod.resolve(m["eval_mode"] or "", settings.evals, fit["level"], rows)
        shown = ev["rows"]
        url = next((r["url"] for r in shown if r["url"]), "")
        tip = benchmod.tip(shown) if shown else ""
        if ev["note"]:
            tip = (ev["note"] + "\n" + tip).strip()
        return {**ev, "summary": benchmod.summary(shown) if shown else "", "tip": tip, "url": url}

    def back(url: str) -> RedirectResponse:
        return RedirectResponse(url, status_code=303)

    @app.get("/llms.txt", response_class=PlainTextResponse)
    def llms_txt(request: Request):
        b = base_url(request)
        docs = "https://github.com/spoisseroux/modellocker/blob/main/docs"
        lines = [f"# ModelLocker {__version__} at {b}", "",
                 "> A self-hosted model manager, server and archive for open-weight AI models: downloads, verifies, keeps current "
                 "and serves them on this network.",
                 "", "## For agents",
                 f"- MCP (Streamable HTTP): {b}/mcp  (Authorization: Bearer ak_...; scopes read, queue, mutate)",
                 f"- Status and what's left to set up: GET {b}/api/status  (or the server_status tool)",
                 f"- OpenAI-compatible endpoint for harnesses: {b}/v1  (GET /v1/models)",
                 f"- llama-swap config for a machine: GET {b}/api/llama-swap.yaml?machine=NAME",
                 f"- Load command for a model in each tool: GET {b}/api/use?model=NAME",
                 f"- Archived models as JSON: GET {b}/api/models?repo=ORG/NAME  (path, revisions, files, quarantined)",
                 f"- Add a model from a script: POST {b}/api/models  (JSON {{\"source\": \"org/name\"}}; a key with "
                 "the queue scope). The HTML forms refuse scripts.",
                 "- CLI in the container: python -m modellocker status | keys create NAME --scopes read,queue | "
                 "source-key set huggingface (token on stdin)",
                 "", "## Docs",
                 f"- [Agents: set up and run without the UI]({docs}/agents.md)",
                 f"- [Harnesses]({docs}/harnesses.md)", f"- [Connect tools]({docs}/connect.md)",
                 f"- [Machines]({docs}/machines.md)", f"- [Configuration]({docs}/configuration.md)", ""]
        return chr(10).join(lines)

    @app.get("/healthz")
    def healthz():
        conn.execute("SELECT 1").fetchone()
        dead = [w.name for w in [*workers, pusher] if start_worker and not w.is_alive()]
        body = {"ok": not dead, "version": __version__, "worker": worker.is_alive() if start_worker else None,
                "pusher": pusher.is_alive() if start_worker else None}
        if dead:   # Docker marks the container unhealthy; a restart brings the threads back
            return JSONResponse({**body, "dead_threads": dead}, status_code=503)
        return body

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, q: str = "", category: str = "", status: str = "", fit: str = "", view: str = "",
              sort: str = "name", collection: str = "", deleted: str = ""):
        view = view if view in ("cards", "rows") else request.cookies.get("ail_view", "rows")
        sql = ("SELECT m.*, (SELECT COALESCE(SUM(size),0) FROM revisions r WHERE r.model_id=m.id AND r.status!='deleted') AS size, "
               "(SELECT COUNT(*) FROM revisions r WHERE r.model_id=m.id AND r.status!='deleted') AS nrev, "
               "(SELECT MAX(r.downloaded_at) FROM revisions r WHERE r.model_id=m.id) AS newest, "
               "(SELECT MIN(COALESCE(NULLIF(r.last_verified,''), r.downloaded_at)) FROM revisions r "
               "WHERE r.model_id=m.id AND r.status='present') AS verified_at, "
               "(SELECT COUNT(*) FROM revisions r WHERE r.model_id=m.id AND r.status='corrupt') AS ncorrupt, "
               "(SELECT group_concat(a.name || CASE WHEN a.profile='default' THEN '' ELSE '@' || a.profile END, ', ') "
               "FROM aliases a JOIN revisions r ON r.id=a.revision_id WHERE r.model_id=m.id) AS aliases, "
               "(SELECT j.status FROM jobs j WHERE j.model_id=m.id AND j.kind='download' AND "
               "j.status IN ('queued','running','paused') ORDER BY j.id DESC LIMIT 1) AS busy "
               "FROM models m WHERE m.status!='discovered'")
        coll = conn.execute("SELECT * FROM collections WHERE slug=?", (collection,)).fetchone() if collection else None
        if coll is not None:
            sql += f" AND m.id IN (SELECT model_id FROM collection_models WHERE collection_id={int(coll['id'])})"
        everything = conn.execute(sql + " ORDER BY m.name").fetchall()
        here = runner_for(request)
        fits = {m["id"]: model_fit(m, here) for m in everything}
        fitcount = {"gpu": 0, "offload": 0, "no": 0}
        tops: dict[str, int] = {}
        for m in everything:
            tops[m["category"].split("/")[0]] = tops.get(m["category"].split("/")[0], 0) + 1
            if fits[m["id"]]["level"] in fitcount:
                fitcount[fits[m["id"]]["level"]] += 1
        ql = q.lower()
        top = category.split("/")[0]
        models = [m for m in everything
                  if (not q or any(ql in (m[k] or "").lower() for k in ("name", "repo_id", "notes", "base_model", "publisher")))
                  and (not category or m["category"] == category or m["category"].startswith(category + "/"))
                  and (not status or m["status"] == status)
                  and (fit != "gpu" or fits[m["id"]]["level"] == "gpu")
                  and (fit != "any" or fits[m["id"]]["level"] in ("gpu", "offload"))]
        subcats: dict[str, int] = {}
        if top:
            for m in everything:
                if m["category"].startswith(top + "/"):
                    subcats[m["category"]] = subcats.get(m["category"], 0) + 1
        if sort == "size":
            models.sort(key=lambda m: -(m["size"] or 0))
        elif sort == "recent":
            models.sort(key=lambda m: m["newest"] or m["created_at"] or "", reverse=True)
        else:
            sort = "name"
        discovered = conn.execute("SELECT COUNT(*) FROM models WHERE status='discovered'").fetchone()[0]
        updates = conn.execute("SELECT COUNT(*) FROM models WHERE upstream_state='update-available' AND track=1").fetchone()[0]
        scores = benchmod.by_key(conn)
        benches = {m["id"]: model_bench(m, fits[m["id"]], scores.get(m["key"])) for m in models}
        params = {"q": q, "category": category, "status": status, "fit": fit, "view": view, "sort": sort,
                  "collection": collection if coll is not None else ""}

        def qs(**changes: str) -> str:
            merged = {**params, **changes}
            return urlencode({k: v for k, v in merged.items() if v and not (k == "sort" and v == "name")})
        resp = render(request, "index.html", models=models, fits=fits, benches=benches, q=q, category=category,
                      status=status, fit=fit, view=view, sort=sort, params=params, qs=qs, total=len(everything),
                      tops=sorted(tops.items(), key=lambda kv: -kv[1]), subcats=sorted(subcats.items()),
                      fitcount=fitcount, updates=updates, discovered=discovered, usage=prune.usage(conn, settings),
                      coll=coll, current_query=qs(), deleted=deleted[:200])
        resp.set_cookie("ail_view", view, max_age=365 * 86400, samesite="lax")
        return resp

    def _search_sources(q: str, src: str, *, sort: str = "trending", gguf_only: bool = False,
                        limit: int = 20, runner: fitmod.Runner | None = None,
                        fleet: list[tuple[str, fitmod.Runner]] | None = None) -> tuple[list[dict], dict[str, str]]:
        def hf() -> list[dict]:
            out = []
            for h in exploremod.search(conn, api_factory(), q, sort, gguf_only, limit=limit,
                                       token=settings.hf_token):
                note = " · ".join(x for x in ("GGUF" if h.gguf else "", "gated" if h.gated else "") if x)
                out.append({"source": "hf", "id": h.id, "title": h.id.split("/", 1)[1], "org": h.id.split("/", 1)[0],
                            "downloads": h.downloads, "likes": h.likes, "updated": h.modified,
                            "category": h.category, "size": h.size, "size_estimated": h.size_estimated,
                            "capabilities": h.capabilities, "note": note,
                            "href": f"/explore/{h.id}", "in_library": h.in_library})
            return out
        results, errors = finder.search_all(q, list(finder.ALL_SOURCES) if src == "all" else [src], hf,
                                            http_factory(), settings.civitai_token)
        lvl_word = {"gpu": "GPU", "offload": "With RAM", "no": "Too big"}
        if fleet and len(fleet) > 1:
            n_machines = len(fleet)
            for r in results:
                sz = int(r.get("size") or 0)
                if sz > 0:
                    cat = r.get("category", "other")
                    per = [(name, fitmod.level_for(cat, sz / 1e9, fr)) for name, fr in fleet]
                    gpu_n = sum(1 for _, lv in per if lv == "gpu")
                    off_n = sum(1 for _, lv in per if lv == "offload")
                    prefix = "Estimated ~" if r.get("size_estimated") else ""
                    detail = " · ".join(f"{name}: {lvl_word[lv]}" for name, lv in per)
                    r["fit_tip"] = f"{prefix}{human(sz)} — {detail}"
                    if gpu_n:
                        r["fit"], r["fit_text"], r["fit_rank"] = "gpu", f"{gpu_n}/{n_machines} machines", str(200 + gpu_n)
                    elif off_n:
                        r["fit"], r["fit_text"], r["fit_rank"] = "offload", "With RAM", str(100 + off_n)
                    else:
                        r["fit"], r["fit_text"], r["fit_rank"] = "no", "Too big", "1"
                else:
                    r["fit"], r["fit_text"], r["fit_rank"], r["fit_tip"] = "unknown", "", "", ""
        elif runner is not None:
            rank_map = {"gpu": "3", "offload": "2", "no": "1"}
            for r in results:
                sz = int(r.get("size") or 0)
                if sz > 0:
                    lvl = fitmod.level_for(r.get("category", "other"), sz / 1e9, runner)
                    r["fit"], r["fit_text"], r["fit_rank"] = lvl, lvl_word[lvl], rank_map[lvl]
                    prefix = "Estimated ~" if r.get("size_estimated") else ""
                    r["fit_tip"] = f"{prefix}{human(sz)} on {runner.name}"
                else:
                    r["fit"], r["fit_text"], r["fit_rank"], r["fit_tip"] = "unknown", "", "", ""
        return results, errors

    @app.get("/discover", response_class=HTMLResponse)
    def discover_page(request: Request, q: str = "", src: str = "all", sort: str = "trending",
                      gguf: bool = False, browse: bool = False, machine: str = "", fit: str = ""):
        q = q.strip()
        if q and finder.looks_like_source(q):
            try:
                s = sources.parse(q)
            except ValueError:
                s = None
            if s is not None and s.source == "hf" and s.revision in ("", "main"):
                return back(f"/explore/{quote(s.repo_id)}")
            return back(f"/add?source={quote(q)}")
        src = src if src in finder.SOURCES else "all"
        sort = sort if sort in exploremod.SORTS else "trending"
        if browse and not q:
            src = "hf"
        all_mc = machinesmod.all_machines(conn)
        gpu_options = [(mc["name"], machinesmod.gpu_label(mc)) for mc in all_mc]
        picked = machinesmod.by_name(conn, machine) if machine else None
        machine = picked["name"] if picked is not None else ""
        fit_mode = fit if fit in ("gpu", "runs", "all") else ("gpu" if machine else "all")
        fleet = [(mc["name"], machinesmod.runner(mc)) for mc in all_mc] if picked is None and len(all_mc) > 1 else None
        target_runner = machinesmod.runner(picked) if picked is not None else runner_for(request)
        fit_label = (machinesmod.gpu_label(picked) if picked is not None
                     else (f"all {len(all_mc)} registered machines" if fleet else machinesmod.gpu_label(machinesmod.current(conn, request))))
        filtering = bool(machine and fit_mode != "all")
        results, errors, total_before_fit = [], {}, 0
        if q or browse:
            results, errors = _search_sources(q, src, sort=sort, gguf_only=gguf,
                                              limit=60 if filtering else 20, runner=target_runner, fleet=fleet)
            total_before_fit = len(results)
            if filtering:
                allow = ("gpu",) if fit_mode == "gpu" else ("gpu", "offload")
                results = [r for r in results if r.get("fit") in allow]
        return render(request, "discover.html", q=q, src=src, sort=sort, gguf=gguf, browse=browse,
                      machine=machine, fit_mode=fit_mode, fit_label=fit_label, total_before_fit=total_before_fit,
                      GPU_OPTIONS=gpu_options, results=results, errors=errors, SOURCE_LABELS=finder.SOURCES)

    @app.get("/add", response_class=HTMLResponse)
    def add_form(request: Request, error: str = "", q: str = "", src: str = "all", source: str = "", category: str = ""):
        q = q.strip()
        if q and finder.looks_like_source(q):          # a link or org/name: straight to the form
            source, q = q, ""
            try:
                s = sources.parse(source)
            except ValueError:
                s = None
            if s is not None and s.source == "hf" and s.revision in ("", "main"):
                # A Hugging Face repo: the picker shows each quant with its size and fit, so a paste doesn't
                # quietly mean "download the whole repo".
                return back(f"/explore/{quote(s.repo_id)}")
        src = src if src in finder.SOURCES else "all"
        here = machinesmod.current(conn, request)
        results, errors = _search_sources(q, src, runner=machinesmod.runner(here)) if q else ([], {})
        if source and not category:
            try:
                s = sources.parse(source)
                if s.source == "hf":
                    category = exploremod.guess_category(s.repo_id, None,
                                                         ["gguf"] if "gguf" in s.repo_id.lower() else [])
            except Exception:  # noqa: BLE001 - offline or unknown: the user picks
                pass
        return render(request, "add.html", error=error, q=q, src=src, results=results, errors=errors,
                      fit_label=machinesmod.gpu_label(here), SOURCE_LABELS=finder.SOURCES, source=source, category=category,
                      HF_TOKEN_SET=bool(settings.hf_token), CIVITAI_TOKEN_SET=bool(settings.civitai_token))

    @app.get("/add/ollama/{name}", response_class=HTMLResponse)
    def add_ollama(request: Request, name: str):
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,80}", name):
            raise HTTPException(404)
        http = http_factory()
        try:
            tags = finder.ollama_tags(conn, http, name, runner_for(request)) if http is not None else []
            error = ""
        except Exception as exc:  # noqa: BLE001
            tags, error = [], f"Couldn't read the tags from ollama.com: {exc.__class__.__name__}"
        return render(request, "add_ollama.html", oname=name, tags=tags, error=error,
                      category=exploremod.guess_category(name, None, ["gguf"]))

    @app.get("/api/search")
    def api_search(q: str, src: str = "all"):
        """Search every source (or one: hf, ollama, civitai, modelscope). Results link to the picker or Add form."""
        def hf() -> list[dict]:
            return [dict(h.__dict__, source="hf") for h in exploremod.search(conn, api_factory(), q, "trending", False,
                                                                             limit=20, token=settings.hf_token)]
        results, errors = finder.search_all(q, list(finder.ALL_SOURCES) if src == "all" else [src], hf,
                                            http_factory(), settings.civitai_token)
        return {"results": results, "errors": errors}

    def add_model(source: str, category: str, include_patterns: str = "", variant: str = "", priority: str = "normal",
                  notes: str = "", download_now: bool = True, revision: str = "", lock: bool = False,
                  auto_update: bool | None = None) -> int:
        """Register a model (or re-approve a known one) and optionally queue its download. Raises ValueError."""
        src = sources.parse(source)
        if revision:
            src.revision = revision
        if category not in CATEGORIES:
            raise ValueError(f"unknown category {category!r}")
        existing = conn.execute("SELECT * FROM models WHERE key=?", (src.key,)).fetchone()
        if existing:
            # Adding another quant of a model you have adds its pattern to the ones you had: an empty pattern
            # means every weight file, so it wins either way.
            old_p, new_p = fetchmod.parse_patterns(existing["include_patterns"]), fetchmod.parse_patterns(include_patterns)
            merged = "" if not old_p or not new_p else ", ".join(dict.fromkeys(old_p + new_p))
            conn.execute("UPDATE models SET status=CASE WHEN status='discovered' THEN 'approved' ELSE status END, "
                         "category=?, include_patterns=?, track=CASE WHEN ? THEN 0 WHEN status='discovered' THEN 1 "
                         "ELSE track END WHERE id=?", (category, merged, int(lock), existing["id"]))
            model_id = existing["id"]
            if existing["status"] == "discovered":
                db.event(conn, "approved", f"{existing['key']}: added from Discovered", model_id)
            if src.source == "url" and src.revision and src.revision != (existing["pinned_sha256"] or ""):
                conn.execute("UPDATE models SET pinned_sha256=? WHERE id=?", (src.revision, model_id))
                db.event(conn, "edited", f"pinned SHA-256 {_short(existing['pinned_sha256'])} -> {_short(src.revision)}",
                         model_id)
            if existing["status"] != "discovered" and (merged != (existing["include_patterns"] or "")
                                                       or category != existing["category"]):
                db.event(conn, "edited", f"added again: include_patterns {_short(existing['include_patterns'])} -> "
                         f"{_short(merged)}" + (f"; category {existing['category']} -> {category}"
                                                if category != existing["category"] else ""), model_id)
            # adding another quant of a model you have keeps its Updates choice; locking still locks
            was = conn.execute("SELECT status FROM models WHERE id=?", (model_id,)).fetchone()["status"]
            if lock:
                conn.execute("UPDATE models SET auto_update=0 WHERE id=?", (model_id,))
            elif was in ("discovered", "approved") and not conn.execute(
                    "SELECT 1 FROM revisions WHERE model_id=?", (model_id,)).fetchone():
                want = settings.auto_update_default if auto_update is None else auto_update
                conn.execute("UPDATE models SET auto_update=? WHERE id=?", (int(auto_ok(src.source) and want), model_id))
        else:
            cur = conn.execute(
                "INSERT INTO models(key, source, repo_id, name, category, publisher, variant, priority, notes, "
                "include_patterns, civitai_version, pinned_sha256, status, track, auto_update, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (src.key, src.source, src.repo_id, src.name or src.repo_id, category, src.publisher, variant, priority,
                 notes, include_patterns, src.revision if src.source == "civitai" else "",
                 src.revision if src.source == "url" else "", "approved",
                 0 if lock else 1,
                 int(not lock and auto_ok(src.source)
                     and (settings.auto_update_default if auto_update is None else auto_update)), db.now()))
            model_id = cur.lastrowid
            db.event(conn, "added", src.key, model_id)
        if download_now:
            queue("download", model_id, "" if src.source == "civitai" else src.revision)
        db.write_manifest(conn, settings.root)
        return model_id

    @app.post("/add")
    def add(source: str = Form(...), category: str = Form(...), include_patterns: str = Form(""),
            variant: str = Form(""), priority: str = Form("normal"), notes: str = Form(""),
            download_now: str = Form(""), projector: str = Form(""), lock: str = Form(""),
            updates: str = Form("")):
        if projector.strip():
            include_patterns = ", ".join(p for p in (include_patterns.strip(), projector.strip()) if p)
        if updates in ("ask", "auto", "locked"):                         # the Updates choice
            lock, auto = updates == "locked", updates == "auto"
        else:                                                            # older forms and scripts: a lock checkbox
            lock, auto = bool(lock), None
        try:
            model_id = add_model(source, category, include_patterns, variant, priority, notes, bool(download_now),
                                 lock=lock, auto_update=auto)
        except ValueError as exc:
            return back(f"/add?error={quote(str(exc))}&source={quote(source)}&category={quote(category)}")
        return back(f"/model/{model_id}")

    @app.get("/import", response_class=HTMLResponse)
    def import_page(request: Request, scan: str = ""):
        cands = importmod.scan(conn, settings.import_dirs) if scan and settings.import_dirs else None
        return render(request, "import.html", dirs=settings.import_dirs, cands=cands)

    @app.post("/import")
    async def import_post(request: Request):
        form = await request.form()
        mode = "hardlink" if form.get("mode") == "hardlink" else "copy"
        n = 0
        for cid in form.getlist("pick"):
            cat = str(form.get(f"cat_{cid}") or "")
            queue("import", None, params={"candidate": str(cid), "category": cat if cat in CATEGORIES else "",
                                          "mode": mode, "name": str(form.get(f"name_{cid}") or "")})
            n += 1
        return back("/jobs" if n else "/import?scan=1")

    def agent_import(args: dict, base: str) -> dict:
        cands = {c.id: c for c in importmod.scan(conn, settings.import_dirs)}
        jobs = []
        for cid in args.get("ids") or []:
            if cid not in cands:
                raise ValueError(f"unknown candidate {cid} (run scan_imports)")
            jobs.append(queue("import", None, params={"candidate": cid, "category": str(args.get("category") or ""),
                                                      "mode": "hardlink" if args.get("hardlink") else "copy"}))
        return {"job_ids": jobs}

    @app.get("/model/{model_id}", response_class=HTMLResponse)
    def model_page(request: Request, model_id: int, lock: str = "", error: str = ""):
        m = model_or_404(model_id)
        revs = conn.execute("SELECT * FROM revisions WHERE model_id=? ORDER BY downloaded_at DESC", (model_id,)).fetchall()
        files = {r["id"]: conn.execute("SELECT * FROM files WHERE revision_id=? ORDER BY relpath", (r["id"],)).fetchall()
                 for r in revs if r["status"] != "deleted"}
        aliases = conn.execute("SELECT a.*, r.revision FROM aliases a JOIN revisions r ON r.id=a.revision_id "
                               "WHERE r.model_id=?", (model_id,)).fetchall()
        events = conn.execute("SELECT * FROM events WHERE model_id=? ORDER BY id DESC LIMIT 50", (model_id,)).fetchall()
        jobs = conn.execute("SELECT * FROM jobs WHERE model_id=? ORDER BY id DESC LIMIT 10", (model_id,)).fetchall()
        fit = model_fit(m, runner_for(request))
        fit_all = [(mc, model_fit(m, machinesmod.runner(mc))) for mc in machinesmod.all_machines(conn)]
        bench = model_bench(m, fit, benchmod.by_key(conn).get(m["key"]))
        nets = {r["id"]: network_info(request, r, m["category"]) for r in revs
                if r["status"] == "present" and not r["quarantined"]}
        suggested = m["name"].lower().removesuffix("-gguf").replace(" ", "-")[:60]
        latest = next((r for r in revs if r["status"] == "present" and not r["quarantined"]), None)
        held = None if latest else next((r for r in revs if r["status"] == "present" and r["quarantined"]), None)
        use = None
        if latest is not None:
            try:
                use = use_info(base_url(request), m["repo_id"])
            except LookupError:
                use = None
        size = sum(r["size"] or 0 for r in revs if r["status"] == "present")
        in_colls = conn.execute("SELECT c.* FROM collections c JOIN collection_models cm ON cm.collection_id=c.id "
                                "WHERE cm.model_id=? ORDER BY c.name", (model_id,)).fetchall()
        backed = {b["revision_id"]: b["target"] for b in conn.execute(
            "SELECT b.* FROM backups b JOIN revisions r ON r.id=b.revision_id WHERE r.model_id=?", (model_id,))}
        active = next((j for j in jobs if j["status"] in ("queued", "running", "paused") and j["kind"] == "download"), None)
        got, finishing = 0, False
        if active is not None and active["status"] == "running":
            if active["staging"] and Path(active["staging"]).exists():
                got = fetch.tree_size(Path(active["staging"]))
            elif active["staging"]:
                finishing = True                  # the files have left staging: it is verifying and filing them
        check_error = json.loads(db.kv_get(conn, f"check-error:{model_id}") or "null")
        from .errors import explain
        last_dl = next((j for j in jobs if j["kind"] == "download"), None)
        newest_rev = max((r["downloaded_at"] or "" for r in revs if r["status"] == "present"), default="")
        last_failed = (dict(last_dl, hint=explain(last_dl["message"])) if last_dl is not None and
                       last_dl["status"] == "failed" and (last_dl["updated_at"] or "") >= newest_rev else None)
        is_checking = watchmod.checking(conn, model_id) and m["track"]
        auto_note = (watchmod.why_not_auto(conn, settings, m) if m["auto_update"] and m["track"]
                     and m["upstream_state"] == "update-available" else "")
        renamed = db.kv_get(conn, f"renamed:{model_id}") or ""
        return render(request, "model.html", lock_note=lock, error=error, active=active, got=got, finishing=finishing, fit=fit, fit_all=fit_all, bench=bench, nets=nets, suggested=suggested, use=use, latest=latest,
                      check_error=check_error, renamed=renamed, skipped=watchmod.skipped(conn, model_id),
                      offered=watchmod.offered(conn, m), last_failed=last_failed, auto_note=auto_note,
                      checking=is_checking,
                      size=size, backed=backed, in_colls=in_colls,
                      ollama_targets=settings.ollama_targets, m=m, revs=revs, files=files, aliases=aliases, events=events, jobs=jobs,
                      pickles={r["id"]: quarantinemod.pickle_files(conn, r["id"]) for r in revs}, held=held)

    @app.get("/model/{model_id}/changes", response_class=HTMLResponse)
    def model_changes(request: Request, model_id: int, revision: str = ""):
        m = model_or_404(model_id)
        canned = db.kv_get(conn, f"demo-review:{model_id}")       # the demo library's made-up update
        try:
            if canned and m["upstream_state"] == "update-available" and not revision:
                d = json.loads(canned)
            else:
                d = reviewmod.diff(settings, conn, m, api_factory(), http_factory(), revision)
            error = ""
        except Exception as exc:  # noqa: BLE001 - shown to the user
            d, error = None, f"{exc.__class__.__name__}: {exc}"
        if d and not revision and d["local"] == d["upstream"] and m["upstream_state"] == "update-available":
            # the flag was stale (the newest revision is already here): clear it so Updates stops offering it
            conn.execute("UPDATE models SET upstream_state='ok' WHERE id=?", (model_id,))
        return render(request, "changes.html", m=m, d=d, error=error)

    @app.post("/model/{model_id}/edit")
    async def edit(request: Request, model_id: int):
        old = model_or_404(model_id)
        form = await request.form()
        updates = {k: str(form[k]) for k in EDITABLE if k in form}
        if "name" in updates and not updates["name"].strip():
            raise HTTPException(400, "a model needs a name")
        if updates.get("category") and updates["category"] not in CATEGORIES:
            raise HTTPException(400, "unknown category")
        if updates.get("status") and updates["status"] not in STATUSES:
            raise HTTPException(400, "unknown status")
        if updates.get("status") and updates["status"] != old["status"] and updates["status"] in SYSTEM_STATUSES:
            raise HTTPException(400, f"{updates['status']} is set by the archive itself and can't be chosen here"
                                + (": use Release on the quarantined version instead" if old["status"] == "quarantined" else ""))
        if updates.get("status") and old["status"] == "quarantined" and updates["status"] != "quarantined":
            raise HTTPException(400, "this model's only version is quarantined: use Release on that version instead")
        if updates.get("priority") and updates["priority"] not in PRIORITIES:
            raise HTTPException(400, "unknown priority")
        if updates.get("location") and updates["location"] not in settings.all_locations():
            raise HTTPException(400, "unknown location")
        if updates.get("eval_mode") and updates["eval_mode"] not in EVAL_MODES:
            raise HTTPException(400, "unknown eval mode")
        changed = {k: v for k, v in updates.items() if (old[k] or "") != v}
        if changed:
            conn.execute(f"UPDATE models SET {', '.join(k + '=?' for k in changed)} WHERE id=?", [*changed.values(), model_id])
            db.event(conn, "edited", "; ".join(f"{k}: {_short(old[k])} -> {_short(v)}" for k, v in changed.items()), model_id)
            db.write_manifest(conn, settings.root)
        return back(f"/model/{model_id}")

    @app.post("/model/{model_id}/lock")
    def lock_model(model_id: int, locked: str = Form("1")):
        """Locked: keep this version as it is. No upstream checks, nothing offered as an update."""
        m = model_or_404(model_id)
        want = locked == "1"
        if want == (not m["track"]):                                     # already that way: a repeated click
            return back(f"/model/{model_id}")
        set_lock(m, want)
        return back(f"/model/{model_id}?lock={'locked' if want else 'ask'}")

    def auto_ok(source: str) -> bool:
        return source in watchmod.AUTO_SOURCES

    def update_mode(m) -> str:
        return "locked" if not m["track"] else ("auto" if m["auto_update"] else "ask")

    @app.post("/model/{model_id}/updates")
    def set_updates(model_id: int, mode: str = Form(...)):
        """Updates: ask (listed under Updates), auto (downloaded after each check) or locked (no checks)."""
        m = model_or_404(model_id)
        if mode not in ("ask", "auto", "locked"):
            raise HTTPException(422, "mode must be ask, auto or locked")
        if mode == "auto" and not auto_ok(m["source"]):
            raise HTTPException(422, "only Hugging Face, Civitai and ModelScope models can download new versions "
                                     "automatically")
        db.kv_set(conn, watchmod.hold_key(model_id), "")                 # choosing again clears a license hold
        if mode == update_mode(m):                                       # a repeated click
            return back(f"/model/{model_id}")
        if mode == "locked":
            set_lock(m, True)
        else:
            if not m["track"]:
                set_lock(m, False)
            conn.execute("UPDATE models SET auto_update=? WHERE id=?", (int(mode == "auto"), model_id))
            if mode == "auto":
                db.kv_set(conn, f"skipped:{model_id}", "")           # Auto-update means: take what comes
            db.event(conn, "auto-update-on" if mode == "auto" else "auto-update-off", m["key"], model_id)
            db.write_manifest(conn, settings.root)
        return back(f"/model/{model_id}?lock={mode}")

    def set_lock(m, locked: bool) -> None:
        if locked:
            conn.execute("UPDATE models SET track=0, auto_update=0, upstream_state=CASE WHEN upstream_state IN "
                         "('update-available','check-failed') THEN 'ok' ELSE upstream_state END WHERE id=?", (m["id"],))
        else:
            conn.execute("UPDATE models SET track=1 WHERE id=?", (m["id"],))
            if m["source"] in ("hf", "civitai", "modelscope", "ollama", "url"):
                watchmod.request_check(conn, m["id"])                    # don't wait a week to find out
        db.event(conn, "locked" if locked else "unlocked", m["key"], m["id"])
        db.write_manifest(conn, settings.root)

    @app.post("/model/{model_id}/skip")
    def skip_update(model_id: int, revision: str = Form(""), next: str = Form("")):
        """Stay on the archived revision: this upstream revision isn't offered again; a newer one is."""
        m = model_or_404(model_id)
        waiting = watchmod.offered(conn, m)
        rev = revision.strip() or waiting
        if not rev:
            raise HTTPException(409, "there is no upstream revision to skip")
        db.kv_set(conn, f"skipped:{model_id}", rev)
        if rev == waiting:                     # a stale form (an older revision) must not hide a newer update
            conn.execute("UPDATE models SET upstream_state='ok' WHERE id=? AND track=1 AND "
                         "upstream_state='update-available'", (model_id,))
        db.event(conn, "update-skipped", f"{m['key']}: staying on the archived revision, skipped {rev[:12]}", model_id)
        return back("/updates" if next == "/updates" else f"/model/{model_id}?lock=skipped")

    @app.post("/model/{model_id}/unskip")
    def unskip_update(model_id: int):
        """Undo a dismissed update: the revision is offered again (Update available)."""
        m = model_or_404(model_id)
        rev = watchmod.skipped(conn, model_id)
        db.kv_set(conn, f"skipped:{model_id}", "")
        if rev and m["track"] and rev == watchmod.offered(conn, m):
            conn.execute("UPDATE models SET upstream_state='update-available' WHERE id=? AND upstream_state='ok'",
                         (model_id,))
        db.event(conn, "update-unskipped", f"{m['key']}: {rev[:12]} is offered again", model_id)
        return back(f"/model/{model_id}")

    @app.post("/model/{model_id}/download")
    def download_latest(model_id: int, revision: str = Form(""), next: str = Form("")):
        m = model_or_404(model_id)
        db.kv_set(conn, watchmod.hold_key(model_id), "")                 # downloading by hand clears a license hold
        if m["status"] == "discovered":
            conn.execute("UPDATE models SET status='approved', track=1, auto_update=? WHERE id=?",
                         (int(settings.auto_update_default and auto_ok(m["source"])), model_id))
            db.event(conn, "approved", f"{m['key']}: downloaded from Discovered", model_id)
        here = f"/model/{model_id}"
        if not conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND kind='download' AND status IN "
                            "('queued','running','paused')", (model_id,)).fetchone():   # a second click queues nothing
            queue("download", model_id, revision.strip())
        return back(next if next == here else "/jobs")

    @app.post("/model/{model_id}/dismiss")
    def dismiss(model_id: int):
        m = model_or_404(model_id)
        if m["status"] != "discovered":
            raise HTTPException(400, "only discovered entries can be dismissed")
        if conn.execute("SELECT 1 FROM revisions WHERE model_id=?", (model_id,)).fetchone():
            raise HTTPException(400, "this model has downloaded versions: delete it from its page instead")
        db.kv_set(conn, f"dismissed:{m['key']}", db.now())
        conn.execute("DELETE FROM events WHERE model_id=?", (model_id,))
        conn.execute("DELETE FROM models WHERE id=?", (model_id,))
        return back("/discovered")

    @app.post("/discovered/dismiss-all")
    def dismiss_all():
        """Hide every discovered entry; none is suggested again."""
        rows = conn.execute("SELECT id, key FROM models WHERE status='discovered'").fetchall()
        for r in rows:
            db.kv_set(conn, f"dismissed:{r['key']}", db.now())
            conn.execute("DELETE FROM events WHERE model_id=?", (r["id"],))
            conn.execute("DELETE FROM models WHERE id=?", (r["id"],))
        return back("/discovered")

    @app.post("/model/{model_id}/delete")
    def delete_model(model_id: int):
        model_or_404(model_id)
        try:
            gone = prune.delete_model(settings, conn, model_id)
        except fetch.FetchError as exc:
            return back(f"/model/{model_id}?error={quote(str(exc))}")
        db.write_manifest(conn, settings.root)
        return back("/?" + urlencode({"deleted": f"{gone['name']} deleted, {human(gone['freed'])} freed"}))

    @app.post("/revision/{rev_id}/verify")
    def verify(rev_id: int):
        rev = conn.execute("SELECT * FROM revisions WHERE id=?", (rev_id,)).fetchone()
        if rev is None:
            raise HTTPException(404)
        queue("verify", rev["model_id"], revision_id=rev_id)
        return back("/jobs")

    @app.post("/revision/{rev_id}/pin")
    def pin(rev_id: int):
        rev = conn.execute("SELECT * FROM revisions WHERE id=?", (rev_id,)).fetchone()
        if rev is None:
            raise HTTPException(404)
        conn.execute("UPDATE revisions SET pinned=1-pinned WHERE id=?", (rev_id,))
        db.event(conn, "unpinned" if rev["pinned"] else "pinned", f"{rev['path']}", rev["model_id"])
        db.write_manifest(conn, settings.root)
        return back(f"/model/{rev['model_id']}")

    def rev_job(rev_id: int, kind: str, params: dict | None = None) -> int:
        rev = conn.execute("SELECT * FROM revisions WHERE id=?", (rev_id,)).fetchone()
        if rev is None:
            raise HTTPException(404)
        return queue(kind, rev["model_id"], revision_id=rev_id, params=params)

    @app.post("/revision/{rev_id}/release")
    def release_rev(rev_id: int):
        rev = conn.execute("SELECT * FROM revisions WHERE id=?", (rev_id,)).fetchone()
        if rev is None:
            raise HTTPException(404)
        if not rev["quarantined"] or rev["status"] != "present":
            raise HTTPException(400, "only a downloaded, quarantined version can be released")
        rev_job(rev_id, "release")
        return back("/jobs")

    @app.post("/revision/{rev_id}/quarantine")
    def quarantine_rev(rev_id: int):
        rev = conn.execute("SELECT * FROM revisions WHERE id=?", (rev_id,)).fetchone()
        if rev is None:
            raise HTTPException(404)
        if rev["quarantined"] or rev["status"] != "present":
            raise HTTPException(400, "only a downloaded version that is not quarantined can be quarantined")
        rev_job(rev_id, "quarantine")
        return back("/jobs")

    @app.post("/revision/{rev_id}/move")
    def move_rev(rev_id: int, location: str = Form(...)):
        if location not in settings.all_locations():
            raise HTTPException(400, "unknown location")
        rev_job(rev_id, "move", {"location": location})
        return back("/jobs")

    @app.post("/revision/{rev_id}/backup")
    def backup_rev(rev_id: int):
        if not settings.s3_url:
            raise HTTPException(400, "S3 is not configured")
        rev_job(rev_id, "backup")
        return back("/jobs")

    @app.post("/revision/{rev_id}/restore")
    def restore_rev(rev_id: int):
        rev_job(rev_id, "restore")
        return back("/jobs")

    @app.post("/alias")
    def set_alias(name: str = Form(...), profile: str = Form("default"), revision_id: int = Form(...),
                  next: str = Form("")):  # noqa: A002 - form field name
        rev = conn.execute("SELECT * FROM revisions WHERE id=? AND status='present'", (revision_id,)).fetchone()
        name, profile = name.strip().lower(), (profile.strip().lower() or "default")
        problem = ""
        if rev is None or not name:
            problem = "an alias needs a name and a downloaded model"
        elif rev["quarantined"]:
            problem = "this version is quarantined (pickle files can run code when loaded): release it first"
        else:
            problem = serve.alias_problem(conn, name, profile)
        if problem:
            if next == "/aliases" or re.fullmatch(r"/model/\d+", next):
                return back(f"{next}?error={quote(problem)}")
            raise HTTPException(400, problem)
        conn.execute("INSERT INTO aliases(name, profile, revision_id, updated_at) VALUES (?,?,?,?) "
                     "ON CONFLICT(name, profile) DO UPDATE SET revision_id=excluded.revision_id, updated_at=excluded.updated_at",
                     (name, profile, revision_id, db.now()))
        db.event(conn, "alias", f"{name} [{profile}] -> {rev['path']}", rev["model_id"])
        db.write_manifest(conn, settings.root)
        return back("/aliases" if next == "/aliases" else f"/model/{rev['model_id']}")

    @app.post("/revision/{rev_id}/ollama")
    def push_to_ollama(request: Request, rev_id: int, target: str = Form(...), name: str = Form(...),
                       projector: str = Form("")):
        rev = conn.execute("SELECT r.*, m.category FROM revisions r JOIN models m ON m.id=r.model_id "
                           "WHERE r.id=? AND r.status='present'", (rev_id,)).fetchone()
        if rev is None:
            raise HTTPException(404)
        if rev["quarantined"]:
            raise HTTPException(400, "this version is quarantined (pickle files can run code when loaded): release it first")
        if target not in settings.ollama_targets:      # only configured servers: the form can't point us anywhere else
            raise HTTPException(400, "unknown Ollama target")
        name = name.strip().lower()
        if not ollamamod.valid_name(name):
            raise HTTPException(400, "not a valid Ollama model name")
        info = network_info(request, rev, rev["category"])
        if not info["ollama_ok"]:
            raise HTTPException(400, "Ollama needs a single-file GGUF (this revision has none, or it is split into shards)")
        files = [info["main"]] + ([info["projector"]] if projector and info["projector"] else [])
        queue("ollama-push", rev["model_id"], revision_id=rev_id,
              params={"target": target, "name": name, "files": files})
        return back("/jobs")

    @app.get("/dl/{alias}")
    def dl_alias(alias: str, profile: str = "default"):
        """Stable URL for an alias' main file: point llama.cpp, scripts or other tools here; retarget the alias to upgrade them."""
        rev = serve.resolve_alias(conn, alias, profile)
        if rev is None:
            raise HTTPException(404, "no such alias")
        main = serve.primary_file(rev["category"], serve.revision_files(conn, rev["id"]))
        if main is None:
            raise HTTPException(404, "alias revision has no weight file")
        return RedirectResponse(f"/files/{rev['id']}/{quote(main)}", status_code=307)

    @app.get("/dl/{alias}/{relpath:path}")
    def dl_alias_file(alias: str, relpath: str, profile: str = "default"):
        rev = serve.resolve_alias(conn, alias, profile)
        if rev is None:
            raise HTTPException(404, "no such alias")
        return RedirectResponse(f"/files/{rev['id']}/{quote(relpath)}", status_code=307)

    app.include_router(collmod.router(conn, lambda: db.write_manifest(conn, settings.root)))
    app.include_router(exploremod.router(conn, settings, render, runner_for, api_factory, http_factory))
    app.include_router(hfapi.router(conn, settings))
    app.include_router(registrymod.router(conn, settings))

    def use_info(base: str, model: str) -> dict:
        """How to load a model in each harness. `model` is an alias (best-coding, best-coding@laptop) or a repo id.
        Every command pulls from this archive, never from the internet. Raises LookupError."""
        profile, is_alias = "", False
        if "/" in model:
            repo, revision = model, "main"
            m = conn.execute("SELECT * FROM models WHERE lower(repo_id)=lower(?)", (repo,)).fetchone()
            rev = conn.execute("SELECT * FROM revisions WHERE model_id=? AND status='present' AND NOT quarantined "
                               "ORDER BY downloaded_at DESC, id DESC "
                               "LIMIT 1", (m["id"],)).fetchone() if m else None
            category = m["category"] if m else ""
            repo = m["repo_id"] if m else repo
        else:
            alias, _, profile = model.partition("@")
            is_alias = True
            rev = serve.resolve_alias(conn, alias, profile or "default")
            repo, revision = f"{hfapi.ALIAS_ORG}/{alias.lower()}", (profile or "main")
            m = conn.execute("SELECT * FROM models WHERE id=?", (rev["model_id"],)).fetchone() if rev else None
            category = rev["category"] if rev else ""
        if rev is None or m is None:
            raise LookupError(f"no model or alias {model!r} in the archive")
        files = serve.revision_files(conn, rev["id"])
        main = serve.primary_file(category, files)
        proj = serve.projector_file(files) if category.startswith("llm") else None
        gguf = bool(main and main.lower().endswith(".gguf"))
        rev_flag = "" if revision == "main" else f" --revision {revision}"
        hf = f"{base}/hf"
        quant = ""
        if gguf:
            q = re.search(r"(?i)(UD-)?(I?Q\d[\w]*?|BF16|F16|F32|MXFP4)(?=[-.])", PurePosixPath(main).name)
            quant = q.group(0) if q else ""
        furl = lambda rel: f"{base}/files/{rev['id']}/{quote(rel)}"  # noqa: E731
        url = furl(main) if main else ""
        hf_shaped = is_alias or (m["source"] != "ollama" and bool(sources.HF_ID.match(repo)))   # served by /hf
        lms_dir = repo if hf_shaped else f"{m['source']}/{re.sub(r'[^A-Za-z0-9._-]+', '-', m['name'])}"
        direct = f"llama-server -mu {url}" + (f" --mmproj-url {furl(proj)}" if proj else "")
        use: dict[str, dict] = {}
        if hf_shaped:
            use["huggingface_hub"] = {"command": f"HF_ENDPOINT={hf} hf download {repo}{rev_flag}",
                                      "notes": "Any tool built on huggingface_hub honours HF_ENDPOINT."}
        use["curl"] = {"command": f"curl -LO {url}" if url else "", "notes": "Resumable (HTTP ranges)."}
        if gguf:
            if hf_shaped:
                use["llama.cpp"] = {"command": f"MODEL_ENDPOINT={hf}/ llama-server -hf {repo}{':' + quant if quant else ''}",
                                    "alt": direct, "notes": "-hf also fetches the vision projector. Split GGUFs: use -hf."}
            else:
                use["llama.cpp"] = {"command": direct, "notes": ""}
            use["lm-studio"] = {"command": f"curl -L --create-dirs -o ~/.lmstudio/models/{lms_dir}/{PurePosixPath(main).name} {url}",
                                "notes": "LM Studio picks up GGUFs under ~/.lmstudio/models/<publisher>/<repo>/."}
            if not serve.is_sharded(main) and (hf_shaped or m["source"] == "ollama"):
                host = ollama_host(base)
                insecure = " --insecure" if base.startswith("http://") else ""
                if is_alias:
                    ref = f"{host}/library/{repo.split('/', 1)[1]}" + (f":{profile.lower()}" if profile else "")
                elif m["source"] == "ollama":
                    ref = f"{host}/ollama/{repo.removeprefix('library/')}"
                else:
                    ref = f"{host}/{repo}" + (f":{quant}" if quant else "")
                manifest, notes = registrymod.manifest_for(conn, settings.rev_dir(rev), rev, main, proj)
                if m["source"] == "ollama":
                    notes = {**notes, "recipe": "the original Ollama library", "architecture": "this model"}
                chat = (f"Chat template: the {notes['recipe']} recipe for {notes['architecture']}." if notes["recipe"] else
                        "Runs with Ollama's default chat template.")
                use["ollama"] = {"command": f"ollama pull{insecure} {ref}", "notes": chat,
                                 "push_targets": list(settings.ollama_targets)}
                if not notes["recipe"]:          # for agents: how the archive learns a template for this architecture
                    use["ollama"]["recipe_hint"] = (f"No Ollama recipe for {notes['architecture'] or 'this architecture'} "
                                                    "yet. Push it to an Ollama once (push_to_ollama) and the archive learns one.")
        elif hf_shaped and main and main.endswith(".safetensors") and category.startswith("llm"):
            use["vllm"] = {"command": f"HF_ENDPOINT={hf} vllm serve {repo}{rev_flag}", "notes": ""}
            use["transformers"] = {"command": f"HF_ENDPOINT={hf} python -c \"from transformers import AutoModelForCausalLM; "
                                              f"AutoModelForCausalLM.from_pretrained('{repo}')\"", "notes": ""}
        here = here_paths(rev)
        if here and main:
            p = lambda rel: shlex.quote(f"{here}/{rel}")  # noqa: E731
            if gguf:
                cmds = [f"llama-server -m {p(main)}" + (f" --mmproj {p(proj)}" if proj else "")]
                notes = ("Straight from the archive folder: no download, no second copy. llama-swap and LM Studio "
                         f"(link the file into ~/.lmstudio/models/) can use the same path. Ollama copies the weights into its "
                         f"own store: printf 'FROM %s\\n' {p(main)} > Modelfile && ollama create {m['name'].lower()} -f Modelfile")
            elif main.endswith(".safetensors") and category.startswith("llm"):
                cmds = [f"HF_HUB_OFFLINE=1 vllm serve {shlex.quote(here)}"]
                notes = "The revision folder is a complete Hugging Face snapshot; transformers loads it the same way."
            else:
                cmds = [p(main)]
                notes = ("The file on this computer. ComfyUI can use every image and video model in place: see "
                         "Connect > ComfyUI.") if category.startswith(("image", "video")) else "The file on this computer."
            use["local"] = {"command": cmds[0], "notes": notes}
        return {"model": m["name"], "repo": repo, "revision": rev["revision"], "category": category, "main_file": main,
                "projector": proj, "url": url, "hf_endpoint": hf, "use": use}

    def here_paths(rev) -> str:
        """The revision's folder as the host sees it, when ModelLocker shares the computer with the tools."""
        if not settings.host_library or not re.match(r"^(/|[A-Za-z]:[\\/])", settings.host_library):
            return ""                      # unset, or relative (./library): no usable path to show
        d = settings.rev_dir(rev)
        try:
            rel = d.relative_to(settings.root)
        except ValueError:
            return ""                      # another storage location: its host path isn't known
        return f"{settings.host_library}/{rel.as_posix()}"

    @app.get("/connect", response_class=HTMLResponse)
    def connect_page(request: Request, shown: str = "", key_error: str = "", source_msg: str = ""):
        base = base_url(request)
        new_key = new_key_name = ""
        if re.fullmatch(r"[A-Za-z0-9_-]{16,64}", shown):           # a key just created: shown once, then forgotten
            got = db.kv_get(conn, f"newkey:{shown}")
            conn.execute("DELETE FROM kv WHERE k=?", (f"newkey:{shown}",))
            if got:
                new_key_name, new_key = json.loads(got)
        example = None                   # the newest archived GGUF, so the commands below run as they are
        for row in conn.execute("SELECT m.repo_id FROM models m JOIN revisions r ON r.model_id=m.id "
                                "WHERE r.status='present' AND NOT r.quarantined AND m.source='hf' ORDER BY r.downloaded_at DESC, r.id DESC LIMIT 20"):
            try:
                u = use_info(base, row["repo_id"])
            except LookupError:
                continue
            if "ollama" in u["use"] and "llama.cpp" in u["use"]:
                example = {"name": u["model"], "ollama": u["use"]["ollama"]["command"],
                           "llamacpp": u["use"]["llama.cpp"]["command"]}
                break
        host_only = (urlparse(base).hostname or "") in ("localhost", "127.0.0.1", "::1")
        keys = conn.execute("SELECT * FROM api_keys ORDER BY revoked_at IS NOT NULL, id DESC").fetchall()
        log = conn.execute("SELECT l.*, k.name AS key FROM api_log l LEFT JOIN api_keys k ON k.id=l.key_id "
                           "ORDER BY l.id DESC LIMIT 25").fetchall()
        learned = {r["architecture"]: dict(r) for r in conn.execute("SELECT * FROM ollama_recipes")}
        for arch, rec in registrymod.BUILTIN.items():
            learned.setdefault(arch, {"architecture": arch, "renderer": rec["renderer"], "parser": rec["parser"],
                                      "template": rec["template"], "params": json.dumps(rec["params"]), "source": "built in"})
        # fill the commands in with the reader's own alias (best-coding if there is one) and a machine it has a pick for
        aliases = [r[0] for r in conn.execute("SELECT DISTINCT name FROM aliases ORDER BY name")]
        alias = "best-coding" if "best-coding" in aliases else (aliases[0] if aliases else "<alias>")
        pick = conn.execute("SELECT profile FROM aliases WHERE name=? AND profile!='default' ORDER BY profile LIMIT 1",
                            (alias,)).fetchone()
        return render(request, "connect.html", base=base, host=ollama_host(base),
                      aliases=aliases, alias=alias, machine=pick[0] if pick else "",
                      library_path=settings.host_library if settings.host_library.startswith("/") else "/mnt/library",
                      insecure=" --insecure" if base.startswith("http://") else "", keys=keys, log=log,
                      recipes=sorted(learned.values(), key=lambda r: r["architecture"]), anon=settings.anon_scopes,
                      ollama_targets=list(settings.ollama_targets), new_key=new_key, new_key_name=new_key_name,
                      key_error=key_error, example=example, host_only=host_only,
                      comfy=comfy_context(base), sources=sourcekeys.status(conn, settings), source_msg=source_msg,
                      runner_machines=[r for r in machinesmod.all_machines(conn) if r["runner_url"]])

    @app.post("/connect/sources")
    def save_source(name: str = Form(...), value: str = Form(""), action: str = Form("save")):
        try:
            if action == "test":
                http = http_factory()
                r = sourcekeys.test(settings, http, name) if http is not None else {"ok": None, "detail": "offline"}
                msg = r["detail"]
            else:
                sourcekeys.save(conn, settings, name, "" if action == "clear" else value)
                msg = f"{sourcekeys.SOURCES[name]['label']} token {'removed' if action == 'clear' else 'saved'}"
        except Exception as exc:  # noqa: BLE001 - shown to the user
            msg = str(exc)
        return back("/connect?source_msg=" + quote(msg) + "#sources")

    def server_status() -> dict:
        usage = prune.usage(conn, settings)
        jobs = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
        n_models = conn.execute("SELECT COUNT(*) FROM models WHERE status!='discovered'").fetchone()[0]
        machines = machinesmod.all_machines(conn)
        keys = conn.execute("SELECT COUNT(*) FROM api_keys WHERE revoked_at IS NULL").fetchone()[0]
        todo = []
        if all(r["source"] == "settings" for r in machines):
            todo.append("Describe the computers that run models (list_machines; the Machines page or /machines/report.sh)")
        if not n_models:
            todo.append("Add models (search_huggingface + add_model, or the starter list at /starter)")
        if not settings.hf_token:
            todo.append("Optional: a Hugging Face token for gated models (set_source_key)")
        if not settings.password_hash:
            todo.append("Optional: sign-in for the web UI (MODELLOCKER_PASSWORD_HASH) if others can reach it")
        return {"version": selfupdate.status(conn, settings.update_check), "models": n_models,
                "storage": {"used_gb": round((usage["used"] or 0) / 1e9, 1), "cap_gb": round((usage["cap"] or 0) / 1e9, 1)},
                "jobs": jobs, "machines": [r["name"] for r in machines], "api_keys": keys,
                "sources": sourcekeys.status(conn, settings), "sign_in": bool(settings.password_hash),
                "setup_todo": todo}

    @app.get("/api/status")
    def api_status():
        return server_status()

    def comfy_context(base: str) -> dict:
        items = comfymod.entries(conn)
        colls = [c for c in conn.execute("SELECT slug, name FROM collections ORDER BY name").fetchall()
                 if comfymod.entries(conn, c["slug"])]
        return {"count": len(items), "bytes": sum(e["size"] for e in items),
                "folders": sorted({e["folder"] for e in items}) or ["checkpoints", "diffusion_models", "loras", "vae"],
                "collections": colls, "view": str(settings.root / "views" / "comfyui"),
                "sync": f'python -c "import urllib.request as u; exec(u.urlopen(\'{base}/comfyui/sync.py\').read())"'}

    @app.post("/connect/keys", response_class=HTMLResponse)
    async def connect_create_key(request: Request):
        form = await request.form()
        name = str(form.get("name") or "").strip()
        scopes = [str(s) for s in form.getlist("scopes")]
        problem = ""
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", name):
            problem = "Key names use letters, digits, dots, dashes and underscores (up to 40)"
        elif conn.execute("SELECT 1 FROM api_keys WHERE name=? AND revoked_at IS NULL", (name,)).fetchone():
            problem = f"There is already a key called {name}: pick another name, or revoke that one first"
        elif not scopes:
            problem = "Tick at least one thing the key can do"
        if problem:
            return back(f"/connect?key_error={quote(problem)}#keys")
        try:
            key = agentmod.create_key(conn, name, scopes)
        except ValueError as exc:
            return back(f"/connect?key_error={quote(str(exc))}#keys")
        # The key never goes in a URL: a one-time ticket does, so a refresh can't make a second key.
        ticket = secrets.token_urlsafe(18)
        db.kv_set(conn, f"newkey:{ticket}", json.dumps([name, key]))
        return back(f"/connect?shown={ticket}")

    @app.post("/connect/keys/{key_id}/remove")
    def connect_remove_key(key_id: int):
        # only a revoked key can go: it no longer works, so nothing depends on it. Its calls stay in the agent log.
        conn.execute("DELETE FROM api_keys WHERE id=? AND revoked_at IS NOT NULL", (key_id,))
        return back("/connect#keys")

    @app.post("/connect/keys/{key_id}/revoke")
    def connect_revoke_key(key_id: int):
        conn.execute("UPDATE api_keys SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (db.now(), key_id))
        return back("/connect")

    @app.get("/api/use")
    def api_use(request: Request, model: str):
        try:
            return use_info(base_url(request), model)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    def agent_add(args: dict, base: str) -> dict:
        source = str(args.get("source") or "").strip()
        src = sources.parse(source)
        category = str(args.get("category") or "")
        if not category:
            category = "other"
            if src.source == "hf":
                try:
                    category = exploremod.guess_category(src.repo_id, *_hf_tags(src.repo_id))
                except Exception:  # noqa: BLE001 - offline: fall back
                    pass
        files = [str(f) for f in (args.get("files") or [])]
        mid = add_model(source, category, ", ".join(files), notes=str(args.get("notes") or ""),  # noqa: E501
                        revision=str(args.get("revision") or "").strip(), lock=bool(args.get("lock")),
                        auto_update=None if args.get("auto_update") is None
                        else args.get("auto_update") not in (False, "false", 0, "0"))
        job = conn.execute("SELECT id FROM jobs WHERE model_id=? ORDER BY id DESC LIMIT 1", (mid,)).fetchone()
        row = conn.execute("SELECT track, auto_update FROM models WHERE id=?", (mid,)).fetchone()
        return {"model_id": mid, "category": category, "job_id": job["id"] if job else None,
                "updates": "locked" if not row["track"] else ("auto" if row["auto_update"] else "ask")}

    def _hf_tags(repo: str) -> tuple[str, list]:
        info = api_factory().model_info(repo, token=settings.hf_token)
        return getattr(info, "pipeline_tag", "") or "", list(getattr(info, "tags", None) or [])

    def agent_status(a, b):
        if a.get("check_now") and settings.update_check:
            http = http_factory()
            if http is not None:
                selfupdate.check(conn, http)
        return server_status()

    agent_extra: dict[str, Callable] = {
        "server_status": agent_status,
        "list_sources": lambda a, b: sourcekeys.status(conn, settings),
        "set_source_key": lambda a, b: (sourcekeys.save(conn, settings, str(a.get("source") or ""), str(a.get("token") or "")),
                                        [s for s in sourcekeys.status(conn, settings) if s["name"] == a.get("source")][0])[1],
        "test_source_key": lambda a, b: sourcekeys.test(settings, http_factory(), str(a.get("source") or "")),
        "list_settings": lambda a, b: {"settings": [{"env": r["f"].env, "label": r["f"].label, "section": r["f"].section,
                                         "value": appsettings.masked(r["f"], r["value"]), "default": r["default"], "locked": r["locked"],
                                         "help": r["f"].help} for r in appsettings.rows(settings)]},
        "set_settings": lambda a, b: set_settings(a.get("values") or {}),
        "search_huggingface": lambda a, b: [h.__dict__ for h in exploremod.search(
            conn, api_factory(), str(a.get("query") or ""), str(a.get("sort") or "trending"), bool(a.get("gguf_only")),
            limit=25, token=settings.hf_token)],
        "inspect_huggingface_repo": lambda a, b: _inspect(str(a.get("repo") or ""), str(a.get("peek_file") or "")),
        "add_model": agent_add,
        "scan_imports": lambda a, b: {"folders": [str(d) for d in settings.import_dirs],
                                      "candidates": [c.public() for c in importmod.scan(conn, settings.import_dirs)]},
        "import_models": agent_import,
        "list_collections": lambda a, b: [{"slug": c["slug"], "name": c["name"], "notes": c["notes"], "models": [
            r[0] for r in conn.execute("SELECT m.repo_id FROM collection_models cm JOIN models m ON m.id=cm.model_id "
                                       "WHERE cm.collection_id=? ORDER BY m.repo_id", (c["id"],))]}
            for c in conn.execute("SELECT * FROM collections ORDER BY name")],
        "add_to_collection": lambda a, b: agent_collect(a, b),
        "move_revision": lambda a, b: agent_rev_job(a, "move"),
        "backup_revision": lambda a, b: agent_rev_job(a, "backup"),
        "restore_revision": lambda a, b: agent_rev_job(a, "restore"),
        "set_alias_policy": lambda a, b: agent_policy(a),
        "control_job": lambda a, b: {"job_id": int(a["job_id"]), "result": job_set_control(int(a["job_id"]), str(a.get("action")))
                                     if str(a.get("action")) in ("pause", "cancel") else
                                     (retry(int(a["job_id"])) and "queued")},
        "review_update": lambda a, b: reviewmod.diff(settings, conn, agentmod_model(a.get("model")), api_factory(),
                                                     http_factory(), str(a.get("revision") or "")),
    }

    def _inspect(repo: str, peek_file: str) -> dict:
        d = exploremod.repo_detail(conn, api_factory(), repo, runner_for(), settings.hf_token)
        if peek_file:
            d["peek"] = exploremod.peek(conn, http_factory(), d["repo"], d["sha"], peek_file, settings.hf_token)
        return d

    def agent_policy(a: dict) -> dict:
        name, _, profile = str(a.get("alias") or "").partition("@")
        policymod.set_policy(conn, name, profile or "default", str(a.get("mode") or "notify"), str(a.get("follow") or "model"),
                             str(a.get("metric") or ""), str(a.get("category") or ""), float(a.get("min_gain") or 0),
                             str(a.get("fit") or "gpu"), float(a.get("soak_hours") if a.get("soak_hours") is not None else 24))
        return {"alias": name, "profile": profile or "default", "changes": policymod.evaluate(conn, settings)}

    def agent_collect(args: dict, base: str) -> dict:
        m = agentmod_model(args.get("model"))
        cid = collmod.get_or_create(conn, str(args.get("collection") or ""), str(args.get("notes") or ""))
        collmod.add(conn, cid, m["id"])
        db.write_manifest(conn, settings.root)
        return {"collection": conn.execute("SELECT slug FROM collections WHERE id=?", (cid,)).fetchone()[0], "model": m["repo_id"]}

    def agent_rev_job(args: dict, kind: str) -> dict:
        params = None
        if kind == "move":
            loc = str(args.get("location") or "")
            if loc not in settings.all_locations():
                raise ValueError(f"unknown location; configured: {', '.join(settings.all_locations())}")
            params = {"location": loc}
        if kind == "backup" and not settings.s3_url:
            raise ValueError("S3 is not configured (MODELLOCKER_S3_URL)")
        try:
            return {"job_id": rev_job(int(args["revision_id"]), kind, params)}
        except HTTPException as exc:
            raise ValueError("no such revision") from exc

    def agentmod_model(ref):
        m = conn.execute("SELECT * FROM models WHERE id=? OR lower(repo_id)=lower(?) OR key=?",
                         (int(ref) if str(ref).isdigit() else -1, str(ref), str(ref))).fetchone()
        if m is None:
            raise ValueError(f"no model {ref!r} in the archive")
        return m

    def agent_delete(rev_id: int, confirm: str) -> None:
        prune.delete_revision(settings, conn, rev_id, confirm.strip())
        db.write_manifest(conn, settings.root)

    from . import gateway

    def gateway_ok(request: Request) -> bool:
        got = agentmod.authenticate(conn, request.headers.get("authorization"), settings.anon_scopes)
        return bool(got and "read" in got[1])

    app.include_router(gateway.router(conn, settings, base_url, gateway_ok, gateway_client))
    app.include_router(agentmod.router(agentmod.Ctx(
        conn=conn, settings=settings, queue=queue, use_info=use_info, fit=model_fit,
        scores=lambda m, fit: model_bench(m, fit, benchmod.by_key(conn).get(m["key"])),
        delete_revision=agent_delete, extra=agent_extra), base_url))

    def api_model(m) -> dict:
        md = db.export_model(conn, m)
        present = [r for r in md["revisions"] if r["status"] == "present"]
        md.update({"repo": m["repo_id"], "url": f"/model/{m['id']}",
                   "updates": "locked" if not m["track"] else ("auto" if m["auto_update"] else "ask"),
                   "quarantined": bool(present) and all(r["quarantined"] for r in present),
                   "size": sum(r["size"] or 0 for r in present)})
        for r in md["revisions"]:
            r["quarantined"] = bool(r["quarantined"])
            r["file_url"] = None if r["quarantined"] or r["status"] != "present" else f"/files/{r['id']}/"
        return md

    @app.get("/api/models")
    def api_models(repo: str = "", source: str = "", status: str = "", category: str = "", quarantined: str = ""):
        """Archived models as JSON, filtered. repo matches case-insensitively; one repo can exist from two sources."""
        sql, args = "SELECT * FROM models WHERE 1=1", []
        if repo:
            sql, args = sql + " AND lower(repo_id)=lower(?)", args + [repo.strip()]
        if source:
            sql, args = sql + " AND source=?", args + [source]
        if status:
            sql, args = sql + " AND status=?", args + [status]
        if category:
            sql, args = sql + " AND (category=? OR category LIKE ?)", args + [category, category.rstrip("/") + "/%"]
        rows = [api_model(m) for m in conn.execute(sql + " ORDER BY id", args)]
        if quarantined in ("1", "true", "0", "false"):
            rows = [r for r in rows if r["quarantined"] == (quarantined in ("1", "true"))]
        return {"models": rows}

    @app.get("/api/models/{model_id}")
    def api_model_one(model_id: int):
        m = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if m is None:
            return JSONResponse({"error": f"no model {model_id}"}, status_code=404)
        return api_model(m)

    @app.post("/api/models")
    async def api_models_add(request: Request):
        """Add a model from a script: JSON only (so a web page can't send it as a form), and a key with the queue
        scope, or a signed-in browser."""
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"error": "send JSON with Content-Type: application/json"}, status_code=415)
        signed_in = authmod.valid_session(conn, request.cookies.get(authmod.COOKIE))
        got = agentmod.authenticate(conn, request.headers.get("authorization"), settings.anon_scopes)
        if not signed_in and not (got and "queue" in got[1]):
            return JSONResponse({"error": "adding a model needs an API key with the queue scope: "
                                          "send Authorization: Bearer ak_..."}, status_code=401 if got is None else 403)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("send a JSON object")
            out = agent_add(body, base_url(request))
        except (ValueError, KeyError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({**out, "url": f"/model/{out['model_id']}"}, status_code=201)

    @app.get("/api/aliases")
    def api_aliases(request: Request):
        out = []
        for a in conn.execute("SELECT a.name, a.profile, a.updated_at, r.id AS rev_id, r.revision, r.path, m.key, m.name AS model, "
                              "m.category FROM aliases a JOIN revisions r ON r.id=a.revision_id JOIN models m ON m.id=r.model_id "
                              "WHERE r.status='present' AND NOT r.quarantined ORDER BY a.name, a.profile"):
            info = network_info(request, {"id": a["rev_id"]}, a["category"])
            q = "" if a["profile"] == "default" else f"?profile={quote(a['profile'])}"
            sha = conn.execute("SELECT sha256, size FROM files WHERE revision_id=? AND relpath=?",
                               (a["rev_id"], info["main"])).fetchone() if info["main"] else None
            out.append({"alias": a["name"], "profile": a["profile"], "model": a["model"], "key": a["key"],
                        "revision": a["revision"], "path": a["path"], "file": info["main"],
                        "sha256": sha["sha256"] if sha else None, "size": sha["size"] if sha else None,
                        "url": f"{base_url(request)}/dl/{quote(a['name'])}{q}", "file_url": info["url"],
                        "projector_url": info["projector_url"] or None, "updated_at": a["updated_at"]})
        return JSONResponse(out)

    @app.post("/alias/delete")
    def delete_alias(name: str = Form(...), profile: str = Form(...)):
        row = conn.execute("SELECT r.model_id FROM aliases a JOIN revisions r ON r.id=a.revision_id "
                           "WHERE a.name=? AND a.profile=?", (name, profile)).fetchone()
        conn.execute("DELETE FROM aliases WHERE name=? AND profile=?", (name, profile))
        if row:
            db.event(conn, "alias-removed", f"{name} [{profile}]", row["model_id"])
        db.write_manifest(conn, settings.root)
        return back("/aliases")

    @app.get("/aliases", response_class=HTMLResponse)
    def aliases_page(request: Request, error: str = ""):
        base = base_url(request)
        rows = conn.execute("SELECT a.*, r.path, r.revision, m.id AS model_id, m.name AS model_name FROM aliases a "
                            "JOIN revisions r ON r.id=a.revision_id JOIN models m ON m.id=r.model_id "
                            "ORDER BY a.name, a.profile").fetchall()
        pols = {(p["name"], p["profile"]): p for p in conn.execute("SELECT * FROM alias_policies")}
        metrics = [r[0] for r in conn.execute("SELECT name FROM benchmarks GROUP BY lower(name) ORDER BY COUNT(*) DESC LIMIT 40")]
        dm = machinesmod.default(conn)
        latest = conn.execute(
            "SELECT r.id, m.name, m.category, r.revision FROM revisions r JOIN models m ON m.id=r.model_id "
            "WHERE r.status='present' AND NOT r.quarantined AND r.id = (SELECT MAX(r2.id) FROM revisions r2 "
            "WHERE r2.model_id=r.model_id AND r2.status='present' AND NOT r2.quarantined) ORDER BY m.category, lower(m.name)").fetchall()
        return render(request, "aliases.html", rows=rows, base=base, pols=pols, metrics=metrics, error=error,
                      latest=latest, machines=machinesmod.all_machines(conn),
                      host=ollama_host(base), insecure=" --insecure" if base.startswith("http://") else "",
                      default_machine=dm["name"] if dm else "default")

    @app.post("/alias/policy")
    def alias_policy(name: str = Form(...), profile: str = Form("default"), mode: str = Form("manual"),
                     follow: str = Form("model"), metric: str = Form(""), category: str = Form(""),
                     min_gain: float = Form(0), fit: str = Form("gpu"), soak_hours: float = Form(24)):
        try:
            policymod.set_policy(conn, name, profile, mode, follow, metric, category, min_gain, fit, soak_hours)
        except ValueError as exc:
            return back(f"/aliases?error={quote(str(exc))}")
        policymod.evaluate(conn, settings)
        db.write_manifest(conn, settings.root)
        return back("/aliases")

    @app.post("/alias/rollback")
    def alias_rollback(name: str = Form(...), profile: str = Form("default")):
        try:
            policymod.rollback(conn, settings, name, profile)
        except ValueError as exc:
            return back(f"/aliases?error={quote(str(exc))}")
        return back("/aliases")

    # --- machines: the computers that run the models -------------------------------------------------------------

    @app.get("/machines", response_class=HTMLResponse)
    def machines_page(request: Request, error: str = "", edit: str = ""):
        rows = machinesmod.all_machines(conn)
        used = {r["profile"]: r["n"] for r in conn.execute("SELECT profile, COUNT(*) AS n FROM aliases GROUP BY profile")}
        counts, hw = {}, {}
        everything = conn.execute("SELECT * FROM models WHERE status!='discovered'").fetchall()
        for mc in rows:
            r = machinesmod.runner(mc)
            levels = [model_fit(m, r)["level"] for m in everything]
            counts[mc["name"]] = {"gpu": levels.count("gpu"), "offload": levels.count("offload"),
                                  "no": levels.count("no"), "total": len(levels)}
            bw, how = machinesmod.ram_speed(mc)
            hw[mc["name"]] = {"cards": machinesmod.gpu_list(mc), "gpu_total": sum(g.vram_gb for g in r.cards()),
                              "spill": r.spill_gb,
                              "ram_label": "shared with the GPU" if mc["unified"] else
                                           (f"~{bw:.0f} GB/s" + (", assumed" if how.startswith("assumed") else ""))}
        return render(request, "machines.html", rows=rows, used=used, counts=counts, hw=hw, base=base_url(request),
                      error=error, edit=edit, AUTH_REQUIRED=bool(settings.password_hash),
                      known_gpus=fitmod.KNOWN_GPUS, ram_kinds=fitmod.RAM_KINDS, reserve=fitmod.OS_RESERVE_GB)

    @app.post("/machines/save")
    async def machines_save(request: Request):
        form = await request.form()
        names, mems = form.getlist("gpu_name"), form.getlist("gpu_vram")
        gpus = [{"name": n, "vram_gb": v} for n, v in zip(names, mems)]
        unified = bool(form.get("unified"))
        rename_from = str(form.get("rename_from") or "")
        new_name = str(form.get("name") or "").strip().lower()
        if not rename_from and machinesmod.by_name(conn, new_name):     # "Add a machine" never overwrites one
            return back(f"/machines?error={quote(f'there is already a machine called {new_name}: use its Edit button to change it')}")
        placeholder_only = all(r["source"] == "settings" for r in machinesmod.all_machines(conn))
        try:
            if unified:
                ram = float(form.get("ram_gb") or 0)
                gpus = [{"name": (names[0] if names else "") or "Apple silicon", "vram_gb": round(ram * 0.75, 1)}]
            machinesmod.save(conn, str(form.get("name") or ""), 0, form.get("ram_gb") or 0, unified=unified,
                             rename_from=rename_from, gpus=gpus,
                             ram_kind=str(form.get("ram_kind") or ""), local=bool(form.get("local")),
                             runner_url=str(form.get("runner_url") or ""))
        except ValueError as exc:
            return back(f"/machines?error={quote(str(exc))}")
        resp = back("/machines")
        saved = machinesmod.by_name(conn, new_name)
        if placeholder_only and not rename_from and saved is not None:
            # the first real computer replaces the made-up one as the default, and this browser shows its fit marks
            machinesmod.set_default(conn, saved["name"])
            resp.set_cookie(machinesmod.COOKIE, saved["name"], max_age=365 * 86400, samesite="lax")
        db.write_manifest(conn, settings.root)
        return resp

    @app.post("/machines/default")
    def machines_default(name: str = Form(...)):
        try:
            machinesmod.set_default(conn, name)
        except ValueError as exc:
            return back(f"/machines?error={quote(str(exc))}")
        db.write_manifest(conn, settings.root)
        return back("/machines")

    @app.post("/machines/delete")
    def machines_delete(name: str = Form(...)):
        try:
            machinesmod.delete(conn, name)
        except ValueError as exc:
            return back(f"/machines?error={quote(str(exc))}")
        db.write_manifest(conn, settings.root)
        return back("/machines")

    @app.get("/machines/use")
    def machines_use(name: str = "", next: str = "/"):
        """Pick the machine this browser shows fit marks for (a cookie, so each computer can look at itself)."""
        dest = next if next.startswith("/") and not next.startswith("//") else "/"
        resp = back(dest)
        if machinesmod.by_name(conn, name):
            resp.set_cookie(machinesmod.COOKIE, name, max_age=365 * 86400, samesite="lax")
        return resp

    @app.get("/machines/report.sh", response_class=PlainTextResponse)
    def machines_report_sh(request: Request):
        return PlainTextResponse(machinesmod.script("sh", base_url(request)), media_type="text/x-shellscript")

    @app.get("/machines/report.ps1", response_class=PlainTextResponse)
    def machines_report_ps1(request: Request):
        return PlainTextResponse(machinesmod.script("ps1", base_url(request)))

    def set_settings(values: dict) -> dict:
        unknown = [k for k in values if k not in appsettings.BY_ENV]
        if unknown:
            return {"ok": False, "errors": {k: "not a setting (list_settings has them)" for k in unknown}}
        locked = [k for k in values if appsettings.locked(appsettings.BY_ENV[k])]
        if locked:
            return {"ok": False, "errors": {k: "set by an environment variable; change it there" for k in locked}}
        form = {r["f"].env: r["value"] for r in appsettings.rows(settings)}     # unchanged fields keep their value
        form.update({k: str(v) for k, v in values.items()})
        errors = appsettings.save(conn, settings, form)
        templates.env.globals["EVAL_DEFAULT"] = settings.evals
        return {"ok": not errors, "errors": errors}

    @app.post("/watch")
    def watch_toggle(request: Request, org: str = Form(...), on: str = Form("1")):
        org = org.strip()
        if not re.fullmatch(r"[\w.-]{1,96}", org):
            raise HTTPException(400, "not a publisher name")
        now = [a for a in settings.watch_authors if a.lower() != org.lower()]
        if on == "1":
            now.append(org)
        res = set_settings({"MODELLOCKER_WATCH_AUTHORS": ", ".join(now)})
        if not res["ok"]:
            raise HTTPException(409, "; ".join(res["errors"].values()))
        return back(request.headers.get("referer") or "/discovered")

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: int = 0):
        return render(request, "settings.html", rows=appsettings.rows(settings), sections=appsettings.SECTIONS,
                      errors={}, saved=bool(saved))

    @app.post("/settings", response_class=HTMLResponse)
    async def settings_save(request: Request):
        form = dict(await request.form())
        errors = appsettings.save(conn, settings, form)
        if errors:
            rows = appsettings.rows(settings)
            for r in rows:                         # show what was typed, not the old value
                if r["f"].env in form and not r["locked"]:
                    r["value"] = form[r["f"].env]
            page = render(request, "settings.html", rows=rows, sections=appsettings.SECTIONS, errors=errors,
                          saved=False)
            page.status_code = 400
            return page
        templates.env.globals["EVAL_DEFAULT"] = settings.evals
        return back("/settings?saved=1")

    @app.get("/about", response_class=HTMLResponse)
    def about_page(request: Request):
        return render(request, "about.html")

    @app.post("/about/check")
    def about_check():
        http = http_factory()
        if http is not None:
            selfupdate.check(conn, http)
        return back("/about")

    @app.get("/api/version")
    def api_version():
        return selfupdate.status(conn, settings.update_check)

    @app.get("/api/machines")
    def api_machines():
        return [{"name": r["name"], "gpu": r["gpu"], "vram_gb": r["vram_gb"], "ram_gb": r["ram_gb"],
                 "gpus": [{k: g[k] for k in ("name", "vram_gb", "bw")} for g in machinesmod.gpu_list(r)],
                 "ram_bandwidth_gbs": machinesmod.ram_speed(r)[0],
                 "unified_memory": bool(r["unified"]), "default": bool(r["is_default"]), "source": r["source"],
                 "updated_at": r["updated_at"]} for r in machinesmod.all_machines(conn)]

    @app.post("/api/machines/report")
    async def api_machines_report(request: Request):
        if settings.password_hash:
            got = agentmod.authenticate(conn, request.headers.get("authorization"), [])
            if not got or got[0] is None or not ({"queue", "mutate"} & got[1]):
                return JSONResponse({"error": "with sign-in on, reporting needs an API key with the queue scope "
                                              "(set MODELLOCKER_KEY)"}, status_code=401)
        try:
            data = await request.json()
            out = machinesmod.report(conn, data)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        db.write_manifest(conn, settings.root)
        return out

    # --- starter list: a vetted set of open models to begin with ------------------------------------------------

    def starter_entries(request: Request) -> list[dict]:
        from . import seed_import
        path = settings.starter_list
        if not path or not path.is_file():
            return []
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return []
        runner = runner_for(request)
        out = []
        for e, action in seed_import.plan(conn, entries, include_gated=True):
            name = e["source"].split("/")[-1]
            f = fitmod.assess(e["category"], [], e.get("size", 0) / 1e9 or None, runner,
                              fitmod.active_ratio(name=name))
            out.append({"source": e["source"], "name": name, "publisher": e["source"].split("/")[0] if "/" in e["source"] else "",
                        "category": e["category"], "why": e.get("why", ""), "gb": e.get("size", 0) / 1e9,
                        "license": e.get("license") or "", "gated": bool(e.get("gated")), "action": action,
                        "fit": f, "kind": visualsmod.kind(e["category"])})
        return out

    @app.get("/starter", response_class=HTMLResponse)
    def starter_page(request: Request, error: str = ""):
        rows = starter_entries(request)
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(r["kind"]["label"], []).append(r)
        return render(request, "starter.html", groups=groups, total=len(rows), error=error,
                      runner_spec=machinesmod.spec(machinesmod.current(conn, request)))

    @app.post("/starter")
    async def starter_add(request: Request):
        from . import seed_import
        form = await request.form()
        wanted = set(form.getlist("source"))
        if not wanted:
            return back("/starter?error=" + quote("Tick at least one model"))
        path = settings.starter_list
        entries = [e for e in json.loads(path.read_text(encoding="utf-8")) if e["source"] in wanted]
        n = seed_import.apply(conn, settings.root, seed_import.plan(conn, entries, include_gated=True),
                              auto_update=settings.auto_update_default)
        db.event(conn, "starter", f"queued {n} model{'s' if n != 1 else ''} from the starter list")
        return back("/jobs")

    @app.get("/discovered", response_class=HTMLResponse)
    def discovered_page(request: Request):
        rows = [dict(m) for m in conn.execute("SELECT * FROM models WHERE status='discovered' ORDER BY created_at DESC")]
        for m in rows:
            looks_llm = re.search(r"gguf|instruct|-it\b|chat|coder|qwen|llama|mistral|gemma|glm|deepseek|kimi|phi-?\d",
                                  m["repo_id"].lower())
            gguf_tag = ["gguf"] if looks_llm else []
            m["guess"] = m["category"] if m["category"] != "other" else exploremod.guess_category(m["repo_id"], None, gguf_tag)
        return render(request, "discovered.html", rows=rows, watching=bool(settings.watch_authors))

    @app.get("/jobs", response_class=HTMLResponse)
    def jobs_page(request: Request):
        rows = conn.execute("SELECT j.*, m.name AS model_name FROM jobs j LEFT JOIN models m ON m.id=j.model_id "
                            "ORDER BY j.id DESC LIMIT 100").fetchall()
        progress = {}
        for j in rows:
            if j["status"] == "running" and j["staging"] and Path(j["staging"]).exists():
                progress[j["id"]] = fetch.tree_size(Path(j["staging"]))
        active = any(j["status"] in ("queued", "running") for j in rows)
        hints = {j["id"]: errmod.explain(j["message"]) for j in rows if j["status"] == "failed"}
        return render(request, "jobs.html", rows=rows, progress=progress, active=active, hints=hints,
                      parallel=parallel(conn, settings), max_parallel=MAX_PARALLEL)

    @app.post("/jobs/{job_id}/retry")
    def retry(job_id: int):
        conn.execute("UPDATE jobs SET status='queued', message='', control='', updated_at=? WHERE id=? "
                     "AND status IN ('failed','cancelled','paused')", (db.now(), job_id))
        return back("/jobs")

    @app.post("/jobs/{job_id}/{action}")
    def job_control(job_id: int, action: str):
        if action not in ("pause", "cancel"):
            raise HTTPException(404)
        job_set_control(job_id, action)
        return back("/jobs")

    def job_set_control(job_id: int, action: str) -> str:
        j = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if j is None:
            raise HTTPException(404)
        if j["status"] == "queued":                    # not started: nothing to interrupt
            status = "paused" if action == "pause" else "cancelled"
            conn.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=? AND status='queued'", (status, db.now(), job_id))
            return status
        if j["status"] == "paused" and action == "cancel":
            conn.execute("UPDATE jobs SET status='cancelled', updated_at=? WHERE id=?", (db.now(), job_id))
            if j["staging"] and Path(j["staging"]).is_dir() and settings.root.resolve() in Path(j["staging"]).resolve().parents:
                import shutil
                shutil.rmtree(j["staging"], ignore_errors=True)
            return "cancelled"
        if j["status"] == "running":
            conn.execute("UPDATE jobs SET control=? WHERE id=?", (action, job_id))
            return f"{action} requested"
        return j["status"]

    @app.post("/jobs-settings")
    def jobs_settings(parallel_downloads: int = Form(...)):
        db.kv_set(conn, "parallel_downloads", str(max(1, min(MAX_PARALLEL, parallel_downloads))))
        return back("/jobs")

    @app.get("/updates", response_class=HTMLResponse)
    def updates_page(request: Request):
        events = conn.execute("SELECT e.*, m.name AS model_name FROM events e LEFT JOIN models m ON m.id=e.model_id "
                              "ORDER BY e.id DESC LIMIT 300").fetchall()
        conn.execute("UPDATE events SET seen=1 WHERE seen=0")
        flagged = conn.execute("SELECT * FROM models WHERE track=1 AND upstream_state IN "
                               "('update-available','removed','gated','disabled','check-failed') ORDER BY name").fetchall()
        summary = json.loads(db.kv_get(conn, "last_watch_summary") or "{}")
        return render(request, "updates.html", events=events, flagged=flagged,
                      last=db.kv_get(conn, "last_watch"), summary=summary, authors=settings.watch_authors)

    @app.post("/updates/run")
    def run_watch():
        worker.watch_now.set()
        return back("/updates")

    @app.get("/storage", response_class=HTMLResponse)
    def storage_page(request: Request, error: str = ""):
        from . import storage as storagemod
        backed = conn.execute("SELECT COUNT(*), COALESCE(SUM(bytes),0) FROM backups").fetchone()
        fixity = conn.execute(
            "SELECT COUNT(*) AS n, SUM(CASE WHEN last_verified >= ? THEN 1 ELSE 0 END) AS fresh, "
            "MIN(COALESCE(last_verified, downloaded_at)) AS oldest, "
            "(SELECT COUNT(*) FROM revisions WHERE status='corrupt') AS bad FROM revisions WHERE status='present'",
            ((datetime.now(timezone.utc) - timedelta(days=settings.verify_days or 36500)).replace(microsecond=0).isoformat(),)
        ).fetchone()
        return render(request, "storage.html", fixity=fixity, verify_days=settings.verify_days, usage=prune.usage(conn, settings),
                      locations=storagemod.usage_by_location(settings, conn), s3=settings.s3_url, s3_auto=settings.s3_auto,
                      backed=backed,
                      cands=prune.candidates(conn, settings.keep_revisions), keep=settings.keep_revisions, error=error,
                      plan={r["revision_id"]: r["delete_after"] for r in conn.execute("SELECT * FROM prune_plan")},
                      prune_mode=settings.prune_mode, grace=settings.prune_grace_days)

    @app.post("/storage/delete/{rev_id}")
    def storage_delete(rev_id: int, confirm: str = Form("")):
        try:
            prune.delete_revision(settings, conn, rev_id, confirm.strip())
        except fetch.FetchError as exc:
            return back(f"/storage?error={quote(str(exc))}")
        db.write_manifest(conn, settings.root)
        return back("/storage")

    @app.get("/files/{rev_id}/{relpath:path}")
    def get_file(rev_id: int, relpath: str):
        rev = conn.execute("SELECT * FROM revisions WHERE id=? AND status!='deleted'", (rev_id,)).fetchone()
        if rev is None:
            raise HTTPException(404)
        if rev["quarantined"]:
            raise HTTPException(403, "this version is quarantined: pickle files can run code when loaded. "
                                     "Release it on its model page first.")
        base = settings.rev_dir(rev).resolve()
        target = (base / relpath).resolve()
        if base not in target.parents or not target.is_file():
            raise HTTPException(404)
        conn.execute("UPDATE models SET last_used=? WHERE id=?", (db.now(), rev["model_id"]))
        return FileResponse(target, filename=target.name)

    @app.get("/visual/{key:path}")
    def visual(key: str):
        path = visualsmod.file_for(conn, settings.root, unquote(key))
        if path is None:
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/comfyui/files.json")
    def comfy_files(request: Request, collection: str = ""):
        return comfymod.files_json(conn, base_url(request), collection)

    @app.get("/comfyui/sync.py", response_class=PlainTextResponse)
    def comfy_sync(request: Request):
        return PlainTextResponse(comfymod.sync_script(base_url(request)), media_type="text/x-python")

    @app.get("/card/{rev_id}", response_class=HTMLResponse)
    def card(request: Request, rev_id: int, file: str = "README.md"):
        rev = conn.execute("SELECT r.*, m.name FROM revisions r JOIN models m ON m.id=r.model_id WHERE r.id=?",
                           (rev_id,)).fetchone()
        if rev is None:
            raise HTTPException(404)
        base = settings.rev_dir(rev).resolve()
        target = (base / file).resolve()
        if base not in target.parents or not target.is_file():
            raise HTTPException(404)
        text = target.read_text(encoding="utf-8", errors="replace")[:200_000]
        return render(request, "card.html", rev=rev, file=file, text=text)  # shown escaped, never rendered as HTML

    @app.get("/api/export")
    def api_export():
        return JSONResponse(db.export(conn))

    def openapi_schema():
        """Routes that answer GET and HEAD share one operation id; give each method its own."""
        if app.openapi_schema is None:
            import warnings
            from fastapi.openapi.utils import get_openapi
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
            for path, ops in schema.get("paths", {}).items():
                for method, op in ops.items():
                    if isinstance(op, dict) and "operationId" in op:
                        op["operationId"] = f"{method}_{path}".replace("/", "_").replace("{", "").replace("}", "")
            app.openapi_schema = schema
        return app.openapi_schema
    app.openapi = openapi_schema
    return app
