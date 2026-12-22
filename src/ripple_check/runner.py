"""Test one dependent project against both versions of the library."""

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .blame import Change, find_blame
from .compare import Failure, cannot_start, confirm, passed, suspects
from .discovery import Dependent
from .docker import Container, DockerError, image_exists, tar_tree

MAX_CONFIRM = 50  # rerun at most this many failures per project
MAX_SNAPSHOT_MB = 2500  # saving a bigger environment takes longer than it saves


@dataclass
class Settings:
    target: str
    image: str
    wheels: dict[str, Path]
    changes: list[Change]
    as_of: str | None = None
    test_timeout: int = 300
    setup_timeout: int = 420
    fresh: bool = False
    test_limit: int = 10
    imports: str = ""
    ignore_pins: bool = False


@dataclass
class Result:
    name: str
    repo: str
    downloads: int = 0
    status: str = "skipped"  # broken, warning, flaky, safe, pinned or skipped
    reason: str = ""
    detail: str = ""
    commit: str = ""
    passed: int = 0
    compared: int = 0
    seconds: float = 0
    failures: list[Failure] = field(default_factory=list)
    flaky: list[str] = field(default_factory=list)
    unconfirmed: int = 0
    notes: list[str] = field(default_factory=list)


class Skip(Exception):
    def __init__(self, reason: str, detail: str = "", status: str = "skipped"):
        super().__init__(reason)
        self.detail = detail
        self.status = status


def _snapshot_tag(dep: Dependent, s: Settings) -> str:
    # A snapshot is reused only if everything that shaped it is the same.
    h = hashlib.sha256()
    for part in (dep.name, dep.repo, s.image, s.as_of or time.strftime("%Y-%m-%d"), str(s.ignore_pins)):
        h.update(part.encode() + b"\0")
    for wheel in s.wheels.values():
        h.update(hashlib.sha256(wheel.read_bytes()).digest())
    return f"ripple-check/env:{h.hexdigest()[:24]}"


def _call(c: Container, request: dict) -> dict:
    reply = c.call(request)
    if not reply["ok"]:
        raise Skip(reply["error"], reply["detail"], reply.get("status", "skipped"))
    return reply


def _prepare(c: Container, dep: Dependent, s: Settings):
    for label, wheel in s.wheels.items():
        c.put(tar_tree(wheel.parent), f"/wheels/{label}")
    return _call(c, {"action": "setup", "name": dep.name, "repo": dep.repo, "as_of": s.as_of,
                     "ignore_pins": s.ignore_pins, "timeout": s.setup_timeout})


def _compare(c: Container, s: Settings, result: Result):
    def run(label, **more):
        reply = _call(c, {"action": "test", "label": label, "timeout": s.test_timeout,
                          "test_limit": s.test_limit, **more})
        wanted = s.wheels[label].name.split("-")[1]
        if reply["version"] != wanted:
            raise Skip(f"expected {s.target} {wanted} but found {reply['version']}")
        return reply

    baseline = run("baseline")
    result.passed = len(passed(baseline))
    if not result.passed:
        why = "tests did not finish in time" if baseline["timed_out"] else "no tests pass even with the current release"
        raise Skip(why, baseline["output"])
    if baseline["timed_out"]:
        result.reason = f"partly tested: time ran out after {result.passed:,} passing tests"

    candidate = run("candidate")
    result.compared = len(passed(baseline) & {r["id"] for r in candidate["results"]})

    if cannot_start(baseline, candidate):
        again = run("candidate")
        check = run("baseline", collect_only=True)
        if again["results"] or check["exit"] != 0:
            result.status, result.reason = "flaky", "the test suite sometimes fails to start"
            return
        lines = [x for x in candidate["output"].splitlines() if x.startswith("E ")]
        message = "\n".join(x[1:].strip() for x in lines) or candidate["output"][-600:]
        result.failures = [Failure("(whole test suite)", message, candidate["output"], collect=True)]
    else:
        found = suspects(baseline, candidate)
        if not found:
            if candidate["timed_out"] and not baseline["timed_out"]:
                raise Skip("tests did not finish in time with your change", candidate["output"])
            if not result.compared:
                raise Skip("no test ran with both versions", candidate["output"])
            result.status = "safe"
            return
        checked = found[:MAX_CONFIRM]
        result.unconfirmed = len(found) - len(checked)
        ids = [f.id for f in checked]
        again = run("candidate", tests=ids)
        before = run("baseline", tests=ids)
        result.failures, flaky = confirm(checked, again, before)
        result.flaky = [f.id for f in flaky]

    for f in result.failures:
        f.blame = find_blame(f.message, f.frames, s.changes)
    if not result.failures:
        result.status = "flaky"
        result.reason = "failures did not repeat, or also happen with the current release"
    elif all(f.is_deprecation for f in result.failures):
        result.status = "warning"
    else:
        result.status = "broken"


def check_dependent(dep: Dependent, s: Settings, say=lambda text: None) -> Result:
    result = Result(dep.name, dep.repo, dep.downloads)
    started = time.monotonic()
    try:
        tag = _snapshot_tag(dep, s)
        saved = not s.fresh and image_exists(tag)
        with Container(tag if saved else s.image, s.target, s.imports, online=not saved) as c:
            if saved:
                about = json.loads(c.exec("cat", "/work/setup.json").stdout)
            else:
                say("installing")
                about = _prepare(c, dep, s)
                c.go_offline()
                if about["megabytes"] <= MAX_SNAPSHOT_MB:
                    c.snapshot(tag)
            result.commit, result.notes = about["commit"], about["notes"]
            say("testing")
            _compare(c, s, result)
    except Skip as e:
        result.status, result.reason, result.detail = e.status, str(e), e.detail
    except DockerError as e:
        result.status, result.reason, result.detail = "skipped", "a Docker problem", str(e)
    result.seconds = round(time.monotonic() - started, 1)
    return result
