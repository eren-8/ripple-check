import io
import tarfile
import zipfile

import pytest

from ripple_check import report
from ripple_check.blame import diff_wheels, find_blame
from ripple_check.cli import main
from ripple_check.compare import cannot_start, confirm, suspects
from ripple_check.discovery import Dependent, DiscoveryError, parse_dependent, select
from ripple_check.docker import tar_tree
from ripple_check.runner import Result, Settings, _snapshot_tag


def run(exit=0, **outcomes):
    results = [{"id": i.replace("__", "::"), "outcome": o, **({"message": "boom"} if o == "failed" else {})}
               for i, o in outcomes.items()]
    return {"exit": exit, "results": results}


def test_only_new_failures_are_suspects():
    before = run(a="passed", b="failed", c="passed")
    after = run(a="failed", b="failed", c="passed", new="failed")
    assert [f.id for f in suspects(before, after)] == ["a"]


def test_teardown_failure_beats_an_earlier_pass():
    after = {"exit": 1, "results": [{"id": "a", "outcome": "passed"}, {"id": "a", "outcome": "failed", "message": "x"}]}
    assert [f.id for f in suspects(run(a="passed"), after)] == ["a"]


def test_file_that_no_longer_imports_is_a_suspect():
    before = {"exit": 0, "results": [{"id": "t/test_a.py::test_x", "outcome": "passed"}]}
    after = {"exit": 1, "results": [{"id": "t/test_a.py", "outcome": "failed", "collect": True, "message": "ImportError"}]}
    found = suspects(before, after)
    assert [f.id for f in found] == ["t/test_a.py"]
    assert confirm(found, after, before) == (found, [])


def test_file_that_never_imported_is_not_a_suspect():
    broken = {"exit": 1, "results": [{"id": "test_a.py", "outcome": "failed", "collect": True, "message": "ImportError"}]}
    assert suspects(broken, broken) == []


def test_confirm_drops_failures_that_do_not_repeat_or_also_hit_the_baseline():
    found = suspects(run(a="passed", b="passed", c="passed"), run(a="failed", b="failed", c="failed"))
    confirmed, flaky = confirm(found, run(a="failed", b="passed", c="failed"), run(a="passed", b="passed", c="failed"))
    assert [f.id for f in confirmed] == ["a"]
    assert [f.id for f in flaky] == ["b", "c"]


@pytest.mark.parametrize("exit,expected", [(4, True), (0, False), (5, False), (None, False)])
def test_cannot_start(exit, expected):
    assert cannot_start(run(a="passed"), run(exit=exit)) is expected


def wheel(path, **files):
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(f"lib/{name}.py", text)
    return path


@pytest.fixture
def changes(tmp_path):
    old = wheel(tmp_path / "old.whl", urls="def url_decode(s): return s\ndef keep(): pass\n", core="class A:\n    def go(self, x): return x\n")
    new = wheel(tmp_path / "new.whl", urls="def keep(): pass\n", core="class A:\n    def go(self): return 1\n")
    return diff_wheels(old, new)


def test_diff_ignores_unchanged_symbols(changes):
    assert {(c.kind, c.symbol) for c in changes} == {("removed", "url_decode"), ("changed", "A"), ("changed", "A.go")}


def test_blame_removed_name(changes):
    blame = find_blame("ImportError: cannot import name 'url_decode' from 'lib.urls' (/x/lib/urls.py)", [], changes)
    assert (blame["symbol"], blame["confidence"]) == ("url_decode", "high")


def test_blame_picks_innermost_changed_code(changes):
    frames = [["/work/repo/test_a.py", 3, "test"], ["/work/venv/lib/python3.12/site-packages/lib/core.py", 2, "go"]]
    assert find_blame("ValueError: no", frames, changes)["symbol"] == "A.go"


def test_blame_changed_arguments(changes):
    assert find_blame("TypeError: A.go() takes 1 positional argument but 2 were given", [], changes)["symbol"] == "A.go"


def test_blame_admits_when_it_does_not_know(changes):
    assert find_blame("AssertionError: 1 != 2", [["/work/repo/a.py", 1, "t"]], changes) is None


def test_select_keeps_one_project_per_repository_and_skips_the_library_itself():
    rows = [
        {"name": "small", "repository_url": "https://github.com/a/b", "downloads": 1},
        {"name": "big", "repository_url": "https://github.com/A/B.git", "downloads": 9},
        {"name": "own", "repository_url": "https://github.com/me/lib", "downloads": 99},
        {"name": "none", "repository_url": None, "downloads": 5},
    ]
    assert [d.name for d in select(rows, "https://github.com/me/lib", 10)] == ["big"]


@pytest.mark.parametrize("url", ["file:///etc", "ext::sh -c id", "http://x.com/a", "https://u:p@x.com/a", "--upload-pack=x"])
def test_unsafe_repository_urls_are_refused(url):
    with pytest.raises(DiscoveryError):
        parse_dependent(f"name={url}")


def test_secrets_and_environments_are_not_copied(tmp_path):
    for name in (".env", ".env.local", "lib.py", ".venv/x", "pkg/.env"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x")
    names = tarfile.open(fileobj=io.BytesIO(tar_tree(tmp_path))).getnames()
    assert {n for n in names if n not in (".", "./pkg", "pkg")} <= {"lib.py", "./lib.py"}
    assert any(n.endswith("lib.py") for n in names)


def test_report_escapes_text_from_other_projects():
    found = suspects(run(a="passed"), {"exit": 1, "results": [{"id": "a", "outcome": "failed", "message": "<script>x</script>"}]})
    r = Result("p", "https://x.com/a", status="broken", failures=found, compared=1)
    page = report.to_html({"package": "lib", "candidate": "2", "baseline": "1", "python": "3.12", "as_of": None}, [r])
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "breaks 1 of 1 tested projects" in page


@pytest.mark.parametrize("bad", [["check", "nope-missing"], ["check", "a==1", "--as-of", "soon"], ["check", "a==1", "--workers", "0"]])
def test_bad_arguments_do_not_look_like_a_break(bad):
    assert main(bad) == 2


def test_saved_environment_is_not_shared_between_different_settings(tmp_path):
    wheels = {"baseline": wheel(tmp_path / "a.whl", a="x = 1"), "candidate": wheel(tmp_path / "b.whl", a="x = 2")}

    def tag(repo="https://x.com/a", **settings):
        return _snapshot_tag(Dependent("a", repo), Settings(**{"target": "lib", "image": "i", "wheels": wheels, "changes": [], **settings}))

    assert tag() == tag()
    others = [tag(repo="https://x.com/b"), tag(ignore_pins=True), tag(as_of="2023-01-01"), tag(image="j"),
              tag(wheels={**wheels, "candidate": wheels["baseline"]})]
    assert len({tag(), *others}) == 6
