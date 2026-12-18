"""`gamekit dashboard` (gamekit/dashboard.py) over HTTP on a free port: local host names only, GET only, errors as
status codes, the database never changed, and the page's files all there."""
import hashlib
import http.client
import json
import re
import threading

import pytest

from gamekit import dashboard, metrics, paths

from test_views import Db


@pytest.fixture
def server(repo):
    d = Db(repo)
    run_id = d.run()
    d.pass_(run_id, 1, avg=100.0, frames_ms=[10.0] * 120)
    d.con.close()
    srv = dashboard.make_server(0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def get(srv, path, host="127.0.0.1", method="GET"):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
    c.request(method, path, headers={"Host": f"{host}:{srv.server_port}"})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, r.headers, body


def test_the_api_answers_with_views(server):
    status, headers, body = get(server, "/api/runs")
    assert status == 200 and headers["Content-Type"] == "application/json"
    assert [r["id"] for r in json.loads(body)["runs"]] == [1]
    status, _, body = get(server, "/api/compare")
    assert status == 200 and json.loads(body)["metrics_version"] == metrics.VERSION
    status, _, body = get(server, "/api/pass?id=1")
    assert status == 200 and len(json.loads(body)["frames_ms"]) == 120
    status, _, body = get(server, "/api/metrics-versions")
    assert json.loads(body)["default"] == metrics.VERSION


@pytest.mark.parametrize("path, status", [
    ("/api/pass?id=999", 404), ("/api/pass?id=abc", 400), ("/api/pass", 400), ("/api/run?id=-1", 400),
    ("/api/compare?metrics=metrics@nothere", 404), ("/api/proof?pass=1", 404), ("/nothing", 404),
    ("/static/../../site.toml", 404), ("/static/%2e%2e/%2e%2e/site.toml", 404), ("/static/main.js%00.js", 404)])
def test_errors_are_status_codes(server, path, status):
    got, headers, body = get(server, path)
    assert got == status and "error" in json.loads(body)


def test_only_local_host_names_are_answered(server):
    status, _, body = get(server, "/api/runs", host="evil.example")
    assert status == 403 and "local host name" in json.loads(body)["error"]


def test_only_get_is_served(server):
    assert get(server, "/api/runs", method="POST")[0] == 501


def test_pages_carry_a_strict_content_security_policy(server):
    status, headers, _ = get(server, "/")
    assert status == 200 and "script-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff" and headers["Cache-Control"] == "no-store"


def test_serving_changes_nothing_in_the_database(server):
    path = paths.db_path()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    for p in ("/api/runs", "/api/run?id=1", "/api/compare", "/api/set-aside", "/api/pass?id=1"):
        assert get(server, p)[0] == 200
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert not (path.parent / "gamekit.sqlite-journal").exists() and not (path.parent / "gamekit.sqlite-wal").exists()


def test_a_database_behind_the_code_is_a_503(server):
    from gamekit import db
    con = db.open_raw(paths.db_path())
    con.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    con.close()
    status, _, body = get(server, "/api/runs")
    assert status == 503 and "gamekit migrate" in json.loads(body)["error"]


def test_every_file_the_page_loads_is_there(server):
    """No Node here to load the modules: check that index.html and every module name files that the server serves."""
    index = (dashboard.PAGE / "index.html").read_text()
    wanted = set(re.findall(r'(?:src|href)="(/static/[^"]+|/favicon\.svg)"', index))
    for js in dashboard.STATIC.glob("*.js"):
        wanted |= {"/static/" + m for m in re.findall(r'from "\./([^"]+)"', js.read_text())}
    assert {"/static/main.js", "/static/theme.js", "/static/style.css"} <= wanted
    for path in sorted(wanted):
        assert get(server, path)[0] == 200, path


def test_every_name_a_module_imports_is_exported():
    for js in dashboard.STATIC.glob("*.js"):
        for names, module in re.findall(r'import \{([^}]+)\} from "\./([^"]+)"', js.read_text()):
            source = (dashboard.STATIC / module).read_text()
            for name in (n.strip() for n in names.split(",")):
                assert re.search(rf"export (?:const|function|async function|class|let) {re.escape(name)}(?![\w$])", source), \
                    f"{js.name} imports {name} from {module}, which does not export it"
