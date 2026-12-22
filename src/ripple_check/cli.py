"""The `ripple` command."""

import argparse
import re
import signal
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import __version__, report
from .blame import diff_wheels, import_names
from .discovery import DiscoveryError, find_dependents, latest_version, normalize, parse_dependent
from .dashboard import make_server
from .docker import DockerError, base_image, build_wheel, clean, stop_all
from .history import RunFile
from .runner import Settings, check_dependent


class UsageError(Exception):
    """A mistake in the command. Exits with 2, because 1 means "a project breaks"."""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ripple", description="Find out whose code your library change will break.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="test a change against the projects that depend on it")
    c.add_argument("source", nargs="?", default=".", help="your library's folder, or a release such as werkzeug==3.0.0")
    c.add_argument("--baseline", help="release to compare with (default: latest on PyPI)")
    c.add_argument("--top", type=int, default=10, help="how many dependent projects to test (default: 10)")
    c.add_argument("--dependents", help="test these instead: name,name=https://host/repo")
    c.add_argument("--as-of", metavar="YYYY-MM-DD", help="use the projects and packages that existed on this date")
    c.add_argument("--python", default="3.12", help="Python version to test with (default: 3.12)")
    c.add_argument("--workers", type=int, default=3, help="projects tested at once (default: 3)")
    c.add_argument("--test-timeout", type=int, default=300, metavar="SECONDS", help="limit per test run (default: 300)")
    c.add_argument("--test-limit", type=int, default=10, metavar="SECONDS", help="limit for a single test (default: 10)")
    c.add_argument("--ignore-pins", action="store_true", help="also test projects whose requirements rule out both versions")
    c.add_argument("--setup-timeout", type=int, default=420, metavar="SECONDS", help="limit for installing a project (default: 420)")
    c.add_argument("--out", type=Path, default=Path("ripple-report"), help="report folder")
    c.add_argument("--fresh", action="store_true", help="ignore saved environments")
    d = sub.add_parser("dashboard", help="look at past and running checks in your browser")
    d.add_argument("--out", type=Path, default=Path("ripple-report"), help="report folder to show")
    d.add_argument("--port", type=int, default=8765, help="port to use (default: 8765)")
    sub.add_parser("clean", help="remove Ripple's Docker images, containers and network")
    return p


def check(args) -> int:
    if args.as_of and not re.fullmatch(r"\d{4}-\d\d-\d\d", args.as_of):
        raise UsageError("--as-of needs a date like 2023-09-29")
    if not re.fullmatch(r"3\.\d+", args.python):
        raise UsageError("--python needs a version like 3.12")
    if min(args.top, args.workers, args.test_timeout, args.setup_timeout, args.test_limit) < 1:
        raise UsageError("--top, --workers and the timeouts must be at least 1")
    is_release = "==" in args.source
    if not is_release and not Path(args.source).is_dir():
        raise UsageError(f"{args.source!r} is neither a folder nor a release like name==1.0")

    start, lock = time.monotonic(), threading.Lock()

    def say(text):
        with lock:
            print(f"[{time.monotonic() - start:4.0f}s] {text}", flush=True)

    with tempfile.TemporaryDirectory(prefix="ripple-") as tmp:
        say("Preparing the test image (slow the first time only)")
        image = base_image(args.python)
        source = args.source if is_release else str(Path(args.source).resolve())
        candidate = build_wheel(image, source, Path(tmp, "candidate"))
        package, new_version = candidate.name.split("-")[:2]
        package = normalize(package)
        if not is_release:
            new_version += " (local copy)"
        old_version = args.baseline or latest_version(package)
        baseline = build_wheel(image, f"{package}=={old_version}", Path(tmp, "baseline"))
        changes = diff_wheels(baseline, candidate)
        say(f"{package}: comparing {new_version} with {old_version} ({len(changes)} changed symbols)")

        reserve = []
        if args.dependents:
            projects = [parse_dependent(d) for d in args.dependents.split(",")]
        else:
            # The extra ones step in for projects that cannot be tested or are not affected.
            found = find_dependents(package, args.top * 2)
            projects, reserve = found[: args.top], found[args.top :]
        if not projects:
            raise DiscoveryError(f"no dependents with a public repository found for {package}")
        say(f"Testing {len(projects)}: {', '.join(p.name for p in projects)}")

        settings = Settings(package, image, {"baseline": baseline, "candidate": candidate}, changes,
                            args.as_of, args.test_timeout, args.setup_timeout, args.fresh,
                            args.test_limit, ",".join(import_names(baseline)), args.ignore_pins)
        meta = {"package": package, "candidate": new_version, "baseline": old_version, "python": args.python,
                "as_of": args.as_of, "ripple": __version__}
        record = RunFile(args.out / "runs", meta)
        results = []

        def step(name, what):
            say(f"  {name}: {what}")
            record.step(name, what)

        with ThreadPoolExecutor(args.workers) as pool:
            def submit(p):
                return pool.submit(check_dependent, p, settings, lambda what: step(p.name, what))

            jobs = {submit(p) for p in projects}
            try:
                while jobs:
                    done, jobs = wait(jobs, return_when=FIRST_COMPLETED)
                    for job in done:
                        r = job.result()
                        results.append(r)
                        record.add(r)
                        extra = f" ({report.plural(len(r.failures), 'failure')})" if r.failures else f" ({r.reason})" if r.reason else ""
                        say(f"  {r.name}: {report.LABELS[r.status].lower()}{extra}")
                        if r.status in ("skipped", "pinned") and reserve:
                            jobs.add(submit(reserve.pop(0)))
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                stop_all()
                record.finish("stopped")
                raise

    meta["seconds"] = round(time.monotonic() - start, 1)
    record.finish(seconds=meta["seconds"])
    page = report.write(args.out, meta, results)
    print(f"\n{report.headline(results)}")
    for r in report.ordered(results):
        if r.status == "broken":
            for group in report.group_failures(r.failures):
                b = group[0].blame
                print(f"  {r.name}: {report.plural(len(group), 'failure')}, {'likely because ' + report.describe(b) if b else 'cause not identified'}")
    print(f"\nReport: {page.resolve()}")
    if all(r.status in ("skipped", "pinned") for r in results):
        return 2
    return int(any(r.status == "broken" for r in results))


def dashboard(args) -> int:
    try:
        server = make_server(args.out / "runs", args.port)
    except OSError as e:
        raise UsageError(f"port {args.port} is not available, try --port ({e})") from e
    print(f"Dashboard: http://localhost:{args.port} (Ctrl+C to stop)", flush=True)
    with server:
        server.serve_forever()
    return 0


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if threading.current_thread() is threading.main_thread():
        # Being told to stop (for example a cancelled CI job) should clean up like Ctrl+C.
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        if args.command == "clean":
            print(f"Removed {clean()} images")
            return 0
        if args.command == "dashboard":
            return dashboard(args)
        return check(args)
    except (DockerError, DiscoveryError, UsageError) as e:
        print(f"ripple: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nripple: stopped", file=sys.stderr)
        return 130
