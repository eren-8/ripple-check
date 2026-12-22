"""Runs inside the container. Prepares one dependent project and runs its tests.

Reads a JSON request on stdin and writes a JSON reply to /work/reply.json.
Only the standard library is available here.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

# The image's own pip carries the standard parser for version requirements.
from pip._vendor.packaging.requirements import InvalidRequirement, Requirement

WORK = Path("/work")
REPO = WORK / "repo"
VENV = WORK / "venv"
PY = VENV / "bin" / "python"
RESULTS = WORK / "results.jsonl"
TARGET = os.environ.get("RIPPLE_TARGET", "")
IMPORTS = os.environ.get("RIPPLE_IMPORTS", TARGET).split(",")
LARGE_SUITE = 1500  # above this many tests, run only the files that use the library

# Imports whose package has a different name.
IMPORT_TO_PACKAGE = {
    "yaml": "pyyaml", "PIL": "pillow", "sklearn": "scikit-learn", "cv2": "opencv-python-headless",
    "dateutil": "python-dateutil", "bs4": "beautifulsoup4", "jwt": "pyjwt", "dotenv": "python-dotenv",
    "attr": "attrs", "google": "protobuf",
}

# Best match first: only the first one found in each list is used.
TEST_NAMES = ["test", "tests", "testing", "dev", "develop", "development"]
REQUIREMENT_FILES = [
    "requirements/tests.txt",
    "requirements/test.txt",
    "requirements-test.txt",
    "requirements-tests.txt",
    "requirements_test.txt",
    "test-requirements.txt",
    "test_requirements.txt",
    "tests/requirements.txt",
    "test/requirements.txt",
    "requirements/testing.txt",
    "requirements/dev.txt",
    "requirements-dev.txt",
    "requirements_dev.txt",
    "dev-requirements.txt",
]


class SetupError(Exception):
    def __init__(self, reason, detail="", status="skipped"):
        super().__init__(reason, detail)
        self.status = status


def run(cmd, timeout, env=None, cwd=None):
    """Run a command; on timeout kill it and everything it started."""
    proc = subprocess.Popen(
        [str(c) for c in cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env={**os.environ, **(env or {})},
        cwd=cwd,
        start_new_session=True,
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        return None, out.decode("utf-8", "replace")


class Budget:
    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def left(self):
        return max(1, self.end - time.monotonic())


def pip_install(args, budget, env):
    # Compile now, as pip does. Otherwise the first import compiles during the tests, and
    # projects that treat warnings as errors fail on old syntax in their dependencies.
    env = {"UV_COMPILE_BYTECODE": "1", **env}
    return run(["uv", "pip", "install", "--python", PY, *args], budget.left(), env, REPO)


def install_target(label, budget, env, offline=False):
    wheel = next(Path("/wheels", label).glob("*.whl"))
    args = ["--reinstall-package", TARGET, wheel]
    return pip_install((["--offline"] if offline else []) + args, budget, env)


def pick(names, available):
    by_name = {normalize(a): a for a in available}
    return next((by_name[n] for n in names if n in by_name), None)


def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def requirements_of(name):
    """What an installed project says it needs: [(Requirement, extra or None)]."""
    code = "import sys, json, importlib.metadata as m; d = m.metadata(sys.argv[1])\n" \
           "print(json.dumps([d.get_all('Requires-Dist') or [], d.get_all('Provides-Extra') or []]))"
    status, out = run([PY, "-W", "ignore", "-c", code, name], 30)
    if status != 0:
        return [], []
    lines, extras = json.loads(out.strip().splitlines()[-1])
    found = []
    for line in lines:
        try:
            req = Requirement(line)
        except InvalidRequirement:
            continue
        for extra in [None, *extras]:
            if req.marker is None or req.marker.evaluate({"extra": extra or ""}):
                found.append((req, extra))
                break
    return found, extras


def check_pins(needs, versions):
    """Stop if the project's own requirements rule out both versions."""
    specs = [r.specifier for r, _ in needs if normalize(r.name) == TARGET]
    if specs and not any(s.contains(v, prereleases=True) for s in specs for v in versions):
        raise SetupError(f"requires {TARGET}{specs[0]}, so its users would not get either version", "", "pinned")


def install_each(reqs, budget, env, what):
    """Install a list together, or one by one if a single bad entry blocks the rest."""
    if not reqs or pip_install(reqs, budget, env)[0] == 0:
        return f"installed {what}"
    failed = []
    for req in reqs:
        one = Budget(min(60, budget.left()))
        if budget.left() <= 1 or pip_install([req], one, env)[0] != 0:
            failed.append(req)
    return f"installed {what}, except {', '.join(failed)}"


def plain_lines(path):
    """Requirement lines from a file, without options and includes."""
    lines = (x.split(" #")[0].strip() for x in path.read_text("utf-8", "replace").splitlines())
    return [x for x in lines if x and x[0] not in "#-"]


def install_test_needs(name, budget, env, pyproject, notes):
    needs, extras = requirements_of(name)
    wanted = {pick(TEST_NAMES, extras)}
    # Some projects only use the library through an optional feature. Take the smallest one.
    through = [e for r, e in needs if e and normalize(r.name) == TARGET]
    if through and not any(e is None and normalize(r.name) == TARGET for r, e in needs):
        wanted.add(min(through, key=lambda e: sum(x == e for _, x in needs)))
    for extra in sorted(wanted - {None}):
        reqs = []
        for r, e in needs:
            if e == extra and normalize(r.name) != normalize(name):
                r.marker = None
                reqs.append(str(r))
        notes.append(install_each(reqs, budget, env, f"extra [{extra}]"))
    if group := pick(TEST_NAMES, pyproject.get("dependency-groups", {})):
        code, _ = pip_install(["--group", group], budget, env)
        notes.append(f"{'installed' if code == 0 else 'could not install'} group {group}")
    if found := next((f for f in REQUIREMENT_FILES if (REPO / f).exists()), None):
        if pip_install(["-r", found], budget, env)[0] == 0:
            notes.append(f"installed {found}")
        else:
            notes.append(install_each(plain_lines(REPO / found), budget, env, found))


def fill_gaps(name, budget, env):
    """Copy files the repository lacks from the published release.

    Some projects generate code while building (protobuf files, JavaScript
    bundles, version files), so their repository alone cannot run.
    """
    release = WORK / "release"
    code, out = pip_install(["--no-deps", "--target", release, name], budget, env)
    if code != 0:
        raise SetupError("could not install the project or its published release", out)
    added = 0
    for src in release.rglob("*"):
        rel = src.relative_to(release)
        if src.is_dir() or ".dist-info" in rel.parts[0] or rel.parts[0] == "bin" or "__pycache__" in rel.parts:
            continue
        base = REPO / "src" if (REPO / "src" / rel.parts[0]).is_dir() else REPO
        # Only add to packages the repository has; never replace its own files.
        if (base / rel.parts[0]).is_dir() and not (base / rel).exists():
            (base / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, base / rel)
            added += 1
    return added


def declared_names():
    """Every package name mentioned in the project's own dependency files."""
    names = set()
    for pattern in ("*requir*.txt", "*requir*/*.txt", "*/*requir*.txt", "setup.py", "setup.cfg", "pyproject.toml", "tox.ini", "Pipfile"):
        for path in REPO.glob(pattern):
            names |= {normalize(w) for w in re.findall(r"[A-Za-z][\w.-]*", path.read_text("utf-8", "replace"))}
    return names


def missing_packages(results, tried):
    """Packages that tests failed to import and that the project itself mentions.

    Only declared names are installed: guessing a package from an import name
    could install something unrelated or malicious.
    """
    modules = {m.split(".")[0] for r in results for m in re.findall(r"No module named '([\w.]+)'", r.get("message", ""))}
    wanted = {IMPORT_TO_PACKAGE.get(m, normalize(m)) for m in modules}
    return sorted((wanted & declared_names()) - tried - {TARGET})


def relevant_files(files):
    """Test files that use the library, directly or through a project module that does."""
    direct = re.compile(rf"^\s*(?:import|from)\s+(?:{'|'.join(map(re.escape, IMPORTS))})\b", re.M)
    users = set()
    for path in REPO.rglob("*.py"):
        rel = path.relative_to(REPO)
        if direct.search(path.read_text("utf-8", "replace")):
            parts = rel.with_suffix("").parts
            parts = parts[1:] if parts[0] == "src" else parts
            users.add(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    # "moto.server" is specific; a bare top-level name would match everything.
    dotted = [re.escape(u) for u in users if "." in u]
    through = re.compile(rf"\b(?:{'|'.join(dotted)})\b") if dotted else None

    def uses(file):
        path = REPO / file
        if not path.is_file():
            return False
        text = path.read_text("utf-8", "replace")
        return bool(direct.search(text) or (through and through.search(text)))

    return [f for f in files if uses(f)]


def plan_tests(name, budget, env, notes, filled):
    """Get the suite to load, repairing what we can, then choose what to run."""
    args, tried = [], set()
    while True:
        reply = pytest_once({"timeout": min(180, budget.left())}, ["--collect-only", "-q", *args])
        files = reply["collected"]
        if reply["exit"] == 4 and not files and not args:
            args = ["-o", "addopts="]  # often an option for a plugin that is not installed
        elif budget.left() <= 5:
            break
        elif missing := missing_packages([*reply["results"], {"message": reply["output"]}], tried):
            tried |= set(missing)
            notes.append(install_each(missing, budget, env, "missing " + ", ".join(missing)))
        elif not files and not filled:
            filled = True
            notes.append(f"added {fill_gaps(name, budget, env)} built files from the published release")
        else:
            break
    total, tests = sum(files.values()), []
    if total > LARGE_SUITE and (relevant := relevant_files(files)):
        tests = relevant
        total = sum(files[f] for f in relevant)
        notes.append(f"large test suite: ran the {len(relevant)} of {len(files)} test files that use {TARGET}")
    return {"args": args, "tests": tests, "total": total}


def setup(req):
    budget = Budget(req["timeout"])
    env = {"UV_EXCLUDE_NEWER": req["as_of"]} if req.get("as_of") else {}
    name, notes, filled = req["name"], [], False

    code, out = run(
        ["git", "clone", "--quiet", "--filter=blob:none", "--", req["repo"], REPO],
        budget.left(),
        {"GIT_TERMINAL_PROMPT": "0"},
    )
    if code != 0:
        raise SetupError("could not clone the repository", out)
    if req.get("as_of"):
        _, sha = run(["git", "rev-list", "-1", f"--before={req['as_of']}", "HEAD"], 60, cwd=REPO)
        if not sha.strip():
            raise SetupError("the repository has no commits before that date", "")
        run(["git", "checkout", "--quiet", sha.strip()], budget.left(), cwd=REPO)
    _, sha = run(["git", "rev-parse", "HEAD"], 30, cwd=REPO)

    pyproject = {}
    if (REPO / "pyproject.toml").exists():
        pyproject = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))

    run(["uv", "venv", "--quiet", "--seed", VENV], budget.left(), env)
    code, _ = pip_install(["-e", "."], budget, env)
    if code != 0:
        # Take the dependencies from the published release, and test the repository's code.
        added = fill_gaps(name, budget, env)
        code, out = pip_install([name], budget, env)
        if code != 0:
            raise SetupError("could not install the project or its published release", out)
        filled = True
        notes.append(f"the repository cannot be installed directly, so its dependencies and {added} missing files came from the published release")

    versions = [next(Path("/wheels", x).glob("*.whl")).name.split("-")[1] for x in ("baseline", "candidate")]
    if not req.get("ignore_pins"):
        check_pins(requirements_of(name)[0], versions)
    install_test_needs(name, budget, env, pyproject, notes)
    if not (VENV / "bin" / "pytest").exists():
        code, out = pip_install(["pytest"], budget, env)
        if code != 0:
            raise SetupError("could not install pytest", out)

    # Installing both versions now caches everything needed to swap offline later.
    for label in ("candidate", "baseline"):
        code, out = install_target(label, budget, env)
        if code != 0:
            raise SetupError(f"could not install the {label} version", out)
    plan = plan_tests(name, budget, env, notes, filled)
    _, size = run(["du", "-sm", WORK], 60)
    about = {"commit": sha.strip(), "notes": notes, "plan": plan, "megabytes": int(size.split()[0])}
    (WORK / "setup.json").write_text(json.dumps(about), "utf-8")
    return about


def installed_version():
    code = "import sys, importlib.metadata as m; print(m.version(sys.argv[1]))"
    return run([PY, "-c", code, TARGET], 30)[1].strip()


def pytest_once(req, extra):
    RESULTS.unlink(missing_ok=True)
    # "python -m pytest" also puts the repository root on sys.path.
    cmd = [PY, "-m", "pytest", "-p", "ripple_plugin", "-p", "no:cacheprovider",
           "--continue-on-collection-errors", "--color=no", *extra]
    env = {"PYTHONPATH": "/ripple", "RIPPLE_RESULTS": str(RESULTS), "CI": "1",
           "RIPPLE_TEST_LIMIT": str(req.get("test_limit", 0))}
    started = time.monotonic()
    code, out = run(cmd + req.get("tests", []), req["timeout"], env, REPO)
    records = []
    if RESULTS.exists():
        records = [json.loads(line) for line in RESULTS.read_text("utf-8").splitlines() if line.endswith("}")]
    return {
        "exit": code,
        "timed_out": code is None,
        "seconds": round(time.monotonic() - started, 1),
        "results": [r for r in records if "id" in r],
        "collected": next((r["collected"] for r in records if "collected" in r), {}),
        "output": out[-6000:],
    }


def test(req):
    code, out = install_target(req["label"], Budget(120), {}, offline=True)
    if code != 0:
        raise SetupError(f"could not switch to the {req['label']} version", out)
    plan = json.loads((WORK / "setup.json").read_text("utf-8"))["plan"]
    extra = ["--collect-only", "-q"] if req.get("collect_only") else []
    reply = pytest_once({**req, "tests": req.get("tests") or plan["tests"]}, extra + plan["args"])
    reply["version"] = installed_version()
    return reply


def main():
    req = json.load(sys.stdin)
    try:
        reply = {"ok": True, **{"setup": setup, "test": test}[req["action"]](req)}
    except SetupError as e:
        reply = {"ok": False, "status": e.status, "error": e.args[0], "detail": e.args[1][-4000:]}
    except Exception as e:  # the host should always get an answer
        reply = {"ok": False, "error": f"unexpected problem: {type(e).__name__}: {e}", "detail": ""}
    (WORK / "reply.json").write_text(json.dumps(reply), "utf-8")


if __name__ == "__main__":
    main()
