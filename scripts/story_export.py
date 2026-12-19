#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FFXIV 剧情静态包离线导出 / 校验 / 回滚工具。

只依赖 Python 标准库，不执行任何 JavaScript。输入是
``ffxiv-story-reader/atlas/out/viewer/data/rd`` 下的 ``index.json`` 和
``QRD(id,[...]);`` 文本文件；输出是可直接放到静态包 ``story/`` 目录的
版本化数据：

    <out>/manifest.json
    <out>/<release>/catalog.json
    <out>/<release>/quests/<id>.json

其中 tag/place/cuts/scenes 等未进入统一契约的字段一律不导出。
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

SCHEMA = 1
MANIFEST_NAME = "manifest.json"
CATALOG_NAME = "catalog.json"
QUESTS_DIRNAME = "quests"
STATE_NAME = ".story-export-state.json"
LOCK_NAME = ".story-export.lock"

RELEASE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
QRD_FILE_RE = re.compile(r"^[cx]\d+\.js$")
QRD_WRAPPER_RE = re.compile(
    r"\A\s*QRD\(\s*([0-9]+)\s*,\s*(\[.*\])\s*\)\s*;\s*\Z", re.DOTALL
)

MAX_QRD_BYTES = 64 * 1024 * 1024
MAX_INDEX_BYTES = 64 * 1024 * 1024
MAX_CATALOG_BYTES = 64 * 1024 * 1024
MAX_QUEST_BYTES = 64 * 1024 * 1024
MAX_STATE_BYTES = 8 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024

DEFAULT_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "ffxiv-story-reader"
    / "atlas"
    / "out"
    / "viewer"
    / "data"
    / "rd"
)

CATEGORY_ID_FLOOR = 10000


class StoryExportError(Exception):
    """可预期的输入/校验/发布错误。"""


@dataclass(frozen=True)
class SourceChapter:
    id: int
    title: str
    file: str
    is_category: bool
    expected_quests: Optional[int]
    expected_beats: Optional[int]


@dataclass(frozen=True)
class SourceIndex:
    chapters: Tuple[SourceChapter, ...]
    n_quests: Optional[int]
    n_chars: Optional[int]


@dataclass(frozen=True)
class BuildInfo:
    chapters: int
    main_chapters: int
    category_chapters: int
    quests: int
    beats: int
    chars: int
    empty_names: int
    kind_counts: Dict[int, int]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _dump_json_bytes(obj: Any) -> bytes:
    text = json.dumps(
        obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return (text + "\n").encode("utf-8")


def _reject_json_constant(token: str) -> Any:
    raise ValueError("不允许的 JSON 常量 %r" % token)


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    obj: Dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("JSON 对象键重复: %r" % key)
        obj[key] = value
    return obj


def _loads_strict(text: str, where: str) -> Any:
    try:
        return json.loads(
            text,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except (ValueError, RecursionError) as exc:
        raise StoryExportError("%s: JSON 解析失败: %s" % (where, exc)) from exc


def _read_bytes_limited(path: Path, limit: int, label: str) -> bytes:
    if not path.is_file():
        raise StoryExportError("%s: 不是普通文件" % label)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise StoryExportError("%s: 无法读取文件信息: %s" % (label, exc)) from exc
    if size > limit:
        raise StoryExportError("%s: 文件过大 (%d > %d)" % (label, size, limit))
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise StoryExportError("%s: 读取失败: %s" % (label, exc)) from exc
    if len(data) > limit:
        raise StoryExportError("%s: 文件过大 (%d > %d)" % (label, len(data), limit))
    return data


def _read_text_limited(path: Path, limit: int, label: str) -> str:
    data = _read_bytes_limited(path, limit, label)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise StoryExportError("%s: 不是合法的 UTF-8 文本: %s" % (label, exc)) from exc


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), getattr(os, "O_RDONLY", 0))
    except OSError:
        return
    try:
        try:
            os.fsync(fd)
        except OSError:
            pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".%s.tmp-" % path.name, dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp_name, 0o644)
        except OSError:
            pass
        os.replace(tmp_name, str(path))
        _fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _restore_optional_file(path: Path, previous: Optional[bytes]) -> None:
    """把文件恢复为先前内容；先前不存在则删除。"""
    if previous is None:
        try:
            path.unlink()
        except FileNotFoundError:
            return
        return
    _atomic_write_bytes(path, previous)


def _write_state_and_manifest(
    state_path: Path,
    previous_state_bytes: Optional[bytes],
    new_state: Dict[str, Any],
    state_changed: bool,
    manifest_path: Path,
    new_manifest: Dict[str, Any],
    manifest_changed: bool,
) -> None:
    """先原子写状态文件，再原子切换 manifest；切换失败时补偿回退状态文件。

    - 只写其中一个文件时，原子写入失败不会改动另一个文件。
    - 两个文件都要写且 manifest 切换失败时，把状态文件恢复为操作前的字节
      （原本不存在则删除），让失败操作不留下 state/manifest 不一致。
    - 若补偿回退本身也失败（或进程在两次写入之间崩溃），下一次导出或回滚
      会以当前 manifest 为准恢复状态（导出会调用 _reconcile_state_with_manifest）。
    """
    if not state_changed and not manifest_changed:
        return
    if state_changed:
        _atomic_write_bytes(state_path, _dump_json_bytes(new_state))
    if not manifest_changed:
        return
    try:
        _atomic_write_bytes(manifest_path, _dump_json_bytes(new_manifest))
    except BaseException as manifest_exc:
        if state_changed:
            try:
                _restore_optional_file(state_path, previous_state_bytes)
            except BaseException as restore_exc:
                if isinstance(manifest_exc, Exception):
                    raise StoryExportError(
                        "写入 manifest 失败，且状态文件回退失败（%s）；"
                        "下次导出或回滚会按当前 manifest 自动恢复"
                        % restore_exc
                    ) from manifest_exc
        raise


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


@contextlib.contextmanager
def _output_lock(out_dir: Path) -> Iterator[None]:
    """对同一输出目录的发布/回滚做进程间互斥（有 fcntl 时）。"""
    lock_path = out_dir / LOCK_NAME
    try:
        handle = open(str(lock_path), "a+", encoding="utf-8")
    except OSError as exc:
        raise StoryExportError("无法创建锁文件 %s: %s" % (lock_path, exc)) from exc
    fcntl_mod: Any = None
    try:
        import fcntl as fcntl_mod  # type: ignore
    except ImportError:
        fcntl_mod = None
    locked = False
    body_error: Optional[BaseException] = None
    try:
        if fcntl_mod is not None:
            try:
                fcntl_mod.flock(handle.fileno(), fcntl_mod.LOCK_EX)
            except OSError as exc:
                raise StoryExportError(
                    "无法获取导出目录锁 %s: %s" % (lock_path, exc)
                ) from exc
            locked = True
        try:
            yield
        except BaseException as exc:
            body_error = exc
            raise
    finally:
        unlock_error: Optional[OSError] = None
        if fcntl_mod is not None and locked:
            try:
                fcntl_mod.flock(handle.fileno(), fcntl_mod.LOCK_UN)
            except OSError as exc:
                unlock_error = exc
        try:
            handle.close()
        except OSError:
            pass
        # 不掩盖正文异常；正常结束时释放锁失败必须上报。
        if unlock_error is not None and body_error is None:
            raise StoryExportError(
                "无法释放导出目录锁 %s: %s" % (lock_path, unlock_error)
            ) from unlock_error


def validate_version(version: Any) -> str:
    if not isinstance(version, str):
        raise StoryExportError("必须提供文本类型的来源版本 (--version)")
    clean = version.strip()
    if not clean:
        raise StoryExportError("必须提供非空的来源版本 (--version)")
    if len(clean) > 128:
        raise StoryExportError("来源版本过长（最多 128 字符）")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean):
        raise StoryExportError("来源版本不能包含控制字符或换行")
    return clean


def _release_prefix(version: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", version).strip("-_")
    safe = safe[:32].strip("-_")
    return safe or "v"


def make_release(version: str, digest: str) -> str:
    clean = validate_version(version)
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise StoryExportError("内部错误: 内容摘要格式非法")
    release = "%s-%s" % (_release_prefix(clean), digest[:20])
    if not RELEASE_RE.fullmatch(release):
        raise StoryExportError("内部错误: release 名不符合契约: %r" % release)
    return release


def normalize_sheet(value: Any, where: str = "sheet") -> str:
    """规范化来源 sheet：去掉最后一段扩展名，拒绝路径穿越。"""
    if not isinstance(value, str):
        raise StoryExportError("%s: sheet 必须是字符串" % where)
    if not value or value != value.strip():
        raise StoryExportError("%s: sheet 为空或含首尾空白: %r" % (where, value))
    if "\\" in value or value.startswith("/"):
        raise StoryExportError("%s: sheet 路径非法: %r" % (where, value))
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise StoryExportError("%s: sheet 含控制字符: %r" % (where, value))
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise StoryExportError("%s: sheet 路径段非法: %r" % (where, value))
    last = parts[-1]
    if "." in last:
        base = last.split(".", 1)[0]
        if not base:
            raise StoryExportError("%s: sheet 文件名为空: %r" % (where, value))
        parts[-1] = base
    return "/".join(parts)


def _validate_exported_sheet(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise StoryExportError("%s: sheet 必须是非空字符串" % where)
    if value != value.strip():
        raise StoryExportError("%s: sheet 含首尾空白: %r" % (where, value))
    if "\\" in value or value.startswith("/"):
        raise StoryExportError("%s: sheet 路径非法: %r" % (where, value))
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise StoryExportError("%s: sheet 含控制字符: %r" % (where, value))
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise StoryExportError("%s: sheet 路径段非法: %r" % (where, value))
    if "." in parts[-1]:
        raise StoryExportError("%s: sheet 不得带扩展名: %r" % (where, value))
    return value


def _validate_manifest_obj(obj: Any, where: str) -> Dict[str, Any]:
    if not isinstance(obj, dict) or set(obj.keys()) != {
        "schema",
        "release",
        "version",
    }:
        raise StoryExportError(
            "%s: manifest 必须且只能包含 schema/release/version" % where
        )
    schema = obj.get("schema")
    if not _is_int(schema) or schema != SCHEMA:
        raise StoryExportError("%s: manifest.schema 必须为 %d" % (where, SCHEMA))
    release = obj.get("release")
    if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
        raise StoryExportError(
            "%s: manifest.release 必须匹配 [A-Za-z0-9_-]+" % where
        )
    raw_version = obj.get("version")
    version = validate_version(raw_version)
    if version != raw_version:
        raise StoryExportError("%s: manifest.version 不能含首尾空白" % where)
    return {"schema": SCHEMA, "release": release, "version": version}


def _load_manifest_file(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    if not path.is_file():
        raise StoryExportError("manifest 路径不是文件: %s" % path)
    text = _read_text_limited(path, MAX_MANIFEST_BYTES, str(path))
    obj = _loads_strict(text, str(path))
    return _validate_manifest_obj(obj, str(path))


def _validate_state_obj(obj: Any, where: str) -> Dict[str, Any]:
    if not isinstance(obj, dict) or set(obj.keys()) != {
        "schema",
        "current",
        "releases",
        "history",
    }:
        raise StoryExportError(
            "%s: 状态文件必须且只能包含 schema/current/releases/history" % where
        )
    schema = obj.get("schema")
    if not _is_int(schema) or schema != SCHEMA:
        raise StoryExportError("%s: 状态文件 schema 必须为 %d" % (where, SCHEMA))
    current = obj.get("current")
    if current is not None and (
        not isinstance(current, str) or not RELEASE_RE.fullmatch(current)
    ):
        raise StoryExportError("%s: 状态文件 current 非法" % where)
    raw_releases = obj.get("releases")
    if not isinstance(raw_releases, dict):
        raise StoryExportError("%s: 状态文件 releases 必须是对象" % where)
    releases: Dict[str, Dict[str, Any]] = {}
    for release, meta in raw_releases.items():
        if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
            raise StoryExportError("%s: releases 含非法 release 名" % where)
        if not isinstance(meta, dict):
            raise StoryExportError("%s: releases[%s] 必须是对象" % (where, release))
        version = validate_version(meta.get("version"))
        digest = meta.get("digest")
        if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
            raise StoryExportError("%s: releases[%s].digest 非法" % (where, release))
        clean_meta = copy.deepcopy(meta)
        clean_meta["version"] = version
        releases[release] = clean_meta
    history = obj.get("history")
    if not isinstance(history, list):
        raise StoryExportError("%s: 状态文件 history 必须是数组" % where)
    seen = set()
    for release in history:
        if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
            raise StoryExportError("%s: history 含非法 release 名" % where)
        if release not in releases:
            raise StoryExportError("%s: history 引用了未知 release: %s" % (where, release))
        if release in seen:
            raise StoryExportError("%s: history 含重复 release: %s" % (where, release))
        seen.add(release)
    if current is not None and current not in releases:
        raise StoryExportError("%s: current 不在 releases 中" % where)
    return {
        "schema": SCHEMA,
        "current": current,
        "releases": releases,
        "history": list(history),
    }


def _load_state_file(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    if not path.is_file():
        raise StoryExportError("状态文件路径不是文件: %s" % path)
    text = _read_text_limited(path, MAX_STATE_BYTES, str(path))
    obj = _loads_strict(text, str(path))
    return _validate_state_obj(obj, str(path))


def parse_qrd_file(path: Path, expected_id: Optional[int] = None) -> List[Any]:
    """安全读取 ``QRD(id,[...]);`` 文件：只接受字面量 JSON，不执行 JS。"""
    text = _read_text_limited(path, MAX_QRD_BYTES, path.name)
    match = QRD_WRAPPER_RE.match(text)
    if not match:
        raise StoryExportError(
            "%s: 不符合字面量 QRD(id,[...]); 格式（拒绝执行 JS）" % path.name
        )
    qrd_id = int(match.group(1))
    if expected_id is not None and qrd_id != expected_id:
        raise StoryExportError(
            "%s: QRD 编号 %d 与索引 %d 不一致" % (path.name, qrd_id, expected_id)
        )
    payload = _loads_strict(match.group(2), "%s QRD 负载" % path.name)
    if not isinstance(payload, list):
        raise StoryExportError("%s: QRD 负载必须是数组" % path.name)
    return payload


def load_source_index(source_dir: Any) -> SourceIndex:
    source = Path(source_dir)
    if not source.exists():
        raise StoryExportError("源目录不存在: %s" % source)
    if not source.is_dir():
        raise StoryExportError("源路径不是目录: %s" % source)
    index_path = source / "index.json"
    if not index_path.is_file():
        raise StoryExportError("缺少索引文件: %s" % index_path)
    index_obj = _loads_strict(
        _read_text_limited(index_path, MAX_INDEX_BYTES, str(index_path)),
        str(index_path),
    )
    if not isinstance(index_obj, dict):
        raise StoryExportError("%s: 索引必须是对象" % index_path)
    chapters_raw = index_obj.get("chapters")
    groups_raw = index_obj.get("groups")
    if not isinstance(chapters_raw, list):
        raise StoryExportError("%s: chapters 必须是数组" % index_path)
    if not isinstance(groups_raw, list):
        raise StoryExportError("%s: groups 必须是数组" % index_path)

    entries: List[SourceChapter] = []
    seen_ids: Dict[int, str] = {}
    seen_files: Dict[str, int] = {}

    for is_category, raw_list, label in (
        (False, chapters_raw, "chapters"),
        (True, groups_raw, "groups"),
    ):
        for pos, raw in enumerate(raw_list):
            where = "%s:%s[%d]" % (index_path, label, pos)
            if not isinstance(raw, dict):
                raise StoryExportError("%s: 条目必须是对象" % where)
            chapter_id = raw.get("id")
            if not _is_int(chapter_id) or chapter_id <= 0:
                raise StoryExportError("%s: id 必须是正整数" % where)
            if chapter_id in seen_ids:
                raise StoryExportError(
                    "%s: 章节 id 重复: %d" % (where, chapter_id)
                )
            title = raw.get("title")
            if not isinstance(title, str) or not title.strip():
                raise StoryExportError("%s: title 必须是非空字符串" % where)
            file_key = "sid" if is_category else "file"
            raw_file = raw.get(file_key)
            if not isinstance(raw_file, str) or not raw_file:
                raise StoryExportError(
                    "%s: 缺少 %s 字段" % (where, file_key)
                )
            if "/" in raw_file or "\\" in raw_file or raw_file in (".", ".."):
                raise StoryExportError("%s: 文件名非法: %r" % (where, raw_file))
            file_name = raw_file if raw_file.endswith(".js") else raw_file + ".js"
            if not QRD_FILE_RE.fullmatch(file_name):
                raise StoryExportError("%s: 文件名非法: %r" % (where, file_name))
            if is_category and not file_name.startswith("x"):
                raise StoryExportError("%s: 分类篇文件名应以 x 开头" % where)
            if not is_category and not file_name.startswith("c"):
                raise StoryExportError("%s: 主线章节文件名应以 c 开头" % where)
            if file_name in seen_files:
                raise StoryExportError(
                    "%s: 文件被多个章节引用: %s" % (where, file_name)
                )
            expected_quests = raw.get("quests")
            if expected_quests is not None and (
                not _is_int(expected_quests) or expected_quests < 0
            ):
                raise StoryExportError("%s: quests 计数非法" % where)
            expected_beats = raw.get("beats")
            if expected_beats is not None and (
                not _is_int(expected_beats) or expected_beats < 0
            ):
                raise StoryExportError("%s: beats 计数非法" % where)
            seen_ids[chapter_id] = where
            seen_files[file_name] = chapter_id
            entries.append(
                SourceChapter(
                    id=chapter_id,
                    title=title,
                    file=file_name,
                    is_category=is_category,
                    expected_quests=expected_quests,
                    expected_beats=expected_beats,
                )
            )

    expected_files = {entry.file for entry in entries}
    present_files = set()
    try:
        for path in source.iterdir():
            if path.is_file() and QRD_FILE_RE.fullmatch(path.name):
                present_files.add(path.name)
    except OSError as exc:
        raise StoryExportError("无法扫描源目录 %s: %s" % (source, exc)) from exc
    missing = sorted(expected_files - present_files)
    extra = sorted(present_files - expected_files)
    if missing:
        raise StoryExportError(
            "索引引用的 QRD 文件缺失: %s" % ", ".join(missing[:8])
        )
    if extra:
        raise StoryExportError(
            "源目录存在索引未引用的 QRD 文件: %s" % ", ".join(extra[:8])
        )

    if "n_chapters" in index_obj:
        val = index_obj["n_chapters"]
        if not _is_int(val) or val != len(chapters_raw):
            raise StoryExportError("index.json: n_chapters 与 chapters 数量不一致")
    if "n_groups" in index_obj:
        val = index_obj["n_groups"]
        if not _is_int(val) or val != len(groups_raw):
            raise StoryExportError("index.json: n_groups 与 groups 数量不一致")
    n_quests = index_obj.get("n_quests")
    if n_quests is not None and (not _is_int(n_quests) or n_quests < 0):
        raise StoryExportError("index.json: n_quests 非法")
    n_chars = index_obj.get("n_chars")
    if n_chars is not None and (not _is_int(n_chars) or n_chars < 0):
        raise StoryExportError("index.json: n_chars 非法")
    return SourceIndex(chapters=tuple(entries), n_quests=n_quests, n_chars=n_chars)


def normalize_quest(raw: Any, where: str) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise StoryExportError("%s: 任务条目必须是对象" % where)
    quest_id = raw.get("q")
    if not _is_int(quest_id) or quest_id <= 0:
        raise StoryExportError("%s: q 必须是正整数" % where)
    name = raw.get("name")
    if not isinstance(name, str):
        raise StoryExportError("%s: name 必须是字符串" % where)
    sheet = normalize_sheet(raw.get("sheet"), "%s.sheet" % where)
    raw_beats = raw.get("beats")
    if not isinstance(raw_beats, list):
        raise StoryExportError("%s: beats 必须是数组" % where)
    beats: List[Dict[str, Any]] = []
    for bi, raw_beat in enumerate(raw_beats):
        bwhere = "%s.beats[%d]" % (where, bi)
        if not isinstance(raw_beat, list) or len(raw_beat) < 4:
            raise StoryExportError(
                "%s: beat 必须是长度至少为 4 的数组" % bwhere
            )
        kind, tag, speaker, text = (
            raw_beat[0],
            raw_beat[1],
            raw_beat[2],
            raw_beat[3],
        )
        if not _is_int(kind) or kind < 0:
            raise StoryExportError("%s: kind 必须是非负整数" % bwhere)
        if (
            not isinstance(tag, str)
            or not isinstance(speaker, str)
            or not isinstance(text, str)
        ):
            raise StoryExportError(
                "%s: tag/speaker/text 必须是字符串" % bwhere
            )
        # 统一契约只保留 kind/speaker/text：tag(b[1]) 及后续 place/cuts 等字段丢弃。
        beats.append({"kind": kind, "speaker": speaker, "text": text})
    return {
        "id": quest_id,
        "name": name,
        "sheet": sheet,
        "beats": beats,
    }


def _build_staging(
    source_dir: Path, source_index: SourceIndex, staging_dir: Path
) -> BuildInfo:
    quests_dir = staging_dir / QUESTS_DIRNAME
    quests_dir.mkdir()
    try:
        os.chmod(str(quests_dir), 0o755)
    except OSError:
        pass

    seen_ids: Dict[int, str] = {}
    seen_sheets: Dict[str, int] = {}
    quest_ids: List[int] = []
    kind_counts: Counter = Counter()
    total_beats = 0
    total_chars = 0
    empty_names = 0
    catalog_chapters: List[Dict[str, Any]] = []
    main_chapters = 0

    for entry in source_index.chapters:
        qpath = source_dir / entry.file
        raw_quests = parse_qrd_file(qpath, entry.id)
        if entry.expected_quests is not None and len(raw_quests) != entry.expected_quests:
            raise StoryExportError(
                "%s: 任务数 %d 与索引 %d 不一致"
                % (entry.file, len(raw_quests), entry.expected_quests)
            )
        chapter_quests: List[Dict[str, Any]] = []
        chapter_beats = 0
        for qi, raw_quest in enumerate(raw_quests):
            where = "%s[%d]" % (entry.file, qi)
            quest = normalize_quest(raw_quest, where)
            quest_id = quest["id"]
            if quest_id in seen_ids:
                raise StoryExportError(
                    "任务 id 重复: %d (%s / %s)"
                    % (quest_id, seen_ids[quest_id], entry.file)
                )
            sheet = quest["sheet"]
            if sheet in seen_sheets:
                raise StoryExportError(
                    "sheet 重复: %s (#%d / #%d)"
                    % (sheet, seen_sheets[sheet], quest_id)
                )
            seen_ids[quest_id] = entry.file
            seen_sheets[sheet] = quest_id
            quest_ids.append(quest_id)

            payload = {
                "id": quest_id,
                "name": quest["name"],
                "beats": quest["beats"],
            }
            try:
                (quests_dir / ("%d.json" % quest_id)).write_bytes(
                    _dump_json_bytes(payload)
                )
            except OSError as exc:
                raise StoryExportError(
                    "写入任务 %d 失败: %s" % (quest_id, exc)
                ) from exc

            chapter_quests.append(
                {"id": quest_id, "name": quest["name"], "sheet": sheet}
            )
            if not quest["name"]:
                empty_names += 1
            nbeats = len(quest["beats"])
            chapter_beats += nbeats
            total_beats += nbeats
            for beat in quest["beats"]:
                kind_counts[beat["kind"]] += 1
                total_chars += len(beat["text"])

        if entry.expected_beats is not None and chapter_beats != entry.expected_beats:
            raise StoryExportError(
                "%s: beat 数 %d 与索引 %d 不一致"
                % (entry.file, chapter_beats, entry.expected_beats)
            )
        if not entry.is_category:
            main_chapters += 1
        catalog_chapters.append(
            {"id": entry.id, "title": entry.title, "quests": chapter_quests}
        )

    if source_index.n_quests is not None and len(quest_ids) != source_index.n_quests:
        raise StoryExportError(
            "任务总数 %d 与 index.json n_quests %d 不一致"
            % (len(quest_ids), source_index.n_quests)
        )
    if source_index.n_chars is not None and total_chars != source_index.n_chars:
        raise StoryExportError(
            "text 总字数 %d 与 index.json n_chars %d 不一致"
            % (total_chars, source_index.n_chars)
        )

    catalog = {"chapters": catalog_chapters}
    try:
        (staging_dir / CATALOG_NAME).write_bytes(_dump_json_bytes(catalog))
    except OSError as exc:
        raise StoryExportError("写入 catalog.json 失败: %s" % exc) from exc

    return BuildInfo(
        chapters=len(catalog_chapters),
        main_chapters=main_chapters,
        category_chapters=len(catalog_chapters) - main_chapters,
        quests=len(quest_ids),
        beats=total_beats,
        chars=total_chars,
        empty_names=empty_names,
        kind_counts={int(k): int(v) for k, v in sorted(kind_counts.items())},
    )


def _compute_release_digest(
    release_dir: Path, version: str, quest_ids: Iterable[int]
) -> str:
    digest = hashlib.sha256()
    digest.update(b"ffxiv-story-release-v1\n")
    digest.update(
        ("schema=%d\nversion=%s\n" % (SCHEMA, version)).encode("utf-8")
    )
    catalog_bytes = (release_dir / CATALOG_NAME).read_bytes()
    digest.update(("catalog=%d\n" % len(catalog_bytes)).encode("ascii"))
    digest.update(catalog_bytes)
    digest.update(b"\n")
    quests_dir = release_dir / QUESTS_DIRNAME
    for quest_id in sorted(quest_ids):
        data = (quests_dir / ("%d.json" % quest_id)).read_bytes()
        digest.update(
            ("quest=%d:%d\n" % (quest_id, len(data))).encode("ascii")
        )
        digest.update(data)
        digest.update(b"\n")
    return digest.hexdigest()


def verify_release_directory(
    release_dir: Any,
    *,
    expected_version: Optional[str] = None,
    expected_digest: Optional[str] = None,
    release_name: Optional[str] = None,
) -> Dict[str, Any]:
    rd = Path(release_dir)
    if not rd.is_dir():
        raise StoryExportError("发布目录不存在: %s" % rd)
    try:
        root_names = {path.name for path in rd.iterdir()}
    except OSError as exc:
        raise StoryExportError("无法读取发布目录 %s: %s" % (rd, exc)) from exc
    if root_names != {CATALOG_NAME, QUESTS_DIRNAME}:
        raise StoryExportError(
            "发布目录 %s 内容不符合契约: %s" % (rd, sorted(root_names))
        )

    catalog_path = rd / CATALOG_NAME
    catalog_obj = _loads_strict(
        _read_text_limited(catalog_path, MAX_CATALOG_BYTES, str(catalog_path)),
        str(catalog_path),
    )
    if not isinstance(catalog_obj, dict) or set(catalog_obj.keys()) != {"chapters"}:
        raise StoryExportError(
            "%s: catalog 必须且只能包含 chapters" % catalog_path
        )
    chapters = catalog_obj.get("chapters")
    if not isinstance(chapters, list):
        raise StoryExportError("%s: chapters 必须是数组" % catalog_path)

    seen_chapter_ids = set()
    seen_quest_ids: Dict[int, str] = {}
    seen_sheets: Dict[str, int] = {}
    catalog_quests: List[Tuple[int, str, str]] = []
    empty_names = 0
    for ci, chapter in enumerate(chapters):
        cwhere = "%s chapters[%d]" % (catalog_path, ci)
        if not isinstance(chapter, dict) or set(chapter.keys()) != {
            "id",
            "title",
            "quests",
        }:
            raise StoryExportError(
                "%s: 章节必须且只能包含 id/title/quests" % cwhere
            )
        chapter_id = chapter.get("id")
        if not _is_int(chapter_id) or chapter_id <= 0:
            raise StoryExportError("%s: id 必须是正整数" % cwhere)
        if chapter_id in seen_chapter_ids:
            raise StoryExportError("%s: 章节 id 重复: %d" % (cwhere, chapter_id))
        seen_chapter_ids.add(chapter_id)
        title = chapter.get("title")
        if not isinstance(title, str) or not title.strip():
            raise StoryExportError("%s: title 必须是非空字符串" % cwhere)
        quests = chapter.get("quests")
        if not isinstance(quests, list):
            raise StoryExportError("%s: quests 必须是数组" % cwhere)
        for qi, quest in enumerate(quests):
            qwhere = "%s.quests[%d]" % (cwhere, qi)
            if not isinstance(quest, dict) or set(quest.keys()) != {
                "id",
                "name",
                "sheet",
            }:
                raise StoryExportError(
                    "%s: 任务条目必须且只能包含 id/name/sheet" % qwhere
                )
            quest_id = quest.get("id")
            if not _is_int(quest_id) or quest_id <= 0:
                raise StoryExportError("%s: id 必须是正整数" % qwhere)
            if quest_id in seen_quest_ids:
                raise StoryExportError("%s: 任务 id 重复: %d" % (qwhere, quest_id))
            name = quest.get("name")
            if not isinstance(name, str):
                raise StoryExportError("%s: name 必须是字符串" % qwhere)
            sheet = _validate_exported_sheet(quest.get("sheet"), "%s.sheet" % qwhere)
            if sheet in seen_sheets:
                raise StoryExportError(
                    "%s: sheet 重复: %s (#%d / #%d)"
                    % (qwhere, sheet, seen_sheets[sheet], quest_id)
                )
            seen_quest_ids[quest_id] = name
            seen_sheets[sheet] = quest_id
            catalog_quests.append((quest_id, name, sheet))
            if not name:
                empty_names += 1

    quests_dir = rd / QUESTS_DIRNAME
    if not quests_dir.is_dir():
        raise StoryExportError("%s: 缺少 quests 目录" % rd)
    expected_names = {"%d.json" % quest_id for quest_id in seen_quest_ids}
    actual_names = set()
    try:
        for path in quests_dir.iterdir():
            if not path.is_file() or path.name in actual_names:
                raise StoryExportError(
                    "%s: quests 目录存在非法条目: %s" % (quests_dir, path.name)
                )
            actual_names.add(path.name)
    except OSError as exc:
        raise StoryExportError("无法读取 %s: %s" % (quests_dir, exc)) from exc
    missing = sorted(expected_names - actual_names)
    extra = sorted(actual_names - expected_names)
    if missing or extra:
        raise StoryExportError(
            "%s: 任务文件与 catalog 不一致（缺失 %d，多余 %d）"
            % (quests_dir, len(missing), len(extra))
        )

    kind_counts: Counter = Counter()
    total_beats = 0
    total_chars = 0
    total_quest_bytes = 0
    for quest_id, catalog_name, _sheet in catalog_quests:
        qpath = quests_dir / ("%d.json" % quest_id)
        try:
            total_quest_bytes += qpath.stat().st_size
        except OSError as exc:
            raise StoryExportError("无法读取 %s: %s" % (qpath, exc)) from exc
        quest_obj = _loads_strict(
            _read_text_limited(qpath, MAX_QUEST_BYTES, str(qpath)),
            str(qpath),
        )
        if not isinstance(quest_obj, dict) or set(quest_obj.keys()) != {
            "id",
            "name",
            "beats",
        }:
            raise StoryExportError(
                "%s: 任务文件必须且只能包含 id/name/beats" % qpath
            )
        file_id = quest_obj.get("id")
        if not _is_int(file_id) or file_id != quest_id:
            raise StoryExportError("%s: id 与 catalog 不一致" % qpath)
        if quest_obj.get("name") != catalog_name:
            raise StoryExportError("%s: name 与 catalog 不一致" % qpath)
        beats = quest_obj.get("beats")
        if not isinstance(beats, list):
            raise StoryExportError("%s: beats 必须是数组" % qpath)
        for bi, beat in enumerate(beats):
            bwhere = "%s beats[%d]" % (qpath, bi)
            if not isinstance(beat, dict) or set(beat.keys()) != {
                "kind",
                "speaker",
                "text",
            }:
                raise StoryExportError(
                    "%s: beat 必须且只能包含 kind/speaker/text" % bwhere
                )
            kind = beat.get("kind")
            if not _is_int(kind) or kind < 0:
                raise StoryExportError("%s: kind 必须是非负整数" % bwhere)
            speaker = beat.get("speaker")
            text = beat.get("text")
            if not isinstance(speaker, str) or not isinstance(text, str):
                raise StoryExportError(
                    "%s: speaker/text 必须是字符串" % bwhere
                )
            kind_counts[kind] += 1
            total_beats += 1
            total_chars += len(text)

    digest: Optional[str] = None
    version: Optional[str] = None
    if expected_version is not None:
        version = validate_version(expected_version)
        digest = _compute_release_digest(
            rd, version, (quest_id for quest_id, _name, _sheet in catalog_quests)
        )
        if expected_digest is not None and digest != expected_digest:
            raise StoryExportError(
                "发布 %s 内容摘要不匹配（期望 %s…，实际 %s…）"
                % (rd.name, expected_digest[:12], digest[:12])
            )
        if release_name is not None and make_release(version, digest) != release_name:
            raise StoryExportError(
                "发布目录名 %s 与内容指纹不一致（应为 %s）"
                % (release_name, make_release(version, digest))
            )
    elif expected_digest is not None or release_name is not None:
        raise StoryExportError("校验发布摘要需要提供版本")

    try:
        catalog_size = catalog_path.stat().st_size
    except OSError as exc:
        raise StoryExportError("无法读取 %s: %s" % (catalog_path, exc)) from exc
    main_chapters = sum(
        1 for chapter in chapters if chapter["id"] < CATEGORY_ID_FLOOR
    )
    return {
        "release": release_name,
        "version": version,
        "digest": digest,
        "chapters": len(chapters),
        "main_chapters": main_chapters,
        "category_chapters": len(chapters) - main_chapters,
        "quests": len(catalog_quests),
        "beats": total_beats,
        "chars": total_chars,
        "empty_names": empty_names,
        "beat_kinds": {str(k): int(v) for k, v in sorted(kind_counts.items())},
        "files": 1 + len(catalog_quests),
        "bytes": catalog_size + total_quest_bytes,
    }


def _release_meta(
    summary: Dict[str, Any], version: str, digest: str, created_at: str
) -> Dict[str, Any]:
    return {
        "version": version,
        "digest": digest,
        "created_at": created_at,
        "chapters": summary["chapters"],
        "main_chapters": summary["main_chapters"],
        "category_chapters": summary["category_chapters"],
        "quests": summary["quests"],
        "beats": summary["beats"],
        "chars": summary["chars"],
        "empty_names": summary.get("empty_names", 0),
        "files": summary["files"],
        "bytes": summary["bytes"],
        "beat_kinds": summary["beat_kinds"],
    }


def _history_after_export(
    history: List[str], current: Optional[str], release: str
) -> List[str]:
    """计算激活 ``release`` 后的历史时间线。

    - 重复导入当前版本不改变历史。
    - 从较早的 ``current``（回滚后）重新导出新版本时，表示回滚前经过的
      后续历史分支被放弃：先截到 ``current``，再追加 ``release``。
    - 被放弃的 release 目录与状态元数据仍保留，之后可用 ``--to`` 显式选择。
    """
    if current == release and release in history:
        return list(history)
    if current is not None and current in history:
        base = history[: history.index(current) + 1]
    else:
        base = list(history)
    return [name for name in base if name != release] + [release]


def _reconcile_state_with_manifest(
    out_dir: Path,
    state: Dict[str, Any],
    manifest: Optional[Dict[str, Any]],
) -> None:
    if manifest is None:
        state["current"] = None
        return
    release = manifest["release"]
    if release not in state["releases"]:
        release_dir = out_dir / release
        if release_dir.is_dir():
            try:
                summary = verify_release_directory(
                    release_dir,
                    expected_version=manifest["version"],
                    release_name=release,
                )
            except StoryExportError:
                summary = None
            if summary is not None and isinstance(summary["digest"], str):
                state["releases"][release] = _release_meta(
                    summary,
                    manifest["version"],
                    summary["digest"],
                    _now_iso(),
                )
    if release in state["releases"]:
        if release not in state["history"]:
            state["history"].append(release)
        state["current"] = release
    else:
        state["current"] = None


def _public_release_summary(
    summary: Dict[str, Any], release: str, version: str, digest: str
) -> Dict[str, Any]:
    return {
        "release": release,
        "version": version,
        "digest": digest,
        "chapters": summary["chapters"],
        "main_chapters": summary["main_chapters"],
        "category_chapters": summary["category_chapters"],
        "quests": summary["quests"],
        "beats": summary["beats"],
        "chars": summary["chars"],
        "empty_names": summary.get("empty_names", 0),
        "beat_kinds": summary["beat_kinds"],
        "files": summary["files"],
        "bytes": summary["bytes"],
    }


def export_story(source_dir: Any, out_dir: Any, version: Any) -> Dict[str, Any]:
    clean_version = validate_version(version)
    source = Path(source_dir)
    out = Path(out_dir)
    source_index = load_source_index(source)
    if out.exists() and not out.is_dir():
        raise StoryExportError("输出路径不是目录: %s" % out)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoryExportError("无法创建输出目录 %s: %s" % (out, exc)) from exc

    with _output_lock(out):
        manifest_path = out / MANIFEST_NAME
        state_path = out / STATE_NAME
        old_manifest = _load_manifest_file(manifest_path)
        old_release = old_manifest["release"] if old_manifest is not None else None
        loaded_state = _load_state_file(state_path)
        previous_state_bytes = (
            state_path.read_bytes() if loaded_state is not None else None
        )
        if loaded_state is not None:
            state = copy.deepcopy(loaded_state)
        else:
            state = {
                "schema": SCHEMA,
                "current": None,
                "releases": {},
                "history": [],
            }
        state_before = copy.deepcopy(state)
        _reconcile_state_with_manifest(out, state, old_manifest)

        staging: Optional[Path] = Path(
            tempfile.mkdtemp(prefix=".staging-", dir=str(out))
        )
        try:
            try:
                os.chmod(str(staging), 0o755)
            except OSError:
                pass
            build = _build_staging(source, source_index, staging)
            staged_summary = verify_release_directory(
                staging, expected_version=clean_version
            )
            digest = staged_summary["digest"]
            if not isinstance(digest, str):
                raise StoryExportError("内部错误: 缺少内容摘要")
            release = make_release(clean_version, digest)
            release_dir = out / release
            reused = False
            repaired = False
            summary: Optional[Dict[str, Any]] = None

            if release_dir.exists():
                if not release_dir.is_dir():
                    raise StoryExportError(
                        "发布路径被非目录占用: %s" % release_dir
                    )
                try:
                    summary = verify_release_directory(
                        release_dir,
                        expected_version=clean_version,
                        expected_digest=digest,
                        release_name=release,
                    )
                    reused = True
                except StoryExportError:
                    quarantine = (
                        out
                        / (".corrupt-%s-%d-%d" % (release, os.getpid(), time.time_ns()))
                    )
                    os.replace(str(release_dir), str(quarantine))
                    try:
                        os.replace(str(staging), str(release_dir))
                    except BaseException:
                        if not release_dir.exists() and quarantine.exists():
                            try:
                                os.replace(str(quarantine), str(release_dir))
                            except OSError:
                                pass
                        raise
                    staging = None
                    repaired = True
                    summary = staged_summary
                    try:
                        if quarantine.is_dir():
                            shutil.rmtree(quarantine, ignore_errors=True)
                        else:
                            quarantine.unlink()
                    except OSError:
                        pass
                else:
                    shutil.rmtree(staging, ignore_errors=True)
                    staging = None
            else:
                os.replace(str(staging), str(release_dir))
                staging = None
                summary = staged_summary

            if summary is None:
                raise StoryExportError("内部错误: 缺少发布摘要")
            summary = dict(summary)
            summary["release"] = release
            summary["version"] = clean_version
            summary["digest"] = digest
            # 使用索引里的章节分类信息，避免仅按 id 推断。
            summary["chapters"] = build.chapters
            summary["main_chapters"] = build.main_chapters
            summary["category_chapters"] = build.category_chapters
            summary["empty_names"] = build.empty_names

            desired_manifest = {
                "schema": SCHEMA,
                "release": release,
                "version": clean_version,
            }
            manifest_changed = old_manifest != desired_manifest
            new_state = copy.deepcopy(state)
            now = _now_iso()
            existing_meta = new_state["releases"].get(release)
            created_at = now
            if isinstance(existing_meta, dict) and isinstance(
                existing_meta.get("created_at"), str
            ):
                created_at = existing_meta["created_at"]
            new_state["releases"][release] = _release_meta(
                summary, clean_version, digest, created_at
            )
            history = _history_after_export(
                list(new_state["history"]), state["current"], release
            )
            new_state["history"] = history
            new_state["current"] = release
            _write_state_and_manifest(
                state_path,
                previous_state_bytes,
                new_state,
                new_state != state_before,
                manifest_path,
                desired_manifest,
                manifest_changed,
            )

            result = {
                "ok": True,
                "action": "export",
                "out": str(out.resolve()),
                "manifest": str(manifest_path.resolve()),
                "release_dir": str(release_dir.resolve()),
                "catalog": str((release_dir / CATALOG_NAME).resolve()),
                "quests_dir": str((release_dir / QUESTS_DIRNAME).resolve()),
            }
            result.update(
                _public_release_summary(summary, release, clean_version, digest)
            )
            result.update(
                {
                    "reused": reused,
                    "repaired": repaired,
                    "manifest_changed": manifest_changed,
                    "previous_release": old_release,
                    "state": str(state_path.resolve()),
                }
            )
            return result
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)


def rollback_story(out_dir: Any, to_release: Optional[str] = None) -> Dict[str, Any]:
    out = Path(out_dir)
    if not out.is_dir():
        raise StoryExportError("输出目录不存在: %s" % out)
    with _output_lock(out):
        manifest_path = out / MANIFEST_NAME
        state_path = out / STATE_NAME
        manifest = _load_manifest_file(manifest_path)
        if manifest is None:
            raise StoryExportError("缺少 manifest，无法回滚: %s" % manifest_path)
        loaded_state = _load_state_file(state_path)
        previous_state_bytes = (
            state_path.read_bytes() if loaded_state is not None else None
        )
        if loaded_state is not None:
            state = copy.deepcopy(loaded_state)
            state_before: Optional[Dict[str, Any]] = copy.deepcopy(loaded_state)
        else:
            state = {
                "schema": SCHEMA,
                "current": manifest["release"],
                "releases": {},
                "history": [],
            }
            state_before = None
        current = manifest["release"]
        if current not in state["releases"]:
            current_dir = out / current
            if current_dir.is_dir():
                try:
                    current_summary = verify_release_directory(
                        current_dir,
                        expected_version=manifest["version"],
                        release_name=current,
                    )
                except StoryExportError:
                    current_summary = None
                if current_summary is not None and isinstance(
                    current_summary["digest"], str
                ):
                    state["releases"][current] = _release_meta(
                        current_summary,
                        manifest["version"],
                        current_summary["digest"],
                        _now_iso(),
                    )
        history = list(state["history"])
        if current in state["releases"] and current not in history:
            history.append(current)

        if to_release is not None:
            if not isinstance(to_release, str) or not RELEASE_RE.fullmatch(to_release):
                raise StoryExportError("非法 release 名: %r" % (to_release,))
            target = to_release
            if target not in state["releases"]:
                raise StoryExportError("未知的回滚目标 release: %s" % target)
            if target not in history:
                # 显式选择已保留但不在当前时间线里的 release：记录为最新一次
                # 激活（放弃当前版本之后的旧分支，但不删除其 release），
                # 之后默认回滚会回到切换前的当前版本。
                if current in history:
                    history = history[: history.index(current) + 1]
                history.append(target)
        else:
            if current not in history:
                raise StoryExportError(
                    "当前版本 %s 不在历史记录中，无法自动回滚；可用 --to 指定目标"
                    % current
                )
            index = history.index(current)
            if index == 0:
                raise StoryExportError("没有更早的可回滚版本")
            target = history[index - 1]

        meta = state["releases"][target]
        target_version = validate_version(meta.get("version"))
        target_digest = meta.get("digest")
        if not isinstance(target_digest, str) or not DIGEST_RE.fullmatch(target_digest):
            raise StoryExportError("状态记录中的摘要非法: %s" % target)
        target_summary = verify_release_directory(
            out / target,
            expected_version=target_version,
            expected_digest=target_digest,
            release_name=target,
        )
        desired_manifest = {
            "schema": SCHEMA,
            "release": target,
            "version": target_version,
        }
        changed = desired_manifest != manifest
        new_state = copy.deepcopy(state)
        new_state["history"] = history
        new_state["current"] = target
        _write_state_and_manifest(
            state_path,
            previous_state_bytes,
            new_state,
            new_state != state_before,
            manifest_path,
            desired_manifest,
            changed,
        )

        return {
            "ok": True,
            "action": "rollback",
            "out": str(out.resolve()),
            "manifest": str(manifest_path.resolve()),
            "from": current,
            "to": target,
            "release": target,
            "version": target_version,
            "digest": target_summary["digest"],
            "manifest_changed": changed,
            "history": history,
            "releases_retained": sorted(state["releases"].keys()),
            "chapters": target_summary["chapters"],
            "main_chapters": target_summary["main_chapters"],
            "category_chapters": target_summary["category_chapters"],
            "quests": target_summary["quests"],
            "beats": target_summary["beats"],
            "chars": target_summary["chars"],
        }


def verify_story(out_dir: Any, release: Optional[str] = None) -> Dict[str, Any]:
    out = Path(out_dir)
    if not out.is_dir():
        raise StoryExportError("输出目录不存在: %s" % out)
    manifest_path = out / MANIFEST_NAME
    manifest = _load_manifest_file(manifest_path)
    if manifest is None:
        raise StoryExportError("缺少 manifest: %s" % manifest_path)
    state = _load_state_file(out / STATE_NAME)

    if release is not None:
        if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
            raise StoryExportError("非法 release 名: %r" % (release,))
        target = release
        if state is not None and target in state["releases"]:
            meta = state["releases"][target]
            version = validate_version(meta.get("version"))
            expected_digest = meta.get("digest")
            if not isinstance(expected_digest, str) or not DIGEST_RE.fullmatch(
                expected_digest
            ):
                raise StoryExportError("状态记录中的摘要非法: %s" % target)
            summary = verify_release_directory(
                out / target,
                expected_version=version,
                expected_digest=expected_digest,
                release_name=target,
            )
        elif target == manifest["release"]:
            version = manifest["version"]
            summary = verify_release_directory(
                out / target,
                expected_version=version,
                release_name=target,
            )
        else:
            raise StoryExportError(
                "无法确定发布 %s 的版本（状态文件缺少记录且不是当前 manifest 版本）"
                % target
            )
    else:
        target = manifest["release"]
        version = manifest["version"]
        if state is not None and state["current"] != target:
            raise StoryExportError(
                "状态文件当前版本 %s 与 manifest %s 不一致"
                % (state["current"], target)
            )
        meta = state["releases"].get(target) if state is not None else None
        expected_digest = None
        if meta is not None:
            expected_digest = meta.get("digest")
            if not isinstance(expected_digest, str) or not DIGEST_RE.fullmatch(
                expected_digest
            ):
                raise StoryExportError("状态记录中的摘要非法: %s" % target)
            if meta.get("version") != version:
                raise StoryExportError("状态文件版本与 manifest 不一致")
        summary = verify_release_directory(
            out / target,
            expected_version=version,
            expected_digest=expected_digest,
            release_name=target,
        )

    result = {
        "ok": True,
        "action": "verify",
        "out": str(out.resolve()),
        "manifest": str(manifest_path.resolve()),
        "release": target,
        "version": summary["version"],
        "digest": summary["digest"],
        "manifest_points_to_release": manifest["release"] == target,
    }
    result.update(_public_release_summary(summary, target, version, summary["digest"]))
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="story_export.py",
        description="FFXIV 剧情静态包离线导出 / 校验 / 回滚（仅标准库，不执行 JS）",
    )
    sub = parser.add_subparsers(dest="command", title="子命令")

    p_export = sub.add_parser(
        "export",
        help="解析 QRD 并原子发布到输出目录（省略子命令时默认执行）",
        description="解析 rd 下的 index.json 与 QRD 文件，生成版本化 story 静态包。",
    )
    p_export.add_argument(
        "--source",
        "-s",
        default=str(DEFAULT_SOURCE),
        help="QRD 源目录（默认：同级 ffxiv-story-reader/atlas/out/viewer/data/rd）",
    )
    p_export.add_argument(
        "--out",
        "-o",
        "--output",
        dest="out",
        required=True,
        help="输出目录（作为静态包的 story/ 目录，内含 manifest.json）",
    )
    p_export.add_argument(
        "--version",
        "--source-version",
        dest="version",
        required=True,
        help="必填：来源版本，写入 manifest.version 并参与内容指纹",
    )

    p_rollback = sub.add_parser(
        "rollback",
        help="把 manifest 原子切回历史版本（保留所有发布目录）",
        description="校验目标版本完整性后原子切换 manifest，不删除任何历史发布。",
    )
    p_rollback.add_argument(
        "--out",
        "-o",
        "--output",
        dest="out",
        required=True,
        help="输出目录（静态包的 story/ 目录）",
    )
    p_rollback.add_argument(
        "--to",
        dest="to_release",
        default=None,
        help="指定目标 release（默认回滚到历史中的上一个版本）",
    )

    p_verify = sub.add_parser(
        "verify",
        help="校验 manifest 与发布目录内容/摘要",
        description="校验当前 manifest 或指定历史 release 的结构、文件与内容指纹。",
    )
    p_verify.add_argument(
        "--out",
        "-o",
        "--output",
        dest="out",
        required=True,
        help="输出目录（静态包的 story/ 目录）",
    )
    p_verify.add_argument(
        "--release",
        dest="release",
        default=None,
        help="校验指定 release（默认校验 manifest 当前版本）",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args:
        raw_args = ["export"]
    elif raw_args[0] not in ("export", "rollback", "verify", "-h", "--help"):
        # 允许省略 export 子命令：story_export.py --out ... --version ...
        raw_args = ["export"] + raw_args

    parser = build_parser()
    args = parser.parse_args(raw_args)
    try:
        if args.command == "export":
            result = export_story(args.source, args.out, args.version)
        elif args.command == "rollback":
            result = rollback_story(args.out, args.to_release)
        elif args.command == "verify":
            result = verify_story(args.out, args.release)
        else:
            parser.print_help(sys.stderr)
            return 2
    except (StoryExportError, OSError) as exc:
        print("错误: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
