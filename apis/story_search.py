#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""剧情检索索引构建 + 独立 Flask WSGI 检索服务。

契约（与 Explore.vue / task-12 对齐）::

    GET /api/story/search?q=关键词&speaker=角色名&chapter=数字章节ID&page=1
        q、speaker 至少一个非空；page 从 1 开始，每页固定 20 条。
        200 {"release": str, "version": str, "total": int, "page": int,
             "items": [{"questId": int, "questName": str, "chapterId": int,
                        "chapterTitle": str, "beat": int, "kind": int,
                        "speaker": str, "text": str}]}
        400 {"message": str, "code": str}
        503 {"message": str, "code": "index_unavailable"}

    GET /api/story/characters?name=可选名字子串&page=1&chapter=可选章节ID
        name/chapter 均可选（空或纯空白 name 视为未提供；chapter 单独可用）；
        page 从 1 开始，每页固定 20 条。
        200 {"release": str, "version": str, "total": int, "page": int,
             "items": [{"name": str, "lines": int, "quests": int}]}
        400/503 错误结构同上。

    GET /api/story/appearances?speaker=完整名&page=1&chapter=可选章节ID
        speaker 必填（折叠后完整名精确匹配；缺省/空白 400 missing_speaker）；chapter 可选；
        page 从 1 开始，每页固定 20 条。每任务一行，按目录首次出场 bid 升序：
        200 {"release": str, "version": str, "total": int, "page": int,
             "items": [{"questId": int, "questName": str, "chapterId": int,
                        "chapterTitle": str, "lines": int, "beat": int}]}
        lines=该任务内该说话人的 kind3/8 合格行数（不去重）；beat=该任务按剧情顺序
        第一句的零基 beat 下标；total=范围内出现该说话人的去重任务数。

    限定“只看已完成”模式（普通 GET 模式不变）：
        POST 同 URL（保留原 query 参数），Content-Type: application/json，
        body {"release": str, "questIds": [int, ...]}。
        空 questIds 返回空结果；release 过期/不匹配 409 stale_release；非法/未知 ID
        400 bad_quest_ids；绝不回退全库。完成集合在计数/聚合/分页前过滤。

设计（沿用 task-9 实测方案）：
  * 输入是 task-5 导出的版本化静态包（manifest.json + <release>/catalog.json +
    <release>/quests/<id>.json）；只读 JSON，不执行任何 JS/外部命令。
  * SQLite：beats 表 + 全字符 token 的 FTS5 contentless 索引（每个 Unicode 码点编码为
    ``uXXXXX``，unicode61 分词，短语查询）。任意长度（1 字、2 字、长句、标点）统一走
    FTS5，不做 LIKE 全表扫描。
  * 文本与 speaker 先折叠：Unicode 空白折叠为单个空格、去首尾空白、小写。
    查询是折叠后文本的字面子串；不做标点归一化 / 别名 / 模糊匹配。
  * 排除“已确认占位”（精确模式，见 is_confirmed_placeholder）；保留不同位置的重复行，
    不做去重；排序固定为剧情顺序 bid（章节顺序 → 任务顺序 → beat 顺序）。
  * 角色档案仅统计 kind 3/8（对白/过场台词）且有明确说话人的已索引行，排除系统/占位
    说话人标签（见 is_excluded_character_name）；按折叠说话人名聚合，输出
    lines（行数，不去重）、quests（去重任务数）；排序固定为 lines 降序、name 升序。
  * 角色出场（/api/story/appearances）同样只统计 kind3/8 且过滤系统/占位说话人；
    给定完整名后按任务聚合：每任务一行，lines=该任务合格行数、beat=该任务最早合格行
    的零基 beat 下标，按首次出场 bid 升序；chapter/完成集合在聚合与分页前过滤。
  * 索引与静态包 release 绑定；构建在 staging DB 中进行，校验后原子替换
    releases/<release>.sqlite，再原子切换 current.json；相同 release+内容重复构建幂等。

CLI::

    python apis/story_search.py build  --story /tmp/ffxiv-v2-story --index-dir /tmp/ffxiv-v2-index
    python apis/story_search.py verify --story /tmp/ffxiv-v2-story --index-dir /tmp/ffxiv-v2-index
    python apis/story_search.py serve  --index-dir /tmp/ffxiv-v2-index --host 127.0.0.1 --port 8787

WSGI 入口：``story_search:app``（环境变量 ``FFXIV_STORY_INDEX_DIR`` 可覆盖索引目录）。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

try:  # Linux/macOS; Windows 下降级为无锁（本服务部署在 Linux）
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException

# --------------------------------------------------------------------------- #
# 常量 / 契约
# --------------------------------------------------------------------------- #

INDEX_SCHEMA = "story-search-index/1"
POINTER_SCHEMA = 1
BUILDER_NAME = "ffxiv-story-search"
BUILDER_VERSION = "1"

PAGE_SIZE = 20
MAX_Q_CHARS = 200
MAX_SPEAKER_CHARS = 100
CHARACTER_NAME_MAX_CHARS = 100
MAX_PAGE = 1_000_000_000
MAX_PROGRESS_BODY_BYTES = 1024 * 1024  # 至少可容纳 5,215 个任务 ID（实际约 31 KB）
PROGRESS_TEMP_TABLE = "progress_qids"
MAX_SAFE_INTEGER = 9007199254740991  # JS Number.MAX_SAFE_INTEGER：questIds 按安全整数约束
CHARACTER_PROGRESS_CACHE_MAX = 8      # 限定模式角色聚合结果的有界内存缓存（按 IndexState 快照隔离）
# 索引指针在加载期间可能被原子切换：前后重读失败时最多重试的次数（有限重试，避免死循环）。
POINTER_RELOAD_ATTEMPTS = 3

RELEASE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_QUERY_INT_RE = re.compile(r"^[0-9]+$")

DEFAULT_STORY_DIR = "/tmp/ffxiv-v2-story"
DEFAULT_INDEX_DIR = "/tmp/ffxiv-v2-index"
INDEX_DIR_ENV = "FFXIV_STORY_INDEX_DIR"

# 占位文本的精确匹配：只排除“整条文本就是占位”的行，避免误伤正文
# 例如“调查书架的空栏”“从未使用过祭器”等真实台词。
PLACEHOLDER_EXACT = frozenset({"空栏"})
_PLACEHOLDER_TOKEN = r"(?:未使用|削除予定|削除|预计删除|预定删除|删除|予定删除)"
PLACEHOLDER_RE = re.compile(
    r"^[（(]?★?" + _PLACEHOLDER_TOKEN
    + r"(?:[／/]" + _PLACEHOLDER_TOKEN + r"★?)?★?[）)]?$"
)
PLACEHOLDER_POLICY = "confirmed-placeholders-v1"

# 角色档案（/api/story/characters）只统计 kind 3/8；说话人为系统/占位/旁白标签时不计入。
# 规则保持保守、可解释：只排除明确的非角色标签，不按全大写/英文/问号等误伤真实角色名。
CHARACTER_KINDS = (3, 8)
CHARACTER_EXCLUDED_EXACT = frozenset({
    "announce",             # 系统播报
    "mysteryvoice",         # 未知声音占位
    "旁白",                 # 旁白/叙述（非角色）
    "narrator",
    "narratorvoice",
    "narration",
})
CHARACTER_EXCLUDED_ID_RE = re.compile(r"^[a-z][a-z0-9]*_[0-9]{3}_[0-9]{3}$")


class StorySearchError(Exception):
    """基类：可预期的构建/校验错误。"""


class PackageError(StorySearchError):
    """静态包不符合契约或缺失/损坏。"""


class ApiProblem(Exception):
    """API 参数/请求错误，由 Flask errorhandler 转成 JSON。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class IndexUnavailable(Exception):
    """当前索引缺失/损坏/绑定不一致。"""


# --------------------------------------------------------------------------- #
# 纯函数：折叠 / 编码 / 占位判断 / 摘要
# --------------------------------------------------------------------------- #

def fold_text(value: str) -> str:
    """空白折叠 + 去首尾空白 + Unicode 小写；用于文本与 speaker 的匹配。"""
    return re.sub(r"\s+", " ", value or "").strip().lower()


def encode_codepoints(folded: str) -> str:
    """把折叠后的字符串编码为 FTS5 unicode61 可索引的 ASCII token 串。"""
    return " ".join("u%05x" % ord(ch) for ch in folded)


def fts_phrase(folded: str) -> str:
    """安全地构造 FTS5 短语查询（只含 uXXXXX token 与空格，无需转义用户输入）。"""
    return '"' + encode_codepoints(folded) + '"'


def is_confirmed_placeholder(text: str) -> bool:
    """只把“整条文本就是占位模板”的行判为占位；真实正文中的“空栏/未使用”不排除。"""
    stripped = (text or "").strip()
    if not stripped:
        return False
    if stripped in PLACEHOLDER_EXACT:
        return True
    return bool(PLACEHOLDER_RE.fullmatch(stripped))


def is_excluded_character_name(name: str) -> bool:
    """角色档案的说话人过滤：空/纯符号、系统/播报/占位声音/旁白/内部占位 ID。

    保留真实角色名（包括原始英文标签如 LAHABREAEORZEA / HYDAELYN、带问号或符号的真实
    角色描述、SAILORPANICVOICEA 这类角色标签）；只排除明确的系统/占位/非角色说话人。
    """
    folded = fold_text(name)
    if not folded or not any(ch.isalnum() for ch in folded):
        return True
    if "系统" in folded or folded.startswith("system"):
        return True
    if "none_voice" in folded:
        return True
    if folded in CHARACTER_EXCLUDED_EXACT:
        return True
    if folded.endswith("narration"):
        return True
    if CHARACTER_EXCLUDED_ID_RE.fullmatch(folded):
        return True
    if is_confirmed_placeholder(name):
        return True
    return False


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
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


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    """同目录临时文件 + fsync + os.replace，避免读者看到半截 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        _fsync_dir(path.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _read_json_file(path: Path, what: str, max_bytes: int) -> Any:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PackageError(f"无法读取{what} {path}: {exc}") from exc
    if len(data) > max_bytes:
        raise PackageError(f"{what}过大（{len(data)} 字节 > {max_bytes}）")
    try:
        return json.loads(data.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise PackageError(f"{what}不是有效 UTF-8: {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PackageError(f"{what}不是有效 JSON: {path}: {exc}") from exc


# --------------------------------------------------------------------------- #
# 静态包读取 / 校验
# --------------------------------------------------------------------------- #

MAX_MANIFEST_BYTES = 1024 * 1024
MAX_CATALOG_BYTES = 64 * 1024 * 1024
MAX_QUEST_BYTES = 64 * 1024 * 1024


def _validate_manifest(manifest: Any) -> Tuple[str, str]:
    if not isinstance(manifest, dict):
        raise PackageError("manifest.json 必须是 JSON 对象")
    schema = manifest.get("schema")
    if isinstance(schema, bool) or schema != 1:
        raise PackageError(f"manifest.schema 必须为 1，实际为 {schema!r}")
    release = manifest.get("release")
    if not isinstance(release, str) or not release or len(release) > 128 or not RELEASE_RE.fullmatch(release):
        raise PackageError("manifest.release 必须匹配 ^[A-Za-z0-9_-]+$ 且非空")
    version = manifest.get("version")
    if not isinstance(version, str) or not version.strip() or len(version) > 128:
        raise PackageError("manifest.version 必须是非空字符串（≤128 字符）")
    return release, version.strip()


def _validate_catalog(catalog: Any) -> List[Dict[str, Any]]:
    if not isinstance(catalog, dict):
        raise PackageError("catalog.json 必须是 JSON 对象")
    chapters = catalog.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        raise PackageError("catalog.chapters 必须是非空数组")
    out: List[Dict[str, Any]] = []
    chapter_ids = set()
    quest_ids = set()
    sheets = set()
    for ci, ch in enumerate(chapters):
        if not isinstance(ch, dict):
            raise PackageError(f"catalog.chapters[{ci}] 必须是对象")
        cid = ch.get("id")
        if isinstance(cid, bool) or not isinstance(cid, int) or cid <= 0:
            raise PackageError(f"catalog.chapters[{ci}].id 必须是正整数")
        if cid in chapter_ids:
            raise PackageError(f"catalog 章节 id 重复: {cid}")
        chapter_ids.add(cid)
        title = ch.get("title")
        if not isinstance(title, str):
            raise PackageError(f"章节 {cid} 的 title 必须是字符串")
        quests = ch.get("quests")
        if not isinstance(quests, list):
            raise PackageError(f"章节 {cid} 的 quests 必须是数组")
        qlist = []
        for qi, q in enumerate(quests):
            if not isinstance(q, dict):
                raise PackageError(f"章节 {cid} quests[{qi}] 必须是对象")
            qid = q.get("id")
            if isinstance(qid, bool) or not isinstance(qid, int) or qid <= 0:
                raise PackageError(f"章节 {cid} quests[{qi}].id 必须是正整数")
            if qid in quest_ids:
                raise PackageError(f"catalog 任务 id 重复: {qid}")
            quest_ids.add(qid)
            name = q.get("name")
            if not isinstance(name, str):
                raise PackageError(f"任务 {qid} 的 name 必须是字符串")
            sheet = q.get("sheet")
            if not isinstance(sheet, str) or not sheet or sheet.startswith("/") or "\\" in sheet:
                raise PackageError(f"任务 {qid} 的 sheet 非法: {sheet!r}")
            if any(part in ("", ".", "..") for part in sheet.split("/")):
                raise PackageError(f"任务 {qid} 的 sheet 含非法路径段: {sheet!r}")
            if sheet in sheets:
                raise PackageError(f"catalog 任务 sheet 重复: {sheet!r}")
            sheets.add(sheet)
            qlist.append({"id": qid, "name": name, "sheet": sheet})
        out.append({
            "id": cid,
            "title": title,
            "kind": 0 if cid < 10000 else 1,
            "quests": qlist,
        })
    return out


def _validate_quest_obj(quest: Any, expected_id: int, expected_name: str,
                        label: str) -> Dict[str, Any]:
    if not isinstance(quest, dict):
        raise PackageError(f"任务文件 {label} 必须是 JSON 对象")
    qid = quest.get("id")
    if isinstance(qid, bool) or qid != expected_id:
        raise PackageError(f"任务文件 {label} 的 id={qid!r} 与目录/索引不一致（期望 {expected_id}）")
    name = quest.get("name")
    if not isinstance(name, str):
        raise PackageError(f"任务 {expected_id} 的 name 必须是字符串")
    if name != expected_name:
        raise PackageError(f"任务 {expected_id} 的 name 与 catalog 不一致")
    beats = quest.get("beats")
    if not isinstance(beats, list):
        raise PackageError(f"任务 {expected_id} 的 beats 必须是数组")
    for bi, b in enumerate(beats):
        if not isinstance(b, dict):
            raise PackageError(f"任务 {expected_id} 的 beats[{bi}] 必须是对象")
        kind = b.get("kind")
        if isinstance(kind, bool) or not isinstance(kind, int) or kind < 0:
            raise PackageError(f"任务 {expected_id} beats[{bi}].kind 必须是非负整数")
        speaker = b.get("speaker")
        text = b.get("text")
        if not isinstance(speaker, str) or not isinstance(text, str):
            raise PackageError(f"任务 {expected_id} beats[{bi}] 的 speaker/text 必须是字符串")
    return quest


def compute_package_digest(story_dir: Path, release: str, version: str) -> str:
    """按固定规则对静态包内容做摘要（释放目录的 catalog + 任务文件），用于绑定/校验。"""
    story_dir = Path(story_dir)
    release_dir = story_dir / release
    catalog_path = release_dir / "catalog.json"
    try:
        catalog_bytes = catalog_path.read_bytes()
    except OSError as exc:
        raise PackageError(f"无法读取静态包 catalog.json: {catalog_path}: {exc}") from exc
    try:
        catalog = json.loads(catalog_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageError(f"静态包 catalog.json 不是有效 UTF-8 JSON: {catalog_path}: {exc}") from exc
    # 复用与 build_index 相同的 catalog 校验，坏输入转成可读的 PackageError（CLI 输出“校验失败”而非 traceback）。
    try:
        chapters = _validate_catalog(catalog)
    except PackageError as exc:
        raise PackageError(f"静态包 catalog.json 非法: {exc}") from exc
    qids: List[int] = [q["id"] for ch in chapters for q in ch["quests"]]
    h = hashlib.sha256()
    h.update(b"ffxiv-story-search-package-v1\n")
    h.update(release.encode("utf-8") + b"\n")
    h.update(version.encode("utf-8") + b"\n")
    h.update(b"catalog=" + str(len(catalog_bytes)).encode("ascii") + b"\n")
    h.update(catalog_bytes)
    # 与 build_index 的读取顺序一致：按 catalog 顺序（而非 id 排序）更新摘要。
    for qid in qids:
        qpath = release_dir / "quests" / f"{qid}.json"
        try:
            data = qpath.read_bytes()
        except OSError as exc:
            raise PackageError(f"无法读取静态包任务文件 {qpath}: {exc}") from exc
        h.update(b"quest=" + str(qid).encode("ascii") + b":" + str(len(data)).encode("ascii") + b"\n")
        h.update(data)
    return h.hexdigest()


# --------------------------------------------------------------------------- #
# 索引构建
# --------------------------------------------------------------------------- #

_CREATE_TABLES_SQL = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE chapters(
    cid INTEGER PRIMARY KEY,
    cord INTEGER NOT NULL UNIQUE,
    kind INTEGER NOT NULL,
    title TEXT NOT NULL,
    quest_count INTEGER NOT NULL,
    beat_count INTEGER NOT NULL
);
CREATE TABLE quests(
    qid INTEGER PRIMARY KEY,
    cid INTEGER NOT NULL,
    cord INTEGER NOT NULL,
    qord INTEGER NOT NULL,
    name TEXT NOT NULL,
    sheet TEXT NOT NULL
);
CREATE TABLE beats(
    bid INTEGER PRIMARY KEY,
    qid INTEGER NOT NULL,
    cid INTEGER NOT NULL,
    cord INTEGER NOT NULL,
    bi INTEGER NOT NULL,
    kind INTEGER NOT NULL,
    speaker TEXT NOT NULL,
    speaker_fold TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX ix_beats_speaker ON beats(speaker_fold, bid);
CREATE INDEX ix_beats_cord ON beats(cord, bid);
CREATE VIRTUAL TABLE short_fts USING fts5(codes, content='', tokenize='unicode61');
"""


def _sqlite_connect_ro(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)


def _read_index_meta(conn: sqlite3.Connection) -> Dict[str, str]:
    try:
        rows = conn.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"索引 meta 表不可读: {exc}") from exc
    return {str(k): str(v) for k, v in rows}


def _validate_index_file(db_path: Path, expect_release: Optional[str] = None,
                         expect_package_digest: Optional[str] = None) -> Dict[str, Any]:
    """校验索引文件结构、meta 与关键计数；不通过抛 IndexUnavailable。"""
    if not db_path.is_file():
        raise IndexUnavailable(f"索引文件不存在: {db_path}")
    try:
        conn = _sqlite_connect_ro(db_path)
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"无法打开索引: {exc}") from exc
    try:
        meta = _read_index_meta(conn)
        if meta.get("index_schema") != INDEX_SCHEMA:
            raise IndexUnavailable(f"索引 schema 不匹配: {meta.get('index_schema')!r}")
        release = meta.get("release", "")
        if not release or not RELEASE_RE.fullmatch(release):
            raise IndexUnavailable("索引缺少合法 release")
        if expect_release is not None and release != expect_release:
            raise IndexUnavailable(f"索引 release={release} 与期望 {expect_release} 不一致")
        if expect_package_digest is not None and meta.get("package_digest") != expect_package_digest:
            raise IndexUnavailable("索引 package_digest 与静态包不一致")
        try:
            n_beats = conn.execute("SELECT count(*) FROM beats").fetchone()[0]
            n_fts = conn.execute("SELECT count(*) FROM short_fts").fetchone()[0]  # type: ignore[arg-type]
            n_quests = conn.execute("SELECT count(*) FROM quests").fetchone()[0]
            n_chapters = conn.execute("SELECT count(*) FROM chapters").fetchone()[0]
            n_indexed_meta = int(meta.get("n_indexed", "-1"))
            n_quests_meta = int(meta.get("n_quests", "-1"))
            n_chapters_meta = int(meta.get("n_chapters", "-1"))
            if not (n_beats == n_fts == n_indexed_meta):
                raise IndexUnavailable(f"索引行数不一致: beats={n_beats} fts={n_fts} meta={n_indexed_meta}")
            if n_quests != n_quests_meta or n_chapters != n_chapters_meta:
                raise IndexUnavailable("索引章节/任务计数与 meta 不一致")
            qc = conn.execute("PRAGMA quick_check").fetchone()
            if not qc or str(qc[0]).lower() != "ok":
                raise IndexUnavailable(f"索引完整性校验失败: {qc!r}")
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise IndexUnavailable(f"索引结构或元数据损坏: {exc}") from exc
        return {
            "release": release,
            "version": meta.get("version", ""),
            "package_digest": meta.get("package_digest", ""),
            "builder": meta.get("builder", ""),
            "builder_version": meta.get("builder_version", ""),
            "placeholder_policy": meta.get("placeholder_policy", ""),
            "n_indexed": n_beats,
            "n_quests": n_quests,
            "n_chapters": n_chapters,
        }
    finally:
        conn.close()


@contextlib.contextmanager
def _build_lock(index_dir: Path) -> Iterator[None]:
    """串行化同一索引目录的构建/切换（有 fcntl 时跨进程文件锁）。"""
    index_dir.mkdir(parents=True, exist_ok=True)
    lock_path = index_dir / ".build.lock"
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


def _cleanup(path: Optional[Path]) -> None:
    if path is not None:
        with contextlib.suppress(OSError):
            path.unlink()


def build_index(story_dir: str | Path, index_dir: str | Path, *,
                log: Optional[Any] = None) -> Dict[str, Any]:
    """离线构建/刷新索引（原子、幂等、加锁）。返回摘要 dict。"""
    story_dir = Path(story_dir).expanduser().resolve()
    index_dir = Path(index_dir).expanduser().resolve()
    started = time.perf_counter()
    manifest_path = story_dir / "manifest.json"
    if not manifest_path.is_file():
        raise PackageError(f"找不到静态包 manifest.json: {manifest_path}")
    manifest = _read_json_file(manifest_path, "manifest.json", MAX_MANIFEST_BYTES)
    release, version = _validate_manifest(manifest)
    release_dir = story_dir / release
    catalog_path = release_dir / "catalog.json"
    if not catalog_path.is_file():
        raise PackageError(f"找不到 catalog.json: {catalog_path}")
    catalog_bytes = catalog_path.read_bytes()
    if len(catalog_bytes) > MAX_CATALOG_BYTES:
        raise PackageError("catalog.json 过大")
    try:
        catalog = json.loads(catalog_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageError(f"catalog.json 不是有效 UTF-8 JSON: {exc}") from exc
    chapters = _validate_catalog(catalog)
    quests_dir = release_dir / "quests"
    if not quests_dir.is_dir():
        raise PackageError(f"找不到任务目录: {quests_dir}")
    expected_files = {f"{q['id']}.json" for ch in chapters for q in ch["quests"]}
    actual_files = {p.name for p in quests_dir.iterdir() if p.is_file()}
    missing = sorted(expected_files - actual_files)
    extra = sorted(actual_files - expected_files)
    if missing:
        raise PackageError(f"缺少任务文件: {missing[:8]}{' …' if len(missing) > 8 else ''}")
    if extra:
        raise PackageError(f"任务目录存在未在 catalog 登记的文件: {extra[:8]}{' …' if len(extra) > 8 else ''}")

    with _build_lock(index_dir):
        releases_dir = index_dir / "releases"
        releases_dir.mkdir(parents=True, exist_ok=True)
        # 清理上次异常中断遗留的 staging 文件（已在锁内，不会误删其他构建进程的临时文件）。
        for stale in releases_dir.glob(".staging-*.sqlite"):
            with contextlib.suppress(OSError):
                stale.unlink()
        final_db = releases_dir / f"{release}.sqlite"
        pointer_path = index_dir / "current.json"
        staging_db = releases_dir / f".staging-{os.getpid()}-{uuid.uuid4().hex[:12]}.sqlite"

        # 先读/校验全部任务文件并计算内容摘要（仍不触碰 current.json）。
        h = hashlib.sha256()
        h.update(b"ffxiv-story-search-package-v1\n")
        h.update(release.encode("utf-8") + b"\n")
        h.update(version.encode("utf-8") + b"\n")
        h.update(b"catalog=" + str(len(catalog_bytes)).encode("ascii") + b"\n")
        h.update(catalog_bytes)
        quest_records: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        for ch in chapters:
            for qmeta in ch["quests"]:
                qpath = quests_dir / f"{qmeta['id']}.json"
                try:
                    raw = qpath.read_bytes()
                except OSError as exc:
                    raise PackageError(f"无法读取任务文件 {qpath.name}: {exc}") from exc
                if len(raw) > MAX_QUEST_BYTES:
                    raise PackageError(f"任务文件过大: {qpath.name}")
                try:
                    quest = json.loads(raw.decode("utf-8-sig"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise PackageError(f"任务文件不是有效 UTF-8 JSON: {qpath.name}: {exc}") from exc
                quest = _validate_quest_obj(quest, qmeta["id"], qmeta["name"], qpath.name)
                h.update(b"quest=" + str(qmeta["id"]).encode("ascii") + b":"
                         + str(len(raw)).encode("ascii") + b"\n")
                h.update(raw)
                quest_records.append((qmeta, quest))
        package_digest = h.hexdigest()

        # 若同 release 已有且校验通过、摘要一致，直接复用，不重建。
        existing_ok = False
        if final_db.is_file():
            try:
                info = _validate_index_file(final_db, expect_release=release,
                                            expect_package_digest=package_digest)
                # 复用必须同时匹配构建器/分词与占位策略等语义：修改 BUILDER_VERSION 或
                # PLACEHOLDER_POLICY（或 INDEX_SCHEMA）后，即使 release/package_digest 未变也会自动重建，
                # 避免静默复用按旧规则生成的索引。
                existing_ok = (
                    info["version"] == version
                    and info.get("builder") == BUILDER_NAME
                    and info.get("builder_version") == BUILDER_VERSION
                    and info.get("placeholder_policy") == PLACEHOLDER_POLICY
                )
            except IndexUnavailable:
                existing_ok = False
            if existing_ok and pointer_path.is_file():
                # 若 current.json 已指向同一 release，但 sha256 与文件不一致，视为被篡改：
                # 不信任/不重签旧文件，回到静态包重新构建。
                try:
                    old_pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
                    if (isinstance(old_pointer, dict)
                            and old_pointer.get("release") == release
                            and old_pointer.get("sha256") != sha256_file(final_db)):
                        existing_ok = False
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    existing_ok = False

        reused = existing_ok
        if not existing_ok:
            t_build = time.perf_counter()
            conn = sqlite3.connect(str(staging_db))
            try:
                conn.execute("PRAGMA journal_mode=OFF")
                conn.execute("PRAGMA synchronous=OFF")
                conn.execute("PRAGMA temp_store=MEMORY")
                conn.execute("PRAGMA cache_size=-65536")
                conn.executescript(_CREATE_TABLES_SQL)
                cur = conn.cursor()
                n_beat_total = 0
                n_indexed = 0
                n_excluded_empty = 0
                n_placeholder = 0
                n_chars_text = 0
                n_groups = 0
                qord = 0
                qi = 0
                for cord, ch in enumerate(chapters):
                    cid = ch["id"]
                    if ch["kind"] == 1:
                        n_groups += 1
                    chapter_quest_count = 0
                    chapter_beat_count = 0
                    for qmeta in ch["quests"]:
                        rec_meta, quest = quest_records[qi]
                        qi += 1
                        if rec_meta["id"] != qmeta["id"]:  # 防御性；读取顺序应与 catalog 一致
                            raise PackageError("任务读取顺序与 catalog 不一致")
                        chapter_quest_count += 1
                        qord += 1
                        qid = qmeta["id"]
                        cur.execute(
                            "INSERT INTO quests(qid,cid,cord,qord,name,sheet) VALUES (?,?,?,?,?,?)",
                            (qid, cid, cord, qord, qmeta["name"], qmeta["sheet"]),
                        )
                        for bi, beat in enumerate(quest["beats"]):
                            chapter_beat_count += 1
                            n_beat_total += 1
                            text = beat["text"]
                            speaker = beat["speaker"]
                            if not text.strip():
                                n_excluded_empty += 1
                                continue
                            if is_confirmed_placeholder(text):
                                n_placeholder += 1
                                continue
                            folded = fold_text(text)
                            if not folded:
                                n_excluded_empty += 1
                                continue
                            bid = n_indexed
                            cur.execute(
                                "INSERT INTO beats(bid,qid,cid,cord,bi,kind,speaker,speaker_fold,text) "
                                "VALUES (?,?,?,?,?,?,?,?,?)",
                                (bid, qid, cid, cord, bi, beat["kind"], speaker,
                                 fold_text(speaker), text),
                            )
                            cur.execute(
                                "INSERT INTO short_fts(rowid, codes) VALUES (?,?)",
                                (bid, encode_codepoints(folded)),
                            )
                            n_indexed += 1
                            n_chars_text += len(text)
                    cur.execute(
                        "INSERT INTO chapters(cid,cord,kind,title,quest_count,beat_count) "
                        "VALUES (?,?,?,?,?,?)",
                        (cid, cord, ch["kind"], ch["title"], chapter_quest_count, chapter_beat_count),
                    )
                meta = {
                    "index_schema": INDEX_SCHEMA,
                    "builder": BUILDER_NAME,
                    "builder_version": BUILDER_VERSION,
                    "release": release,
                    "version": version,
                    "source_schema": str(manifest.get("schema", 1)),
                    "package_digest": package_digest,
                    "placeholder_policy": PLACEHOLDER_POLICY,
                    "n_chapters": str(len(chapters)),
                    "n_groups": str(n_groups),
                    "n_quests": str(len(quest_records)),
                    "n_beat_total": str(n_beat_total),
                    "n_indexed": str(n_indexed),
                    "n_excluded_empty": str(n_excluded_empty),
                    "n_placeholder_excluded": str(n_placeholder),
                    "n_chars_text": str(n_chars_text),
                }
                cur.executemany("INSERT INTO meta(key,value) VALUES (?,?)", sorted(meta.items()))
                conn.commit()
                cur.execute("VACUUM")
                cur.execute("ANALYZE")
                conn.commit()
            except BaseException:
                conn.close()
                _cleanup(staging_db)
                raise
            conn.close()
            # staging 校验通过后才进入 releases/ 与 current.json。
            try:
                info = _validate_index_file(staging_db, expect_release=release,
                                            expect_package_digest=package_digest)
                if info["version"] != version or info["n_indexed"] != n_indexed:
                    raise IndexUnavailable("staging 索引校验不一致")
                staging_sha = sha256_file(staging_db)
                os.replace(staging_db, final_db)
                _fsync_dir(releases_dir)
            except BaseException:
                _cleanup(staging_db)
                raise
            db_sha = staging_sha
            build_seconds = round(time.perf_counter() - t_build, 2)
        else:
            db_sha = sha256_file(final_db)
            build_seconds = 0.0

        # 读取最终 DB meta（复用时也重新读，用于摘要/计数）。
        try:
            conn_ro = _sqlite_connect_ro(final_db)
            try:
                meta = _read_index_meta(conn_ro)
            finally:
                conn_ro.close()
        except sqlite3.Error as exc:
            raise IndexUnavailable(f"索引不可读: {exc}") from exc

        pointer = {
            "schema": POINTER_SCHEMA,
            "release": release,
            "version": version,
            "index": f"releases/{release}.sqlite",
            "sha256": db_sha,
            "package_digest": package_digest,
            "built_at": utc_now_iso(),
            "n_chapters": int(meta.get("n_chapters", "0")),
            "n_quests": int(meta.get("n_quests", "0")),
            "n_indexed": int(meta.get("n_indexed", "0")),
        }
        pointer_changed = True
        old_pointer_bytes = None
        if pointer_path.is_file():
            try:
                old_pointer_bytes = pointer_path.read_bytes()
            except OSError:
                old_pointer_bytes = None
        # 幂等：相同 release/摘要/关键字段且指针已指向该文件时，不改写指针（保留 built_at）。
        if old_pointer_bytes is not None and reused:
            try:
                old = json.loads(old_pointer_bytes.decode("utf-8"))
                if (isinstance(old, dict) and old.get("schema") == POINTER_SCHEMA
                        and old.get("release") == release and old.get("version") == version
                        and old.get("sha256") == db_sha
                        and old.get("package_digest") == package_digest
                        and old.get("index") == pointer["index"]):
                    pointer = old
                    pointer_changed = False
            except (UnicodeDecodeError, json.JSONDecodeError):
                pointer_changed = True
        if pointer_changed:
            _atomic_write_json(pointer_path, pointer)
        _fsync_dir(index_dir)
        summary = {
            "ok": True,
            "release": release,
            "version": version,
            "index_dir": str(index_dir),
            "index": pointer["index"],
            "db": str(final_db),
            "reused": reused,
            "pointer_changed": pointer_changed,
            "sha256": db_sha,
            "package_digest": package_digest,
            "n_chapters": int(meta.get("n_chapters", "0")),
            "n_groups": int(meta.get("n_groups", "0")),
            "n_quests": int(meta.get("n_quests", "0")),
            "n_beat_total": int(meta.get("n_beat_total", "0")),
            "n_indexed": int(meta.get("n_indexed", "0")),
            "n_excluded_empty": int(meta.get("n_excluded_empty", "0")),
            "n_placeholder_excluded": int(meta.get("n_placeholder_excluded", "0")),
            "n_chars_text": int(meta.get("n_chars_text", "0")),
            "size_bytes": final_db.stat().st_size,
            "build_seconds": build_seconds,
            "elapsed_seconds": round(time.perf_counter() - started, 2),
        }
        if log is not None:
            log(summary)
        return summary


# --------------------------------------------------------------------------- #
# 索引校验 CLI
# --------------------------------------------------------------------------- #

def load_current_pointer(index_dir: Path) -> Dict[str, Any]:
    pointer_path = index_dir / "current.json"
    if not pointer_path.is_file():
        raise IndexUnavailable(f"找不到当前索引指针: {pointer_path}")
    try:
        raw = pointer_path.read_bytes()
        if len(raw) > 1024 * 1024:
            raise IndexUnavailable("current.json 过大")
        pointer = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IndexUnavailable(f"current.json 不可读: {exc}") from exc
    if not isinstance(pointer, dict) or pointer.get("schema") != POINTER_SCHEMA:
        raise IndexUnavailable("current.json schema 非法")
    release = pointer.get("release")
    version = pointer.get("version")
    index_rel = pointer.get("index")
    sha = pointer.get("sha256")
    if (not isinstance(release, str) or not RELEASE_RE.fullmatch(release)
            or not isinstance(version, str) or not version.strip()
            or not isinstance(index_rel, str)
            or index_rel != f"releases/{release}.sqlite"
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)):
        raise IndexUnavailable("current.json 字段非法")
    db_path = (index_dir / index_rel).resolve()
    releases_dir = (index_dir / "releases").resolve()
    try:
        db_path.relative_to(releases_dir)
    except ValueError as exc:
        raise IndexUnavailable("索引路径越界") from exc
    pointer = dict(pointer)
    pointer["_db_path"] = db_path
    return pointer


def verify_index(index_dir: str | Path, story_dir: Optional[str | Path] = None) -> Dict[str, Any]:
    """校验 current.json / release DB /（可选）静态包绑定。失败抛 IndexUnavailable/PackageError。"""
    index_dir = Path(index_dir).expanduser().resolve()
    pointer = load_current_pointer(index_dir)
    db_path = pointer["_db_path"]
    db_sha = sha256_file(db_path) if db_path.is_file() else ""
    if pointer.get("sha256") != db_sha:
        raise IndexUnavailable("current.json sha256 与索引文件不一致")
    info = _validate_index_file(db_path, expect_release=pointer["release"],
                                expect_package_digest=pointer.get("package_digest"))
    if info["version"] != pointer["version"]:
        raise IndexUnavailable("release/version 与索引 meta 不一致")
    out: Dict[str, Any] = {
        "ok": True,
        "index_dir": str(index_dir),
        "release": info["release"],
        "version": info["version"],
        "index": pointer["index"],
        "sha256": db_sha,
        "package_digest": info["package_digest"],
        "n_chapters": info["n_chapters"],
        "n_quests": info["n_quests"],
        "n_indexed": info["n_indexed"],
        "size_bytes": db_path.stat().st_size,
    }
    if story_dir is not None:
        story_dir = Path(story_dir).expanduser().resolve()
        manifest = _read_json_file(story_dir / "manifest.json", "manifest.json", MAX_MANIFEST_BYTES)
        release, version = _validate_manifest(manifest)
        if release != info["release"] or version != info["version"]:
            raise IndexUnavailable(
                f"索引绑定 {info['release']}/{info['version']} 与静态包 {release}/{version} 不一致"
            )
        digest = compute_package_digest(story_dir, release, version)
        if digest != info["package_digest"]:
            raise IndexUnavailable("索引 package_digest 与静态包内容不一致（静态包已变更，请重建索引）")
        out["story_dir"] = str(story_dir)
        out["bound_to_story"] = True
    return out


# --------------------------------------------------------------------------- #
# 服务端读取 / 查询
# --------------------------------------------------------------------------- #

class IndexState:
    __slots__ = ("release", "version", "db_path", "sha256", "package_digest",
                 "chapters", "chapters_by_id", "quests", "n_indexed",
                 "characters_cache", "characters_progress_cache")

    def __init__(self, release: str, version: str, db_path: Path, sha256: str,
                 package_digest: str, chapters: Dict[int, Dict[str, Any]],
                 quests: Dict[int, Dict[str, Any]], n_indexed: int):
        self.release = release
        self.version = version
        self.db_path = db_path
        self.sha256 = sha256
        self.package_digest = package_digest
        self.chapters = chapters               # cid -> {cid,cord,title,kind}
        self.chapters_by_id = chapters          # alias
        self.quests = quests                    # qid -> {qid,name,cid}
        self.n_indexed = n_indexed
        # 首次 /characters（无 chapter 参数）时惰性计算；绑定当前不可变索引快照。
        # 元素为 (speaker_fold, name, lines, quests)，已过滤系统/占位并按契约排序。
        self.characters_cache: Optional[List[Tuple[str, str, int, int]]] = None
        # 限定模式（POST questIds）的过滤后角色统计缓存：key=(chapter_cord, name_folded,
        # sorted unique questIds)，值为过滤+聚合+排序后的完整列表（分页在缓存之后）。
        # 有界（最多 8 组），随当前索引快照失效；绝不用于普通模式/空集合。
        self.characters_progress_cache: Dict[Tuple[Any, ...], List[Tuple[str, str, int, int]]] = {}


class IndexManager:
    """按 current.json 缓存当前索引；指针变化（mtime/size）时原子重载。"""

    def __init__(self, index_dir: str | Path):
        self.index_dir = Path(index_dir).expanduser().resolve()
        self._lock = __import__("threading").RLock()
        self._state: Optional[IndexState] = None
        self._failed_sig: Optional[Tuple[Any, ...]] = None
        self._error: Optional[str] = None
        self._sig: Optional[Tuple[Any, ...]] = None

    def _load_state(self) -> IndexState:
        pointer = load_current_pointer(self.index_dir)
        db_path = pointer["_db_path"]
        if not db_path.is_file():
            raise IndexUnavailable("索引文件不存在")
        info = _validate_index_file(db_path, expect_release=pointer["release"],
                                    expect_package_digest=pointer.get("package_digest"))
        if info["version"] != pointer["version"]:
            raise IndexUnavailable("release/version 与索引 meta 不一致")
        if pointer.get("sha256") and sha256_file(db_path) != pointer["sha256"]:
            # 指针绑定摘要；每次重载检查一次（不逐请求计算，避免 80MB 反复哈希）。
            raise IndexUnavailable("索引文件摘要与 current.json 不一致")
        conn = _sqlite_connect_ro(db_path)
        try:
            chapters: Dict[int, Dict[str, Any]] = {}
            for row in conn.execute("SELECT cid, cord, kind, title FROM chapters ORDER BY cord"):
                chapters[int(row[0])] = {"cid": int(row[0]), "cord": int(row[1]),
                                         "kind": int(row[2]), "title": str(row[3])}
            quests: Dict[int, Dict[str, Any]] = {}
            for row in conn.execute("SELECT qid, cid, name FROM quests"):
                quests[int(row[0])] = {"qid": int(row[0]), "cid": int(row[1]), "name": str(row[2])}
        except sqlite3.Error as exc:
            raise IndexUnavailable(f"索引内容不可读: {exc}") from exc
        finally:
            conn.close()
        return IndexState(info["release"], info["version"], db_path, pointer.get("sha256", ""),
                          info["package_digest"], chapters, quests, info["n_indexed"])

    def _pointer_sig(self) -> Optional[Tuple[int, int]]:
        try:
            st = (self.index_dir / "current.json").stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    @staticmethod
    def _db_sig(state: Optional[IndexState]) -> Tuple[int, int]:
        if state is None:
            return (0, 0)
        try:
            dst = state.db_path.stat()
        except OSError:
            return (-1, -1)
        return (dst.st_mtime_ns, dst.st_size)

    def _sig_for(self, pointer_sig: Optional[Tuple[int, int]],
                 state: Optional[IndexState]) -> Optional[Tuple[Any, ...]]:
        if pointer_sig is None:
            return None
        return (pointer_sig[0], pointer_sig[1], self._db_sig(state))

    def state(self) -> IndexState:
        with self._lock:
            cached_sig = self._sig_for(self._pointer_sig(), self._state)
            if cached_sig is not None and self._state is not None and self._sig == cached_sig:
                return self._state
            if cached_sig is not None and self._failed_sig == cached_sig and self._error:
                raise IndexUnavailable(self._error)
            last_error = "索引不可用"
            # 指针可能在加载过程中被 atomic 切换：加载前/后重读指针，最多重试 POINTER_RELOAD_ATTEMPTS 次。
            # 关键点：缓存签名必须绑定“实际加载到的指针/DB”，不能用加载结束后的新指针 stat 覆盖，
            # 否则“读旧指针 → 指针切新 → 写签名”会得到（新指针 stat + 旧 DB stat）并永久命中旧状态。
            for _attempt in range(POINTER_RELOAD_ATTEMPTS):
                pointer_before = self._pointer_sig()
                try:
                    state = self._load_state()
                except IndexUnavailable as exc:
                    last_error = str(exc)
                    pointer_after = self._pointer_sig()
                    if pointer_before != pointer_after:
                        continue
                    fail_sig = self._sig_for(pointer_after, None)
                    self._state = None
                    self._sig = fail_sig
                    self._failed_sig = fail_sig
                    self._error = last_error
                    raise IndexUnavailable(last_error) from exc
                except Exception as exc:  # noqa: BLE001
                    last_error = f"索引加载失败: {exc}"
                    pointer_after = self._pointer_sig()
                    if pointer_before != pointer_after:
                        continue
                    fail_sig = self._sig_for(pointer_after, None)
                    self._state = None
                    self._sig = fail_sig
                    self._failed_sig = fail_sig
                    self._error = last_error
                    raise IndexUnavailable(last_error) from exc
                pointer_after = self._pointer_sig()
                if pointer_before is None or pointer_after is None or pointer_before != pointer_after:
                    last_error = "索引指针在加载期间发生变化"
                    continue
                # 重新读取指针并与已加载状态比对（覆盖 stat 相同的极端情况），确保返回的是最新一致快照。
                try:
                    fresh = load_current_pointer(self.index_dir)
                except IndexUnavailable as exc:
                    last_error = str(exc)
                    continue
                if (fresh["release"] != state.release
                        or fresh.get("sha256", "") != state.sha256
                        or fresh["_db_path"] != state.db_path):
                    last_error = "索引指针在加载期间发生变化"
                    continue
                self._state = state
                self._sig = self._sig_for(pointer_after, state)
                self._failed_sig = None
                self._error = None
                return state
            # 重试耗尽：不缓存错误（下一次请求继续尝试），返回 503 由客户端重试。
            self._state = None
            self._sig = None
            self._failed_sig = None
            self._error = None
            raise IndexUnavailable(
                f"{last_error}（重试 {POINTER_RELOAD_ATTEMPTS} 次后仍无法取得一致快照，请稍后重试）"
            )


def _fold_query_param(value: str) -> str:
    return fold_text(value)


def parse_progress_payload(payload: Any, state: IndexState) -> Tuple[int, ...]:
    """校验限定模式 body `{release, questIds}`；返回排序去重后的完成任务 ID 元组。

    绝不回退全库：结构/类型错误、release 过期、未知/非法 ID 全部拒绝；空数组合法。
    """
    if not isinstance(payload, dict):
        raise ApiProblem(400, "bad_body", "请求体必须是 JSON 对象")
    release = payload.get("release")
    if (not isinstance(release, str) or not release or len(release) > 128
            or not RELEASE_RE.fullmatch(release)):
        raise ApiProblem(400, "bad_release", "release 必须是非空且合法的 release 字符串")
    if release != state.release:
        raise ApiProblem(
            409, "stale_release",
            f"release 已过期或不匹配（请求 {release}，当前 {state.release}），请刷新剧情目录与进度后重试",
        )
    raw_ids = payload.get("questIds")
    if not isinstance(raw_ids, list):
        raise ApiProblem(400, "bad_quest_ids", "questIds 必须是任务 ID 数组")
    ids = set()
    for idx, value in enumerate(raw_ids):
        if (isinstance(value, bool) or not isinstance(value, int)
                or value <= 0 or value > MAX_SAFE_INTEGER):
            raise ApiProblem(400, "bad_quest_ids", f"questIds[{idx}] 必须是正整数任务 ID")
        if value not in state.quests:
            raise ApiProblem(400, "bad_quest_ids", f"questIds[{idx}]={value} 不是当前 release 的有效任务 ID")
        ids.add(value)
    return tuple(sorted(ids))


def _read_progress_body() -> Any:
    """读取并解析 POST 的 JSON body；限制 Content-Type 与体积，不把请求体错误变成 500。"""
    if request.mimetype != "application/json":
        raise ApiProblem(415, "unsupported_media_type", "POST 请求必须使用 Content-Type: application/json")
    content_length = request.content_length
    if content_length is not None and content_length > MAX_PROGRESS_BODY_BYTES:
        raise ApiProblem(413, "payload_too_large", f"请求体过大（上限 {MAX_PROGRESS_BODY_BYTES} 字节）")
    raw = request.stream.read(MAX_PROGRESS_BODY_BYTES + 1)
    if len(raw) > MAX_PROGRESS_BODY_BYTES:
        raise ApiProblem(413, "payload_too_large", f"请求体过大（上限 {MAX_PROGRESS_BODY_BYTES} 字节）")
    if not raw:
        raise ApiProblem(400, "bad_body", "请求体不能为空")
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiProblem(400, "bad_body", "请求体必须是有效的 UTF-8 JSON 对象") from exc


def _install_progress_filter(conn: sqlite3.Connection, quest_ids: Sequence[int]) -> None:
    """把完成 ID 装入连接私有 TEMP 表，供 SQL 在计数/聚合/分页前过滤（避开 IN 变量上限）。"""
    conn.execute(f"CREATE TEMP TABLE {PROGRESS_TEMP_TABLE}(qid INTEGER PRIMARY KEY)")
    conn.executemany(
        f"INSERT INTO {PROGRESS_TEMP_TABLE}(qid) VALUES (?)",
        ((int(qid),) for qid in quest_ids),
    )


def parse_search_params(args: Any, state: IndexState) -> Dict[str, Any]:
    """按契约校验参数；不依赖数据库错误文本。"""
    q_raw = args.get("q", "")
    speaker_raw = args.get("speaker", "")
    chapter_raw = args.get("chapter", "")
    page_raw = args.get("page", "")
    q_raw = "" if q_raw is None else str(q_raw)
    speaker_raw = "" if speaker_raw is None else str(speaker_raw)
    chapter_raw = "" if chapter_raw is None else str(chapter_raw).strip()
    page_raw = "" if page_raw is None else str(page_raw).strip()

    if len(q_raw) > MAX_Q_CHARS:
        raise ApiProblem(400, "q_too_long", f"q 最多 {MAX_Q_CHARS} 个字符")
    if len(speaker_raw) > MAX_SPEAKER_CHARS:
        raise ApiProblem(400, "speaker_too_long", f"speaker 最多 {MAX_SPEAKER_CHARS} 个字符")

    q_folded = _fold_query_param(q_raw)
    speaker_folded = _fold_query_param(speaker_raw)
    if not q_folded and not speaker_folded:
        raise ApiProblem(400, "missing_query", "请至少填写关键词（q）或角色名（speaker）")

    chapter_id: Optional[int] = None
    if chapter_raw:
        if not _QUERY_INT_RE.fullmatch(chapter_raw):
            raise ApiProblem(400, "bad_chapter", "chapter 必须是正整数章节 ID")
        try:
            chapter_id = int(chapter_raw)
        except ValueError as exc:
            raise ApiProblem(400, "bad_chapter", "chapter 必须是正整数章节 ID") from exc
        if chapter_id not in state.chapters:
            raise ApiProblem(400, "bad_chapter", f"未知章节 ID: {chapter_id}")

    if page_raw == "":
        page = 1
    else:
        if not _QUERY_INT_RE.fullmatch(page_raw):
            raise ApiProblem(400, "bad_page", "page 必须是从 1 开始的整数")
        try:
            page = int(page_raw)
        except ValueError as exc:
            raise ApiProblem(400, "bad_page", f"page 必须在 1..{MAX_PAGE} 之间") from exc
        if page < 1 or page > MAX_PAGE:
            raise ApiProblem(400, "bad_page", f"page 必须在 1..{MAX_PAGE} 之间")

    return {
        "q_folded": q_folded,
        "speaker_folded": speaker_folded,
        "chapter_id": chapter_id,
        "chapter_cord": state.chapters[chapter_id]["cord"] if chapter_id is not None else None,
        "page": page,
    }


def run_search(state: IndexState, params: Dict[str, Any], *,
               allowed_qids: Optional[Sequence[int]] = None) -> Dict[str, Any]:
    """执行参数化查询，返回契约 JSON 结构（不含 Flask 对象）。

    allowed_qids 为 None 表示普通模式；非 None 时先限定完成任务再计数/分页（空集合返回空）。
    """
    q_folded = params["q_folded"]
    speaker_folded = params["speaker_folded"]
    chapter_cord = params["chapter_cord"]
    page = params["page"]
    allowed: Optional[Tuple[int, ...]] = (
        None if allowed_qids is None else tuple(int(qid) for qid in allowed_qids)
    )
    where: List[str] = []
    values: List[Any] = []
    if q_folded:
        from_sql = "short_fts f JOIN beats b ON b.bid = f.rowid"
        where.append("short_fts MATCH ?")
        values.append(fts_phrase(q_folded))
    else:
        from_sql = "beats b"
    if speaker_folded:
        where.append("b.speaker_fold = ?")
        values.append(speaker_folded)
    if chapter_cord is not None:
        where.append("b.cord = ?")
        values.append(int(chapter_cord))
    if not where:
        # 已被 parse_search_params 拦截；防御性兜底。
        raise ApiProblem(400, "missing_query", "请至少填写关键词（q）或角色名（speaker）")
    if allowed is not None and not allowed:
        # 空完成集：明确返回空，绝不回退全库。
        return {"release": state.release, "version": state.version,
                "total": 0, "page": page, "items": []}
    if allowed is not None:
        from_sql += f" JOIN temp.{PROGRESS_TEMP_TABLE} pq ON pq.qid = b.qid"
    where_sql = " AND ".join(where)
    try:
        conn = _sqlite_connect_ro(state.db_path)
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"索引无法打开: {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        if allowed is not None:
            _install_progress_filter(conn, allowed)
        total = int(conn.execute(
            f"SELECT count(*) FROM {from_sql} WHERE {where_sql}", values
        ).fetchone()[0])
        items: List[Dict[str, Any]] = []
        offset = (page - 1) * PAGE_SIZE
        if offset < total:
            rows = conn.execute(
                f"SELECT b.qid, b.cid, b.bi, b.kind, b.speaker, b.text "
                f"FROM {from_sql} WHERE {where_sql} ORDER BY b.bid ASC LIMIT ? OFFSET ?",
                values + [PAGE_SIZE, offset],
            ).fetchall()
            for row in rows:
                qid = int(row["qid"])
                cid = int(row["cid"])
                qinfo = state.quests.get(qid)
                cinfo = state.chapters.get(cid)
                if qinfo is None or cinfo is None:
                    # 索引内部引用不一致（正常情况下构建校验会挡住）。
                    raise IndexUnavailable("索引任务/章节引用不一致")
                items.append({
                    "questId": qid,
                    "questName": qinfo["name"],
                    "chapterId": cid,
                    "chapterTitle": cinfo["title"],
                    "beat": int(row["bi"]),
                    "kind": int(row["kind"]),
                    "speaker": str(row["speaker"]),
                    "text": str(row["text"]),
                })
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"索引读取失败: {exc}") from exc
    finally:
        conn.close()
    return {
        "release": state.release,
        "version": state.version,
        "total": total,
        "page": page,
        "items": items,
    }


def parse_characters_params(args: Any, state: IndexState) -> Dict[str, Any]:
    """解析 /api/story/characters 参数；name/chapter 均可选，page 与 /search 同规。"""
    name_raw = args.get("name", "")
    chapter_raw = args.get("chapter", "")
    page_raw = args.get("page", "")
    name_raw = "" if name_raw is None else str(name_raw)
    chapter_raw = "" if chapter_raw is None else str(chapter_raw).strip()
    page_raw = "" if page_raw is None else str(page_raw).strip()

    if len(name_raw) > CHARACTER_NAME_MAX_CHARS:
        raise ApiProblem(400, "name_too_long", f"name 最多 {CHARACTER_NAME_MAX_CHARS} 个字符")
    name_folded = _fold_query_param(name_raw)

    chapter_id: Optional[int] = None
    if chapter_raw:
        if not _QUERY_INT_RE.fullmatch(chapter_raw):
            raise ApiProblem(400, "bad_chapter", "chapter 必须是正整数章节 ID")
        try:
            chapter_id = int(chapter_raw)
        except ValueError as exc:
            raise ApiProblem(400, "bad_chapter", "chapter 必须是正整数章节 ID") from exc
        if chapter_id not in state.chapters:
            raise ApiProblem(400, "bad_chapter", f"未知章节 ID: {chapter_id}")

    if page_raw == "":
        page = 1
    else:
        if not _QUERY_INT_RE.fullmatch(page_raw):
            raise ApiProblem(400, "bad_page", "page 必须是从 1 开始的整数")
        try:
            page = int(page_raw)
        except ValueError as exc:
            raise ApiProblem(400, "bad_page", f"page 必须在 1..{MAX_PAGE} 之间") from exc
        if page < 1 or page > MAX_PAGE:
            raise ApiProblem(400, "bad_page", f"page 必须在 1..{MAX_PAGE} 之间")

    return {
        "name_folded": name_folded,
        "chapter_id": chapter_id,
        "chapter_cord": state.chapters[chapter_id]["cord"] if chapter_id is not None else None,
        "page": page,
    }


def _query_character_rows(state: IndexState, *, chapter_cord: Optional[int],
                          name_folded: str,
                          allowed_qids: Optional[Sequence[int]] = None) -> List[Tuple[Any, Any, Any, Any]]:
    """按索引 beats 聚合角色行数/去重任务数（只读现有表，不需要重建索引）。

    allowed_qids 非 None 时在 GROUP BY 之前按完成集合过滤，保证 lines/quests/total 均为
    限定范围内的统计（空集合由调用方直接返回空，绝不回退全库）。
    """
    allowed: Optional[Tuple[int, ...]] = (
        None if allowed_qids is None else tuple(int(qid) for qid in allowed_qids)
    )
    where = ["b.kind IN (?, ?)", "b.speaker_fold <> ''"]
    values: List[Any] = [int(CHARACTER_KINDS[0]), int(CHARACTER_KINDS[1])]
    if chapter_cord is not None:
        where.append("b.cord = ?")
        values.append(int(chapter_cord))
    if name_folded:
        # instr 按字面子串匹配，避免 LIKE 的 %/_ 通配注入。
        where.append("instr(b.speaker_fold, ?) > 0")
        values.append(name_folded)
    from_sql = "beats b"
    if allowed is not None:
        from_sql += f" JOIN temp.{PROGRESS_TEMP_TABLE} pq ON pq.qid = b.qid"
    sql = (
        "SELECT b.speaker_fold, MIN(b.speaker) AS name, COUNT(*) AS lines, "
        "COUNT(DISTINCT b.qid) AS quests FROM " + from_sql + " WHERE "
        + " AND ".join(where) + " GROUP BY b.speaker_fold"
    )
    try:
        conn = _sqlite_connect_ro(state.db_path)
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"索引无法打开: {exc}") from exc
    try:
        if allowed is not None:
            _install_progress_filter(conn, allowed)
        return conn.execute(sql, values).fetchall()
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"索引读取失败: {exc}") from exc
    finally:
        conn.close()


def _summarize_character_rows(
    rows: Sequence[Sequence[Any]],
) -> List[Tuple[str, str, int, int]]:
    """过滤系统/占位说话人，并按 lines DESC、name ASC、speaker_fold ASC 稳定排序。"""
    stats: List[Tuple[str, str, int, int]] = []
    for row in rows:
        fold = str(row[0])
        name = str(row[1])
        if not fold or is_excluded_character_name(name):
            continue
        stats.append((fold, name, int(row[2]), int(row[3])))
    stats.sort(key=lambda item: (-item[2], item[1], item[0]))
    return stats


def _all_characters(state: IndexState) -> List[Tuple[str, str, int, int]]:
    """无 chapter 参数时的全量角色统计；按当前不可变索引快照惰性缓存。"""
    cached = state.characters_cache
    if cached is not None:
        return cached
    rows = _query_character_rows(state, chapter_cord=None, name_folded="")
    stats = _summarize_character_rows(rows)
    state.characters_cache = stats
    return stats


def run_characters(state: IndexState, params: Dict[str, Any], *,
                   allowed_qids: Optional[Sequence[int]] = None) -> Dict[str, Any]:
    """执行角色档案查询，返回契约 JSON 结构（不含 Flask 对象）。

    allowed_qids 为 None 表示普通模式（可用全量缓存）；非 None 时在聚合前按完成集合过滤，
    不使用未过滤缓存，空集合直接返回空，严禁回退全库。
    """
    name_folded = params["name_folded"]
    chapter_cord = params["chapter_cord"]
    page = params["page"]
    allowed: Optional[Tuple[int, ...]] = (
        None if allowed_qids is None else tuple(int(qid) for qid in allowed_qids)
    )
    if allowed is not None and not allowed:
        return {"release": state.release, "version": state.version,
                "total": 0, "page": page, "items": []}
    if allowed is not None:
        cache_key = (chapter_cord, name_folded, allowed)
        cached_progress = state.characters_progress_cache.get(cache_key)
        if cached_progress is None:
            stats = _summarize_character_rows(
                _query_character_rows(state, chapter_cord=chapter_cord, name_folded=name_folded,
                                      allowed_qids=allowed)
            )
            if len(state.characters_progress_cache) >= CHARACTER_PROGRESS_CACHE_MAX:
                state.characters_progress_cache.clear()
            state.characters_progress_cache[cache_key] = stats
        else:
            stats = cached_progress
    elif chapter_cord is None:
        cached = state.characters_cache
        if cached is not None:
            stats = cached if not name_folded else [c for c in cached if name_folded in c[0]]
        elif name_folded:
            # 冷启动的按名查询直接带过滤聚合，避免为单个名字扫描全量分组。
            stats = _summarize_character_rows(
                _query_character_rows(state, chapter_cord=None, name_folded=name_folded)
            )
        else:
            stats = _all_characters(state)
    else:
        stats = _summarize_character_rows(
            _query_character_rows(state, chapter_cord=chapter_cord, name_folded=name_folded)
        )
    total = len(stats)
    offset = (page - 1) * PAGE_SIZE
    items: List[Dict[str, Any]] = []
    if offset < total:
        for _fold, name, lines, quests in stats[offset:offset + PAGE_SIZE]:
            items.append({"name": name, "lines": int(lines), "quests": int(quests)})
    return {
        "release": state.release,
        "version": state.version,
        "total": total,
        "page": page,
        "items": items,
    }


def parse_appearances_params(args: Any, state: IndexState) -> Dict[str, Any]:
    """解析 /api/story/appearances 参数：speaker 必填（完整名），chapter/page 同既有规则。"""
    speaker_raw = args.get("speaker", "")
    chapter_raw = args.get("chapter", "")
    page_raw = args.get("page", "")
    speaker_raw = "" if speaker_raw is None else str(speaker_raw)
    chapter_raw = "" if chapter_raw is None else str(chapter_raw).strip()
    page_raw = "" if page_raw is None else str(page_raw).strip()

    if len(speaker_raw) > MAX_SPEAKER_CHARS:
        raise ApiProblem(400, "speaker_too_long", f"speaker 最多 {MAX_SPEAKER_CHARS} 个字符")
    speaker_folded = _fold_query_param(speaker_raw)
    if not speaker_folded:
        raise ApiProblem(400, "missing_speaker", "speaker 必填（角色完整名）")

    chapter_id: Optional[int] = None
    if chapter_raw:
        if not _QUERY_INT_RE.fullmatch(chapter_raw):
            raise ApiProblem(400, "bad_chapter", "chapter 必须是正整数章节 ID")
        try:
            chapter_id = int(chapter_raw)
        except ValueError as exc:
            raise ApiProblem(400, "bad_chapter", "chapter 必须是正整数章节 ID") from exc
        if chapter_id not in state.chapters:
            raise ApiProblem(400, "bad_chapter", f"未知章节 ID: {chapter_id}")

    if page_raw == "":
        page = 1
    else:
        if not _QUERY_INT_RE.fullmatch(page_raw):
            raise ApiProblem(400, "bad_page", "page 必须是从 1 开始的整数")
        try:
            page = int(page_raw)
        except ValueError as exc:
            raise ApiProblem(400, "bad_page", f"page 必须在 1..{MAX_PAGE} 之间") from exc
        if page < 1 or page > MAX_PAGE:
            raise ApiProblem(400, "bad_page", f"page 必须在 1..{MAX_PAGE} 之间")

    return {
        "speaker_raw": speaker_raw,
        "speaker_folded": speaker_folded,
        "chapter_id": chapter_id,
        "chapter_cord": state.chapters[chapter_id]["cord"] if chapter_id is not None else None,
        "page": page,
    }


def run_appearances(state: IndexState, params: Dict[str, Any], *,
                    allowed_qids: Optional[Sequence[int]] = None) -> Dict[str, Any]:
    """按任务聚合角色出场（每任务一行，按首次出场 bid 升序）。

    严格先过滤再统计：kind3/8、说话人完整名折叠精确匹配、非系统/占位说话人、chapter、
    限定完成集合（在 GROUP BY/COUNT/MIN 前过滤）；空完成集/无出场返回空，绝不回退全库。
    """
    speaker_raw = str(params.get("speaker_raw") or params["speaker_folded"])
    speaker_folded = params["speaker_folded"]
    chapter_cord = params["chapter_cord"]
    page = params["page"]
    allowed: Optional[Tuple[int, ...]] = (
        None if allowed_qids is None else tuple(int(qid) for qid in allowed_qids)
    )
    if allowed is not None and not allowed:
        return {"release": state.release, "version": state.version,
                "total": 0, "page": page, "items": []}
    # 与 /api/story/characters 使用同一系统/占位说话人过滤；被过滤的名字不出现在任何结果中。
    if is_excluded_character_name(speaker_raw):
        return {"release": state.release, "version": state.version,
                "total": 0, "page": page, "items": []}
    where = ["b.kind IN (?, ?)", "b.speaker_fold = ?"]
    values: List[Any] = [int(CHARACTER_KINDS[0]), int(CHARACTER_KINDS[1]), speaker_folded]
    if chapter_cord is not None:
        where.append("b.cord = ?")
        values.append(int(chapter_cord))
    from_sql = "beats b"
    if allowed is not None:
        from_sql += f" JOIN temp.{PROGRESS_TEMP_TABLE} pq ON pq.qid = b.qid"
    where_sql = " AND ".join(where)
    group_sql = (
        "SELECT b.qid AS qid, COUNT(*) AS lines, MIN(b.bid) AS first_bid "
        "FROM " + from_sql + " WHERE " + where_sql
        + " GROUP BY b.qid ORDER BY first_bid ASC"
    )
    try:
        conn = _sqlite_connect_ro(state.db_path)
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"索引无法打开: {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        if allowed is not None:
            _install_progress_filter(conn, allowed)
        rows = conn.execute(group_sql, values).fetchall()
        total = len(rows)
        offset = (page - 1) * PAGE_SIZE
        items: List[Dict[str, Any]] = []
        if offset < total:
            page_rows = rows[offset:offset + PAGE_SIZE]
            first_bids = [int(row["first_bid"]) for row in page_rows]
            placeholders = ",".join("?" for _ in first_bids)
            first_rows = conn.execute(
                f"SELECT bid, qid, bi FROM beats WHERE bid IN ({placeholders})",
                first_bids,
            ).fetchall()
            first_by_bid = {
                int(r["bid"]): (int(r["qid"]), int(r["bi"])) for r in first_rows
            }
            for row in page_rows:
                qid = int(row["qid"])
                first_bid = int(row["first_bid"])
                qinfo = state.quests.get(qid)
                if qinfo is None:
                    raise IndexUnavailable("索引任务引用不一致")
                cid = int(qinfo["cid"])
                cinfo = state.chapters.get(cid)
                if cinfo is None:
                    raise IndexUnavailable("索引章节引用不一致")
                first = first_by_bid.get(first_bid)
                if first is None or first[0] != qid:
                    raise IndexUnavailable("索引任务/beat 引用不一致")
                items.append({
                    "questId": qid,
                    "questName": qinfo["name"],
                    "chapterId": cid,
                    "chapterTitle": cinfo["title"],
                    "lines": int(row["lines"]),
                    "beat": int(first[1]),
                })
    except sqlite3.Error as exc:
        raise IndexUnavailable(f"索引读取失败: {exc}") from exc
    finally:
        conn.close()
    return {
        "release": state.release,
        "version": state.version,
        "total": total,
        "page": page,
        "items": items,
    }


# --------------------------------------------------------------------------- #
# Flask 应用
# --------------------------------------------------------------------------- #

def _configured_cors_origins(cors_origins: Optional[Sequence[str] | str]) -> Optional[List[str]]:
    """返回允许的 Origin 列表；None 表示不输出 CORS 头；['*'] 表示通配。"""
    raw: Optional[str]
    if cors_origins is None:
        raw = os.environ.get("FFXIV_STORY_CORS", "*")
    elif isinstance(cors_origins, str):
        raw = cors_origins
    else:
        raw = ",".join(cors_origins)
    raw = raw.strip()
    if raw == "":
        return None
    if raw == "*":
        return ["*"]
    return [x.strip() for x in raw.split(",") if x.strip()]


def create_app(index_dir: Optional[str | Path] = None,
               cors_origins: Optional[Sequence[str] | str] = None) -> Flask:
    """创建独立 Flask 应用。index_dir 缺省取 FFXIV_STORY_INDEX_DIR 或 /tmp/ffxiv-v2-index。"""
    app = Flask(__name__)
    app.json.ensure_ascii = False
    app.json.sort_keys = False
    app.config["STORY_SEARCH_INDEX_DIR"] = str(index_dir or os.environ.get(INDEX_DIR_ENV) or DEFAULT_INDEX_DIR)
    manager = IndexManager(app.config["STORY_SEARCH_INDEX_DIR"])
    app.extensions["story_search_manager"] = manager
    allowed_origins = _configured_cors_origins(cors_origins)

    @app.after_request
    def _headers(response):  # type: ignore[no-untyped-def]
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            if allowed_origins:
                if allowed_origins == ["*"]:
                    response.headers["Access-Control-Allow-Origin"] = "*"
                else:
                    origin = request.headers.get("Origin", "")
                    if origin in allowed_origins:
                        response.headers["Access-Control-Allow-Origin"] = origin
                        response.headers.add("Vary", "Origin")
                response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
                response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        return response

    def _json_error(status: int, code: str, message: str):
        resp = jsonify({"message": message, "code": code})
        resp.status_code = status
        return resp

    @app.errorhandler(ApiProblem)
    def _handle_api_problem(exc: ApiProblem):
        return _json_error(exc.status, exc.code, exc.message)

    @app.errorhandler(IndexUnavailable)
    def _handle_index_unavailable(exc: IndexUnavailable):
        app.logger.warning("story search index unavailable: %s", exc)
        return _json_error(503, "index_unavailable", "剧情检索索引暂不可用，请稍后重试")

    @app.errorhandler(HTTPException)
    def _handle_http_exception(exc: HTTPException):
        if request.path.startswith("/api/"):
            status = exc.code or 500
            code = {400: "bad_request", 404: "not_found", 405: "method_not_allowed"}.get(status, "http_error")
            message = {400: "请求参数有误", 404: "接口不存在", 405: "请求方法不允许"}.get(status, "请求失败")
            return _json_error(status, code, message)
        return exc

    @app.errorhandler(Exception)
    def _handle_unexpected(exc: Exception):
        app.logger.exception("story search unexpected error")
        if request.path.startswith("/api/"):
            return _json_error(500, "internal_error", "检索服务内部错误，请稍后重试")
        raise exc

    @app.route("/api/story/search", methods=["GET", "POST"])
    def story_search():
        state = manager.state()
        params = parse_search_params(request.args, state)
        if request.method == "POST":
            body = _read_progress_body()
            allowed = parse_progress_payload(body, state)
            payload = run_search(state, params, allowed_qids=allowed)
        else:
            payload = run_search(state, params)
        return jsonify(payload)

    @app.route("/api/story/characters", methods=["GET", "POST"])
    def story_characters():
        state = manager.state()
        params = parse_characters_params(request.args, state)
        if request.method == "POST":
            body = _read_progress_body()
            allowed = parse_progress_payload(body, state)
            payload = run_characters(state, params, allowed_qids=allowed)
        else:
            payload = run_characters(state, params)
        return jsonify(payload)

    @app.route("/api/story/appearances", methods=["GET", "POST"])
    def story_appearances():
        state = manager.state()
        params = parse_appearances_params(request.args, state)
        if request.method == "POST":
            body = _read_progress_body()
            allowed = parse_progress_payload(body, state)
            payload = run_appearances(state, params, allowed_qids=allowed)
        else:
            payload = run_appearances(state, params)
        return jsonify(payload)

    @app.get("/api/story/health")
    def story_health():
        state = manager.state()
        return jsonify({"ok": True, "release": state.release, "version": state.version,
                        "n_indexed": state.n_indexed})

    return app


# 模块级 WSGI 入口（gunicorn：story_search:app；索引目录由 FFXIV_STORY_INDEX_DIR 指定）
app = create_app()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _print_json(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _cmd_build(args: argparse.Namespace) -> int:
    try:
        summary = build_index(args.story, args.index_dir)
    except (PackageError, StorySearchError, IndexUnavailable, OSError, sqlite3.Error, ValueError) as exc:
        print(f"构建失败: {exc}", file=sys.stderr)
        return 1
    _print_json(summary)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        summary = verify_index(args.index_dir, args.story)
    except (PackageError, StorySearchError, IndexUnavailable, OSError, sqlite3.Error, ValueError) as exc:
        print(f"校验失败: {exc}", file=sys.stderr)
        return 1
    _print_json(summary)
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    flask_app = create_app(index_dir=args.index_dir)
    flask_app.run(host=args.host, port=args.port, debug=False, use_reloader=False, threaded=True)
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="story_search.py",
        description="剧情检索索引构建与独立 Flask 检索服务（离线/只读）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="从版本化静态包构建/刷新索引（原子、幂等）")
    p_build.add_argument("--story", default=os.environ.get("FFXIV_STORY_DIR", DEFAULT_STORY_DIR),
                         help=f"静态包目录（含 manifest.json；默认 {DEFAULT_STORY_DIR}）")
    p_build.add_argument("--index-dir", default=os.environ.get(INDEX_DIR_ENV, DEFAULT_INDEX_DIR),
                         help=f"索引输出目录（默认 {DEFAULT_INDEX_DIR}）")
    p_build.set_defaults(func=_cmd_build)

    p_verify = sub.add_parser("verify", help="校验当前索引；可用 --story 同时校验与静态包绑定")
    p_verify.add_argument("--story", default=None,
                          help="可选：静态包目录；提供时校验 release/version/package_digest")
    p_verify.add_argument("--index-dir", default=os.environ.get(INDEX_DIR_ENV, DEFAULT_INDEX_DIR),
                          help=f"索引目录（默认 {DEFAULT_INDEX_DIR}）")
    p_verify.set_defaults(func=_cmd_verify)

    p_serve = sub.add_parser("serve", help="启动本地 Flask 服务（联合调试用；生产建议 WSGI 服务器）")
    p_serve.add_argument("--index-dir", default=os.environ.get(INDEX_DIR_ENV, DEFAULT_INDEX_DIR),
                         help=f"索引目录（默认 {DEFAULT_INDEX_DIR}）")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8787)
    p_serve.set_defaults(func=_cmd_serve)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
