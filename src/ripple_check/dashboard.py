"""A small read-only web server for looking at past and running checks."""

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

from . import history

WEB = Path(str(files("ripple_check") / "web"))


def make_server(runs: Path, port: int, web: Path = WEB) -> ThreadingHTTPServer:
    web = web.resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = "ripple"

        def log_message(self, *_):
            pass

        def reply(self, status: int, kind: str, body: bytes):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-cache")
            # Reports contain text from other people's projects, so only our own script may run.
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; font-src 'self' data:; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def json(self, data, status=200):
            self.reply(status, "application/json", json.dumps(data).encode())

        def do_GET(self):
            # Refuse other host names, so a website cannot reach this server through DNS tricks.
            host = self.headers.get("Host", "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                return self.json({"error": "unknown host"}, 403)
            path = urlsplit(self.path).path
            if path == "/api/runs":
                return self.json(history.summaries(runs))
            if path.startswith("/api/runs/"):
                run = history.load(runs, path.removeprefix("/api/runs/"))
                return self.json(run) if run else self.json({"error": "no such run"}, 404)
            file = (web / (path.lstrip("/") or "index.html")).resolve()
            if not file.is_relative_to(web) or not file.is_file():
                return self.json({"error": "not found"}, 404)
            self.reply(200, mimetypes.guess_type(file.name)[0] or "application/octet-stream", file.read_bytes())

    # .js can be registered wrongly in the Windows registry.
    mimetypes.add_type("text/javascript", ".js")
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
