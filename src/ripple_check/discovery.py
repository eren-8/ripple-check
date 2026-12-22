"""Find the projects that depend on a package."""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import __version__

API = "https://packages.ecosyste.ms/api/v1/registries/pypi.org/packages"
HEADERS = {"User-Agent": f"ripple-check/{__version__} (downstream test tool for Python packages)"}
SAFE_REPO = re.compile(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/-]+")


class DiscoveryError(Exception):
    pass


@dataclass(frozen=True)
class Dependent:
    name: str
    repo: str
    downloads: int = 0


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _get(url: str):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=40) as r:
            return json.load(r)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise DiscoveryError(f"could not read {url}: {e}") from e


def _clean_repo(url: str | None) -> str | None:
    url = (url or "").removesuffix("/").removesuffix(".git")
    return url if SAFE_REPO.fullmatch(url) else None


def select(rows: list[dict], own_repo: str | None, top: int) -> list[Dependent]:
    """Keep the most downloaded projects, one per repository."""
    seen = {(own_repo or "").lower()}
    chosen = []
    for row in sorted(rows, key=lambda r: r.get("downloads") or 0, reverse=True):
        repo = _clean_repo(row.get("repository_url"))
        if repo is None or repo.lower() in seen:
            continue
        seen.add(repo.lower())
        chosen.append(Dependent(row["name"], repo, row.get("downloads") or 0))
    return chosen[:top]


def find_dependents(package: str, top: int) -> list[Dependent]:
    quoted = urllib.parse.quote(normalize(package))
    own = _clean_repo(_get(f"{API}/{quoted}").get("repository_url"))
    query = urllib.parse.urlencode({"per_page": min(100, top * 3), "sort": "downloads", "order": "desc"})
    return select(_get(f"{API}/{quoted}/dependent_packages?{query}"), own, top)


def parse_dependent(spec: str) -> Dependent:
    """Turn "name" or "name=https://host/repo" into a Dependent."""
    name, _, url = spec.strip().partition("=")
    repo = _clean_repo(url or _get(f"{API}/{urllib.parse.quote(normalize(name))}").get("repository_url"))
    if repo is None:
        raise DiscoveryError(f"no usable https repository for {name!r}; try {name}=https://...")
    return Dependent(name, repo)


def latest_version(package: str) -> str:
    return _get(f"https://pypi.org/pypi/{urllib.parse.quote(package)}/json")["info"]["version"]
