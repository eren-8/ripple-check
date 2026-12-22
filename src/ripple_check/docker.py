"""Everything that talks to Docker.

Other people's code only ever runs in these containers: no host folders are
mounted, all Linux capabilities are dropped, and the network is removed before
any tests run.
"""

import hashlib
import io
import json
import subprocess
import tarfile
import threading
import uuid
from importlib.resources import files
from pathlib import Path

LABEL = "dev.ripple-check"
NETWORK = "ripple-check"
CONTEXT = Path(str(files("ripple_check") / "container"))
SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".tox", ".nox", "build", "dist", ".mypy_cache"}


class DockerError(Exception):
    pass


def docker(*args, stdin: bytes | None = None, timeout: float | None = 120, check=True):
    try:
        p = subprocess.run(["docker", *map(str, args)], input=stdin, capture_output=True, timeout=timeout)
    except FileNotFoundError as e:
        raise DockerError("Docker is not installed or not on PATH") from e
    except subprocess.TimeoutExpired as e:
        raise DockerError(f"docker {args[0]} took longer than {timeout:.0f}s") from e
    if check and p.returncode != 0:
        raise DockerError(p.stderr.decode("utf-8", "replace").strip()[-1500:])
    return p


def base_image(python: str) -> str:
    """Build the test image, or reuse it if its files have not changed."""
    digest = hashlib.sha256(python.encode())
    for name in ("Dockerfile", "harness.py", "ripple_plugin.py"):
        digest.update((CONTEXT / name).read_bytes())
    tag = f"ripple-check/base:{python}-{digest.hexdigest()[:12]}"
    if docker("image", "inspect", tag, check=False).returncode != 0:
        docker("build", "--quiet", "--build-arg", f"PYTHON={python}", "--label", LABEL, "-t", tag, CONTEXT, timeout=900)
    if docker("network", "inspect", NETWORK, check=False).returncode != 0:
        docker("network", "create", "--label", LABEL, NETWORK)
    return tag


def image_exists(tag: str) -> bool:
    return docker("image", "inspect", tag, check=False).returncode == 0


_running: set[str] = set()
_stopping = threading.Event()


def stop_all():
    """Remove this run's containers at once, which also ends the work waiting on them."""
    _stopping.set()
    if names := list(_running):
        docker("rm", "--force", *names, check=False)


class Container:
    def __init__(self, image: str, target: str = "", imports: str = "", online: bool = True, memory: str = "2g"):
        self.name = f"ripple-check-{uuid.uuid4().hex[:12]}"
        _running.add(self.name)
        docker(
            "run", "--detach", "--init", "--name", self.name, "--label", LABEL,
            "--network", NETWORK if online else "none",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "512", "--memory", memory, "--cpus", "2",
            "--env", f"RIPPLE_TARGET={target}", "--env", f"RIPPLE_IMPORTS={imports or target}", image,
        )
        if _stopping.is_set():  # it started just as everything else was being removed
            self.__exit__()
            raise DockerError("stopped")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        docker("rm", "--force", self.name, check=False)
        _running.discard(self.name)

    def go_offline(self):
        docker("network", "disconnect", NETWORK, self.name)

    def exec(self, *cmd, stdin: bytes | None = None, timeout: float = 120, check=True):
        flags = ["--interactive"] if stdin is not None else []
        return docker("exec", *flags, self.name, *cmd, stdin=stdin, timeout=timeout, check=check)

    def call(self, request: dict) -> dict:
        """Send one request to the harness and return its reply."""
        self.exec("rm", "-f", "/work/reply.json")
        limit = request["timeout"] + 200  # the harness enforces the real limit
        self.exec("python", "/ripple/harness.py", stdin=json.dumps(request).encode(), timeout=limit, check=False)
        reply = self.exec("cat", "/work/reply.json", check=False)
        if reply.returncode != 0:
            return {"ok": False, "error": "the container stopped, possibly out of memory", "detail": ""}
        return json.loads(reply.stdout)

    def put(self, tar: bytes, dest: str):
        self.exec("mkdir", "-p", dest)
        # Unpacking as the container's own user avoids files it cannot replace.
        self.exec("tar", "-xf", "-", "-C", dest, stdin=tar)

    def snapshot(self, tag: str):
        docker("commit", "--change", f"LABEL {LABEL}=1", self.name, tag, timeout=600)


def tar_tree(root: Path) -> bytes:
    """Pack a source folder, leaving out environments, caches and .env files."""

    def keep(info: tarfile.TarInfo):
        name = Path(info.name).name
        return None if name in SKIP_DIRS or name == ".env" or name.startswith(".env.") else info

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(root, arcname=".", filter=keep)
    return buf.getvalue()


def build_wheel(image: str, source: str, out: Path) -> Path:
    """Build or download one wheel. source is a folder or "name==version"."""
    out.mkdir(parents=True, exist_ok=True)
    with Container(image) as c:
        spec = source
        if Path(source).is_dir():
            c.put(tar_tree(Path(source)), "/work/src")
            spec = "/work/src"
        p = c.exec("pip", "wheel", "--no-deps", "-w", "/work/out", spec, timeout=600, check=False)
        if p.returncode != 0:
            raise DockerError(f"could not build {source}:\n{p.stderr.decode('utf-8', 'replace')[-2000:]}")
        data = c.exec("tar", "-cf", "-", "-C", "/work/out", ".").stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(out, filter="data")
    return next(out.glob("*.whl"))


def clean() -> int:
    """Remove every container, image and network Ripple created."""
    label = f"label={LABEL}"
    if ids := docker("ps", "-aq", "--filter", label).stdout.decode().split():
        docker("rm", "--force", *ids)
    images = sorted(set(docker("images", "-q", "--filter", label).stdout.decode().split()))
    if images:
        docker("rmi", "--force", *images, timeout=600)
    docker("network", "rm", NETWORK, check=False)
    return len(images)
