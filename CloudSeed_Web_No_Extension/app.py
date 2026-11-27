"""CloudSeed standalone server: no browser extension, account, or database needed."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import formatdate
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from downloader import DownloadError, normalise_soundcloud_url, run_download

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
WORK = Path(os.getenv("CLOUDSEED_WORKDIR") or tempfile.gettempdir()) / "cloudseed_web_jobs"
MAX_ACTIVE_PER_SESSION = 12
MAX_ACTIVE_GLOBAL = 35
MAX_ITEMS_PER_POST = 8
FILE_TTL_SECONDS = 45 * 60
SESSION_TTL_SECONDS = 24 * 60 * 60
JOBS: dict[str, dict] = {}
LOCK = threading.RLock()
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cloudseed")
RATE: dict[str, deque] = defaultdict(deque)


def now():
    return time.time()


def view(job: dict) -> dict:
    return {k: job.get(k) for k in ("id", "url", "artist", "title", "status", "progress", "detail",
                                  "error", "output_name", "source_quality", "created")}


def cleanup():
    cutoff = now() - FILE_TTL_SECONDS
    folders = []
    with LOCK:
        for job_id, job in list(JOBS.items()):
            if job.get("status") in ("ready", "failed") and job.get("updated", 0) < cutoff:
                folders.append(job.get("dir"))
                del JOBS[job_id]
        # Minimise memory retained from idle visitors.
        for ip, history in list(RATE.items()):
            while history and history[0] < now() - 3600:
                history.popleft()
            if not history:
                del RATE[ip]
    for folder in folders:
        if folder:
            shutil.rmtree(folder, ignore_errors=True)


def set_job(job_id: str, **fields):
    with LOCK:
        j = JOBS.get(job_id)
        if j:
            j.update(fields, updated=now())


def worker(job_id: str):
    with LOCK:
        j = JOBS.get(job_id)
        if not j:
            return
        url, folder = j["url"], j["dir"]
    try:
        set_job(job_id, status="preparing", detail="Checking SoundCloud", progress=0.02, error="")
        file, display, artist, title, quality = run_download(url, Path(folder),
            update=lambda state, pct, detail: set_job(job_id, status=state, progress=round(pct * 100), detail=detail))
        if not file.is_file():
            raise DownloadError("Conversion ended without producing a downloadable file.")
        set_job(job_id, status="ready", progress=100, detail="Download ready", output_name=display,
                file_path=str(file), artist=artist, title=title, source_quality=quality)
    except DownloadError as e:
        shutil.rmtree(folder, ignore_errors=True)
        set_job(job_id, status="failed", progress=0, error=str(e), detail="Download failed")
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        set_job(job_id, status="failed", progress=0,
                error="Unexpected server error. Check the Render service logs or retry.", detail="Download failed")


def create_jobs(session: str, urls: list[str]) -> list[dict]:
    with LOCK:
        active = sum(j["status"] not in ("ready", "failed") for j in JOBS.values())
        own = sum(j["owner"] == session and j["status"] not in ("ready", "failed") for j in JOBS.values())
        if active + len(urls) > MAX_ACTIVE_GLOBAL or own + len(urls) > MAX_ACTIVE_PER_SESSION:
            raise DownloadError("Queue is full. Try again once some downloads finish.")
        jobs = []
        WORK.mkdir(parents=True, exist_ok=True)
        for url in urls:
            job_id = uuid.uuid4().hex
            folder = WORK / job_id
            folder.mkdir(parents=True, exist_ok=True)
            job = {"id": job_id, "owner": session, "url": url, "artist": "", "title": "Resolving track…",
                   "status": "queued", "progress": 0, "detail": "Waiting in queue", "error": "",
                   "output_name": "", "file_path": "", "source_quality": "", "dir": str(folder),
                   "created": now(), "updated": now()}
            JOBS[job_id] = job
            jobs.append(job)
        for job in jobs:
            EXECUTOR.submit(worker, job["id"])
        return [view(j) for j in jobs]


class Handler(BaseHTTPRequestHandler):
    server_version = "CloudSeedWeb/1.0"
    def log_message(self, fmt, *args):
        # Keep SoundCloud private-share tokens and browser session tokens out of access logs.
        print("[cloudseed]", self.command, urlsplit(self.path).path, args[-1] if args else "")

    def _session(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            pass
        raw = cookie.get("cloudseed_session")
        value = raw.value if raw else ""
        if not re.fullmatch(r"[0-9a-f]{48}", value):
            self.session = secrets.token_hex(24)
            self.new_cookie = True
        else:
            self.session = value
            self.new_cookie = False

    def _headers(self, status: int, content_type: str, length: int | None = None,
                 extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        if self.new_cookie:
            secure = (self.headers.get("X-Forwarded-Proto", "").lower() == "https")
            self.send_header("Set-Cookie", f"cloudseed_session={self.session}; Path=/; Max-Age={SESSION_TTL_SECONDS}; HttpOnly; SameSite=Lax" + ("; Secure" if secure else ""))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def fail(self, message, status=400):
        self.json({"ok": False, "error": message}, status)

    def _route(self):
        return urlsplit(self.path).path

    def do_GET(self):
        self._session()
        cleanup()
        path = self._route()
        if path == "/api/health":
            return self.json({"ok": True, "version": "web-1.0", "mode": "standalone"})
        if path == "/api/jobs":
            with LOCK:
                jobs = sorted((view(j) for j in JOBS.values() if j["owner"] == self.session),
                              key=lambda j: j["created"])
            return self.json({"ok": True, "jobs": jobs})
        if path.startswith("/api/download/"):
            job_id = path.removeprefix("/api/download/")
            with LOCK:
                j = JOBS.get(job_id)
                if not j or j["owner"] != self.session or j["status"] != "ready":
                    return self.fail("Download unavailable or expired.", 404)
                name = j["output_name"]
                filepath = Path(j["file_path"])
            if not filepath.is_file():
                return self.fail("File expired. Retry the job.", 404)
            mime = "application/zip" if filepath.suffix == ".zip" else "audio/mpeg"
            # RFC 5987 encoding supports international artist names without header injection.
            from urllib.parse import quote
            self._headers(200, mime, filepath.stat().st_size,
                {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}"})
            try:
                with filepath.open("rb") as fp:
                    shutil.copyfileobj(fp, self.wfile, length=1024 * 1024)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        mapping = {"/": "index.html", "/index.html": "index.html", "/ui.css": "ui.css",
                   "/ui.js": "ui.js", "/icon128.png": "icon128.png"}
        file_name = mapping.get(path)
        if not file_name:
            return self.fail("Not found.", 404)
        file = STATIC / file_name
        if not file.is_file():
            return self.fail("Missing website asset.", 500)
        body = file.read_bytes()
        mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if file.suffix in (".html", ".js", ".css"):
            mime += "; charset=utf-8"
        self._headers(200, mime, len(body))
        self.wfile.write(body)

    def do_POST(self):
        self._session()
        cleanup()
        path = self._route()
        if path not in ("/api/jobs", "/api/retry", "/api/clear"):
            return self.fail("Not found.", 404)
        origin = self.headers.get("Origin")
        if origin:
            try:
                o = urlsplit(origin)
                if o.netloc.lower() != self.headers.get("Host", "").lower():
                    return self.fail("Cross-site request not allowed.", 403)
            except ValueError:
                return self.fail("Invalid request origin.", 403)
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self.fail("Expected JSON request.", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 16000:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return self.fail("Invalid request body.")
        if path == "/api/jobs":
            ip = self.session  # Rate-limit by anonymous browser session; avoids reverse-proxy IP collisions.
            with LOCK:
                hist = RATE[ip]
                while hist and hist[0] < now() - 3600:
                    hist.popleft()
                if len(hist) >= 40:
                    return self.fail("Too many requests. Try again later.", 429)
                hist.append(now())
            supplied = data.get("urls")
            if isinstance(supplied, str):
                supplied = re.findall(r"https?://[^\s<>\"']+", supplied)
            if not isinstance(supplied, list) or not 1 <= len(supplied) <= MAX_ITEMS_PER_POST:
                return self.fail("Paste 1 to 8 SoundCloud track or playlist URLs.")
            try:
                urls = list(dict.fromkeys(normalise_soundcloud_url(u) for u in supplied))
                jobs = create_jobs(self.session, urls)
            except DownloadError as exc:
                return self.fail(str(exc))
            return self.json({"ok": True, "jobs": jobs}, 202)
        if path == "/api/retry":
            job_id = data.get("id")
            with LOCK:
                j = JOBS.get(job_id)
                if not j or j["owner"] != self.session:
                    return self.fail("Job not found.", 404)
                if j["status"] != "failed":
                    return self.fail("Only failed jobs can be retried.")
                if sum(x["status"] not in ("ready", "failed") for x in JOBS.values()) >= MAX_ACTIVE_GLOBAL:
                    return self.fail("Queue is full. Try again later.", 429)
                j.update(status="queued", progress=0, error="", detail="Waiting in queue", updated=now())
                Path(j["dir"]).mkdir(parents=True, exist_ok=True)
            EXECUTOR.submit(worker, job_id)
            return self.json({"ok": True})
        if path == "/api/clear":
            folders = []
            with LOCK:
                for job_id, j in list(JOBS.items()):
                    if j["owner"] == self.session and j["status"] in ("ready", "failed"):
                        folders.append(j["dir"])
                        del JOBS[job_id]
            for path in folders:
                shutil.rmtree(path, ignore_errors=True)
            return self.json({"ok": True})


def serve(host="0.0.0.0", port=None):
    port = int(port if port is not None else os.getenv("PORT", "10000"))
    WORK.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"CloudSeed Web listening on http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        EXECUTOR.shutdown(wait=False)


if __name__ == "__main__":
    serve()
