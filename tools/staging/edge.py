#!/usr/bin/env python3
"""Minimal loopback-only same-origin edge for isolated FFXIV 2.0 rehearsals.

This is a *small* stdlib-only stand-in for the production reverse proxy. It
serves a freshly built frontend and the stable ``<release-root>/story`` view,
and proxies only ``/api/story/*`` to a loopback WSGI server. It always binds
``127.0.0.1`` (there is intentionally no host option), only talks to the
configured loopback upstream, and never serves files outside ``--dist`` /
``--release-root``. It is a rehearsal tool, not production code.

Routes
------
  /api/story/*                  -> 127.0.0.1:<api-port> (body/query/headers kept)
  /api/* (other), /__staging/*  -> 503 JSON (legacy/unknown backends disabled)
  /story/*                      -> <release-root>/story with cache policy
  /assets/*                     -> <dist>/assets, immutable long cache
  /, /index.html, /log.html     -> <dist>, no-cache
  other existing files          -> <dist>
  other extension-less paths    -> index.html (hash SPA shell, mirrors nginx try_files)
  missing files with extension  -> 404

Cache-Control policy implemented here (see docs/staging.md):
  /story/manifest.json                    no-cache
  /story/translations/...                 no-cache
  /story/choices/...                      no-cache
  /story/prerequisites/...                no-cache
  /story/<release>/...                    public, max-age=31536000, immutable
  /assets/...                             public, max-age=31536000, immutable
  /, /index.html, /log.html               no-cache
  /api/story/...                          passed through from Flask (no-store)
  /api/* others, 404, edge errors         no-store
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import posixpath
import sys
import threading
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}
MIME_OVERRIDES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}
API_PREFIX = "/api/story/"
BLOCKED_PREFIXES = ("/api/", "/__staging/")
MAX_PROXY_BODY = 4 * 1024 * 1024 + 1
LOOPBACK = "127.0.0.1"


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _content_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in MIME_OVERRIDES:
        return MIME_OVERRIDES[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def cache_policy(path: str) -> str | None:
    """Return the staging edge Cache-Control value for a static URL path."""
    if path == "/story/manifest.json":
        return "no-cache"
    if path.startswith(("/story/translations/", "/story/choices/", "/story/prerequisites/")):
        return "no-cache"
    if path.startswith("/story/"):
        return "public, max-age=31536000, immutable"
    if path in ("/", "/index.html", "/log.html"):
        return "no-cache"
    if path.startswith("/assets/"):
        return "public, max-age=31536000, immutable"
    return "public, max-age=86400"


class StagingEdge:
    def __init__(self, *, dist: Path, release_root: Path,
                 api_port: int, access_log: Path | None, proxy_timeout: float = 30.0):
        self.dist = dist.resolve()
        self.release_root = release_root.resolve()
        # Do NOT resolve the stable ``story`` symlink at startup: it points to
        # ``current/view`` and must be followed on every request so an atomic
        # activate/rollback is visible immediately (like nginx's alias lookup).
        self.story_link = self.release_root / "story"
        self.api_port = api_port
        self.proxy_timeout = proxy_timeout
        self.access_log = access_log
        self._log_lock = threading.Lock()

    def log(self, entry: dict) -> None:
        if self.access_log is None:
            return
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        with self._log_lock:
            with open(self.access_log, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")


def make_handler(edge: StagingEdge):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "FFXIVStagingEdge/1.0"
        sys_version = ""

        # ------------------------------------------------------------------ #
        # plumbing
        # ------------------------------------------------------------------ #
        def log_message(self, fmt, *args):  # silence default stderr logging
            return

        def _respond(self, status: int, headers: list[tuple[str, str]], body: bytes,
                     started: float, cache_control: str | None) -> None:
            self.send_response(status)
            sent_cc = None
            for key, value in headers:
                lk = key.lower()
                if lk in HOP_BY_HOP or lk in ("content-length", "server", "date"):
                    continue
                if lk == "cache-control":
                    sent_cc = value
                self.send_header(key, value)
            if cache_control is not None and sent_cc is None:
                self.send_header("Cache-Control", cache_control)
                sent_cc = cache_control
            if sent_cc is None:
                sent_cc = ""
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            if self.command != "HEAD" and body:
                self.wfile.write(body)
            edge.log({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "method": self.command,
                "path": self.path,
                "status": status,
                "cache_control": sent_cc,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            })

        def _plain_error(self, status: int, path: str, started: float) -> None:
            body = _json_bytes({"message": "staging edge: not found", "code": "not_found"}) \
                if status == 404 else _json_bytes({"message": "staging edge error", "code": "edge_error"})
            self._respond(status, [("Content-Type", "application/json; charset=utf-8")],
                          body, started, "no-store")

        def _parse_path(self) -> tuple[str | None, str]:
            raw = urlsplit(self.path).path or "/"
            try:
                decoded = unquote(raw, errors="strict")
            except UnicodeDecodeError:
                return None, raw
            if "\x00" in decoded or "\\" in decoded or not decoded.startswith("/"):
                return None, raw
            segments = decoded.split("/")
            if any(seg == ".." for seg in segments):
                return None, raw
            normalized = posixpath.normpath(decoded)
            if not normalized.startswith("/"):
                return None, raw
            return normalized, raw

        # ------------------------------------------------------------------ #
        # GET/HEAD/POST/... dispatch
        # ------------------------------------------------------------------ #
        def _dispatch(self) -> None:
            started = time.perf_counter()
            path, _raw = self._parse_path()
            if path is None:
                self._plain_error(400, self.path, started)
                return
            if path == "/api/story" or path.startswith(API_PREFIX):
                self._proxy_api(started)
                return
            if any(path.startswith(prefix) for prefix in BLOCKED_PREFIXES):
                body = _json_bytes({
                    "message": "legacy/unknown backend disabled in isolated staging",
                    "code": "legacy_disabled",
                })
                self._respond(503, [("Content-Type", "application/json; charset=utf-8")],
                              body, started, "no-store")
                return
            if self.command not in ("GET", "HEAD"):
                self.send_response(405)
                self.send_header("Allow", "GET, HEAD")
                self.send_header("Content-Type", "application/json; charset=utf-8")
                body = _json_bytes({"message": "staging edge: method not allowed", "code": "method_not_allowed"})
                sent_cc = "no-store"
                self.send_header("Cache-Control", sent_cc)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                if self.command != "HEAD":
                    self.wfile.write(body)
                edge.log({
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "method": self.command,
                    "path": self.path, "status": 405, "cache_control": sent_cc,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                })
                return
            if path == "/story" or path.startswith("/story/"):
                self._serve_story(path, started)
                return
            self._serve_dist(path, started)

        do_GET = _dispatch
        do_HEAD = _dispatch
        do_POST = _dispatch
        do_PUT = _dispatch
        do_DELETE = _dispatch
        do_PATCH = _dispatch
        do_OPTIONS = _dispatch

        # ------------------------------------------------------------------ #
        # static: dist
        # ------------------------------------------------------------------ #
        def _serve_dist(self, path: str, started: float) -> None:
            rel = path.lstrip("/") or "index.html"
            candidate = (edge.dist / rel)
            real = candidate.resolve()
            if _is_within(real, edge.dist) and real.is_file():
                self._serve_file(real, path, started)
                return
            # nginx `try_files $uri $uri/ /index.html`: extension-less paths fall
            # back to the SPA shell. Missing assets (with an extension) 404 so a
            # broken production build cannot be masked during staging.
            if "." not in posixpath.basename(rel) and not path.startswith("/assets/"):
                index = edge.dist / "index.html"
                if index.is_file():
                    self._respond(200, [("Content-Type", _content_type(index))],
                                  index.read_bytes(), started, cache_policy("/"))
                    return
            self._plain_error(404, path, started)

        def _serve_story(self, path: str, started: float) -> None:
            rel = path[len("/story/"):] if path.startswith("/story/") else ""
            if not rel or rel.endswith("/") or any(seg.startswith(".") for seg in rel.split("/")):
                self._plain_error(404, path, started)
                return
            try:
                story_root = edge.story_link.resolve()
            except OSError:
                self._plain_error(404, path, started)
                return
            candidate = story_root / rel
            real = candidate.resolve()
            if not _is_within(real, edge.release_root) or not real.is_file():
                self._plain_error(404, path, started)
                return
            self._serve_file(real, path, started)

        def _serve_file(self, real: Path, url_path: str, started: float) -> None:
            try:
                body = real.read_bytes()
            except OSError:
                self._plain_error(404, url_path, started)
                return
            cc = cache_policy(url_path)
            headers = [
                ("Content-Type", _content_type(real)),
                ("X-Content-Type-Options", "nosniff"),
            ]
            self._respond(200, headers, body, started, cc)

        # ------------------------------------------------------------------ #
        # reverse proxy: /api/story/* -> loopback WSGI only
        # ------------------------------------------------------------------ #
        def _proxy_api(self, started: float) -> None:
            body = b""
            length_header = self.headers.get("Content-Length")
            if length_header is not None:
                try:
                    length = int(length_header)
                except ValueError:
                    self._respond(400, [("Content-Type", "application/json; charset=utf-8")],
                                  _json_bytes({"message": "bad content-length", "code": "bad_request"}),
                                  started, "no-store")
                    return
                if length < 0 or length > MAX_PROXY_BODY:
                    self._respond(413, [("Content-Type", "application/json; charset=utf-8")],
                                  _json_bytes({"message": "staging edge body limit", "code": "payload_too_large"}),
                                  started, "no-store")
                    return
                if length:
                    body = self.rfile.read(length)
            elif self.headers.get("Transfer-Encoding"):
                # Chunked bodies are not forwarded; staging clients always send
                # Content-Length. Refuse instead of silently truncating.
                self._respond(400, [("Content-Type", "application/json; charset=utf-8")],
                              _json_bytes({"message": "staging edge requires content-length", "code": "bad_request"}),
                              started, "no-store")
                return
            headers = {}
            for key, value in self.headers.items():
                lk = key.lower()
                if lk in HOP_BY_HOP or lk in ("host", "content-length"):
                    continue
                headers[key] = value
            headers["Host"] = f"{LOOPBACK}:{edge.api_port}"
            headers["Connection"] = "close"
            if body:
                headers["Content-Length"] = str(len(body))
            conn = HTTPConnection(LOOPBACK, edge.api_port, timeout=edge.proxy_timeout)
            try:
                conn.request(self.command, self.path, body=body if body else None, headers=headers)
                resp = conn.getresponse()
                resp_body = resp.read()
                status = resp.status
                resp_headers = [(k, v) for k, v in resp.getheaders()]
            except Exception as exc:  # noqa: BLE001
                print(f"[edge] upstream error {self.command} {self.path}: {exc!r}", file=sys.stderr, flush=True)
                self._respond(502, [("Content-Type", "application/json; charset=utf-8")],
                              _json_bytes({"message": "staging upstream unavailable", "code": "bad_gateway"}),
                              started, "no-store")
                return
            finally:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
            # Keep upstream headers verbatim (Flask already sends Cache-Control:
            # no-store, nosniff and CORS); only strip hop-by-hop/length and
            # recompute length locally.
            cc = None
            for k, v in resp_headers:
                if k.lower() == "cache-control":
                    cc = v
            if self.command == "HEAD":
                # Let the client see upstream's Content-Length semantics; body is empty.
                headers_here = [(k, v) for k, v in resp_headers if k.lower() != "content-length"]
                self.send_response(status)
                for k, v in headers_here:
                    if k.lower() in HOP_BY_HOP or k.lower() in ("server", "date"):
                        continue
                    self.send_header(k, v)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                edge.log({
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "method": self.command,
                    "path": self.path, "status": status, "cache_control": cc or "",
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                })
                return
            self._respond(status, resp_headers, resp_body, started, cc)

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Minimal loopback-only same-origin staging edge")
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--release-root", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--api-port", required=True, type=int)
    parser.add_argument("--access-log", type=Path, default=None)
    parser.add_argument("--proxy-timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    dist = args.dist.expanduser().resolve()
    release_root = args.release_root.expanduser().resolve()
    if not (dist / "index.html").is_file():
        parser.error(f"dist has no index.html: {dist}")
    if not (release_root / "story").exists():
        parser.error(f"release root has no story view: {release_root}")
    api_port = args.api_port
    if not (1 <= api_port <= 65535):
        parser.error("api-port out of range")

    edge = StagingEdge(
        dist=dist, release_root=release_root, api_port=api_port,
        access_log=args.access_log.expanduser().resolve() if args.access_log else None,
        proxy_timeout=args.proxy_timeout,
    )
    server = ThreadingHTTPServer((LOOPBACK, args.port), make_handler(edge))
    server.daemon_threads = True
    print(f"[edge] listening on http://{LOOPBACK}:{server.server_address[1]} "
          f"dist={dist} release_root={release_root} upstream={LOOPBACK}:{api_port}",
          flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
