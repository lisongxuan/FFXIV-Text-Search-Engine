#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FFXIV 2.0 统一版本发布编排 CLI（剧情静态包 + 检索索引 + 可选译文/选项/前置包）。

只做“编排/发布/回滚”，不重复业务逻辑：直接复用
  * scripts/story_export.py     导出/校验剧情静态包
  * scripts/story_translations.py  可选构建/校验 en/ja 译文包（--with-translations）
  * scripts/story_choices.py    可选构建/校验选项叠加包（--with-choices）
  * scripts/story_prerequisites.py 可选构建/校验任务前置包（--with-prerequisites）
  * apis/story_search.py        构建/校验 SQLite 检索索引

发布根目录（--root，或环境变量 FFXIV_STORY_RELEASE_ROOT）布局::

    <root>/
      versions/<build>/story/       剧情静态包（manifest.json + <release>/ + 可选 translations/、choices/、prerequisites/）
      versions/<build>/index/       检索索引目录（current.json + releases/<release>.sqlite）
      versions/<build>/view/        静态服务视图（由本工具生成/刷新，见下）
        manifest.json -> ../story/manifest.json
        <release> -> ../../<保留build>/story/<release>      （所有保留版本的历史 release 链接）
        translations/<release> -> ../../../<build>/story/translations/<release>
        choices/<release> -> ../../../<build>/story/choices/<release>
        prerequisites/<release>.json -> ../../../<build>/story/prerequisites/<release>.json
      versions/<build>/release.json 本次构建的发布元数据
      current -> versions/<build>   ★统一原子指针（当前生效版本）
      previous -> versions/<build>  上一个生效版本（供 rollback）
      story -> current/view         ★稳定静态视图（静态服务器可挂载为 /story/）
      index/                        稳定索引视图（供 story_search 服务使用，随 current 切换热加载）
        current.json -> ../current/index/current.json
        releases     -> ../current/index/releases
      .release.lock / .staging/     构建锁与隔离暂存（构建失败不影响 current）

历史与指针语义：
  * current 切换后，<root>/story/manifest.json 自动跟随新版本；所有保留版本的
    /story/<release>/... 历史静态 URL 继续可读（当前 build 的 view 在切换/刷新时
    重新生成，纳入全部保留 release）。
  * 译文规范 URL /story/translations/<release>/...：当前 release 跟随当前 build
    （当前 build 无译文则不存在/404）；其它历史 release 选最近一次带译文的保留 build。
  * 选项包规范 URL /story/choices/<release>/...：与译文同策略——当前 release 跟随当前
    build（无选项包则 404）；其它历史 release 选最近一次带选项包的保留 build。
  * 任务前置包规范 URL /story/prerequisites/<release>.json：与译文/选项同策略——当前
    release 跟随当前 build（无前置包则 404）；其它历史 release 选最近一次带前置包的保留 build。
  * 同 release 可并存无译文/无选项包/无前置包/仅译文/仅选项/仅前置包及组合的多个 build：
      base=<release>；译文=<release>--tr-<safe tv>-<tr8>；
      选项=<release>--ch-<ch8>；前置=<release>--pr-<pr8>；
      组合按 tr/ch/pr 顺序追加（如 --tr-...--ch-...--pr-...）。
  * <root>/story -> current/view 与 index 视图是稳定链接；首次/旧布局下由 build/activate/
    rollback/repair 自动升级（旧布局为 story -> current/story，无 view/；verify 会提示 repair）。
  * 切换前预检 current/previous/story/index/view 路径：普通文件/目录一律拒绝覆盖；
    符号链接异常由 repair 显式修复（activate/rollback 不静默覆盖非预期链接/文件）。
  * 切换事务：先更新 previous 再原子替换 current；若 current 替换失败则恢复 previous 到原值。
    首次构建（旧 current 无效）失败时回滚本次新建的稳定链接，避免悬空视图。
  * previous==current：rollback 默认与 --to 当前版本均报错（不再静默 no-op）；verify/status
    报告 previous_error；repair 或 activate --to 当前版本可清理异常 previous。
  * 损坏 current：activate --to <build>、rollback（若 previous 有效）或 repair 均可显式恢复；
    repair 自动选择 current/previous/最近校验通过的保留版本。
  * 每次 build 都在 <root>/.staging/<随机>/ 完成 导出 → 可选译文/选项/前置包 → 索引 → 全部校验，
    再原子移动到 versions/<build>；--no-activate 不切指针，但会刷新当前视图以纳入新保留版本。
  * build 名：按是否带译文/选项包/前置包追加后缀（旧的无后缀/仅译文名保持不变）：
    无译文无选项=release；仅译文=release--tr-<safe-version>-<译文树摘要前8位>；
    仅选项=release--ch-<选项树摘要前8位>；仅前置=release--pr-<前置摘要前8位>；
    组合=release--tr-...--ch-...--pr-...（按需出现）。
  * 无本机路径硬编码；脚本位置由本文件推导，上游/CSV 路径默认由既有脚本推导，
    也可显式传 --source / --reader-out / --mix。
  * 不联网、不写数据库、不触碰线上；仅写 --root 目录。

常用命令::

    python scripts/story_release.py build --root /tmp/ffxiv-v2-release --version 2026.10.06.0000.0000
    python scripts/story_release.py build --root /tmp/ffxiv-v2-release --version 2026.10.06.0000.0000 \
        --with-translations --translations-version 7.58
    python scripts/story_release.py build --root /tmp/ffxiv-v2-release --version 2026.10.06.0000.0000 \
        --with-translations --translations-version 7.58 --with-choices
    python scripts/story_release.py build --root /tmp/ffxiv-v2-release --version 2026.10.06.0000.0000 \
        --with-translations --translations-version 7.58 --with-choices --with-prerequisites
    python scripts/story_release.py verify  --root /tmp/ffxiv-v2-release
    python scripts/story_release.py status  --root /tmp/ffxiv-v2-release
    python scripts/story_release.py rollback --root /tmp/ffxiv-v2-release
    python scripts/story_release.py activate --root /tmp/ffxiv-v2-release --to <build>
    python scripts/story_release.py repair   --root /tmp/ffxiv-v2-release [--to <build>]
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # POSIX 部署环境；Windows 下降级为无跨进程锁
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore

REPO_ROOT = Path(__file__).resolve().parents[1]
STORY_EXPORT_SCRIPT = REPO_ROOT / "scripts" / "story_export.py"
STORY_TRANSLATIONS_SCRIPT = REPO_ROOT / "scripts" / "story_translations.py"
STORY_CHOICES_SCRIPT = REPO_ROOT / "scripts" / "story_choices.py"
STORY_PREREQUISITES_SCRIPT = REPO_ROOT / "scripts" / "story_prerequisites.py"
STORY_INDEX_SCRIPT = REPO_ROOT / "apis" / "story_search.py"

ROOT_ENV = "FFXIV_STORY_RELEASE_ROOT"
INDEX_PYTHON_ENV = "FFXIV_STORY_PYTHON"
RELEASE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
BUILD_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
STATE_SCHEMA = 1

# 稳定视图（相对 root）：
#   story -> current/view   （每版本 view/ 保存当前 manifest + 所有保留 release 的历史链接 + 译文链接）
#   index/current.json / index/releases 仍指向 current/index/...
# LEGACY_STORY_TARGET 是 v1 布局（story -> current/story），由 repair/activate/build 自动升级。
VIEW_STORY_TARGET = "current/view"
LEGACY_STORY_TARGET = "current/story"
VIEW_DIR_NAME = "view"
VIEW_INDEX_POINTER_TARGET = "../current/index/current.json"
VIEW_INDEX_RELEASES_TARGET = "../current/index/releases"
MAX_SUBPROCESS_OUTPUT = 16 * 1024 * 1024  # 解析 JSON 摘要上限（足以容纳清单摘要）


class StoryReleaseError(Exception):
    """可预期的编排/校验/切换错误（CLI 输出中文错误并非零退出）。"""


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _emit_progress(message: str) -> None:
    # 进度写 stderr；stdout 只输出最终 JSON 摘要，方便脚本解析。
    print(message, file=sys.stderr, flush=True)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (".%s.tmp-%d-%s" % (path.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _path_kind(path: Path) -> str:
    """不跟随符号链接判断路径类型：missing/symlink/dir/file/other/error。"""
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "error"
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if stat.S_ISDIR(st.st_mode):
        return "dir"
    if stat.S_ISREG(st.st_mode):
        return "file"
    return "other"


def _atomic_symlink(target: str, link_path: Path) -> None:
    """原子替换符号链接；绝不覆盖普通文件/目录（存在非符号链接时拒绝）。"""
    kind = _path_kind(link_path)
    if kind not in ("missing", "symlink"):
        raise StoryReleaseError("拒绝覆盖普通文件/目录: %s（现有类型: %s）" % (link_path, kind))
    link_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = link_path.parent / (".%s.tmp-%d-%s" % (link_path.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        os.symlink(target, str(tmp))
        # os.replace(symlink, symlink|missing) 原子；再次确认没有在竞态中变成普通文件。
        if _path_kind(link_path) not in ("missing", "symlink"):
            raise StoryReleaseError("拒绝覆盖普通文件/目录: %s" % link_path)
        os.replace(str(tmp), str(link_path))
        _fsync_dir(link_path.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _read_link(path: Path) -> Optional[str]:
    kind = _path_kind(path)
    if kind == "missing":
        return None
    if kind != "symlink":
        raise StoryReleaseError("不是符号链接: %s（现有类型: %s）" % (path, kind))
    try:
        return os.readlink(str(path))
    except OSError as exc:
        raise StoryReleaseError("无法读取符号链接 %s: %s" % (path, exc)) from exc


def _unlink_symlink(path: Path) -> bool:
    """仅删除符号链接；不存在返回 False；普通文件/目录拒绝。"""
    kind = _path_kind(path)
    if kind == "missing":
        return False
    if kind != "symlink":
        raise StoryReleaseError("拒绝删除非符号链接: %s（现有类型: %s）" % (path, kind))
    os.unlink(str(path))
    _fsync_dir(path.parent)
    return True


def _resolve_root(arg: Optional[str]) -> Path:
    raw = (arg or "").strip() or os.environ.get(ROOT_ENV, "").strip()
    if not raw:
        raise StoryReleaseError("必须提供 --root（或环境变量 %s）指定发布根目录" % ROOT_ENV)
    return Path(raw).expanduser().resolve()


@contextlib.contextmanager
def _release_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".release.lock"
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


def _run_json(cmd: Sequence[str], *, label: str, timeout: int = 1800) -> Dict[str, Any]:
    """运行既有脚本并解析其 stdout JSON；失败抛中文错误（含 stderr 尾部）。"""
    _emit_progress("[run] %s: %s" % (label, " ".join(str(x) for x in cmd)))
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    try:
        res = subprocess.run(
            [str(x) for x in cmd], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, env=env,
        )
    except FileNotFoundError as exc:
        raise StoryReleaseError("%s 启动失败: %s" % (label, exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise StoryReleaseError("%s 超时（%ss）" % (label, timeout)) from exc
    if len(res.stdout) > MAX_SUBPROCESS_OUTPUT:
        raise StoryReleaseError("%s 输出过大" % label)
    if res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip()
        if len(detail) > 2000:
            detail = detail[-2000:]
        raise StoryReleaseError("%s 失败（exit %d）: %s" % (label, res.returncode, detail or "无错误输出"))
    try:
        payload = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise StoryReleaseError(
            "%s 输出不是有效 JSON: %s；stdout 尾部: %s"
            % (label, exc, (res.stdout or "")[-500:])
        ) from exc
    if not isinstance(payload, dict):
        raise StoryReleaseError("%s 输出 JSON 顶层必须是对象" % label)
    return payload


def _find_index_python(explicit: Optional[str]) -> str:
    """找一个能 import flask 的 Python 来运行 apis/story_search.py（CLI 复用）。"""
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get(INDEX_PYTHON_ENV, "").strip()
    if env:
        candidates.append(env)
    candidates.append(sys.executable)
    for rel in (
        Path("apis") / ".venv" / "bin" / "python",
        Path("apis") / ".venv" / "Scripts" / "python.exe",
        Path("scripts") / ".venv" / "bin" / "python",
    ):
        p = REPO_ROOT / rel
        if p.is_file():
            candidates.append(str(p))
    seen = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        try:
            probe = subprocess.run(
                [cand, "-c", "import flask, sqlite3"],
                capture_output=True, text=True, timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if probe.returncode == 0:
            return cand
    raise StoryReleaseError(
        "找不到可运行检索脚本的 Python（需要 Flask）；请用 apis/.venv/bin/python 运行本脚本，"
        "或设置 %s 指向含 Flask 的解释器" % INDEX_PYTHON_ENV
    )


# --------------------------------------------------------------------------- #
# 译文包校验（编排层结构完整性；源键/内容映射由 story_translations.py 负责）
# --------------------------------------------------------------------------- #

def _safe_token(value: str) -> str:
    token = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip())[:24].strip("._-")
    return token or "tr"


def _validate_translations_tree(story_dir: Path, release: str, tv: str,
                                quest_ids: Sequence[int]) -> Dict[str, Any]:
    """校验 <story>/translations/<release>/*.json 的结构与文件集合，计算确定性树摘要。"""
    tr_root = story_dir / "translations" / release
    if not tr_root.is_dir():
        raise StoryReleaseError("缺少译文目录: %s" % tr_root)
    expected = {"%d.json" % qid for qid in quest_ids}
    actual = {p.name for p in tr_root.iterdir() if p.is_file()}
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise StoryReleaseError(
            "译文文件集合与 catalog 不一致（缺失 %d，多余 %d）: %s%s"
            % (len(missing), len(extra), missing[:5], extra[:5])
        )
    quest_dir = story_dir / release / "quests"
    h = hashlib.sha256()
    h.update(b"ffxiv-story-translations-v1\n")
    total_lines = 0
    files = 0
    for qid in sorted(quest_ids):
        name = "%d.json" % qid
        path = tr_root / name
        raw = path.read_bytes()
        if len(raw) > 8 * 1024 * 1024:
            raise StoryReleaseError("译文文件过大: %s" % name)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StoryReleaseError("译文文件不是有效 JSON: %s: %s" % (name, exc)) from exc
        if not isinstance(obj, dict) or set(obj.keys()) != {"release", "questId", "version", "lines"}:
            raise StoryReleaseError("译文文件字段必须且只能为 release/questId/version/lines: %s" % name)
        if obj.get("release") != release or obj.get("questId") != qid or obj.get("version") != tv:
            raise StoryReleaseError("译文文件元数据不匹配: %s" % name)
        lines = obj.get("lines")
        if not isinstance(lines, dict):
            raise StoryReleaseError("译文 lines 必须是对象: %s" % name)
        # 校验 beat 下标在静态包任务 beats 范围内；en/ja 均为字符串且至少一语非空
        # （story_translations.py 的单语保留：缺失侧写 ""；两语皆空的行不写入）。
        qdata = json.loads((quest_dir / name).read_text(encoding="utf-8"))
        n_beats = len(qdata.get("beats") or [])
        for k, v in lines.items():
            if not isinstance(k, str) or not re.fullmatch(r"0|[1-9][0-9]*", k):
                raise StoryReleaseError("译文 beat 键非法: %s :: %r" % (name, k))
            if int(k) >= n_beats:
                raise StoryReleaseError("译文 beat 越界: %s :: %s >= %d" % (name, k, n_beats))
            if (not isinstance(v, dict) or set(v.keys()) != {"en", "ja"}
                    or not isinstance(v.get("en"), str) or not isinstance(v.get("ja"), str)):
                raise StoryReleaseError("译文行值必须为 {en, ja} 字符串: %s :: %s" % (name, k))
            if v.get("en") == "" and v.get("ja") == "":
                raise StoryReleaseError("译文行 en/ja 均为空（双空行不应写入 lines）: %s :: %s" % (name, k))
        total_lines += len(lines)
        files += 1
        h.update(name.encode("utf-8") + b"\0" + raw + b"\0")
    return {"version": tv, "files": files, "lines": total_lines, "digest": h.hexdigest()}


def _verify_choices_package(story_dir: Path, release: str) -> Dict[str, Any]:
    """复用 scripts/story_choices.py verify 校验选项包结构/kind2/占位/正文重复等。

    返回 {files, lines, options, bytes, digest}；digest 为生成器与发布编排共用的确定性
    树摘要（sha256("ffxiv-story-choices-v1\n" + 按 qid 升序 name\0raw\0)）。空包合法。
    """
    choices_root = story_dir / "choices"
    info = _run_json(
        [sys.executable, str(STORY_CHOICES_SCRIPT), "verify",
         "--story", str(story_dir), "--choices", str(choices_root)],
        label="选项包校验", timeout=600,
    )
    if (info.get("ok") is not True or info.get("action") != "verify-choices"
            or info.get("release") != release):
        raise StoryReleaseError("选项包校验结果与剧情包不一致")
    digest = info.get("digest")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise StoryReleaseError("选项包校验返回非法 digest: %r" % (digest,))
    out: Dict[str, Any] = {"digest": digest}
    for key in ("files", "lines", "options", "bytes"):
        val = info.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise StoryReleaseError("选项包校验返回非法 %s: %r" % (key, val))
        out[key] = val
    return out


def _verify_prerequisites_package(story_dir: Path, release: str) -> Dict[str, Any]:
    """复用 scripts/story_prerequisites.py verify 校验任务前置包。

    返回 {digest, quests, unknown, bytes}；digest 为生成器与发布编排共用的确定性
    文件摘要（sha256("ffxiv-story-prerequisites-v1\\n" + 文件字节)）。
    """
    prereq_root = story_dir / "prerequisites"
    info = _run_json(
        [sys.executable, str(STORY_PREREQUISITES_SCRIPT), "verify",
         "--story", str(story_dir), "--prerequisites", str(prereq_root)],
        label="前置包校验", timeout=600,
    )
    if (info.get("ok") is not True
            or info.get("action") != "verify-prerequisites"
            or info.get("release") != release):
        raise StoryReleaseError("前置包校验结果与剧情包不一致")
    if info.get("subset") is True:
        raise StoryReleaseError("完整发布不接受子集前置包（subset=true）")
    digest = info.get("digest")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise StoryReleaseError("前置包校验返回非法 digest: %r" % (digest,))
    out: Dict[str, Any] = {"digest": digest}
    for key in ("quests", "unknown", "bytes"):
        val = info.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise StoryReleaseError("前置包校验返回非法 %s: %r" % (key, val))
        out[key] = val
    return out


# --------------------------------------------------------------------------- #
# 发布目录/校验
# --------------------------------------------------------------------------- #

def _verify_build_tree(root: Path, build: str, *, index_python: str,
                       translations_version: Optional[str] = None) -> Dict[str, Any]:
    """对 <root>/versions/<build> 做完整校验（复用 story_export / story_search 校验 + 译文结构）。"""
    vdir = root / "versions" / build
    if not BUILD_RE.fullmatch(build) or not vdir.is_dir():
        raise StoryReleaseError("版本不存在或名称非法: %s" % build)
    return _verify_version_dir(vdir, build, index_python=index_python,
                               translations_version=translations_version)


def _verify_version_dir(vdir: Path, build: str, *, index_python: str,
                        translations_version: Optional[str] = None) -> Dict[str, Any]:
    """对单个版本目录（含 story/、index/、release.json）做完整校验。"""
    if not BUILD_RE.fullmatch(build) or not vdir.is_dir():
        raise StoryReleaseError("版本目录不存在或名称非法: %s" % build)
    meta_path = vdir / "release.json"
    if not meta_path.is_file():
        raise StoryReleaseError("缺少发布元数据: %s" % meta_path)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StoryReleaseError("发布元数据损坏: %s" % meta_path) from exc
    if not isinstance(meta, dict) or meta.get("schema") != STATE_SCHEMA:
        raise StoryReleaseError("发布元数据 schema 非 1: %s" % meta_path)
    if meta.get("build") != build:
        raise StoryReleaseError("发布元数据 build 与目录不一致: %s" % build)
    release = meta.get("release")
    version = meta.get("version")
    if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
        raise StoryReleaseError("发布元数据 release 非法: %r" % (release,))
    if not isinstance(version, str) or not version.strip():
        raise StoryReleaseError("发布元数据 version 非法")
    story_dir = vdir / "story"
    index_dir = vdir / "index"
    if not story_dir.is_dir() or not index_dir.is_dir():
        raise StoryReleaseError("版本缺少 story/ 或 index/: %s" % build)

    export_verify = _run_json(
        [sys.executable, str(STORY_EXPORT_SCRIPT), "verify", "--out", str(story_dir)],
        label="剧情包校验(%s)" % build, timeout=600,
    )
    if export_verify.get("ok") is not True or export_verify.get("release") != release \
            or export_verify.get("version") != version:
        raise StoryReleaseError("剧情包校验结果与发布元数据不一致: %s" % build)
    if export_verify.get("manifest_points_to_release") is not True:
        raise StoryReleaseError("剧情包 manifest 未指向当前 release: %s" % build)

    index_verify = _run_json(
        [index_python, str(STORY_INDEX_SCRIPT), "verify", "--story", str(story_dir),
         "--index-dir", str(index_dir)],
        label="检索索引校验(%s)" % build, timeout=600,
    )
    if (index_verify.get("ok") is not True or index_verify.get("bound_to_story") is not True
            or index_verify.get("release") != release or index_verify.get("version") != version):
        raise StoryReleaseError("检索索引校验失败或与剧情包不一致: %s" % build)
    idx_meta = meta.get("index") or {}
    if idx_meta.get("sha256") != index_verify.get("sha256") \
            or idx_meta.get("package_digest") != index_verify.get("package_digest") \
            or idx_meta.get("n_indexed") != index_verify.get("n_indexed"):
        raise StoryReleaseError("发布元数据 index 摘要与索引文件不一致: %s" % build)
    story_meta = meta.get("story") or {}
    for key in ("digest", "quests", "beats", "chars", "files", "bytes"):
        if story_meta.get(key) != export_verify.get(key):
            raise StoryReleaseError("发布元数据 story.%s 与剧情包不一致: %s" % (key, build))

    catalog_quest_ids: Optional[List[int]] = None

    def _quest_ids() -> List[int]:
        nonlocal catalog_quest_ids
        if catalog_quest_ids is None:
            catalog = json.loads((story_dir / release / "catalog.json").read_text(encoding="utf-8"))
            catalog_quest_ids = [q["id"] for ch in catalog.get("chapters") or []
                                 for q in ch.get("quests") or []]
        return catalog_quest_ids

    tr_meta = meta.get("translations")
    if not isinstance(tr_meta, dict) or not isinstance(tr_meta.get("enabled"), bool):
        raise StoryReleaseError("发布元数据 translations 非法: %s" % build)
    tr_info: Dict[str, Any] = {"enabled": tr_meta["enabled"]}
    if tr_meta["enabled"]:
        tv = tr_meta.get("version")
        if not isinstance(tv, str) or not tv.strip():
            raise StoryReleaseError("发布元数据译文 version 非法: %s" % build)
        if translations_version is not None and tv != translations_version:
            raise StoryReleaseError(
                "版本 %s 的译文版本为 %r，与请求 %r 不一致" % (build, tv, translations_version)
            )
        checked = _validate_translations_tree(story_dir, release, tv, _quest_ids())
        if tr_meta.get("digest") != checked["digest"] or tr_meta.get("files") != checked["files"] \
                or tr_meta.get("lines") != checked["lines"]:
            raise StoryReleaseError("发布元数据译文摘要/统计与译文目录不一致: %s" % build)
        tr_info.update({"version": tv, "digest": checked["digest"],
                        "files": checked["files"], "lines": checked["lines"]})
    else:
        if (story_dir / "translations").exists():
            raise StoryReleaseError("无译文版本却存在 story/translations: %s" % build)
        if tr_meta.get("version") is not None or tr_meta.get("digest") is not None:
            raise StoryReleaseError("发布元数据译文字段与 enabled=false 不一致: %s" % build)

    # 选项包：旧版本 release.json 可能没有 choices 字段（按 disabled 兼容）。
    ch_meta = meta.get("choices")
    if ch_meta is None:
        ch_meta = {"enabled": False}
    if not isinstance(ch_meta, dict) or not isinstance(ch_meta.get("enabled"), bool):
        raise StoryReleaseError("发布元数据 choices 非法: %s" % build)
    ch_info: Dict[str, Any] = {"enabled": ch_meta["enabled"]}
    if ch_meta["enabled"]:
        if (not isinstance(ch_meta.get("digest"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", ch_meta["digest"])):
            raise StoryReleaseError("发布元数据选项 digest 非法: %s" % build)
        for key in ("files", "lines", "options", "bytes"):
            val = ch_meta.get(key)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise StoryReleaseError("发布元数据选项 %s 非法: %s" % (key, build))
        checked_ch = _verify_choices_package(story_dir, release)
        if any(ch_meta.get(key) != checked_ch[key]
               for key in ("digest", "files", "lines", "options", "bytes")):
            raise StoryReleaseError("发布元数据选项摘要/统计与选项目录不一致: %s" % build)
        ch_info.update(checked_ch)
    else:
        if (story_dir / "choices").exists():
            raise StoryReleaseError("无选项版本却存在 story/choices: %s" % build)
        if any(ch_meta.get(k) is not None for k in ("digest", "files", "lines", "options", "bytes")):
            raise StoryReleaseError("发布元数据选项字段与 enabled=false 不一致: %s" % build)

    # 前置包：旧版本 release.json 可能没有 prerequisites 字段（按 disabled 兼容）。
    pr_meta = meta.get("prerequisites")
    if pr_meta is None:
        pr_meta = {"enabled": False}
    if not isinstance(pr_meta, dict) or not isinstance(pr_meta.get("enabled"), bool):
        raise StoryReleaseError("发布元数据 prerequisites 非法: %s" % build)
    pr_info: Dict[str, Any] = {"enabled": pr_meta["enabled"]}
    if pr_meta["enabled"]:
        if (not isinstance(pr_meta.get("digest"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", pr_meta["digest"])):
            raise StoryReleaseError("发布元数据前置 digest 非法: %s" % build)
        for key in ("quests", "unknown", "bytes"):
            val = pr_meta.get(key)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise StoryReleaseError("发布元数据前置 %s 非法: %s" % (key, build))
        checked_pr = _verify_prerequisites_package(story_dir, release)
        if any(pr_meta.get(key) != checked_pr[key]
               for key in ("digest", "quests", "unknown", "bytes")):
            raise StoryReleaseError("发布元数据前置摘要/统计与前置包不一致: %s" % build)
        pr_info.update(checked_pr)
    else:
        if (story_dir / "prerequisites").exists():
            raise StoryReleaseError("无前置版本却存在 story/prerequisites: %s" % build)
        if any(pr_meta.get(k) is not None for k in ("digest", "quests", "unknown", "bytes")):
            raise StoryReleaseError("发布元数据前置字段与 enabled=false 不一致: %s" % build)

    return {
        "build": build,
        "release": release,
        "version": version,
        "story_dir": str(story_dir),
        "index_dir": str(index_dir),
        "story": {"digest": export_verify.get("digest"), "quests": export_verify.get("quests"),
                  "beats": export_verify.get("beats"), "chars": export_verify.get("chars"),
                  "files": export_verify.get("files"), "bytes": export_verify.get("bytes")},
        "index": {"sha256": index_verify.get("sha256"),
                  "package_digest": index_verify.get("package_digest"),
                  "n_indexed": index_verify.get("n_indexed"),
                  "size_bytes": index_verify.get("size_bytes")},
        "translations": tr_info,
        "choices": ch_info,
        "prerequisites": pr_info,
    }


def _read_build_meta(root: Path, build: str) -> Optional[Dict[str, Any]]:
    p = root / "versions" / build / "release.json"
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def _peek_build_link(root: Path, link_name: str) -> Dict[str, Any]:
    """不抛错地读取 root/<link_name> 发布指针状态（用于恢复/修复/状态报告）。"""
    p = root / link_name
    kind = _path_kind(p)
    if kind == "missing":
        return {"state": "missing", "kind": kind, "build": None, "target": None, "error": None}
    if kind != "symlink":
        return {"state": "not_symlink", "kind": kind, "build": None, "target": None,
                "error": "%s 不是符号链接（现有类型: %s），拒绝覆盖普通文件/目录" % (p, kind)}
    try:
        target = os.readlink(str(p))
    except OSError as exc:
        return {"state": "error", "kind": kind, "build": None, "target": None,
                "error": "无法读取 %s: %s" % (p, exc)}
    normalized = target.rstrip("/")
    if not normalized.startswith("versions/"):
        return {"state": "invalid", "kind": kind, "build": None, "target": target,
                "error": "%s 指向非法目标: %r" % (p, target)}
    build = normalized[len("versions/"):]
    if not BUILD_RE.fullmatch(build) or not (root / "versions" / build).is_dir():
        return {"state": "broken", "kind": kind, "build": None, "target": target,
                "error": "%s 指向不存在的版本: %r" % (p, target)}
    return {"state": "ok", "kind": kind, "build": build, "target": target, "error": None}


def _link_build(root: Path, link_name: str) -> Optional[str]:
    """严格读取 root/<link_name>；不存在返回 None；非法/损坏抛错。"""
    st = _peek_build_link(root, link_name)
    if st["state"] == "missing":
        return None
    if st["state"] != "ok":
        raise StoryReleaseError(st["error"] or ("%s 状态异常" % link_name))
    return st["build"]


def _retained_build_entries(root: Path) -> Dict[str, Dict[str, Any]]:
    """扫描 versions/* 中元数据有效、story/<release> 存在的保留版本（用于生成视图）。"""
    versions_dir = root / "versions"
    entries: Dict[str, Dict[str, Any]] = {}
    if not versions_dir.is_dir():
        return entries
    for d in sorted(versions_dir.iterdir(), key=lambda p: p.name):
        if not d.is_dir() or not BUILD_RE.fullmatch(d.name):
            continue
        meta = _read_build_meta(root, d.name)
        if not isinstance(meta, dict) or meta.get("schema") != STATE_SCHEMA:
            continue
        release = meta.get("release")
        version = meta.get("version")
        if (not isinstance(release, str) or not RELEASE_RE.fullmatch(release)
                or not isinstance(version, str) or not version.strip()):
            continue
        if not (d / "story" / release).is_dir():
            continue
        tr = meta.get("translations") if isinstance(meta.get("translations"), dict) else {}
        tr_ok = (tr.get("enabled") is True) and (d / "story" / "translations" / release).is_dir()
        ch = meta.get("choices") if isinstance(meta.get("choices"), dict) else {}
        ch_ok = (ch.get("enabled") is True) and (d / "story" / "choices" / release).is_dir()
        pr = meta.get("prerequisites") if isinstance(meta.get("prerequisites"), dict) else {}
        pr_ok = (
            (pr.get("enabled") is True)
            and (d / "story" / "prerequisites" / (release + ".json")).is_file()
        )
        entries[d.name] = {
            "build": d.name,
            "release": release,
            "version": version,
            "created_at": str(meta.get("created_at") or ""),
            "translations": tr_ok,
            "translations_version": tr.get("version") if tr_ok else None,
            "choices": ch_ok,
            "choices_digest": ch.get("digest") if ch_ok else None,
            "prerequisites": pr_ok,
            "prerequisites_digest": pr.get("digest") if pr_ok else None,
        }
    return entries


def _latest_entry(cands, *, require_translations: bool = False,
                  require_choices: bool = False,
                  require_prerequisites: bool = False):
    pool = [e for e in cands
            if (not require_translations or e["translations"])
            and (not require_choices or e["choices"])
            and (not require_prerequisites or e["prerequisites"])]
    if not pool:
        return None
    return max(pool, key=lambda e: (e["created_at"], e["build"]))


def _expected_view_links(root: Path, target_build: str) -> Dict[str, str]:
    """计算 versions/<target>/view 下应有的相对符号链接映射。

    语义：
      * manifest.json -> ../story/manifest.json（随 current 切换自动生效）
      * <release> -> ../../<保留build>/story/<release>（所有保留 release 的历史静态 URL）
      * translations/<release> -> ../../../<build>/story/translations/<release>
          - 当前 target 的 release：仅当 target 带译文时暴露 target 的译文；target 无译文则不存在（404）
          - 其它历史 release：选最近一次带译文的保留 build（created_at, build 最大）
      * choices/<release> -> ../../../<build>/story/choices/<release>
          - 与译文同策略：当前 release 跟随 target（target 无选项包则 404）；
            其它历史 release 选最近一次带选项包的保留 build。
      * prerequisites/<release>.json -> ../../../<build>/story/prerequisites/<release>.json
          - 与译文/选项同策略：当前 release 跟随 target（target 无前置包则 404）；
            其它历史 release 选最近一次带前置包的保留 build。
    """
    entries = _retained_build_entries(root)
    target = entries.get(target_build)
    if target is None:
        raise StoryReleaseError("目标版本元数据/内容不完整，无法生成视图: %s" % target_build)
    target_release = target["release"]
    spec: Dict[str, str] = {"manifest.json": "../story/manifest.json"}
    releases = sorted({e["release"] for e in entries.values()})
    for rel in releases:
        if rel == target_release:
            content_build = target_build
        else:
            chosen = _latest_entry([e for e in entries.values() if e["release"] == rel])
            if chosen is None:
                continue
            content_build = chosen["build"]
        spec[rel] = "../../%s/story/%s" % (content_build, rel)
        if rel == target_release:
            tr_build = target_build if target["translations"] else None
        else:
            chosen_tr = _latest_entry(
                [e for e in entries.values() if e["release"] == rel and e["translations"]],
                require_translations=True,
            )
            tr_build = chosen_tr["build"] if chosen_tr is not None else None
        if tr_build is not None:
            spec["translations/" + rel] = "../../../%s/story/translations/%s" % (tr_build, rel)
        if rel == target_release:
            ch_build = target_build if target["choices"] else None
        else:
            chosen_ch = _latest_entry(
                [e for e in entries.values() if e["release"] == rel and e["choices"]],
                require_choices=True,
            )
            ch_build = chosen_ch["build"] if chosen_ch is not None else None
        if ch_build is not None:
            spec["choices/" + rel] = "../../../%s/story/choices/%s" % (ch_build, rel)
        if rel == target_release:
            pr_build = target_build if target["prerequisites"] else None
        else:
            chosen_pr = _latest_entry(
                [e for e in entries.values() if e["release"] == rel and e["prerequisites"]],
                require_prerequisites=True,
            )
            pr_build = chosen_pr["build"] if chosen_pr is not None else None
        if pr_build is not None:
            spec["prerequisites/%s.json" % rel] = (
                "../../../%s/story/prerequisites/%s.json" % (pr_build, rel)
            )
    return spec


def _view_problems(root: Path, target_build: str):
    """比较 versions/<target>/view 与实际期望；返回 (issues, spec)。"""
    issues: List[str] = []
    try:
        spec = _expected_view_links(root, target_build)
    except StoryReleaseError as exc:
        return [str(exc)], {}
    view_path = root / "versions" / target_build / VIEW_DIR_NAME
    kind = _path_kind(view_path)
    if kind != "dir":
        return ["视图目录缺失或类型异常（%s）: %s" % (kind, view_path)], spec
    actual: Dict[str, str] = {}
    try:
        entries = sorted(view_path.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        return ["无法读取视图目录 %s: %s" % (view_path, exc)], spec
    for entry in entries:
        if entry.name in ("translations", "choices", "prerequisites"):
            prefix = entry.name + "/"
            if _path_kind(entry) != "dir":
                issues.append("视图 %s 不是目录: %s" % (entry.name, entry))
                continue
            try:
                tr_entries = sorted(entry.iterdir(), key=lambda p: p.name)
            except OSError as exc:
                issues.append("无法读取视图 %s 目录 %s: %s" % (entry.name, entry, exc))
                continue
            for sub in tr_entries:
                key = prefix + sub.name
                if _path_kind(sub) != "symlink":
                    issues.append("视图内存在非符号链接条目: %s" % sub)
                    continue
                actual[key] = os.readlink(str(sub))
        else:
            if _path_kind(entry) != "symlink":
                issues.append("视图内存在非符号链接条目: %s" % entry)
                continue
            actual[entry.name] = os.readlink(str(entry))
    for key, want in spec.items():
        if key not in actual:
            issues.append("缺少视图链接 %s -> %s" % (key, want))
        elif actual[key] != want:
            issues.append("视图链接目标不一致 %s: %r != 预期 %r" % (key, actual[key], want))
        elif not (view_path / key).exists():
            issues.append("视图链接悬空: %s -> %s" % (key, actual[key]))
    for key in sorted(actual):
        if key not in spec:
            issues.append("视图内多余链接 %s -> %s" % (key, actual[key]))
    return issues, spec


def _prepare_view_dir(root: Path, target_build: str) -> Dict[str, Any]:
    """生成/原子替换 versions/<target>/view（不触碰 current；不改动 story/index 指针）。"""
    vdir = root / "versions" / target_build
    if not BUILD_RE.fullmatch(target_build) or not vdir.is_dir():
        raise StoryReleaseError("版本不存在或名称非法: %s" % target_build)
    view_path = vdir / VIEW_DIR_NAME
    vk = _path_kind(view_path)
    if vk not in ("missing", "dir"):
        raise StoryReleaseError("拒绝覆盖普通文件/非常规视图目录: %s（现有类型: %s）" % (view_path, vk))
    spec = _expected_view_links(root, target_build)
    tag = "%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])
    tmp_view = vdir / (".view.tmp-" + tag)
    backup = vdir / (".view.old-" + tag)
    try:
        tmp_view.mkdir(parents=False, exist_ok=False)
        (tmp_view / "translations").mkdir()
        (tmp_view / "choices").mkdir()
        (tmp_view / "prerequisites").mkdir()
        for rel, want in spec.items():
            p = tmp_view / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(want, str(p))
            if not p.exists():
                raise StoryReleaseError("生成视图时链接目标不存在: %s -> %s" % (rel, want))
        had_view = (_path_kind(view_path) == "dir")
        if had_view:
            os.replace(str(view_path), str(backup))
        try:
            os.replace(str(tmp_view), str(view_path))
        except BaseException as exc:
            restore_failed = False
            if had_view:
                if _path_kind(view_path) == "missing":
                    try:
                        os.replace(str(backup), str(view_path))
                    except BaseException as rexc:  # noqa: BLE001
                        restore_failed = True
                        raise StoryReleaseError(
                            "替换视图失败且恢复旧视图失败: %s（旧视图保留在 %s）" % (rexc, backup)
                        ) from exc
                else:
                    restore_failed = True
            if not restore_failed:
                raise
        if had_view and backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        _fsync_dir(vdir)
        return {"view": str(view_path), "links": len(spec), "repaired": had_view}
    finally:
        if tmp_view.exists():
            shutil.rmtree(tmp_view, ignore_errors=True)
        if backup.exists() and _path_kind(view_path) == "dir":
            # 旧视图已恢复/新视图已就位时清掉备份；恢复失败则保留备份供人工处理并报错。
            shutil.rmtree(backup, ignore_errors=True)


def _preflight_view_paths(root: Path, target_build: str, *, repair: bool = False) -> None:
    """校验稳定 story/index 视图与目标版本 view 路径类型；普通文件/目录一律拒绝。"""
    story_path = root / "story"
    sk = _path_kind(story_path)
    if sk == "symlink":
        cur = os.readlink(str(story_path))
        if cur not in (VIEW_STORY_TARGET, LEGACY_STORY_TARGET) and not repair:
            raise StoryReleaseError(
                "%s 指向 %r，预期 %r；如需修复请运行 repair" % (story_path, cur, VIEW_STORY_TARGET)
            )
    elif sk not in ("missing",):
        raise StoryReleaseError("拒绝覆盖普通文件/目录: %s（现有类型: %s）" % (story_path, sk))
    index_view = root / "index"
    ik = _path_kind(index_view)
    if ik == "symlink":
        if not repair:
            raise StoryReleaseError("已存在符号链接 %s（应为稳定索引目录）；请运行 repair" % index_view)
    elif ik == "missing":
        pass
    elif ik != "dir":
        raise StoryReleaseError("拒绝覆盖普通文件/目录: %s（现有类型: %s）" % (index_view, ik))
    else:
        for name, target in (("current.json", VIEW_INDEX_POINTER_TARGET),
                             ("releases", VIEW_INDEX_RELEASES_TARGET)):
            p = index_view / name
            k = _path_kind(p)
            if k == "symlink":
                cur = os.readlink(str(p))
                if cur != target and not repair:
                    raise StoryReleaseError(
                        "%s 指向 %r，预期 %r；如需修复请运行 repair" % (p, cur, target)
                    )
            elif k not in ("missing",):
                raise StoryReleaseError("拒绝覆盖普通文件/目录: %s（现有类型: %s）" % (p, k))
    view_path = root / "versions" / target_build / VIEW_DIR_NAME
    vk = _path_kind(view_path)
    if vk not in ("missing", "dir"):
        raise StoryReleaseError("拒绝覆盖普通文件/非常规视图目录: %s（现有类型: %s）" % (view_path, vk))


def _preflight_runtime_paths(root: Path, target_build: str, *, repair: bool = False) -> None:
    """切换/修复前的完整类型预检：current/previous 与稳定视图；不覆盖普通文件。"""
    for name in ("current", "previous"):
        k = _path_kind(root / name)
        if k not in ("missing", "symlink"):
            raise StoryReleaseError("拒绝覆盖普通文件/目录: %s（现有类型: %s）" % (root / name, k))
    _preflight_view_paths(root, target_build, repair=repair)


def _undo_stable_actions(actions: Sequence[Tuple[Any, ...]]) -> List[str]:
    """逆序回滚 _apply_stable_views 的创建/替换动作；返回无法恢复的错误（尽力而为）。"""
    errs: List[str] = []
    for act in reversed(list(actions)):
        try:
            if act[0] == "unlink":
                p = act[1]
                if _path_kind(p) == "symlink":
                    os.unlink(str(p))
                elif _path_kind(p) == "dir":
                    os.rmdir(str(p))
            elif act[0] == "rmdir":
                p = act[1]
                if _path_kind(p) == "dir":
                    os.rmdir(str(p))
            elif act[0] == "symlink":
                _atomic_symlink(act[2], act[1])
        except BaseException as exc:  # noqa: BLE001
            errs.append(str(exc))
    return errs


def _apply_stable_views(root: Path, *, repair: bool = False) -> Dict[str, Any]:
    """创建/修复稳定 story/index 视图链接。返回可回滚动作（_actions）与可序列化摘要。"""
    actions: List[Tuple[Any, ...]] = []
    story_path = root / "story"
    index_view = root / "index"
    sk = _path_kind(story_path)
    ik = _path_kind(index_view)
    try:
        if sk == "symlink":
            cur = os.readlink(str(story_path))
            if cur != VIEW_STORY_TARGET:
                if cur != LEGACY_STORY_TARGET and not repair:
                    raise StoryReleaseError("story 指向非法目标: %r" % cur)
                _atomic_symlink(VIEW_STORY_TARGET, story_path)
                actions.append(("symlink", story_path, cur))
        elif sk == "missing":
            _atomic_symlink(VIEW_STORY_TARGET, story_path)
            actions.append(("unlink", story_path))
        else:
            raise StoryReleaseError("拒绝覆盖普通文件/目录: %s（现有类型: %s）" % (story_path, sk))
        if ik == "symlink":
            if not repair:
                raise StoryReleaseError("index 是符号链接（应为目录）: %s" % index_view)
            old = os.readlink(str(index_view))
            os.unlink(str(index_view))
            _fsync_dir(root)
            actions.append(("symlink", index_view, old))
            index_view.mkdir(parents=True, exist_ok=True)
            actions.append(("rmdir", index_view))
        elif ik == "missing":
            index_view.mkdir(parents=True, exist_ok=True)
            actions.append(("rmdir", index_view))
        elif ik != "dir":
            raise StoryReleaseError("拒绝覆盖普通文件/目录: %s（现有类型: %s）" % (index_view, ik))
        for name, target in (("current.json", VIEW_INDEX_POINTER_TARGET),
                             ("releases", VIEW_INDEX_RELEASES_TARGET)):
            p = index_view / name
            k = _path_kind(p)
            if k == "symlink":
                cur = os.readlink(str(p))
                if cur != target:
                    if not repair:
                        raise StoryReleaseError("%s 指向 %r，预期 %r" % (p, cur, target))
                    _atomic_symlink(target, p)
                    actions.append(("symlink", p, cur))
            elif k == "missing":
                _atomic_symlink(target, p)
                actions.append(("unlink", p))
            else:
                raise StoryReleaseError("拒绝覆盖普通文件/目录: %s（现有类型: %s）" % (p, k))
        _fsync_dir(root)
    except BaseException:
        _undo_stable_actions(actions)
        raise
    return {
        "story": str(story_path),
        "index": str(index_view),
        "story_target": VIEW_STORY_TARGET,
        "index_pointer_target": VIEW_INDEX_POINTER_TARGET,
        "index_releases_target": VIEW_INDEX_RELEASES_TARGET,
        "changed": bool(actions),
        "actions": ["%s:%s" % (a[0], a[1]) for a in actions],
        "_actions": actions,
    }


def _inspect_views(root: Path, current_build: Optional[str]) -> Dict[str, Any]:
    """只读检查稳定 story/index 视图与当前版本 view/历史链接；返回 issues。"""
    issues: List[str] = []
    story_path = root / "story"
    sk = _path_kind(story_path)
    layout = "missing"
    if sk == "symlink":
        target = os.readlink(str(story_path))
        if target == VIEW_STORY_TARGET:
            layout = "view"
        elif target == LEGACY_STORY_TARGET:
            layout = "legacy"
            issues.append("检测到旧版 story -> current/story 布局；请运行 repair（或 activate/build）升级，旧 release 历史 URL 才能保留")
        else:
            layout = "unexpected"
            issues.append("story 符号链接指向非预期目标: %r（预期 %r；可用 repair 修复）" % (target, VIEW_STORY_TARGET))
    elif sk == "missing":
        issues.append("缺少稳定 story 视图符号链接: %s（请运行 repair/activate/build）" % story_path)
    else:
        issues.append("story 不是符号链接（现有类型: %s），拒绝覆盖普通文件/目录" % sk)
    index_view = root / "index"
    ik = _path_kind(index_view)
    if ik == "missing":
        issues.append("缺少稳定索引视图目录: %s" % index_view)
    elif ik == "symlink":
        issues.append("index 是符号链接（应为目录），请运行 repair: %s" % index_view)
    elif ik != "dir":
        issues.append("index 类型异常（%s）: %s" % (ik, index_view))
    else:
        for name, target in (("current.json", VIEW_INDEX_POINTER_TARGET),
                             ("releases", VIEW_INDEX_RELEASES_TARGET)):
            p = index_view / name
            k = _path_kind(p)
            if k == "missing":
                issues.append("缺少稳定索引视图链接: %s" % p)
            elif k != "symlink":
                issues.append("index/%s 不是符号链接（类型 %s），拒绝覆盖普通文件" % (name, k))
            else:
                cur = os.readlink(str(p))
                if cur != target:
                    issues.append("index/%s 指向 %r，预期 %r" % (name, cur, target))
                elif not p.exists():
                    issues.append("稳定索引视图链接悬空: %s -> %s" % (p, cur))
    if current_build:
        problems, spec = _view_problems(root, current_build)
        issues.extend("view: " + x for x in problems)
    return {
        "ok": not issues,
        "issues": issues,
        "layout": layout,
        "story_target": VIEW_STORY_TARGET,
        "index_pointer_target": VIEW_INDEX_POINTER_TARGET,
        "index_releases_target": VIEW_INDEX_RELEASES_TARGET,
        "current_build": current_build,
    }


def _refresh_current_view(root: Path, current_build: str) -> Dict[str, Any]:
    """不切换指针，仅让当前 build 的 view 与稳定链接包含最新保留版本并升级旧布局。"""
    before = _inspect_views(root, current_build)
    if before["ok"]:
        return {"changed": False, "actions": [], "prepared_view": False}
    # 只刷新当前 view 与稳定视图链接；不触碰 current/previous（其指针类型由切换/修复命令校验）。
    _preflight_view_paths(root, current_build, repair=False)
    prepared = False
    problems, _spec = _view_problems(root, current_build)
    if problems:
        _prepare_view_dir(root, current_build)
        prepared = True
    applied = _apply_stable_views(root, repair=False)
    return {"changed": bool(prepared or applied["changed"]), "actions": applied["actions"],
            "prepared_view": prepared}


def _switch_current(root: Path, target: str, *, index_python: str) -> Dict[str, Any]:
    """校验目标并原子切换 current；保留历史视图；失败时恢复 previous/指针一致性。

    顺序：
      1) 校验目标 build；
      2) 预检 current/previous 与稳定视图（普通文件/目录一律拒绝）；
      3) 先生成目标 view 与（若存在）旧 current 的 view（均非当前生效视图，安全）；
      4) 升级/建立稳定 story/index 视图链接（story -> current/view）；
      5) 事务：更新 previous，再更新 current；current 失败时恢复 previous；
         若切换前没有有效旧 current，失败时回滚本次新建的稳定链接，避免留下悬空视图。
    """
    if not BUILD_RE.fullmatch(target):
        raise StoryReleaseError("build 名称非法: %r" % target)
    _verify_build_tree(root, target, index_python=index_python)
    cur = _peek_build_link(root, "current")
    prev = _peek_build_link(root, "previous")
    old_current = cur["build"] if cur["state"] == "ok" else None
    old_previous = prev["build"] if prev["state"] == "ok" else None
    _preflight_runtime_paths(root, target, repair=False)

    if old_current == target:
        # 同版本：不切换指针；若视图/稳定链接缺失、旧布局或需要纳入新保留版本则刷新。
        refres = _refresh_current_view(root, target)
        repaired_prev = False
        if old_previous == target:
            # previous==current 异常：激活当前版本时顺手清理（不用于 rollback 的静默成功）。
            _unlink_symlink(root / "previous")
            repaired_prev = True
        prev_out = old_previous if (old_previous is not None and old_previous != target) else None
        return {"changed": False, "build": target, "current": target, "previous": prev_out,
                "previous_state": prev, "views": refres, "repaired_previous": repaired_prev}

    # desired previous：优先旧 current；旧 current 不可用时保留旧 previous（若 != target）；
    # 保证不会把 previous 写成与 current 相同的版本。
    if old_current is not None and old_current != target:
        desired_prev: Optional[str] = old_current
    elif old_previous is not None and old_previous != target:
        desired_prev = old_previous
    else:
        desired_prev = None

    _preflight_view_paths(root, target, repair=False)
    _prepare_view_dir(root, target)
    if old_current is not None:
        _preflight_view_paths(root, old_current, repair=False)
        _prepare_view_dir(root, old_current)

    applied = _apply_stable_views(root, repair=False)
    actions = applied.pop("_actions", [])
    prev_path = root / "previous"
    old_prev_kind = _path_kind(prev_path)
    old_prev_target = os.readlink(str(prev_path)) if old_prev_kind == "symlink" else None
    try:
        if desired_prev is None:
            _unlink_symlink(prev_path)
        else:
            _atomic_symlink("versions/" + desired_prev, prev_path)
        _atomic_symlink("versions/" + target, root / "current")
    except BaseException as exc:
        restore_errs: List[str] = []
        try:
            if old_prev_kind == "symlink":
                _atomic_symlink(old_prev_target, prev_path)
            elif old_prev_kind == "missing":
                _unlink_symlink(prev_path)
            else:
                restore_errs.append("previous 原为非常规文件，无法恢复: %s" % prev_path)
        except BaseException as rexc:  # noqa: BLE001
            restore_errs.append("恢复 previous 失败: %s" % rexc)
        if old_current is None:
            # 切换前没有有效 current：本次新建的 story/index 链接不能让它们悬空。
            restore_errs.extend(_undo_stable_actions(actions))
        if restore_errs:
            raise StoryReleaseError(
                "切换失败（%s），且恢复未完全成功: %s" % (exc, "; ".join(restore_errs))
            ) from exc
        raise StoryReleaseError("切换失败，已恢复 previous/视图，current 保持原状态: %s" % exc) from exc
    return {
        "changed": True,
        "build": target,
        "current": target,
        "previous": desired_prev,
        "previous_state": prev,
        "views": {
            "changed": bool(applied.get("changed")),
            "actions": applied.get("actions", []),
            "prepared_target_view": True,
        },
        "repaired_previous": desired_prev != old_previous,
    }


# --------------------------------------------------------------------------- #
# 命令实现
# --------------------------------------------------------------------------- #

def cmd_build(args: argparse.Namespace) -> Dict[str, Any]:
    root = _resolve_root(args.root)
    version = (args.version or "").strip()
    if not version:
        raise StoryReleaseError("--version 必填（剧情来源客户端版本，写入静态包 manifest.version）")
    with_translations = bool(args.with_translations)
    with_choices = bool(getattr(args, "with_choices", False))
    with_prerequisites = bool(getattr(args, "with_prerequisites", False))
    tv = (args.translations_version or "").strip()
    if with_translations and not tv:
        raise StoryReleaseError("--with-translations 需要同时提供 --translations-version（译文数据版本，如 7.58）")
    if not with_translations and tv:
        raise StoryReleaseError("--translations-version 仅在 --with-translations 时有效")
    if not (with_translations or with_choices or with_prerequisites) and (args.reader_out or args.mix):
        raise StoryReleaseError(
            "--reader-out/--mix 仅在 --with-translations、--with-choices 或 --with-prerequisites 时有效"
        )
    if not (with_translations or with_choices) and args.mix:
        raise StoryReleaseError("--mix 仅在 --with-translations 或 --with-choices 时有效")
    index_python = _find_index_python(args.index_python)
    required_scripts = [STORY_EXPORT_SCRIPT, STORY_TRANSLATIONS_SCRIPT, STORY_INDEX_SCRIPT]
    if with_choices:
        required_scripts.append(STORY_CHOICES_SCRIPT)
    if with_prerequisites:
        required_scripts.append(STORY_PREREQUISITES_SCRIPT)
    for script in required_scripts:
        if not script.is_file():
            raise StoryReleaseError("缺少依赖脚本: %s" % script)

    started = time.perf_counter()
    root.mkdir(parents=True, exist_ok=True)
    staging_base = root / ".staging"
    staging_base.mkdir(parents=True, exist_ok=True)
    staging = staging_base / ("build-" + uuid.uuid4().hex[:12])
    staging.mkdir(parents=True, exist_ok=False)
    story_stage = staging / "story"
    index_stage = staging / "index"
    try:
        with _release_lock(root):
            _emit_progress("[1/4] 导出剧情静态包（version=%s）" % version)
            export_cmd = [sys.executable, str(STORY_EXPORT_SCRIPT), "export",
                          "--out", str(story_stage), "--version", version]
            if args.source:
                export_cmd += ["--source", args.source]
            export_summary = _run_json(export_cmd, label="剧情导出", timeout=900)
            release = export_summary.get("release")
            if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
                raise StoryReleaseError("剧情导出返回非法 release: %r" % (release,))
            if export_summary.get("version") != version:
                raise StoryReleaseError("剧情导出 version 与请求不一致")
            if export_summary.get("ok") is not True:
                raise StoryReleaseError("剧情导出未成功: %s" % export_summary.get("ok"))

            tr_info: Dict[str, Any] = {"enabled": False}
            tr_summary: Optional[Dict[str, Any]] = None
            if with_translations:
                _emit_progress("[2/4] 构建可选译文（version=%s）" % tv)
                tr_cmd = [sys.executable, str(STORY_TRANSLATIONS_SCRIPT),
                          "--story", str(story_stage),
                          "--out", str(story_stage / "translations"),
                          "--version", tv]
                if args.reader_out:
                    tr_cmd += ["--reader-out", args.reader_out]
                if args.mix:
                    tr_cmd += ["--mix", args.mix]
                tr_summary = _run_json(tr_cmd, label="译文构建", timeout=3600)
                if tr_summary.get("ok") is not True or tr_summary.get("release") != release \
                        or tr_summary.get("version") != tv:
                    raise StoryReleaseError("译文构建结果与剧情包不一致")
                catalog = json.loads((story_stage / release / "catalog.json").read_text(encoding="utf-8"))
                quest_ids = [q["id"] for ch in catalog.get("chapters") or [] for q in ch.get("quests") or []]
                checked = _validate_translations_tree(story_stage, release, tv, quest_ids)
                tr_info = {"enabled": True, "version": tv, "digest": checked["digest"],
                           "files": checked["files"], "lines": checked["lines"]}
                if tr_summary.get("quest_files") is not None and tr_summary.get("quest_files") != checked["files"]:
                    raise StoryReleaseError("译文构建 quest_files 与目录文件数不一致")
                if tr_summary.get("lines") is not None and tr_summary.get("lines") != checked["lines"]:
                    raise StoryReleaseError("译文构建 lines 与目录统计不一致")
            else:
                _emit_progress("[2/4] 跳过可选译文")

            ch_info: Dict[str, Any] = {"enabled": False}
            if with_choices:
                _emit_progress("[2/4] 构建可选选项包（story_choices.py）")
                ch_cmd = [sys.executable, str(STORY_CHOICES_SCRIPT),
                          "--story", str(story_stage),
                          "--out", str(story_stage / "choices")]
                if args.reader_out:
                    ch_cmd += ["--reader-out", args.reader_out]
                if args.mix:
                    ch_cmd += ["--mix", args.mix]
                ch_summary = _run_json(ch_cmd, label="选项构建", timeout=3600)
                if ch_summary.get("ok") is not True or ch_summary.get("release") != release:
                    raise StoryReleaseError("选项构建结果与剧情包不一致")
                expected_ch_dir = (story_stage / "choices" / release).resolve()
                if (ch_summary.get("release_dir") is not None
                        and Path(str(ch_summary["release_dir"])).resolve() != expected_ch_dir):
                    raise StoryReleaseError("选项构建输出目录与暂存路径不一致: %r" % ch_summary.get("release_dir"))
                checked_ch = _verify_choices_package(story_stage, release)
                ch_info = {"enabled": True, **checked_ch}
                for key, stat_key in (("quest_files", "files"),
                                      ("quests_with_choices", "files"),
                                      ("lines", "lines"),
                                      ("options", "options"),
                                      ("bytes", "bytes"),
                                      ("digest", "digest")):
                    if ch_summary.get(key) is not None and ch_summary.get(key) != checked_ch[stat_key]:
                        raise StoryReleaseError(
                            "选项构建 %s 与目录统计不一致（%r != %r）"
                            % (key, ch_summary.get(key), checked_ch[stat_key])
                        )
            else:
                _emit_progress("[2/4] 跳过可选选项包")

            pr_info: Dict[str, Any] = {"enabled": False}
            if with_prerequisites:
                _emit_progress("[2/4] 构建可选前置包（story_prerequisites.py）")
                pr_cmd = [sys.executable, str(STORY_PREREQUISITES_SCRIPT),
                          "--story", str(story_stage),
                          "--out", str(story_stage / "prerequisites")]
                if args.reader_out:
                    pr_cmd += ["--reader-out", args.reader_out]
                pr_summary = _run_json(pr_cmd, label="前置包构建", timeout=3600)
                if pr_summary.get("ok") is not True or pr_summary.get("release") != release:
                    raise StoryReleaseError("前置包构建结果与剧情包不一致")
                expected_pr_file = (story_stage / "prerequisites" / (release + ".json")).resolve()
                if (pr_summary.get("file") is not None
                        and Path(str(pr_summary["file"])).resolve() != expected_pr_file):
                    raise StoryReleaseError(
                        "前置包构建输出路径与暂存路径不一致: %r" % pr_summary.get("file")
                    )
                checked_pr = _verify_prerequisites_package(story_stage, release)
                pr_info = {"enabled": True, **checked_pr}
                for key in ("quests", "unknown", "bytes", "digest"):
                    if pr_summary.get(key) is not None and pr_summary.get(key) != checked_pr[key]:
                        raise StoryReleaseError(
                            "前置包构建 %s 与文件校验不一致（%r != %r）"
                            % (key, pr_summary.get(key), checked_pr[key])
                        )
            else:
                _emit_progress("[2/4] 跳过可选前置包")

            _emit_progress("[3/4] 构建检索索引（story_search.py build）")
            idx_summary = _run_json(
                [index_python, str(STORY_INDEX_SCRIPT), "build",
                 "--story", str(story_stage), "--index-dir", str(index_stage)],
                label="索引构建", timeout=900,
            )
            if idx_summary.get("ok") is not True or idx_summary.get("release") != release \
                    or idx_summary.get("version") != version:
                raise StoryReleaseError("索引构建结果与剧情包 release/version 不一致")

            # build 名：base=release；仅译文=release--tr-...；仅选项=release--ch-...；
            # 两者=release--tr-...--ch-...（旧的无后缀/仅译文名保持不变）。
            build_id = release
            if with_translations:
                build_id += "--tr-%s-%s" % (_safe_token(tv), tr_info["digest"][:8])
            if with_choices:
                build_id += "--ch-%s" % ch_info["digest"][:8]
            if with_prerequisites:
                build_id += "--pr-%s" % pr_info["digest"][:8]
            if not BUILD_RE.fullmatch(build_id) or len(build_id) > 160:
                raise StoryReleaseError("构建出的 build 名称非法或过长: %r" % build_id)

            state_meta = {
                "schema": STATE_SCHEMA,
                "build": build_id,
                "release": release,
                "version": version,
                "created_at": utc_now(),
                "story": {
                    "digest": export_summary.get("digest"),
                    "chapters": export_summary.get("chapters"),
                    "main_chapters": export_summary.get("main_chapters"),
                    "category_chapters": export_summary.get("category_chapters"),
                    "quests": export_summary.get("quests"),
                    "beats": export_summary.get("beats"),
                    "chars": export_summary.get("chars"),
                    "files": export_summary.get("files"),
                    "bytes": export_summary.get("bytes"),
                },
                "index": {
                    "sha256": idx_summary.get("sha256"),
                    "package_digest": idx_summary.get("package_digest"),
                    "n_indexed": idx_summary.get("n_indexed"),
                    "n_quests": idx_summary.get("n_quests"),
                    "n_chapters": idx_summary.get("n_chapters"),
                    "n_placeholder_excluded": idx_summary.get("n_placeholder_excluded"),
                    "n_excluded_empty": idx_summary.get("n_excluded_empty"),
                    "size_bytes": idx_summary.get("size_bytes"),
                },
                "translations": {
                    "enabled": with_translations,
                    "version": tv if with_translations else None,
                    "digest": tr_info.get("digest") if with_translations else None,
                    "files": tr_info.get("files") if with_translations else None,
                    "lines": tr_info.get("lines") if with_translations else None,
                },
                "choices": {
                    "enabled": with_choices,
                    "digest": ch_info.get("digest") if with_choices else None,
                    "files": ch_info.get("files") if with_choices else None,
                    "lines": ch_info.get("lines") if with_choices else None,
                    "options": ch_info.get("options") if with_choices else None,
                    "bytes": ch_info.get("bytes") if with_choices else None,
                },
                "prerequisites": {
                    "enabled": with_prerequisites,
                    "digest": pr_info.get("digest") if with_prerequisites else None,
                    "quests": pr_info.get("quests") if with_prerequisites else None,
                    "unknown": pr_info.get("unknown") if with_prerequisites else None,
                    "bytes": pr_info.get("bytes") if with_prerequisites else None,
                },
            }
            _atomic_write_json(staging / "release.json", state_meta)

            _emit_progress("[4/4] 校验暂存版本并发布（build=%s）" % build_id)
            # 先在 staging 目录内验证全部依赖脚本结果（内容与发布后一致）。
            staged_check = _verify_version_dir(staging, build_id, index_python=index_python,
                                               translations_version=tv if with_translations else None)
            # 再放入 versions/<build>。
            versions_dir = root / "versions"
            versions_dir.mkdir(parents=True, exist_ok=True)
            final_dir = versions_dir / build_id
            reused = False
            if final_dir.exists():
                _emit_progress("版本目录已存在，校验后复用: %s" % final_dir)
                _verify_build_tree(root, build_id, index_python=index_python,
                                   translations_version=tv if with_translations else None)
                # 复用前确认元数据与本次请求一致（release/version/译文配置/摘要）。
                old_meta = _read_build_meta(root, build_id) or {}
                if old_meta.get("release") != release or old_meta.get("version") != version:
                    raise StoryReleaseError("已存在同名 build 但 release/version 不一致: %s" % build_id)
                if (old_meta.get("translations") or {}).get("enabled") is not with_translations:
                    raise StoryReleaseError("已存在同名 build 但译文开关不一致: %s" % build_id)
                if with_translations and (old_meta.get("translations") or {}).get("digest") != tr_info["digest"]:
                    raise StoryReleaseError("已存在同名 build 但译文内容摘要不一致: %s" % build_id)
                old_ch = old_meta.get("choices") if isinstance(old_meta.get("choices"), dict) else {"enabled": False}
                if bool(old_ch.get("enabled", False)) is not with_choices:
                    raise StoryReleaseError("已存在同名 build 但选项开关不一致: %s" % build_id)
                if with_choices and old_ch.get("digest") != ch_info["digest"]:
                    raise StoryReleaseError("已存在同名 build 但选项内容摘要不一致: %s" % build_id)
                old_pr = old_meta.get("prerequisites") if isinstance(old_meta.get("prerequisites"), dict) else {"enabled": False}
                if bool(old_pr.get("enabled", False)) is not with_prerequisites:
                    raise StoryReleaseError("已存在同名 build 但前置开关不一致: %s" % build_id)
                if with_prerequisites and old_pr.get("digest") != pr_info["digest"]:
                    raise StoryReleaseError("已存在同名 build 但前置内容摘要不一致: %s" % build_id)
                reused = True
            else:
                os.replace(str(staging), str(final_dir))
                _fsync_dir(versions_dir)
                try:
                    _verify_build_tree(root, build_id, index_python=index_python,
                                       translations_version=tv if with_translations else None)
                except BaseException:
                    # 刚发布且未切换 current 的坏版本：清理掉，不影响当前版本。
                    shutil.rmtree(final_dir, ignore_errors=True)
                    raise
            # staging 已移动或未使用；清理（若仍存在，例如复用路径）。
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

            activated = False
            changed = False
            previous: Optional[str] = None
            current_build: Optional[str] = None
            view_refresh: Optional[Dict[str, Any]] = None
            if not args.no_activate:
                switch = _switch_current(root, build_id, index_python=index_python)
                activated = True
                changed = switch["changed"]
                previous = switch["previous"]
                current_build = switch["current"]
                view_refresh = switch.get("views")
            else:
                # 不切换 current；但让当前视图纳入新保留版本（历史静态 URL 立即可用）并升级旧布局。
                cur_now = _peek_build_link(root, "current")
                prev_now = _peek_build_link(root, "previous")
                if cur_now["state"] == "ok":
                    view_refresh = _refresh_current_view(root, cur_now["build"])
                    current_build = cur_now["build"]
                previous = prev_now["build"] if prev_now["state"] == "ok" else None
            final_meta = _read_build_meta(root, build_id) or state_meta
            summary = {
                "ok": True,
                "action": "build",
                "root": str(root),
                "build": build_id,
                "release": release,
                "version": version,
                "translations": final_meta.get("translations", {"enabled": False}),
                "choices": final_meta.get("choices", {"enabled": False}),
                "prerequisites": final_meta.get("prerequisites", {"enabled": False}),
                "reused": reused,
                "activated": activated,
                "changed": changed,
                "current": current_build,
                "previous": previous,
                "views": view_refresh,
                "paths": {
                    "story_view": str(root / "story"),
                    "index_view": str(root / "index"),
                    "version_dir": str(final_dir),
                },
                "story": final_meta.get("story"),
                "index": final_meta.get("index"),
                "elapsed_seconds": round(time.perf_counter() - started, 2),
                "verification": {
                    "story_digest": staged_check["story"]["digest"],
                    "index_sha256": staged_check["index"]["sha256"],
                    "translations_digest": staged_check["translations"].get("digest"),
                    "choices_digest": staged_check["choices"].get("digest"),
                    "prerequisites_digest": staged_check["prerequisites"].get("digest"),
                },
            }
            return summary
    except BaseException:
        # 清理尚未发布/未移走的 staging；已有 versions 与 current 不受影响。
        with contextlib.suppress(OSError):
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        raise


def cmd_verify(args: argparse.Namespace) -> Dict[str, Any]:
    root = _resolve_root(args.root)
    index_python = _find_index_python(args.index_python)
    with _release_lock(root):
        cur = _peek_build_link(root, "current")
        prev = _peek_build_link(root, "previous")
        current_build = cur["build"] if cur["state"] == "ok" else None
        previous_build = prev["build"] if prev["state"] == "ok" else None
        errors: List[str] = []
        current_error: Optional[str] = None
        previous_error: Optional[str] = None
        if cur["state"] != "ok":
            current_error = cur["error"] or "缺少 current 版本（尚未 build）"
            errors.append("current: " + current_error)
        if prev["state"] == "missing":
            previous_build = None
        elif prev["state"] != "ok":
            previous_build = None
            previous_error = prev["error"] or "previous 状态异常"
            errors.append("previous: " + previous_error)
        elif current_build is not None and prev["build"] == current_build:
            previous_error = (
                "previous 与 current 相同（%s）；静默回滚已禁用；请运行 repair 修复 previous，"
                "或使用 activate --to <其他 build>" % prev["build"]
            )
            errors.append("previous: " + previous_error)
        insp = _inspect_views(root, current_build)
        views_ok = bool(insp["ok"])
        view_error = "; ".join(insp["issues"]) if insp["issues"] else None
        if not views_ok:
            errors.append("views: " + (view_error or "视图异常"))
        target = (args.build or "").strip() or current_build or ""
        base: Dict[str, Any] = {
            "ok": False,
            "action": "verify",
            "root": str(root),
            "build": target or None,
            "current": current_build,
            "previous": previous_build,
            "is_current": bool(target and target == current_build),
            "views_ok": views_ok,
            "view_error": view_error,
            "view_layout": insp["layout"],
            "current_error": current_error,
            "previous_error": previous_error,
            "target_error": None,
            "errors": errors,
        }
        if not target:
            base["errors"] = errors or ["没有可校验的 current 版本"]
            return base
        try:
            info = _verify_build_tree(root, target, index_python=index_python)
        except StoryReleaseError as exc:
            base["target_error"] = str(exc)
            base["errors"] = errors + ["target: " + str(exc)]
            return base
        base.update({
            "release": info["release"],
            "version": info["version"],
            "story": info["story"],
            "index": info["index"],
            "translations": info["translations"],
            "choices": info["choices"],
            "prerequisites": info["prerequisites"],
            "ok": not base["errors"],
        })
        return base


def cmd_status(args: argparse.Namespace) -> Dict[str, Any]:
    root = _resolve_root(args.root)
    cur = _peek_build_link(root, "current")
    prev = _peek_build_link(root, "previous")
    current = cur["build"] if cur["state"] == "ok" else None
    previous = prev["build"] if prev["state"] == "ok" else None
    current_error: Optional[str] = None
    previous_error: Optional[str] = None
    if cur["state"] != "ok":
        current_error = cur["error"] or "缺少 current 版本（尚未 build）"
    if prev["state"] == "missing":
        previous = None
    elif prev["state"] != "ok":
        previous = None
        previous_error = prev["error"] or "previous 状态异常"
    elif current is not None and prev["build"] == current:
        previous_error = "previous 与 current 相同（%s）；rollback 已禁用，请运行 repair" % current
    insp = _inspect_views(root, current)
    view_error = "; ".join(insp["issues"]) if insp["issues"] else None
    ok = current is not None and current_error is None and previous_error is None and bool(insp["ok"])
    builds: List[Dict[str, Any]] = []
    versions_dir = root / "versions"
    if versions_dir.is_dir():
        for d in sorted(versions_dir.iterdir(), key=lambda p: p.name):
            if not d.is_dir() or not BUILD_RE.fullmatch(d.name):
                continue
            meta = _read_build_meta(root, d.name) or {}
            tr = meta.get("translations") or {}
            ch = meta.get("choices") if isinstance(meta.get("choices"), dict) else {}
            pr = meta.get("prerequisites") if isinstance(meta.get("prerequisites"), dict) else {}
            builds.append({
                "build": d.name,
                "release": meta.get("release"),
                "version": meta.get("version"),
                "translations": {"enabled": bool(tr.get("enabled")),
                                 "version": tr.get("version"), "lines": tr.get("lines")},
                "choices": {"enabled": bool(ch.get("enabled")),
                            "files": ch.get("files"), "lines": ch.get("lines"),
                            "options": ch.get("options")},
                "prerequisites": {"enabled": bool(pr.get("enabled")),
                                  "quests": pr.get("quests"), "unknown": pr.get("unknown"),
                                  "digest": pr.get("digest")},
                "created_at": meta.get("created_at"),
                "is_current": d.name == current,
                "is_previous": d.name == previous,
            })
    return {
        "ok": ok,
        "action": "status",
        "root": str(root),
        "current": current,
        "previous": previous,
        "current_error": current_error,
        "previous_error": previous_error,
        "views_ok": bool(insp["ok"]),
        "view_error": view_error,
        "view_layout": insp["layout"],
        "builds": builds,
        "paths": {
            "story_view": str(root / "story"),
            "index_view": str(root / "index"),
            "story_view_target": VIEW_STORY_TARGET,
            "legacy_story_target": LEGACY_STORY_TARGET,
            "index_pointer_target": VIEW_INDEX_POINTER_TARGET,
            "index_releases_target": VIEW_INDEX_RELEASES_TARGET,
            "current_link": str(root / "current"),
            "previous_link": str(root / "previous"),
        },
    }


def cmd_activate(args: argparse.Namespace) -> Dict[str, Any]:
    root = _resolve_root(args.root)
    target = (args.to or "").strip()
    if not target:
        raise StoryReleaseError("activate 需要 --to <build>")
    index_python = _find_index_python(args.index_python)
    with _release_lock(root):
        switch = _switch_current(root, target, index_python=index_python)
        return {
            "ok": True, "action": "activate", "root": str(root), "build": target,
            "current": switch["current"], "previous": switch["previous"],
            "changed": switch["changed"], "views": switch["views"],
        }


def cmd_rollback(args: argparse.Namespace) -> Dict[str, Any]:
    root = _resolve_root(args.root)
    index_python = _find_index_python(args.index_python)
    with _release_lock(root):
        cur = _peek_build_link(root, "current")
        prev = _peek_build_link(root, "previous")
        current = cur["build"] if cur["state"] == "ok" else None
        explicit = (args.to or "").strip()
        if explicit:
            target = explicit
            if current is not None and target == current:
                raise StoryReleaseError(
                    "rollback 目标即当前版本（%s），拒绝无变化操作；请使用 activate --to 或 repair" % target
                )
        else:
            if prev["state"] == "missing":
                raise StoryReleaseError("没有可回滚的上一个版本（previous 不存在）；可用 rollback --to <build> 或 repair")
            if prev["state"] != "ok":
                raise StoryReleaseError(
                    "previous 指针损坏（%s）；拒绝回滚，请用 rollback --to <build> 或 repair" % (prev["error"] or "未知")
                )
            target = prev["build"]
            if current is not None and target == current:
                raise StoryReleaseError(
                    "previous 与 current 相同（%s），拒绝静默回滚；请运行 repair 清理 previous 或 activate --to <其他 build>" % target
                )
        switch = _switch_current(root, target, index_python=index_python)
        return {
            "ok": True, "action": "rollback", "root": str(root), "build": target,
            "current": switch["current"], "previous": switch["previous"],
            "changed": switch["changed"], "views": switch["views"],
            "from": current,
        }


def cmd_repair(args: argparse.Namespace) -> Dict[str, Any]:
    """修复损坏 current / 异常 previous / 旧视图布局 / 缺失或陈旧 view；不覆盖普通文件。"""
    root = _resolve_root(args.root)
    index_python = _find_index_python(args.index_python)
    with _release_lock(root):
        cur = _peek_build_link(root, "current")
        prev = _peek_build_link(root, "previous")
        old_current = cur["build"] if cur["state"] == "ok" else None
        old_previous = prev["build"] if prev["state"] == "ok" else None
        target_arg = (args.to or "").strip()
        target: Optional[str] = None
        if target_arg:
            if not BUILD_RE.fullmatch(target_arg):
                raise StoryReleaseError("build 名称非法: %r" % target_arg)
            _verify_build_tree(root, target_arg, index_python=index_python)
            target = target_arg
        else:
            candidates: List[str] = []
            if old_current:
                candidates.append(old_current)
            if old_previous and old_previous not in candidates:
                candidates.append(old_previous)
            entries = _retained_build_entries(root)
            for e in sorted(entries.values(), key=lambda x: (x["created_at"], x["build"]), reverse=True):
                if e["build"] not in candidates:
                    candidates.append(e["build"])
            if not candidates:
                raise StoryReleaseError("没有可修复的保留版本（versions/ 为空或均无有效元数据）")
            for cand in candidates:
                try:
                    _verify_build_tree(root, cand, index_python=index_python)
                except StoryReleaseError:
                    continue
                target = cand
                break
            if target is None:
                raise StoryReleaseError("没有校验通过的保留版本，无法修复 current；请先重新 build")
        # 目标 previous：优先保留旧 current（若可用且不同于 target），其次旧 previous；
        # 绝不把 previous 写成 current（修复 previous==current 静默回滚问题）。
        if old_current is not None and old_current != target:
            desired_prev: Optional[str] = old_current
        elif old_previous is not None and old_previous != target:
            desired_prev = old_previous
        else:
            desired_prev = None
        _preflight_runtime_paths(root, target, repair=True)
        if old_current is not None and old_current != target:
            _preflight_view_paths(root, old_current, repair=True)
        repaired: List[str] = []
        if cur["state"] != "ok" or old_current != target:
            repaired.append("current")
        if prev["state"] != "ok":
            if not (prev["state"] == "missing" and desired_prev is None):
                repaired.append("previous")
        elif old_previous != desired_prev:
            repaired.append("previous")
        problems_t, _spec_t = _view_problems(root, target)
        prepared_target = False
        if old_current != target or problems_t:
            _prepare_view_dir(root, target)
            prepared_target = True
            repaired.append("view")
        if old_current is not None and old_current != target:
            # 让旧 current 的 view 在切换前也包含全部保留 release，保证 story -> current/view 一直有效。
            _prepare_view_dir(root, old_current)
            repaired.append("old-view")
        applied = _apply_stable_views(root, repair=True)
        if applied["changed"]:
            repaired.append("stable-views")
        prev_before_kind = _path_kind(root / "previous")
        prev_before_target = os.readlink(str(root / "previous")) if prev_before_kind == "symlink" else None
        try:
            if desired_prev is None:
                _unlink_symlink(root / "previous")
            else:
                _atomic_symlink("versions/" + desired_prev, root / "previous")
            _atomic_symlink("versions/" + target, root / "current")
        except BaseException as exc:
            errs: List[str] = []
            try:
                if prev_before_kind == "symlink":
                    _atomic_symlink(prev_before_target, root / "previous")
                elif prev_before_kind == "missing":
                    _unlink_symlink(root / "previous")
            except BaseException as rexc:  # noqa: BLE001
                errs.append("恢复 previous 失败: %s" % rexc)
            if old_current is None:
                errs.extend(_undo_stable_actions(applied.get("_actions", [])))
            if errs:
                raise StoryReleaseError("修复切换失败（%s），且恢复未完全成功: %s" % (exc, "; ".join(errs))) from exc
            raise StoryReleaseError("修复切换失败，已恢复 previous，current 保持原状态: %s" % exc) from exc
        return {
            "ok": True,
            "action": "repair",
            "root": str(root),
            "current": target,
            "previous": desired_prev,
            "changed": bool(repaired),
            "repaired": repaired,
            "from_current": old_current,
            "from_previous": old_previous,
            "views": {
                "changed": bool(applied.get("changed")),
                "actions": applied.get("actions", []),
                "prepared_target_view": prepared_target,
            },
        }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="story_release.py",
        description="FFXIV 2.0 统一版本发布编排（剧情静态包 + 检索索引 + 可选译文/选项/前置包；离线）",
    )
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("build", help="在隔离暂存构建校验并原子发布/切换新版本")
    b.add_argument("--root", default=None, help="发布根目录（或环境变量 %s）" % ROOT_ENV)
    b.add_argument("--version", required=True, help="必填：剧情来源客户端版本（写入 manifest.version 并参与 release）")
    b.add_argument("--source", default=None,
                   help="可选：剧情 rd 源目录（透传 story_export.py --source；缺省由该脚本推导）")
    b.add_argument("--with-translations", action="store_true",
                   help="同时构建/发布可选 en/ja 译文包（需 --translations-version）")
    b.add_argument("--with-choices", action="store_true",
                   help="同时构建/发布可选选项叠加包（复用 scripts/story_choices.py；不修改 beat 编号）")
    b.add_argument("--with-prerequisites", action="store_true",
                   help="同时构建/发布可选任务前置包（复用 scripts/story_prerequisites.py；<release>.json）")
    b.add_argument("--translations-version", "--translation-version", dest="translations_version",
                   default=None, help="译文数据版本（如 7.58；仅 --with-translations 时有效）")
    b.add_argument("--reader-out", default=None,
                   help="可选：上游 ffxiv-story-reader/atlas/out（透传 story_translations.py / story_choices.py / story_prerequisites.py）")
    b.add_argument("--mix", default=None,
                   help="可选：ffxiv-datamining-mixed 根目录（透传 story_translations.py / story_choices.py）")
    b.add_argument("--index-python", default=None,
                   help="可选：运行 apis/story_search.py 的 Python（需 Flask；默认自动探测，可用 %s）" % INDEX_PYTHON_ENV)
    b.add_argument("--no-activate", action="store_true", help="只构建并发布版本目录，不切换 current")
    b.set_defaults(func=cmd_build)

    v = sub.add_parser("verify", help="校验 current（或 --build 指定版本）及稳定视图/历史链接")
    v.add_argument("--root", default=None, help="发布根目录（或环境变量 %s）" % ROOT_ENV)
    v.add_argument("--build", default=None, help="可选：指定 build（默认 current）")
    v.add_argument("--index-python", default=None, help="可选：运行检索校验脚本的 Python")
    v.set_defaults(func=cmd_verify)

    s = sub.add_parser("status", help="查看 current/previous/版本列表/视图状态（不做重型校验）")
    s.add_argument("--root", default=None, help="发布根目录（或环境变量 %s）" % ROOT_ENV)
    s.set_defaults(func=cmd_status)

    a = sub.add_parser("activate", help="校验指定版本后原子切换 current；可恢复损坏的 current 指针")
    a.add_argument("--root", default=None, help="发布根目录（或环境变量 %s）" % ROOT_ENV)
    a.add_argument("--to", required=True, help="目标 build 名称（见 status/build 输出）")
    a.add_argument("--index-python", default=None, help="可选：运行检索校验脚本的 Python")
    a.set_defaults(func=cmd_activate)

    r = sub.add_parser("rollback", help="校验后原子切回 previous（或 --to 指定版本）；检测 previous==current")
    r.add_argument("--root", default=None, help="发布根目录（或环境变量 %s）" % ROOT_ENV)
    r.add_argument("--to", default=None, help="可选：切到指定 build（默认 previous）")
    r.add_argument("--index-python", default=None, help="可选：运行检索校验脚本的 Python")
    r.set_defaults(func=cmd_rollback)

    rp = sub.add_parser("repair", help="修复损坏 current/异常 previous/旧视图布局/缺失 view；不覆盖普通文件")
    rp.add_argument("--root", default=None, help="发布根目录（或环境变量 %s）" % ROOT_ENV)
    rp.add_argument("--to", default=None, help="可选：指定修复后的目标 build（默认 current/previous/最近有效版本）")
    rp.add_argument("--index-python", default=None, help="可选：运行检索校验脚本的 Python")
    rp.set_defaults(func=cmd_repair)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except StoryReleaseError as exc:
        print("错误: %s" % exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print("错误: 文件系统操作失败: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if isinstance(result, dict) and result.get("ok") is False:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
