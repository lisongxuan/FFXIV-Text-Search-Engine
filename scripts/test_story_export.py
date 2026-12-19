#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""story_export.py 的单元测试（仅标准库）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import story_export as se

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows 没有 fcntl
    fcntl = None


def _json_line(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _write_qrd(path, qrd_id, payload):
    path.write_text(
        "QRD(%d,%s);\n" % (qrd_id, _json_line(payload)), encoding="utf-8"
    )


def _beat_stats(quests):
    kinds = Counter()
    chars = 0
    beats = 0
    for quest in quests:
        for beat in quest["beats"]:
            kinds[beat[0]] += 1
            chars += len(beat[3])
            beats += 1
    return beats, chars, kinds


def make_fixture(source: Path, marker: str = "v1"):
    """构造一个覆盖全部 kind 与分类篇的最小 rd 数据源。"""
    source.mkdir(parents=True, exist_ok=True)
    q1001_beats = [
        [5, "", "", "任务一", None],
        [0, "", "", "日志行", [1, 1, 1.0, 2.0]],
        [3, "TAG1", "甲", "台词一", None],
        [3, "SYSTEM", "", "系统旁白", None],
        [2, "", "", "选项？", None],
        [7, "", "2.0 片头 CG", "", None, 0],
        [4, "CUT_SCENE_01", "", "", None, [30, 10]],
        [8, "乙", "乙", "过场台词", None],
        [6, "", "", "", None],
    ]
    q1002_beats = [
        [1, "", "", "待办", None],
        [3, "TAG2", "丙", "带\ue0be图标\n换行", None],
    ]
    q1003_beats = [
        [5, "", "", "第三任务", None],
        [3, "TAG3", "丁", "第三任务台词-%s" % marker, None],
        [6, "", "", "", None],
    ]
    q1004_beats = [
        [0, "", "", "分类日志-%s" % marker, None],
    ]
    c001 = [
        {
            "q": 1001,
            "name": "任务一",
            "sheet": "quest/001/Foo.qst",
            "level": None,
            "cat": 1,
            "beats": q1001_beats,
            "place": [1, 1.0, 2.0],
            "scenes": [["ignored"]],
            "actors": {"ACTOR0": "甲"},
        },
        {
            "q": 1002,
            "name": "",
            "sheet": "quest/001/Bar",
            "level": 5,
            "cat": 1,
            "beats": q1002_beats,
        },
    ]
    c003 = [
        {
            "q": 1003,
            "name": "第三任务",
            "sheet": "quest/003/Baz",
            "level": None,
            "cat": 2,
            "beats": q1003_beats,
        }
    ]
    x001 = [
        {
            "q": 1004,
            "name": "分类任务",
            "sheet": "quest/009/Qux",
            "level": None,
            "cat": 50,
            "beats": q1004_beats,
        }
    ]
    _write_qrd(source / "c001.js", 1, c001)
    _write_qrd(source / "c003.js", 3, c003)
    _write_qrd(source / "x001.js", 10001, x001)

    b1, c1, k1 = _beat_stats(c001)
    b3, c3, k3 = _beat_stats(c003)
    bx, cx, kx = _beat_stats(x001)
    total_beats = b1 + b3 + bx
    total_chars = c1 + c3 + cx
    kinds = k1 + k3 + kx
    index = {
        "n_chapters": 2,
        "n_groups": 1,
        "n_quests": len(c001) + len(c003) + len(x001),
        "n_chars": total_chars,
        "chapters": [
            {
                "id": 1,
                "title": "重生之境1",
                "quests": len(c001),
                "beats": b1,
                "file": "c001",
                "exp": 0,
            },
            {
                "id": 3,
                "title": "苍穹之禁城1",
                "quests": len(c003),
                "beats": b3,
                "file": "c003",
                "exp": 1,
            },
        ],
        "groups": [
            {
                "id": 10001,
                "sid": "x001",
                "title": "分类任务组",
                "section": "支线任务",
                "quests": len(x001),
                "beats": bx,
            }
        ],
    }
    (source / "index.json").write_text(
        _json_line(index) + "\n", encoding="utf-8"
    )
    # 非 QRD 文件应被忽略（例如源目录自带的 index.js）。
    (source / "index.js").write_text(
        "QRDIDX(%s);\n" % _json_line(index), encoding="utf-8"
    )

    expected_catalog = {
        "chapters": [
            {
                "id": 1,
                "title": "重生之境1",
                "quests": [
                    {"id": 1001, "name": "任务一", "sheet": "quest/001/Foo"},
                    {"id": 1002, "name": "", "sheet": "quest/001/Bar"},
                ],
            },
            {
                "id": 3,
                "title": "苍穹之禁城1",
                "quests": [
                    {"id": 1003, "name": "第三任务", "sheet": "quest/003/Baz"}
                ],
            },
            {
                "id": 10001,
                "title": "分类任务组",
                "quests": [
                    {"id": 1004, "name": "分类任务", "sheet": "quest/009/Qux"}
                ],
            },
        ]
    }
    expected_quests = {
        1001: {
            "id": 1001,
            "name": "任务一",
            "beats": [
                {"kind": 5, "speaker": "", "text": "任务一"},
                {"kind": 0, "speaker": "", "text": "日志行"},
                {"kind": 3, "speaker": "甲", "text": "台词一"},
                {"kind": 3, "speaker": "", "text": "系统旁白"},
                {"kind": 2, "speaker": "", "text": "选项？"},
                {"kind": 7, "speaker": "2.0 片头 CG", "text": ""},
                {"kind": 4, "speaker": "", "text": ""},
                {"kind": 8, "speaker": "乙", "text": "过场台词"},
                {"kind": 6, "speaker": "", "text": ""},
            ],
        },
        1002: {
            "id": 1002,
            "name": "",
            "beats": [
                {"kind": 1, "speaker": "", "text": "待办"},
                {"kind": 3, "speaker": "丙", "text": "带\ue0be图标\n换行"},
            ],
        },
        1003: {
            "id": 1003,
            "name": "第三任务",
            "beats": [
                {"kind": 5, "speaker": "", "text": "第三任务"},
                {
                    "kind": 3,
                    "speaker": "丁",
                    "text": "第三任务台词-%s" % marker,
                },
                {"kind": 6, "speaker": "", "text": ""},
            ],
        },
        1004: {
            "id": 1004,
            "name": "分类任务",
            "beats": [
                {"kind": 0, "speaker": "", "text": "分类日志-%s" % marker}
            ],
        },
    }
    clean_catalog = {
        "chapters": [
            {
                "id": c["id"],
                "title": c["title"],
                "quests": [
                    {"id": q["id"], "name": q["name"], "sheet": q["sheet"]}
                    for q in c["quests"]
                ],
            }
            for c in expected_catalog["chapters"]
        ]
    }
    return {
        "catalog": clean_catalog,
        "quests": expected_quests,
        "beat_kinds": {
            str(k): int(v) for k, v in sorted(kinds.items())
        },
        "beats": total_beats,
        "chars": total_chars,
        "empty_names": 1,
    }


class StoryExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "rd"
        self.out = self.root / "story"
        self.info = make_fixture(self.source)

    def _manifest(self, out=None):
        out = out or self.out
        return json.loads((out / "manifest.json").read_text(encoding="utf-8"))

    def _catalog(self, out=None):
        out = out or self.out
        release = self._manifest(out)["release"]
        return json.loads(
            (out / release / "catalog.json").read_text(encoding="utf-8")
        )

    def _quest(self, quest_id, out=None):
        out = out or self.out
        release = self._manifest(out)["release"]
        return json.loads(
            (out / release / "quests" / ("%d.json" % quest_id)).read_text(
                encoding="utf-8"
            )
        )

    def _state(self, out=None):
        out = out or self.out
        return json.loads((out / se.STATE_NAME).read_text(encoding="utf-8"))

    def test_export_contract_layout_and_mapping(self):
        result = se.export_story(self.source, self.out, "2026-12-19")
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "export")
        self.assertEqual(result["version"], "2026-12-19")
        self.assertRegex(result["release"], r"^[A-Za-z0-9_-]+$")
        self.assertRegex(result["release"], r"^2026-12-19-[0-9a-f]{20}$")
        self.assertTrue(result["release"].endswith(result["digest"][:20]))
        self.assertEqual(result["previous_release"], None)
        self.assertFalse(result["reused"])
        self.assertFalse(result["repaired"])
        self.assertTrue(result["manifest_changed"])

        manifest_path = self.out / "manifest.json"
        release_dir = self.out / result["release"]
        self.assertTrue(manifest_path.is_file())
        self.assertEqual(
            self._manifest(),
            {
                "schema": 1,
                "release": result["release"],
                "version": "2026-12-19",
            },
        )
        self.assertEqual(
            set(self._manifest().keys()), {"schema", "release", "version"}
        )
        self.assertEqual(
            {p.name for p in release_dir.iterdir()},
            {"catalog.json", "quests"},
        )
        self.assertEqual(
            {p.name for p in (release_dir / "quests").iterdir()},
            {"1001.json", "1002.json", "1003.json", "1004.json"},
        )

        catalog = self._catalog()
        self.assertEqual(catalog, self.info["catalog"])
        self.assertEqual(list(catalog.keys()), ["chapters"])
        self.assertEqual(
            [c["id"] for c in catalog["chapters"]], [1, 3, 10001]
        )
        self.assertEqual(
            [c["title"] for c in catalog["chapters"]],
            ["重生之境1", "苍穹之禁城1", "分类任务组"],
        )
        self.assertEqual(
            catalog["chapters"][0]["quests"][0]["sheet"], "quest/001/Foo"
        )
        for chapter in catalog["chapters"]:
            self.assertEqual(set(chapter.keys()), {"id", "title", "quests"})
            for quest in chapter["quests"]:
                self.assertEqual(set(quest.keys()), {"id", "name", "sheet"})
                self.assertNotIn(".", quest["sheet"].rsplit("/", 1)[-1])

        for quest_id, expected in self.info["quests"].items():
            quest = self._quest(quest_id)
            self.assertEqual(quest, expected, "quest %d" % quest_id)
            self.assertEqual(list(quest.keys()), ["id", "name", "beats"])
            for beat in quest["beats"]:
                self.assertEqual(
                    set(beat.keys()), {"kind", "speaker", "text"}
                )
        self.assertEqual(self._quest(1002)["name"], "")
        self.assertEqual(
            self._quest(1001)["beats"][5],
            {"kind": 7, "speaker": "2.0 片头 CG", "text": ""},
        )
        self.assertEqual(
            self._quest(1001)["beats"][6],
            {"kind": 4, "speaker": "", "text": ""},
        )
        self.assertEqual(
            self._quest(1001)["beats"][7],
            {"kind": 8, "speaker": "乙", "text": "过场台词"},
        )
        self.assertIn("\ue0be", self._quest(1002)["beats"][1]["text"])

        # 精简 JSON：无多余空格、UTF-8 原文、单个换行结尾。
        catalog_text = (release_dir / "catalog.json").read_text(encoding="utf-8")
        self.assertEqual(catalog_text, _json_line(catalog) + "\n")
        quest_text = (release_dir / "quests" / "1001.json").read_text(
            encoding="utf-8"
        )
        self.assertEqual(quest_text, _json_line(self._quest(1001)) + "\n")

        self.assertEqual(result["chapters"], 3)
        self.assertEqual(result["main_chapters"], 2)
        self.assertEqual(result["category_chapters"], 1)
        self.assertEqual(result["quests"], 4)
        self.assertEqual(result["beats"], self.info["beats"])
        self.assertEqual(result["chars"], self.info["chars"])
        self.assertEqual(result["beat_kinds"], self.info["beat_kinds"])
        self.assertEqual(result["empty_names"], 1)
        self.assertEqual(result["files"], 5)
        self.assertGreater(result["bytes"], 0)
        self.assertEqual(result["manifest"], str(manifest_path.resolve()))
        self.assertEqual(
            result["catalog"],
            str((release_dir / "catalog.json").resolve()),
        )
        self.assertEqual(
            result["quests_dir"],
            str((release_dir / "quests").resolve()),
        )
        self.assertTrue((self.out / se.STATE_NAME).is_file())

        verified = se.verify_story(self.out)
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["release"], result["release"])
        self.assertEqual(verified["version"], "2026-12-19")
        self.assertEqual(verified["digest"], result["digest"])
        self.assertTrue(verified["manifest_points_to_release"])
        self.assertEqual(verified["chapters"], 3)
        self.assertEqual(verified["main_chapters"], 2)
        self.assertEqual(verified["category_chapters"], 1)
        self.assertEqual(verified["quests"], 4)
        self.assertEqual(verified["beats"], self.info["beats"])
        self.assertEqual(verified["chars"], self.info["chars"])
        self.assertEqual(verified["beat_kinds"], self.info["beat_kinds"])
        self.assertEqual(verified["empty_names"], 1)
        self.assertEqual(verified["files"], 5)
        self.assertEqual(verified["bytes"], result["bytes"])

    def test_repeat_import_is_idempotent(self):
        first = se.export_story(self.source, self.out, "2026-12-19")
        release_dir = self.out / first["release"]
        watched = [
            self.out / "manifest.json",
            self.out / se.STATE_NAME,
            release_dir / "catalog.json",
            release_dir / "quests" / "1001.json",
        ]
        before = {p: p.read_bytes() for p in watched}
        second = se.export_story(self.source, self.out, "2026-12-19")
        self.assertEqual(second["release"], first["release"])
        self.assertEqual(second["digest"], first["digest"])
        self.assertTrue(second["reused"])
        self.assertFalse(second["repaired"])
        self.assertFalse(second["manifest_changed"])
        self.assertEqual(second["previous_release"], first["release"])
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data, str(path))
        state = json.loads((self.out / se.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(state["history"], [first["release"]])
        self.assertEqual(state["current"], first["release"])
        self.assertEqual(list(state["releases"].keys()), [first["release"]])
        # 不产生重复发布目录。
        release_dirs = sorted(
            p.name
            for p in self.out.iterdir()
            if p.is_dir() and not p.name.startswith(".")
        )
        self.assertEqual(release_dirs, [first["release"]])

    def test_release_fingerprint_deterministic_and_sensitive(self):
        out_a = self.root / "out_a"
        out_b = self.root / "out_b"
        out_c = self.root / "out_c"
        out_v = self.root / "out_v"
        out_w = self.root / "out_w"

        first = se.export_story(self.source, out_a, "2026-12-19")
        same = se.export_story(self.source, out_b, "2026-12-19")
        self.assertEqual(same["release"], first["release"])
        self.assertEqual(same["digest"], first["digest"])
        self.assertEqual(
            (out_a / first["release"] / "catalog.json").read_bytes(),
            (out_b / same["release"] / "catalog.json").read_bytes(),
        )
        for quest_id in (1001, 1002, 1003, 1004):
            self.assertEqual(
                (
                    out_a / first["release"] / "quests" / ("%d.json" % quest_id)
                ).read_bytes(),
                (
                    out_b / same["release"] / "quests" / ("%d.json" % quest_id)
                ).read_bytes(),
            )

        # 相同内容、不同来源版本 -> release 改变。
        changed_version = se.export_story(self.source, out_v, "2026-12-19.1")
        self.assertNotEqual(changed_version["release"], first["release"])
        self.assertEqual(
            self._manifest(out_v)["version"], "2026-12-19.1"
        )

        # 相同来源版本、不同内容 -> release 改变。
        make_fixture(self.source, marker="changed")
        changed_content = se.export_story(self.source, out_c, "2026-12-19")
        self.assertNotEqual(changed_content["release"], first["release"])
        self.assertEqual(changed_content["version"], "2026-12-19")

        # 来源版本可含非 release 允许字符；自动清洗前缀，release 仍合法。
        weird = se.export_story(self.source, out_w, "7.35 特别版")
        self.assertEqual(weird["version"], "7.35 特别版")
        self.assertRegex(weird["release"], r"^[A-Za-z0-9_-]+$")
        self.assertEqual(weird["release"], "7-35-%s" % weird["digest"][:20])
        self.assertEqual(
            self._manifest(out_w),
            {
                "schema": 1,
                "release": weird["release"],
                "version": "7.35 特别版",
            },
        )

    def test_validate_version_and_release_naming(self):
        self.assertEqual(se.validate_version("  2026-12-19  "), "2026-12-19")
        for bad in ("", "   ", "a\nb", "a\x00b", "x" * 129, None, 123):
            with self.assertRaises(se.StoryExportError):
                se.validate_version(bad)
        digest = "a" * 64
        for version in ("2026-12-19", "7.35 特别版", "***", "a_b-c"):
            release = se.make_release(version, digest)
            self.assertRegex(release, r"^[A-Za-z0-9_-]+$")
            self.assertTrue(release.endswith(digest[:20]))
        with self.assertRaises(se.StoryExportError):
            se.make_release("v1", "not-a-digest")
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "   ")
        self.assertFalse((self.out / "manifest.json").exists())

    def test_rollback_retains_releases_and_steps_back(self):
        r1 = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        r2 = se.export_story(self.source, self.out, "v2")
        make_fixture(self.source, marker="v3")
        r3 = se.export_story(self.source, self.out, "v3")
        self.assertEqual(len({r1["release"], r2["release"], r3["release"]}), 3)
        state = json.loads((self.out / se.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(
            state["history"], [r1["release"], r2["release"], r3["release"]]
        )
        self.assertEqual(state["current"], r3["release"])
        manifest_before = (self.out / "manifest.json").read_bytes()

        rb1 = se.rollback_story(self.out)
        self.assertTrue(rb1["ok"])
        self.assertEqual(rb1["action"], "rollback")
        self.assertEqual(rb1["from"], r3["release"])
        self.assertEqual(rb1["to"], r2["release"])
        self.assertEqual(rb1["version"], "v2")
        self.assertTrue(rb1["manifest_changed"])
        self.assertEqual(
            self._manifest(),
            {"schema": 1, "release": r2["release"], "version": "v2"},
        )
        self.assertNotEqual((self.out / "manifest.json").read_bytes(), manifest_before)
        for item in (r1, r2, r3):
            self.assertTrue((self.out / item["release"]).is_dir())
        verified = se.verify_story(self.out)
        self.assertEqual(verified["release"], r2["release"])
        self.assertEqual(verified["version"], "v2")
        self.assertEqual(
            json.loads((self.out / se.STATE_NAME).read_text(encoding="utf-8"))[
                "history"
            ],
            [r1["release"], r2["release"], r3["release"]],
        )

        rb2 = se.rollback_story(self.out)
        self.assertEqual(rb2["from"], r2["release"])
        self.assertEqual(rb2["to"], r1["release"])
        self.assertEqual(self._manifest()["version"], "v1")
        self.assertTrue(se.verify_story(self.out)["ok"])
        with self.assertRaises(se.StoryExportError):
            se.rollback_story(self.out)

        # 回滚不删除历史发布；可用 --to 前滚。
        rb3 = se.rollback_story(self.out, to_release=r3["release"])
        self.assertEqual(rb3["from"], r1["release"])
        self.assertEqual(rb3["to"], r3["release"])
        self.assertEqual(self._manifest()["version"], "v3")
        self.assertEqual(
            rb3["releases_retained"],
            sorted([r1["release"], r2["release"], r3["release"]]),
        )
        self.assertTrue(se.verify_story(self.out)["ok"])
        with self.assertRaises(se.StoryExportError):
            se.rollback_story(self.out, to_release="does-not-exist")
        self.assertEqual(self._manifest()["release"], r3["release"])

        # 验证历史版本但不要求 manifest 指向它。
        old = se.verify_story(self.out, release=r2["release"])
        self.assertTrue(old["ok"])
        self.assertEqual(old["release"], r2["release"])
        self.assertFalse(old["manifest_points_to_release"])
        self.assertEqual(old["version"], "v2")

    def test_rollback_rejects_corrupt_target_without_switching(self):
        r1 = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        r2 = se.export_story(self.source, self.out, "v2")
        target_file = self.out / r1["release"] / "quests" / "1001.json"
        target_file.write_text("{}\n", encoding="utf-8")
        manifest_before = (self.out / "manifest.json").read_bytes()
        with self.assertRaises(se.StoryExportError):
            se.rollback_story(self.out)
        self.assertEqual((self.out / "manifest.json").read_bytes(), manifest_before)
        self.assertEqual(self._manifest()["release"], r2["release"])
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out, release=r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

    def test_rollback_history_after_rollback_then_new_export(self):
        # V1 -> V2 -> 回滚 V1 -> V3 -> 回滚应回到 V1（不是被回滚越过的 V2）。
        r1 = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        r2 = se.export_story(self.source, self.out, "v2")
        rb1 = se.rollback_story(self.out)
        self.assertEqual(rb1["from"], r2["release"])
        self.assertEqual(rb1["to"], r1["release"])
        self.assertEqual(
            self._state()["history"], [r1["release"], r2["release"]]
        )
        self.assertEqual(self._state()["current"], r1["release"])

        make_fixture(self.source, marker="v3")
        r3 = se.export_story(self.source, self.out, "v3")
        state = self._state()
        self.assertEqual(state["current"], r3["release"])
        # 从回滚后的 V1 分支导出：历史截到当前 V1 再追加 V3。
        self.assertEqual(state["history"], [r1["release"], r3["release"]])
        # 被越过的 V2 目录与状态元数据仍保留，可用 --to 显式选择。
        self.assertEqual(
            set(state["releases"]),
            {r1["release"], r2["release"], r3["release"]},
        )
        self.assertEqual(
            {
                p.name
                for p in self.out.iterdir()
                if p.is_dir() and not p.name.startswith(".")
            },
            {r1["release"], r2["release"], r3["release"]},
        )
        self.assertEqual(self._manifest()["release"], r3["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        old_v2 = se.verify_story(self.out, release=r2["release"])
        self.assertTrue(old_v2["ok"])
        self.assertEqual(old_v2["version"], "v2")
        self.assertFalse(old_v2["manifest_points_to_release"])

        rb2 = se.rollback_story(self.out)
        self.assertEqual(rb2["from"], r3["release"])
        self.assertEqual(rb2["to"], r1["release"])
        self.assertEqual(self._manifest()["release"], r1["release"])
        self.assertEqual(self._state()["current"], r1["release"])
        self.assertEqual(
            self._state()["history"], [r1["release"], r3["release"]]
        )
        self.assertEqual(
            rb2["releases_retained"],
            sorted([r1["release"], r2["release"], r3["release"]]),
        )
        self.assertTrue(se.verify_story(self.out)["ok"])

        # 显式选择被越过但保留的 V2：从当前 V1 分支激活（V3 是已回滚的前向项，
        # 移出活跃时间线但目录/元数据保留）；默认回滚应回到切换前的当前版本 V1。
        rb3 = se.rollback_story(self.out, to_release=r2["release"])
        self.assertEqual(rb3["from"], r1["release"])
        self.assertEqual(rb3["to"], r2["release"])
        self.assertEqual(
            rb3["history"], [r1["release"], r2["release"]]
        )
        self.assertEqual(self._manifest()["release"], r2["release"])
        self.assertEqual(self._manifest()["version"], "v2")
        self.assertEqual(self._state()["current"], r2["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        self.assertTrue(se.verify_story(self.out, release=r3["release"])["ok"])

        rb4 = se.rollback_story(self.out)
        self.assertEqual(rb4["to"], r1["release"])
        self.assertEqual(self._state()["current"], r1["release"])
        self.assertEqual(
            self._state()["history"], [r1["release"], r2["release"]]
        )
        with self.assertRaises(se.StoryExportError):
            se.rollback_story(self.out)
        # V3 仍保留并可显式选择。
        rb5 = se.rollback_story(self.out, to_release=r3["release"])
        self.assertEqual(rb5["to"], r3["release"])
        self.assertEqual(
            rb5["history"], [r1["release"], r3["release"]]
        )
        self.assertEqual(self._manifest()["release"], r3["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        rb6 = se.rollback_story(self.out)
        self.assertEqual(rb6["to"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

    def test_new_export_branch_after_explicit_rollback_keeps_history_selectable(self):
        r1 = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        r2 = se.export_story(self.source, self.out, "v2")
        make_fixture(self.source, marker="v3")
        r3 = se.export_story(self.source, self.out, "v3")
        # 显式切到更早的 V1：历史时间线保持 [V1,V2,V3]，当前指向 V1。
        rb = se.rollback_story(self.out, to_release=r1["release"])
        self.assertEqual(rb["to"], r1["release"])
        self.assertEqual(
            rb["history"], [r1["release"], r2["release"], r3["release"]]
        )
        # 从 V1 重新导出新分支 V4：V2/V3 从活跃历史截断但目录/元数据保留。
        make_fixture(self.source, marker="v4")
        r4 = se.export_story(self.source, self.out, "v4")
        state = self._state()
        self.assertEqual(state["history"], [r1["release"], r4["release"]])
        self.assertEqual(
            set(state["releases"]),
            {r1["release"], r2["release"], r3["release"], r4["release"]},
        )
        self.assertEqual(self._manifest()["release"], r4["release"])
        rb2 = se.rollback_story(self.out)
        self.assertEqual(rb2["to"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        # 显式选择不在当前时间线中的保留版本 V3：从当前 V1 分支激活，
        # 前向项 V4 移出活跃时间线但仍保留可显式选择；默认回滚回到 V1。
        rb3 = se.rollback_story(self.out, to_release=r3["release"])
        self.assertEqual(rb3["to"], r3["release"])
        self.assertEqual(
            rb3["history"], [r1["release"], r3["release"]]
        )
        self.assertEqual(self._manifest()["release"], r3["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        rb4 = se.rollback_story(self.out)
        self.assertEqual(rb4["to"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        for item in (r1, r2, r3, r4):
            self.assertTrue((self.out / item["release"]).is_dir())
            self.assertTrue(
                se.verify_story(self.out, release=item["release"])["ok"]
            )

    def test_explicit_off_timeline_rollback_returns_to_previous_current(self):
        r1 = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        r2 = se.export_story(self.source, self.out, "v2")
        make_fixture(self.source, marker="v3")
        r3 = se.export_story(self.source, self.out, "v3")
        # 显式回到 V1 后导出新分支 V4：历史 [V1,V4]，V2/V3 保留但不在时间线。
        se.rollback_story(self.out, to_release=r1["release"])
        make_fixture(self.source, marker="v4")
        r4 = se.export_story(self.source, self.out, "v4")
        self.assertEqual(
            self._state()["history"], [r1["release"], r4["release"]]
        )
        # 回到 V1（此时时间线上 V1 之后还有前向项 V4）。
        se.rollback_story(self.out)
        self.assertEqual(self._state()["current"], r1["release"])
        self.assertEqual(
            self._state()["history"], [r1["release"], r4["release"]]
        )
        # 显式选择不在时间线的 V2：放弃 V1 之后的前向项，历史变成 [V1,V2]；
        # 默认回滚应回到切换前的当前版本 V1（而不是旧前向项 V4）。
        rb = se.rollback_story(self.out, to_release=r2["release"])
        self.assertEqual(rb["to"], r2["release"])
        self.assertEqual(
            rb["history"], [r1["release"], r2["release"]]
        )
        self.assertEqual(self._manifest()["release"], r2["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        rb2 = se.rollback_story(self.out)
        self.assertEqual(rb2["to"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        for item in (r1, r2, r3, r4):
            self.assertTrue((self.out / item["release"]).is_dir())
            self.assertTrue(
                se.verify_story(self.out, release=item["release"])["ok"]
            )

    @unittest.skipIf(fcntl is None, "当前平台没有 fcntl.flock")
    def test_lock_acquire_failure_is_not_swallowed(self):
        with mock.patch("fcntl.flock", side_effect=OSError("lock busy")):
            with self.assertRaises(se.StoryExportError) as ctx:
                se.export_story(self.source, self.out, "v1")
        self.assertIn("锁", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, OSError)
        self.assertFalse((self.out / "manifest.json").exists())
        self.assertFalse((self.out / se.STATE_NAME).exists())
        self.assertEqual(
            [
                p.name
                for p in self.out.iterdir()
                if p.is_dir() and not p.name.startswith(".")
            ],
            [],
        )
        # 回滚路径同样不得吞掉锁失败：manifest/状态保持不变。
        first = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        second = se.export_story(self.source, self.out, "v2")
        manifest_before = (self.out / "manifest.json").read_bytes()
        state_before = (self.out / se.STATE_NAME).read_bytes()
        with mock.patch("fcntl.flock", side_effect=OSError("lock busy")):
            with self.assertRaises(se.StoryExportError) as ctx2:
                se.rollback_story(self.out)
        self.assertIn("锁", str(ctx2.exception))
        self.assertEqual((self.out / "manifest.json").read_bytes(), manifest_before)
        self.assertEqual((self.out / se.STATE_NAME).read_bytes(), state_before)
        self.assertEqual(self._manifest()["release"], second["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

    @unittest.skipIf(fcntl is None, "当前平台没有 fcntl.flock")
    def test_lock_release_failure_is_not_swallowed(self):
        real_flock = fcntl.flock
        calls = []

        def flaky_flock(fd, op):
            calls.append(op)
            if op == fcntl.LOCK_UN:
                raise OSError("unlock failed")
            return real_flock(fd, op)

        with mock.patch("fcntl.flock", side_effect=flaky_flock):
            with self.assertRaises(se.StoryExportError) as ctx:
                se.export_story(self.source, self.out, "v1")
        self.assertIn("锁", str(ctx.exception))
        self.assertIn(fcntl.LOCK_UN, calls)
        # 释放锁失败不改变已提交的数据，但要上报且后续校验一致。
        verified = se.verify_story(self.out)
        self.assertTrue(verified["ok"])
        self.assertEqual(self._state()["current"], verified["release"])
        self.assertEqual(self._manifest()["release"], verified["release"])

        # 回滚路径释放锁失败同样上报。
        make_fixture(self.source, marker="v2")
        second = se.export_story(self.source, self.out, "v2")
        calls.clear()
        with mock.patch("fcntl.flock", side_effect=flaky_flock):
            with self.assertRaises(se.StoryExportError) as ctx2:
                se.rollback_story(self.out)
        self.assertIn("锁", str(ctx2.exception))
        self.assertIn(fcntl.LOCK_UN, calls)
        self.assertEqual(
            self._manifest()["release"], verified["release"]
        )
        self.assertTrue(se.verify_story(self.out)["ok"])
        self.assertNotEqual(second["release"], verified["release"])

    def test_state_write_failure_leaves_consistent_output(self):
        state_path = self.out / se.STATE_NAME
        manifest_path = self.out / "manifest.json"
        real_write = se._atomic_write_bytes
        failed_state_calls = []

        def fail_state_write(path, data):
            if path == state_path and not failed_state_calls:
                failed_state_calls.append(path)
                raise OSError("simulated state write failure")
            return real_write(path, data)

        # 首次导出：状态文件写失败 -> 不产生 manifest/state 半成品。
        with mock.patch.object(
            se, "_atomic_write_bytes", side_effect=fail_state_write
        ):
            with self.assertRaises(OSError):
                se.export_story(self.source, self.out, "v1")
        self.assertEqual(len(failed_state_calls), 1)
        self.assertFalse(manifest_path.exists())
        self.assertFalse(state_path.exists())
        r1 = se.export_story(self.source, self.out, "v1")
        self.assertEqual(self._state()["history"], [r1["release"]])
        self.assertEqual(self._state()["current"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

        # 再次导出：状态写失败 -> V1 的 manifest/state 字节完全不变。
        make_fixture(self.source, marker="v2")
        manifest_before = manifest_path.read_bytes()
        state_before = state_path.read_bytes()
        failed_state_calls.clear()
        with mock.patch.object(
            se, "_atomic_write_bytes", side_effect=fail_state_write
        ):
            with self.assertRaises(OSError):
                se.export_story(self.source, self.out, "v2")
        self.assertEqual(len(failed_state_calls), 1)
        self.assertEqual(manifest_path.read_bytes(), manifest_before)
        self.assertEqual(state_path.read_bytes(), state_before)
        self.assertEqual(self._manifest()["release"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

        # 重试成功，历史只有 V1 -> V2。
        r2 = se.export_story(self.source, self.out, "v2")
        self.assertEqual(
            self._state()["history"], [r1["release"], r2["release"]]
        )
        self.assertEqual(self._manifest()["release"], r2["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

    def test_manifest_write_failure_restores_state(self):
        state_path = self.out / se.STATE_NAME
        manifest_path = self.out / "manifest.json"
        real_write = se._atomic_write_bytes
        failed_manifest_calls = []

        def fail_manifest_write(path, data):
            if path == manifest_path and not failed_manifest_calls:
                failed_manifest_calls.append(path)
                raise OSError("simulated manifest write failure")
            return real_write(path, data)

        # 首次导出：状态已写后 manifest 失败 -> 状态文件被回退删除。
        with mock.patch.object(
            se, "_atomic_write_bytes", side_effect=fail_manifest_write
        ):
            with self.assertRaises(OSError):
                se.export_story(self.source, self.out, "v1")
        self.assertEqual(len(failed_manifest_calls), 1)
        self.assertFalse(manifest_path.exists())
        self.assertFalse(state_path.exists())
        r1 = se.export_story(self.source, self.out, "v1")
        self.assertEqual(self._manifest()["release"], r1["release"])
        self.assertEqual(self._state()["history"], [r1["release"]])
        self.assertEqual(self._state()["current"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

        # 第二次导出：manifest 失败 -> 状态/ manifest 都回到 V1（字节一致）。
        make_fixture(self.source, marker="v2")
        manifest_before = manifest_path.read_bytes()
        state_before = state_path.read_bytes()
        failed_manifest_calls.clear()
        with mock.patch.object(
            se, "_atomic_write_bytes", side_effect=fail_manifest_write
        ):
            with self.assertRaises(OSError):
                se.export_story(self.source, self.out, "v2")
        self.assertEqual(len(failed_manifest_calls), 1)
        self.assertEqual(manifest_path.read_bytes(), manifest_before)
        self.assertEqual(state_path.read_bytes(), state_before)
        self.assertEqual(self._manifest()["release"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        r2 = se.export_story(self.source, self.out, "v2")
        self.assertEqual(
            self._state()["history"], [r1["release"], r2["release"]]
        )
        self.assertTrue(se.verify_story(self.out)["ok"])

        # 回滚：manifest 失败 -> 状态/manifest 都留在 V2。
        manifest_before = manifest_path.read_bytes()
        state_before = state_path.read_bytes()
        failed_manifest_calls.clear()
        with mock.patch.object(
            se, "_atomic_write_bytes", side_effect=fail_manifest_write
        ):
            with self.assertRaises(OSError):
                se.rollback_story(self.out)
        self.assertEqual(len(failed_manifest_calls), 1)
        self.assertEqual(manifest_path.read_bytes(), manifest_before)
        self.assertEqual(state_path.read_bytes(), state_before)
        self.assertEqual(self._manifest()["release"], r2["release"])
        self.assertEqual(self._state()["current"], r2["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])
        # 重试回滚成功到 V1。
        rb = se.rollback_story(self.out)
        self.assertEqual(rb["from"], r2["release"])
        self.assertEqual(rb["to"], r1["release"])
        self.assertEqual(self._manifest()["release"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

    def test_double_write_failure_recovers_on_next_operation(self):
        r1 = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        state_path = self.out / se.STATE_NAME
        manifest_path = self.out / "manifest.json"
        real_write = se._atomic_write_bytes
        state_calls = []

        def sabotage(path, data):
            if path == manifest_path:
                raise OSError("simulated manifest failure")
            if path == state_path:
                state_calls.append(path)
                if len(state_calls) >= 2:
                    raise OSError("simulated state restore failure")
            return real_write(path, data)

        # 状态写成功 -> manifest 写失败 -> 状态回退也失败；仅留下“状态领先 manifest”。
        with mock.patch.object(se, "_atomic_write_bytes", side_effect=sabotage):
            with self.assertRaises(se.StoryExportError) as ctx:
                se.export_story(self.source, self.out, "v2")
        self.assertIn("自动恢复", str(ctx.exception))
        self.assertEqual(len(state_calls), 2)
        self.assertEqual(self._manifest()["release"], r1["release"])
        broken_state = self._state()
        failed_release = broken_state["current"]
        self.assertNotEqual(failed_release, r1["release"])
        self.assertIn(failed_release, broken_state["releases"])
        self.assertTrue((self.out / failed_release).is_dir())
        # verify 在未恢复前会明确报告状态不一致。
        with self.assertRaises(se.StoryExportError) as verify_ctx:
            se.verify_story(self.out)
        self.assertIn("不一致", str(verify_ctx.exception))

        # 下一次导出以 manifest 为准恢复状态，并截断未被激活的 V2 分支。
        make_fixture(self.source, marker="v3")
        r3 = se.export_story(self.source, self.out, "v3")
        state = self._state()
        self.assertEqual(state["current"], r3["release"])
        self.assertEqual(state["history"], [r1["release"], r3["release"]])
        self.assertEqual(self._manifest()["release"], r3["release"])
        self.assertEqual(
            set(state["releases"]),
            {r1["release"], failed_release, r3["release"]},
        )
        self.assertTrue(se.verify_story(self.out)["ok"])
        # 失败导出留下的 release 目录与元数据仍可显式选择。
        rb = se.rollback_story(self.out, to_release=failed_release)
        self.assertEqual(rb["to"], failed_release)
        self.assertEqual(rb["history"], [r1["release"], r3["release"], failed_release])
        self.assertEqual(self._manifest()["release"], failed_release)
        self.assertTrue(se.verify_story(self.out)["ok"])
        self.assertTrue(se.verify_story(self.out, release=failed_release)["ok"])
        self.assertEqual(se.verify_story(self.out, release=failed_release)["version"], "v2")

    def test_rollback_recovers_when_state_is_ahead_of_manifest(self):
        r1 = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        r2 = se.export_story(self.source, self.out, "v2")
        # 模拟回滚在写完状态、切换 manifest 之前崩溃：state.current 已到 V1，manifest 仍是 V2。
        state_path = self.out / se.STATE_NAME
        state = self._state()
        state["current"] = r1["release"]
        state_path.write_text(_json_line(state) + "\n", encoding="utf-8")
        with self.assertRaises(se.StoryExportError) as verify_ctx:
            se.verify_story(self.out)
        self.assertIn("不一致", str(verify_ctx.exception))
        # 重试回滚：以 manifest 当前版本为基准，默认应回到 V1，并修复状态一致。
        rb = se.rollback_story(self.out)
        self.assertEqual(rb["from"], r2["release"])
        self.assertEqual(rb["to"], r1["release"])
        self.assertEqual(self._manifest()["release"], r1["release"])
        state = self._state()
        self.assertEqual(state["current"], r1["release"])
        self.assertEqual(state["history"], [r1["release"], r2["release"]])
        self.assertTrue(se.verify_story(self.out)["ok"])

    def test_rollback_write_failures_leave_or_recover_consistently(self):
        r1 = se.export_story(self.source, self.out, "v1")
        make_fixture(self.source, marker="v2")
        r2 = se.export_story(self.source, self.out, "v2")
        make_fixture(self.source, marker="v3")
        r3 = se.export_story(self.source, self.out, "v3")
        state_path = self.out / se.STATE_NAME
        manifest_path = self.out / "manifest.json"
        real_write = se._atomic_write_bytes

        # 状态文件写失败：manifest/state 都保持 V3 不变。
        manifest_before = manifest_path.read_bytes()
        state_before = state_path.read_bytes()
        with mock.patch.object(
            se,
            "_atomic_write_bytes",
            side_effect=OSError("simulated rollback state failure"),
        ):
            with self.assertRaises(OSError):
                se.rollback_story(self.out)
        self.assertEqual(manifest_path.read_bytes(), manifest_before)
        self.assertEqual(state_path.read_bytes(), state_before)
        self.assertEqual(self._manifest()["release"], r3["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

        # 状态写成功后 manifest 失败且状态回退也失败：留下“状态领先 manifest”，
        # 重试回滚应恢复一致并到达 V2。
        state_calls = []

        def sabotage(path, data):
            if path == manifest_path:
                raise OSError("simulated rollback manifest failure")
            if path == state_path:
                state_calls.append(path)
                if len(state_calls) >= 2:
                    raise OSError("simulated rollback state restore failure")
            return real_write(path, data)

        with mock.patch.object(se, "_atomic_write_bytes", side_effect=sabotage):
            with self.assertRaises(se.StoryExportError) as ctx:
                se.rollback_story(self.out)
        self.assertIn("自动恢复", str(ctx.exception))
        self.assertEqual(len(state_calls), 2)
        self.assertEqual(self._manifest()["release"], r3["release"])
        broken = self._state()
        self.assertEqual(broken["current"], r2["release"])
        self.assertEqual(
            broken["history"],
            [r1["release"], r2["release"], r3["release"]],
        )
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)

        # 重试回滚：以 manifest（V3）为当前，回到 V2 并修复状态。
        rb = se.rollback_story(self.out)
        self.assertEqual(rb["from"], r3["release"])
        self.assertEqual(rb["to"], r2["release"])
        self.assertEqual(self._manifest()["release"], r2["release"])
        state = self._state()
        self.assertEqual(state["current"], r2["release"])
        self.assertEqual(
            state["history"],
            [r1["release"], r2["release"], r3["release"]],
        )
        self.assertTrue(se.verify_story(self.out)["ok"])
        rb2 = se.rollback_story(self.out)
        self.assertEqual(rb2["to"], r1["release"])
        self.assertTrue(se.verify_story(self.out)["ok"])

    def test_verify_detects_tampering(self):
        result = se.export_story(self.source, self.out, "2026-12-19")
        release_dir = self.out / result["release"]
        manifest_path = self.out / "manifest.json"
        quest_path = release_dir / "quests" / "1001.json"
        catalog_path = release_dir / "catalog.json"
        state_path = self.out / se.STATE_NAME
        originals = {
            manifest_path: manifest_path.read_bytes(),
            quest_path: quest_path.read_bytes(),
            catalog_path: catalog_path.read_bytes(),
            state_path: state_path.read_bytes(),
        }
        self.assertTrue(se.verify_story(self.out)["ok"])

        # 篡改任务文本。
        tampered = json.loads(quest_path.read_text(encoding="utf-8"))
        tampered["beats"][0]["text"] = "被篡改"
        quest_path.write_text(_json_line(tampered) + "\n", encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        quest_path.write_bytes(originals[quest_path])

        # 任务文件缺失 / 多余文件 / 多余字段。
        quest_path.unlink()
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        quest_path.write_bytes(originals[quest_path])
        extra = release_dir / "quests" / "9999.json"
        extra.write_text("{}\n", encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        extra.unlink()

        # catalog 被改（含带扩展名 sheet 与结构错误）。
        bad_catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        bad_catalog["chapters"][0]["quests"][0]["sheet"] = "quest/001/Foo.qst"
        catalog_path.write_text(_json_line(bad_catalog) + "\n", encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        catalog_path.write_bytes(originals[catalog_path])

        # manifest 被改：多余字段 / 错误 schema / 错误 release。
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        bad_manifest = dict(manifest)
        bad_manifest["extra"] = True
        manifest_path.write_text(_json_line(bad_manifest) + "\n", encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        bad_manifest = dict(manifest)
        bad_manifest["schema"] = 2
        manifest_path.write_text(_json_line(bad_manifest) + "\n", encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        bad_manifest = dict(manifest)
        bad_manifest["release"] = "other-release"
        manifest_path.write_text(_json_line(bad_manifest) + "\n", encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        manifest_path.write_bytes(originals[manifest_path])

        # 状态文件损坏。
        state_path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        state_path.write_bytes(originals[state_path])

        # 额外根文件。
        junk = release_dir / "extra.txt"
        junk.write_text("x", encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        junk.unlink()

        self.assertTrue(se.verify_story(self.out)["ok"])

    def test_existing_release_corruption_is_repaired_on_reimport(self):
        first = se.export_story(self.source, self.out, "2026-12-19")
        release_dir = self.out / first["release"]
        (release_dir / "quests" / "1001.json").write_text(
            "{broken", encoding="utf-8"
        )
        with self.assertRaises(se.StoryExportError):
            se.verify_story(self.out)
        second = se.export_story(self.source, self.out, "2026-12-19")
        self.assertEqual(second["release"], first["release"])
        self.assertEqual(second["digest"], first["digest"])
        self.assertFalse(second["reused"])
        self.assertTrue(second["repaired"])
        self.assertFalse(second["manifest_changed"])
        self.assertEqual(second["previous_release"], first["release"])
        self.assertEqual(self._quest(1001), self.info["quests"][1001])
        state = json.loads((self.out / se.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(state["history"], [first["release"]])
        self.assertEqual(state["current"], first["release"])
        leftovers = [
            p.name for p in self.out.iterdir() if p.name.startswith(".corrupt-")
        ]
        self.assertEqual(leftovers, [])
        self.assertTrue(se.verify_story(self.out)["ok"])

    def test_qrd_parser_rejects_js_and_malformed_inputs(self):
        marker = self.root / "js-executed.marker"
        malicious_js = (
            "const fs = require('fs');\n"
            "fs.writeFileSync(%s, 'executed');\n"
            "QRD(1,[{\"q\":1001,\"name\":\"x\",\"sheet\":\"quest/001/x\","
            "\"beats\":[]}]);\n" % json.dumps(str(marker))
        )
        (self.source / "c001.js").write_text(malicious_js, encoding="utf-8")
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")
        self.assertFalse(marker.exists())
        self.assertFalse((self.out / "manifest.json").exists())

        # 合法 QRD 后附加 JS 也拒绝，且不执行。
        make_fixture(self.source)
        original = (self.source / "c001.js").read_text(encoding="utf-8")
        (self.source / "c001.js").write_text(
            original + "throw new Error('should not run');\n", encoding="utf-8"
        )
        with self.assertRaises(se.StoryExportError):
            se.parse_qrd_file(self.source / "c001.js")

        # JSON 负载中夹带 JS 表达式 / NaN / 重复键。
        make_fixture(self.source)
        (self.source / "c001.js").write_text(
            "QRD(1,[{\"q\":1001,\"name\":\"x\",\"sheet\":\"quest/001/x\","
            "\"beats\":[[3,\"\",\"\",\"\"+process.exit(1)]]}]);\n",
            encoding="utf-8",
        )
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")
        make_fixture(self.source)
        (self.source / "c001.js").write_text(
            "QRD(1,[{\"q\":1001,\"name\":\"x\",\"sheet\":\"quest/001/x\","
            "\"beats\":[[0,\"\",\"\",NaN]]}]);\n",
            encoding="utf-8",
        )
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")
        make_fixture(self.source)
        (self.source / "c001.js").write_text(
            "QRD(1,[{\"q\":1001,\"q\":1002,\"name\":\"x\","
            "\"sheet\":\"quest/001/x\",\"beats\":[]}]);\n",
            encoding="utf-8",
        )
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")

        # QRD 编号与索引不一致 / 缺少分号 / 额外 QRD 文件。
        make_fixture(self.source)
        original_qrd = (self.source / "c001.js").read_text(encoding="utf-8")
        (self.source / "c001.js").write_text(
            original_qrd.replace("QRD(1,", "QRD(2,", 1), encoding="utf-8"
        )
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")
        (self.source / "c001.js").write_text(
            original_qrd.rstrip().rstrip(";"), encoding="utf-8"
        )
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")
        make_fixture(self.source)
        _write_qrd(self.source / "c999.js", 999, [])
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")
        self.assertFalse((self.out / "manifest.json").exists())

    def test_source_validation_errors(self):
        # 索引缺失 / 非目录。
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.root / "missing", self.out, "v1")
        with self.assertRaises(se.StoryExportError):
            se.load_source_index(self.source / "index.json")

        original = (self.source / "index.json").read_text(encoding="utf-8")

        def write_index(obj):
            (self.source / "index.json").write_text(
                _json_line(obj) + "\n", encoding="utf-8"
            )

        idx = json.loads(original)
        idx["n_quests"] = 99
        write_index(idx)
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")

        idx = json.loads(original)
        idx["chapters"][0]["quests"] = 99
        write_index(idx)
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")

        idx = json.loads(original)
        idx["chapters"][0]["beats"] = 99
        write_index(idx)
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")

        idx = json.loads(original)
        idx["n_chapters"] = 9
        write_index(idx)
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")

        # sheet 重复。
        make_fixture(self.source)
        original_c001 = (self.source / "c001.js").read_text(encoding="utf-8")
        (self.source / "c001.js").write_text(
            original_c001.replace("quest/001/Bar", "quest/001/Foo", 1),
            encoding="utf-8",
        )
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")

        # 任务 id 重复（跨文件）。
        make_fixture(self.source)
        original_x = (self.source / "x001.js").read_text(encoding="utf-8")
        (self.source / "x001.js").write_text(
            original_x.replace('"q":1004', '"q":1001', 1), encoding="utf-8"
        )
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")

        # 非法 sheet（路径穿越）。
        make_fixture(self.source)
        (self.source / "c001.js").write_text(
            original_c001.replace("quest/001/Foo.qst", "../evil", 1),
            encoding="utf-8",
        )
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")

        # 非法的 beat（kind 使用布尔值而非整数）。
        make_fixture(self.source)
        raw = json.loads(
            (self.source / "c001.js").read_text(encoding="utf-8")[
                len("QRD(1,") : -3
            ]
        )
        raw[0]["beats"][2][0] = True
        _write_qrd(self.source / "c001.js", 1, raw)
        with self.assertRaises(se.StoryExportError):
            se.export_story(self.source, self.out, "v1")
        self.assertFalse((self.out / "manifest.json").exists())

    def test_normalize_sheet_and_parser_helpers(self):
        self.assertEqual(
            se.normalize_sheet("quest/001/Foo.qst"), "quest/001/Foo"
        )
        self.assertEqual(
            se.normalize_sheet("quest/001/Foo.tar.qst"), "quest/001/Foo"
        )
        self.assertEqual(
            se.normalize_sheet("quest/001/Foo"), "quest/001/Foo"
        )
        for bad in ("", " /x", "quest/../evil", "a\\b", "/abs", "a//b"):
            with self.assertRaises(se.StoryExportError):
                se.normalize_sheet(bad)
        payload = se.parse_qrd_file(self.source / "c001.js", 1)
        self.assertEqual(len(payload), 2)
        self.assertEqual(payload[0]["q"], 1001)
        with self.assertRaises(se.StoryExportError):
            se.parse_qrd_file(self.source / "c001.js", 99)
        self.assertTrue(
            str(se.DEFAULT_SOURCE)
            .replace("\\", "/")
            .endswith("ffxiv-story-reader/atlas/out/viewer/data/rd")
        )

    def test_cli_export_verify_rollback(self):
        script = Path(se.__file__).resolve()
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        def run_cli(*args, cwd=None):
            return subprocess.run(
                [sys.executable, str(script)] + list(args),
                capture_output=True,
                text=True,
                encoding="utf-8",
                cwd=str(cwd) if cwd else None,
                env=env,
            )

        # 省略 export 子命令的默认形式。
        proc = run_cli(
            "--source",
            str(self.source),
            "--out",
            str(self.out),
            "--version",
            "2026-12-19",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        exported = json.loads(proc.stdout)
        self.assertTrue(exported["ok"])
        self.assertEqual(exported["action"], "export")

        proc = run_cli("verify", "--out", str(self.out))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        verified = json.loads(proc.stdout)
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["release"], exported["release"])

        # 第二次导入：版本/内容不同。
        make_fixture(self.source, marker="v2")
        proc = run_cli(
            "export",
            "--source",
            str(self.source),
            "--out",
            str(self.out),
            "--version",
            "v2",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        second = json.loads(proc.stdout)
        self.assertNotEqual(second["release"], exported["release"])
        self.assertEqual(second["previous_release"], exported["release"])

        proc = run_cli("rollback", "--out", str(self.out))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rolled = json.loads(proc.stdout)
        self.assertEqual(rolled["action"], "rollback")
        self.assertEqual(rolled["to"], exported["release"])
        self.assertEqual(self._manifest()["release"], exported["release"])

        proc = run_cli(
            "verify", "--out", str(self.out), "--release", second["release"]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        old = json.loads(proc.stdout)
        self.assertTrue(old["ok"])
        self.assertFalse(old["manifest_points_to_release"])

        # 缺少必填来源版本 -> 非零退出；不产生新 manifest。
        manifest_before = (self.out / "manifest.json").read_bytes()
        proc = run_cli(
            "export", "--source", str(self.source), "--out", str(self.out)
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--version", proc.stderr)
        self.assertEqual((self.out / "manifest.json").read_bytes(), manifest_before)

        # 帮助信息列出三个子命令。
        proc = run_cli("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in ("export", "rollback", "verify"):
            self.assertIn(name, proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
