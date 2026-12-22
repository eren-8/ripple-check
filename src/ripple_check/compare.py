"""Decide which test failures were really caused by the change."""

from dataclasses import dataclass, field


@dataclass
class Failure:
    id: str
    message: str
    text: str = ""
    frames: list = field(default_factory=list)
    collect: bool = False
    blame: dict | None = None

    @property
    def is_deprecation(self) -> bool:
        """The change only added a deprecation warning, which the project treats as an error."""
        return "DeprecationWarning" in self.message


def outcomes(run: dict) -> dict[str, dict]:
    """One result per test. A failure wins over a pass (teardown can fail after a pass)."""
    merged: dict[str, dict] = {}
    for r in run["results"]:
        if r["id"] not in merged or r["outcome"] == "failed":
            merged[r["id"]] = r
    return merged


def passed(run: dict) -> set[str]:
    return {i for i, r in outcomes(run).items() if r["outcome"] == "passed"}


def suspects(baseline: dict, candidate: dict) -> list[Failure]:
    """Things that worked with the baseline and fail with the candidate."""
    before, after = outcomes(baseline), outcomes(candidate)
    found = []
    for test_id, r in after.items():
        if r["outcome"] != "failed":
            continue
        was = before.get(test_id)
        # A file that fails to import has no earlier result of its own,
        # so check that tests inside it used to pass.
        if r.get("collect"):
            prefix = test_id + "::" if test_id.endswith(".py") else test_id
            broke = was is None and any(b["outcome"] == "passed" and i.startswith(prefix) for i, b in before.items())
        else:
            broke = was is not None and was["outcome"] == "passed"
        if broke:
            found.append(Failure(test_id, r["message"], r.get("text", ""), r.get("frames", []), bool(r.get("collect"))))
    return found


def cannot_start(baseline: dict, candidate: dict) -> bool:
    """The whole suite ran before, but now stops before any test (e.g. conftest.py fails)."""
    return bool(passed(baseline)) and not candidate["results"] and candidate["exit"] not in (0, 5, None)


def confirm(found: list[Failure], candidate_again: dict, baseline_again: dict) -> tuple[list[Failure], list[Failure]]:
    """Split suspects into (confirmed, flaky) using one more run of each version."""
    after, before = outcomes(candidate_again), outcomes(baseline_again)
    confirmed, flaky = [], []
    for f in found:
        fails_again = after.get(f.id, {}).get("outcome") == "failed"
        if f.collect:
            prefix = f.id + "::" if f.id.endswith(".py") else f.id
            passes_again = any(r["outcome"] == "passed" and i.startswith(prefix) for i, r in before.items())
        else:
            passes_again = before.get(f.id, {}).get("outcome") == "passed"
        (confirmed if fails_again and passes_again else flaky).append(f)
    return confirmed, flaky
