import json
import threading
import urllib.error
import urllib.request

import pytest

from ripple_check import history, report
from ripple_check.compare import Failure
from ripple_check.dashboard import WEB, make_server
from ripple_check.runner import Result

META = {"package": "lib", "candidate": "2", "baseline": "1", "python": "3.12", "as_of": None}


@pytest.fixture
def site(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("home")
    (tmp_path / "secret.txt").write_text("secret")
    record = history.RunFile(tmp_path / "runs", META)
    record.step("flask", "testing")
    record.add(Result("flask", "https://x.com/f", status="broken", failures=[Failure("t", "boom")]))
    server = make_server(tmp_path / "runs", 0, web)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get(path, **headers):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    yield get, record
    server.shutdown()
    server.server_close()


def test_dashboard_serves_the_page_and_runs(site):
    get, record = site
    assert get("/") == (200, "home")
    [row] = json.loads(get("/api/runs")[1])
    assert (row["id"], row["state"], row["counts"]) == (record.id, "running", {"broken": 1})
    assert json.loads(get(f"/api/runs/{record.id}")[1])["results"][0]["failures"][0]["message"] == "boom"


def test_finished_run_has_nothing_active(site):
    get, record = site
    record.step("moto", "installing")
    record.finish(seconds=3)
    run = json.loads(get(f"/api/runs/{record.id}")[1])
    assert (run["state"], run["active"], run["seconds"]) == ("finished", {}, 3)


@pytest.mark.parametrize("path", ["/../secret.txt", "/%2e%2e/secret.txt", "/api/runs/../../secret", "/nope.js"])
def test_files_outside_the_dashboard_are_refused(site, path):
    status, body = site[0](path)
    assert status == 404 and "secret" not in body


def test_other_host_names_are_refused(site):
    assert site[0]("/api/runs", Host="evil.example")[0] == 403


def test_built_dashboard_is_in_the_package():
    page = (WEB / "index.html").read_text("utf-8")
    script = page.split('src="/')[1].split('"')[0]
    assert (WEB / script).is_file()


def test_markdown_report_cannot_be_broken_by_project_text():
    failures = [Failure("t", "a | b\n<img src=x> [click](http://evil) @someone")]
    text = report.to_markdown(META, [Result("p", "https://x.com/p", status="broken", failures=failures)])
    row = text.strip().splitlines()[-1]
    assert row.count("|") == 4
    assert "<img" not in row and "[click]" not in row and "@someone" not in row
