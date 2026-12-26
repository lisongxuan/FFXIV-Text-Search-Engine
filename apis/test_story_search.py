#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for apis/story_search.py (no network, no DB server, synthetic package).

Run from FFXIV-Text-Search-Engine/:
    apis/.venv/bin/python -m unittest apis/test_story_search.py -v
Real-package acceptance is documented in docs/story-search.md and is not required here.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import story_search as ss  # noqa: E402


# --------------------------------------------------------------------------- #
# Synthetic package fixture
# --------------------------------------------------------------------------- #

def _beats_101():
    return [
        (5, "", "任务甲"),
        (3, "阿尔菲诺", "水晶之光在这里。"),
        (3, "阿尔菲诺", "水晶之光在这里。"),          # 同任务不同位置重复行：必须都保留
        (0, "", "记录：仓库，\n非工作人员，禁止入内……"),
        (1, "", "调查书架的空栏"),                    # 正文含“空栏”，不是占位
        (2, "", "要说什么？"),
        (4, "", ""),                                   # 空文本，不索引
        (8, "雅·修特拉", "水晶之光 在此。"),
        (3, "测试员", "100% 纯水晶"),
        (3, "系统", "删除"),                           # 精确占位
        (3, "", "（★未使用／削除予定★）"),            # 占位
        (3, "", "（未使用/预计删除）"),                # 占位
        (3, "", "空栏"),                               # 精确占位
        (3, "", "  （★未使用／预定删除★） "),         # 占位（首尾空白）
        (3, "", "从未使用过祭器一样……"),              # 正文含“未使用”，不是占位
        (3, "测试员", "UPPER Case ABC 123"),
        (7, "CG 标题", ""),                            # 空文本，不索引
        (3, "测试员", "删除水晶"),                     # 正文含“删除”，不是精确占位
        (3, "", "   "),                                # 纯空白，视为空文本
        (3, "测试员", "符号 \"引号\" 和 100% 与 a_b 以及 图标\ue0be文本"),
        (3, "阿尔菲诺", "阿尔菲诺来了。"),
        (3, "雅·修特拉", "跨章水晶"),
    ]


def _beats_102():
    out = [(3, "阿尔菲诺", f"分页行 {i:02d} 重复测试") for i in range(45)]
    out.append((3, "", "   "))                          # 末尾空文本（不索引）
    return out


def _beats_103():
    return [
        (5, "", "任务丙"),
        (3, "阿尔菲诺", "第二章的水晶"),
        (8, "雅·修特拉", "第二章过场水晶"),
        (3, "其他角色", "第二章其他"),
    ]


def _beats_201():
    return [
        (5, "", "分类任务"),
        (3, "阿尔菲诺", "分类篇里的水晶"),
        (3, "其他角色", "分类篇里的重复测试"),
        (3, "阿尔菲诺", "分类篇第二行"),
    ]


def fixture_spec():
    """Return (catalog_chapters, quests) for the default synthetic package."""
    chapters = [
        {"id": 1, "title": "主线第一章", "quests": [101, 102]},
        {"id": 2, "title": "主线第二章", "quests": [103]},
        {"id": 10001, "title": "分类篇", "quests": [201]},
    ]
    quests = {
        101: {"name": "任务甲", "sheet": "quest/001/Test001_00001",
              "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in _beats_101()]},
        102: {"name": "任务乙", "sheet": "quest/001/Test001_00002",
              "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in _beats_102()]},
        103: {"name": "任务丙", "sheet": "quest/002/Test001_00003",
              "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in _beats_103()]},
        201: {"name": "分类任务", "sheet": "quest/003/Test001_00004",
              "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in _beats_201()]},
    }
    return chapters, quests


def characters_fixture_spec():
    """Return (catalog_chapters, quests) for /api/story/characters tests.

    Includes kind 3/8 speakers, system/placeholder/blank speakers, non-3/8 kinds,
    chapter boundaries, $name substring cases, and 25 one-line extras so pagination
    (20/page) and stable tie ordering are exercised.
    """
    chapters = [
        {"id": 1, "title": "主线第一章", "quests": [101, 102]},
        {"id": 2, "title": "主线第二章", "quests": [201]},
        {"id": 10001, "title": "分类篇", "quests": [301]},
    ]
    q101 = [
        (5, "", "任务甲"),
        (3, "阿尔菲诺", "甲A1"),
        (3, "阿尔菲诺", "甲A2"),
        (3, "阿尔菲诺", "甲A3"),
        (8, "阿尔菲诺", "甲A4"),
        (8, "雅·修特拉", "甲Y1"),
        (3, "雅·修特拉", "甲Y2"),
        (3, "测试员", "甲T1"),
        (3, "测试员", "甲T2"),
        (8, "测试员", "甲T3"),
        (3, "其他角色", "甲O1"),
        (3, "ALICE", "甲E1"),
        (3, "高个子的水妖族？", "甲W1"),
        (8, "●アルディス", "甲B1"),
        (3, "SAILORPANICVOICEA", "甲S1"),
        # 以下说话人应被过滤（系统/占位/纯符号/非 3/8/空文本占位等）
        (3, "方形通用系统", "系统甲1"),
        (3, "训练系统", "系统甲2"),
        (8, "SYSTEM_NONE_VOICE", "占位语音1"),
        (8, "SYSTEM", "系统旁白"),
        (8, "SYSTEM_000", "系统编号"),
        (8, "SONGALAMHIGO_NONE_VOICE", "占位歌"),
        (8, "ANNOUNCE", "播报"),
        (3, "MYSTERYVOICE", "神秘声音"),
        (8, "旁白", "旁白叙述"),
        (8, "LYSENARRATION", "旁白叙述2"),
        (8, "ARUHNSENNA_000_001", "内部占位"),
        (3, "？？？", "纯符号说话人"),
        (3, "", "空白说话人"),
        (3, "   ", "空白说话人2"),
        (0, "记录员", "日志正文"),
        (1, "任务员", "待办正文"),
        (2, "选项员", "选项正文"),
        (3, "系统", "删除"),                    # 文本占位 + 系统说话人
        (3, "占位角色", "（★未使用／削除予定★）"),  # 文本占位不入索引
        (3, "可疑占位", "空栏"),                 # 精确占位不入索引
    ]
    for i in range(1, 26):
        q101.append((3, f"配角{i:02d}", f"群演台词{i:02d}"))
    q102 = [
        (5, "", "任务乙"),
        (3, "阿尔菲诺", "乙A5"),
        (8, "雅·修特拉", "乙Y3"),
        (3, "测试员", "乙T4"),
        (3, "其他角色", "乙O2"),
        (3, "ALICE", "乙E2"),
        (3, "高个子的水妖族？", "乙W2"),
        (3, "方形通用系统", "系统乙1"),
        (0, "记录员", "日志正文2"),
    ]
    q201 = [
        (5, "", "任务丙"),
        (3, "阿尔菲诺", "丙A6"),
        (3, "雅·修特拉", "丙Y4"),
        (8, "雅·修特拉", "丙Y5"),
        (3, "其他角色", "丙O3"),
    ]
    q301 = [
        (5, "", "分类任务"),
        (3, "阿尔菲诺", "分类A7"),
        (8, "测试员", "分类T5"),
    ]
    quests = {
        101: {"name": "任务甲", "sheet": "quest/001/Char001_00001",
              "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in q101]},
        102: {"name": "任务乙", "sheet": "quest/001/Char001_00002",
              "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in q102]},
        201: {"name": "任务丙", "sheet": "quest/002/Char001_00003",
              "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in q201]},
        301: {"name": "分类任务", "sheet": "quest/003/Char001_00004",
              "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in q301]},
    }
    return chapters, quests


def appearances_fixture_spec():
    """Return (catalog_chapters, quests) for /api/story/appearances tests.

    30 quests in catalog order (ch1 24 + ch2 4 + category 2) with speaker 主角 in every
    quest, varying first-beat/lines, plus filtered system/placeholder/other-speaker rows.
    """
    chapters = [
        {"id": 1, "title": "主线第一章", "quests": [1001 + i for i in range(24)]},
        {"id": 2, "title": "主线第二章", "quests": [2001 + i for i in range(4)]},
        {"id": 10001, "title": "分类篇", "quests": [3001, 3002]},
    ]
    all_qids = [1001 + i for i in range(24)] + [2001 + i for i in range(4)] + [3001, 3002]
    quests = {}
    for idx, qid in enumerate(all_qids):
        name = "任务-%d" % qid
        if qid == 1001:
            # kind0/kind2 speaker rows、系统说话人、占位文本都不应进入 appearances；
            # 主角首句在 beat 2，另有 kind8 beat 6 一句 → lines=2, beat=2。
            beats = [
                (5, "", "任务-1001"),
                (0, "主角", "日志-主角-不计"),
                (3, "主角", "首句-1001"),
                (2, "主角", "选项-主角-不计"),
                (3, "方形通用系统", "系统不计"),
                (3, "主角", "（★未使用／削除予定★）"),
                (8, "主角", "过场-1001"),
                (3, "配角", "配角台词"),
            ]
        else:
            first_beat = 1 + (idx % 3)
            extra = (idx + 1) % 3
            beats = [(5, "", name)]
            for k in range(1, first_beat):
                beats.append((3, "配角", "填充-%d-%d" % (qid, k)))
            beats.append((8 if idx % 4 == 0 else 3, "主角", "首句-%d" % qid))
            for e in range(extra):
                beats.append((3, "配角", "间隙-%d-%d" % (qid, e)))
                beats.append((3, "主角", "补句-%d-%d" % (qid, e)))
            if qid == 1003:
                beats.append((3, "ALICE", "alice line"))
            if qid == 2001:
                beats.append((3, "第二章角色", "第二章角色甲"))
            if qid == 2003:
                beats.append((8, "第二章角色", "第二章角色乙"))
        quests[qid] = {"name": name, "sheet": "quest/001/App%05d" % qid,
                       "beats": [{"kind": k, "speaker": s, "text": t} for k, s, t in beats]}
    return chapters, quests


def write_package(root: Path, release: str = "rel-one", version: str = "7.0.0",
                  chapters=None, quests=None) -> Path:
    if chapters is None or quests is None:
        chapters, quests = fixture_spec()
    story = root / "story"
    release_dir = story / release
    quests_dir = release_dir / "quests"
    quests_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"schema": 1, "release": release, "version": version}
    (story / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    cat_chapters = []
    for ch in chapters:
        cat_quests = [{"id": qid, "name": quests[qid]["name"], "sheet": quests[qid]["sheet"]}
                      for qid in ch["quests"]]
        cat_chapters.append({"id": ch["id"], "title": ch["title"], "quests": cat_quests})
        for qid in ch["quests"]:
            q = quests[qid]
            payload = {"id": qid, "name": q["name"], "beats": q["beats"]}
            (quests_dir / f"{qid}.json").write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (release_dir / "catalog.json").write_text(
        json.dumps({"chapters": cat_chapters}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    return story


# --------------------------------------------------------------------------- #
# Pure functions
# --------------------------------------------------------------------------- #

class PureFunctionTests(unittest.TestCase):
    def test_fold_text(self):
        self.assertEqual(ss.fold_text("  A\n\tB\u3000 C  "), "a b c")
        self.assertEqual(ss.fold_text("水晶"), "水晶")
        self.assertEqual(ss.fold_text("  \n "), "")

    def test_encode_codepoints_roundtrip_shape(self):
        folded = "水a"
        enc = ss.encode_codepoints(folded)
        self.assertEqual(enc, "u06c34 u00061")
        self.assertEqual(ss.fts_phrase(folded), '"u06c34 u00061"')
        # 特殊字符也只会变成 uXXXXX token，没有引号/运算符注入面。
        dangerous = '" OR 1=1 -- %_*'
        phrase = ss.fts_phrase(ss.fold_text(dangerous))
        self.assertTrue(phrase.startswith('"u'))
        self.assertNotIn("OR", phrase)
        self.assertNotIn("%", phrase)

    def test_placeholder_matcher_precise(self):
        placeholders = [
            "（★未使用／削除予定★）", "（未使用/预计删除）", "（★未使用／预定删除★）",
            "（★未使用★）", "（★未使用／预计删除★）", "（★未使用／削除★）",
            "（预计删除/未使用）", "★未使用★", "（★未使用／削除予定★） ",
            "（★未使用／删除★）", "（★未使用／予定删除★）", "预计删除", "★削除予定★",
            " （★未使用／预定删除★） ", "空栏", "删除", " 删除 ",
        ]
        for text in placeholders:
            with self.subTest(text=text):
                self.assertTrue(ss.is_confirmed_placeholder(text))
        legit = [
            "调查书架的空栏",
            "向可可布奇报告完毕。为了查出雅雅凯的目的，调查咒术师行会的书架的空栏，确认被拿走的书。",
            "就像我们尊崇祖先的规矩，从未使用过祭器一样，\n我们可以把醉心祭器之力的人犯下了怎样的过错记录下来，\n把这当成新的戒律流传下去……我觉得这应该能行！",
            "删除水晶", "从未使用过祭器一样……", "空 栏", "空栏里有东西",
        ]
        for text in legit:
            with self.subTest(text=text):
                self.assertFalse(ss.is_confirmed_placeholder(text))

    def test_character_name_filter(self):
        excluded = [
            "", "   ", "？？？", "●",
            "方形通用系统", "训练系统", "系统",
            "SYSTEM", "SYSTEM_000", "SYSTEM_NONE_VOICE",
            "SONGALAMHIGO_NONE_VOICE",
            "ANNOUNCE", "MYSTERYVOICE", "旁白", "LYSENARRATION", "NARRATION",
            "ARUHNSENNA_000_001", "METEM_000_200", "VARIS_900_003",
            "空栏", "删除", "（★未使用／削除予定★）",
        ]
        for name in excluded:
            with self.subTest(name=name):
                self.assertTrue(ss.is_excluded_character_name(name))
        legit = [
            "阿尔菲诺", "雅·修特拉", "高个子的水妖族？", "●アルディス",
            "LAHABREAEORZEA", "HYDAELYN", "SAILORPANICVOICEA",
            "2B", "N-7000", "第789团辅祭 巴戈", "ALICE", "配角01",
            "M-017", "Omega", "refugee",
        ]
        for name in legit:
            with self.subTest(name=name):
                self.assertFalse(ss.is_excluded_character_name(name))


# --------------------------------------------------------------------------- #
# Index build / verify
# --------------------------------------------------------------------------- #

class BuildVerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="story-search-test-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)

    def test_build_real_counts_and_contract(self):
        story = write_package(self.tmp, "rel-one", "7.0.0")
        index_dir = self.tmp / "index"
        summary = ss.build_index(story, index_dir)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["release"], "rel-one")
        self.assertEqual(summary["version"], "7.0.0")
        self.assertFalse(summary["reused"])
        self.assertTrue(summary["pointer_changed"])
        self.assertEqual(summary["n_chapters"], 3)
        self.assertEqual(summary["n_groups"], 1)
        self.assertEqual(summary["n_quests"], 4)
        self.assertEqual(summary["n_beat_total"], 76)
        self.assertEqual(summary["n_placeholder_excluded"], 5)
        self.assertEqual(summary["n_excluded_empty"], 4)
        self.assertEqual(summary["n_indexed"], 67)
        pointer = json.loads((index_dir / "current.json").read_text(encoding="utf-8"))
        self.assertEqual(pointer["release"], "rel-one")
        self.assertEqual(pointer["index"], "releases/rel-one.sqlite")
        self.assertEqual(pointer["sha256"], summary["sha256"])
        db_path = index_dir / "releases" / "rel-one.sqlite"
        self.assertTrue(db_path.is_file())
        # 直接检查索引：占位行不入库；不同位置重复行都保留；beat 为原包零基下标。
        con = ss._sqlite_connect_ro(db_path)
        try:
            texts = [r[0] for r in con.execute("SELECT text FROM beats")]
            for forbidden in ["删除", "（★未使用／削除予定★）", "（未使用/预计删除）", "空栏",
                              "（★未使用／预定删除★）"]:
                self.assertNotIn(forbidden, texts)
            self.assertIn("调查书架的空栏", texts)
            self.assertIn("从未使用过祭器一样……", texts)
            self.assertIn("删除水晶", texts)
            dup = con.execute("SELECT bi, kind FROM beats WHERE qid=101 AND text=? ORDER BY bi",
                              ("水晶之光在这里。",)).fetchall()
            self.assertEqual([tuple(r) for r in dup], [(1, 3), (2, 3)])
            # 空 beat 被跳过后，后续 beat 仍保留原包下标（如 q101 beat 7 的 kind8）。
            row = con.execute("SELECT bi, kind FROM beats WHERE qid=101 AND text=?",
                              ("水晶之光 在此。",)).fetchone()
            self.assertEqual((row[0], row[1]), (7, 8))
            meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
            self.assertEqual(meta["release"], "rel-one")
            self.assertEqual(meta["version"], "7.0.0")
            self.assertEqual(meta["n_indexed"], "67")
            self.assertEqual(meta["placeholder_policy"], ss.PLACEHOLDER_POLICY)
        finally:
            con.close()
        verified = ss.verify_index(index_dir, story)
        self.assertTrue(verified["ok"])
        self.assertTrue(verified["bound_to_story"])
        self.assertEqual(verified["release"], "rel-one")
        self.assertEqual(verified["n_indexed"], 67)

    def test_rebuild_idempotent(self):
        story = write_package(self.tmp, "rel-one", "7.0.0")
        index_dir = self.tmp / "index"
        first = ss.build_index(story, index_dir)
        pointer_bytes = (index_dir / "current.json").read_bytes()
        db = index_dir / "releases" / "rel-one.sqlite"
        mtime = db.stat().st_mtime_ns
        second = ss.build_index(story, index_dir)
        self.assertTrue(second["reused"])
        self.assertFalse(second["pointer_changed"])
        self.assertEqual(second["sha256"], first["sha256"])
        self.assertEqual((index_dir / "current.json").read_bytes(), pointer_bytes)
        self.assertEqual(db.stat().st_mtime_ns, mtime)
        self.assertTrue(ss.verify_index(index_dir, story)["ok"])

    def test_reuse_requires_matching_builder_and_policy(self):
        """P3-2：同 release/digest 但 builder/policy 不符时不得复用旧索引，必须自动重建。"""
        story = write_package(self.tmp, "rel-one", "7.0.0")
        index_dir = self.tmp / "index"
        first = ss.build_index(story, index_dir)
        db_path = index_dir / "releases" / "rel-one.sqlite"
        pointer_path = index_dir / "current.json"
        expected = {
            "placeholder_policy": ss.PLACEHOLDER_POLICY,
            "builder_version": ss.BUILDER_VERSION,
            "builder": ss.BUILDER_NAME,
        }
        for key, stale_value in (
            ("placeholder_policy", "legacy-policy-v0"),
            ("builder_version", "0"),
            ("builder", "old-builder"),
        ):
            with self.subTest(meta_key=key):
                # 把索引 meta 改成旧语义值，并同步 pointer sha（模拟旧版程序留下的有效文件：
                # 旧复用逻辑会因 sha/digest 一致而直接复用，新逻辑必须因语义字段不匹配而重建）。
                conn = sqlite3.connect(str(db_path))
                try:
                    conn.execute("UPDATE meta SET value=? WHERE key=?", (stale_value, key))
                    conn.commit()
                finally:
                    conn.close()
                pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
                pointer["sha256"] = hashlib.sha256(db_path.read_bytes()).hexdigest()
                pointer_path.write_text(json.dumps(pointer, ensure_ascii=False), encoding="utf-8")
                rebuilt = ss.build_index(story, index_dir)
                self.assertFalse(rebuilt["reused"], key)
                self.assertEqual(rebuilt["release"], "rel-one")
                self.assertEqual(rebuilt["sha256"], first["sha256"])
                self.assertTrue(ss.verify_index(index_dir, story)["ok"])
                conn = ss._sqlite_connect_ro(db_path)
                try:
                    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
                finally:
                    conn.close()
                self.assertEqual(meta[key], expected[key])

    def test_corrupt_release_db_is_rebuilt(self):
        story = write_package(self.tmp, "rel-one", "7.0.0")
        index_dir = self.tmp / "index"
        first = ss.build_index(story, index_dir)
        db = index_dir / "releases" / "rel-one.sqlite"
        db.write_bytes(b"not a sqlite database")
        # 校验应失败；服务读取也应 503（在 API 测试覆盖）；再次 build 应自动修复。
        with self.assertRaises(ss.IndexUnavailable):
            ss.verify_index(index_dir)
        second = ss.build_index(story, index_dir)
        self.assertFalse(second["reused"])
        self.assertTrue(second["pointer_changed"])
        self.assertEqual(second["release"], "rel-one")
        self.assertTrue(ss.verify_index(index_dir, story)["ok"])

    def test_atomic_switch_new_release_keeps_old(self):
        story1 = write_package(self.tmp, "rel-one", "7.0.0")
        index_dir = self.tmp / "index"
        ss.build_index(story1, index_dir)
        # 新 release 包（目录名 rel-two），内容小改。
        chapters, quests = fixture_spec()
        quests[103]["beats"].append({"kind": 3, "speaker": "阿尔菲诺", "text": "第二版新增水晶"})
        root2 = self.tmp / "pkg2"
        story2 = write_package(root2, "rel-two", "7.0.1", chapters, quests)
        # 构建失败不应影响旧 current.json。
        bad = copy.deepcopy(quests)
        bad[103]["beats"][0] = {"kind": True, "speaker": "", "text": "bad"}  # kind 为 bool，非法
        bad_story = write_package(self.tmp / "pkgbad", "rel-bad", "7.0.2", chapters, bad)
        old_pointer = (index_dir / "current.json").read_bytes()
        with self.assertRaises(ss.PackageError):
            ss.build_index(bad_story, index_dir)
        self.assertEqual((index_dir / "current.json").read_bytes(), old_pointer)
        self.assertFalse((index_dir / "releases" / "rel-bad.sqlite").exists())
        self.assertEqual(list((index_dir / "releases").glob(".staging-*")), [])
        # 成功切换。
        second = ss.build_index(story2, index_dir)
        self.assertFalse(second["reused"])
        self.assertEqual(second["release"], "rel-two")
        pointer = json.loads((index_dir / "current.json").read_text(encoding="utf-8"))
        self.assertEqual(pointer["release"], "rel-two")
        self.assertTrue((index_dir / "releases" / "rel-one.sqlite").is_file())
        self.assertTrue((index_dir / "releases" / "rel-two.sqlite").is_file())
        self.assertTrue(ss.verify_index(index_dir, story2)["ok"])
        with self.assertRaises(ss.IndexUnavailable):
            ss.verify_index(index_dir, story1)      # 当前指针已不是 rel-one
        # 切回旧 release（再次 build story1，复用旧文件，指针原子切回）。
        back = ss.build_index(story1, index_dir)
        self.assertTrue(back["reused"])
        self.assertTrue(back["pointer_changed"])
        self.assertEqual(back["release"], "rel-one")
        self.assertTrue(ss.verify_index(index_dir, story1)["ok"])

    def test_package_validation_errors(self):
        base = write_package(self.tmp / "ok", "rel-one", "7.0.0")
        cases = []

        def clone(name):
            dst = self.tmp / name
            shutil.copytree(base, dst)
            return dst

        p = clone("bad-manifest-schema")
        m = json.loads((p / "manifest.json").read_text(encoding="utf-8"))
        m["schema"] = 2
        (p / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        cases.append(("schema", p))

        p = clone("bad-release")
        m = json.loads((p / "manifest.json").read_text(encoding="utf-8"))
        m["release"] = "../evil"
        (p / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        cases.append(("release", p))

        p = clone("missing-quest")
        (p / "rel-one" / "quests" / "103.json").unlink()
        cases.append(("missing", p))

        p = clone("extra-quest")
        (p / "rel-one" / "quests" / "999.json").write_text(
            json.dumps({"id": 999, "name": "x", "beats": []}), encoding="utf-8")
        cases.append(("extra", p))

        p = clone("bad-json")
        (p / "rel-one" / "quests" / "103.json").write_text("{not json", encoding="utf-8")
        cases.append(("json", p))

        p = clone("bad-beat")
        q = json.loads((p / "rel-one" / "quests" / "103.json").read_text(encoding="utf-8"))
        q["beats"][1]["text"] = 123
        (p / "rel-one" / "quests" / "103.json").write_text(json.dumps(q), encoding="utf-8")
        cases.append(("beat", p))

        p = clone("bad-name")
        q = json.loads((p / "rel-one" / "quests" / "103.json").read_text(encoding="utf-8"))
        q["name"] = "不一致"
        (p / "rel-one" / "quests" / "103.json").write_text(json.dumps(q), encoding="utf-8")
        cases.append(("name", p))

        p = clone("bad-question-id")
        q = json.loads((p / "rel-one" / "quests" / "103.json").read_text(encoding="utf-8"))
        q["id"] = 999
        (p / "rel-one" / "quests" / "103.json").write_text(json.dumps(q), encoding="utf-8")
        cases.append(("id", p))

        p = clone("dup-quest")
        cat = json.loads((p / "rel-one" / "catalog.json").read_text(encoding="utf-8"))
        cat["chapters"][0]["quests"].append(cat["chapters"][0]["quests"][0])
        (p / "rel-one" / "catalog.json").write_text(json.dumps(cat), encoding="utf-8")
        cases.append(("dup", p))

        for name, story in cases:
            with self.subTest(case=name):
                with self.assertRaises(ss.PackageError):
                    ss.build_index(story, self.tmp / "index")

    def test_verify_detects_tamper(self):
        story = write_package(self.tmp, "rel-one", "7.0.0")
        index_dir = self.tmp / "index"
        ss.build_index(story, index_dir)
        pointer_path = index_dir / "current.json"
        original = pointer_path.read_bytes()
        pointer = json.loads(original)
        pointer["sha256"] = "0" * 64
        pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
        with self.assertRaises(ss.IndexUnavailable):
            ss.verify_index(index_dir)
        pointer_path.write_bytes(original)
        # 静态包改一个字节内容（同 release）→ package_digest 不一致。
        chapters, quests = fixture_spec()
        changed = copy.deepcopy(quests)
        changed[103]["beats"][1]["text"] = "第二章的水晶（改）"
        changed_story = write_package(self.tmp / "changed", "rel-one", "7.0.0", chapters, changed)
        with self.assertRaises(ss.IndexUnavailable):
            ss.verify_index(index_dir, changed_story)
        # 换版本也拒绝。
        ver2_story = write_package(self.tmp / "ver2", "rel-one", "7.0.1", chapters, quests)
        with self.assertRaises(ss.IndexUnavailable):
            ss.verify_index(index_dir, ver2_story)

    def test_cli_build_verify_and_failure(self):
        story = write_package(self.tmp, "rel-one", "7.0.0")
        index_dir = self.tmp / "cli-index"
        script = str(HERE / "story_search.py")
        env = dict(os.environ, FFXIV_STORY_DIR=str(story), FFXIV_STORY_INDEX_DIR=str(index_dir))
        res = subprocess.run([sys.executable, script, "build", "--story", str(story),
                              "--index-dir", str(index_dir)], capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["release"], "rel-one")
        self.assertEqual(payload["n_indexed"], 67)
        res = subprocess.run([sys.executable, script, "verify", "--story", str(story),
                              "--index-dir", str(index_dir)], capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(json.loads(res.stdout)["bound_to_story"])
        # 缺参数失败并给出中文错误；不产生索引。
        bad_dir = self.tmp / "missing-index"
        res = subprocess.run([sys.executable, script, "verify", "--index-dir", str(bad_dir)],
                             capture_output=True, text=True, env=env)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("校验失败", res.stderr)
        # build 坏包失败。
        shutil.rmtree(story)
        res = subprocess.run([sys.executable, script, "build", "--story", str(story),
                              "--index-dir", str(bad_dir)], capture_output=True, text=True, env=env)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("构建失败", res.stderr)
        self.assertFalse((bad_dir / "current.json").exists())

    def test_verify_corrupt_story_inputs_are_friendly(self):
        """P3-3：静态包 catalog/任务文件损坏时 verify 应抛 PackageError/输出“校验失败”，不得 traceback。"""
        story = write_package(self.tmp / "pkg", "rel-one", "7.0.0")
        index_dir = self.tmp / "index"
        first = ss.build_index(story, index_dir)
        script = str(HERE / "story_search.py")
        catalog = story / "rel-one" / "catalog.json"
        valid_catalog = catalog.read_text(encoding="utf-8")

        def run_cli():
            return subprocess.run(
                [sys.executable, script, "verify", "--story", str(story),
                 "--index-dir", str(index_dir)],
                capture_output=True, text=True,
            )

        # 1) catalog 非法 JSON
        catalog.write_text("{not-json", encoding="utf-8")
        with self.assertRaises(ss.PackageError) as cm:
            ss.verify_index(index_dir, story)
        self.assertIn("catalog.json", str(cm.exception))
        res = run_cli()
        self.assertEqual(res.returncode, 1)
        self.assertIn("校验失败", res.stderr)
        self.assertIn("catalog.json", res.stderr)
        self.assertNotIn("Traceback", res.stderr)

        # 2) catalog 是合法 JSON 但结构损坏（quest id 非法）
        catalog.write_text(json.dumps({
            "chapters": [{"id": 1, "title": "x",
                          "quests": [{"id": "bad", "name": "n", "sheet": "s"}]}],
        }, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ss.PackageError) as cm:
            ss.verify_index(index_dir, story)
        self.assertIn("catalog", str(cm.exception))
        catalog.write_text(valid_catalog, encoding="utf-8")

        # 3) 任务文件缺失
        qpath = story / "rel-one" / "quests" / "103.json"
        qdata = qpath.read_bytes()
        qpath.unlink()
        with self.assertRaises(ss.PackageError) as cm:
            ss.verify_index(index_dir, story)
        self.assertIn("任务文件", str(cm.exception))
        res = run_cli()
        self.assertEqual(res.returncode, 1)
        self.assertIn("校验失败", res.stderr)
        self.assertNotIn("Traceback", res.stderr)
        qpath.write_bytes(qdata)
        self.assertTrue(ss.verify_index(index_dir, story)["ok"])
        self.assertEqual(first["release"], "rel-one")

    def test_verify_corrupt_index_meta_is_friendly(self):
        """P3-3：索引 meta 计数被破坏（非整数）时 verify 应抛 IndexUnavailable，而不是 ValueError traceback。"""
        story = write_package(self.tmp / "pkg", "rel-one", "7.0.0")
        index_dir = self.tmp / "index"
        ss.build_index(story, index_dir)
        db_path = index_dir / "releases" / "rel-one.sqlite"
        pointer_path = index_dir / "current.json"
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("UPDATE meta SET value='oops' WHERE key='n_indexed'")
            conn.commit()
        finally:
            conn.close()
        pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
        pointer["sha256"] = hashlib.sha256(db_path.read_bytes()).hexdigest()
        pointer_path.write_text(json.dumps(pointer, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ss.IndexUnavailable) as cm:
            ss.verify_index(index_dir)
        self.assertIn("元数据", str(cm.exception))
        script = str(HERE / "story_search.py")
        res = subprocess.run(
            [sys.executable, script, "verify", "--index-dir", str(index_dir)],
            capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("校验失败", res.stderr)
        self.assertNotIn("Traceback", res.stderr)


# --------------------------------------------------------------------------- #
# API tests
# --------------------------------------------------------------------------- #

class ApiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="story-search-api-"))
        cls.story = write_package(cls.tmp, "rel-one", "7.0.0")
        cls.index_dir = cls.tmp / "index"
        ss.build_index(cls.story, cls.index_dir)
        cls.app = ss.create_app(index_dir=cls.index_dir)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(str(cls.tmp), ignore_errors=True)

    def get(self, **params):
        return self.client.get("/api/story/search", query_string=params)

    def assert_ok(self, resp, total=None, page=1):
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.headers["Content-Type"], "application/json")
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        data = resp.get_json()
        self.assertEqual(list(data.keys()), ["release", "version", "total", "page", "items"])
        self.assertEqual(data["release"], "rel-one")
        self.assertEqual(data["version"], "7.0.0")
        self.assertEqual(data["page"], page)
        if total is not None:
            self.assertEqual(data["total"], total)
        for it in data["items"]:
            self.assertEqual(list(it.keys()), ["questId", "questName", "chapterId",
                                               "chapterTitle", "beat", "kind", "speaker", "text"])
            self.assertIsInstance(it["questId"], int)
            self.assertIsInstance(it["beat"], int)
            self.assertIsInstance(it["kind"], int)
            self.assertTrue(it["text"])
        return data

    def ids(self, data):
        return [(it["questId"], it["beat"]) for it in data["items"]]

    # ---- 基本契约 / 标题 / 排序 ----

    def test_title_and_story_order(self):
        data = self.assert_ok(self.get(q="任务"), total=3)
        self.assertEqual(self.ids(data), [(101, 0), (103, 0), (201, 0)])
        first = data["items"][0]
        self.assertEqual(first, {
            "questId": 101, "questName": "任务甲", "chapterId": 1,
            "chapterTitle": "主线第一章", "beat": 0, "kind": 5,
            "speaker": "", "text": "任务甲",
        })
        self.assertEqual(data["items"][2]["chapterId"], 10001)
        self.assertEqual(data["items"][2]["chapterTitle"], "分类篇")
        # 完整标题匹配；未命中返回 0 条、total=0。
        self.assertEqual(self.get(q="分类任务").get_json()["total"], 1)
        data = self.assert_ok(self.get(q="完全不存在的台词"), total=0)
        self.assertEqual(data["items"], [])

    def test_text_substrings_short_and_long(self):
        # 1 字有效、2 字有效、长句有效。
        self.assertEqual(self.assert_ok(self.get(q="晶"), total=9)["total"], 9)
        data = self.assert_ok(self.get(q="水晶"), total=9)
        self.assertEqual(self.ids(data), [(101, 1), (101, 2), (101, 7), (101, 8), (101, 17),
                                          (101, 21), (103, 1), (103, 2), (201, 1)])
        self.assertEqual(self.assert_ok(self.get(q="光"), total=3)["total"], 3)
        # 同任务不同位置重复行全部保留（不去重）。
        data = self.assert_ok(self.get(q="水晶之光在这里"), total=2)
        self.assertEqual(self.ids(data), [(101, 1), (101, 2)])
        self.assertEqual(data["items"][0]["text"], data["items"][1]["text"])
        # 跨章节顺序：先主章节，再分类篇（与 catalog 顺序一致）。
        data = self.assert_ok(self.get(q="水晶"), total=9)
        self.assertEqual([it["chapterId"] for it in data["items"]],
                         [1, 1, 1, 1, 1, 1, 2, 2, 10001])

    def test_whitespace_and_case_folding(self):
        # 原文“记录：仓库，\n非工作人员，禁止入内……”；折叠后换行变空格。
        data = self.assert_ok(self.get(q="仓库， 非工作人员"), total=1)
        self.assertEqual(self.ids(data), [(101, 3)])
        self.assertEqual(self.assert_ok(self.get(q="仓库，非工作人员"), total=0)["items"], [])
        self.assertEqual(self.assert_ok(self.get(q="  仓库，  非工作人员  "), total=1)["total"], 1)
        # ASCII 大小写不敏感；查询折叠空白。
        data = self.assert_ok(self.get(q="upper case abc"), total=1)
        self.assertEqual(self.ids(data), [(101, 15)])
        self.assertEqual(self.assert_ok(self.get(q="  UPPER   CASE   ABC  "), total=1)["total"], 1)
        # 私用区图标字符按原码点匹配（不替换/不忽略）。
        self.assertEqual(self.assert_ok(self.get(q="图标\ue0be文本"), total=1)["total"], 1)
        self.assertEqual(self.assert_ok(self.get(q="\ue0be"), total=1)["total"], 1)
        self.assertEqual(self.assert_ok(self.get(q="图标文本"), total=0)["total"], 0)

    def test_special_characters_are_literal(self):
        self.assertEqual(self.assert_ok(self.get(q="100%"), total=2)["total"], 2)
        self.assertEqual(self.assert_ok(self.get(q="a_b"), total=1)["total"], 1)
        self.assertEqual(self.assert_ok(self.get(q="符号 \"引号\""), total=1)["total"], 1)
        self.assertEqual(self.assert_ok(self.get(q='"'), total=1)["total"], 1)
        self.assertEqual(self.assert_ok(self.get(q="%"), total=2)["total"], 2)
        self.assertEqual(self.assert_ok(self.get(q="_"), total=1)["total"], 1)
        self.assertEqual(self.assert_ok(self.get(q="*"), total=0)["total"], 0)
        # FTS 运算符/引号/SQL 片段都按字面子串处理，不报错、不注入。
        for q in ["OR", "AND", "NOT", "NEAR", "a\"b", "' OR 1=1 --", "%' OR '1'='1",
                  "a*", "  ", "？", "（★未使用／削除予定★）"]:
            with self.subTest(q=q):
                resp = self.get(q=q)
                if q.strip():
                    data = self.assert_ok(resp)
                    self.assertIsInstance(data["total"], int)
                else:
                    self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.assert_ok(self.get(q="' OR 1=1 --"))["total"], 0)
        # 注入尝试后索引/数据仍正常。
        self.assertEqual(self.assert_ok(self.get(q="水晶"), total=9)["total"], 9)

    def test_placeholder_exclusion_and_legit_text(self):
        # 精确占位排除；正文中出现的同词保留。
        self.assertEqual(self.assert_ok(self.get(q="调查书架的空栏"), total=1)["total"], 1)
        self.assertEqual(self.assert_ok(self.get(q="空栏"), total=1)["total"], 1)
        self.assertEqual(self.assert_ok(self.get(q="未使用"), total=1)["total"], 1)
        self.assertEqual(self.ids(self.assert_ok(self.get(q="未使用"), total=1)), [(101, 14)])
        self.assertEqual(self.assert_ok(self.get(q="删除"), total=1)["total"], 1)
        self.assertEqual(self.ids(self.assert_ok(self.get(q="删除"), total=1)), [(101, 17)])
        for q in ["★未使用", "削除予定", "预计删除", "（★未使用／削除予定★）", "（未使用/预计删除）"]:
            with self.subTest(q=q):
                self.assertEqual(self.assert_ok(self.get(q=q), total=0)["items"], [])
        # 被排除的精确“空栏/删除/占位”没有以任何 kind 出现。
        all_texts = []
        for q in ["空栏", "删除", "未使用"]:
            all_texts += [it["text"] for it in self.assert_ok(self.get(q=q))["items"]]
        self.assertNotIn("空栏", all_texts)
        self.assertNotIn("删除", all_texts)
        self.assertNotIn("（★未使用／削除予定★）", all_texts)

    # ---- speaker / chapter ----

    def test_speaker_filter(self):
        # speaker 精确匹配；q 不匹配 speaker；1 个角色可单搜。
        a = self.assert_ok(self.get(speaker="阿尔菲诺"), total=51)
        self.assertEqual(len(a["items"]), 20)
        self.assertTrue(all(it["speaker"] == "阿尔菲诺" for it in a["items"]))
        self.assertEqual(self.ids(a)[:4], [(101, 1), (101, 2), (101, 20), (102, 0)])
        # q=角色名只搜正文：正文中出现“阿尔菲诺”的仅 beat20，说话人匹配不参与 q。
        q = self.assert_ok(self.get(q="阿尔菲诺"), total=1)
        self.assertEqual(self.ids(q), [(101, 20)])
        # 精确性：前缀、别名不匹配；空白/大小写折叠。
        self.assertEqual(self.assert_ok(self.get(speaker="阿尔菲"), total=0)["items"], [])
        self.assertEqual(self.assert_ok(self.get(speaker="  阿尔菲诺  "), total=51)["total"], 51)
        self.assertEqual(self.assert_ok(self.get(speaker="雅·修特拉"), total=3)["total"], 3)
        self.assertEqual(self.assert_ok(self.get(speaker="雅·修特拉"), total=3)["items"][0]["speaker"],
                         "雅·修特拉")
        self.assertEqual(self.assert_ok(self.get(q="雅·修特拉"), total=0)["items"], [])
        # 未收录/空 speaker：查询返回 0，不报错。
        self.assertEqual(self.assert_ok(self.get(speaker="不存在角色"), total=0)["items"], [])
        # q + speaker 取交集。
        both = self.assert_ok(self.get(q="水晶", speaker="阿尔菲诺"), total=4)
        self.assertEqual(self.ids(both), [(101, 1), (101, 2), (103, 1), (201, 1)])
        self.assertEqual(self.assert_ok(self.get(q="水晶", speaker="雅·修特拉"), total=3)["total"], 3)

    def test_chapter_filter_only_scopes_chapter(self):
        data = self.assert_ok(self.get(q="水晶", chapter=1), total=6)
        self.assertEqual(self.ids(data), [(101, 1), (101, 2), (101, 7), (101, 8), (101, 17), (101, 21)])
        self.assertTrue(all(it["chapterId"] == 1 for it in data["items"]))
        data = self.assert_ok(self.get(q="水晶", chapter=2), total=2)
        self.assertEqual(self.ids(data), [(103, 1), (103, 2)])
        data = self.assert_ok(self.get(q="水晶", chapter=10001), total=1)
        self.assertEqual(self.ids(data), [(201, 1)])
        # chapter 单独不能作为唯一查询条件；必须搭配 q 或 speaker。
        self.assertEqual(self.get(chapter=1).status_code, 400)
        # speaker + chapter；q + speaker + chapter。
        data = self.assert_ok(self.get(speaker="阿尔菲诺", chapter=1), total=48)
        self.assertEqual(data["items"][0]["chapterId"], 1)
        self.assertEqual(self.assert_ok(self.get(speaker="阿尔菲诺", chapter=10001), total=2)["total"], 2)
        data = self.assert_ok(self.get(q="水晶", speaker="阿尔菲诺", chapter=10001), total=1)
        self.assertEqual(self.ids(data), [(201, 1)])
        # chapter 字符串/空值：空串按未提供；字符串数字可接受。
        self.assertEqual(self.assert_ok(self.get(q="水晶", chapter="1"), total=6)["total"], 6)
        self.assertEqual(self.assert_ok(self.get(q="水晶", chapter=""), total=9)["total"], 9)

    # ---- 分页 / 排序 ----

    def test_pagination_story_order_and_total(self):
        q = "重复测试"
        p1 = self.assert_ok(self.get(q=q, page=1), total=46, page=1)
        p2 = self.assert_ok(self.get(q=q, page=2), total=46, page=2)
        p3 = self.assert_ok(self.get(q=q, page=3), total=46, page=3)
        p4 = self.assert_ok(self.get(q=q, page=4), total=46, page=4)
        self.assertEqual([len(p1["items"]), len(p2["items"]), len(p3["items"]), len(p4["items"])],
                         [20, 20, 6, 0])
        all_ids = self.ids(p1) + self.ids(p2) + self.ids(p3)
        self.assertEqual(len(all_ids), 46)
        self.assertEqual(len(set(all_ids)), 46)
        expected = [(102, i) for i in range(45)] + [(201, 2)]
        self.assertEqual(all_ids, expected)
        # 默认 page 为 1；重复请求同页结果、顺序一致。
        d = self.assert_ok(self.get(q=q))
        self.assertEqual(d["page"], 1)
        self.assertEqual(d["items"], p1["items"])
        self.assertEqual(self.get(q=q, page=2).get_json()["items"], p2["items"])
        # chapter 过滤下的分页。
        c1 = self.assert_ok(self.get(q=q, chapter=1, page=3), total=45, page=3)
        self.assertEqual(len(c1["items"]), 5)
        self.assertEqual(self.ids(c1), [(102, i) for i in range(40, 45)])
        # speaker-only 分页：51 条 → 20/20/11。
        s1 = self.assert_ok(self.get(speaker="阿尔菲诺", page=1), total=51, page=1)
        s2 = self.assert_ok(self.get(speaker="阿尔菲诺", page=2), total=51, page=2)
        s3 = self.assert_ok(self.get(speaker="阿尔菲诺", page=3), total=51, page=3)
        self.assertEqual([len(s1["items"]), len(s2["items"]), len(s3["items"])], [20, 20, 11])
        self.assertEqual(self.ids(s3)[0], (102, 37))
        self.assertEqual(self.ids(s3)[-1], (201, 3))
        # 超出末页：200、items=[]、total 不变、page 回显请求页。
        beyond = self.assert_ok(self.get(q="水晶", page=999), total=9, page=999)
        self.assertEqual(beyond["items"], [])
        # 大页码（≤MAX_PAGE）同样安全返回空；>MAX_PAGE 为 400。
        self.assertEqual(self.assert_ok(self.get(q="水晶", page=1000000000), total=9,
                                        page=1000000000)["items"], [])
        self.assertEqual(self.get(q="水晶", page=1000000001).status_code, 400)

    # ---- 参数校验 / 异常 ----

    def test_validation_errors(self):
        cases = [
            ({}, "missing_query", 400),
            ({"q": ""}, "missing_query", 400),
            ({"q": "   ", "speaker": "  "}, "missing_query", 400),
            ({"q": "水晶", "page": 0}, "bad_page", 400),
            ({"q": "水晶", "page": -1}, "bad_page", 400),
            ({"q": "水晶", "page": "abc"}, "bad_page", 400),
            ({"q": "水晶", "page": "1.5"}, "bad_page", 400),
            ({"q": "水晶", "page": "+1"}, "bad_page", 400),
            ({"q": "水晶", "page": "1000000001"}, "bad_page", 400),
            ({"q": "水晶", "chapter": "abc"}, "bad_chapter", 400),
            ({"q": "水晶", "chapter": "0"}, "bad_chapter", 400),
            ({"q": "水晶", "chapter": "-1"}, "bad_chapter", 400),
            ({"q": "水晶", "chapter": "190"}, "bad_chapter", 400),
            ({"q": "水晶", "chapter": "10012"}, "bad_chapter", 400),
            ({"q": "a" * 201}, "q_too_long", 400),
            ({"speaker": "阿尔菲诺" * 26}, "speaker_too_long", 400),
        ]
        for params, code, status in cases:
            with self.subTest(params=params):
                resp = self.get(**params)
                self.assertEqual(resp.status_code, status)
                payload = resp.get_json()
                self.assertEqual(payload["code"], code)
                self.assertIsInstance(payload["message"], str)
                self.assertTrue(payload["message"])
                self.assertEqual(resp.headers["Content-Type"], "application/json")
        # 边界：q 200 字符有效；speaker 100 字符有效。
        self.assert_ok(self.get(q="a" * 200), total=0)
        self.assert_ok(self.get(speaker="角" * 100), total=0)
        # 只有 speaker 空、q 有效时可搜。
        self.assert_ok(self.get(q="水晶", speaker="   "), total=9)
        # 未知 HTTP 方法 / 路径返回 JSON 错误。
        resp = self.client.put("/api/story/search", query_string={"q": "水晶"})
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp.get_json()["code"], "method_not_allowed")
        resp = self.client.get("/api/story/unknown")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.get_json()["code"], "not_found")
        # 成功响应字段顺序/类型见 assert_ok；错误响应包含前端读取的 message。
        self.assertIn("message", self.get(q="").get_json())

    # ---- 限定“只看已完成”模式（同 URL POST） ----

    def post_progress(self, path, body=None, *, params=None, raw=None,
                      content_type="application/json"):
        if raw is not None:
            data = raw
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        else:
            data = b""
        return self.client.post(path, query_string=params or {}, data=data,
                                content_type=content_type)

    def test_progress_mode_search_filters_before_count_and_pagination(self):
        rel = "rel-one"

        def post(quest_ids, **params):
            params.setdefault("q", "水晶")
            return self.post_progress(
                "/api/story/search",
                {"release": rel, "questIds": quest_ids},
                params=params,
            )

        base = self.assert_ok(self.get(q="水晶"), total=9)
        # 空数组：200 同包络、total=0、items=[]，绝不回退全库（GET 仍是 9）。
        empty = self.assert_ok(post([]), total=0)
        self.assertEqual(empty["items"], [])
        self.assertEqual(empty["release"], "rel-one")
        self.assertEqual(empty["version"], "7.0.0")
        self.assertEqual(self.assert_ok(self.get(q="水晶"), total=9)["total"], 9)
        # 任务子集：total/items 只包含已完成任务。
        d101 = self.assert_ok(post([101]), total=6)
        self.assertEqual(self.ids(d101), [(101, 1), (101, 2), (101, 7), (101, 8),
                                          (101, 17), (101, 21)])
        self.assertEqual(self.ids(self.assert_ok(post([103]), total=2)),
                         [(103, 1), (103, 2)])
        self.assertEqual(self.ids(self.assert_ok(post([201]), total=1)), [(201, 1)])
        self.assertEqual(self.assert_ok(post([102]), total=0)["items"], [])
        self.assertEqual(self.assert_ok(post([101, 201]), total=7)["total"], 7)
        # questIds 顺序无关、重复去重、额外字段忽略。
        dup = self.assert_ok(post([201, 101, 101]), total=7)
        self.assertEqual(dup["items"], self.assert_ok(post([101, 201]), total=7)["items"])
        extra = self.post_progress("/api/story/search",
                                   {"release": rel, "questIds": [101], "foo": "bar"},
                                   params={"q": "水晶"})
        self.assertEqual(self.assert_ok(extra, total=6)["total"], 6)
        # 全部任务：结果与普通 GET 完全一致（不是忽略过滤，而是集合确实全选）。
        all_d = self.assert_ok(post([101, 102, 103, 201]), total=9)
        self.assertEqual(all_d["items"], base["items"])
        # 关键：过滤发生在 COUNT/分页之前（q=重复测试 全量 46 → 只完成 102 时 45）。
        qrep = "重复测试"
        p1 = self.assert_ok(post([102], q=qrep, page=1), total=45, page=1)
        p2 = self.assert_ok(post([102], q=qrep, page=2), total=45, page=2)
        p3 = self.assert_ok(post([102], q=qrep, page=3), total=45, page=3)
        p4 = self.assert_ok(post([102], q=qrep, page=4), total=45, page=4)
        self.assertEqual([len(p1["items"]), len(p2["items"]), len(p3["items"]),
                          len(p4["items"])], [20, 20, 5, 0])
        self.assertEqual(self.ids(p1) + self.ids(p2) + self.ids(p3),
                         [(102, i) for i in range(45)])
        self.assertEqual(self.ids(self.assert_ok(post([201], q=qrep), total=1)),
                         [(201, 2)])
        both = self.assert_ok(post([102, 201], q=qrep, page=3), total=46, page=3)
        self.assertEqual(len(both["items"]), 6)
        # 过滤后第 3 页应等价于未过滤第 3 页（102 共 45 条 + 201 共 1 条）。
        self.assertEqual(both["items"], self.assert_ok(
            self.get(q=qrep, page=3), total=46, page=3)["items"])
        # 与 speaker/chapter 组合取交集。
        both_filters = self.assert_ok(
            post([101], q="水晶", speaker="阿尔菲诺", chapter=1), total=2)
        self.assertEqual(self.ids(both_filters), [(101, 1), (101, 2)])
        self.assertEqual(self.assert_ok(
            post([101], q="水晶", speaker="雅·修特拉"), total=2)["total"], 2)
        self.assertEqual(self.assert_ok(post([103], q="水晶", chapter=1), total=0)["items"], [])
        self.assertEqual(self.ids(self.assert_ok(
            post([103], q="水晶", chapter=2), total=2)), [(103, 1), (103, 2)])
        # POST 响应头与 CORS。
        r = post([101])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("POST", r.headers.get("Access-Control-Allow-Methods", ""))
        self.assertIn("Content-Type", r.headers.get("Access-Control-Allow-Headers", ""))

    def test_progress_post_errors_never_fallback_and_options_cors(self):
        rel = "rel-one"
        endpoints = [
            ("/api/story/search", {"q": "水晶"}),
            ("/api/story/characters", {}),
            ("/api/story/appearances", {"speaker": "阿尔菲诺"}),
        ]
        valid_ids = [101]
        for path, params in endpoints:
            with self.subTest(endpoint=path):
                # Content-Type 非 JSON → 415；不得当普通 GET/全库处理。
                r = self.post_progress(path, {"release": rel, "questIds": valid_ids},
                                       params=params, content_type="text/plain")
                self.assertEqual(r.status_code, 415)
                self.assertEqual(r.get_json()["code"], "unsupported_media_type")
                # 空/非法 JSON/非对象 body → 400 bad_body。
                for raw in (b"", b"{", b"[]", b'"x"', b"null", b"1"):
                    r = self.post_progress(path, raw=raw, params=params)
                    self.assertEqual(r.status_code, 400, raw)
                    self.assertEqual(r.get_json()["code"], "bad_body", raw)
                # release 缺失/类型/格式非法 → 400 bad_release。
                for body in (
                    {"questIds": valid_ids},
                    {"release": None, "questIds": valid_ids},
                    {"release": 123, "questIds": valid_ids},
                    {"release": "", "questIds": valid_ids},
                    {"release": "bad release!", "questIds": valid_ids},
                ):
                    r = self.post_progress(path, body, params=params)
                    self.assertEqual(r.status_code, 400, body)
                    self.assertEqual(r.get_json()["code"], "bad_release", body)
                # release 不匹配（过期）→ 409 stale_release；空数组也拒绝，不能回退全库。
                for ids in (valid_ids, []):
                    r = self.post_progress(path, {"release": "rel-old", "questIds": ids},
                                           params=params)
                    self.assertEqual(r.status_code, 409, ids)
                    payload = r.get_json()
                    self.assertEqual(payload["code"], "stale_release")
                    self.assertEqual(list(payload.keys()), ["message", "code"])
                    self.assertEqual(r.headers.get("Cache-Control"), "no-store")
                # questIds 缺失/非数组 → 400 bad_quest_ids。
                for body in (
                    {"release": rel},
                    {"release": rel, "questIds": None},
                    {"release": rel, "questIds": "101"},
                    {"release": rel, "questIds": 101},
                    {"release": rel, "questIds": {"101": True}},
                ):
                    r = self.post_progress(path, body, params=params)
                    self.assertEqual(r.status_code, 400, body)
                    self.assertEqual(r.get_json()["code"], "bad_quest_ids", body)
                # 非法元素：bool/float/string/0/负数/非安全整数/不存在 ID → 400。
                for bad_id in (True, 101.0, "101", 0, -1, 2 ** 53, 10 ** 100, 999999, 1):
                    r = self.post_progress(
                        path, {"release": rel, "questIds": [101, bad_id]}, params=params)
                    self.assertEqual(r.status_code, 400, bad_id)
                    self.assertEqual(r.get_json()["code"], "bad_quest_ids", bad_id)
                # 空数组合法 → 200 total=0、items=[]；page 回显；release/version 正确。
                r = self.post_progress(path, {"release": rel, "questIds": []},
                                       params={**params, "page": 2})
                self.assertEqual(r.status_code, 200)
                data = r.get_json()
                self.assertEqual(data["release"], "rel-one")
                self.assertEqual(data["version"], "7.0.0")
                self.assertEqual(data["total"], 0)
                self.assertEqual(data["page"], 2)
                self.assertEqual(data["items"], [])
                # 超 1 MiB → 413 payload_too_large（不解析/不查询全库）。
                huge = b'{"release":"rel-one","questIds":[' + b" " * (ss.MAX_PROGRESS_BODY_BYTES + 64) + b"]}"
                r = self.post_progress(path, raw=huge, params=params)
                self.assertEqual(r.status_code, 413)
                self.assertEqual(r.get_json()["code"], "payload_too_large")
                # 有合法 body 时，原 query 参数校验仍生效（不会被 body 短路成全库）。
                if path.endswith("/search"):
                    r = self.post_progress(path, {"release": rel, "questIds": []}, params={})
                    self.assertEqual(r.status_code, 400)
                    self.assertEqual(r.get_json()["code"], "missing_query")
                    for bad_params, code in (
                        ({"q": "水晶", "page": 0}, "bad_page"),
                        ({"q": "水晶", "page": "1000000001"}, "bad_page"),
                        ({"q": "水晶", "page": "9" * 5000}, "bad_page"),
                        ({"q": "水晶", "chapter": "abc"}, "bad_chapter"),
                        ({"q": "水晶", "chapter": "999999"}, "bad_chapter"),
                        ({"q": "水晶", "chapter": "9" * 5000}, "bad_chapter"),
                    ):
                        r = self.post_progress(path, {"release": rel, "questIds": [101]},
                                               params=bad_params)
                        self.assertEqual(r.status_code, 400, bad_params)
                        self.assertEqual(r.get_json()["code"], code, bad_params)
                elif path.endswith("/characters"):
                    for bad_params, code in (
                        ({"page": 0}, "bad_page"),
                        ({"page": "1000000001"}, "bad_page"),
                        ({"chapter": "abc"}, "bad_chapter"),
                        ({"chapter": "999999"}, "bad_chapter"),
                        ({"name": "名" * 101}, "name_too_long"),
                    ):
                        r = self.post_progress(path, {"release": rel, "questIds": [101]},
                                               params=bad_params)
                        self.assertEqual(r.status_code, 400, bad_params)
                        self.assertEqual(r.get_json()["code"], code, bad_params)
                else:
                    r = self.post_progress(path, {"release": rel, "questIds": []}, params={})
                    self.assertEqual(r.status_code, 400)
                    self.assertEqual(r.get_json()["code"], "missing_speaker")
                    for bad_params, code in (
                        ({"speaker": "阿尔菲诺", "page": 0}, "bad_page"),
                        ({"speaker": "阿尔菲诺", "page": "1000000001"}, "bad_page"),
                        ({"speaker": "阿尔菲诺", "page": "9" * 5000}, "bad_page"),
                        ({"speaker": "阿尔菲诺", "chapter": "abc"}, "bad_chapter"),
                        ({"speaker": "阿尔菲诺", "chapter": "999999"}, "bad_chapter"),
                        ({"speaker": "阿尔菲诺", "chapter": "9" * 5000}, "bad_chapter"),
                        ({"speaker": "名" * 101}, "speaker_too_long"),
                    ):
                        r = self.post_progress(path, {"release": rel, "questIds": [101]},
                                               params=bad_params)
                        self.assertEqual(r.status_code, 400, bad_params)
                        self.assertEqual(r.get_json()["code"], code, bad_params)
                # 错误响应均为 JSON {message, code}。
                r = self.post_progress(path, {"release": "rel-old", "questIds": []},
                                       params=params)
                payload = r.get_json()
                self.assertEqual(set(payload.keys()), {"message", "code"})
                self.assertTrue(payload["message"])
                self.assertEqual(r.headers["Content-Type"], "application/json")
        # 所有错误/空集之后普通 GET 仍正常，且全库未被污染或回退。
        self.assert_ok(self.get(q="水晶"), total=9)
        self.assertEqual(self.client.get("/api/story/characters").status_code, 200)
        self.assertEqual(self.client.get("/api/story/appearances",
                                         query_string={"speaker": "阿尔菲诺"}).status_code, 200)
        # OPTIONS 预检：允许 POST + Content-Type。
        pre = self.client.options(
            "/api/story/search",
            headers={"Origin": "http://example.test",
                     "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "content-type"},
        )
        self.assertEqual(pre.status_code, 200)
        self.assertEqual(pre.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("POST", pre.headers.get("Access-Control-Allow-Methods", ""))
        self.assertIn("Content-Type", pre.headers.get("Access-Control-Allow-Headers", ""))

    def test_health_and_cors(self):
        r = self.client.get("/api/story/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, "release": "rel-one", "version": "7.0.0",
                                        "n_indexed": 67})
        self.assertEqual(self.get(q="水晶").headers.get("Access-Control-Allow-Origin"), "*")
        # 可配置 CORS 白名单；不在白名单就不回 CORS 头。
        app2 = ss.create_app(index_dir=self.index_dir, cors_origins="http://allowed.test")
        c2 = app2.test_client()
        r = c2.get("/api/story/search?q=水晶", headers={"Origin": "http://allowed.test"})
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "http://allowed.test")
        self.assertEqual(r.headers.get("Vary"), "Origin")
        r = c2.get("/api/story/search?q=水晶", headers={"Origin": "http://other.test"})
        self.assertIsNone(r.headers.get("Access-Control-Allow-Origin"))


class CharacterApiTests(unittest.TestCase):
    """GET /api/story/characters：角色档案聚合、过滤、章节/名字/分页契约。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="story-characters-api-"))
        chapters, quests = characters_fixture_spec()
        cls.story = write_package(cls.tmp, "rel-chars", "7.1.0", chapters=chapters, quests=quests)
        cls.index_dir = cls.tmp / "index"
        ss.build_index(cls.story, cls.index_dir)
        cls.app = ss.create_app(index_dir=cls.index_dir)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(str(cls.tmp), ignore_errors=True)

    def get(self, **params):
        return self.client.get("/api/story/characters", query_string=params)

    def assert_characters(self, resp, total=None, page=1):
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.headers["Content-Type"], "application/json")
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        data = resp.get_json()
        self.assertEqual(list(data.keys()), ["release", "version", "total", "page", "items"])
        self.assertEqual(data["release"], "rel-chars")
        self.assertEqual(data["version"], "7.1.0")
        self.assertEqual(data["page"], page)
        if total is not None:
            self.assertEqual(data["total"], total)
        for it in data["items"]:
            self.assertEqual(list(it.keys()), ["name", "lines", "quests"])
            self.assertIsInstance(it["name"], str)
            self.assertIsInstance(it["lines"], int)
            self.assertIsInstance(it["quests"], int)
            self.assertGreater(it["lines"], 0)
            self.assertGreater(it["quests"], 0)
            self.assertLessEqual(it["quests"], it["lines"])
        return data

    def names(self, data):
        return [it["name"] for it in data["items"]]

    def test_default_all_sorted_and_system_placeholder_filtered(self):
        data = self.assert_characters(self.get(), total=33, page=1)
        self.assertEqual(self.names(data), [
            "阿尔菲诺", "测试员", "雅·修特拉", "其他角色", "ALICE", "高个子的水妖族？",
            "SAILORPANICVOICEA", "●アルディス",
        ] + [f"配角{i:02d}" for i in range(1, 13)])
        by_name = {it["name"]: it for it in data["items"]}
        self.assertEqual(by_name["阿尔菲诺"], {"name": "阿尔菲诺", "lines": 7, "quests": 4})
        self.assertEqual(by_name["测试员"], {"name": "测试员", "lines": 5, "quests": 3})
        self.assertEqual(by_name["雅·修特拉"], {"name": "雅·修特拉", "lines": 5, "quests": 3})
        self.assertEqual(by_name["其他角色"], {"name": "其他角色", "lines": 3, "quests": 3})
        self.assertEqual(by_name["ALICE"], {"name": "ALICE", "lines": 2, "quests": 2})
        self.assertEqual(by_name["高个子的水妖族？"],
                         {"name": "高个子的水妖族？", "lines": 2, "quests": 2})
        self.assertEqual(by_name["SAILORPANICVOICEA"],
                         {"name": "SAILORPANICVOICEA", "lines": 1, "quests": 1})
        self.assertEqual(by_name["●アルディス"], {"name": "●アルディス", "lines": 1, "quests": 1})
        self.assertEqual(by_name["配角01"], {"name": "配角01", "lines": 1, "quests": 1})
        # 第 2 页；第 3 页超末页。
        p2 = self.assert_characters(self.get(page=2), total=33, page=2)
        self.assertEqual(self.names(p2), [f"配角{i:02d}" for i in range(13, 26)])
        p3 = self.assert_characters(self.get(page=3), total=33, page=3)
        self.assertEqual(p3["items"], [])
        # 同名折叠匹配（无 q/speaker 参数）；空/纯空白/缺省 name 等价于全部。
        self.assertEqual(self.assert_characters(self.get(name=""), total=33)["items"], data["items"])
        self.assertEqual(self.assert_characters(self.get(name="   "), total=33)["items"],
                         data["items"])
        # 系统/占位/旁白/空/纯符号/占位 ID/非 3/8/文本占位均不出现在任何页。
        all_names = self.names(data) + self.names(p2)
        for excluded in [
            "方形通用系统", "训练系统", "SYSTEM", "SYSTEM_000", "SYSTEM_NONE_VOICE",
            "SONGALAMHIGO_NONE_VOICE", "ANNOUNCE", "MYSTERYVOICE", "旁白",
            "LYSENARRATION", "ARUHNSENNA_000_001", "？？？", "系统", "占位角色",
            "可疑占位", "记录员", "任务员", "选项员",
        ]:
            self.assertNotIn(excluded, all_names)
        for kept in ["阿尔菲诺", "雅·修特拉", "高个子的水妖族？", "●アルディス",
                     "SAILORPANICVOICEA"]:
            self.assertIn(kept, all_names)

    def test_name_substring_folding_and_literal_matching(self):
        data = self.assert_characters(self.get(name="阿尔菲诺"), total=1)
        self.assertEqual(data["items"][0], {"name": "阿尔菲诺", "lines": 7, "quests": 4})
        # 子串/大小写/空白折叠；中文子串。
        self.assertEqual(self.assert_characters(self.get(name="阿尔"), total=1)["items"][0]["name"],
                         "阿尔菲诺")
        self.assertEqual(self.assert_characters(self.get(name="修特"), total=1)["items"][0],
                         {"name": "雅·修特拉", "lines": 5, "quests": 3})
        self.assertEqual(self.assert_characters(self.get(name="alice"), total=1)["items"][0],
                         {"name": "ALICE", "lines": 2, "quests": 2})
        self.assertEqual(self.assert_characters(self.get(name="  ALICE  "), total=1)["items"][0]["name"],
                         "ALICE")
        self.assertEqual(self.assert_characters(self.get(name="高个子"), total=1)["items"][0],
                         {"name": "高个子的水妖族？", "lines": 2, "quests": 2})
        self.assertEqual(self.assert_characters(self.get(name="●"), total=1)["items"][0]["name"],
                         "●アルディス")
        data = self.assert_characters(self.get(name="配"), total=25)
        self.assertEqual(self.names(data), [f"配角{i:02d}" for i in range(1, 21)])
        p2 = self.assert_characters(self.get(name="配", page=2), total=25, page=2)
        self.assertEqual(self.names(p2), [f"配角{i:02d}" for i in range(21, 26)])
        # name 只匹配名字，不匹配正文；%/_ 按字面处理，不是通配符。
        self.assertEqual(self.assert_characters(self.get(name="甲A1"), total=0)["items"], [])
        self.assertEqual(self.assert_characters(self.get(name="水系"), total=0)["items"], [])
        self.assertEqual(self.assert_characters(self.get(name="%"), total=0)["items"], [])
        self.assertEqual(self.assert_characters(self.get(name="_"), total=0)["items"], [])
        # 系统/占位名字即使被 name 匹配也已被过滤；非 kind3/8 不出现在档案。
        for name in ["系统", "SYSTEM", "旁白", "ARUHNSENNA", "记录员", "任务员", "选项员",
                     "占位", "可疑"]:
            with self.subTest(name=name):
                self.assertEqual(self.assert_characters(self.get(name=name), total=0)["items"], [])
        # Flask 标准 URL 解码中文。
        resp = self.client.get("/api/story/characters?name=%E9%98%BF%E5%B0%94")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["items"][0]["name"], "阿尔菲诺")
        # 未知查询参数忽略。
        self.assertEqual(self.assert_characters(self.get(foo="bar"), total=33)["total"], 33)

    def test_chapter_filter_and_combination(self):
        # 章节可单独使用，不需要 q/speaker；默认/空 chapter 一样。
        c1 = self.assert_characters(self.get(chapter=1), total=33)
        self.assertEqual(self.names(c1)[:6], [
            "阿尔菲诺", "测试员", "雅·修特拉", "ALICE", "其他角色", "高个子的水妖族？",
        ])
        self.assertEqual(c1["items"][0], {"name": "阿尔菲诺", "lines": 5, "quests": 2})
        self.assertEqual(c1["items"][1], {"name": "测试员", "lines": 4, "quests": 2})
        self.assertEqual(c1["items"][2], {"name": "雅·修特拉", "lines": 3, "quests": 2})
        self.assertEqual(c1["items"][3], {"name": "ALICE", "lines": 2, "quests": 2})
        self.assertEqual(c1["items"][4], {"name": "其他角色", "lines": 2, "quests": 2})
        self.assertEqual(c1["items"][5], {"name": "高个子的水妖族？", "lines": 2, "quests": 2})
        self.assertEqual(self.assert_characters(self.get(chapter="1"), total=33)["total"], 33)
        self.assertEqual(self.assert_characters(self.get(chapter=""), total=33)["total"], 33)
        c1p2 = self.assert_characters(self.get(chapter=1, page=2), total=33, page=2)
        self.assertEqual(self.names(c1p2), [f"配角{i:02d}" for i in range(13, 26)])
        # 第二章只统计该章对白/过场；lines/quests 随之收窄，按 lines 降序、再名字。
        c2 = self.assert_characters(self.get(chapter=2), total=3)
        self.assertEqual(c2["items"], [
            {"name": "雅·修特拉", "lines": 2, "quests": 1},
            {"name": "其他角色", "lines": 1, "quests": 1},
            {"name": "阿尔菲诺", "lines": 1, "quests": 1},
        ])
        c10001 = self.assert_characters(self.get(chapter=10001), total=2)
        self.assertEqual(c10001["items"], [
            {"name": "测试员", "lines": 1, "quests": 1},
            {"name": "阿尔菲诺", "lines": 1, "quests": 1},
        ])
        # chapter + name 取交集；章节内无该角色返回 0。
        self.assertEqual(self.assert_characters(self.get(chapter=1, name="阿尔"), total=1)["items"],
                         [{"name": "阿尔菲诺", "lines": 5, "quests": 2}])
        self.assertEqual(self.assert_characters(self.get(chapter=1, name="alice"), total=1)["items"],
                         [{"name": "ALICE", "lines": 2, "quests": 2}])
        self.assertEqual(self.assert_characters(self.get(chapter=2, name="阿尔"), total=1)["items"],
                         [{"name": "阿尔菲诺", "lines": 1, "quests": 1}])
        self.assertEqual(self.assert_characters(self.get(chapter=2, name="配"), total=0)["items"], [])
        self.assertEqual(self.assert_characters(self.get(chapter=10001, name="测试"), total=1)["items"],
                         [{"name": "测试员", "lines": 1, "quests": 1}])
        # 章节内依然过滤系统/占位说话人。
        self.assertEqual(self.assert_characters(self.get(chapter=1, name="系统"), total=0)["items"], [])

    def test_pagination_validation_errors_headers_and_methods(self):
        # 超末页与最大页：200、items=[]、total 不变、page 回显。
        beyond = self.assert_characters(self.get(page=999), total=33, page=999)
        self.assertEqual(beyond["items"], [])
        self.assertEqual(self.assert_characters(self.get(page=1000000000), total=33,
                                                page=1000000000)["items"], [])
        cases = [
            ({"page": 0}, "bad_page", 400),
            ({"page": -1}, "bad_page", 400),
            ({"page": "abc"}, "bad_page", 400),
            ({"page": "1.5"}, "bad_page", 400),
            ({"page": "+1"}, "bad_page", 400),
            ({"page": "1000000001"}, "bad_page", 400),
            ({"page": "9" * 5000}, "bad_page", 400),
            ({"chapter": "abc"}, "bad_chapter", 400),
            ({"chapter": "0"}, "bad_chapter", 400),
            ({"chapter": "-1"}, "bad_chapter", 400),
            ({"chapter": "999"}, "bad_chapter", 400),
            ({"chapter": "10012"}, "bad_chapter", 400),
            ({"chapter": "9" * 5000}, "bad_chapter", 400),
            ({"name": "名" * 101}, "name_too_long", 400),
            ({"name": " " * 101}, "name_too_long", 400),
        ]
        for params, code, status in cases:
            with self.subTest(params=params):
                resp = self.get(**params)
                self.assertEqual(resp.status_code, status)
                payload = resp.get_json()
                self.assertEqual(payload["code"], code)
                self.assertIsInstance(payload["message"], str)
                self.assertTrue(payload["message"])
                self.assertEqual(resp.headers["Content-Type"], "application/json")
        # name 100 字符边界有效；query 参数不改变总数字段类型。
        self.assertEqual(self.assert_characters(self.get(name="名" * 100), total=0)["items"], [])
        # 响应头：CORS 默认 *、nosniff、no-store。
        r = self.get(name="阿尔")
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        # 方法/路径错误 JSON 契约。
        resp = self.client.put("/api/story/characters")
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp.get_json()["code"], "method_not_allowed")
        self.assertEqual(self.client.get("/api/story/unknown").get_json()["code"], "not_found")

    def test_progress_mode_filters_aggregation_before_pagination(self):
        rel = "rel-chars"

        def post(quest_ids, **params):
            return self.client.post(
                "/api/story/characters",
                query_string=params,
                data=json.dumps({"release": rel, "questIds": quest_ids},
                                ensure_ascii=False).encode("utf-8"),
                content_type="application/json",
            )

        base = self.assert_characters(self.get(), total=33)
        base_by_name = {it["name"]: it for it in base["items"]}
        self.assertEqual(base_by_name["阿尔菲诺"], {"name": "阿尔菲诺", "lines": 7, "quests": 4})
        # 空数组：200 空包络，绝不回退全库（page 回显，release/version 仍在）。
        empty = self.assert_characters(post([]), total=0, page=1)
        self.assertEqual(empty["items"], [])
        empty2 = self.assert_characters(post([], page=2), total=0, page=2)
        self.assertEqual(empty2["items"], [])
        self.assertEqual(self.assert_characters(self.get(), total=33)["total"], 33)
        # 只完成 q101：聚合在 GROUP BY 前过滤——lines/quests 收窄，分页仍基于过滤后结果。
        d101 = self.assert_characters(post([101]), total=33)
        p1 = {it["name"]: it for it in d101["items"]}
        self.assertEqual(p1["阿尔菲诺"], {"name": "阿尔菲诺", "lines": 4, "quests": 1})
        self.assertEqual(p1["测试员"], {"name": "测试员", "lines": 3, "quests": 1})
        self.assertEqual(p1["雅·修特拉"], {"name": "雅·修特拉", "lines": 2, "quests": 1})
        self.assertEqual(p1["其他角色"], {"name": "其他角色", "lines": 1, "quests": 1})
        self.assertEqual(p1["ALICE"], {"name": "ALICE", "lines": 1, "quests": 1})
        p2 = self.assert_characters(post([101], page=2), total=33, page=2)
        all101 = d101["items"] + p2["items"]
        self.assertEqual(len(all101), 33)
        base_all = base["items"] + self.assert_characters(self.get(page=2), total=33,
                                                          page=2)["items"]
        self.assertEqual({it["name"] for it in all101}, {it["name"] for it in base_all})
        self.assertIn({"name": "高个子的水妖族？", "lines": 1, "quests": 1}, all101)
        self.assertEqual(sum(it["lines"] for it in all101), 39)   # q101 的 kind3/8 有效行
        self.assertTrue(all(it["quests"] == 1 for it in all101))
        # 只完成 q102：仅 6 个角色；全部 lines=1、quests=1；系统/非3/8 仍不计。
        d102 = self.assert_characters(post([102]), total=6)
        self.assertEqual(len(d102["items"]), 6)
        self.assertTrue(all(it["lines"] == 1 and it["quests"] == 1 for it in d102["items"]))
        self.assertEqual({it["name"] for it in d102["items"]},
                         {"阿尔菲诺", "雅·修特拉", "测试员", "其他角色",
                          "ALICE", "高个子的水妖族？"})
        # 只完成 q201（第二章）：3 个角色，顺序与统计只针对该任务。
        d201 = self.assert_characters(post([201]), total=3)
        self.assertEqual(d201["items"], [
            {"name": "雅·修特拉", "lines": 2, "quests": 1},
            {"name": "其他角色", "lines": 1, "quests": 1},
            {"name": "阿尔菲诺", "lines": 1, "quests": 1},
        ])
        self.assertEqual(self.assert_characters(post([201], chapter=2), total=3)["items"],
                         d201["items"])
        self.assertEqual(self.assert_characters(post([201], chapter=1), total=0)["items"], [])
        # q101+q201：阿尔菲诺 5/2、雅·修特拉 4/2、测试员 3/1、其他角色 2/2；分页 20/13。
        d12 = self.assert_characters(post([201, 101]), total=33)
        self.assertEqual(self.names(d12)[:7], [
            "阿尔菲诺", "雅·修特拉", "测试员", "其他角色",
            "ALICE", "SAILORPANICVOICEA", "●アルディス",
        ])
        by12 = {it["name"]: it for it in d12["items"]}
        self.assertEqual(by12["阿尔菲诺"], {"name": "阿尔菲诺", "lines": 5, "quests": 2})
        self.assertEqual(by12["雅·修特拉"], {"name": "雅·修特拉", "lines": 4, "quests": 2})
        self.assertEqual(by12["测试员"], {"name": "测试员", "lines": 3, "quests": 1})
        self.assertEqual(by12["其他角色"], {"name": "其他角色", "lines": 2, "quests": 2})
        p12 = self.assert_characters(post([201, 101], page=2), total=33, page=2)
        self.assertEqual(len(d12["items"]), 20)
        self.assertEqual(len(p12["items"]), 13)
        self.assertEqual(len({it["name"] for it in d12["items"] + p12["items"]}), 33)
        # questIds 顺序无关、重复去重；全部任务结果与普通 GET 相同。
        dup = self.assert_characters(post([101, 102, 201, 101, 301]), total=33)
        self.assertEqual(dup["items"], base["items"])
        allp2 = self.assert_characters(post([301, 201, 102, 101], page=2), total=33, page=2)
        self.assertEqual(allp2["items"], self.assert_characters(self.get(page=2), total=33,
                                                                page=2)["items"])
        # name/chapter 与完成集合交集；聚合/过滤后再分页。
        self.assertEqual(self.assert_characters(post([101], name="阿尔"), total=1)["items"],
                         [{"name": "阿尔菲诺", "lines": 4, "quests": 1}])
        self.assertEqual(self.assert_characters(
            post([101, 201], name="阿尔", chapter=1), total=1)["items"],
            [{"name": "阿尔菲诺", "lines": 4, "quests": 1}])
        self.assertEqual(self.assert_characters(
            post([101], name="阿尔", chapter=2), total=0)["items"], [])
        self.assertEqual(self.assert_characters(
            post([101, 201], name="雅"), total=1)["items"],
            [{"name": "雅·修特拉", "lines": 4, "quests": 2}])
        self.assertEqual(self.assert_characters(post([101], name="ALICE"), total=1)["items"],
                         [{"name": "ALICE", "lines": 1, "quests": 1}])
        self.assertEqual(self.assert_characters(post([101], name="系统"), total=0)["items"], [])
        # 名字子串 + 完成集合：25 个配角只完成 q101 → 25 人，分页 20/5，均 1/1。
        pextra = self.assert_characters(post([101], name="配"), total=25)
        self.assertEqual(len(pextra["items"]), 20)
        self.assertTrue(all(it["lines"] == 1 and it["quests"] == 1 for it in pextra["items"]))
        pextra2 = self.assert_characters(post([101], name="配", page=2), total=25, page=2)
        self.assertEqual(self.names(pextra2), [f"配角{i:02d}" for i in range(21, 26)])
        self.assertEqual(self.assert_characters(post([102], name="配"), total=0)["items"], [])
        # 同一完成集合/chapter/name 的翻页复用过滤后聚合缓存；不同集合不串数据。
        repeat = self.assert_characters(post([101]), total=33)
        self.assertEqual(repeat["items"], d101["items"])
        repeat2 = self.assert_characters(post([101], page=2), total=33, page=2)
        self.assertEqual(repeat2["items"], p2["items"])
        self.assertEqual(self.assert_characters(post([102]), total=6)["items"], d102["items"])
        # POST 响应头/CORS 与 GET 一致。
        r = post([101])
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("POST", r.headers.get("Access-Control-Allow-Methods", ""))

    def test_characters_index_missing_503_and_release_switch_reload(self):
        tmp = Path(tempfile.mkdtemp(prefix="story-characters-bind-"))
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        index_dir = tmp / "index"
        app = ss.create_app(index_dir=index_dir)
        c = app.test_client()
        r = c.get("/api/story/characters")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.get_json()["code"], "index_unavailable")
        # 用真实合成包构建一次后可用，并含 33 个角色。
        ss.build_index(self.story, index_dir)
        r = c.get("/api/story/characters")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["release"], "rel-chars")
        self.assertEqual(r.get_json()["total"], 33)
        # 切到另一 release：角色缓存随 IndexState 快照刷新，不在旧 release 上锁存。
        chapters, quests = characters_fixture_spec()
        quests = {qid: q for qid, q in quests.items() if qid in (101, 102)}
        for qid in (101, 102):
            quests[qid]["beats"] = [b for b in quests[qid]["beats"]
                                    if b["speaker"] in ("阿尔菲诺", "测试员", "系统")
                                    or b["kind"] == 5]
        chapters2 = [{"id": 1, "title": "主线第一章", "quests": [101, 102]}]
        story2 = write_package(tmp / "story2", "rel-next", "8.0.0",
                               chapters=chapters2, quests=quests)
        ss.build_index(story2, index_dir)
        r = c.get("/api/story/characters")
        self.assertEqual(r.status_code, 200)
        payload = r.get_json()
        self.assertEqual(payload["release"], "rel-next")
        self.assertEqual(payload["version"], "8.0.0")
        self.assertEqual(payload["total"], 2)
        self.assertEqual([it["name"] for it in payload["items"]], ["阿尔菲诺", "测试员"])
        self.assertTrue(all(it["name"] not in ("方形通用系统", "系统") for it in payload["items"]))


class AppearanceApiTests(unittest.TestCase):
    """GET/POST /api/story/appearances：每任务一行、首次出场 bid 排序、过滤后统计/分页。"""

    ALL_QIDS = ([1001 + i for i in range(24)] + [2001 + i for i in range(4)] + [3001, 3002])

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="story-appearances-api-"))
        chapters, quests = appearances_fixture_spec()
        cls.story = write_package(cls.tmp, "rel-app", "7.2.0", chapters=chapters, quests=quests)
        cls.index_dir = cls.tmp / "index"
        ss.build_index(cls.story, cls.index_dir)
        cls.app = ss.create_app(index_dir=cls.index_dir)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(str(cls.tmp), ignore_errors=True)

    @classmethod
    def expected_main(cls, qid):
        """(lines, beat) for 主角 in qid (mirrors appearances_fixture_spec)."""
        if qid == 1001:
            return 2, 2
        idx = cls.ALL_QIDS.index(qid)
        return 1 + ((idx + 1) % 3), 1 + (idx % 3)

    def get(self, **params):
        return self.client.get("/api/story/appearances", query_string=params)

    def post(self, quest_ids, **params):
        return self.client.post(
            "/api/story/appearances",
            query_string=params,
            data=json.dumps({"release": "rel-app", "questIds": quest_ids},
                            ensure_ascii=False).encode("utf-8"),
            content_type="application/json",
        )

    def assert_appearances(self, resp, total=None, page=1):
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.headers["Content-Type"], "application/json")
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        data = resp.get_json()
        self.assertEqual(list(data.keys()), ["release", "version", "total", "page", "items"])
        self.assertEqual(data["release"], "rel-app")
        self.assertEqual(data["version"], "7.2.0")
        self.assertEqual(data["page"], page)
        if total is not None:
            self.assertEqual(data["total"], total)
        for it in data["items"]:
            self.assertEqual(list(it.keys()), ["questId", "questName", "chapterId",
                                               "chapterTitle", "lines", "beat"])
            self.assertIsInstance(it["questId"], int)
            self.assertIsInstance(it["chapterId"], int)
            self.assertIsInstance(it["lines"], int)
            self.assertIsInstance(it["beat"], int)
            self.assertGreater(it["lines"], 0)
            self.assertGreaterEqual(it["beat"], 0)
            self.assertIsInstance(it["questName"], str)
            self.assertIsInstance(it["chapterTitle"], str)
        return data

    def ids(self, data):
        return [it["questId"] for it in data["items"]]

    def test_get_order_lines_beat_and_chapter(self):
        all_p1 = self.assert_appearances(self.get(speaker="主角"), total=30, page=1)
        self.assertEqual(self.ids(all_p1), self.ALL_QIDS[:20])
        self.assertEqual(all_p1["items"][0], {
            "questId": 1001, "questName": "任务-1001", "chapterId": 1,
            "chapterTitle": "主线第一章", "lines": 2, "beat": 2,
        })
        for it in all_p1["items"]:
            self.assertEqual((it["lines"], it["beat"]), self.expected_main(it["questId"]),
                             it["questId"])
        all_p2 = self.assert_appearances(self.get(speaker="主角", page=2), total=30, page=2)
        self.assertEqual(self.ids(all_p2), self.ALL_QIDS[20:])
        by_qid = {it["questId"]: it for it in all_p1["items"] + all_p2["items"]}
        # 每任务一行：lines 是该任务内主角 kind3/8 行数；beat 是首句零基位置。
        self.assertEqual(by_qid[1001], {
            "questId": 1001, "questName": "任务-1001", "chapterId": 1,
            "chapterTitle": "主线第一章", "lines": 2, "beat": 2,
        })
        self.assertEqual(by_qid[2001], {
            "questId": 2001, "questName": "任务-2001", "chapterId": 2,
            "chapterTitle": "主线第二章", "lines": 2, "beat": 1,
        })
        self.assertEqual(by_qid[3001], {
            "questId": 3001, "questName": "任务-3001", "chapterId": 10001,
            "chapterTitle": "分类篇", "lines": 3, "beat": 2,
        })
        # 超页：200、items=[]、total 不变、page 回显。
        beyond = self.assert_appearances(self.get(speaker="主角", page=999), total=30, page=999)
        self.assertEqual(beyond["items"], [])
        # chapter 精确限定；chapter 下的分页同样在过滤后。
        c1 = self.assert_appearances(self.get(speaker="主角", chapter=1), total=24)
        self.assertEqual(self.ids(c1), self.ALL_QIDS[:20])
        c1p2 = self.assert_appearances(self.get(speaker="主角", chapter=1, page=2),
                                       total=24, page=2)
        self.assertEqual(self.ids(c1p2), self.ALL_QIDS[20:24])
        c2 = self.assert_appearances(self.get(speaker="主角", chapter=2), total=4)
        self.assertEqual(self.ids(c2), [2001, 2002, 2003, 2004])
        cat = self.assert_appearances(self.get(speaker="主角", chapter=10001), total=2)
        self.assertEqual(self.ids(cat), [3001, 3002])
        self.assertEqual(self.assert_appearances(
            self.get(speaker="主角", chapter="1"), total=24)["total"], 24)
        self.assertEqual(self.assert_appearances(
            self.get(speaker="主角", chapter=""), total=30)["total"], 30)
        # 按目录首次出场 bid 升序：跨章时 1024 在 2001 前（不是按 questId/名字/lines 排序）。
        p2_ids = self.ids(all_p2)
        self.assertEqual(p2_ids[:4], [1021, 1022, 1023, 1024])
        self.assertEqual(p2_ids[4:8], [2001, 2002, 2003, 2004])
        self.assertEqual(p2_ids[8:], [3001, 3002])

    def test_speaker_folding_exclusion_validation_and_headers(self):
        # 折叠空白/大小写；完整名精确匹配（无子串/别名）。
        self.assertEqual(self.assert_appearances(self.get(speaker="  主角  "), total=30)["total"], 30)
        self.assertEqual(self.assert_appearances(self.get(speaker="主"), total=0)["items"], [])
        alice = self.assert_appearances(self.get(speaker="ALICE"), total=1)
        self.assertEqual(alice["items"], [{
            "questId": 1003, "questName": "任务-1003", "chapterId": 1,
            "chapterTitle": "主线第一章", "lines": 1, "beat": 4,
        }])
        self.assertEqual(self.assert_appearances(self.get(speaker="alice"), total=1)["items"],
                         alice["items"])
        second = self.assert_appearances(self.get(speaker="第二章角色"), total=2)
        self.assertEqual(self.ids(second), [2001, 2003])
        self.assertEqual({it["beat"] for it in second["items"]}, {4})
        self.assertEqual(self.assert_appearances(self.get(speaker="第二章角色", chapter=2),
                                                 total=2)["total"], 2)
        self.assertEqual(self.assert_appearances(self.get(speaker="第二章角色", chapter=1),
                                                 total=0)["items"], [])
        # 未知角色、系统/占位说话人 → 200 total=0（不泄漏系统行）。
        for speaker in ("不存在的人", "方形通用系统", "SYSTEM", "旁白", "  "):
            with self.subTest(speaker=speaker):
                if not speaker.strip():
                    r = self.get(speaker=speaker)
                    self.assertEqual(r.status_code, 400)
                    self.assertEqual(r.get_json()["code"], "missing_speaker")
                else:
                    self.assertEqual(self.assert_appearances(
                        self.get(speaker=speaker), total=0)["items"], [])
        # 缺省/空 speaker → 400 missing_speaker；仅 chapter 也不行；未知查询参数忽略。
        for params in ({}, {"speaker": ""}, {"chapter": 1}):
            r = self.client.get("/api/story/appearances", query_string=params)
            self.assertEqual(r.status_code, 400, params)
            payload = r.get_json()
            self.assertEqual(payload["code"], "missing_speaker")
            self.assertTrue(payload["message"])
        self.assertEqual(self.assert_appearances(
            self.get(speaker="主角", foo="bar"), total=30)["total"], 30)
        # speaker 超长 / page / chapter 校验（与既有接口一致，超长数字不 500）。
        cases = [
            ({"speaker": "名" * 101}, "speaker_too_long"),
            ({"speaker": "主角", "page": 0}, "bad_page"),
            ({"speaker": "主角", "page": -1}, "bad_page"),
            ({"speaker": "主角", "page": "abc"}, "bad_page"),
            ({"speaker": "主角", "page": "1.5"}, "bad_page"),
            ({"speaker": "主角", "page": "+1"}, "bad_page"),
            ({"speaker": "主角", "page": "1000000001"}, "bad_page"),
            ({"speaker": "主角", "page": "9" * 5000}, "bad_page"),
            ({"speaker": "主角", "chapter": "abc"}, "bad_chapter"),
            ({"speaker": "主角", "chapter": "0"}, "bad_chapter"),
            ({"speaker": "主角", "chapter": "-1"}, "bad_chapter"),
            ({"speaker": "主角", "chapter": "999999"}, "bad_chapter"),
            ({"speaker": "主角", "chapter": "9" * 5000}, "bad_chapter"),
        ]
        for params, code in cases:
            with self.subTest(params=params):
                r = self.client.get("/api/story/appearances", query_string=params)
                self.assertEqual(r.status_code, 400)
                payload = r.get_json()
                self.assertEqual(payload["code"], code)
                self.assertIsInstance(payload["message"], str)
                self.assertEqual(list(payload.keys()), ["message", "code"])
        self.assertEqual(self.assert_appearances(self.get(speaker="名" * 100), total=0)["items"], [])
        # 响应头/CORS/方法/未知路径。
        r = self.get(speaker="主角")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("POST", r.headers.get("Access-Control-Allow-Methods", ""))
        pre = self.client.options(
            "/api/story/appearances",
            headers={"Origin": "http://example.test",
                     "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "content-type"},
        )
        self.assertEqual(pre.status_code, 200)
        self.assertEqual(pre.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("POST", pre.headers.get("Access-Control-Allow-Methods", ""))
        self.assertIn("Content-Type", pre.headers.get("Access-Control-Allow-Headers", ""))
        put = self.client.put("/api/story/appearances")
        self.assertEqual(put.status_code, 405)
        self.assertEqual(put.get_json()["code"], "method_not_allowed")
        self.assertEqual(self.client.get("/api/story/unknown").status_code, 404)

    def test_progress_mode_filters_before_aggregation_and_pagination(self):
        # 空数组：200 空包络，page 回显；绝不回退全库。
        empty = self.assert_appearances(self.post([], speaker="主角"), total=0)
        self.assertEqual(empty["items"], [])
        empty2 = self.assert_appearances(self.post([], speaker="主角", page=2), total=0, page=2)
        self.assertEqual(empty2["items"], [])
        # 单任务/多任务：lines/beat/total 只基于完成集合、排序仍按首次 bid 升序。
        only1001 = self.assert_appearances(self.post([1001], speaker="主角"), total=1)
        self.assertEqual(only1001["items"], [{
            "questId": 1001, "questName": "任务-1001", "chapterId": 1,
            "chapterTitle": "主线第一章", "lines": 2, "beat": 2,
        }])
        only2001 = self.assert_appearances(self.post([2001], speaker="主角"), total=1)
        self.assertEqual((only2001["items"][0]["lines"], only2001["items"][0]["beat"]), (2, 1))
        three = self.assert_appearances(self.post([3001, 2001, 1001], speaker="主角"), total=3)
        self.assertEqual(self.ids(three), [1001, 2001, 3001])
        got = {it["questId"]: (it["lines"], it["beat"]) for it in three["items"]}
        self.assertEqual(got, {1001: (2, 2), 2001: (2, 1), 3001: (3, 2)})
        dup_order = self.assert_appearances(
            self.post([1024, 1001, 2001, 1001], speaker="主角"), total=3)
        self.assertEqual(self.ids(dup_order), [1001, 1024, 2001])
        self.assertEqual((dup_order["items"][1]["lines"], dup_order["items"][1]["beat"]), (1, 3))
        # chapter 与完成集合取交集；无出场→0。
        c2 = self.assert_appearances(
            self.post([2004, 2001], speaker="主角", chapter=2), total=2)
        self.assertEqual(self.ids(c2), [2001, 2004])
        self.assertEqual(self.assert_appearances(
            self.post([2001, 2004], speaker="主角", chapter=1), total=0)["items"], [])
        self.assertEqual(self.assert_appearances(
            self.post([1001], speaker="第二章角色"), total=0)["items"], [])
        alice = self.assert_appearances(self.post([1003], speaker="ALICE"), total=1)
        self.assertEqual((alice["items"][0]["questId"], alice["items"][0]["lines"],
                          alice["items"][0]["beat"]), (1003, 1, 4))
        self.assertEqual(self.assert_appearances(
            self.post([1001], speaker="ALICE"), total=0)["items"], [])
        # 系统/占位说话人在限定模式下仍被过滤（不因完成集合而泄漏）。
        self.assertEqual(self.assert_appearances(
            self.post([1001], speaker="方形通用系统"), total=0)["items"], [])
        # 全量任务 IDs：与普通 GET 的过滤/排序/分页逐项一致。
        all_ids = list(self.ALL_QIDS)
        for page in (1, 2):
            g = self.assert_appearances(self.get(speaker="主角", page=page), total=30, page=page)
            p = self.assert_appearances(self.post(all_ids, speaker="主角", page=page),
                                        total=30, page=page)
            self.assertEqual(p, g)
        # POST 查询参数错误（有合法 body 时仍校验）；错误不回退全库。
        r = self.client.post("/api/story/appearances",
                             data=json.dumps({"release": "rel-app", "questIds": []}).encode(),
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["code"], "missing_speaker")
        for params, code in (
            ({"speaker": "主角", "page": 0}, "bad_page"),
            ({"speaker": "主角", "chapter": "abc"}, "bad_chapter"),
        ):
            r = self.post([1001], **params)
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.get_json()["code"], code)
        # POST 响应头/CORS。
        r = self.post([1001], speaker="主角")
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("POST", r.headers.get("Access-Control-Allow-Methods", ""))


class ApiIndexBindingTests(unittest.TestCase):
    """索引不可用 / 损坏 / 切换 release 时的服务行为（独立临时目录）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="story-search-bind-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)

    def test_missing_and_corrupt_index_returns_503(self):
        index_dir = self.tmp / "index"
        app = ss.create_app(index_dir=index_dir)
        c = app.test_client()
        r = c.get("/api/story/search?q=水晶")
        self.assertEqual(r.status_code, 503)
        payload = r.get_json()
        self.assertEqual(payload["code"], "index_unavailable")
        self.assertIsInstance(payload["message"], str)
        self.assertEqual(c.get("/api/story/health").status_code, 503)
        story = write_package(self.tmp, "rel-one", "7.0.0")
        ss.build_index(story, index_dir)
        r = c.get("/api/story/search?q=水晶")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["release"], "rel-one")
        # current.json 损坏 → 503；修复后恢复。
        pointer_path = index_dir / "current.json"
        original = pointer_path.read_bytes()
        pointer_path.write_text("{broken", encoding="utf-8")
        self.assertEqual(c.get("/api/story/search?q=水晶").status_code, 503)
        pointer_path.write_bytes(original)
        r = c.get("/api/story/search?q=水晶")
        self.assertEqual(r.status_code, 200)
        # sha256 被篡改 → 503；恢复。
        p = json.loads(original)
        p["sha256"] = "f" * 64
        pointer_path.write_text(json.dumps(p), encoding="utf-8")
        self.assertEqual(c.get("/api/story/search?q=水晶").status_code, 503)
        pointer_path.write_bytes(original)
        self.assertEqual(c.get("/api/story/search?q=水晶").status_code, 200)
        # DB 内容被破坏 → 503（重载或读取出错）；rebuild 后恢复。
        db = index_dir / "releases" / "rel-one.sqlite"
        db.write_bytes(b"garbage")
        self.assertEqual(c.get("/api/story/search?q=水晶").status_code, 503)
        ss.build_index(story, index_dir)
        self.assertEqual(c.get("/api/story/search?q=水晶").status_code, 200)

    def test_release_switch_reloads_and_preserves_old(self):
        index_dir = self.tmp / "index"
        story1 = write_package(self.tmp / "pkg1", "rel-one", "7.0.0")
        ss.build_index(story1, index_dir)
        app = ss.create_app(index_dir=index_dir)
        c = app.test_client()
        r = c.get("/api/story/search?q=任务")
        self.assertEqual(r.get_json()["release"], "rel-one")
        self.assertEqual(r.get_json()["version"], "7.0.0")
        # 新 release：总分篇/galaxy 内容不同。
        chapters, quests = fixture_spec()
        quests[103]["beats"].append({"kind": 3, "speaker": "阿尔菲诺", "text": "第二版新增水晶"})
        story2 = write_package(self.tmp / "pkg2", "rel-two", "7.0.1", chapters, quests)
        summary = ss.build_index(story2, index_dir)
        self.assertEqual(summary["release"], "rel-two")
        r = c.get("/api/story/search?q=水晶")
        data = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(data["release"], "rel-two")
        self.assertEqual(data["version"], "7.0.1")
        self.assertEqual(data["total"], 10)       # 9 + 1
        self.assertIn((103, 4), [(it["questId"], it["beat"]) for it in data["items"]])
        self.assertTrue((index_dir / "releases" / "rel-one.sqlite").is_file())
        # 不同 app 实例（读取同一目录）也立即看到新 release。
        app2 = ss.create_app(index_dir=index_dir)
        self.assertEqual(app2.test_client().get("/api/story/search?q=任务").get_json()["release"],
                         "rel-two")

    def test_import_uses_env_index_dir(self):
        story = write_package(self.tmp, "rel-one", "7.0.0")
        index_dir = self.tmp / "env-index"
        ss.build_index(story, index_dir)
        old = os.environ.get(ss.INDEX_DIR_ENV)
        os.environ[ss.INDEX_DIR_ENV] = str(index_dir)
        try:
            app = ss.create_app()
            self.assertEqual(app.config["STORY_SEARCH_INDEX_DIR"], str(index_dir))
            r = app.test_client().get("/api/story/search?q=任务")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["total"], 3)
        finally:
            if old is None:
                os.environ.pop(ss.INDEX_DIR_ENV, None)
            else:
                os.environ[ss.INDEX_DIR_ENV] = old


class IndexReloadRaceTests(unittest.TestCase):
    """P1-1：指针在 IndexManager 加载期间切换时不得锁存旧状态（注入式竞态回归）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="story-search-race-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.index_dir = self.tmp / "index"
        self.story1 = write_package(self.tmp / "pkg1", "rel-one", "7.0.0")
        ss.build_index(self.story1, self.index_dir)
        self.pointer_old = (self.index_dir / "current.json").read_bytes()
        chapters, quests = fixture_spec()
        quests[103]["beats"].append({"kind": 3, "speaker": "阿尔菲诺", "text": "第二版新增水晶"})
        self.story2 = write_package(self.tmp / "pkg2", "rel-two", "7.0.1", chapters, quests)
        ss.build_index(self.story2, self.index_dir)
        self.pointer_new = (self.index_dir / "current.json").read_bytes()
        self.assertNotEqual(self.pointer_old, self.pointer_new)
        self._write_pointer(self.pointer_old, 1_700_000_000_000_000_000)

    def _write_pointer(self, data: bytes, mtime_ns: int) -> None:
        target = self.index_dir / "current.json"
        tmp = self.index_dir / ".current.test.tmp"
        tmp.write_bytes(data)
        os.utime(tmp, ns=(mtime_ns, mtime_ns))
        os.replace(tmp, target)

    def test_pointer_switch_during_reload_retries_to_new_release(self):
        mgr = ss.IndexManager(self.index_dir)
        # 先加载旧 release（rel-one），建立缓存。
        self.assertEqual(mgr.state().release, "rel-one")
        # 让旧指针 stat 变化以触发重载（内容仍是旧 release）。
        self._write_pointer(self.pointer_old, 1_700_000_000_000_000_100)
        orig_loader = ss.load_current_pointer
        calls = {"n": 0}

        def racing_loader(index_dir):
            pointer = orig_loader(index_dir)
            calls["n"] += 1
            if calls["n"] == 1:
                # 旧指针读出后、旧 DB 加载/校验期间，current 被原子切到新 release。
                self._write_pointer(self.pointer_new, 1_700_000_000_000_000_200)
            return pointer

        ss.load_current_pointer = racing_loader
        try:
            state = mgr.state()
        finally:
            ss.load_current_pointer = orig_loader
        self.assertEqual(state.release, "rel-two")
        self.assertEqual(state.version, "7.0.1")
        self.assertGreaterEqual(calls["n"], 2)
        # 不能锁存旧状态：后续请求稳定返回新 release；再切回旧指针也应及时重载。
        self.assertEqual(mgr.state().release, "rel-two")
        self._write_pointer(self.pointer_old, 1_700_000_000_000_000_300)
        self.assertEqual(mgr.state().release, "rel-one")
        self._write_pointer(self.pointer_new, 1_700_000_000_000_000_400)
        self.assertEqual(mgr.state().release, "rel-two")

    def test_pointer_churn_is_bounded_and_not_cached(self):
        orig_loader = ss.load_current_pointer
        calls = {"n": 0}

        def churn_loader(index_dir):
            pointer = orig_loader(index_dir)
            calls["n"] += 1
            # 每次读指针后立即切到另一份（rel-one <-> rel-two），模拟持续切换。
            if pointer.get("release") == "rel-one":
                self._write_pointer(self.pointer_new, 1_700_000_000_000_001_000 + calls["n"] * 100)
            else:
                self._write_pointer(self.pointer_old, 1_700_000_000_000_001_000 + calls["n"] * 100)
            return pointer

        mgr = ss.IndexManager(self.index_dir)
        ss.load_current_pointer = churn_loader
        try:
            with self.assertRaises(ss.IndexUnavailable) as cm:
                mgr.state()
        finally:
            ss.load_current_pointer = orig_loader
        self.assertIn("重试", str(cm.exception))
        self.assertEqual(calls["n"], ss.POINTER_RELOAD_ATTEMPTS)
        # 重试耗尽不缓存失败：指针稳定后下一次请求必须恢复（当前指针在最后一次 churn 已指向 rel-two）。
        self._write_pointer(self.pointer_new, 1_700_000_000_000_002_000)
        self.assertEqual(mgr.state().release, "rel-two")


if __name__ == "__main__":
    unittest.main(verbosity=2)
