#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FFXIV 剧情任务前置数据包离线导出器（仅标准库）。

从上游 `quest/prereq.json` 与已发布剧情目录生成可选静态包：

  <out>/<release>.json
  = {"release":..., "quests": {"<qid>": {"all":[int...],"any":[int...],"unknown":bool}}}

规则：
  - `all` = AND 全部必经；`any` = OR 任选其一；两者互斥且最多一项非空；
  - 只列出当前 release 目录内的正整数任务 ID，升序去重；
  - 含未知/非目录前置、lock 互斥语义（合同无法表达）或不明 join 语义时保守标
    `unknown=true`；
  - 完整包包含当前目录全部任务；无前置/无 lock 的任务输出空列表且 unknown=false；
  - 不修改旧 beat/正文；不改主剧情包；不联网。
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

DEFAULT_STORY = Path("/tmp/ffxiv-v2-story")
DEFAULT_READER_OUT = (
    Path(__file__).resolve().parents[2]
    / "ffxiv-story-reader"
    / "atlas"
    / "out"
)
LOCK_NAME = ".story-prerequisites.lock"
RELEASE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
DIGEST_PREFIX = b"ffxiv-story-prerequisites-v1\n"
MAX_OUTPUT_BYTES = 64 * 1024 * 1024


class StoryPrerequisitesError(Exception):
    """可预期的输入/前置/校验/写入错误。"""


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
        raise StoryPrerequisitesError(
            "%s: JSON 非法: %s" % (where, exc)
        ) from exc


def _load_json_strict(path: Path, where: Optional[str] = None) -> Any:
    label = where or str(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise StoryPrerequisitesError(
            "读取 %s 失败: %s" % (label, exc)
        ) from exc
    return _loads_strict(text, label)


def _dump_json_bytes(obj: Any) -> bytes:
    return (
        json.dumps(
            obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        + "\n"
    ).encode("utf-8")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_id(value: Any) -> bool:
    return _is_int(value) and value > 0


def _digest(raw: bytes) -> str:
    return hashlib.sha256(DIGEST_PREFIX + raw).hexdigest()


def _load_story(story: Path) -> Tuple[Dict[str, Any], List[int], str]:
    manifest_path = story / "manifest.json"
    manifest = _load_json_strict(manifest_path)
    if not isinstance(manifest, dict) or set(manifest.keys()) != {
        "schema",
        "release",
        "version",
    }:
        raise StoryPrerequisitesError(
            "%s: manifest 字段必须且只能为 schema/release/version"
            % manifest_path
        )
    if manifest.get("schema") != 1:
        raise StoryPrerequisitesError("%s: 不支持的 schema" % manifest_path)
    release = manifest.get("release")
    if not isinstance(release, str) or not RELEASE_RE.fullmatch(release):
        raise StoryPrerequisitesError(
            "%s: release 非法: %r" % (manifest_path, release)
        )
    if (
        not isinstance(manifest.get("version"), str)
        or not manifest["version"].strip()
    ):
        raise StoryPrerequisitesError("%s: version 非法" % manifest_path)

    catalog_path = story / release / "catalog.json"
    catalog = _load_json_strict(catalog_path)
    if not isinstance(catalog, dict) or set(catalog.keys()) != {"chapters"}:
        raise StoryPrerequisitesError(
            "%s: catalog 字段必须且只能为 chapters" % catalog_path
        )
    chapters = catalog.get("chapters")
    if not isinstance(chapters, list):
        raise StoryPrerequisitesError(
            "%s: chapters 必须是数组" % catalog_path
        )
    qids: List[int] = []
    seen: set = set()
    for ci, chapter in enumerate(chapters):
        if not isinstance(chapter, dict) or set(chapter.keys()) != {
            "id",
            "title",
            "quests",
        }:
            raise StoryPrerequisitesError(
                "%s: chapters[%d] 字段非法" % (catalog_path, ci)
            )
        if not _is_int(chapter.get("id")) or not isinstance(
            chapter.get("title"), str
        ):
            raise StoryPrerequisitesError(
                "%s: chapters[%d] id/title 非法" % (catalog_path, ci)
            )
        cqs = chapter.get("quests")
        if not isinstance(cqs, list):
            raise StoryPrerequisitesError(
                "%s: chapters[%d].quests 必须是数组" % (catalog_path, ci)
            )
        for qi, q in enumerate(cqs):
            if not isinstance(q, dict) or set(q.keys()) != {
                "id",
                "name",
                "sheet",
            }:
                raise StoryPrerequisitesError(
                    "%s: chapters[%d].quests[%d] 字段非法"
                    % (catalog_path, ci, qi)
                )
            if not _valid_id(q.get("id")):
                raise StoryPrerequisitesError(
                    "%s: chapters[%d].quests[%d] id 非法"
                    % (catalog_path, ci, qi)
                )
            if not isinstance(q.get("name"), str) or not isinstance(
                q.get("sheet"), str
            ):
                raise StoryPrerequisitesError(
                    "%s: chapters[%d].quests[%d] name/sheet 非法"
                    % (catalog_path, ci, qi)
                )
            qid = q["id"]
            if qid in seen:
                raise StoryPrerequisitesError(
                    "%s: 任务 id 重复: %d" % (catalog_path, qid)
                )
            seen.add(qid)
            qids.append(qid)
    return manifest, qids, release


def _load_raw(reader_out: Path) -> Tuple[Path, Dict[str, Any]]:
    path = reader_out / "quest" / "prereq.json"
    if not path.is_file():
        raise StoryPrerequisitesError("缺少前置源文件: %s" % path)
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise StoryPrerequisitesError(
            "读取前置源文件 %s 失败: %s" % (path, exc)
        ) from exc
    if not isinstance(obj, dict):
        raise StoryPrerequisitesError("%s: 根必须是对象" % path)
    return path, obj


def _build_entries(
    catalog_ids: Sequence[int], raw: Dict[str, Any]
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    id_set = set(catalog_ids)
    entries: Dict[str, Dict[str, Any]] = {}
    status_counts: Counter = Counter()
    unknown_reasons: Counter = Counter()
    unknown_with_known = 0
    unknown_empty = 0
    anomalies: List[Dict[str, Any]] = []

    for qid in sorted(id_set):
        raw_e = raw.get(str(qid))
        all_ids: List[int] = []
        any_ids: List[int] = []
        reasons: List[str] = []

        if raw_e is None:
            pass
        elif not isinstance(raw_e, dict):
            reasons.append("malformed_entry")
        else:
            prev_raw = raw_e.get("prev", [])
            lock_raw = raw_e.get("lock", [])
            join = raw_e.get("join")
            lock_join = raw_e.get("lockJoin")

            if prev_raw is None:
                prev_raw = []
            if not isinstance(prev_raw, list):
                reasons.append("malformed_prev")
                prev_raw = []
            if lock_raw is None:
                lock_raw = []
            lock_present = False
            if isinstance(lock_raw, list):
                lock_present = bool(lock_raw)
                for lid in lock_raw:
                    if not _valid_id(lid) or lid not in id_set:
                        reasons.append("invalid_lock")
                        break
            elif lock_raw:
                lock_present = True
                reasons.append("malformed_lock")

            known: set = set()
            invalid_prev = 0
            for p in prev_raw:
                if _valid_id(p) and p in id_set:
                    known.add(p)
                else:
                    invalid_prev += 1
            if invalid_prev:
                reasons.append("invalid_prev")

            target: Optional[str] = None
            if prev_raw:
                if _is_int(join) and join == 1:
                    target = "all"
                elif _is_int(join) and join == 2:
                    target = "any"
                else:
                    reasons.append("unsupported_join")
            if lock_present:
                reasons.append("lock")
                if not (_is_int(lock_join) and lock_join == 2):
                    reasons.append("unsupported_lock_join")

            if target == "all":
                all_ids = sorted(known)
            elif target == "any":
                any_ids = sorted(known)

        unknown = bool(reasons)
        entry = {"all": all_ids, "any": any_ids, "unknown": unknown}
        entries[str(qid)] = entry
        if unknown:
            for reason in sorted(set(reasons)):
                unknown_reasons[reason] += 1
            if all_ids or any_ids:
                unknown_with_known += 1
            else:
                unknown_empty += 1
            status_counts["unknown"] += 1
            if len(anomalies) < 30:
                anomalies.append(
                    {
                        "questId": qid,
                        "reasons": sorted(set(reasons)),
                        "all": all_ids,
                        "any": any_ids,
                    }
                )
        elif all_ids:
            status_counts["all"] += 1
        elif any_ids:
            status_counts["any"] += 1
        else:
            status_counts["none"] += 1

    stats = {
        "quests": len(entries),
        "catalog_quests": len(id_set),
        "counts": {
            k: int(status_counts[k])
            for k in ("all", "any", "none", "unknown")
        },
        "unknown": int(status_counts["unknown"]),
        "unknown_with_known": unknown_with_known,
        "unknown_empty": unknown_empty,
        "unknown_reasons": {
            k: int(unknown_reasons[k]) for k in sorted(unknown_reasons)
        },
        "anomalies": anomalies,
    }
    return entries, stats


def _validate_package(
    obj: Any,
    release: str,
    catalog_ids: Sequence[int],
    *,
    allow_subset: bool = False,
) -> Dict[str, Any]:
    if not isinstance(obj, dict) or set(obj.keys()) != {"release", "quests"}:
        raise StoryPrerequisitesError(
            "前置包字段必须且只能为 release/quests"
        )
    if obj.get("release") != release:
        raise StoryPrerequisitesError(
            "前置包 release 与 manifest 不一致: %r != %r"
            % (obj.get("release"), release)
        )
    quests = obj.get("quests")
    if not isinstance(quests, dict):
        raise StoryPrerequisitesError("前置包 quests 必须是对象")
    catalog_set = set(catalog_ids)
    expected = {"%d" % qid for qid in catalog_set}
    actual = set(quests.keys())
    unexpected = actual - expected
    if unexpected:
        raise StoryPrerequisitesError(
            "前置包含目录外任务键: %s"
            % ", ".join(sorted(unexpected)[:8])
        )
    if not allow_subset and actual != expected:
        missing = expected - actual
        raise StoryPrerequisitesError(
            "前置包缺少目录任务: %s（缺 %d 个）"
            % (", ".join(sorted(missing)[:8]), len(missing))
        )
    status_counts: Counter = Counter()
    unknown_with_known = 0
    unknown_empty = 0
    for key in sorted(quests, key=lambda x: int(x)):
        if not isinstance(key, str) or not re.fullmatch(
            r"[1-9][0-9]*", key
        ):
            raise StoryPrerequisitesError("前置包 quest 键非法: %r" % (key,))
        qid = int(key)
        if qid not in catalog_set:
            raise StoryPrerequisitesError(
                "前置包任务 ID 不在当前目录: %s" % key
            )
        entry = quests[key]
        if not isinstance(entry, dict) or set(entry.keys()) != {
            "all",
            "any",
            "unknown",
        }:
            raise StoryPrerequisitesError(
                "前置包任务 %s 字段必须且只能为 all/any/unknown" % key
            )
        unknown = entry.get("unknown")
        if not isinstance(unknown, bool):
            raise StoryPrerequisitesError(
                "前置包任务 %s 的 unknown 必须是布尔值" % key
            )
        lists: Dict[str, List[int]] = {}
        for field in ("all", "any"):
            vals = entry.get(field)
            if not isinstance(vals, list):
                raise StoryPrerequisitesError(
                    "前置包任务 %s 的 %s 必须是数组" % (key, field)
                )
            seen_ids: set = set()
            last = 0
            for idx, val in enumerate(vals):
                if not _valid_id(val) or val not in catalog_set:
                    raise StoryPrerequisitesError(
                        "前置包任务 %s 的 %s[%d] 不是当前目录任务 ID: %r"
                        % (key, field, idx, val)
                    )
                if val in seen_ids:
                    raise StoryPrerequisitesError(
                        "前置包任务 %s 的 %s 含重复 ID: %r"
                        % (key, field, val)
                    )
                if val <= last:
                    raise StoryPrerequisitesError(
                        "前置包任务 %s 的 %s 未按升序排列" % (key, field)
                    )
                last = val
                seen_ids.add(val)
            lists[field] = vals
        if lists["all"] and lists["any"]:
            raise StoryPrerequisitesError(
                "前置包任务 %s 的 all/any 不得同时非空" % key
            )
        if unknown:
            status_counts["unknown"] += 1
            if lists["all"] or lists["any"]:
                unknown_with_known += 1
            else:
                unknown_empty += 1
        elif lists["all"]:
            status_counts["all"] += 1
        elif lists["any"]:
            status_counts["any"] += 1
        else:
            status_counts["none"] += 1

    return {
        "quests": len(quests),
        "catalog_quests": len(catalog_set),
        "subset": len(quests) != len(catalog_set),
        "counts": {
            k: int(status_counts[k])
            for k in ("all", "any", "none", "unknown")
        },
        "unknown": int(status_counts["unknown"]),
        "unknown_with_known": unknown_with_known,
        "unknown_empty": unknown_empty,
    }


def _make_package(
    release: str,
    catalog_ids: Sequence[int],
    raw: Dict[str, Any],
) -> Tuple[bytes, Dict[str, Any]]:
    entries, stats = _build_entries(catalog_ids, raw)
    obj = {"release": release, "quests": entries}
    raw_bytes = _dump_json_bytes(obj)
    stats["digest"] = _digest(raw_bytes)
    stats["bytes"] = len(raw_bytes)
    return raw_bytes, stats


def _atomic_write_output(out: Path, release: str, raw_bytes: bytes) -> Path:
    target = out / ("%s.json" % release)
    if target.exists() and target.is_dir():
        raise StoryPrerequisitesError(
            "前置包目标被目录占用: %s" % target
        )
    tmp = out / (
        ".tmp-%s-%d-%d" % (release, os.getpid(), time.time_ns())
    )
    try:
        with open(str(tmp), "wb") as handle:
            handle.write(raw_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(str(tmp), 0o644)
        os.replace(str(tmp), str(target))
        try:
            dir_fd = os.open(str(out), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except OSError as exc:
        raise StoryPrerequisitesError(
            "写入前置包 %s 失败: %s" % (target, exc)
        ) from exc
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return target


@contextlib.contextmanager
def _output_lock(out: Path) -> Iterator[None]:
    lock_path = out / LOCK_NAME
    try:
        handle = open(str(lock_path), "a+", encoding="utf-8")
    except OSError as exc:
        raise StoryPrerequisitesError(
            "无法创建前置包目录锁文件 %s: %s" % (lock_path, exc)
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
                raise StoryPrerequisitesError(
                    "无法获取前置包目录锁 %s: %s" % (lock_path, exc)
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


def export_prerequisites(
    story_dir: Any = str(DEFAULT_STORY),
    out_dir: Any = None,
    *,
    reader_out: Any = str(DEFAULT_READER_OUT),
) -> Dict[str, Any]:
    story = Path(story_dir)
    reader = Path(reader_out)
    if not story.is_dir():
        raise StoryPrerequisitesError("剧情包目录不存在: %s" % story)
    if not reader.is_dir():
        raise StoryPrerequisitesError("上游目录不存在: %s" % reader)
    manifest, catalog_ids, release = _load_story(story)
    source_path, raw = _load_raw(reader)
    raw_bytes, stats = _make_package(release, catalog_ids, raw)
    out = Path(out_dir) if out_dir is not None else story / "prerequisites"
    story_res = story.resolve()
    out_res = out.resolve()
    release_abs = story_res / release
    translations_abs = story_res / "translations"
    choices_abs = story_res / "choices"
    if (
        out_res == story_res
        or out_res == release_abs
        or release_abs in out_res.parents
        or out_res == translations_abs
        or translations_abs in out_res.parents
        or out_res == choices_abs
        or choices_abs in out_res.parents
    ):
        raise StoryPrerequisitesError(
            "--out 不能指向主剧情包、发布目录、译文或选项目录: %s" % out
        )
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoryPrerequisitesError(
            "无法创建前置包输出目录 %s: %s" % (out, exc)
        ) from exc
    with _output_lock(out):
        target = _atomic_write_output(out, release, raw_bytes)
    summary: Dict[str, Any] = {
        "ok": True,
        "action": "prerequisites",
        "story": str(story_res),
        "release": release,
        "version": manifest["version"],
        "source": str(source_path.resolve()),
        "out": str(out_res),
        "file": str(target.resolve()),
        "digest": stats["digest"],
        "bytes": stats["bytes"],
        "quests": stats["quests"],
        "catalog_quests": stats["catalog_quests"],
        "counts": stats["counts"],
        "unknown": stats["unknown"],
        "unknown_with_known": stats["unknown_with_known"],
        "unknown_empty": stats["unknown_empty"],
        "unknown_reasons": stats["unknown_reasons"],
        "anomalies": stats["anomalies"],
    }
    return summary


def verify_prerequisites(
    story_dir: Any = str(DEFAULT_STORY),
    prerequisites_dir: Any = None,
    *,
    allow_subset: bool = False,
) -> Dict[str, Any]:
    """只读校验前置包；默认要求覆盖全部目录任务，allow_subset 用于小型切片夹具。"""
    story = Path(story_dir)
    if not story.is_dir():
        raise StoryPrerequisitesError("剧情包目录不存在: %s" % story)
    _manifest, catalog_ids, release = _load_story(story)
    root = (
        Path(prerequisites_dir)
        if prerequisites_dir is not None
        else story / "prerequisites"
    )
    if not root.is_dir():
        raise StoryPrerequisitesError("前置包目录不存在: %s" % root)
    file_path = root / ("%s.json" % release)
    if not file_path.is_file():
        raise StoryPrerequisitesError("缺少前置包文件: %s" % file_path)
    try:
        raw = file_path.read_bytes()
    except OSError as exc:
        raise StoryPrerequisitesError(
            "读取前置包 %s 失败: %s" % (file_path, exc)
        ) from exc
    if len(raw) > MAX_OUTPUT_BYTES:
        raise StoryPrerequisitesError("前置包文件过大: %s" % file_path)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StoryPrerequisitesError(
            "%s: 不是 UTF-8: %s" % (file_path, exc)
        ) from exc
    obj = _loads_strict(text, str(file_path))
    stats = _validate_package(
        obj, release, catalog_ids, allow_subset=allow_subset
    )
    return {
        "ok": True,
        "action": "verify-prerequisites",
        "story": str(story.resolve()),
        "release": release,
        "prerequisites": str(root.resolve()),
        "file": str(file_path.resolve()),
        "digest": _digest(raw),
        "bytes": len(raw),
        "quests": stats["quests"],
        "catalog_quests": stats["catalog_quests"],
        "subset": stats["subset"],
        "counts": stats["counts"],
        "unknown": stats["unknown"],
        "unknown_with_known": stats["unknown_with_known"],
        "unknown_empty": stats["unknown_empty"],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="story_prerequisites.py",
        description=(
            "从真实 prereq.json 与已发布目录生成可选任务前置包；"
            "仅按保守口径输出 all(AND)/any(OR)/unknown"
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
        help="前置包输出根目录（默认 <story>/prerequisites）；产物 <out>/<release>.json",
    )
    parser.add_argument(
        "--reader-out",
        default=str(DEFAULT_READER_OUT),
        help="上游 ffxiv-story-reader 的 atlas/out 目录（读取 quest/prereq.json）",
    )
    return parser


def build_verify_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="story_prerequisites.py verify",
        description="只读校验任务前置包（不修改文件）",
    )
    parser.add_argument(
        "--story",
        default=str(DEFAULT_STORY),
        help="已发布剧情包目录（默认 /tmp/ffxiv-v2-story）",
    )
    parser.add_argument(
        "--prerequisites",
        default=None,
        help="前置包根目录（默认 <story>/prerequisites；读取 <release>.json）",
    )
    parser.add_argument(
        "--allow-subset",
        action="store_true",
        help="允许只包含部分目录任务（仅供小型切片测试夹具；正式校验勿用）",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] == "verify":
        parser = build_verify_parser()
        args = parser.parse_args(raw_args[1:])
        try:
            result = verify_prerequisites(
                story_dir=args.story,
                prerequisites_dir=args.prerequisites,
                allow_subset=args.allow_subset,
            )
        except (StoryPrerequisitesError, OSError) as exc:
            print("错误: %s" % exc, file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    parser = build_parser()
    args = parser.parse_args(raw_args)
    try:
        result = export_prerequisites(
            story_dir=args.story,
            out_dir=args.out,
            reader_out=args.reader_out,
        )
    except (StoryPrerequisitesError, OSError) as exc:
        print("错误: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
