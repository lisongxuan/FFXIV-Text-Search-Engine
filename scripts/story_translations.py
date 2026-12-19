#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FFXIV 剧情行级译文包离线构建工具（仅标准库）。

输入：
  - 已发布的剧情静态包（含 manifest.json 与 story/{release}/catalog.json / quests）
  - 剧情上游生成流程产物（quest_full.jsonl、timeline/timeline.jsonl、
    cutscene_text.json、cutscene_cuts.json、lua/voice_dur.json、npc/alias/speaker_alias.json）
  - 三语文本 CSV：ffxiv-datamining-mixed/{chs,en,ja}/{quest,cut_scene,...}/<sheet>.csv

输出：
  <out>/translations/<release>/<questId>.json
  = {"release":..., "questId":..., "version":..., "lines":{"<零基beat>":{"en":...,"ja":...}}}

所有 beat -> 源键均按上游生成顺序与结构化字段推导（不按文本相似度猜），
并对 CHS 源文与已发布文本做内容一致性校验；单语缺译时保留已验证的另一语，
缺失语写空串；两种语言都为空或内容未验证时不写入 lines。
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import csv
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

DEFAULT_STORY = Path("/tmp/ffxiv-v2-story")
DEFAULT_READER_OUT = (
    Path(__file__).resolve().parents[2]
    / "ffxiv-story-reader"
    / "atlas"
    / "out"
)
DEFAULT_MIX = Path(__file__).resolve().parents[2] / "ffxiv-datamining-mixed"
DEFAULT_VERSION = "7.58"
LOCK_NAME = ".story-translations.lock"

LANGS = ("chs", "en", "ja")
RELEASE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
TAG_RE = re.compile(r"<[^>]*>")
VOICEMAN_RE = re.compile(r"^TEXT_VOICEMAN_(\d+)_A?(\d+)_")
PARAM_PAIRED_RE = re.compile(
    r"<(UIForeground|UIGlow|Highlight|Value|ResetTime|Unknown\d+|TwoDigitValue)>.*?</\1>",
    re.S,
)
FUNC_EXPR_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\(.*\)", re.S)
IF_OR_SWITCH_OPEN_RE = re.compile(r"<(If|Switch)(?:\([^>]*\))?>")

KIND_MAP = {
    "journal": 0,
    "todo": 1,
    "choice": 2,
    "line": 3,
    "cutscene": 4,
    "quest_start": 5,
    "quest_end": 6,
    "cg": 7,
}
QA_RE = re.compile(r"^[QA]\d$")


class StoryTranslationError(Exception):
    """可预期的输入/映射/校验/写入错误。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _dump_json_bytes(obj: Any) -> bytes:
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode("utf-8")


def _reject_constant(token: str) -> Any:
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
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except (ValueError, RecursionError) as exc:
        raise StoryTranslationError("%s: JSON 解析失败: %s" % (where, exc)) from exc


def _read_text(path: Path, where: Optional[str] = None) -> str:
    label = where or str(path)
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise StoryTranslationError("%s: 读取失败: %s" % (label, exc)) from exc
    except UnicodeDecodeError as exc:
        raise StoryTranslationError("%s: 不是合法 UTF-8: %s" % (label, exc)) from exc


def _load_json_file(path: Path, where: Optional[str] = None) -> Any:
    label = where or str(path)
    if not path.is_file():
        raise StoryTranslationError("%s: 文件不存在" % label)
    return _loads_strict(_read_text(path, label), label)


def _validate_version(version: Any) -> str:
    if not isinstance(version, str):
        raise StoryTranslationError("--version 必须是文本")
    clean = version.strip()
    if not clean:
        raise StoryTranslationError("--version 不能为空")
    if len(clean) > 128:
        raise StoryTranslationError("--version 过长（最多 128 字符）")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean):
        raise StoryTranslationError("--version 不能包含控制字符或换行")
    return clean


@contextlib.contextmanager
def _output_lock(out_dir: Path) -> Iterator[None]:
    """对同一输出目录的译文构建/替换做进程间互斥（失败不吞掉）。"""
    lock_path = out_dir / LOCK_NAME
    try:
        handle = open(str(lock_path), "a+", encoding="utf-8")
    except OSError as exc:
        raise StoryTranslationError(
            "无法创建译文目录锁文件 %s: %s" % (lock_path, exc)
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
                raise StoryTranslationError(
                    "无法获取译文目录锁 %s: %s" % (lock_path, exc)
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


def _translation_text(value: Any) -> str:
    """空白-only（含空串/换行/空格）译文视为缺译，返回空串；否则保留原文。"""
    if not isinstance(value, str):
        return ""
    return value if value.strip() else ""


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
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _make_stage_dir(out: Path, release: str) -> Tuple[Path, Path]:
    try:
        stage_root = Path(
            tempfile.mkdtemp(prefix=".staging-", dir=str(out))
        )
    except OSError as exc:
        raise StoryTranslationError(
            "无法创建译文暂存目录（%s）: %s" % (out, exc)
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
        raise StoryTranslationError(
            "无法初始化译文暂存目录: %s" % exc
        ) from exc
    return stage_root, stage_rel


def _install_stage_release(out: Path, release: str, stage_rel: Path) -> None:
    """目录级替换；失败时恢复旧 release，错误统一包装为 StoryTranslationError。"""
    target = out / release
    if target.exists() and not target.is_dir():
        raise StoryTranslationError("译文目标被非目录占用: %s" % target)
    backup: Optional[Path] = None
    if target.exists():
        backup = out / (".old-%s-%d-%d" % (release, os.getpid(), time.time_ns()))
        try:
            os.replace(str(target), str(backup))
        except OSError as exc:
            raise StoryTranslationError(
                "备份旧译文目录失败 %s -> %s: %s" % (target, backup, exc)
            ) from exc
    try:
        os.replace(str(stage_rel), str(target))
    except OSError as exc:
        notes: List[str] = []
        if backup is not None:
            if not target.exists():
                try:
                    os.replace(str(backup), str(target))
                    notes.append("已恢复旧译文目录")
                except OSError as restore_exc:
                    notes.append(
                        "恢复旧译文目录失败，备份保留在 %s: %s"
                        % (backup, restore_exc)
                    )
            else:
                notes.append("旧译文备份保留在 %s" % backup)
        detail = ("；" + "；".join(notes)) if notes else ""
        raise StoryTranslationError(
            "切换译文目录失败: %s%s" % (exc, detail)
        ) from exc
    if backup is not None:
        try:
            shutil.rmtree(backup)
        except OSError:
            # 新目录已切换成功；清理旧备份失败不应否定本次成功，隐藏备份留给人工清理
            pass


# ---------------------------------------------------------------------------
# 已发布剧情包与上游读取
# ---------------------------------------------------------------------------


def load_story_package(story_dir: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    story = Path(story_dir)
    if not story.is_dir():
        raise StoryTranslationError("剧情包目录不存在: %s" % story)
    manifest_path = story / "manifest.json"
    manifest = _load_json_file(manifest_path)
    if not isinstance(manifest, dict) or set(manifest.keys()) != {
        "schema",
        "release",
        "version",
    }:
        raise StoryTranslationError(
            "%s: manifest 必须且只能包含 schema/release/version" % manifest_path
        )
    if not _is_int(manifest.get("schema")) or manifest["schema"] != 1:
        raise StoryTranslationError("%s: manifest.schema 必须为 1" % manifest_path)
    release = manifest.get("release")
    if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
        raise StoryTranslationError("%s: manifest.release 非法" % manifest_path)
    if not isinstance(manifest.get("version"), str) or not manifest["version"].strip():
        raise StoryTranslationError("%s: manifest.version 非法" % manifest_path)
    catalog_path = story / release / "catalog.json"
    catalog = _load_json_file(catalog_path)
    if not isinstance(catalog, dict) or set(catalog.keys()) != {"chapters"}:
        raise StoryTranslationError("%s: catalog 必须且只能包含 chapters" % catalog_path)
    chapters = catalog.get("chapters")
    if not isinstance(chapters, list):
        raise StoryTranslationError("%s: chapters 必须是数组" % catalog_path)
    seen_chapters = set()
    seen_quests = set()
    quests: List[Dict[str, Any]] = []
    for ci, chapter in enumerate(chapters):
        cwhere = "%s chapters[%d]" % (catalog_path, ci)
        if not isinstance(chapter, dict) or set(chapter.keys()) != {
            "id",
            "title",
            "quests",
        }:
            raise StoryTranslationError("%s: 章节字段非法" % cwhere)
        cid = chapter.get("id")
        if not _is_int(cid) or cid <= 0 or cid in seen_chapters:
            raise StoryTranslationError("%s: 章节 id 非法或重复" % cwhere)
        seen_chapters.add(cid)
        if not isinstance(chapter.get("title"), str):
            raise StoryTranslationError("%s: title 非法" % cwhere)
        qlist = chapter.get("quests")
        if not isinstance(qlist, list):
            raise StoryTranslationError("%s: quests 必须是数组" % cwhere)
        for qi, quest in enumerate(qlist):
            qwhere = "%s.quests[%d]" % (cwhere, qi)
            if not isinstance(quest, dict) or set(quest.keys()) != {
                "id",
                "name",
                "sheet",
            }:
                raise StoryTranslationError("%s: 任务条目字段非法" % qwhere)
            qid = quest.get("id")
            if not _is_int(qid) or qid <= 0 or qid in seen_quests:
                raise StoryTranslationError("%s: 任务 id 非法或重复" % qwhere)
            seen_quests.add(qid)
            if not isinstance(quest.get("name"), str):
                raise StoryTranslationError("%s: name 非法" % qwhere)
            sheet = quest.get("sheet")
            if not isinstance(sheet, str) or not sheet:
                raise StoryTranslationError("%s: sheet 非法" % qwhere)
            if "\\" in sheet or sheet.startswith("/") or ".." in sheet.split("/"):
                raise StoryTranslationError("%s: sheet 路径非法" % qwhere)
            quests.append({"id": qid, "name": quest["name"], "sheet": sheet})
    if not quests:
        raise StoryTranslationError("%s: catalog 中没有任务" % catalog_path)
    return manifest, quests


def _load_alias(reader_out: Path) -> Dict[str, Any]:
    path = reader_out / "npc" / "alias" / "speaker_alias.json"
    if not path.exists():
        return {}
    obj = _load_json_file(path)
    if not isinstance(obj, dict):
        raise StoryTranslationError("%s: 别名文件必须是对象" % path)
    tags = obj.get("tags") or {}
    if not isinstance(tags, dict):
        raise StoryTranslationError("%s: tags 必须是对象" % path)
    return tags


def _load_timeline(
    reader_out: Path, wanted: set
) -> Dict[int, List[Dict[str, Any]]]:
    path = reader_out / "quest" / "timeline" / "timeline.jsonl"
    if not path.is_file():
        raise StoryTranslationError("缺少时间线文件: %s" % path)
    by_quest: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    try:
        with open(path, encoding="utf-8") as handle:
            for lineno, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    b = json.loads(line)
                except ValueError as exc:
                    raise StoryTranslationError(
                        "%s:%d: JSON 解析失败: %s" % (path, lineno, exc)
                    ) from exc
                qid = b.get("quest")
                if qid not in wanted:
                    continue
                by_quest[qid].append(
                    {
                        "kind": b.get("kind"),
                        "quest": qid,
                        "seq": b.get("seq"),
                        "group": b.get("group"),
                        "idx": b.get("idx"),
                        "variant": b.get("variant"),
                        "form": b.get("form"),
                        "speaker_tag": b.get("speaker_tag"),
                        "speaker_chs": b.get("speaker_chs"),
                        "speaker_name": b.get("speaker_name"),
                        "text": b.get("text"),
                        "raw": b.get("raw"),
                        "cutscene_row": b.get("cutscene_row"),
                        "g_block": b.get("g_block"),
                        "token": b.get("token"),
                        "text_sheet": b.get("text_sheet"),
                        "label": b.get("label"),
                        "answers": b.get("answers"),
                    }
                )
    except OSError as exc:
        raise StoryTranslationError("读取时间线失败: %s" % exc) from exc
    return by_quest


def _load_quest_full(
    reader_out: Path, wanted: set, expected_sheets: Dict[int, str]
) -> Dict[int, List[Tuple[Any, Any, Any, Any, Any]]]:
    path = reader_out / "quest" / "quest_full.jsonl"
    if not path.is_file():
        raise StoryTranslationError("缺少 quest_full: %s" % path)
    dialogues: Dict[int, List[Tuple[Any, Any, Any, Any, Any]]] = {}
    found = set()
    try:
        with open(path, encoding="utf-8") as handle:
            for lineno, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError as exc:
                    raise StoryTranslationError(
                        "%s:%d: JSON 解析失败: %s" % (path, lineno, exc)
                    ) from exc
                qid = rec.get("id")
                if qid not in wanted:
                    continue
                found.add(qid)
                sheet = rec.get("sheet")
                if sheet != expected_sheets.get(qid):
                    raise StoryTranslationError(
                        "quest_full 任务 %s 的 sheet=%r 与 catalog %r 不一致"
                        % (qid, sheet, expected_sheets.get(qid))
                    )
                entries: List[Tuple[Any, Any, Any, Any, Any]] = []
                for d in rec.get("dialogue") or []:
                    if d.get("seq") is None:
                        continue
                    entries.append(
                        (
                            d.get("tag"),
                            d.get("group"),
                            d.get("idx"),
                            d.get("text"),
                            d.get("raw"),
                        )
                    )
                dialogues[qid] = entries
    except OSError as exc:
        raise StoryTranslationError("读取 quest_full 失败: %s" % exc) from exc
    missing = sorted(wanted - found)
    if missing:
        raise StoryTranslationError(
            "quest_full 缺少任务: %s" % ", ".join(str(x) for x in missing[:8])
        )
    return dialogues


def _load_quest_names(mix: Path) -> Dict[str, Dict[int, str]]:
    names: Dict[str, Dict[int, str]] = {}
    for lang in LANGS:
        path = mix / lang / "Quest.csv"
        if not path.is_file():
            raise StoryTranslationError("缺少任务名 CSV: %s" % path)
        try:
            with open(path, encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
        except OSError as exc:
            raise StoryTranslationError("读取 %s 失败: %s" % (path, exc)) from exc
        if len(rows) < 3:
            raise StoryTranslationError("%s: 表头不完整" % path)
        header = rows[1]
        try:
            name_idx = header.index("Name")
        except ValueError as exc:
            raise StoryTranslationError("%s: 缺少 Name 列" % path) from exc
        mapping: Dict[int, str] = {}
        for r in rows[3:]:
            if len(r) <= name_idx:
                continue
            try:
                qid = int(r[0])
            except (ValueError, IndexError):
                continue
            mapping[qid] = r[name_idx]
        names[lang] = mapping
    return names


def _load_cutscene_lookup(
    reader_out: Path, timeline_by_q: Dict[int, List[Dict[str, Any]]], alias: Dict[str, Any]
):
    referenced = set()
    for beats in timeline_by_q.values():
        for b in beats:
            if b.get("kind") == "cutscene":
                referenced.add(str(b.get("cutscene_row")))
            elif b.get("kind") == "line" and b.get("form") == "G":
                referenced.add(str(b.get("cutscene_row")))
    ct_path = reader_out / "quest" / "cutscene_text.json"
    raw_ct = _load_json_file(ct_path) if ct_path.exists() else {}
    if not isinstance(raw_ct, dict):
        raise StoryTranslationError("%s: 必须是对象" % ct_path)
    lookup: Dict[str, Dict[str, Any]] = {}
    for crow in referenced:
        rec = raw_ct.get(crow)
        if not isinstance(rec, dict):
            continue
        lines: List[Dict[str, Any]] = []
        for ln in rec.get("lines") or []:
            t = ln.get("text")
            if not t:
                continue
            sp0 = ln.get("speaker") or ""
            sp = sp0
            if sp0 and sp0 != "NARRATION":
                al = alias.get(sp0) or {}
                sp = al.get("name_chs") or al.get("name") or sp0
            if sp0 == "NARRATION":
                sp = "旁白"
            mm = VOICEMAN_RE.match(str(ln.get("id") or ""))
            batch = mm.group(1) if mm else None
            pos = int(mm.group(2)) if mm else None
            lines.append(
                {
                    "id": ln.get("id"),
                    "row": ln.get("row"),
                    "speaker": sp,
                    "text": t.replace("\n", "\u3000"),
                    "batch": batch,
                    "pos": pos,
                }
            )
        scenes: Dict[str, List[Tuple[Any, Any]]] = {}
        for key, items in (rec.get("scenes") or {}).items():
            scenes[str(key)] = [
                (item.get("id"), item.get("row")) for item in (items or [])
            ]
        lookup[crow] = {
            "text_sheet": rec.get("text_sheet"),
            "lines": lines,
            "scenes": scenes,
        }
    # 释放大对象引用
    del raw_ct
    cuts_path = reader_out / "quest" / "cutscene_cuts.json"
    cuts_obj = _load_json_file(cuts_path) if cuts_path.exists() else {}
    if not isinstance(cuts_obj, dict):
        cuts_obj = {}
    targets: Dict[str, float] = {}
    for crow in referenced:
        rec = cuts_obj.get(crow) or {}
        cuts = rec.get("cuts") if isinstance(rec, dict) else None
        durs = [c[1] for c in (cuts or []) if isinstance(c, (list, tuple)) and len(c) > 1][:120]
        targets[crow] = (sum(durs) / 30.0) if durs else 0.0
    vdur_path = reader_out / "lua" / "voice_dur.json"
    vdur_obj = _load_json_file(vdur_path) if vdur_path.exists() else {}
    if not isinstance(vdur_obj, dict):
        vdur_obj = {}
    return lookup, targets, vdur_obj


# ---------------------------------------------------------------------------
# CSV 读取与结构映射
# ---------------------------------------------------------------------------


class CsvStore:
    def __init__(self, mix: Path):
        self.mix = mix
        self.cache: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def get(self, lang: str, sheet: str) -> Dict[str, Any]:
        key = (lang, sheet)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        path = self.mix / lang / (sheet + ".csv")
        if not path.is_file():
            raise StoryTranslationError("缺少文本 CSV: %s" % path)
        try:
            with open(path, encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
        except OSError as exc:
            raise StoryTranslationError("读取 %s 失败: %s" % (path, exc)) from exc
        if len(rows) < 3 or rows[0][:3] != ["key", "0", "1"]:
            raise StoryTranslationError("%s: 表头不符合 key,0,1" % path)
        data_rows: List[Tuple[str, str, str]] = []
        id2row: Dict[str, Tuple[str, str]] = {}
        for r in rows[3:]:
            row_key = r[0] if len(r) > 0 else ""
            tid = r[1] if len(r) > 1 else ""
            text = r[2] if len(r) > 2 else ""
            data_rows.append((row_key, tid, text))
            if tid:
                if tid in id2row:
                    raise StoryTranslationError(
                        "%s: 非空 text_id 重复: %s" % (path, tid)
                    )
                id2row[tid] = (row_key, text)
        entry = {"id2row": id2row, "rows": data_rows}
        self.cache[key] = entry
        return entry


def _structural_maps(sheet: str, chs_rows: List[Tuple[str, str, str]]):
    base_upper = sheet.rsplit("/", 1)[-1].upper()
    pre = "TEXT_" + base_upper + "_"
    todo: Dict[int, Tuple[str, str, str]] = {}
    choices: Dict[int, Dict[str, Tuple[str, str, str]]] = defaultdict(dict)
    for row_key, tid, text in chs_rows:
        if not tid:
            continue
        m = re.search(r"_TODO_(\d+)$", tid)
        if m:
            todo[int(m.group(1))] = (tid, row_key, text)
        if not tid.startswith(pre):
            continue
        rest = tid[len(pre) :]
        m = re.match(r"^(.+?)_(\d{3})_(\d{3})$", rest)
        if m:
            spk = m.group(1)
            grp = int(m.group(2))
            if QA_RE.match(spk):
                choices[grp][spk] = (tid, row_key, text)
            continue
        m = re.match(r"^(.+?)_(\d{1,3})_(\d{1,3})$", rest)
        if m:
            spk = m.group(1)
            grp = int(m.group(2))
            if QA_RE.match(spk):
                choices[grp][spk] = (tid, row_key, text)
            continue
    return {"todo": todo, "choices": choices}


# ---------------------------------------------------------------------------
# 上游生成流程复现：时间线 beat 变换、kind8 窗口、G 行归属
# ---------------------------------------------------------------------------


def _transform_timeline_beat(
    b: Dict[str, Any], alias: Dict[str, Any]
) -> Optional[Tuple[int, str, str]]:
    k = KIND_MAP.get(b.get("kind"))
    if k is None:
        return None
    tag = b.get("speaker_tag") or ""
    who = b.get("speaker_chs") or b.get("speaker_name") or ""
    text = b.get("text") or ""
    if not who and tag:
        a = alias.get(tag) or {}
        who = a.get("name_chs") or a.get("name") or ""
    if tag.startswith("DUMMY") or text.startswith("（因todo"):
        return None
    if QA_RE.match(tag):
        k = 2
        tag = ""
        who = ""
    if b.get("kind") == "cg":
        who = b.get("label") or ""
        tag = ""
    elif b.get("kind") == "cutscene":
        tag = b.get("token") or ""
        who = ""
    elif b.get("kind") in ("quest_start", "quest_end"):
        who = ""
    return k, who, text


def _pick_window(
    rows: List[Dict[str, Any]], target: float, vdur: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """与 build_reader.pick_window 相同的窗口选择算法。"""
    if not rows or not target:
        return rows
    ds: List[float] = []
    for r in rows:
        b = r.get("batch")
        pos = r.get("pos")
        if not b or pos is None:
            ds.append(0.0)
        else:
            ds.append(float(vdur.get("%s_%06d" % (b, pos)) or 0.0))
    if not any(ds):
        return rows
    pre = [0.0]
    for v in ds:
        pre.append(pre[-1] + v)
    best = (None, None, 1e9)
    for i in range(len(rows)):
        for j in range(i + 1, len(rows) + 1):
            total = pre[j] - pre[i]
            if total > target * 2.2:
                break
            err = abs(total - target)
            if err < best[2]:
                best = (i, j, err)
    i, j, err = best
    if i is None or err > target * 0.45:
        approx = max(3, int(round(len(rows) * (target / max(0.1, pre[-1])))))
        return rows[:approx]
    return rows[i:j]


# ---------------------------------------------------------------------------
# 内容校验
# ---------------------------------------------------------------------------


def _normalize_chs_raw(raw: str, mode: str) -> str:
    if mode == "k8":
        return raw.replace("\n", "\u3000")
    if mode == "g":
        return raw.replace("\n", "\\n")
    if mode in ("journal", "todo", "name"):
        return raw.strip()
    return raw


def _visible_segments(text: str) -> List[str]:
    """从含标记文本提取可见普通文本片段（丢弃参数/表达式标记内容）。"""
    prev = None
    s = text
    while prev != s:
        prev = s
        s = PARAM_PAIRED_RE.sub("\x00", s)
    return [
        seg
        for seg in re.split(r"<[^>]*>|\x00", s)
        if seg and not FUNC_EXPR_RE.fullmatch(seg)
    ]


def _match_segments_in_order(pub: str, segments: Sequence[str]) -> bool:
    pos = 0
    for seg in segments:
        idx = pub.find(seg, pos)
        if idx < 0:
            return False
        pos = idx + len(seg)
    return True


def _parse_conditional_blocks(
    text: str,
) -> Tuple[Optional[str], Optional[List[Tuple[str, List[str]]]]]:
    """把顶层 If/Switch 块替换为 \x00，并保留各分支原文作为可见内容证据。

    返回 (skeleton, [(name, branch_texts), ...])；括号/闭合标签不完整时返回 (None, None)。
    """
    blocks: List[Tuple[str, List[str]]] = []
    out: List[str] = []
    i = 0
    while True:
        m = IF_OR_SWITCH_OPEN_RE.search(text, i)
        if not m:
            out.append(text[i:])
            break
        name = m.group(1)
        open_re = re.compile(r"<" + name + r"(?:\([^>]*\))?>")
        close_re = re.compile(r"</" + name + r">")
        depth = 1
        pos = m.end()
        end = after = -1
        while depth > 0:
            mo = open_re.search(text, pos)
            mc = close_re.search(text, pos)
            if not mc:
                return None, None
            if mo and mo.start() < mc.start():
                depth += 1
                pos = mo.end()
            else:
                depth -= 1
                if depth == 0:
                    end = mc.start()
                    after = mc.end()
                    break
                pos = mc.end()
        out.append(text[i : m.start()])
        out.append("\x00")
        content = text[m.end() : end]
        branches: List[str] = []
        if name == "If":
            last = 0
            depth2 = 0
            j = 0
            token = re.compile(
                r"<(If|Switch)(?:\([^>]*\))?>|</(If|Switch)>|<Else\s*/>"
            )
            while True:
                t = token.search(content, j)
                if not t:
                    break
                if t.group(1):
                    depth2 += 1
                    j = t.end()
                elif t.group(2):
                    if depth2 > 0:
                        depth2 -= 1
                    j = t.end()
                else:
                    if depth2 == 0:
                        branches.append(content[last : t.start()])
                        last = t.end()
                    j = t.end()
            branches.append(content[last:])
        else:
            case_open = re.compile(r"<Case(?:\([^>]*\))?>")
            case_close = re.compile(r"</Case>")
            j = 0
            while True:
                mo = case_open.search(content, j)
                if not mo:
                    break
                mc = case_close.search(content, mo.end())
                if not mc:
                    break
                branches.append(content[mo.end() : mc.start()])
                j = mc.end()
            if not branches:
                branches.append(content)
        blocks.append((name, branches))
        i = after
    return "".join(out), blocks


def _verify_chs_content(pub: str, raw: str, mode: str) -> Tuple[str, bool]:
    if pub == raw:
        return "exact", True
    if mode == "k8" and pub == raw.replace("\n", "\u3000"):
        return "newline_fullwidth", True
    if mode == "g" and pub == raw.replace("\n", "\\n"):
        return "newline_escaped", True
    if mode in ("journal", "todo", "name") and pub == raw.strip():
        return "strip", True
    if "<" in raw:
        raw_t = _normalize_chs_raw(raw, mode)
        skeleton, blocks = _parse_conditional_blocks(raw_t)
        if skeleton is None or blocks is None:
            return "markup_unverified", False
        base_segments = _visible_segments(skeleton)
        if base_segments:
            if _match_segments_in_order(pub, base_segments):
                return ("markup_conditional" if blocks else "markup_literal"), True
            return "markup_unverified", False
        if not blocks:
            # 纯标签/参数（如纯 Highlight/Sheet），没有任何可见内容证据
            return "markup_no_evidence", False
        # 无非条件可见文本时，必须由条件分支内的可见文本提供证据；零证据拒绝。
        any_visible = False
        for _name, branches in blocks:
            for branch in branches:
                segs = _visible_segments(branch)
                if not segs:
                    continue
                any_visible = True
                if _match_segments_in_order(pub, segs):
                    return "markup_conditional", True
        if not any_visible:
            return "markup_no_evidence", False
        return "markup_unverified", False
    return "mismatch", False


def _resolve_raw_tid(sheet: str, raw: str, chs: Dict[str, Any]) -> Optional[str]:
    base_upper = sheet.rsplit("/", 1)[-1].upper()
    for tid in ("TEXT_%s_%s" % (base_upper, raw), "TEXT_%s" % raw):
        if tid in chs["id2row"]:
            return tid
    return None


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _export_translations_unlocked(
    story_dir: Any = str(DEFAULT_STORY),
    out_dir: Any = None,
    version: Any = DEFAULT_VERSION,
    *,
    reader_out: Any = str(DEFAULT_READER_OUT),
    mix_dir: Any = str(DEFAULT_MIX),
) -> Dict[str, Any]:
    clean_version = _validate_version(version)
    story = Path(story_dir)
    manifest, catalog_quests = load_story_package(story)
    release = manifest["release"]
    if out_dir is None:
        out = story / "translations"
    else:
        out = Path(out_dir)
    story_res = story.resolve()
    out_res = out.resolve()
    release_abs = story_res / release
    if (
        out_res == story_res
        or out_res == release_abs
        or release_abs in out_res.parents
    ):
        raise StoryTranslationError(
            "--out 不能指向主剧情包或其发布目录: %s" % out
        )
    reader = Path(reader_out)
    mix = Path(mix_dir)
    if not reader.is_dir():
        raise StoryTranslationError("上游目录不存在: %s" % reader)
    if not mix.is_dir():
        raise StoryTranslationError("多语言 CSV 目录不存在: %s" % mix)

    wanted = {q["id"] for q in catalog_quests}
    expected_sheets = {q["id"]: q["sheet"] for q in catalog_quests}
    alias = _load_alias(reader)
    timeline_by_q = _load_timeline(reader, wanted)
    dialogues_by_q = _load_quest_full(reader, wanted, expected_sheets)
    names = _load_quest_names(mix)
    for lang in LANGS:
        missing = wanted - set(names[lang].keys())
        if missing:
            raise StoryTranslationError(
                "Quest.csv(%s) 缺少任务: %s"
                % (lang, ", ".join(str(x) for x in sorted(missing)[:8]))
            )
    ct_lookup, cut_targets, vdur = _load_cutscene_lookup(
        reader, timeline_by_q, alias
    )
    store = CsvStore(mix)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoryTranslationError("无法创建输出目录 %s: %s" % (out, exc)) from exc
    stage_root, stage_rel = _make_stage_dir(out, release)

    kind_stats: Dict[int, Counter] = {k: Counter() for k in range(9)}
    content_checks: Counter = Counter()
    total_beats = 0
    total_text_beats = 0
    quests_with_lines = 0
    total_lines = 0
    anomalies: List[Dict[str, Any]] = []
    current_qid: Optional[int] = None

    def verify_and_emit(
        kind: int,
        pub_idx: int,
        pub_text: str,
        sheet: str,
        tid: str,
        row_expected: Optional[str],
        mode: str,
        lines: Dict[str, Dict[str, str]],
    ) -> None:
        chs_sheet = store.get("chs", sheet)
        chs_row = chs_sheet["id2row"].get(tid)
        if chs_row is None:
            raise StoryTranslationError(
                "源键在 CHS CSV 中缺失: %s :: %s" % (sheet, tid)
            )
        if row_expected is not None and chs_row[0] != row_expected:
            raise StoryTranslationError(
                "源行 row_key 不一致: %s :: %s" % (sheet, tid)
            )
        en_sheet = store.get("en", sheet)
        ja_sheet = store.get("ja", sheet)
        en_row = en_sheet["id2row"].get(tid)
        ja_row = ja_sheet["id2row"].get(tid)
        for lang, row in (("en", en_row), ("ja", ja_row)):
            if row is not None and row[0] != chs_row[0]:
                raise StoryTranslationError(
                    "%s 语 row_key 不一致: %s :: %s" % (lang, sheet, tid)
                )
        status, ok = _verify_chs_content(pub_text, chs_row[1], mode)
        kind_stats[kind]["sourced"] += 1
        kind_stats[kind]["content_" + status] += 1
        content_checks[status] += 1
        if not ok:
            kind_stats[kind]["unverified"] += 1
            if len(anomalies) < 30:
                anomalies.append(
                    {
                        "questId": current_qid,
                        "kind": kind,
                        "beat": pub_idx,
                        "sheet": sheet,
                        "textId": tid,
                        "status": status,
                        "published": pub_text[:120],
                        "csv": chs_row[1][:120],
                    }
                )
            return
        raw_en = en_row[1] if en_row is not None else ""
        raw_ja = ja_row[1] if ja_row is not None else ""
        if raw_en and not raw_en.strip():
            kind_stats[kind]["blank_en"] += 1
        if raw_ja and not raw_ja.strip():
            kind_stats[kind]["blank_ja"] += 1
        en_txt = _translation_text(raw_en)
        ja_txt = _translation_text(raw_ja)
        if en_txt or ja_txt:
            lines[str(pub_idx)] = {"en": en_txt, "ja": ja_txt}
            kind_stats[kind]["lines"] += 1
            if en_txt and ja_txt:
                kind_stats[kind]["bilingual_lines"] += 1
            else:
                kind_stats[kind]["monolingual_lines"] += 1
                if en_txt:
                    kind_stats[kind]["en_only_lines"] += 1
                else:
                    kind_stats[kind]["ja_only_lines"] += 1
        else:
            kind_stats[kind]["omitted_no_translation"] += 1

    try:
        for quest in catalog_quests:
            qid = quest["id"]
            current_qid = qid
            sheet = quest["sheet"]
            pub_path = story / release / "quests" / ("%d.json" % qid)
            pub = _load_json_file(pub_path)
            if not isinstance(pub, dict) or set(pub.keys()) != {
                "id",
                "name",
                "beats",
            }:
                raise StoryTranslationError(
                    "%s: 任务文件字段非法（需 id/name/beats）" % pub_path
                )
            if pub.get("id") != qid or pub.get("name") != quest["name"]:
                raise StoryTranslationError(
                    "%s: id/name 与 catalog 不一致" % pub_path
                )
            pub_beats = pub.get("beats")
            if not isinstance(pub_beats, list):
                raise StoryTranslationError("%s: beats 必须是数组" % pub_path)
            for bi, b in enumerate(pub_beats):
                if not isinstance(b, dict) or set(b.keys()) != {
                    "kind",
                    "speaker",
                    "text",
                }:
                    raise StoryTranslationError(
                        "%s: beats[%d] 字段非法" % (pub_path, bi)
                    )
                if not _is_int(b.get("kind")) or not isinstance(
                    b.get("speaker"), str
                ) or not isinstance(b.get("text"), str):
                    raise StoryTranslationError(
                        "%s: beats[%d] 类型非法" % (pub_path, bi)
                    )

            chs_q = store.get("chs", sheet)
            store.get("en", sheet)
            store.get("ja", sheet)
            struct = _structural_maps(sheet, chs_q["rows"])
            queues: Dict[Tuple[Any, Any, Any, Any], deque] = defaultdict(deque)
            for tag, group, idx, text, raw in dialogues_by_q.get(qid, []):
                queues[(tag, group, idx, text)].append(raw)

            lines: Dict[str, Dict[str, str]] = {}
            tl_beats = timeline_by_q.get(qid, [])
            pi = 0

            def track(pb: Dict[str, Any]) -> None:
                nonlocal total_beats, total_text_beats
                total_beats += 1
                kind_stats[pb["kind"]]["beats"] += 1
                if pb["text"]:
                    total_text_beats += 1
                else:
                    kind_stats[pb["kind"]]["empty_text"] += 1

            for tb in tl_beats:
                raw_d: Optional[str] = None
                if tb.get("kind") == "line" and tb.get("form") == "D":
                    key = (
                        tb.get("speaker_tag"),
                        tb.get("group"),
                        tb.get("idx"),
                        tb.get("text"),
                    )
                    q = queues.get(key)
                    if not q:
                        raise StoryTranslationError(
                            "任务 %d: 时间线 D 行找不到 quest_full 对话源: %r"
                            % (qid, key)
                        )
                    raw_d = q.popleft()
                tr = _transform_timeline_beat(tb, alias)
                if tr is None:
                    continue
                k, who, text = tr
                if k == 4:
                    if pi >= len(pub_beats):
                        raise StoryTranslationError(
                            "任务 %d: 已发布 beats 提前结束（缺 kind4）" % qid
                        )
                    pb = pub_beats[pi]
                    if (pb["kind"], pb["speaker"], pb["text"]) != (4, "", ""):
                        raise StoryTranslationError(
                            "任务 %d beat %d: kind4 对齐失败 %r"
                            % (qid, pi, (pb["kind"], pb["speaker"], pb["text"]))
                        )
                    track(pb)
                    pi += 1
                    crow = str(tb.get("cutscene_row"))
                    ct = ct_lookup.get(crow)
                    cut_rows = ct["lines"] if ct is not None else []
                    cut_sheet = (
                        (ct.get("text_sheet") if ct is not None else None)
                        or tb.get("text_sheet")
                    )
                    target = cut_targets.get(crow, 0.0)
                    selected = (
                        _pick_window(cut_rows[:600], target, vdur)
                        if cut_rows
                        else []
                    )
                    for item in selected:
                        if pi >= len(pub_beats):
                            raise StoryTranslationError(
                                "任务 %d: 已发布 beats 缺少 kind8 行" % qid
                            )
                        pb = pub_beats[pi]
                        if (
                            pb["kind"] != 8
                            or pb["speaker"] != item["speaker"]
                            or pb["text"] != item["text"]
                        ):
                            raise StoryTranslationError(
                                "任务 %d beat %d: kind8 对齐失败" % (qid, pi)
                            )
                        track(pb)
                        if pb["text"] and cut_sheet:
                            try:
                                verify_and_emit(
                                    8,
                                    pi,
                                    pb["text"],
                                    cut_sheet,
                                    item["id"],
                                    item["row"],
                                    "k8",
                                    lines,
                                )
                            except StoryTranslationError as exc:
                                raise StoryTranslationError(
                                    "任务 %d (%s) beat %d (kind 8): %s"
                                    % (qid, cut_sheet, pi, exc)
                                ) from exc
                        elif pb["text"] and not cut_sheet:
                            raise StoryTranslationError(
                                "任务 %d beat %d: cutscene 缺少 text_sheet"
                                % (qid, pi)
                            )
                        pi += 1
                    continue

                if pi >= len(pub_beats):
                    raise StoryTranslationError(
                        "任务 %d: 已发布 beats 提前结束（kind %d）" % (qid, k)
                    )
                pb = pub_beats[pi]
                if (pb["kind"], pb["speaker"], pb["text"]) != (k, who, text):
                    raise StoryTranslationError(
                        "任务 %d beat %d: 阅读 beat 与上游时间线不一致 "
                        "expected=(%d,%r,%r) published=(%d,%r,%r)"
                        % (
                            qid,
                            pi,
                            k,
                            who[:30],
                            text[:60],
                            pb["kind"],
                            pb["speaker"][:30],
                            pb["text"][:60],
                        )
                    )
                pub_idx = pi
                pub_text = pb["text"]
                track(pb)
                pi += 1

                if k in (6, 7):
                    continue
                if not pub_text:
                    continue

                try:
                    if k == 5:
                        chs_name = names["chs"][qid]
                        raw_en_name = names["en"][qid]
                        raw_ja_name = names["ja"][qid]
                        if raw_en_name and not raw_en_name.strip():
                            kind_stats[5]["blank_en"] += 1
                        if raw_ja_name and not raw_ja_name.strip():
                            kind_stats[5]["blank_ja"] += 1
                        en_name = _translation_text(raw_en_name)
                        ja_name = _translation_text(raw_ja_name)
                        status, ok = _verify_chs_content(
                            pub_text, chs_name, "name"
                        )
                        kind_stats[5]["sourced"] += 1
                        kind_stats[5]["content_" + status] += 1
                        content_checks[status] += 1
                        if not ok:
                            raise StoryTranslationError(
                                "任务 %d beat %d: Quest.csv 名称内容不一致"
                                % (qid, pub_idx)
                            )
                        if en_name or ja_name:
                            lines[str(pub_idx)] = {"en": en_name, "ja": ja_name}
                            kind_stats[5]["lines"] += 1
                            if en_name and ja_name:
                                kind_stats[5]["bilingual_lines"] += 1
                            else:
                                kind_stats[5]["monolingual_lines"] += 1
                                if en_name:
                                    kind_stats[5]["en_only_lines"] += 1
                                else:
                                    kind_stats[5]["ja_only_lines"] += 1
                        else:
                            kind_stats[5]["omitted_no_translation"] += 1
                    elif k == 0:
                        seq = tb.get("seq")
                        if not _is_int(seq):
                            raise StoryTranslationError("journal 缺少 seq")
                        tid = "TEXT_%s_SEQ_%02d" % (
                            sheet.rsplit("/", 1)[-1].upper(),
                            seq,
                        )
                        verify_and_emit(
                            0, pub_idx, pub_text, sheet, tid, None, "journal", lines
                        )
                    elif k == 1:
                        idx = tb.get("idx")
                        ent = struct["todo"].get(idx) if _is_int(idx) else None
                        if ent is None:
                            raise StoryTranslationError(
                                "todo 源键缺失: idx=%r" % (idx,)
                            )
                        verify_and_emit(
                            1,
                            pub_idx,
                            pub_text,
                            sheet,
                            ent[0],
                            ent[1],
                            "todo",
                            lines,
                        )
                    elif k == 2:
                        if tb.get("kind") == "choice":
                            group = tb.get("group")
                            ent = (
                                struct["choices"].get(group, {}).get("Q1")
                                if _is_int(group)
                                else None
                            )
                            if ent is None:
                                raise StoryTranslationError(
                                    "choice 源键缺失: group=%r" % (group,)
                                )
                            verify_and_emit(
                                2,
                                pub_idx,
                                pub_text,
                                sheet,
                                ent[0],
                                ent[1],
                                "choice",
                                lines,
                            )
                        else:
                            if not raw_d:
                                raise StoryTranslationError(
                                    "QA 行缺少 raw"
                                )
                            tid = _resolve_raw_tid(sheet, raw_d, chs_q)
                            if tid is None:
                                raise StoryTranslationError(
                                    "QA 行 raw 未解析: %r" % (raw_d,)
                                )
                            verify_and_emit(
                                2,
                                pub_idx,
                                pub_text,
                                sheet,
                                tid,
                                None,
                                "plain",
                                lines,
                            )
                    elif k == 3:
                        form = tb.get("form")
                        if form == "X":
                            raw = tb.get("raw")
                            if not isinstance(raw, str) or not raw:
                                raise StoryTranslationError(
                                    "X 行缺少 raw"
                                )
                            tid = _resolve_raw_tid(sheet, raw, chs_q)
                            if tid is None:
                                raise StoryTranslationError(
                                    "X 行 raw 未解析: %r" % (raw,)
                                )
                            verify_and_emit(
                                3,
                                pub_idx,
                                pub_text,
                                sheet,
                                tid,
                                None,
                                "plain",
                                lines,
                            )
                        elif form == "D":
                            if not raw_d:
                                raise StoryTranslationError(
                                    "D 行缺少 raw"
                                )
                            tid = _resolve_raw_tid(sheet, raw_d, chs_q)
                            if tid is None:
                                raise StoryTranslationError(
                                    "D 行 raw 未解析: %r" % (raw_d,)
                                )
                            verify_and_emit(
                                3,
                                pub_idx,
                                pub_text,
                                sheet,
                                tid,
                                None,
                                "plain",
                                lines,
                            )
                        elif form == "G":
                            crow = str(tb.get("cutscene_row"))
                            ct = ct_lookup.get(crow)
                            if ct is None:
                                raise StoryTranslationError(
                                    "G 行缺少 cutscene_text: row=%s" % crow
                                )
                            gc = tb.get("g_block")
                            if not isinstance(gc, str) or not gc.isdigit():
                                raise StoryTranslationError(
                                    "G 行 g_block 非数字: %r" % (gc,)
                                )
                            keys = [
                                sk
                                for sk in ct["scenes"]
                                if str(sk).isdigit()
                                and int(sk) // 10 == int(gc)
                            ]
                            if len(keys) != 1:
                                raise StoryTranslationError(
                                    "G 行场景块无法唯一确定: row=%s block=%r"
                                    % (crow, gc)
                                )
                            idx = tb.get("idx") or 0
                            n = idx % 1000
                            ids = ct["scenes"][keys[0]]
                            if not (0 <= n < len(ids)):
                                raise StoryTranslationError(
                                    "G 行场景行号越界: row=%s block=%r n=%d"
                                    % (crow, gc, n)
                                )
                            tid, row_key = ids[n]
                            cut_sheet = ct.get("text_sheet") or tb.get("text_sheet")
                            if not cut_sheet:
                                raise StoryTranslationError(
                                    "G 行缺少 text_sheet: row=%s" % crow
                                )
                            verify_and_emit(
                                3,
                                pub_idx,
                                pub_text,
                                cut_sheet,
                                tid,
                                row_key,
                                "g",
                                lines,
                            )
                        else:
                            raise StoryTranslationError(
                                "未知 line form: %r" % (form,)
                            )
                    else:
                        raise StoryTranslationError(
                            "未知阅读 beat kind: %r" % (k,)
                        )
                except StoryTranslationError as exc:
                    raise StoryTranslationError(
                        "任务 %d (%s) beat %d (kind %d): %s"
                        % (qid, sheet, pub_idx, k, exc)
                    ) from exc

            if pi != len(pub_beats):
                raise StoryTranslationError(
                    "任务 %d: 已发布 beats 有 %d 条未被时间线覆盖"
                    % (qid, len(pub_beats) - pi)
                )
            leftover = sum(len(q) for q in queues.values())
            if leftover:
                raise StoryTranslationError(
                    "任务 %d: quest_full 有 %d 条 D 行对话未被时间线使用"
                    % (qid, leftover)
                )
            quest_obj = {
                "release": release,
                "questId": qid,
                "version": clean_version,
                "lines": lines,
            }
            out_path = stage_rel / ("%d.json" % qid)
            try:
                out_path.write_bytes(_dump_json_bytes(quest_obj))
                os.chmod(str(out_path), 0o644)
            except OSError as exc:
                raise StoryTranslationError(
                    "写入译文任务 %d 失败: %s" % (qid, exc)
                ) from exc
            if lines:
                quests_with_lines += 1
                total_lines += len(lines)

        expected_files = {"%d.json" % q["id"] for q in catalog_quests}
        actual_files = {p.name for p in stage_rel.iterdir()}
        if actual_files != expected_files:
            raise StoryTranslationError(
                "输出文件集合与 catalog 不一致（缺失 %d，多余 %d）"
                % (
                    len(expected_files - actual_files),
                    len(actual_files - expected_files),
                )
            )

        # 替换目标 release 目录；失败时恢复旧目录，主剧情包不受影响
        _install_stage_release(out, release, stage_rel)
        try:
            stage_root.rmdir()
        except OSError:
            shutil.rmtree(stage_root, ignore_errors=True)
        stage_root = None  # type: ignore
    finally:
        if stage_root is not None and stage_root.exists():
            shutil.rmtree(stage_root, ignore_errors=True)

    by_kind = {}
    for k in sorted(kind_stats):
        c = kind_stats[k]
        if not c:
            continue
        by_kind[str(k)] = {key: int(c[key]) for key in sorted(c)}
    unverified_total = sum(
        int(kind_stats[k].get("unverified", 0)) for k in kind_stats
    )
    bilingual_total = sum(
        int(kind_stats[k].get("bilingual_lines", 0)) for k in kind_stats
    )
    monolingual_total = sum(
        int(kind_stats[k].get("monolingual_lines", 0)) for k in kind_stats
    )
    en_only_total = sum(
        int(kind_stats[k].get("en_only_lines", 0)) for k in kind_stats
    )
    ja_only_total = sum(
        int(kind_stats[k].get("ja_only_lines", 0)) for k in kind_stats
    )
    omitted_no_translation = sum(
        int(kind_stats[k].get("omitted_no_translation", 0)) for k in kind_stats
    )
    blank_translation_fields = sum(
        int(kind_stats[k].get("blank_en", 0))
        + int(kind_stats[k].get("blank_ja", 0))
        for k in kind_stats
    )
    return {
        "ok": True,
        "action": "translations",
        "story": str(story_res),
        "release": release,
        "version": clean_version,
        "out": str(out_res),
        "release_dir": str((out_res / release)),
        "quests": len(catalog_quests),
        "quest_files": len(catalog_quests),
        "quests_with_lines": quests_with_lines,
        "beats": total_beats,
        "text_beats": total_text_beats,
        "lines": total_lines,
        "bilingual_lines": bilingual_total,
        "monolingual_lines": monolingual_total,
        "en_only_lines": en_only_total,
        "ja_only_lines": ja_only_total,
        "omitted_no_translation": omitted_no_translation,
        "blank_translation_fields": blank_translation_fields,
        "coverage_text_beats": (
            round(total_lines / float(total_text_beats), 6)
            if total_text_beats
            else 0.0
        ),
        "bilingual_coverage_text_beats": (
            round(bilingual_total / float(total_text_beats), 6)
            if total_text_beats
            else 0.0
        ),
        "coverage_all_beats": (
            round(total_lines / float(total_beats), 6) if total_beats else 0.0
        ),
        "by_kind": by_kind,
        "content_checks": {k: int(v) for k, v in sorted(content_checks.items())},
        "unverified": unverified_total,
        "anomalies": anomalies,
    }


def export_translations(
    story_dir: Any = str(DEFAULT_STORY),
    out_dir: Any = None,
    version: Any = DEFAULT_VERSION,
    *,
    reader_out: Any = str(DEFAULT_READER_OUT),
    mix_dir: Any = str(DEFAULT_MIX),
) -> Dict[str, Any]:
    """校验输出边界后，在输出目录锁内执行构建与替换。"""
    clean_version = _validate_version(version)
    story = Path(story_dir)
    manifest, _catalog_quests = load_story_package(story)
    release = manifest["release"]
    out = Path(out_dir) if out_dir is not None else story / "translations"
    story_res = story.resolve()
    out_res = out.resolve()
    release_abs = story_res / release
    if (
        out_res == story_res
        or out_res == release_abs
        or release_abs in out_res.parents
    ):
        raise StoryTranslationError(
            "--out 不能指向主剧情包或其发布目录: %s" % out
        )
    reader = Path(reader_out)
    mix = Path(mix_dir)
    if not reader.is_dir():
        raise StoryTranslationError("上游目录不存在: %s" % reader)
    if not mix.is_dir():
        raise StoryTranslationError("多语言 CSV 目录不存在: %s" % mix)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoryTranslationError(
            "无法创建输出目录 %s: %s" % (out, exc)
        ) from exc
    with _output_lock(out):
        return _export_translations_unlocked(
            story_dir=story,
            out_dir=out,
            version=clean_version,
            reader_out=reader,
            mix_dir=mix,
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="story_translations.py",
        description="从已发布剧情包与上游生成产物构建精确行级 en/ja 译文包（不猜、不改主包）",
    )
    parser.add_argument(
        "--story",
        default=str(DEFAULT_STORY),
        help="已发布剧情包目录（含 manifest.json；默认 /tmp/ffxiv-v2-story）",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="译文包输出根目录（默认 <story>/translations）",
    )
    parser.add_argument(
        "--version",
        "--translation-version",
        dest="version",
        default=DEFAULT_VERSION,
        help="译文数据版本，写入每个任务文件（默认 7.58）",
    )
    parser.add_argument(
        "--reader-out",
        default=str(DEFAULT_READER_OUT),
        help="上游 ffxiv-story-reader 的 atlas/out 目录",
    )
    parser.add_argument(
        "--mix",
        default=str(DEFAULT_MIX),
        help="三语 CSV 根目录（含 chs/en/ja；默认同级 ffxiv-datamining-mixed）",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = export_translations(
            story_dir=args.story,
            out_dir=args.out,
            version=args.version,
            reader_out=args.reader_out,
            mix_dir=args.mix,
        )
    except (StoryTranslationError, OSError) as exc:
        print("错误: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
