"""The harness runs inside the container, but its decisions can be tested here."""

import importlib.util
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "src/ripple_check/container/harness.py"


@pytest.fixture
def harness(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("harness", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "REPO", tmp_path)
    monkeypatch.setattr(module, "TARGET", "werkzeug")
    monkeypatch.setattr(module, "IMPORTS", ["werkzeug"])
    return module


def write(root, **files):
    for name, text in files.items():
        path = root / name.replace("__", "/").replace("_py", ".py").replace("_txt", ".txt")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def needs(harness, *lines):
    return [(harness.Requirement(line), None) for line in lines]


def test_project_that_rules_out_both_versions_is_not_affected(harness):
    with pytest.raises(harness.SetupError) as e:
        harness.check_pins(needs(harness, "Werkzeug<2.3.0"), ["2.3.7", "3.0.0"])
    assert e.value.status == "pinned"


@pytest.mark.parametrize("line", ["werkzeug", "werkzeug<3", "werkzeug>=3", "flask<2"])
def test_project_that_allows_either_version_is_tested(harness, line):
    harness.check_pins(needs(harness, line), ["2.3.7", "3.0.0"])


def test_only_packages_the_project_mentions_are_installed(harness, tmp_path):
    write(tmp_path, requirements_txt="PyYAML\nWerkzeug\n")
    results = [{"message": f"ModuleNotFoundError: No module named '{m}'"} for m in ("yaml.nodes", "evil", "werkzeug.old")]
    assert harness.missing_packages(results, set()) == ["pyyaml"]
    assert harness.missing_packages(results, {"pyyaml"}) == []


def test_relevant_files_follow_one_import_step(harness, tmp_path):
    write(
        tmp_path,
        moto__server_py="from werkzeug.serving import run_simple\n",
        tests__test_direct_py="import werkzeug\n",
        tests__test_through_py="import moto.server as server\n",
        tests__test_other_py="import moto\n",
    )
    files = ["tests/test_direct.py", "tests/test_through.py", "tests/test_other.py"]
    assert harness.relevant_files(files) == files[:2]


def test_requirement_files_are_read_without_options(harness, tmp_path):
    write(tmp_path, r_txt="# hi\n-r other.txt\nflask>=2 # why\n\n--no-binary x\npytest\n")
    assert harness.plain_lines(tmp_path / "r.txt") == ["flask>=2", "pytest"]


def test_dev_extras_are_found_in_order_of_preference(harness):
    assert harness.pick(harness.TEST_NAMES, ["dev", "Tests", "docs"]) == "Tests"
    assert harness.pick(harness.TEST_NAMES, ["docs"]) is None
