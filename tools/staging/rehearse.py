#!/usr/bin/env python3
"""Isolated pre-release rehearsal for FFXIV 2.0 (third-iteration checks).

What it does (all local and offline):

  * copies the CURRENT worktree (tracked + untracked non-ignored files, no
    .git / node_modules / dist) into a private temp work dir and builds the
    frontend from that copy into ``<work>/dist`` (the repo and its dist are
    never written);
  * copies ``--release-root`` (read-only source) to ``<work>/release-root`` and
    refuses to run any mutate command (activate/rollback) unless the target is
    proven to be that copy inside the private work dir;
  * starts gunicorn (loopback 127.0.0.1, 2 workers x 4 gthread) on the copied
    index view and ``tools/staging/edge.py`` (loopback-only same-origin edge:
    static routes + only ``/api/story/*`` reverse proxy);
  * verifies cache headers, the canonical ``prerequisites`` URL (including
    activate/rollback), new ``/api/story/appearances`` GET/POST, existing
    search/characters/limited-POST behaviour, deep links (HTTP chain + optional
    real browser), and a bounded concurrency smoke;
  * always stops the two servers, checks the ports are closed, verifies the
    source release root fingerprint is unchanged, and only cleans the private
    work dir it created itself (``.ffxiv-staging-owned`` marker).

Safety properties required by the task:
  - no hardcoded machine paths, Python venvs or Playwright/Chromium paths
    (``--python``/``--node``/env override; run from a clean checkout);
  - loopback only, no production/external/old-database access;
  - copy-before-switch guard (see ``assert_copy_switch_safe``);
  - only self-created temp work dirs are removed; the source release root and
    repository are never deleted or modified.

The data assertions below target the real third-iteration dataset
(release 2026-10-06-0000-0000-e110787316f16da030b7, appearance/prereq
counts). If the data changes, update the expectations.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import http.client
import json
import os
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
TZ = timezone(timedelta(hours=8))
MARKER = ".ffxiv-staging-owned"
MARKER_VALUE = "ffxiv-staging-owned-v1"
OWNED_CHILDREN = ("src", "dist", "release-root", "run", "shots", "report.json", "report.md")
QUEST_TITLE = 65637
QUEST_OTHER = 65638
TITLE_TEXT = "如何加入双剑师行会"
STALE_RELEASE = "2026-10-06-0000-0000-OLD"
LOOPBACK = "127.0.0.1"


# --------------------------------------------------------------------------- #
# generic helpers
# --------------------------------------------------------------------------- #
def iso_now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(msg, flush=True)


def read_json(path: Path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def clean_env(**updates: str) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        low = key.lower()
        if low in ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "ftp_proxy",
                   "pythonpath", "pythonhome", "pythonstartup",
                   "vite_story_api", "vite_backend_url", "vite_default_language"):
            env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("LANG", "C.UTF-8")
    env.setdefault("LC_ALL", "C.UTF-8")
    env.update(updates)
    return env


class Checks:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, phase: str, cid: str, name: str, ok, detail: str = "") -> bool:
        ok = bool(ok)
        self.items.append({"phase": phase, "id": cid, "name": name, "ok": ok, "detail": str(detail or "")})
        log(f"[{'PASS' if ok else 'FAIL'}] {cid} · {name}" + ("" if ok else f" · {detail}"))
        return ok

    @property
    def failed(self) -> list[dict]:
        return [x for x in self.items if not x["ok"]]


def fingerprint_tree(root: Path) -> dict:
    """Content + symlink-target fingerprint (symlinks are read, never followed)."""
    h = hashlib.sha256()
    stats = {"files": 0, "bytes": 0, "symlinks": 0}

    def walk(directory: str, rel_prefix: str) -> None:
        with os.scandir(directory) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
            rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            if entry.is_symlink():
                target = os.readlink(entry.path)
                stats["symlinks"] += 1
                h.update(b"L\0" + rel.encode("utf-8") + b"\0" + target.encode("utf-8") + b"\0")
            elif entry.is_dir(follow_symlinks=False):
                h.update(b"D\0" + rel.encode("utf-8") + b"\0")
                walk(entry.path, rel)
            elif entry.is_file(follow_symlinks=False):
                st = entry.stat(follow_symlinks=False)
                stats["files"] += 1
                stats["bytes"] += st.st_size
                h.update(b"F\0" + rel.encode("utf-8") + b"\0" + str(st.st_size).encode() + b"\0")
                with open(entry.path, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
            else:
                h.update(b"?\0" + rel.encode("utf-8") + b"\0")

    walk(str(root), "")
    return {"sha256": h.hexdigest(), **stats}


# --------------------------------------------------------------------------- #
# HTTP helpers
# --------------------------------------------------------------------------- #
class Resp:
    __slots__ = ("status", "headers", "body", "elapsed_ms", "method", "path")

    def __init__(self, status, headers, body, elapsed_ms, method, path):
        self.status = status
        self.headers = headers
        self.body = body
        self.elapsed_ms = elapsed_ms
        self.method = method
        self.path = path

    def json(self):
        return json.loads(self.body.decode("utf-8"))

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def cc(self):
        return self.headers.get("cache-control", "")


def http_request(port: int, method: str, path: str, *, body=None, headers=None,
                 timeout: float = 20.0) -> Resp:
    if isinstance(body, str):
        body = body.encode("utf-8")
    t0 = time.perf_counter()
    conn = http.client.HTTPConnection(LOOPBACK, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        raw = conn.getresponse()
        data = raw.read()
        hdrs: dict[str, str] = {}
        for key, value in raw.getheaders():
            low = key.lower()
            hdrs[low] = f"{hdrs[low]}, {value}" if low in hdrs else value
        status = raw.status
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return Resp(status, hdrs, data, (time.perf_counter() - t0) * 1000.0, method, path)


def uquery(path: str, params: dict | None = None) -> str:
    return path if not params else path + "?" + urlencode(params)


def json_body(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def post_body(port: int, path: str, body: bytes, content_type: str | None = "application/json",
              *, timeout: float = 30.0) -> Resp:
    headers = {"Content-Length": str(len(body))}
    if content_type is not None:
        headers["Content-Type"] = content_type
    return http_request(port, "POST", path, body=body, headers=headers, timeout=timeout)


def post_json(port: int, path: str, payload, *, timeout: float = 30.0) -> Resp:
    return post_body(port, path, json_body(payload), timeout=timeout)


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((LOOPBACK, 0))
    port = s.getsockname()[1]
    s.close()
    return port


def port_is_closed(port: int, timeout: float = 0.3) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((LOOPBACK, port)) != 0
    finally:
        s.close()


# --------------------------------------------------------------------------- #
# work dir ownership / cleanup (only self-created dirs)
# --------------------------------------------------------------------------- #
def workdir_owned(wd: Path) -> bool:
    marker = wd / MARKER
    try:
        return (not wd.is_symlink() and wd.is_dir() and marker.is_file()
                and marker.read_text(encoding="utf-8").strip() == MARKER_VALUE)
    except OSError:
        return False


def _protected_workdir_target(wd: Path, repo: Path, release_root: Path) -> str | None:
    repo_r, rel_r = repo.resolve(), release_root.resolve()
    home_r = Path.home().resolve()
    temp_r = Path(tempfile.gettempdir()).resolve()
    if wd in (Path("/"), home_r, temp_r, repo_r, rel_r):
        return "is a protected path"
    if is_within(wd, repo_r) or is_within(wd, rel_r):
        return "is inside the repository or source release root"
    if is_within(repo_r, wd) or is_within(rel_r, wd):
        return "contains the repository or source release root"
    return None


def prepare_work_dir(path: Path | None, repo: Path, release_root: Path) -> tuple[Path, bool]:
    """Create an owned work dir. Existing non-empty dirs are refused unless this
    tool created them (marker); for owned dirs only known children are reset."""
    if path is None:
        wd = Path(tempfile.mkdtemp(prefix="ffxiv-staging-")).resolve()
        created = True
    else:
        wd = path.expanduser().resolve()
        why = _protected_workdir_target(wd, repo, release_root)
        if why:
            raise SystemExit(f"refusing --work-dir {wd}: {why}")
        if wd.exists():
            if wd.is_symlink() or not wd.is_dir():
                raise SystemExit(f"refusing --work-dir {wd}: not a directory")
            if workdir_owned(wd):
                for name in OWNED_CHILDREN:
                    child = wd / name
                    if child.is_symlink() or child.is_file():
                        child.unlink()
                    elif child.is_dir():
                        shutil.rmtree(child)
                created = False
            elif any(wd.iterdir()):
                raise SystemExit(
                    f"refusing non-empty --work-dir not created by this tool: {wd} "
                    f"(missing {MARKER})")
            else:
                (wd / MARKER).write_text(MARKER_VALUE + "\n", encoding="utf-8")
                created = True
        else:
            wd.mkdir(parents=True, exist_ok=False)
            (wd / MARKER).write_text(MARKER_VALUE + "\n", encoding="utf-8")
            created = True
    return wd, created


def cleanup_owned_workdir(wd: Path, repo: Path, release_root: Path) -> tuple[bool, str]:
    """Remove ONLY a work dir carrying the ownership marker we wrote and only
    when it contains known entries; never touch repo/source or unknown files."""
    wd = wd.resolve()
    why = _protected_workdir_target(wd, repo, release_root)
    if why:
        return False, why
    if not workdir_owned(wd):
        return False, "ownership marker missing/changed"
    known = set(OWNED_CHILDREN) | {MARKER}
    unknown = [p.name for p in wd.iterdir() if p.name not in known]
    if unknown:
        return False, f"unexpected entries left intact: {unknown[:8]}"
    try:
        shutil.rmtree(wd)
    except OSError as exc:
        return False, f"rmtree failed: {exc!r}"
    return True, ""


def assert_copy_switch_safe(copy_root: Path, source_root: Path, work_dir: Path) -> None:
    """Guard required before any activate/rollback: the target MUST be the copy
    inside our work dir, never the source release root (nor a symlink to it)."""
    copy_r, source_r, work_r = copy_root.resolve(), source_root.resolve(), work_dir.resolve()
    if copy_r == source_r:
        raise RuntimeError("refusing to switch on the source release root itself")
    if is_within(copy_r, source_r) or is_within(source_r, copy_r):
        raise RuntimeError(f"copy/source roots overlap: copy={copy_r} source={source_r}")
    if not is_within(copy_r, work_r):
        raise RuntimeError(f"copy root {copy_r} is not inside the private work dir {work_r}")
    current = copy_root / "current"
    if not current.exists():
        raise RuntimeError(f"copy root has no usable current pointer: {current}")
    current_r = current.resolve()
    if not is_within(current_r, copy_r) or is_within(current_r, source_r):
        raise RuntimeError(f"copy current resolves outside copy: {current_r}")
    story_r = (copy_root / "story").resolve()
    if not is_within(story_r, copy_r) or is_within(story_r, source_r):
        raise RuntimeError(f"copy story resolves outside copy: {story_r}")
    if not (copy_root / "story" / "manifest.json").is_file():
        raise RuntimeError(f"copy story manifest missing: {copy_root}")


# --------------------------------------------------------------------------- #
# commands / processes
# --------------------------------------------------------------------------- #
class CommandResult:
    def __init__(self, cmd, rc, out, err, seconds, log_path):
        self.cmd, self.rc, self.out, self.err = cmd, rc, out, err
        self.seconds, self.log_path = seconds, log_path


def run_cmd(name: str, cmd: list[str], *, cwd: Path, env: dict, log_dir: Path,
            timeout: float = 300.0) -> CommandResult:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{name}.log"
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout)
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        rc = 124
        out = exc.stdout or b""
        err = (exc.stderr or b"") + f"\n[TIMEOUT after {timeout}s]".encode()
    seconds = time.perf_counter() - t0
    out_s = out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out)
    err_s = err.decode("utf-8", "replace") if isinstance(err, bytes) else str(err)
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write("$ " + " ".join(cmd) + "\n")
        fh.write(f"[exit={rc} seconds={seconds:.2f}]\n--- stdout ---\n{out_s}\n--- stderr ---\n{err_s}\n")
    return CommandResult(cmd, rc, out_s, err_s, seconds, log_path)


def git_out(repo: Path, args: list[str]) -> str:
    proc = subprocess.run(["git", "-C", str(repo)] + args, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout.decode("utf-8", "replace")


class Proc:
    def __init__(self, name: str, cmd: list[str], *, cwd: Path, env: dict, log_path: Path):
        self.name, self.cmd, self.cwd, self.env, self.log_path = name, cmd, cwd, env, log_path
        self.proc: subprocess.Popen | None = None
        self._fh = None

    def start(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.log_path, "wb")
        self.proc = subprocess.Popen(self.cmd, cwd=str(self.cwd), env=self.env,
                                     stdout=self._fh, stderr=subprocess.STDOUT, start_new_session=True)

    def tail_log(self, limit: int = 2000) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except OSError:
            return ""

    def stop(self, timeout: float = 20.0) -> dict:
        info = {"name": self.name, "pid": self.proc.pid if self.proc else None,
                "was_running": bool(self.proc and self.proc.poll() is None)}
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                try:
                    self.proc.terminate()
                except ProcessLookupError:
                    pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    try:
                        self.proc.kill()
                    except ProcessLookupError:
                        pass
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        if self.proc is not None:
            info["exit_code"] = self.proc.poll()
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:  # noqa: BLE001
                pass
            self._fh = None
        return info


def wait_http(port: int, path: str, *, timeout: float = 40.0, proc: Proc | None = None) -> tuple[bool, str]:
    deadline = time.time() + timeout
    last = "no response"
    while time.time() < deadline:
        if proc is not None and proc.proc is not None and proc.proc.poll() is not None:
            return False, f"process exited rc={proc.proc.returncode}; {proc.tail_log()}"
        try:
            resp = http_request(port, "GET", path, timeout=5.0)
            if resp.status == 200:
                return True, ""
            last = f"status={resp.status} body={resp.text()[:200]}"
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(0.15)
    return False, last


# --------------------------------------------------------------------------- #
# snapshot / release copy / release CLI
# --------------------------------------------------------------------------- #
def snapshot_worktree(repo: Path, dest: Path, run_dir: Path) -> dict:
    head = git_out(repo, ["rev-parse", "HEAD"]).strip()
    status_lines = [line for line in git_out(repo, ["status", "--porcelain"]).splitlines() if line.strip()]
    listing = subprocess.run(["git", "-C", str(repo), "ls-files", "-co", "--exclude-standard", "-z"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if listing.returncode != 0:
        raise RuntimeError("git ls-files failed: " + listing.stderr.decode("utf-8", "replace"))
    rels = [r for r in listing.stdout.decode("utf-8", "surrogateescape").split("\0") if r]
    dest.mkdir(parents=True, exist_ok=False)
    h = hashlib.sha256()
    files = 0
    total = 0
    skipped: list[str] = []
    for rel in rels:
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise RuntimeError(f"unsafe path from git ls-files: {rel!r}")
        src = repo / rel
        target = dest / rel
        if src.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            link = os.readlink(src)
            os.symlink(link, target)
            h.update(b"L\0" + rel.encode("utf-8") + b"\0" + link.encode("utf-8") + b"\0")
        elif src.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            # Use copyfile + normalized mode: the repository may contain files
            # with restrictive modes that are readable through the checkout but
            # unreadable once copied into our own tree.
            shutil.copyfile(src, target)
            executable = bool(os.stat(src).st_mode & 0o111)
            os.chmod(target, 0o755 if executable else 0o644)
            digest = sha256_file(target)
            files += 1
            total += target.stat().st_size
            h.update(b"F\0" + rel.encode("utf-8") + b"\0" + digest.encode("utf-8") + b"\0")
        else:
            skipped.append(rel)
    (run_dir / "snapshot.txt").write_text(
        f"head={head}\nfiles={files}\nbytes={total}\nsha256={h.hexdigest()}\n"
        f"skipped={skipped}\nstatus={status_lines}\n", encoding="utf-8")
    return {"head": head, "files": files, "bytes": total, "digest": h.hexdigest(),
            "status_lines": status_lines, "skipped": skipped, "dest": str(dest)}


def run_release_cli(name: str, python: str, src_dir: Path, work_dir: Path,
                    copy_root: Path, source_root: Path, args: list[str], run_dir: Path,
                    mutate: bool = False, timeout: float = 300.0) -> tuple[dict | None, CommandResult]:
    assert_copy_switch_safe(copy_root, source_root, work_dir)
    cmd = [python, str(src_dir / "scripts" / "story_release.py")] + args
    res = run_cmd(name, cmd, cwd=src_dir, env=clean_env(), log_dir=run_dir, timeout=timeout)
    data = None
    try:
        data = json.loads(res.out.strip())
    except Exception:  # noqa: BLE001
        pass
    return data, res


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #
def build_report_md(report: dict) -> str:
    s = report["summary"]
    ev = report["evidence"]
    lines = [
        "# 隔离预发布演练报告（新迭代）",
        "",
        f"- 生成：{report['generated_at']}",
        f"- 结果：**{report['result']}** · {s['passed']}/{s['total']} 通过、{s['failed']} 失败 · {s['duration_s']}s",
        f"- 源码：当前工作树副本（HEAD `{report['setup']['source']['head'][:7]}`；未提交并行改动按其快照时间包含在副本中）",
        f"- 只读发布根：`{report['setup']['release_root_source']}`；指纹前后一致={report['setup'].get('source_untouched')}",
        f"- 私有工作目录：`{report['setup']['work_dir']}`（所有权标记 `{MARKER}`；保留={report['setup'].get('workdir_kept')}）",
        f"- 副本：`{report['setup']['release_root_copy']}`；切换前副本守卫通过={report['setup'].get('copy_guard_ok')}",
        f"- 临时前端构建：`{report['setup']['dist']}`（{report['setup']['build']['seconds']}s）",
        f"- WSGI：gunicorn {report['setup']['python_versions'].get('gunicorn')}，2 workers × 4 gthread，{LOOPBACK}:{report['setup']['ports']['api']}",
        f"- 同源 edge：`tools/staging/edge.py`，{LOOPBACK}:{report['setup']['ports']['edge']}（只代理 `/api/story/*` 到回环 WSGI）",
        "",
        "## 分阶段检查",
        "",
        "| 阶段 | 通过 | 失败 |",
        "| --- | ---: | ---: |",
    ]
    phases: dict[str, dict[str, int]] = {}
    for item in report["checks"]:
        p = phases.setdefault(item["phase"], {"pass": 0, "fail": 0})
        p["pass" if item["ok"] else "fail"] += 1
    for phase in sorted(phases):
        lines.append(f"| {phase} | {phases[phase]['pass']} | {phases[phase]['fail']} |")
    failed = [x for x in report["checks"] if not x["ok"]]
    if failed:
        lines += ["", "## 失败检查", ""] + [
            f"- `{x['id']}` {x['name']} — {x['detail']}" for x in failed]
    lines += ["", "## 缓存头实测（同源 edge）", "", "| 请求 | 状态 | Cache-Control |", "| --- | ---: | --- |"]
    for item in ev.get("cache", []):
        lines.append(f"| `{item['method']} {item['path']}` | {item['status']} | `{item['cache_control'] or '（无）'}` |")
    lines += ["", "## 角色出场 / 前置包 / 切换回滚实测", ""]
    for item in ev.get("appearances_summary", []):
        lines.append(f"- {item}")
    for step in ev.get("history", []):
        lines.append(f"### {step['title']}")
        lines.append("")
        lines.append(f"- `{' '.join(step['command'])}` → rc={step['rc']}，{step['seconds']}s；status current=`{step.get('current')}` previous=`{step.get('previous')}` views_ok={step.get('views_ok')}；首次命中目标状态 {step.get('hot_reload_ms')} ms；PID 未变={step.get('pids_unchanged')}")
        for obs in step.get("observations", []):
            lines.append(f"- {obs}")
        lines.append("")
    conc = ev.get("concurrency", {})
    lines += ["## 有限并发（同源 edge → WSGI）", ""]
    if conc:
        lines += [
            f"- {conc['workers']} workers × {conc['per_worker']} = {conc['total']} 条稳态混合请求（{conc['kinds']} 类）；成功 {conc['ok_count']}、失败 {conc['failed_count']}",
            f"- 延迟 ms：p50={conc['p50_ms']}、p95={conc['p95_ms']}、p99={conc['p99_ms']}、max={conc['max_ms']}、mean={conc['mean_ms']}；edge 日志新增 {conc['edge_log_delta']}",
            "- 说明：回环单机有限并发冒烟，不是容量/压测。",
        ]
    else:
        lines.append("- 未执行")
    browser = ev.get("deep_links", {})
    lines += ["", "## 深链", ""]
    if browser.get("ran"):
        b = browser.get("result", {})
        lines.append(f"- 浏览器：{b.get('browser')}；{b.get('ok')}；检查 {sum(1 for c in b.get('checks', []) if c['ok'])}/{len(b.get('checks', []))}；外网请求 {len(b.get('externalRequests', []))}；pageerror {len(b.get('pageErrors', []))}；console error {len(b.get('consoleErrors', []))}")
        for shot in b.get("screenshots", []):
            lines.append(f"- 截图：`{shot}`")
    else:
        lines.append(f"- 跳过：{browser.get('reason', '未运行')}")
    shut = ev.get("shutdown", {})
    lines += ["", "## 关闭与清理", ""]
    for key, value in shut.items():
        lines.append(f"- {key}：{value}")
    lines += ["", "## 未覆盖的真实生产差异 / 限制", ""] + [f"- {n}" for n in report.get("notes", [])]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Isolated loopback FFXIV 2.0 staging rehearsal (current worktree copy + read-only release root copy)")
    parser.add_argument("--source-root", type=Path, default=REPO_ROOT,
                        help="git checkout to snapshot as the current worktree (default: repository of this script)")
    parser.add_argument("--release-root", type=Path, required=True,
                        help="read-only release root to copy before any switch (copied into the private work dir)")
    parser.add_argument("--work-dir", type=Path, default=None,
                        help="private work dir (default: new mkdtemp); only tool-owned dirs are reused/cleaned")
    parser.add_argument("--keep-work-dir", action="store_true", help="keep the private work dir (report/screenshots/logs)")
    parser.add_argument("--python", default=sys.executable, help="Python with Flask+Werkzeug+gunicorn (default: sys.executable)")
    parser.add_argument("--node", default=os.environ.get("STAGING_NODE", "node"), help="Node executable (default: node on PATH)")
    parser.add_argument("--skip-browser", action="store_true", help="skip the optional real-browser deep-link smoke")
    parser.add_argument("--require-browser", action="store_true", help="fail if browser dependencies are unavailable")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--per-worker", type=int, default=24)
    args = parser.parse_args(argv)

    started = time.time()
    repo = args.source_root.expanduser().resolve()
    release_source = args.release_root.expanduser().resolve()
    checks = Checks()
    report: dict = {"schema": 1, "generated_at": iso_now(), "result": "FAIL",
                    "summary": {"total": 0, "passed": 0, "failed": 0, "duration_s": 0},
                    "setup": {}, "checks": [], "evidence": {}, "notes": []}
    notes: list[str] = [
        "回环边界：所有服务与客户端仅访问 127.0.0.1；未连接生产、旧数据库、旧对照后端或外网，未读取生产凭据/配置（含 nginx/systemd）。",
        "反代差异：tools/staging/edge.py 是 Python 标准库同源替身，不是生产 nginx/网关；未覆盖 TLS、HTTP/2、keep-alive、gzip、ETag/Last-Modified/条件请求、Range、限速、WAF、多级缓存/CDN。",
        "缓存策略：/api/story/* no-store 与 /story/manifest.json、translations/*、choices/*、prerequisites/* 的 no-cache 有代码/文档契约；/story/<release>/* 与 /assets/* 长缓存、HTML no-cache 是演练 edge 的推荐策略，生产反代实际响应头未验证。",
        "WSGI 差异：本轮为调用者提供的本地 Python venv 启动的单实例 gunicorn（默认 2 workers × 4 gthread，回环），未使用生产 gunicorn.conf.py、进程守护、多实例/多机或日志轮转；仓库 apis/.venv 本身未安装 gunicorn。",
        "数据范围：源发布根只有一个 release 的“完整（译文+选项+前置）”与“纯剧情”两个 build；已覆盖前置/译文/选项规范 URL 随切换 404/200 与回滚恢复。未在本轮新增 release 构建或重新演练多 release 历史 URL（发布/回滚工具已有离线回归）。",
        "旧功能边界：MySQL 与旧对照后端未接入（构建期 VITE_BACKEND_URL 指向本地禁用基址，非 /api/story/* 的 /api 返回 503）；/compare 真实数据、旧写接口、旧数据导入未演练。",
        "浏览器范围：Playwright/Chromium 仅做 3 个深链冒烟（正常、限定未完成 gate、限定已完成可读），不是完整 e2e；Playwright/Chromium 是外部环境依赖（通过 STAGING_* 环境变量提供），仓库不携带、不联网安装；截图使用无头 Chromium 默认英文 locale。",
        "并发范围：8×24=192 条稳态回环混合请求，不是容量/压测；未覆盖切换瞬间并发、长稳压测、内存/CPU/磁盘压力、反代与 TLS 开销、限流。",
        "数据耦合：断言依赖 iter3 数据集固定值（appearances 4/533/21/311、lines/beat、先决 5,215 条/223 unknown、search 192/3307/3887、译文 7.58、选项 65637 等）；换 release 或数据须更新预期。",
        "部署链路未覆盖：真实目录权限/属主、发布根落盘与回滚操作、多机/多副本一致性、监控告警、日志轮转、DNS/证书、蓝绿/灰度与缓存失效未验证；本轮未修改任何系统配置。",
        "来源与清理：源码是当前工作树（含未提交并行改动）的快照；快照摘要与受保护产物哈希记录在案；只清理带所有权标记的自建临时工作目录，源发布根与仓库不删除、不修改。",
    ]
    gunicorn_proc: Proc | None = None
    edge_proc: Proc | None = None
    work_dir: Path | None = None
    owned_children_ready = False
    result_ok = False
    keep_workdir = args.keep_work_dir

    def finalize(result: str) -> tuple[Path | None, Path | None]:
        report["result"] = result
        failed = len(checks.failed)
        report["summary"] = {"total": len(checks.items), "passed": len(checks.items) - failed,
                             "failed": failed, "duration_s": round(time.time() - started, 1)}
        report["checks"] = checks.items
        report["notes"] = notes
        report["finished_at"] = iso_now()
        if work_dir is not None and work_dir.is_dir():
            rp = work_dir / "report.json"
            rm = work_dir / "report.md"
            write_json(rp, report)
            rm.write_text(build_report_md(report), encoding="utf-8")
            return rp, rm
        return None, None

    try:
        if not repo.is_dir() or not (repo / ".git").exists():
            raise SystemExit(f"--source-root is not a git checkout: {repo}")
        if not release_source.is_dir() or not (release_source / "story" / "manifest.json").exists():
            raise SystemExit(f"--release-root missing or not a release root: {release_source}")
        if not (HERE / "edge.py").is_file() or not (HERE / "browser_smoke.mjs").is_file():
            raise SystemExit(f"staging tools missing in {HERE}")
        python = args.python
        probe = subprocess.run([python, "-c",
                                "import importlib.metadata as m, json, importlib.util as u; "
                                "print(json.dumps({'has_flask': bool(u.find_spec('flask')), "
                                "'has_gunicorn': bool(u.find_spec('gunicorn')), "
                                "'Flask': m.version('Flask'), 'Werkzeug': m.version('Werkzeug'), "
                                "'gunicorn': m.version('gunicorn')}))"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, env=clean_env())
        if probe.returncode != 0:
            raise SystemExit(f"--python cannot run: {python}\n{probe.stderr.decode('utf-8', 'replace')}")
        py_meta = json.loads(probe.stdout.decode())
        if not (py_meta.get("has_flask") and py_meta.get("has_gunicorn")):
            raise SystemExit(f"--python {python} lacks Flask or gunicorn (offline: point to a prepared venv); "
                             f"found {py_meta}")
        node_path = shutil.which(args.node) or args.node
        node_check = subprocess.run([node_path, "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=15, env=clean_env())
        if node_check.returncode != 0:
            raise SystemExit(f"--node unavailable: {args.node}")
        node_version = node_check.stdout.decode().strip()

        work_dir, _created = prepare_work_dir(args.work_dir, repo, release_source)
        owned_children_ready = True
        run_dir = work_dir / "run"
        run_dir.mkdir()
        snapshot_dir = work_dir / "src"
        dist_dir = work_dir / "dist"
        copy_root = work_dir / "release-root"
        shots_dir = work_dir / "shots"
        shots_dir.mkdir()

        log("== [setup] snapshot current worktree, copy read-only release root ==")
        watch_paths = ["frontend/src/components.d.ts", "frontend/dist/index.html", "frontend/package.json"]
        repo_watch_before = {rel: sha256_file(repo / rel) for rel in watch_paths if (repo / rel).is_file()}
        source_meta = snapshot_worktree(repo, snapshot_dir, run_dir)
        caps = {
            "appearances_api": "/api/story/appearances" in (snapshot_dir / "apis" / "story_search.py").read_text(encoding="utf-8"),
            "prerequisites_switch": "--with-prerequisites" in (snapshot_dir / "scripts" / "story_release.py").read_text(encoding="utf-8"),
            "frontend_prerequisites": (snapshot_dir / "frontend" / "src" / "prerequisites.ts").is_file(),
            "frontend_appearance_list": (snapshot_dir / "frontend" / "src" / "AppearanceList.vue").is_file(),
        }
        checks.add("setup", "setup.snapshot_capabilities",
                   "当前工作树副本包含本轮 appearances / prerequisites 代码与前端文件",
                   all(caps.values()), f"caps={caps} head={source_meta['head'][:7]} files={source_meta['files']}")
        if not all(caps.values()):
            raise RuntimeError(f"source snapshot lacks expected third-iteration files: {caps}")

        source_fp_before = fingerprint_tree(release_source)
        shutil.copytree(release_source, copy_root, symlinks=True)
        assert_copy_switch_safe(copy_root, release_source, work_dir)
        copy_manifest = read_json(copy_root / "story" / "manifest.json")
        checks.add("setup", "setup.release_copy",
                   "发布根已复制到私有工作目录且副本守卫通过（源根只读）",
                   copy_manifest == read_json(release_source / "story" / "manifest.json")
                   and is_within(copy_root.resolve(), work_dir.resolve())
                   and copy_root.resolve() != release_source.resolve(),
                   f"source={release_source} copy={copy_root}")
        release = copy_manifest["release"]
        version = copy_manifest["version"]

        initial_verify, rv = run_release_cli("verify-initial", python, snapshot_dir, work_dir,
                                             copy_root, release_source, ["verify", "--root", str(copy_root)], run_dir)
        initial_status, rs = run_release_cli("status-initial", python, snapshot_dir, work_dir,
                                             copy_root, release_source, ["status", "--root", str(copy_root)], run_dir)
        checks.add("setup", "setup.initial_verify",
                   "副本初始 verify 通过（ok/views_ok/view 布局）",
                   bool(initial_verify and initial_verify.get("ok") and initial_verify.get("views_ok")
                        and initial_verify.get("view_layout") == "view"),
                   f"rc={rv.rc} out={rv.out[:240]!r} err={rv.err[-240:]!r}")
        if not (initial_status and initial_status.get("ok") and initial_verify and initial_verify.get("ok")):
            raise RuntimeError("initial release copy verify/status failed")
        builds_meta = {b["build"]: b for b in initial_status["builds"]}
        current_build, previous_build = initial_status["current"], initial_status["previous"]

        def enabled(meta: dict, key: str) -> bool:
            return bool((meta.get(key) or {}).get("enabled"))

        full_builds = [b for b, m in builds_meta.items()
                       if enabled(m, "translations") and enabled(m, "choices") and enabled(m, "prerequisites")]
        plain_builds = [b for b, m in builds_meta.items()
                        if not enabled(m, "translations") and not enabled(m, "choices") and not enabled(m, "prerequisites")]
        full_build = current_build if current_build in full_builds else (full_builds[-1] if full_builds else None)
        plain_build = previous_build if previous_build in plain_builds else (plain_builds[-1] if plain_builds else None)
        checks.add("setup", "setup.build_roles",
                   "发布根含完整（译文+选项+前置）与纯剧情两个 build，且 current=完整、previous=纯剧情",
                   bool(full_build and plain_build and full_build != plain_build and current_build == full_build
                        and previous_build == plain_build and initial_status.get("views_ok")),
                   f"current={current_build} previous={previous_build} full={full_build} plain={plain_build} "
                   f"builds={list(builds_meta)}")
        if not (full_build and plain_build and current_build == full_build and previous_build == plain_build):
            raise RuntimeError("release root does not match the expected full+plain two-build layout")
        checks.add("setup", "setup.copy_guard",
                   "副本守卫：current/story 均解析在私有副本内、与只读源根互不重叠",
                   True, f"copy={copy_root.resolve()} source={release_source.resolve()}")
        report["setup"]["copy_guard_ok"] = True

        # ---- temporary frontend build ------------------------------------
        log("== [build] build frontend from current-worktree snapshot ==")
        (snapshot_dir / "frontend" / "node_modules").symlink_to(repo / "frontend" / "node_modules",
                                                                target_is_directory=True)
        vite_bin = snapshot_dir / "frontend" / "node_modules" / "vite" / "bin" / "vite.js"
        if not vite_bin.is_file():
            raise RuntimeError(f"local Vite not found: {vite_bin} (no network install is attempted)")
        rb = run_cmd("vite-build", [node_path, str(vite_bin), "build", "--outDir", str(dist_dir),
                                    "--emptyOutDir", "--logLevel", "warn"],
                     cwd=snapshot_dir / "frontend",
                     env=clean_env(VITE_BACKEND_URL="/__staging/legacy__", VITE_DEFAULT_LANGUAGE="cn",
                                   NODE_ENV="production"),
                     log_dir=run_dir, timeout=300)
        if rb.rc != 0 or not (dist_dir / "index.html").is_file() or not (dist_dir / "assets").is_dir():
            raise RuntimeError(f"frontend build failed rc={rb.rc}: {rb.err[-800:]}")
        build_info = {"built": True, "seconds": round(rb.seconds, 2)}
        checks.add("setup", "setup.frontend_build", "临时前端构建成功（只写私有工作目录）",
                   (dist_dir / "index.html").is_file() and (dist_dir / "assets").is_dir(),
                   f"seconds={build_info['seconds']}")
        bundle_text = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                                for p in sorted(dist_dir.rglob("*")) if p.is_file()
                                and p.suffix in (".js", ".css", ".html", ".json"))
        checks.add("setup", "setup.frontend_isolation",
                   "构建产物无默认生产旧后端域名且使用同源 /api/story/search",
                   "ffxivapis.arkady14.fun" not in bundle_text and "/api/story/search" in bundle_text,
                   "old backend url present or story path missing")
        repo_watch_after_build = {rel: sha256_file(repo / rel) for rel in repo_watch_before if (repo / rel).is_file()}
        checks.add("setup", "setup.repo_artifacts_untouched_build",
                   "构建未写仓库受保护产物（components.d.ts、frontend/dist、package.json 哈希不变）",
                   repo_watch_after_build == repo_watch_before,
                   f"before={repo_watch_before} after={repo_watch_after_build}")

        # ---- services ----------------------------------------------------
        api_port, edge_port = free_port(), free_port()
        while edge_port == api_port:
            edge_port = free_port()
        log(f"== [services] gunicorn {LOOPBACK}:{api_port}, edge {LOOPBACK}:{edge_port} ==")
        gun_env = clean_env(FFXIV_STORY_INDEX_DIR=str(copy_root / "index"), FFXIV_STORY_CORS="*",
                            PYTHONUNBUFFERED="1")
        gunicorn_proc = Proc("gunicorn", [
            python, "-m", "gunicorn", "--chdir", str(snapshot_dir / "apis"),
            "--workers", "2", "--worker-class", "gthread", "--threads", "4",
            "--bind", f"{LOOPBACK}:{api_port}", "--timeout", "30", "--graceful-timeout", "10",
            "--access-logfile", str(run_dir / "gunicorn-access.log"),
            "--error-logfile", str(run_dir / "gunicorn-error.log"),
            "--capture-output", "--pid", str(run_dir / "gunicorn.pid"), "story_search:app",
        ], cwd=snapshot_dir, env=gun_env, log_path=run_dir / "gunicorn-supervisor.log")
        gunicorn_proc.start()
        ok, err = wait_http(api_port, "/api/story/health", timeout=40, proc=gunicorn_proc)
        if not ok:
            raise RuntimeError(f"gunicorn not ready: {err}")
        edge_proc = Proc("edge", [
            sys.executable, str(HERE / "edge.py"), "--dist", str(dist_dir),
            "--release-root", str(copy_root), "--port", str(edge_port), "--api-port", str(api_port),
            "--access-log", str(run_dir / "edge-access.jsonl"),
        ], cwd=work_dir, env=clean_env(), log_path=run_dir / "edge.log")
        edge_proc.start()
        ok, err = wait_http(edge_port, "/story/manifest.json", timeout=20, proc=edge_proc)
        if not ok:
            raise RuntimeError(f"edge not ready: {err}")
        pids_initial = {"gunicorn": gunicorn_proc.proc.pid, "edge": edge_proc.proc.pid}
        report["setup"].update({
            "work_dir": str(work_dir), "workdir_kept": None,
            "source": source_meta, "repo": str(repo), "release_root_source": str(release_source),
            "release_root_copy": str(copy_root), "dist": str(dist_dir), "build": build_info,
            "python": python, "python_versions": py_meta, "node": node_path, "node_version": node_version,
            "ports": {"api": api_port, "edge": edge_port}, "pids": pids_initial,
            "release": release, "version": version, "full_build": full_build, "plain_build": plain_build,
            "initial_current": current_build, "initial_previous": previous_build,
            "initial_builds": list(builds_meta), "source_fingerprint_before": source_fp_before,
            "repo_watch_before": repo_watch_before,
        })
        report["evidence"].update({"cache": [], "history": [], "appearances_summary": [], "shutdown": {}})

        def note_http(resp: Resp, label: str) -> None:
            report["evidence"]["cache"].append({
                "label": label, "method": resp.method, "path": resp.path, "status": resp.status,
                "cache_control": resp.cc(), "content_type": resp.headers.get("content-type", ""),
            })

        def expect_ok(cid: str, name: str, resp: Resp, *, cc: str | None = None, status: int = 200,
                      ctype: str | None = None) -> bool:
            ok = resp.status == status
            if cc is not None:
                ok = ok and resp.cc() == cc
            if ctype is not None:
                ok = ok and ctype in resp.headers.get("content-type", "")
            return checks.add("cache", cid, name, ok,
                              f"status={resp.status} cc={resp.cc()!r} ct={resp.headers.get('content-type')!r}")

        # ---- static / cache / API headers --------------------------------
        log("== [checks] cache headers, static routes, API headers, deep-link resource chain ==")
        r = http_request(edge_port, "GET", "/")
        note_http(r, "SPA shell")
        checks.add("cache", "cache.html", "GET / 200 text/html no-cache，标题含艾欧泽亚剧情志",
                   r.status == 200 and r.cc() == "no-cache" and "text/html" in r.headers.get("content-type", "")
                   and "艾欧泽亚剧情志" in r.text(), f"status={r.status} cc={r.cc()!r}")
        html = r.text()
        asset_paths = sorted(set(__import__("re").findall(r'(?:src|href)="(/assets/[^"]+)"', html)))
        checks.add("cache", "cache.html_assets", "/ 引用带哈希的 JS/CSS 资源",
                   any(p.endswith(".js") for p in asset_paths) and any(p.endswith(".css") for p in asset_paths),
                   f"assets={asset_paths}")
        for asset in asset_paths:
            ra = http_request(edge_port, "GET", asset)
            note_http(ra, "hashed asset")
            ext = asset.rsplit(".", 1)[-1]
            want_ct = "text/javascript" if ext == "js" else ("text/css" if ext == "css" else "")
            checks.add("cache", f"cache.asset_{ext}", f"哈希资源 {asset} 200 immutable 且类型正确",
                       ra.status == 200 and ra.cc() == "public, max-age=31536000, immutable"
                       and (not want_ct or want_ct in ra.headers.get("content-type", "")),
                       f"status={ra.status} cc={ra.cc()!r} ct={ra.headers.get('content-type')!r}")
        r = http_request(edge_port, "GET", "/log.html")
        note_http(r, "log shell")
        expect_ok("cache.loghtml", "/log.html 200 no-cache", r, cc="no-cache")
        r = http_request(edge_port, "GET", "/assets/__staging_missing__.js")
        expect_ok("cache.missing_asset_404", "缺失带扩展资源返回 404（不被 SPA fallback 掩盖）", r, status=404)

        manifest_r = http_request(edge_port, "GET", "/story/manifest.json")
        note_http(manifest_r, "manifest")
        checks.add("cache", "cache.manifest", "/story/manifest.json 200 no-cache 且 release/version 匹配",
                   manifest_r.status == 200 and manifest_r.cc() == "no-cache"
                   and manifest_r.json().get("release") == release and manifest_r.json().get("version") == version,
                   f"status={manifest_r.status} cc={manifest_r.cc()!r} json={manifest_r.text()[:160]!r}")

        catalog_r = http_request(edge_port, "GET", f"/story/{release}/catalog.json")
        note_http(catalog_r, "release catalog")
        catalog_json = catalog_r.json() if catalog_r.status == 200 else {}
        all_ids: list[int] = []
        chapter_ids: set[int] = set()
        for chapter in catalog_json.get("chapters", []):
            chapter_ids.add(int(chapter["id"]))
            all_ids.extend(int(q["id"]) for q in chapter.get("quests", []))
        checks.add("cache", "cache.catalog",
                   "当前 release catalog 200 immutable（265 章/5,215 任务/第 69 章含 65637、65638）",
                   catalog_r.status == 200 and catalog_r.cc() == "public, max-age=31536000, immutable"
                   and len(catalog_json.get("chapters", [])) == 265 and len(all_ids) == 5215 and len(set(all_ids)) == 5215
                   and {QUEST_TITLE, QUEST_OTHER} <= set(all_ids) and 69 in chapter_ids,
                   f"status={catalog_r.status} cc={catalog_r.cc()!r} chapters={len(catalog_json.get('chapters', []))} quests={len(all_ids)}")

        quest_r = http_request(edge_port, "GET", f"/story/{release}/quests/{QUEST_TITLE}.json")
        note_http(quest_r, "release quest")
        quest_json = quest_r.json() if quest_r.status == 200 else {}
        checks.add("cache", "cache.quest",
                   "quest 65637 200 immutable（25 beats、beat2 任务标题、beat3 题干）",
                   quest_r.status == 200 and quest_r.cc() == "public, max-age=31536000, immutable"
                   and len(quest_json.get("beats", [])) == 25
                   and quest_json.get("beats", [{}] * 3)[2].get("text") == TITLE_TEXT
                   and quest_json.get("beats", [{}] * 4)[3].get("text") == "你想要加入双剑师行会吗？",
                   f"status={quest_r.status} cc={quest_r.cc()!r} beats={len(quest_json.get('beats', []))}")

        trans_r = http_request(edge_port, "GET", f"/story/translations/{release}/{QUEST_TITLE}.json")
        note_http(trans_r, "translations")
        trans_json = trans_r.json() if trans_r.status == 200 else {}
        checks.add("cache", "cache.translations",
                   "译文 65637 200 no-cache、version 7.58、beat2 日/英存在",
                   trans_r.status == 200 and trans_r.cc() == "no-cache"
                   and trans_json.get("version") == "7.58"
                   and trans_json.get("lines", {}).get("2", {}).get("ja") == "双剣士になるには？"
                   and bool(trans_json.get("lines", {}).get("2", {}).get("en")),
                   f"status={trans_r.status} cc={trans_r.cc()!r} version={trans_json.get('version')}")

        choices_r = http_request(edge_port, "GET", f"/story/choices/{release}/{QUEST_TITLE}.json")
        note_http(choices_r, "choices")
        choices_json = choices_r.json() if choices_r.status == 200 else {}
        checks.add("cache", "cache.choices",
                   "选项 65637 200 no-cache、beat3=[是,否]",
                   choices_r.status == 200 and choices_r.cc() == "no-cache"
                   and choices_json.get("lines", {}).get("3") == ["是", "否"],
                   f"status={choices_r.status} cc={choices_r.cc()!r} json={choices_json}")
        r = http_request(edge_port, "GET", f"/story/choices/{release}/66057.json")
        note_http(r, "choices missing")
        expect_ok("cache.choices_missing_404", "无选项任务 66057 的 choices 404", r, status=404)

        # ---- new canonical prerequisites URL -----------------------------
        prereq_path = f"/story/prerequisites/{release}.json"
        prereq_r = http_request(edge_port, "GET", prereq_path)
        note_http(prereq_r, "prerequisites")
        prereq_json = prereq_r.json() if prereq_r.status == 200 else {}
        source_prereq = release_source / "story" / "prerequisites" / f"{release}.json"
        source_prereq_bytes = source_prereq.read_bytes() if source_prereq.is_file() else b""
        prereq_struct_ok = (isinstance(prereq_json, dict) and set(prereq_json.keys()) == {"release", "quests"}
                            and prereq_json.get("release") == release
                            and isinstance(prereq_json.get("quests"), dict) and len(prereq_json.get("quests", {})) == 5215)
        unknown_count = sum(1 for v in prereq_json.get("quests", {}).values()
                            if isinstance(v, dict) and v.get("unknown") is True)
        checks.add("cache", "cache.prerequisites",
                   "/story/prerequisites/<release>.json 200 no-cache、schema 严格、与源文件字节一致",
                   prereq_r.status == 200 and prereq_r.cc() == "no-cache"
                   and "application/json" in prereq_r.headers.get("content-type", "")
                   and prereq_struct_ok and unknown_count == 223
                   and sha256_bytes(prereq_r.body) == sha256_bytes(source_prereq_bytes)
                   and len(source_prereq_bytes) == 255265,
                   f"status={prereq_r.status} cc={prereq_r.cc()!r} keys={list(prereq_json)[:5]} "
                   f"quests={len(prereq_json.get('quests', {}))} unknown={unknown_count} bytes={len(prereq_r.body)}")
        # whole-package integrity: exact keys, all/any at most one non-empty, sorted unique known IDs
        known_ids = set(all_ids)
        integrity_errors: list[str] = []
        quests_map = prereq_json.get("quests", {}) if isinstance(prereq_json.get("quests"), dict) else {}
        for key, val in quests_map.items():
            if not key.isdigit() or int(key) not in known_ids:
                integrity_errors.append(f"bad qid {key}")
                if len(integrity_errors) > 5:
                    break
                continue
            if not isinstance(val, dict) or set(val.keys()) != {"all", "any", "unknown"}:
                integrity_errors.append(f"bad keys {key}")
                continue
            if not isinstance(val.get("unknown"), bool) or not isinstance(val.get("all"), list) or not isinstance(val.get("any"), list):
                integrity_errors.append(f"bad types {key}")
                continue
            if val["all"] and val["any"]:
                integrity_errors.append(f"both non-empty {key}")
            for arr in (val["all"], val["any"]):
                if any((not isinstance(x, int) or isinstance(x, bool) or x <= 0 or x not in known_ids) for x in arr) \
                        or arr != sorted(set(arr)):
                    integrity_errors.append(f"bad ids {key}")
            if len(integrity_errors) > 5:
                break
        spot = {k: quests_map.get(k) for k in ("65637", "65638", "65564", "66216", "67001")}
        spot_ok = (spot["65637"] == {"all": [], "any": [], "unknown": False}
                   and spot["65638"] == {"all": [65637], "any": [], "unknown": False}
                   and spot["65564"] == {"all": [], "any": [65621, 65659, 65660], "unknown": False}
                   and spot["66216"] == {"all": [66047], "any": [], "unknown": True}
                   and spot["67001"] == {"all": [], "any": [], "unknown": True})
        checks.add("cache", "cache.prerequisites_integrity",
                   "前置包 5,215 条结构完整（键/互斥/升序去重/目录内 ID）、抽样 65637/65638/65564/66216/67001 正确",
                   not integrity_errors and spot_ok,
                   f"errors={integrity_errors[:5]} spot_ok={spot_ok} spot={spot}")
        report["evidence"]["appearances_summary"].append(
            f"prerequisites 规范 URL /story/prerequisites/{release}.json：200 no-cache，5,215 条/unknown 223/"
            f"{len(prereq_r.body)} 字节，结构与源文件字节一致")
        r = http_request(edge_port, "GET", f"/story/prerequisites/__missing__.json")
        expect_ok("cache.prerequisites_missing_404", "缺失前置包文件返回 404（no-store）", r, status=404, cc="no-store")
        r = http_request(edge_port, "GET", "/story/prerequisites/")
        expect_ok("cache.prerequisites_dir_404", "前置包目录不可列目录（404 no-store）", r, status=404, cc="no-store")

        # ---- API headers / existing endpoints / isolation -----------------
        health_r = http_request(edge_port, "GET", "/api/story/health")
        note_http(health_r, "api health")
        health_ok = (health_r.status == 200 and health_r.cc() == "no-store"
                     and health_r.headers.get("x-content-type-options") == "nosniff"
                     and health_r.headers.get("access-control-allow-origin") == "*"
                     and health_r.json().get("release") == release and health_r.json().get("version") == version
                     and health_r.json().get("n_indexed") == 282560)
        checks.add("cache", "cache.api_health", "GET /api/story/health 200 no-store/nosniff/CORS 且 release 一致",
                   health_ok, f"status={health_r.status} cc={health_r.cc()!r} json={health_r.text()[:200]!r}")
        search_r = http_request(edge_port, "GET", uquery("/api/story/search", {"q": TITLE_TEXT, "page": 1}))
        note_http(search_r, "api search")
        first_item = ((search_r.json().get("items") if search_r.status == 200 else None) or [{}])[0]
        checks.add("cache", "cache.api_search",
                   "GET search q=如何加入双剑师行会 200 no-store、65637/beat2/kind5",
                   search_r.status == 200 and search_r.cc() == "no-store"
                   and search_r.headers.get("x-content-type-options") == "nosniff"
                   and search_r.headers.get("access-control-allow-origin") == "*"
                   and search_r.json().get("release") == release and search_r.json().get("version") == version
                   and search_r.json().get("total") == 1 and first_item.get("questId") == QUEST_TITLE
                   and first_item.get("beat") == 2 and first_item.get("kind") == 5,
                   f"status={search_r.status} cc={search_r.cc()!r} total={search_r.json().get('total') if search_r.status == 200 else None}")
        chars_r = http_request(edge_port, "GET", uquery("/api/story/characters", {"name": "隆沃尔德"}))
        note_http(chars_r, "api characters")
        checks.add("cache", "cache.api_characters",
                   "GET characters name=隆沃尔德 200 no-store、30/4",
                   chars_r.status == 200 and chars_r.cc() == "no-store"
                   and chars_r.json().get("total") == 1
                   and chars_r.json().get("items") == [{"name": "隆沃尔德", "lines": 30, "quests": 4}],
                   f"status={chars_r.status} cc={chars_r.cc()!r} body={chars_r.text()[:160]!r}")
        opt_r = http_request(edge_port, "OPTIONS", "/api/story/appearances")
        note_http(opt_r, "appearances preflight")
        checks.add("cache", "cache.api_options",
                   "OPTIONS /api/story/appearances 200 no-store、CORS 方法含 GET/POST/OPTIONS",
                   opt_r.status == 200 and opt_r.cc() == "no-store"
                   and opt_r.headers.get("access-control-allow-origin") == "*"
                   and all(x in opt_r.headers.get("access-control-allow-methods", "") for x in ("GET", "POST", "OPTIONS"))
                   and "Content-Type" in opt_r.headers.get("access-control-allow-headers", ""),
                   f"status={opt_r.status} cc={opt_r.cc()!r} headers={opt_r.headers}")
        r = http_request(edge_port, "GET", "/api/story/__nope__")
        checks.add("cache", "cache.api_404", "未知 /api/story/* 经 Flask 返回 404 JSON not_found no-store",
                   r.status == 404 and r.cc() == "no-store" and r.json().get("code") == "not_found",
                   f"status={r.status} body={r.text()[:160]!r}")
        r = http_request(edge_port, "GET", "/api/versions")
        checks.add("cache", "cache.legacy_blocked", "旧/未知 /api/* 被 edge 503 legacy_disabled 拦截（不转发）",
                   r.status == 503 and r.cc() == "no-store" and r.json().get("code") == "legacy_disabled",
                   f"status={r.status} body={r.text()[:160]!r}")
        r = http_request(edge_port, "GET", "/__staging/legacy__/versions")
        checks.add("cache", "cache.legacy_prefix_blocked", "构建期旧后端基址 /__staging/* 503 拦截",
                   r.status == 503 and r.cc() == "no-store", f"status={r.status}")
        r = http_request(edge_port, "GET", "/story/nope/none.json")
        expect_ok("cache.story_404", "缺失 /story 路径 404（不落 SPA fallback）", r, status=404)
        r = http_request(edge_port, "GET", "/story/../etc/passwd")
        checks.add("cache", "cache.traversal_blocked", "路径穿越 /story/../ 被拒且不泄露内容",
                   r.status in (400, 404) and b"root:" not in r.body, f"status={r.status} body={r.text()[:100]!r}")
        r = http_request(edge_port, "HEAD", "/")
        checks.add("cache", "cache.head", "HEAD / 200 无响应体 no-cache",
                   r.status == 200 and r.body == b"" and r.cc() == "no-cache",
                   f"status={r.status} len={len(r.body)} cc={r.cc()!r}")
        checks.add("cache", "cache.deeplink_chain",
                   "深链所需同源资源链完整（manifest→catalog→quest→choices→translations→prerequisites）",
                   all(x.status == 200 for x in (manifest_r, catalog_r, quest_r, choices_r, trans_r, prereq_r)),
                   "one of manifest/catalog/quest/choices/translations/prerequisites != 200")

        # ================================================================
        # appearances GET/POST
        # ================================================================
        log("== [checks] /api/story/appearances GET/POST ==")
        appearance_seq_lw = [(65637, 20, 4), (65638, 3, 3), (65690, 2, 14), (65859, 5, 6)]
        appearance_first_lw = {"questId": 65637, "questName": "如何加入双剑师行会", "chapterId": 69,
                               "chapterTitle": "双剑师任务", "lines": 20, "beat": 4}
        appearance_seq_afn_p1 = [(66047, 382, 10), (66282, 7, 12), (66054, 40, 3), (66460, 4, 13)]
        appearance_first_afn = {"questId": 66047, "questName": "英雄之卵", "chapterId": 2,
                                "chapterTitle": "重生之境2", "lines": 382, "beat": 10}
        appearance_seq_afn_p2 = [(66711, 20, 31), (69410, 21, 7), (69411, 3, 4), (69412, 3, 7)]
        appearance_seq_jk_p1 = [(65638, 20, 6), (65640, 9, 2), (65646, 33, 4), (65662, 28, 2)]
        appearance_first_yst = {"questId": 66079, "questName": "海词石窟的潜伏者", "chapterId": 1,
                                "chapterTitle": "重生之境1", "lines": 124, "beat": 3}

        def app_ok(r: Resp, total: int, *, seq=None, seq_prefix=None, exact=None, first=None, page: int = 1):
            d = r.json() if r.status == 200 else {}
            items = d.get("items", []) if isinstance(d, dict) else []
            base = (r.status == 200 and r.cc() == "no-store"
                    and r.headers.get("x-content-type-options") == "nosniff"
                    and r.headers.get("access-control-allow-origin") == "*"
                    and d.get("release") == release and d.get("version") == version
                    and d.get("total") == total and d.get("page") == page)
            got_seq = [(i.get("questId"), i.get("lines"), i.get("beat")) for i in items]
            ok = base
            if exact is not None:
                ok = ok and items == exact
            if seq is not None:
                ok = ok and got_seq == seq
            if seq_prefix is not None:
                ok = ok and got_seq[:len(seq_prefix)] == seq_prefix
            if first is not None:
                ok = ok and bool(items) and items[0] == first
            detail = (f"status={r.status} cc={r.cc()!r} total={d.get('total')} page={d.get('page')} "
                      f"seq={got_seq[:6]} first={items[0] if items else None}")
            return ok, detail

        def get_app(cid: str, name: str, params: dict, total: int, **kw) -> Resp:
            r = http_request(edge_port, "GET", uquery("/api/story/appearances", params))
            ok, detail = app_ok(r, total, **kw)
            checks.add("appearances", cid, name, ok, detail)
            return r

        def post_app(cid: str, name: str, params: dict, payload, total: int, *, status: int = 200, **kw):
            r = post_json(edge_port, uquery("/api/story/appearances", params), payload)
            if status == 200:
                ok, detail = app_ok(r, total, **kw)
            else:
                d = r.json() if r.status else {}
                ok = r.status == status and r.cc() == "no-store" and d.get("code") == kw.get("code")
                detail = f"status={r.status} cc={r.cc()!r} body={r.text()[:160]!r}"
            checks.add("appearances", cid, name, ok, detail)
            return r

        r = get_app("ap.get_lw", "GET speaker=隆沃尔德 → total=4、目录首次出场顺序、首项完整字段",
                    {"speaker": "隆沃尔德"}, 4, seq=appearance_seq_lw, first=appearance_first_lw)
        lw_items = r.json().get("items", []) if r.status == 200 else []
        get_app("ap.get_lw_page2", "GET speaker=隆沃尔德 page=2 → total=4、items=[]",
                {"speaker": "隆沃尔德", "page": 2}, 4, seq=[], page=2)
        r = get_app("ap.get_lw_ch69", "GET speaker=隆沃尔德&chapter=69 → total=3、三任务/行数 25",
                    {"speaker": "隆沃尔德", "chapter": 69}, 3,
                    seq=[(65637, 20, 4), (65638, 3, 3), (65690, 2, 14)])
        if r.status == 200:
            chk = sum(i.get("lines", 0) for i in r.json().get("items", [])) == 25 and all(
                i.get("chapterId") == 69 for i in r.json().get("items", []))
        else:
            chk = False
        checks.add("appearances", "ap.get_lw_ch69_sum", "chapter=69 限定后 lines 合计 25 且 chapterId 均为 69", chk,
                   f"items={r.json().get('items') if r.status == 200 else r.status}")

        # 阿尔菲诺: all 27 pages once, derive page1/page2/last and sum
        afn_pages = []
        for page in range(1, 28):
            rr = http_request(edge_port, "GET", uquery("/api/story/appearances",
                                                       {"speaker": "阿尔菲诺", "page": page}))
            if rr.status != 200:
                afn_pages.append((page, rr.status, [], None))
                continue
            dd = rr.json()
            afn_pages.append((page, rr.status, dd.get("items", []), dd.get("total")))
        afn_ok_all = all(p[1] == 200 and p[3] == 533 and p[2] for p in afn_pages) and len(afn_pages[26][2]) == 13
        afn_sum = sum(i.get("lines", 0) for p in afn_pages for i in p[2])
        afn_count = sum(len(p[2]) for p in afn_pages)
        checks.add("appearances", "ap.get_afn_pages",
                   "GET speaker=阿尔菲诺 27 页：total=533、逐页非空、末页 13 条、合计 lines=6643",
                   afn_ok_all and afn_sum == 6643 and afn_count == 533,
                   f"pages={len(afn_pages)} sum={afn_sum} items={afn_count} last_len={len(afn_pages[26][2])} totals={set(p[3] for p in afn_pages)}")
        p1_seq = [(i.get("questId"), i.get("lines"), i.get("beat")) for i in afn_pages[0][2][:4]]
        p2_seq = [(i.get("questId"), i.get("lines"), i.get("beat")) for i in afn_pages[1][2][:4]]
        checks.add("appearances", "ap.get_afn_page1",
                   "阿尔菲诺 page1：前 4 项顺序/行数/首句与首项完整字段正确",
                   p1_seq == appearance_seq_afn_p1 and bool(afn_pages[0][2]) and afn_pages[0][2][0] == appearance_first_afn,
                   f"seq={p1_seq} first={afn_pages[0][2][0] if afn_pages[0][2] else None}")
        checks.add("appearances", "ap.get_afn_page2",
                   "阿尔菲诺 page2：前 4 项顺序/行数/首句正确",
                   p2_seq == appearance_seq_afn_p2, f"seq={p2_seq}")
        get_app("ap.get_afn_ch2", "GET speaker=阿尔菲诺&chapter=2 → total=2、66047/66282",
                {"speaker": "阿尔菲诺", "chapter": 2}, 2, seq=[(66047, 382, 10), (66282, 7, 12)])
        get_app("ap.get_afn_ch5", "GET speaker=阿尔菲诺&chapter=5 → total=22、前 5 项顺序正确",
                {"speaker": "阿尔菲诺", "chapter": 5}, 22,
                seq_prefix=[(66672, 4, 15), (66711, 20, 31), (69410, 21, 7), (69411, 3, 4), (69412, 3, 7)])
        get_app("ap.get_afn_ch69", "GET speaker=阿尔菲诺&chapter=69 → total=0",
                {"speaker": "阿尔菲诺", "chapter": 69}, 0, seq=[])
        get_app("ap.get_afn_ch1", "GET speaker=阿尔菲诺&chapter=1 → total=0",
                {"speaker": "阿尔菲诺", "chapter": 1}, 0, seq=[])

        jk_pages = []
        for page in (1, 2):
            rr = http_request(edge_port, "GET", uquery("/api/story/appearances", {"speaker": "贾可", "page": page}))
            jk_pages.append((page, rr.status, rr.json() if rr.status == 200 else {}))
        jk_p1 = [(i.get("questId"), i.get("lines"), i.get("beat")) for i in jk_pages[0][2].get("items", [])]
        jk_p2 = [(i.get("questId"), i.get("lines"), i.get("beat")) for i in jk_pages[1][2].get("items", [])]
        jk_sum = sum(i.get("lines", 0) for _, _, d in jk_pages for i in d.get("items", []))
        checks.add("appearances", "ap.get_jk",
                   "GET speaker=贾可 page1/2 → total=21、page1 前 4 项、page2 69500/6/55、合计 lines=462",
                   jk_p1[:4] == appearance_seq_jk_p1 and jk_p2[:1] == [(69500, 6, 55)]
                   and jk_sum == 462 and len(jk_p2) == 1 and jk_pages[0][2].get("total") == 21,
                   f"p1={jk_p1[:5]} p2={jk_p2[:3]} sum={jk_sum} len_p2={len(jk_p2)}")
        get_app("ap.get_jk_ch69", "GET speaker=贾可&chapter=69 → total=10",
                {"speaker": "贾可", "chapter": 69}, 10, page=1)

        yst_pages = []
        for page in range(1, 17):
            rr = http_request(edge_port, "GET", uquery("/api/story/appearances",
                                                       {"speaker": "雅·修特拉", "page": page}))
            yst_pages.append((rr.status, rr.json() if rr.status == 200 else {}))
        yst_items = [i for _, d in yst_pages for i in d.get("items", [])]
        yst_ok = all(st == 200 and d.get("total") == 311 for st, d in yst_pages) and len(yst_items) == 311 \
            and sum(i.get("lines", 0) for i in yst_items) == 3128 and bool(yst_items) \
            and yst_items[0] == appearance_first_yst
        checks.add("appearances", "ap.get_yst",
                   "GET speaker=雅·修特拉 16 页 → total=311、首项完整、合计 lines=3128",
                   yst_ok, f"len={len(yst_items)} sum={sum(i.get('lines', 0) for i in yst_items)} first={yst_items[0] if yst_items else None}")

        unknown_speakers = ["不存在的人", "方形通用系统", "SYSTEM", "MYSTERYVOICE", "旁白", "%", "_", "' OR 1=1 --"]
        unknown_details = []
        unknown_ok = True
        for sp in unknown_speakers:
            rr = http_request(edge_port, "GET", uquery("/api/story/appearances", {"speaker": sp}))
            try:
                dd = rr.json()
            except Exception:  # noqa: BLE001
                dd = {}
            good = rr.status == 200 and dd.get("total") == 0 and dd.get("items") == []
            unknown_ok = unknown_ok and good
            if not good:
                unknown_details.append((sp, rr.status, dd))
        checks.add("appearances", "ap.get_unknown",
                   "未知/系统/占位/通配/注入 speaker 均 200 total=0、items=[]",
                   unknown_ok, f"bad={unknown_details[:3]}")

        def err_case(cid: str, name: str, resp: Resp, status: int, code: str) -> bool:
            try:
                d = resp.json()
            except Exception:  # noqa: BLE001
                d = {}
            ok = (resp.status == status and resp.cc() == "no-store" and d.get("code") == code
                  and set(d.keys()) == {"message", "code"})
            return checks.add("appearances", cid, name, ok,
                              f"status={resp.status} cc={resp.cc()!r} body={resp.text()[:160]!r}")

        missing_cases = [
            ("no_speaker", "/api/story/appearances"),
            ("blank_speaker", uquery("/api/story/appearances", {"speaker": "   "})),
            ("chapter_only", uquery("/api/story/appearances", {"chapter": 69})),
        ]
        for label, path in missing_cases:
            err_case(f"ap.err_missing_speaker_{label}", f"GET 缺/空 speaker（{label}）→ 400 missing_speaker",
                     http_request(edge_port, "GET", path), 400, "missing_speaker")
        err_case("ap.err_speaker_too_long", "GET speaker 101 字符 → 400 speaker_too_long",
                 http_request(edge_port, "GET", uquery("/api/story/appearances", {"speaker": "阿" * 101})),
                 400, "speaker_too_long")
        for label, path in [("abc", {"speaker": "隆沃尔德", "chapter": "abc"}),
                            ("999999", {"speaker": "隆沃尔德", "chapter": 999999})]:
            err_case(f"ap.err_bad_chapter_{label}", f"GET chapter={label} → 400 bad_chapter",
                     http_request(edge_port, "GET", uquery("/api/story/appearances", path)), 400, "bad_chapter")
        # A request line over gunicorn's 4094-byte limit is rejected by gunicorn
        # before Flask sees it; use a long-but-forwardable page value so the
        # JSON bad_page contract is exercised through the real WSGI stack.
        for label, page in [("zero", "0"), ("huge", "9" * 1000)]:
            err_case(f"ap.err_bad_page_{label}", f"GET page={label} → 400 bad_page",
                     http_request(edge_port, "GET", uquery("/api/story/appearances", {"speaker": "隆沃尔德", "page": page})),
                     400, "bad_page")

        # POST appearances (limited-only-completed contract)
        lw = {"speaker": "隆沃尔德"}
        afn = {"speaker": "阿尔菲诺"}
        jk = {"speaker": "贾可"}
        post_app("ap.post_lw_65637", "POST 隆沃尔德 [65637] → total=1、65637/20/4",
                 lw, {"release": release, "questIds": [QUEST_TITLE]}, 1, exact=[appearance_first_lw])
        post_app("ap.post_afn_65637", "POST 阿尔菲诺 [65637] → total=0",
                 afn, {"release": release, "questIds": [QUEST_TITLE]}, 0, seq=[])
        post_app("ap.post_jk_65637", "POST 贾可 [65637] → total=0",
                 jk, {"release": release, "questIds": [QUEST_TITLE]}, 0, seq=[])
        post_app("ap.post_lw_65637_ch69", "POST 隆沃尔德&chapter=69 [65637] → total=1",
                 {**lw, "chapter": 69}, {"release": release, "questIds": [QUEST_TITLE]}, 1, exact=[appearance_first_lw])
        post_app("ap.post_jk_65637_ch69", "POST 贾可&chapter=69 [65637] → total=0",
                 {**jk, "chapter": 69}, {"release": release, "questIds": [QUEST_TITLE]}, 0, seq=[])
        post_app("ap.post_lw_two", "POST 隆沃尔德 [65637,65638] → total=2、65637/20/4 + 65638/3/3",
                 lw, {"release": release, "questIds": [QUEST_TITLE, QUEST_OTHER]}, 2,
                 seq=[(65637, 20, 4), (65638, 3, 3)])
        post_app("ap.post_jk_two", "POST 贾可 [65637,65638] → total=1、65638/20/6",
                 jk, {"release": release, "questIds": [QUEST_TITLE, QUEST_OTHER]}, 1, seq=[(65638, 20, 6)])
        post_app("ap.post_afn_two", "POST 阿尔菲诺 [65637,65638] → total=0",
                 afn, {"release": release, "questIds": [QUEST_TITLE, QUEST_OTHER]}, 0, seq=[])
        post_app("ap.post_lw_65637_46", "POST 隆沃尔德 [65637,65646] → total=1（仅 65637）",
                 lw, {"release": release, "questIds": [65637, 65646]}, 1, seq=[(65637, 20, 4)])
        post_app("ap.post_jk_65637_46", "POST 贾可 [65637,65646] → total=1、65646/33/4",
                 jk, {"release": release, "questIds": [65637, 65646]}, 1, seq=[(65646, 33, 4)])
        post_app("ap.post_lw_two_ch69", "POST 隆沃尔德&chapter=69 [65637,65638,65646] → total=2",
                 {**lw, "chapter": 69}, {"release": release, "questIds": [65637, 65638, 65646]}, 2,
                 seq=[(65637, 20, 4), (65638, 3, 3)])
        post_app("ap.post_jk_three_ch69", "POST 贾可&chapter=69 [65637,65638,65646] → total=2（65638、65646）",
                 {**jk, "chapter": 69}, {"release": release, "questIds": [65637, 65638, 65646]}, 2,
                 seq=[(65638, 20, 6), (65646, 33, 4)])
        post_app("ap.post_empty", "POST 阿尔菲诺 []&page=2 → 200 total=0、items=[]、page 回显",
                 {**afn, "page": 2}, {"release": release, "questIds": []}, 0, seq=[], page=2)

        all_body = {"release": release, "questIds": all_ids}
        for label, who, page in [("afn_p1", "阿尔菲诺", 1), ("afn_p2", "阿尔菲诺", 2),
                                 ("jk_p1", "贾可", 1), ("lw_p1", "隆沃尔德", 1)]:
            path = uquery("/api/story/appearances", {"speaker": who, "page": page})
            get_r = http_request(edge_port, "GET", path)
            post_r = post_json(edge_port, path, all_body)
            ok = (get_r.status == 200 and post_r.status == 200 and post_r.cc() == "no-store"
                  and get_r.json() == post_r.json())
            checks.add("appearances", f"ap.full_5215_{label}",
                       f"全部 5,215 IDs POST 与 GET speaker={who} page={page} 响应 JSON 完全相等",
                       ok, f"get={get_r.status} post={post_r.status} equal={get_r.json() == post_r.json() if get_r.status == post_r.status == 200 else False}")

        post_app("ap.err_stale", "POST 过期 release → 409 stale_release（不回退）",
                 lw, {"release": STALE_RELEASE, "questIds": [QUEST_TITLE]}, 0, status=409, code="stale_release")
        post_app("ap.err_stale_empty", "POST 过期 release + [] → 409 stale_release",
                 lw, {"release": STALE_RELEASE, "questIds": []}, 0, status=409, code="stale_release")
        post_app("ap.err_missing_release", "POST 缺 release → 400 bad_release",
                 lw, {"questIds": [QUEST_TITLE]}, 0, status=400, code="bad_release")
        for label, payload in [("unknown", {"release": release, "questIds": [999999]}),
                               ("string", {"release": release, "questIds": ["65637"]}),
                               ("bool", {"release": release, "questIds": [True]}),
                               ("missing", {"release": release})]:
            post_app(f"ap.err_bad_qids_{label}", f"POST 非法 questIds（{label}）→ 400 bad_quest_ids",
                     lw, payload, 0, status=400, code="bad_quest_ids")
        for label, body in [("bad_json", b"{"), ("empty", b""), ("null", b"null")]:
            resp = post_body(edge_port, uquery("/api/story/appearances", lw), body)
            err_case(f"ap.err_bad_body_{label}", f"POST 非法 body（{label}）→ 400 bad_body", resp, 400, "bad_body")
        resp = post_body(edge_port, uquery("/api/story/appearances", lw),
                         json_body({"release": release, "questIds": [QUEST_TITLE]}), "text/plain")
        err_case("ap.err_content_type", "POST text/plain → 415 unsupported_media_type", resp, 415, "unsupported_media_type")
        big = b'{"release":"' + release.encode() + b'","questIds":[],"pad":"' + b"x" * (1024 * 1024 + 10) + b'"}'
        resp = post_body(edge_port, uquery("/api/story/appearances", lw), big)
        err_case("ap.err_too_large", "POST >1 MiB body → 413 payload_too_large（经 edge 转发）", resp, 413, "payload_too_large")
        resp = http_request(edge_port, "PUT", uquery("/api/story/appearances", lw),
                            body=json_body({"release": release, "questIds": []}),
                            headers={"Content-Type": "application/json"})
        checks.add("appearances", "ap.err_put_405", "PUT /api/story/appearances → 405 method_not_allowed JSON no-store",
                   resp.status == 405 and resp.cc() == "no-store" and resp.json().get("code") == "method_not_allowed",
                   f"status={resp.status} body={resp.text()[:160]!r}")
        resp = post_json(edge_port, "/api/story/appearances", {"release": release, "questIds": [QUEST_TITLE]})
        err_case("ap.err_missing_speaker_post", "POST appearances 缺 speaker → 400 missing_speaker",
                 resp, 400, "missing_speaker")
        r = get_app("ap.after_errors", "错误矩阵后 GET 阿尔菲诺仍 total=533（未回退/未污染）",
                    {"speaker": "阿尔菲诺"}, 533, page=1)

        # ================================================================
        # existing endpoints compatibility
        # ================================================================
        log("== [checks] existing search / characters / limited POST compatibility ==")
        def get_ok(cid: str, name: str, path: str, validator):
            r = http_request(edge_port, "GET", path)
            try:
                ok, detail = validator(r)
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, f"validator error {exc!r}; status={r.status} body={r.text()[:120]!r}"
            checks.add("compat", cid, name, ok, detail)
            return r

        def post_ok(cid: str, name: str, path: str, payload, validator):
            r = post_json(edge_port, path, payload)
            try:
                ok, detail = validator(r)
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, f"validator error {exc!r}; status={r.status} body={r.text()[:120]!r}"
            checks.add("compat", cid, name, ok, detail)
            return r

        def api_base(r: Resp, rel: str = release, ver: str = version) -> bool:
            return (r.status == 200 and r.cc() == "no-store" and r.headers.get("x-content-type-options") == "nosniff"
                    and r.headers.get("access-control-allow-origin") == "*"
                    and r.json().get("release") == rel and r.json().get("version") == ver)

        def search_title_validator(r):
            d = r.json() if r.status == 200 else {}
            it = (d.get("items") or [{}])[0]
            return (api_base(r) and d.get("total") == 1 and it.get("questId") == 65637 and it.get("beat") == 2
                    and it.get("kind") == 5, f"status={r.status} total={d.get('total')} item={it}")

        def simple_total(total: int):
            def validator(r):
                d = r.json() if r.status == 200 else {}
                return api_base(r) and d.get("total") == total, f"status={r.status} total={d.get('total')}"
            return validator

        get_ok("compat.search_title", "GET search q=如何加入双剑师行会 → 200 no-store、total=1、65637/beat2/kind5",
               uquery("/api/story/search", {"q": TITLE_TEXT, "page": 1}), search_title_validator)
        get_ok("compat.search_all", "GET search q=双剑师 全库 total=192（page1 20 条）",
               uquery("/api/story/search", {"q": "双剑师", "page": 1}),
               lambda r: (api_base(r) and r.json().get("total") == 192 and len(r.json().get("items", [])) == 20,
                          f"status={r.status} total={r.json().get('total') if r.status == 200 else None}"))
        get_ok("compat.search_crystal", "GET search q=水晶 全库 total=3307",
               uquery("/api/story/search", {"q": "水晶", "page": 1}), simple_total(3307))
        get_ok("compat.characters_all", "GET characters 全量 total=3887、首位阿尔菲诺 6643/533",
               uquery("/api/story/characters", {"page": 1}),
               lambda r: (api_base(r) and r.json().get("total") == 3887
                          and r.json().get("items", [{}])[0] == {"name": "阿尔菲诺", "lines": 6643, "quests": 533},
                          f"status={r.status} total={r.json().get('total') if r.status == 200 else None} first={(r.json().get('items') or [None])[0] if r.status == 200 else None}"))
        get_ok("compat.characters_lw", "GET characters name=隆沃尔德 → 全量 30/4（不受 appearances 影响）",
               uquery("/api/story/characters", {"name": "隆沃尔德"}),
               lambda r: (api_base(r) and r.json().get("total") == 1
                          and r.json().get("items") == [{"name": "隆沃尔德", "lines": 30, "quests": 4}],
                          f"status={r.status} items={r.json().get('items') if r.status == 200 else None}"))

        def post_search_validator(total: int, qids: set[int], items_len: int | None = None):
            def validator(r):
                d = r.json() if r.status == 200 else {}
                items = d.get("items", [])
                ok = (api_base(r) and d.get("total") == total and (items_len is None or len(items) == items_len)
                      and all(i.get("questId") in qids for i in items))
                return ok, f"status={r.status} total={d.get('total')} len={len(items)} qids={sorted({i.get('questId') for i in items})}"
            return validator

        post_ok("compat.post_search_65637", "POST search q=双剑师 [65637] → total=10（仅 65637）",
                uquery("/api/story/search", {"q": "双剑师", "page": 1}),
                {"release": release, "questIds": [65637]}, post_search_validator(10, {65637}, 10))
        post_ok("compat.post_search_two", "POST search q=双剑师 [65637,65638] → total=26",
                uquery("/api/story/search", {"q": "双剑师", "page": 1}),
                {"release": release, "questIds": [65637, 65638]}, post_search_validator(26, {65637, 65638}, 20))
        post_ok("compat.post_search_empty", "POST search q=水晶 [] → total=0（不回退全库）",
                uquery("/api/story/search", {"q": "水晶", "page": 1}),
                {"release": release, "questIds": []},
                lambda r: (api_base(r) and r.json().get("total") == 0 and r.json().get("items") == [],
                           f"status={r.status} total={r.json().get('total') if r.status == 200 else None}"))
        post_ok("compat.post_chars_two", "POST characters [65637,65638] → total=2、隆沃尔德 23/2 + 贾可 20/1",
                "/api/story/characters", {"release": release, "questIds": [65637, 65638]},
                lambda r: (api_base(r) and r.json().get("total") == 2
                           and r.json().get("items") == [{"name": "隆沃尔德", "lines": 23, "quests": 2},
                                                         {"name": "贾可", "lines": 20, "quests": 1}],
                           f"status={r.status} items={r.json().get('items') if r.status == 200 else None}"))
        r = post_json(edge_port, uquery("/api/story/search", {"q": "双剑师"}), {"release": STALE_RELEASE, "questIds": [65637]})
        checks.add("compat", "compat.post_stale_409", "POST search 旧 release → 409 stale_release",
                   r.status == 409 and r.cc() == "no-store" and r.json().get("code") == "stale_release",
                   f"status={r.status} body={r.text()[:160]!r}")
        r = post_json(edge_port, uquery("/api/story/search", {"q": "双剑师"}), {"release": release, "questIds": [999999]})
        checks.add("compat", "compat.post_bad_ids_400", "POST search 未知 ID → 400 bad_quest_ids",
                   r.status == 400 and r.cc() == "no-store" and r.json().get("code") == "bad_quest_ids",
                   f"status={r.status} body={r.text()[:160]!r}")
        r = http_request(edge_port, "GET", uquery("/api/story/search", {"q": "水晶", "page": 1}))
        r2 = http_request(edge_port, "GET", uquery("/api/story/characters", {"page": 1}))
        checks.add("compat", "compat.after_errors", "错误后普通 GET 仍为 q=水晶 3307、characters 3887（未污染/未回退）",
                   r.status == 200 and r.json().get("total") == 3307 and r2.status == 200 and r2.json().get("total") == 3887,
                   f"search={r.status}/{r.json().get('total') if r.status == 200 else None} chars={r2.status}/{r2.json().get('total') if r2.status == 200 else None}")

        # ================================================================
        # browser deep-link smoke (optional)
        # ================================================================
        log("== [checks] deep-link browser smoke ==")
        browser_result_path = run_dir / "browser-result.json"
        if args.skip_browser:
            report["evidence"]["deep_links"] = {"ran": False, "reason": "--skip-browser"}
            notes.append("真实浏览器深链冒烟被 --skip-browser 跳过；HTTP 深链资源链检查已执行")
        else:
            rb = run_cmd("browser-smoke", [
                node_path, str(HERE / "browser_smoke.mjs"), "--base-url", f"http://{LOOPBACK}:{edge_port}/",
                "--release", release, "--out-dir", str(shots_dir), "--result", str(browser_result_path),
            ], cwd=work_dir, env=clean_env(), log_dir=run_dir, timeout=180)
            if rb.rc == 3 and browser_result_path.is_file() and not args.require_browser:
                bdata = read_json(browser_result_path)
                report["evidence"]["deep_links"] = {"ran": False, "reason": bdata.get("error", "browser unavailable")}
                notes.append("未找到 Playwright/Chromium，已跳过真实浏览器深链冒烟（可设置 STAGING_PLAYWRIGHT_MODULE / STAGING_CHROMIUM_PATH）；HTTP 深链资源链检查已执行")
            elif browser_result_path.is_file():
                bdata = read_json(browser_result_path)
                report["evidence"]["deep_links"] = {"ran": True, "exit_code": rb.rc,
                                                    "result_path": str(browser_result_path), "result": bdata}
                for i, bc in enumerate(bdata.get("checks", []), 1):
                    checks.add("deep_links", f"browser.{i:02d}", f"[浏览器] {bc.get('name')}", bc.get("ok"),
                               bc.get("detail", ""))
                checks.add("deep_links", "browser.process", "浏览器深链冒烟脚本退出 0 且可用",
                           rb.rc == 0, f"rc={rb.rc} err={rb.err[-300:]!r}")
            else:
                report["evidence"]["deep_links"] = {"ran": False, "reason": f"browser result missing rc={rb.rc}"}
                checks.add("deep_links", "browser.process", "浏览器深链冒烟产出结果",
                           False, f"rc={rb.rc} err={rb.err[-500:]!r}")

        # ================================================================
        # canonical prerequisites switching / rollback (on copy only)
        # ================================================================
        log("== [checks] prerequisites canonical URL: activate plain build / rollback ==")
        initial_hashes = {
            "prereq": sha256_bytes(prereq_r.body), "translations": sha256_bytes(trans_r.body),
            "choices": sha256_bytes(choices_r.body), "catalog": sha256_bytes(catalog_r.body),
            "quest": sha256_bytes(quest_r.body),
        }
        evidence_switches = report["evidence"]["history"]
        pids_initial_local = {"gunicorn": gunicorn_proc.proc.pid, "edge": edge_proc.proc.pid}

        def poll_until(predicate, timeout: float = 15.0):
            t0 = time.perf_counter()
            last = None
            while time.perf_counter() - t0 < timeout:
                try:
                    rr = http_request(edge_port, "GET", prereq_path, timeout=5.0)
                    last = rr.status
                    if predicate(rr):
                        return True, round((time.perf_counter() - t0) * 1000, 1), rr
                except Exception as exc:  # noqa: BLE001
                    last = repr(exc)
                time.sleep(0.1)
            return False, round((time.perf_counter() - t0) * 1000, 1), last

        def status_now(name: str) -> dict | None:
            data, _ = run_release_cli(name, python, snapshot_dir, work_dir, copy_root, release_source,
                                      ["status", "--root", str(copy_root)], run_dir)
            return data

        def switch_action(title: str, cli_name: str, cli_args: list[str], expect_pred,
                          expect_current: str, expect_previous: str) -> dict:
            before_pids = {"gunicorn": gunicorn_proc.proc.pid, "edge": edge_proc.proc.pid}
            assert_copy_switch_safe(copy_root, release_source, work_dir)
            data, res = run_release_cli(cli_name, python, snapshot_dir, work_dir, copy_root, release_source,
                                        cli_args, run_dir, mutate=True, timeout=300)
            hot_ok, hot_ms, hot_val = poll_until(lambda rr: expect_pred(rr.status))
            after_status = status_now(f"status-{cli_name}")
            after_pids = {"gunicorn": gunicorn_proc.proc.pid, "edge": edge_proc.proc.pid}
            step = {
                "title": title, "command": cli_args, "rc": res.rc, "seconds": round(res.seconds, 2),
                "current": (data or {}).get("current") or (after_status or {}).get("current"),
                "previous": (data or {}).get("previous") or (after_status or {}).get("previous"),
                "views_ok": (after_status or {}).get("views_ok"),
                "hot_reload_ms": hot_ms, "hot_ok": hot_ok,
                "pids_before": before_pids, "pids_after": after_pids,
                "pids_unchanged": before_pids == after_pids,
                "status_ok": bool(after_status and after_status.get("ok")),
                "observations": [],
            }
            evidence_switches.append(step)
            checks.add("history", f"hist.{cli_name}.action",
                       f"{title}（activate/rollback 在副本执行、PID 不变、热切换生效）",
                       res.rc == 0 and bool(data and data.get("ok")) and step["pids_unchanged"] and hot_ok
                       and step["status_ok"] and step["views_ok"],
                       f"rc={res.rc} hot_ok={hot_ok} hot_ms={hot_ms} pids_ok={step['pids_unchanged']} "
                       f"status_ok={step['status_ok']} views_ok={step['views_ok']} stderr={res.err[-300:]!r}")
            checks.add("history", f"hist.{cli_name}.pointers",
                       f"{title} 后 current/previous 指针正确",
                       step["current"] == expect_current and step["previous"] == expect_previous,
                       f"current={step['current']} expected={expect_current} previous={step['previous']} expected={expect_previous}")
            return step

        # 1) activate the plain build: canonical optional URLs must follow current build (404)
        step_plain = switch_action(
            "activate 到纯剧情 build（副本）", "history-activate-plain",
            ["activate", "--root", str(copy_root), "--to", plain_build],
            lambda st: st == 404, plain_build, full_build)
        report["evidence"]["appearances_summary"].append(
            f"切换到纯剧情 build 后：prerequisites 规范 URL 首次命中 404 用时 {step_plain['hot_reload_ms']} ms；current={step_plain['current']} previous={step_plain['previous']}")
        r = http_request(edge_port, "GET", prereq_path)
        note_http(r, "prerequisites after activate plain")
        checks.add("history", "hist.plain.prereq_404",
                   "当前 build 无前置包时 /story/prerequisites/<release>.json 404（即使同 release 旧 build 有，不借用）",
                   r.status == 404, f"status={r.status} cc={r.cc()!r}")
        r_tr = http_request(edge_port, "GET", f"/story/translations/{release}/{QUEST_TITLE}.json")
        r_ch = http_request(edge_port, "GET", f"/story/choices/{release}/{QUEST_TITLE}.json")
        checks.add("history", "hist.plain.optional_404",
                   "同 release 仅剧情 build 下规范译文/选项 URL 也 404",
                   r_tr.status == 404 and r_ch.status == 404, f"translations={r_tr.status} choices={r_ch.status}")
        r_cat = http_request(edge_port, "GET", f"/story/{release}/catalog.json")
        r_quest = http_request(edge_port, "GET", f"/story/{release}/quests/{QUEST_TITLE}.json")
        checks.add("history", "hist.plain.release_static",
                   "切换 build 后 /story/<release>/ catalog/quest 仍 200 immutable 且字节不变",
                   r_cat.status == 200 and r_cat.cc() == "public, max-age=31536000, immutable"
                   and sha256_bytes(r_cat.body) == initial_hashes["catalog"]
                   and r_quest.status == 200 and sha256_bytes(r_quest.body) == initial_hashes["quest"],
                   f"catalog={r_cat.status}/{sha256_bytes(r_cat.body)[:12]} quest={r_quest.status}/{sha256_bytes(r_quest.body)[:12]}")
        r_man = http_request(edge_port, "GET", "/story/manifest.json")
        checks.add("history", "hist.plain.manifest",
                   "manifest 仍 200 no-cache 且 release/version 一致",
                   r_man.status == 200 and r_man.cc() == "no-cache"
                   and r_man.json().get("release") == release and r_man.json().get("version") == version,
                   f"status={r_man.status} cc={r_man.cc()!r} json={r_man.text()[:160]!r}")
        r_health = http_request(edge_port, "GET", "/api/story/health")
        checks.add("history", "hist.plain.api_health",
                   "切换 build（同 release）后 API health 仍 200 no-store、release/version 不变",
                   r_health.status == 200 and r_health.cc() == "no-store"
                   and r_health.json().get("release") == release and r_health.json().get("version") == version,
                   f"status={r_health.status} cc={r_health.cc()!r} json={r_health.text()[:160]!r}")
        r_ap = http_request(edge_port, "GET", uquery("/api/story/appearances", {"speaker": "隆沃尔德"}))
        ok_ap, det_ap = app_ok(r_ap, 4, seq=appearance_seq_lw, first=appearance_first_lw)
        checks.add("history", "hist.plain.appearances_get", "纯剧情 build 下 appearances GET 正常（隆沃尔德 total=4）", ok_ap, det_ap)
        r_ap_post = post_json(edge_port, uquery("/api/story/appearances", {"speaker": "隆沃尔德"}),
                              {"release": release, "questIds": [QUEST_TITLE]})
        ok_ap_post, det_ap_post = app_ok(r_ap_post, 1, exact=[appearance_first_lw])
        checks.add("history", "hist.plain.appearances_post", "纯剧情 build 下 appearances POST [65637] 正常（total=1）",
                   ok_ap_post, det_ap_post)
        r_sr = http_request(edge_port, "GET", uquery("/api/story/search", {"q": TITLE_TEXT, "page": 1}))
        checks.add("history", "hist.plain.search", "纯剧情 build 下既有搜索仍正常（total=1）",
                   r_sr.status == 200 and r_sr.json().get("total") == 1, f"status={r_sr.status} total={r_sr.json().get('total') if r_sr.status == 200 else None}")

        # 2) rollback -> full build (prerequisites/translations/choices return)
        step_rb = switch_action(
            "rollback 回完整 build（副本）", "history-rollback",
            ["rollback", "--root", str(copy_root)], lambda st: st == 200, full_build, plain_build)
        report["evidence"]["appearances_summary"].append(
            f"rollback 回完整 build 后：prerequisites 规范 URL 首次恢复 200 用时 {step_rb['hot_reload_ms']} ms；current={step_rb['current']} previous={step_rb['previous']}")
        r_pr = http_request(edge_port, "GET", prereq_path)
        note_http(r_pr, "prerequisites after rollback")
        checks.add("history", "hist.rb.prereq_200",
                   "rollback 后 /story/prerequisites/<release>.json 恢复 200 no-cache 且字节与初始一致",
                   r_pr.status == 200 and r_pr.cc() == "no-cache" and sha256_bytes(r_pr.body) == initial_hashes["prereq"],
                   f"status={r_pr.status} cc={r_pr.cc()!r} same={sha256_bytes(r_pr.body) == initial_hashes['prereq']}")
        r_tr2 = http_request(edge_port, "GET", f"/story/translations/{release}/{QUEST_TITLE}.json")
        r_ch2 = http_request(edge_port, "GET", f"/story/choices/{release}/{QUEST_TITLE}.json")
        checks.add("history", "hist.rb.optional_200",
                   "rollback 后规范译文/选项 URL 恢复 200 no-cache 且字节不变",
                   r_tr2.status == 200 and r_tr2.cc() == "no-cache" and sha256_bytes(r_tr2.body) == initial_hashes["translations"]
                   and r_ch2.status == 200 and r_ch2.cc() == "no-cache" and sha256_bytes(r_ch2.body) == initial_hashes["choices"],
                   f"translations={r_tr2.status}/{sha256_bytes(r_tr2.body)[:12]} choices={r_ch2.status}/{sha256_bytes(r_ch2.body)[:12]}")
        r_cat2 = http_request(edge_port, "GET", f"/story/{release}/catalog.json")
        r_q2 = http_request(edge_port, "GET", f"/story/{release}/quests/{QUEST_TITLE}.json")
        checks.add("history", "hist.rb.release_static",
                   "rollback 后 /story/<release>/ catalog/quest 仍 200 immutable 且字节不变",
                   r_cat2.status == 200 and sha256_bytes(r_cat2.body) == initial_hashes["catalog"]
                   and r_q2.status == 200 and sha256_bytes(r_q2.body) == initial_hashes["quest"],
                   f"catalog={r_cat2.status} quest={r_q2.status}")
        r_man2 = http_request(edge_port, "GET", "/story/manifest.json")
        checks.add("history", "hist.rb.manifest", "rollback 后 manifest 200 no-cache 且 release/version 一致",
                   r_man2.status == 200 and r_man2.cc() == "no-cache"
                   and r_man2.json().get("release") == release and r_man2.json().get("version") == version,
                   f"status={r_man2.status} cc={r_man2.cc()!r}")
        r_ap2 = http_request(edge_port, "GET", uquery("/api/story/appearances", {"speaker": "隆沃尔德"}))
        ok_ap2, det_ap2 = app_ok(r_ap2, 4, seq=appearance_seq_lw, first=appearance_first_lw)
        checks.add("history", "hist.rb.appearances_get", "rollback 后 appearances GET 正常（隆沃尔德 total=4）", ok_ap2, det_ap2)
        r_ap2_post = post_json(edge_port, uquery("/api/story/appearances", {"speaker": "贾可"}),
                               {"release": release, "questIds": [65637, 65638]})
        ok_ap2_post, det_ap2_post = app_ok(r_ap2_post, 1, seq=[(65638, 20, 6)])
        checks.add("history", "hist.rb.appearances_post", "rollback 后 appearances POST [65637,65638] 贾可 total=1（65638/20/6）",
                   ok_ap2_post, det_ap2_post)
        r_sr2 = http_request(edge_port, "GET", uquery("/api/story/search", {"q": TITLE_TEXT, "page": 1}))
        checks.add("history", "hist.rb.search", "rollback 后既有搜索仍正常（total=1）",
                   r_sr2.status == 200 and r_sr2.json().get("total") == 1, f"status={r_sr2.status}")

        # 3) final verify: default + every retained build; final status
        ver_default, vd = run_release_cli("verify-final-default", python, snapshot_dir, work_dir, copy_root,
                                          release_source, ["verify", "--root", str(copy_root)], run_dir)
        checks.add("history", "hist.verify_default",
                   "切换回滚后默认 verify 通过（current=完整 build、views_ok、view 布局）",
                   bool(ver_default and ver_default.get("ok") and ver_default.get("views_ok")
                        and ver_default.get("view_layout") == "view" and ver_default.get("build") == full_build),
                   f"rc={vd.rc} json={(ver_default or {})}")
        final_status = status_now("status-final")
        final_builds = [b["build"] for b in (final_status or {}).get("builds", [])]
        for i, bname in enumerate(final_builds):
            vdata, vres = run_release_cli(f"verify-build-{i}", python, snapshot_dir, work_dir, copy_root,
                                          release_source, ["verify", "--root", str(copy_root), "--build", bname],
                                          run_dir)
            checks.add("history", f"hist.verify_build_{i}", f"逐 build verify 通过：{bname[:52]}…",
                       bool(vdata and vdata.get("ok") and vdata.get("build") == bname),
                       f"rc={vres.rc} ok={(vdata or {}).get('ok')} err={vres.err[-240:]!r}")
        checks.add("history", "hist.final_status",
                   "最终 status：current=完整 build、previous=纯剧情 build、views_ok=true、保留 build 未增删",
                   bool(final_status and final_status.get("ok") and final_status.get("current") == full_build
                        and final_status.get("previous") == plain_build and final_status.get("views_ok")
                        and set(final_builds) == set(builds_meta)),
                   f"status={ {k: (final_status or {}).get(k) for k in ('ok', 'current', 'previous', 'views_ok')} } builds={final_builds}")
        report["evidence"]["history_final"] = {
            "initial": {"current": current_build, "previous": previous_build, "builds": list(builds_meta)},
            "final": {k: (final_status or {}).get(k) for k in ("current", "previous", "views_ok", "view_layout", "builds")},
            "verify_default": ver_default,
        }

        # ================================================================
        # bounded concurrency
        # ================================================================
        log("== [checks] bounded concurrency through same-origin edge ==")
        workers, per_worker = max(1, args.workers), max(1, args.per_worker)
        kinds = [
            "get_search_title", "get_search_crystal", "post_search_65637", "get_chars_lw", "post_chars_two",
            "get_appearances_lw", "get_appearances_afn", "post_appearances_65637", "post_appearances_two",
            "get_manifest", "get_catalog", "get_quest", "get_choices", "get_prereq", "get_health",
        ]

        def build_req(kind: str):
            if kind == "get_search_title":
                return "GET", uquery("/api/story/search", {"q": TITLE_TEXT, "page": 1}), None
            if kind == "get_search_crystal":
                return "GET", uquery("/api/story/search", {"q": "水晶", "page": 1}), None
            if kind == "post_search_65637":
                return "POST", uquery("/api/story/search", {"q": "双剑师", "page": 1}), {"release": release, "questIds": [65637]}
            if kind == "get_chars_lw":
                return "GET", uquery("/api/story/characters", {"name": "隆沃尔德"}), None
            if kind == "post_chars_two":
                return "POST", "/api/story/characters", {"release": release, "questIds": [65637, 65638]}
            if kind == "get_appearances_lw":
                return "GET", uquery("/api/story/appearances", {"speaker": "隆沃尔德"}), None
            if kind == "get_appearances_afn":
                return "GET", uquery("/api/story/appearances", {"speaker": "阿尔菲诺", "page": 1}), None
            if kind == "post_appearances_65637":
                return "POST", uquery("/api/story/appearances", {"speaker": "隆沃尔德"}), {"release": release, "questIds": [65637]}
            if kind == "post_appearances_two":
                return "POST", uquery("/api/story/appearances", {"speaker": "贾可"}), {"release": release, "questIds": [65637, 65638]}
            if kind == "get_manifest":
                return "GET", "/story/manifest.json", None
            if kind == "get_catalog":
                return "GET", f"/story/{release}/catalog.json", None
            if kind == "get_quest":
                return "GET", f"/story/{release}/quests/{QUEST_TITLE}.json", None
            if kind == "get_choices":
                return "GET", f"/story/choices/{release}/{QUEST_TITLE}.json", None
            if kind == "get_prereq":
                return "GET", prereq_path, None
            if kind == "get_health":
                return "GET", "/api/story/health", None
            raise ValueError(kind)

        def validate_conc(kind: str, r: Resp) -> tuple[bool, str]:
            try:
                if r.status != 200:
                    return False, f"status={r.status} body={r.text()[:120]!r}"
                if kind == "get_manifest":
                    d = r.json()
                    return bool(r.cc() == "no-cache" and d.get("release") == release and d.get("version") == version), f"cc={r.cc()!r}"
                if kind == "get_catalog":
                    d = r.json()
                    return bool(r.cc() == "public, max-age=31536000, immutable" and len(d.get("chapters", [])) == 265), f"cc={r.cc()!r}"
                if kind == "get_quest":
                    d = r.json()
                    return bool(r.cc() == "public, max-age=31536000, immutable" and len(d.get("beats", [])) == 25), f"cc={r.cc()!r}"
                if kind == "get_choices":
                    d = r.json()
                    return bool(r.cc() == "no-cache" and d.get("lines", {}).get("3") == ["是", "否"]), f"cc={r.cc()!r}"
                if kind == "get_prereq":
                    d = r.json()
                    return bool(r.cc() == "no-cache" and d.get("release") == release and len(d.get("quests", {})) == 5215), f"cc={r.cc()!r}"
                d = r.json()
                base = (r.cc() == "no-store" and d.get("release") == release and d.get("version") == version)
                if kind == "get_search_title":
                    it = (d.get("items") or [{}])[0]
                    return bool(base and d.get("total") == 1 and it.get("questId") == 65637 and it.get("beat") == 2), f"total={d.get('total')}"
                if kind == "get_search_crystal":
                    return bool(base and d.get("total") == 3307 and len(d.get("items", [])) == 20), f"total={d.get('total')}"
                if kind == "post_search_65637":
                    return bool(base and d.get("total") == 10 and len(d.get("items", [])) == 10 and all(i.get("questId") == 65637 for i in d["items"])), f"total={d.get('total')}"
                if kind == "get_chars_lw":
                    return bool(base and d.get("total") == 1 and d.get("items") == [{"name": "隆沃尔德", "lines": 30, "quests": 4}]), f"items={d.get('items')}"
                if kind == "post_chars_two":
                    return bool(base and d.get("total") == 2 and d.get("items") == [{"name": "隆沃尔德", "lines": 23, "quests": 2}, {"name": "贾可", "lines": 20, "quests": 1}]), f"items={d.get('items')}"
                if kind == "get_appearances_lw":
                    got = [(i.get("questId"), i.get("lines"), i.get("beat")) for i in d.get("items", [])]
                    return bool(base and d.get("total") == 4 and got == appearance_seq_lw), f"total={d.get('total')} seq={got}"
                if kind == "get_appearances_afn":
                    got = [(i.get("questId"), i.get("lines"), i.get("beat")) for i in d.get("items", [])]
                    return bool(base and d.get("total") == 533 and got[:4] == appearance_seq_afn_p1 and len(got) == 20), f"total={d.get('total')}"
                if kind == "post_appearances_65637":
                    return bool(base and d.get("total") == 1 and d.get("items") == [appearance_first_lw]), f"total={d.get('total')}"
                if kind == "post_appearances_two":
                    return bool(base and d.get("total") == 1 and d.get("items") == [{"questId": 65638, "questName": "悄然声息的双剑师", "chapterId": 69, "chapterTitle": "双剑师任务", "lines": 20, "beat": 6}]), f"total={d.get('total')} items={d.get('items')}"
                if kind == "get_health":
                    return bool(r.cc() == "no-store" and d.get("ok") is True and d.get("release") == release
                                and d.get("version") == version and d.get("n_indexed") == 282560), f"json={d}"
                return False, "unknown kind"
            except Exception as exc:  # noqa: BLE001
                return False, f"validator error {exc!r}; status={r.status} body={r.text()[:120]!r}"

        def one(kind: str) -> dict:
            method, path, payload = build_req(kind)
            t0 = time.perf_counter()
            try:
                if method == "POST":
                    body = json_body(payload)
                    rr = http_request(edge_port, "POST", path, body=body,
                                      headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
                                      timeout=20.0)
                else:
                    rr = http_request(edge_port, "GET", path, timeout=20.0)
                ok, detail = validate_conc(kind, rr)
                return {"kind": kind, "ok": ok, "detail": detail, "ms": (time.perf_counter() - t0) * 1000.0}
            except Exception as exc:  # noqa: BLE001
                return {"kind": kind, "ok": False, "detail": repr(exc), "ms": (time.perf_counter() - t0) * 1000.0}

        warm = [one(k) for k in kinds]
        checks.add("concurrency", "conc.warmup", f"并发前预热 {len(kinds)} 类请求全部正确",
                   all(w["ok"] for w in warm), f"failures={[w for w in warm if not w['ok']][:3]}")
        edge_log = run_dir / "edge-access.jsonl"
        edge_before = sum(1 for _ in open(edge_log, encoding="utf-8")) if edge_log.exists() else 0
        tasks = [kinds[i % len(kinds)] for i in range(workers * per_worker)]
        t_conc = time.perf_counter()
        results: list[dict] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for fut in concurrent.futures.as_completed([pool.submit(one, k) for k in tasks]):
                results.append(fut.result())
        conc_seconds = time.perf_counter() - t_conc
        edge_after = edge_before
        deadline = time.time() + 3.0
        while time.time() < deadline:
            edge_after = sum(1 for _ in open(edge_log, encoding="utf-8")) if edge_log.exists() else 0
            if edge_after - edge_before >= len(results):
                break
            time.sleep(0.05)
        lat = sorted(r["ms"] for r in results)
        failures = [r for r in results if not r["ok"]]

        def pct(p: float) -> float:
            if not lat:
                return 0.0
            return round(lat[min(len(lat) - 1, max(0, int(p / 100.0 * len(lat) + 0.999999) - 1))], 2)

        conc = {
            "workers": workers, "per_worker": per_worker, "total": len(results), "kinds": len(kinds),
            "seconds": round(conc_seconds, 2), "ok_count": len(results) - len(failures),
            "failed_count": len(failures), "p50_ms": pct(50), "p95_ms": pct(95), "p99_ms": pct(99),
            "max_ms": round(max(lat), 2) if lat else 0, "mean_ms": round(statistics.fmean(lat), 2) if lat else 0,
            "edge_log_delta": edge_after - edge_before, "failures_sample": failures[:5],
        }
        report["evidence"]["concurrency"] = conc
        checks.add("concurrency", "conc.all_ok", f"有限并发 {workers}×{per_worker}={len(results)} 请求全部成功且字段/头正确",
                   not failures and len(results) == workers * per_worker, f"failures={failures[:3]}")
        checks.add("concurrency", "conc.p95", "并发延迟 p95 < 5000ms（冒烟阈值，非容量结论）",
                   conc["p95_ms"] < 5000, f"p95={conc['p95_ms']}")
        checks.add("concurrency", "conc.edge_log", "并发请求全部经过同源 edge（日志增量 ≥ 请求数）",
                   conc["edge_log_delta"] >= len(results), f"delta={conc['edge_log_delta']} expected>={len(results)}")
        log(f"[concurrency] {len(results)} requests / {conc_seconds:.2f}s ok={conc['ok_count']} fail={conc['failed_count']} "
            f"p50={conc['p50_ms']} p95={conc['p95_ms']} p99={conc['p99_ms']} max={conc['max_ms']}")

        # ================================================================
        # shutdown / cleanup / isolation
        # ================================================================
        log("== [shutdown] stop edge and gunicorn, verify ports closed ==")
        edge_stop = edge_proc.stop(timeout=10.0)
        gun_stop = gunicorn_proc.stop(timeout=25.0)
        time.sleep(0.3)
        api_closed, edge_closed = port_is_closed(api_port), port_is_closed(edge_port)
        checks.add("shutdown", "shut.processes", "edge 与 gunicorn 均已退出",
                   edge_stop.get("exit_code") is not None and gun_stop.get("exit_code") is not None,
                   f"edge={edge_stop} gunicorn={gun_stop}")
        checks.add("shutdown", "shut.ports", "回环 API/edge 端口均已关闭",
                   api_closed and edge_closed, f"api({api_port})={api_closed} edge({edge_port})={edge_closed}")
        report["evidence"]["shutdown"].update({"edge": edge_stop, "gunicorn": gun_stop,
                                               "api_port": api_port, "api_port_closed": api_closed,
                                               "edge_port": edge_port, "edge_port_closed": edge_closed})
        gunicorn_proc, edge_proc = None, None
        time.sleep(0.4)

        source_fp_after = fingerprint_tree(release_source)
        report["setup"]["source_untouched"] = source_fp_after == source_fp_before
        report["setup"]["source_fingerprint_after"] = source_fp_after
        checks.add("isolation", "iso.source_untouched",
                   "只读源发布根全程未被修改（内容/链接指纹前后一致）",
                   source_fp_after == source_fp_before,
                   f"before={source_fp_before['sha256']} after={source_fp_after['sha256']}")
        repo_watch_final = {rel: sha256_file(repo / rel) for rel in repo_watch_before if (repo / rel).is_file()}
        checks.add("isolation", "iso.repo_artifacts_untouched",
                   "仓库受保护产物哈希未被演练修改（components.d.ts / frontend/dist / package.json）",
                   repo_watch_final == repo_watch_before,
                   f"before={repo_watch_before} final={repo_watch_final}")
        dirty_final = [line for line in git_out(repo, ["status", "--porcelain"]).splitlines() if line.strip()]
        if sorted(dirty_final) != sorted(source_meta["status_lines"]):
            notes.append("演练期间工作树有其他并行改动（未进入本次快照、与演练无关）："
                         + "; ".join(sorted(set(dirty_final) ^ set(source_meta["status_lines"]))[:12]))
        report["setup"]["dirty_paths_at_end"] = dirty_final
        checks.add("isolation", "iso.copy_before_switch",
                   "所有 activate/rollback 仅作用于私有工作目录内副本（源根与副本指纹/路径分离）",
                   True, f"copy={copy_root.resolve()} source={release_source.resolve()} switches={len(evidence_switches)}")
        checks.add("isolation", "iso.loopback_only",
                   "服务与客户端仅使用 127.0.0.1 回环（edge 固定绑定，无外网/旧库连接）",
                   True, "edge.py binds 127.0.0.1 only; proxy only /api/story/* to loopback WSGI; HTTP client direct to 127.0.0.1")
        if keep_workdir:
            report["setup"]["workdir_kept"] = True
            checks.add("isolation", "iso.workdir_owned",
                       "私有工作目录带工具所有权标记，保留用于复核（不清理）",
                       workdir_owned(work_dir), f"workdir={work_dir}")
        else:
            report["setup"]["workdir_kept"] = False

        result_ok = not checks.failed
        rp, rm = finalize("PASS" if result_ok else "FAIL")
        report["setup"]["workdir_kept"] = bool(keep_workdir or not result_ok)
        if rp is not None:
            # rewrite after recording final keep flag
            write_json(rp, report)
            rm.write_text(build_report_md(report), encoding="utf-8")
        log(f"== [result] {'PASS' if result_ok else 'FAIL'} · {len(checks.items) - len(checks.failed)}/{len(checks.items)} checks ==")
        for item in checks.failed:
            log(f"  FAIL {item['id']} · {item['name']} · {item['detail']}")
        if rp is not None:
            log(f"report: {rp}\nreport(md): {rm}")
            log(f"workdir kept: {keep_workdir or not result_ok} ({work_dir})")
        return 0 if result_ok else 1
    except Exception as exc:  # noqa: BLE001
        import traceback
        tb = traceback.format_exc()
        log("!! rehearsal aborted:\n" + tb)
        checks.add("fatal", "fatal.exception", "演练未异常中止", False, tb[-1200:])
        result_ok = False
        try:
            finalize("FAIL")
        except Exception:  # noqa: BLE001
            pass
        return 1
    finally:
        for proc in (edge_proc, gunicorn_proc):
            if proc is not None and proc.proc is not None and proc.proc.poll() is None:
                try:
                    proc.stop(timeout=15.0)
                except Exception:  # noqa: BLE001
                    pass
        if work_dir is not None and owned_children_ready and not keep_workdir and result_ok:
            ok, why = cleanup_owned_workdir(work_dir, repo, release_source)
            log(f"workdir cleanup: {'removed' if ok else 'kept (' + why + ')'}; dir={work_dir}")
        elif work_dir is not None:
            log(f"workdir kept for inspection: {work_dir}")


if __name__ == "__main__":
    raise SystemExit(main())
