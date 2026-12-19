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
        resp = self.client.post("/api/story/search", query_string={"q": "水晶"})
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp.get_json()["code"], "method_not_allowed")
        resp = self.client.get("/api/story/unknown")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.get_json()["code"], "not_found")
        # 成功响应字段顺序/类型见 assert_ok；错误响应包含前端读取的 message。
        self.assertIn("message", self.get(q="").get_json())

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
