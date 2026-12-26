#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FFXIV 剧情选项包离线导出器（仅标准库）。

从已发布剧情包、上游 Lua 条件产物与三语 CSV 中恢复**有明确源引用**的
YesNo/Menu 选项，输出可选的静态叠加包：

  <out>/<release>/<questId>.json
  = {"release":..., "questId":..., "lines":{"<零基beat>":["选项1","选项2"]}}

约束：
  - 只接受 conditions.json 中显式 YesNo(TEXT_Q, TEXT_A1, TEXT_A2, ...)
    或 Menu(TEXT_Q, TEXT_A1, ...) 引用；参数必须全部是可直接解析的 TEXT_ 键。
  - 题干必须与已发布任务中**唯一**一个 kind2 beat 文本精确一致；
  - 不修改旧 beat 编号/正文；只输出选项文本，不推测玩家回答或分支结果；
  - 答案已出现在正文（任意 beat）或 kind2 中的组、条件文本（含 <...> 标记）、
    占位符、重复选项、歧义引用/歧义题干/同 beat 冲突、缺失 CSV 键等一律拒绝。
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

DEFAULT_STORY = Path("/tmp/ffxiv-v2-story")
DEFAULT_READER_OUT = (
    Path(__file__).resolve().parents[2]
    / "ffxiv-story-reader"
    / "atlas"
    / "out"
)
DEFAULT_MIX = Path(__file__).resolve().parents[2] / "ffxiv-datamining-mixed"
LOCK_NAME = ".story-choices.lock"

RELEASE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
TEXT_KEY_RE = re.compile(r"^TEXT_[A-Za-z0-9_]+$")
CALL_OPEN_RE = re.compile(r"\b(YesNo|Menu)\s*\(")
PLACEHOLDER_MARKERS = ("未使用", "削除", "删除", "カット", "予定削除")


class StoryChoicesError(Exception):
    """可预期的输入/条件/CSV/输出错误。"""


def _reject_constant(token: str) -> Any:
    raise ValueError("不允许的 JSON 常量 %r" % token)


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("重复的 JSON 键 %r" % key)
        out[key] = value
    return out


def _loads_strict(text: str, where: str) -> Any:
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (ValueError, TypeError) as exc:
        raise StoryChoicesError("%s: JSON 非法: %s" % (where, exc)) from exc


def _load_json_strict(path: Path, where: Optional[str] = None) -> Any:
    label = where or str(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise StoryChoicesError("读取 %s 失败: %s" % (label, exc)) from exc
    return _loads_strict(text, label)


def _dump_json_bytes(obj: Any) -> bytes:
    return (
        json.dumps(
            obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        + "\n"
    ).encode("utf-8")


def _choice_file_bytes(
    release: str, qid: int, lines: Dict[str, List[str]]
) -> bytes:
    obj = {
        "release": release,
        "questId": qid,
        "lines": {
            k: lines[k] for k in sorted(lines, key=lambda x: int(x))
        },
    }
    return _dump_json_bytes(obj)


def _choices_digest(
    release: str, lines_by_quest: Dict[int, Dict[str, List[str]]]
) -> str:
    """与 verify/发布编排共用的确定性树摘要。

    算法：sha256("ffxiv-story-choices-v1\n" + 按 qid 升序逐文件
    name_utf8 + b"\0" + 原文件字节 + b"\0")。
    """
    h = hashlib.sha256()
    h.update(b"ffxiv-story-choices-v1\n")
    for qid in sorted(lines_by_quest):
        name = "%d.json" % qid
        raw = _choice_file_bytes(release, qid, lines_by_quest[qid])
        h.update(name.encode("utf-8") + b"\0" + raw + b"\0")
    return h.hexdigest()


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _safe_sheet(sheet: Any) -> str:
    if not isinstance(sheet, str) or not sheet:
        raise StoryChoicesError("sheet 必须是非空字符串")
    if (
        sheet.startswith("/")
        or "\\" in sheet
        or "\x00" in sheet
        or any(part in ("", ".", "..") for part in sheet.split("/"))
        or any(ord(ch) < 32 for ch in sheet)
    ):
        raise StoryChoicesError("sheet 路径不安全: %r" % (sheet,))
    return sheet


def _load_story(
    story: Path,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], str]:
    manifest_path = story / "manifest.json"
    manifest = _load_json_strict(manifest_path)
    if not isinstance(manifest, dict) or set(manifest.keys()) != {
        "schema",
        "release",
        "version",
    }:
        raise StoryChoicesError(
            "%s: manifest 字段必须且只能为 schema/release/version" % manifest_path
        )
    if manifest.get("schema") != 1:
        raise StoryChoicesError("%s: 不支持的 schema" % manifest_path)
    release = manifest.get("release")
    if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
        raise StoryChoicesError("%s: release 非法: %r" % (manifest_path, release))
    if not isinstance(manifest.get("version"), str) or not manifest["version"].strip():
        raise StoryChoicesError("%s: version 非法" % manifest_path)

    catalog_path = story / release / "catalog.json"
    catalog = _load_json_strict(catalog_path)
    if not isinstance(catalog, dict) or set(catalog.keys()) != {"chapters"}:
        raise StoryChoicesError(
            "%s: catalog 字段必须且只能为 chapters" % catalog_path
        )
    chapters = catalog.get("chapters")
    if not isinstance(chapters, list):
        raise StoryChoicesError("%s: chapters 必须是数组" % catalog_path)
    quests: List[Dict[str, Any]] = []
    seen_ids: Set[int] = set()
    for ci, chapter in enumerate(chapters):
        if not isinstance(chapter, dict) or set(chapter.keys()) != {
            "id",
            "title",
            "quests",
        }:
            raise StoryChoicesError(
                "%s: chapters[%d] 字段非法" % (catalog_path, ci)
            )
        if not _is_int(chapter.get("id")) or not isinstance(
            chapter.get("title"), str
        ):
            raise StoryChoicesError(
                "%s: chapters[%d] id/title 非法" % (catalog_path, ci)
            )
        cqs = chapter.get("quests")
        if not isinstance(cqs, list):
            raise StoryChoicesError(
                "%s: chapters[%d].quests 必须是数组" % (catalog_path, ci)
            )
        for qi, q in enumerate(cqs):
            if not isinstance(q, dict) or set(q.keys()) != {
                "id",
                "name",
                "sheet",
            }:
                raise StoryChoicesError(
                    "%s: chapters[%d].quests[%d] 字段非法"
                    % (catalog_path, ci, qi)
                )
            if not _is_int(q.get("id")) or q["id"] < 0:
                raise StoryChoicesError(
                    "%s: chapters[%d].quests[%d] id 非法"
                    % (catalog_path, ci, qi)
                )
            if not isinstance(q.get("name"), str):
                raise StoryChoicesError(
                    "%s: chapters[%d].quests[%d] name 非法"
                    % (catalog_path, ci, qi)
                )
            sheet = _safe_sheet(q.get("sheet"))
            qid = q["id"]
            if qid in seen_ids:
                raise StoryChoicesError("%s: 任务 id 重复: %d" % (catalog_path, qid))
            seen_ids.add(qid)
            quests.append(
                {"id": qid, "name": q["name"], "sheet": sheet}
            )
    return manifest, quests, release


def _load_conditions(
    reader_out: Path,
) -> Tuple[Path, Dict[str, Any]]:
    path = reader_out / "lua" / "conditions.json"
    if not path.is_file():
        raise StoryChoicesError("缺少条件源文件: %s" % path)
    try:
        with open(path, encoding="utf-8") as handle:
            obj = json.load(handle)
    except (OSError, ValueError) as exc:
        raise StoryChoicesError("读取条件源文件 %s 失败: %s" % (path, exc)) from exc
    if not isinstance(obj, dict) or not isinstance(obj.get("quests"), dict):
        raise StoryChoicesError("%s: 缺少 quests 对象" % path)
    return path, obj["quests"]


class CsvStore:
    """按 sheet 读取 CHS CSV；保留重复 text_id 供歧义检测。"""

    def __init__(self, mix: Path):
        self.mix = mix
        self.cache: Dict[str, Dict[str, List[str]]] = {}

    def get(self, sheet: str) -> Dict[str, List[str]]:
        cached = self.cache.get(sheet)
        if cached is not None:
            return cached
        path = self.mix / "chs" / (sheet + ".csv")
        if not path.is_file():
            raise StoryChoicesError("缺少文本 CSV: %s" % path)
        try:
            with open(path, encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
        except OSError as exc:
            raise StoryChoicesError("读取 %s 失败: %s" % (path, exc)) from exc
        if len(rows) < 3 or rows[0][:3] != ["key", "0", "1"]:
            raise StoryChoicesError("%s: 表头不符合 key,0,1" % path)
        id2texts: Dict[str, List[str]] = defaultdict(list)
        for r in rows[3:]:
            if len(r) < 3:
                continue
            tid = r[1] if len(r) > 1 else ""
            if not tid:
                continue
            id2texts[tid].append(r[2] if len(r) > 2 else "")
        self.cache[sheet] = dict(id2texts)
        return self.cache[sheet]


def _split_args(inner: str) -> List[str]:
    args: List[str] = []
    last = 0
    depth = 0
    quote: Optional[str] = None
    i = 0
    while i < len(inner):
        ch = inner[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(inner[last:i].strip())
            last = i + 1
        i += 1
    tail = inner[last:].strip()
    if tail or args:
        args.append(tail)
    return args


def _extract_calls(expr: str) -> List[Tuple[str, List[str]]]:
    """提取表达式中所有 YesNo/Menu 调用（括号配平，支持引号）。"""
    calls: List[Tuple[str, List[str]]] = []
    pos = 0
    while True:
        m = CALL_OPEN_RE.search(expr, pos)
        if not m:
            break
        i = m.end()
        depth = 1
        j = i
        quote: Optional[str] = None
        while j < len(expr) and depth > 0:
            ch = expr[j]
            if quote:
                if ch == "\\":
                    j += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            j += 1
        if depth != 0:
            break
        inner = expr[i : j - 1]
        calls.append((m.group(1), _split_args(inner)))
        pos = j
    return calls


def _parse_call(
    name: str, args: Sequence[str]
) -> Tuple[Optional[Tuple[str, Tuple[str, ...], Optional[str]]], Optional[str]]:
    """解析显式 YesNo/Menu 参数；返回 (parsed, 拒绝原因)。"""
    if not args or not TEXT_KEY_RE.fullmatch(args[0]):
        return None, "bad_prompt_arg"
    prompt_key = args[0]
    if name == "YesNo":
        rest = list(args[1:])
        default: Optional[str] = None
        if rest and rest[-1].startswith("DEFAULT_"):
            default = rest.pop()
        if len(rest) != 2 or any(not TEXT_KEY_RE.fullmatch(a) for a in rest):
            return None, "bad_option_args"
        return (prompt_key, tuple(rest), default), None
    if name == "Menu":
        rest = list(args[1:])
        if len(rest) < 2 or any(not TEXT_KEY_RE.fullmatch(a) for a in rest):
            return None, "bad_option_args"
        return (prompt_key, tuple(rest), None), None
    return None, "bad_call"


def _load_quest_beats(
    story: Path, release: str, qid: int, cache: Dict[int, List[Dict[str, Any]]]
) -> List[Dict[str, Any]]:
    cached = cache.get(qid)
    if cached is not None:
        return cached
    path = story / release / "quests" / ("%d.json" % qid)
    obj = _load_json_strict(path)
    if not isinstance(obj, dict) or set(obj.keys()) != {"id", "name", "beats"}:
        raise StoryChoicesError(
            "%s: 任务文件字段必须且只能为 id/name/beats" % path
        )
    if obj.get("id") != qid or not isinstance(obj.get("name"), str):
        raise StoryChoicesError("%s: id/name 非法" % path)
    beats = obj.get("beats")
    if not isinstance(beats, list):
        raise StoryChoicesError("%s: beats 必须是数组" % path)
    for bi, beat in enumerate(beats):
        if not isinstance(beat, dict) or set(beat.keys()) != {
            "kind",
            "speaker",
            "text",
        }:
            raise StoryChoicesError("%s: beats[%d] 字段非法" % (path, bi))
        if (
            not _is_int(beat.get("kind"))
            or not isinstance(beat.get("speaker"), str)
            or not isinstance(beat.get("text"), str)
        ):
            raise StoryChoicesError("%s: beats[%d] 类型非法" % (path, bi))
    cache[qid] = beats
    return beats


def _has_markup(text: str) -> bool:
    return "<" in text or "\x00" in text


def _has_placeholder(text: str) -> bool:
    return any(marker in text for marker in PLACEHOLDER_MARKERS)


def _make_stage_dir(out: Path, release: str) -> Tuple[Path, Path]:
    try:
        stage_root = Path(
            tempfile.mkdtemp(prefix=".staging-", dir=str(out))
        )
    except OSError as exc:
        raise StoryChoicesError(
            "无法创建选项暂存目录（%s）: %s" % (out, exc)
        ) from exc
    try:
        os.chmod(str(stage_root), 0o755)
    except OSError:
        pass
    try:
        stage_rel = stage_root / release
        stage_rel.mkdir()
        try:
            os.chmod(str(stage_rel), 0o755)
        except OSError:
            pass
    except OSError as exc:
        shutil.rmtree(stage_root, ignore_errors=True)
        raise StoryChoicesError(
            "无法初始化选项暂存目录: %s" % exc
        ) from exc
    return stage_root, stage_rel


def _install_stage_release(
    out: Path, release: str, stage_rel: Path
) -> None:
    target = out / release
    if target.exists() and not target.is_dir():
        raise StoryChoicesError("选项目标被非目录占用: %s" % target)
    backup: Optional[Path] = None
    if target.exists():
        backup = out / (
            ".old-%s-%d-%d" % (release, os.getpid(), time.time_ns())
        )
        try:
            os.replace(str(target), str(backup))
        except OSError as exc:
            raise StoryChoicesError(
                "备份旧选项目录失败 %s -> %s: %s" % (target, backup, exc)
            ) from exc
    try:
        os.replace(str(stage_rel), str(target))
    except OSError as exc:
        notes: List[str] = []
        if backup is not None:
            if not target.exists():
                try:
                    os.replace(str(backup), str(target))
                    notes.append("已恢复旧选项目录")
                except OSError as restore_exc:
                    notes.append(
                        "恢复旧选项目录失败，备份保留在 %s: %s"
                        % (backup, restore_exc)
                    )
            else:
                notes.append("旧选项备份保留在 %s" % backup)
        detail = ("；" + "；".join(notes)) if notes else ""
        raise StoryChoicesError(
            "切换选项目录失败: %s%s" % (exc, detail)
        ) from exc
    if backup is not None:
        try:
            shutil.rmtree(backup)
        except OSError:
            pass


@contextlib.contextmanager
def _output_lock(out: Path) -> Iterator[None]:
    lock_path = out / LOCK_NAME
    try:
        handle = open(str(lock_path), "a+", encoding="utf-8")
    except OSError as exc:
        raise StoryChoicesError(
            "无法创建选项目录锁文件 %s: %s" % (lock_path, exc)
        ) from exc
    fcntl_mod: Any = None
    try:
        import fcntl as fcntl_mod  # type: ignore
    except ImportError:
        fcntl_mod = None
    try:
        if fcntl_mod is not None:
            try:
                fcntl_mod.flock(handle.fileno(), fcntl_mod.LOCK_EX)
            except OSError as exc:
                raise StoryChoicesError(
                    "无法获取选项目录锁 %s: %s" % (lock_path, exc)
                ) from exc
        yield
    finally:
        if fcntl_mod is not None:
            try:
                fcntl_mod.flock(handle.fileno(), fcntl_mod.LOCK_UN)
            except OSError:
                pass
        try:
            handle.close()
        except OSError:
            pass


def _add_anomaly(
    anomalies: List[Dict[str, Any]],
    qid: int,
    quest_name: str,
    prompt_key: Optional[str],
    reason: str,
    *,
    beat: Optional[int] = None,
    prompt: Optional[str] = None,
    options: Optional[Sequence[str]] = None,
) -> None:
    if len(anomalies) >= 30:
        return
    entry: Dict[str, Any] = {
        "questId": qid,
        "questName": quest_name,
        "status": reason,
    }
    if prompt_key is not None:
        entry["promptKey"] = prompt_key
    if beat is not None:
        entry["beat"] = beat
    if prompt is not None:
        entry["prompt"] = prompt[:120]
    if options is not None:
        entry["options"] = list(options)[:12]
    anomalies.append(entry)


def compute_choices(
    story: Path,
    reader_out: Path,
    mix: Path,
) -> Tuple[Dict[str, Any], Dict[int, Dict[str, List[str]]], List[Dict[str, Any]], str]:
    manifest, catalog_quests, release = _load_story(story)
    conditions_path, condition_quests = _load_conditions(reader_out)
    csv_store = CsvStore(mix)
    beats_cache: Dict[int, List[Dict[str, Any]]] = {}

    calls_total = 0
    call_groups_total = 0
    unsupported: Counter = Counter()
    prompt_groups_total = 0
    rejected: Counter = Counter()
    anomalies: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []

    for q in catalog_quests:
        qid = q["id"]
        quest_name = q["name"]
        sheet = q["sheet"]
        conds = condition_quests.get(sheet.lower())
        if conds is None:
            continue
        if not isinstance(conds, list):
            raise StoryChoicesError(
                "conditions quests[%s] 不是数组" % sheet.lower()
            )
        call_groups: Dict[Tuple[str, Tuple[str, ...]], int] = {}
        for ci, cond in enumerate(conds):
            if not isinstance(cond, dict):
                raise StoryChoicesError(
                    "conditions quests[%s][%d] 不是对象"
                    % (sheet.lower(), ci)
                )
            expr = cond.get("expr")
            if not isinstance(expr, str):
                raise StoryChoicesError(
                    "conditions quests[%s][%d].expr 不是字符串"
                    % (sheet.lower(), ci)
                )
            if "YesNo(" not in expr and "Menu(" not in expr:
                continue
            for name, args in _extract_calls(expr):
                calls_total += 1
                key = (name, tuple(args))
                call_groups[key] = call_groups.get(key, 0) + 1

        prompt_variants: Dict[
            str, Set[Tuple[str, Tuple[str, ...], Optional[str]]]
        ] = defaultdict(set)
        for (name, args) in call_groups:
            call_groups_total += 1
            parsed, reason = _parse_call(name, args)
            if parsed is None:
                unsupported[reason or "bad_call"] += 1
                continue
            prompt_key, option_keys, default = parsed
            prompt_variants[prompt_key].add((name, option_keys, default))

        for prompt_key in sorted(prompt_variants):
            prompt_groups_total += 1
            variants = prompt_variants[prompt_key]
            if len(variants) != 1:
                rejected["ambiguous_same_prompt_key"] += 1
                _add_anomaly(
                    anomalies,
                    qid,
                    quest_name,
                    prompt_key,
                    "ambiguous_same_prompt_key",
                )
                continue
            name, option_keys, _default = next(iter(variants))
            keys = [prompt_key] + list(option_keys)
            try:
                csvmap = csv_store.get(sheet)
            except StoryChoicesError:
                raise
            texts: List[str] = []
            bad_reason: Optional[str] = None
            for key in keys:
                vals = csvmap.get(key)
                if vals is None:
                    bad_reason = "csv_key_missing"
                    break
                if len(vals) > 1:
                    bad_reason = "csv_key_ambiguous"
                    break
                text = vals[0]
                if not isinstance(text, str) or not text.strip():
                    bad_reason = "empty_text"
                    break
                texts.append(text)
            if bad_reason is not None:
                rejected[bad_reason] += 1
                _add_anomaly(
                    anomalies,
                    qid,
                    quest_name,
                    prompt_key,
                    bad_reason,
                    options=option_keys,
                )
                continue
            prompt_text = texts[0]
            option_texts = texts[1:]
            if any(_has_markup(t) for t in texts):
                rejected["markup_condition"] += 1
                _add_anomaly(
                    anomalies,
                    qid,
                    quest_name,
                    prompt_key,
                    "markup_condition",
                    prompt=prompt_text,
                    options=option_texts,
                )
                continue
            if any(_has_placeholder(t) for t in texts):
                rejected["placeholder_text"] += 1
                _add_anomaly(
                    anomalies,
                    qid,
                    quest_name,
                    prompt_key,
                    "placeholder_text",
                    prompt=prompt_text,
                    options=option_texts,
                )
                continue
            if (
                prompt_text in option_texts
                or len(set(option_texts)) != len(option_texts)
            ):
                rejected["duplicate_option_text"] += 1
                _add_anomaly(
                    anomalies,
                    qid,
                    quest_name,
                    prompt_key,
                    "duplicate_option_text",
                    prompt=prompt_text,
                    options=option_texts,
                )
                continue
            beats = _load_quest_beats(story, release, qid, beats_cache)
            kind2_texts = [b["text"] for b in beats if b["kind"] == 2]
            matches = [
                i for i, b in enumerate(beats)
                if b["kind"] == 2 and b["text"] == prompt_text
            ]
            if not matches:
                rejected["prompt_not_in_published_kind2"] += 1
                _add_anomaly(
                    anomalies,
                    qid,
                    quest_name,
                    prompt_key,
                    "prompt_not_in_published_kind2",
                    prompt=prompt_text,
                    options=option_texts,
                )
                continue
            if len(matches) > 1:
                rejected["ambiguous_prompt_beat"] += 1
                _add_anomaly(
                    anomalies,
                    qid,
                    quest_name,
                    prompt_key,
                    "ambiguous_prompt_beat",
                    prompt=prompt_text,
                    options=option_texts,
                )
                continue
            beat_index = matches[0]
            beat_texts = {b["text"] for b in beats}
            hits = [t for t in option_texts if t in beat_texts]
            if hits:
                kind2_set = set(kind2_texts)
                if all(t in kind2_set for t in option_texts):
                    reason = "option_already_in_kind2"
                else:
                    reason = "option_already_in_body"
                rejected[reason] += 1
                _add_anomaly(
                    anomalies,
                    qid,
                    quest_name,
                    prompt_key,
                    reason,
                    beat=beat_index,
                    prompt=prompt_text,
                    options=option_texts,
                )
                continue
            candidates.append(
                {
                    "qid": qid,
                    "questName": quest_name,
                    "promptKey": prompt_key,
                    "beat": beat_index,
                    "prompt": prompt_text,
                    "optionKeys": list(option_keys),
                    "options": option_texts,
                    "call": name,
                }
            )

    # 不同 prompt 组命中同一已发布 beat：全部视为歧义并拒绝
    by_beat: Dict[Tuple[int, int], List[Dict[str, Any]]] = defaultdict(list)
    for cand in candidates:
        by_beat[(cand["qid"], cand["beat"])].append(cand)
    final_candidates: List[Dict[str, Any]] = []
    for cand in candidates:
        if len(by_beat[(cand["qid"], cand["beat"])]) > 1:
            rejected["ambiguous_beat_conflict"] += 1
            _add_anomaly(
                anomalies,
                cand["qid"],
                cand["questName"],
                cand["promptKey"],
                "ambiguous_beat_conflict",
                beat=cand["beat"],
                prompt=cand["prompt"],
                options=cand["options"],
            )
        else:
            final_candidates.append(cand)

    lines_by_quest: Dict[int, Dict[str, List[str]]] = defaultdict(dict)
    for cand in sorted(
        final_candidates, key=lambda c: (c["qid"], c["beat"])
    ):
        lines_by_quest[cand["qid"]][str(cand["beat"])] = cand["options"]
    lines_by_quest = dict(lines_by_quest)

    accepted_count = sum(len(v) for v in lines_by_quest.values())
    options_count = sum(
        len(opts) for v in lines_by_quest.values() for opts in v.values()
    )
    if prompt_groups_total != accepted_count + sum(rejected.values()):
        raise StoryChoicesError(
            "内部统计不一致: prompt_groups=%d accepted=%d rejected=%s"
            % (
                prompt_groups_total,
                accepted_count,
                dict(sorted(rejected.items())),
            )
        )
    by_source: Counter = Counter()
    by_option_count: Counter = Counter()
    for cand in final_candidates:
        by_source[cand["call"]] += 1
        by_option_count[str(len(cand["options"]))] += 1

    summary: Dict[str, Any] = {
        "ok": True,
        "action": "choices",
        "story": str(story.resolve()),
        "release": release,
        "conditions": str(conditions_path.resolve()),
        "digest": _choices_digest(release, lines_by_quest),
        "bytes": sum(
            len(_choice_file_bytes(release, qid, lines_by_quest[qid]))
            for qid in lines_by_quest
        ),
        "quests": len(catalog_quests),
        "quest_files": len(lines_by_quest),
        "quests_with_choices": len(lines_by_quest),
        "lines": accepted_count,
        "options": options_count,
        "by_source": {k: int(by_source[k]) for k in sorted(by_source)},
        "by_option_count": {
            k: int(by_option_count[k]) for k in sorted(by_option_count)
        },
        "calls": calls_total,
        "call_groups": call_groups_total,
        "unsupported_call_groups": {
            k: int(unsupported[k]) for k in sorted(unsupported)
        },
        "prompt_groups": prompt_groups_total,
        "rejected": {k: int(rejected[k]) for k in sorted(rejected)},
        "anomalies": anomalies,
    }
    return summary, lines_by_quest, anomalies, release


def export_choices(
    story_dir: Any = str(DEFAULT_STORY),
    out_dir: Any = None,
    *,
    reader_out: Any = str(DEFAULT_READER_OUT),
    mix_dir: Any = str(DEFAULT_MIX),
) -> Dict[str, Any]:
    story = Path(story_dir)
    reader = Path(reader_out)
    mix = Path(mix_dir)
    if not story.is_dir():
        raise StoryChoicesError("剧情包目录不存在: %s" % story)
    if not reader.is_dir():
        raise StoryChoicesError("上游目录不存在: %s" % reader)
    if not mix.is_dir():
        raise StoryChoicesError("多语言 CSV 目录不存在: %s" % mix)
    # 先完成全部输入解析/校验与内存计算，再触碰输出目录
    summary, lines_by_quest, _anomalies, release = compute_choices(
        story, reader, mix
    )
    out = Path(out_dir) if out_dir is not None else story / "choices"
    story_res = story.resolve()
    out_res = out.resolve()
    release_abs = story_res / release
    translations_abs = story_res / "translations"
    if (
        out_res == story_res
        or out_res == release_abs
        or release_abs in out_res.parents
        or out_res == translations_abs
        or translations_abs in out_res.parents
    ):
        raise StoryChoicesError(
            "--out 不能指向主剧情包、其发布目录或译文目录: %s" % out
        )
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoryChoicesError(
            "无法创建选项输出目录 %s: %s" % (out, exc)
        ) from exc
    with _output_lock(out):
        stage_root, stage_rel = _make_stage_dir(out, release)
        try:
            for qid in sorted(lines_by_quest):
                out_path = stage_rel / ("%d.json" % qid)
                try:
                    out_path.write_bytes(
                        _choice_file_bytes(release, qid, lines_by_quest[qid])
                    )
                    os.chmod(str(out_path), 0o644)
                except OSError as exc:
                    raise StoryChoicesError(
                        "写入选项任务 %d 失败: %s" % (qid, exc)
                    ) from exc
            expected = {
                "%d.json" % qid for qid in lines_by_quest
            }
            actual = {p.name for p in stage_rel.iterdir()}
            if actual != expected:
                raise StoryChoicesError(
                    "选项文件集合与结果不一致（缺失 %d，多余 %d）"
                    % (len(expected - actual), len(actual - expected))
                )
            _install_stage_release(out, release, stage_rel)
            try:
                stage_root.rmdir()
            except OSError:
                shutil.rmtree(stage_root, ignore_errors=True)
            stage_root = None  # type: ignore
        finally:
            if stage_root is not None and stage_root.exists():
                shutil.rmtree(stage_root, ignore_errors=True)
    summary.update(
        {
            "out": str(out_res),
            "release_dir": str(out_res / release),
        }
    )
    # 保持稳定字段顺序：ok/action/story/release/out/release_dir/...
    ordered: Dict[str, Any] = {
        "ok": summary["ok"],
        "action": summary["action"],
        "story": summary["story"],
        "release": summary["release"],
        "out": summary["out"],
        "release_dir": summary["release_dir"],
    }
    for key in (
        "conditions",
        "digest",
        "bytes",
        "quests",
        "quest_files",
        "quests_with_choices",
        "lines",
        "options",
        "by_source",
        "by_option_count",
        "calls",
        "call_groups",
        "unsupported_call_groups",
        "prompt_groups",
        "rejected",
        "anomalies",
    ):
        ordered[key] = summary[key]
    return ordered


def verify_choices(
    story_dir: Any = str(DEFAULT_STORY),
    choices_dir: Any = None,
) -> Dict[str, Any]:
    """只读校验一个 choices 包；允许空 release 目录（0 个选项文件）。"""
    story = Path(story_dir)
    if not story.is_dir():
        raise StoryChoicesError("剧情包目录不存在: %s" % story)
    manifest, catalog_quests, release = _load_story(story)
    qids = {q["id"] for q in catalog_quests}
    choices = (
        Path(choices_dir) if choices_dir is not None else story / "choices"
    )
    if not choices.is_dir():
        raise StoryChoicesError("choices 根目录不存在: %s" % choices)
    release_dir = choices / release
    if not release_dir.exists():
        raise StoryChoicesError("缺少 choices release 目录: %s" % release_dir)
    if not release_dir.is_dir():
        raise StoryChoicesError("choices release 不是目录: %s" % release_dir)
    entries = sorted(release_dir.iterdir(), key=lambda p: p.name)
    parsed: List[Tuple[int, Path, bytes]] = []
    for path in entries:
        if not path.is_file():
            raise StoryChoicesError(
                "choices release 目录含非文件项: %s" % path.name
            )
        m = re.fullmatch(r"(0|[1-9][0-9]*)\.json", path.name)
        if not m:
            raise StoryChoicesError("choices 文件名非法: %s" % path.name)
        qid = int(m.group(1))
        if qid not in qids:
            raise StoryChoicesError(
                "choices 文件对应未知任务: %s" % path.name
            )
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise StoryChoicesError("读取 %s 失败: %s" % (path, exc)) from exc
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StoryChoicesError("%s: 不是 UTF-8: %s" % (path, exc)) from exc
        parsed.append((qid, path, raw))
    parsed.sort(key=lambda x: x[0])
    beats_cache: Dict[int, List[Dict[str, Any]]] = {}
    h = hashlib.sha256()
    h.update(b"ffxiv-story-choices-v1\n")
    lines_total = 0
    options_total = 0
    bytes_total = 0
    for qid, path, raw in parsed:
        obj = _loads_strict(raw.decode("utf-8"), str(path))
        if not isinstance(obj, dict) or set(obj.keys()) != {
            "release",
            "questId",
            "lines",
        }:
            raise StoryChoicesError(
                "%s: 字段必须且只能为 release/questId/lines" % path
            )
        if obj.get("release") != release:
            raise StoryChoicesError(
                "%s: release 与 manifest 不一致: %r" % (path, obj.get("release"))
            )
        if not _is_int(obj.get("questId")) or obj.get("questId") != qid:
            raise StoryChoicesError("%s: questId 与文件名不一致" % path)
        lines = obj.get("lines")
        if not isinstance(lines, dict) or not lines:
            raise StoryChoicesError("%s: lines 必须是非空对象" % path)
        beats = _load_quest_beats(story, release, qid, beats_cache)
        body_texts = {b["text"] for b in beats}
        for key, opts in lines.items():
            if not isinstance(key, str) or not re.fullmatch(
                r"(0|[1-9][0-9]*)", key
            ):
                raise StoryChoicesError(
                    "%s: lines 键必须为规范十进制整数: %r" % (path, key)
                )
            beat_index = int(key)
            if not (0 <= beat_index < len(beats)):
                raise StoryChoicesError(
                    "%s: beat 下标越界: %s" % (path, key)
                )
            if beats[beat_index].get("kind") != 2:
                raise StoryChoicesError(
                    "%s: beat %s 不是 kind2 题干" % (path, key)
                )
            if not isinstance(opts, list) or len(opts) < 2:
                raise StoryChoicesError(
                    "%s: beat %s 选项必须为至少 2 项的数组" % (path, key)
                )
            seen_opts: Set[str] = set()
            for opt in opts:
                if (
                    not isinstance(opt, str)
                    or not opt.strip()
                    or opt in seen_opts
                ):
                    raise StoryChoicesError(
                        "%s: beat %s 含空/重复/非字符串选项" % (path, key)
                    )
                if _has_markup(opt) or _has_placeholder(opt):
                    raise StoryChoicesError(
                        "%s: beat %s 含条件标记或占位选项" % (path, key)
                    )
                if opt in body_texts:
                    raise StoryChoicesError(
                        "%s: beat %s 选项与正文重复: %r" % (path, key, opt)
                    )
                seen_opts.add(opt)
            lines_total += 1
            options_total += len(opts)
        bytes_total += len(raw)
        h.update(path.name.encode("utf-8") + b"\0" + raw + b"\0")
    return {
        "ok": True,
        "action": "verify-choices",
        "story": str(story.resolve()),
        "release": release,
        "choices": str(choices.resolve()),
        "release_dir": str(release_dir.resolve()),
        "quests": len(catalog_quests),
        "files": len(parsed),
        "lines": lines_total,
        "options": options_total,
        "bytes": bytes_total,
        "digest": h.hexdigest(),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="story_choices.py",
        description=(
            "从 conditions.json 的显式 YesNo/Menu 引用 + CHS CSV 资源键 + "
            "已发布题干，离线导出可选选项叠加包（不修改旧 beat）"
        ),
    )
    parser.add_argument(
        "--story",
        default=str(DEFAULT_STORY),
        help="已发布剧情包目录（含 manifest.json；默认 /tmp/ffxiv-v2-story）",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="选项包输出根目录（默认 <story>/choices）；产物为 <out>/<release>/<qid>.json",
    )
    parser.add_argument(
        "--reader-out",
        default=str(DEFAULT_READER_OUT),
        help="上游 ffxiv-story-reader 的 atlas/out 目录（读取 lua/conditions.json）",
    )
    parser.add_argument(
        "--mix",
        default=str(DEFAULT_MIX),
        help="三语 CSV 根目录（含 chs；默认同级 ffxiv-datamining-mixed）",
    )
    return parser


def build_verify_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="story_choices.py verify",
        description="只读校验 choices 包（不修改剧情包或 choices 文件）",
    )
    parser.add_argument(
        "--story",
        default=str(DEFAULT_STORY),
        help="已发布剧情包目录（含 manifest.json；默认 /tmp/ffxiv-v2-story）",
    )
    parser.add_argument(
        "--choices",
        default=None,
        help="choices 根目录（其下为 <release>/<qid>.json；默认 <story>/choices）",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] == "verify":
        parser = build_verify_parser()
        args = parser.parse_args(raw_args[1:])
        try:
            result = verify_choices(
                story_dir=args.story,
                choices_dir=args.choices,
            )
        except (StoryChoicesError, OSError) as exc:
            print("错误: %s" % exc, file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    parser = build_parser()
    args = parser.parse_args(raw_args)
    try:
        result = export_choices(
            story_dir=args.story,
            out_dir=args.out,
            reader_out=args.reader_out,
            mix_dir=args.mix,
        )
    except (StoryChoicesError, OSError) as exc:
        print("错误: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
