"""Save every run as one JSON file, updated while the run is going."""

import json
import os
import re
import threading
import time
from dataclasses import asdict
from pathlib import Path

RUN_ID = re.compile(r"\d{8}-\d{6}-[a-z0-9-]+")


class RunFile:
    """The live record of one run. The dashboard reads these files."""

    def __init__(self, folder: Path, meta: dict):
        self.id = f"{time.strftime('%Y%m%d-%H%M%S')}-{meta['package']}"
        self.path = folder / f"{self.id}.json"
        self.lock = threading.Lock()
        self.data = {**meta, "id": self.id, "started": time.time(), "state": "running", "active": {}, "results": []}
        folder.mkdir(parents=True, exist_ok=True)
        self._save()

    def _save(self):
        self.data["updated"] = time.time()
        # Write beside the file, then swap, so a reader never sees half a file.
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.data), "utf-8")
        for attempt in range(5):
            try:
                os.replace(temp, self.path)
                return
            except PermissionError:  # Windows: the dashboard is reading it right now
                time.sleep(0.05 * (attempt + 1))
        temp.unlink(missing_ok=True)

    def step(self, name: str, what: str):
        with self.lock:
            self.data["active"][name] = what
            self._save()

    def add(self, result):
        with self.lock:
            self.data["active"].pop(result.name, None)
            self.data["results"].append(asdict(result))
            self._save()

    def finish(self, state: str = "finished", **more):
        with self.lock:
            self.data.update(more, state=state, active={})
            self._save()


def load(folder: Path, run_id: str) -> dict | None:
    if not RUN_ID.fullmatch(run_id):
        return None
    try:
        return json.loads((folder / f"{run_id}.json").read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def summaries(folder: Path) -> list[dict]:
    """Newest first, without the long error texts."""
    rows = []
    for path in sorted(folder.glob("*.json"), reverse=True):
        if run := load(folder, path.stem):
            counts = {}
            for r in run["results"]:
                counts[r["status"]] = counts.get(r["status"], 0) + 1
            keep = ("id", "package", "baseline", "candidate", "started", "updated", "state")
            rows.append({**{k: run[k] for k in keep}, "counts": counts})
    return rows
