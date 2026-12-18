"""`gamekit dashboard`: gamekit's own pages (DESIGN.md, "The dashboard").

  gamekit dashboard [--port N]          (N: site.toml [dashboard] port)
  from another device: ssh -L N:127.0.0.1:N desktop, then open http://127.0.0.1:N

Only the standard library. It listens on 127.0.0.1 only, answers only requests addressed to a local host name (so a
web page elsewhere cannot reach it through DNS rebinding), serves only GET, and opens the database read-only for
every request (db.connect(readonly=True)), so serving it changes nothing. What a page shows is decided in
gamekit/views.py; this file routes a request there and sends the answer as JSON. The compute notice (/api/compute)
needs no database: it reads desk's and evalkit's state files and runs nvidia-smi once per request (the page asks for
it when a page opens and every 30 s while it is in view). The queue (/api/queue) needs no database either: it reads
gamekit's queue file (views.queue); the page only shows it, items are added with `gamekit queue add`.

Errors are HTTP status codes with {"error": message}: 400 a bad request, 403 not a local host name, 404 nothing there,
503 the database is missing or behind this code's schema (`gamekit migrate`), 500 a bug (its traceback goes to the
server's output).
"""
import json
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from hardware_readings import readings

from . import db, metrics, paths, views

PAGE = paths.CHECKOUT / "dashboard"
STATIC = PAGE / "static"
STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml", ".html": "text/html; charset=utf-8"}
GPU_TIMEOUT = 5         # seconds; a page waits no longer for nvidia-smi
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
SECURITY_HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline';"
                               " img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
}


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def bad_request(message: str) -> HttpError:
    return HttpError(400, message)


def integer(q: dict, name: str) -> int:
    raw = q.get(name, [""])[0]
    if not raw.isdigit():
        raise bad_request(f"{name} must be a whole number")
    return int(raw)


def optional(q: dict, name: str) -> str | None:
    return q.get(name, [None])[0] or None


def metrics_versions(con, q):
    return {"versions": views.metrics_versions(con), "code": metrics.VERSION,
            "default": views.pick_metrics_version(con, None)}


ROUTES = {
    "/api/runs": lambda con, q: {"runs": views.runs(con)},
    "/api/run": lambda con, q: views.run(con, integer(q, "id"), views.pick_metrics_version(con, optional(q, "metrics"))),
    "/api/metrics-versions": metrics_versions,
    "/api/compare": lambda con, q: views.comparison(con, views.pick_metrics_version(con, optional(q, "metrics"))),
    "/api/set-aside": lambda con, q: {"passes": views.set_aside(con)},
    "/api/pass": lambda con, q: views.pass_detail(con, paths.root(), integer(q, "id")),
}


def read_gpu():
    """The GPU's memory used and its processes (hardware_readings). Tests replace it: no test runs nvidia-smi."""
    return readings.gpu_processes(timeout=GPU_TIMEOUT)


def static_file(rel: str) -> tuple[bytes, str]:
    try:
        f = (STATIC / rel).resolve()
    except ValueError:      # a NUL byte in the name
        raise HttpError(404, "no such file") from None
    if STATIC.resolve() not in f.parents or not f.is_file() or f.suffix not in STATIC_TYPES:
        raise HttpError(404, f"no file {rel}")
    return f.read_bytes(), STATIC_TYPES[f.suffix]


def connect():
    try:
        return db.connect(paths.db_path(), readonly=True)
    except db.SchemaMismatch as e:
        raise HttpError(503, str(e)) from None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            host = urlsplit("//" + (self.headers.get("Host") or "")).hostname
            if host not in LOCAL_HOSTS:
                raise HttpError(403, "this dashboard answers only on a local host name (use an SSH tunnel)")
            status, body, ctype = 200, *self.get(urlsplit(self.path))
        except HttpError as e:
            status, body, ctype = e.status, json.dumps({"error": e.message}).encode(), "application/json"
        except views.NotFound as e:
            status, body, ctype = 404, json.dumps({"error": str(e)}).encode(), "application/json"
        except Exception as e:      # a bug: a 500 to the page and the traceback in the log, never data with a 200
            traceback.print_exc()
            status, body, ctype = 500, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode(), "application/json"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def get(self, u) -> tuple[bytes, str]:
        path = unquote(u.path)
        q = parse_qs(u.query)
        if path in ROUTES:
            con = connect()
            try:
                return json.dumps(ROUTES[path](con, q)).encode(), "application/json"
            finally:
                con.close()
        if path == "/api/compute":
            return json.dumps(views.compute_notice(paths.root(), read_gpu)).encode(), "application/json"
        if path == "/api/queue":
            return json.dumps(views.queue(paths.root())).encode(), "application/json"
        if path == "/api/proof":
            con = connect()
            try:
                f, ctype = views.proof_file(con, paths.root(), integer(q, "pass"))
            finally:
                con.close()
            return f.read_bytes(), ctype
        if path in ("/", "/index.html"):
            return (PAGE / "index.html").read_bytes(), STATIC_TYPES[".html"]
        if path in ("/favicon.svg", "/favicon.ico"):
            return static_file("favicon.svg")
        if path.startswith("/static/"):
            return static_file(path[len("/static/"):])
        raise HttpError(404, f"no such path {path}")

    def log_message(self, *a):
        pass


def make_server(port: int) -> ThreadingHTTPServer:
    """The server on 127.0.0.1:port (0: any free port)."""
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
