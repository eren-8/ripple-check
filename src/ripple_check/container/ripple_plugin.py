"""Pytest plugin, loaded inside the container, that streams results to a file.

Each result is written as soon as it is known, so a run that hits its time
limit still tells us about every test that finished.
"""

import json
import os
import signal
from collections import Counter

import pytest

OUT = os.environ.get("RIPPLE_RESULTS")
MAX_TEXT = 8000
LIMIT = int(os.environ.get("RIPPLE_TEST_LIMIT") or 0)


class TestTooSlow(BaseException):
    """Not an Exception, so a test's own retry code does not swallow it."""


def _too_slow(signum, frame):
    raise TestTooSlow(f"stopped after {LIMIT} seconds")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    """Stop one slow test instead of letting it use up the whole run."""
    if not LIMIT:
        yield
        return
    previous = signal.signal(signal.SIGALRM, _too_slow)
    signal.alarm(LIMIT)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def pytest_collection_finish(session):
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        _write({"collected": Counter(i.nodeid.split("::")[0] for i in session.items)})


def _write(record):
    if OUT:
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")


def _frames(call):
    excinfo = getattr(call, "excinfo", None)
    if excinfo is None:
        return []
    return [[str(e.path), e.lineno + 1, e.name] for e in excinfo.traceback][-40:]


def _message(report):
    crash = getattr(report.longrepr, "reprcrash", None)
    if crash is not None:
        return crash.message[:2000]
    # Import errors arrive as plain text; pytest marks the error itself with "E".
    text = report.longreprtext.strip()
    errors = [line[1:].strip() for line in text.splitlines() if line.startswith("E ")]
    return ("\n".join(errors) or text)[-2000:]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.failed:
        report.ripple_frames = _frames(call)


def pytest_runtest_logreport(report):
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return  # the xdist controller receives the same report
    # "call" is the test itself; setup and teardown only matter if they fail.
    if report.when != "call" and not report.failed and not (report.when == "setup" and report.skipped):
        return
    record = {"id": report.nodeid, "outcome": report.outcome}
    if report.failed:
        record.update(
            message=_message(report),
            text=report.longreprtext[-MAX_TEXT:],
            frames=getattr(report, "ripple_frames", []),
        )
    _write(record)


def pytest_collectreport(report):
    if os.environ.get("PYTEST_XDIST_WORKER") or not report.failed:
        return
    _write(
        {
            "id": report.nodeid,
            "outcome": "failed",
            "collect": True,
            "message": _message(report),
            "text": report.longreprtext[-MAX_TEXT:],
            "frames": _frames(getattr(report, "call", None)),
        }
    )


def pytest_sessionfinish(session, exitstatus):
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        _write({"finished": True, "exit": int(exitstatus)})
