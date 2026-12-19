#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""story_translations.py 的单元测试（仅标准库）。"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import story_translations as st


RELEASE = "2026-10-06-0000-0000-test"
Q1 = 1001
Q2 = 1002
SHEET1 = "quest/001/Test_001"
SHEET2 = "quest/002/Empty_002"


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def _write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for obj in rows:
            handle.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _write_csv(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerows(rows)


def _read_csv(path: Path):
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle))


def _hash_tree(root: Path):
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def make_fixture(root: Path):
    """构造最小但覆盖全部可译文 kind 的已发布剧情包 + 上游 + 三语 CSV。"""
    story = root / "story"
    reader = root / "reader"
    mix = root / "mix"
    release_dir = story / RELEASE

    _write_json(
        story / "manifest.json",
        {
            "schema": 1,
            "release": RELEASE,
            "version": "2026.10.06.0000.0000",
        },
    )
    _write_json(
        release_dir / "catalog.json",
        {
            "chapters": [
                {
                    "id": 1,
                    "title": "测试章",
                    "quests": [
                        {"id": Q1, "name": "测试任务", "sheet": SHEET1},
                        {"id": Q2, "name": "", "sheet": SHEET2},
                    ],
                }
            ]
        },
    )
    q1_beats = [
        {"kind": 5, "speaker": "", "text": "测试任务"},
        {"kind": 0, "speaker": "", "text": "日志一"},
        {"kind": 1, "speaker": "", "text": "待办一"},
        {"kind": 2, "speaker": "", "text": "要开始吗？"},
        {"kind": 2, "speaker": "", "text": ""},
        {"kind": 2, "speaker": "", "text": "确定？"},
        {"kind": 3, "speaker": "甲", "text": "你好，冒险者。"},
        {"kind": 3, "speaker": "乙", "text": "缺英文台词"},
        {"kind": 3, "speaker": "", "text": "未定序台词"},
        {"kind": 3, "speaker": "甲", "text": "过场旁白\\n第二行"},
        {"kind": 4, "speaker": "", "text": ""},
        {"kind": 8, "speaker": "甲", "text": "过场一"},
        {"kind": 8, "speaker": "甲", "text": "过场二\u3000换行"},
        {"kind": 6, "speaker": "", "text": ""},
        {"kind": 7, "speaker": "2.0 片尾 CG", "text": ""},
    ]
    _write_json(
        release_dir / "quests" / ("%d.json" % Q1),
        {"id": Q1, "name": "测试任务", "beats": q1_beats},
    )
    _write_json(
        release_dir / "quests" / ("%d.json" % Q2),
        {
            "id": Q2,
            "name": "",
            "beats": [
                {"kind": 5, "speaker": "", "text": ""},
                {"kind": 6, "speaker": "", "text": ""},
            ],
        },
    )

    _write_json(
        reader / "npc" / "alias" / "speaker_alias.json",
        {
            "tags": {
                "TAG1": {"name_chs": "甲", "name": "Alpha"},
                "TAG2": {"name_chs": "乙", "name": "Beta"},
            }
        },
    )
    _write_jsonl(
        reader / "quest" / "quest_full.jsonl",
        [
            {
                "id": Q1,
                "sheet": SHEET1,
                "dialogue": [
                    {
                        "tag": "Q3",
                        "group": 0,
                        "idx": 1,
                        "text": "确定？",
                        "raw": "Q3_000_1",
                        "seq": 0,
                    },
                    {
                        "tag": "TAG1",
                        "group": 0,
                        "idx": 1,
                        "text": "你好，冒险者。",
                        "raw": "TAG1_000_001",
                        "seq": 0,
                    },
                    {
                        "tag": "TAG2",
                        "group": 0,
                        "idx": 2,
                        "text": "缺英文台词",
                        "raw": "TAG2_000_002",
                        "seq": 0,
                    },
                ],
            },
            {"id": Q2, "sheet": SHEET2, "dialogue": []},
        ],
    )
    _write_jsonl(
        reader / "quest" / "timeline" / "timeline.jsonl",
        [
            {"kind": "quest_start", "quest": Q1, "seq": -1, "text": "测试任务"},
            {"kind": "journal", "quest": Q1, "seq": 0, "text": "日志一"},
            {
                "kind": "todo",
                "quest": Q1,
                "seq": 1,
                "idx": 0,
                "text": "待办一",
                "todo_seq_src": "index",
            },
            {
                "kind": "choice",
                "quest": Q1,
                "seq": 0,
                "group": 0,
                "idx": 0,
                "text": "要开始吗？",
                "answers": ["否"],
            },
            {
                "kind": "choice",
                "quest": Q1,
                "seq": 0,
                "group": 1,
                "idx": 0,
                "text": "",
                "answers": [],
            },
            {
                "kind": "line",
                "quest": Q1,
                "seq": 0,
                "group": 0,
                "idx": 1,
                "variant": 0,
                "form": "D",
                "speaker_tag": "Q3",
                "text": "确定？",
            },
            {
                "kind": "line",
                "quest": Q1,
                "seq": 0,
                "group": 0,
                "idx": 1,
                "variant": 0,
                "form": "D",
                "speaker_tag": "TAG1",
                "text": "你好，冒险者。",
            },
            {
                "kind": "line",
                "quest": Q1,
                "seq": 0,
                "group": 0,
                "idx": 2,
                "variant": 0,
                "form": "D",
                "speaker_tag": "TAG2",
                "text": "缺英文台词",
            },
            {
                "kind": "line",
                "quest": Q1,
                "seq": 95,
                "form": "X",
                "raw": "EXTRA_000",
                "text": "未定序台词",
            },
            {
                "kind": "line",
                "quest": Q1,
                "seq": 0,
                "group": 90,
                "idx": 0,
                "variant": 90,
                "form": "G",
                "cutscene_row": 2,
                "g_block": "0",
                "speaker_tag": "TAG1",
                "text": "过场旁白\\n第二行",
            },
            {
                "kind": "cutscene",
                "quest": Q1,
                "seq": 0,
                "cutscene_row": 1,
                "token": "CUT_SCENE_01",
                "text": None,
                "text_sheet": SHEET1,
            },
            {"kind": "quest_end", "quest": Q1, "seq": 98},
            {
                "kind": "cg",
                "quest": Q1,
                "label": "2.0 片尾 CG",
                "text": None,
            },
            {"kind": "quest_start", "quest": Q2, "seq": -1, "text": ""},
            {"kind": "quest_end", "quest": Q2, "seq": 98},
        ],
    )
    crop1 = {
        "id": "TEXT_TEST_001_100010_TAG1",
        "row": "100",
        "speaker": "TAG1",
        "pos": 10,
        "text": "过场一",
    }
    crop2 = {
        "id": "TEXT_TEST_001_100020_TAG1",
        "row": "101",
        "speaker": "TAG1",
        "pos": 20,
        "text": "过场二\n换行",
    }
    gline = {
        "id": "TEXT_TEST_001_000020_TAG1",
        "row": "102",
        "speaker": "TAG1",
        "pos": 20,
        "text": "过场旁白\n第二行",
    }
    _write_json(
        reader / "quest" / "cutscene_text.json",
        {
            "1": {
                "text_sheet": SHEET1,
                "lines": [crop1, crop2],
                "scenes": {"00": [crop1, crop2]},
            },
            "2": {
                "text_sheet": SHEET1,
                "lines": [],
                "scenes": {"00": [gline]},
            },
        },
    )
    _write_json(reader / "quest" / "cutscene_cuts.json", {})
    _write_json(reader / "lua" / "voice_dur.json", {})

    names = {
        "chs": {Q1: "测试任务", Q2: ""},
        "en": {Q1: "Test Quest", Q2: ""},
        "ja": {Q1: "テストクエスト", Q2: ""},
    }
    for lang in ("chs", "en", "ja"):
        rows = [["key", "0", "1"], ["#", "Name"], ["int32", "str"]]
        rows.append([str(Q1), names[lang][Q1]])
        rows.append([str(Q2), ""])
        _write_csv(mix / lang / "Quest.csv", rows)

    data = {
        "chs": [
            ["0", "TEXT_TEST_001_SEQ_00", "日志一"],
            ["1", "TEXT_TEST_001_TODO_00", "旧待办"],
            ["2", "TEXT_TEST_001_QIB_TODO_000", "待办一"],
            ["3", "TEXT_TEST_001_Q1_000_001", "旧问题"],
            ["4", "TEXT_TEST_001_Q1_000_040", "要开始吗？"],
            ["5", "TEXT_TEST_001_Q3_000_1", "确定？"],
            [
                "6",
                "TEXT_TEST_001_TAG1_000_001",
                "你好，<Highlight>ObjectParameter(1)</Highlight>冒险者。",
            ],
            ["7", "TEXT_TEST_001_TAG2_000_002", "缺英文台词"],
            ["8", "TEXT_TEST_001_EXTRA_000", "未定序台词"],
            ["100", "TEXT_TEST_001_100010_TAG1", "过场一"],
            ["101", "TEXT_TEST_001_100020_TAG1", "过场二\n换行"],
            ["102", "TEXT_TEST_001_000020_TAG1", "过场旁白\n第二行"],
        ],
        "en": [
            ["0", "TEXT_TEST_001_SEQ_00", "Journal one"],
            ["1", "TEXT_TEST_001_TODO_00", "Old todo"],
            ["2", "TEXT_TEST_001_QIB_TODO_000", "Todo one"],
            ["3", "TEXT_TEST_001_Q1_000_001", "Old question"],
            ["4", "TEXT_TEST_001_Q1_000_040", "Start now?"],
            ["5", "TEXT_TEST_001_Q3_000_1", "Confirm?"],
            [
                "6",
                "TEXT_TEST_001_TAG1_000_001",
                "Hello, <Highlight>ObjectParameter(1)</Highlight>adventurer.",
            ],
            ["7", "TEXT_TEST_001_TAG2_000_002", ""],
            ["8", "TEXT_TEST_001_EXTRA_000", "Unordered line"],
            ["100", "TEXT_TEST_001_100010_TAG1", "Cutscene one"],
            ["101", "TEXT_TEST_001_100020_TAG1", "Cutscene two\nnewline"],
            ["102", "TEXT_TEST_001_000020_TAG1", "Cutscene narration\nsecond line"],
        ],
        "ja": [
            ["0", "TEXT_TEST_001_SEQ_00", "ログ一"],
            ["1", "TEXT_TEST_001_TODO_00", "古いタスク"],
            ["2", "TEXT_TEST_001_QIB_TODO_000", "やること一"],
            ["3", "TEXT_TEST_001_Q1_000_001", "古い質問"],
            ["4", "TEXT_TEST_001_Q1_000_040", "今始めますか？"],
            ["5", "TEXT_TEST_001_Q3_000_1", "確定？"],
            [
                "6",
                "TEXT_TEST_001_TAG1_000_001",
                "こんにちは、<Highlight>ObjectParameter(1)</Highlight>冒険者。",
            ],
            ["7", "TEXT_TEST_001_TAG2_000_002", "日本語の台詞"],
            ["8", "TEXT_TEST_001_EXTRA_000", "未定序の台詞"],
            ["100", "TEXT_TEST_001_100010_TAG1", "カットシーン一"],
            ["101", "TEXT_TEST_001_100020_TAG1", "カットシーン二\n改行"],
            ["102", "TEXT_TEST_001_000020_TAG1", "カットシーン旁白\n二行目"],
        ],
    }
    for lang in ("chs", "en", "ja"):
        rows = [["key", "0", "1"], ["#", "", ""], ["int32", "str", "str"]]
        rows.extend(data[lang])
        _write_csv(mix / lang / (SHEET1 + ".csv"), rows)
        _write_csv(
            mix / lang / (SHEET2 + ".csv"),
            [["key", "0", "1"], ["#", "", ""], ["int32", "str", "str"]],
        )
    return {
        "story": story,
        "reader": reader,
        "mix": mix,
        "release_dir": release_dir,
        "expected_q1_lines": {
            "0": {"en": "Test Quest", "ja": "テストクエスト"},
            "1": {"en": "Journal one", "ja": "ログ一"},
            "2": {"en": "Todo one", "ja": "やること一"},
            "3": {"en": "Start now?", "ja": "今始めますか？"},
            "5": {"en": "Confirm?", "ja": "確定？"},
            "6": {
                "en": "Hello, <Highlight>ObjectParameter(1)</Highlight>adventurer.",
                "ja": "こんにちは、<Highlight>ObjectParameter(1)</Highlight>冒険者。",
            },
            "7": {"en": "", "ja": "日本語の台詞"},
            "8": {"en": "Unordered line", "ja": "未定序の台詞"},
            "9": {
                "en": "Cutscene narration\nsecond line",
                "ja": "カットシーン旁白\n二行目",
            },
            "11": {"en": "Cutscene one", "ja": "カットシーン一"},
            "12": {
                "en": "Cutscene two\nnewline",
                "ja": "カットシーン二\n改行",
            },
        },
    }


class StoryTranslationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fx = make_fixture(self.root)
        self.story = self.fx["story"]
        self.reader = self.fx["reader"]
        self.mix = self.fx["mix"]
        self.out = self.root / "translations"

    def _export(self, out=None, version="7.58"):
        return st.export_translations(
            self.story,
            out if out is not None else self.out,
            version,
            reader_out=self.reader,
            mix_dir=self.mix,
        )

    def _quest_file(self, qid, out=None):
        base = out if out is not None else self.out
        return json.loads(
            (base / RELEASE / ("%d.json" % qid)).read_text(encoding="utf-8")
        )

    def test_export_contract_lines_and_coverage(self):
        before = _hash_tree(self.story)
        summary = self._export()
        after = _hash_tree(self.story)
        self.assertEqual(before, after)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["action"], "translations")
        self.assertEqual(summary["release"], RELEASE)
        self.assertEqual(summary["version"], "7.58")
        self.assertEqual(summary["quests"], 2)
        self.assertEqual(summary["quest_files"], 2)
        self.assertEqual(summary["quests_with_lines"], 1)
        self.assertEqual(summary["beats"], 17)
        self.assertEqual(summary["text_beats"], 11)
        self.assertEqual(summary["lines"], 11)
        self.assertEqual(summary["bilingual_lines"], 10)
        self.assertEqual(summary["monolingual_lines"], 1)
        self.assertEqual(summary["en_only_lines"], 0)
        self.assertEqual(summary["ja_only_lines"], 1)
        self.assertEqual(summary["omitted_no_translation"], 0)
        self.assertEqual(summary["unverified"], 0)
        self.assertEqual(summary["anomalies"], [])
        self.assertEqual(summary["coverage_text_beats"], 1.0)
        self.assertAlmostEqual(
            summary["bilingual_coverage_text_beats"], 10 / 11, places=6
        )
        out_dir = self.out
        self.assertEqual(
            sorted(p.name for p in out_dir.iterdir()),
            [st.LOCK_NAME, RELEASE],
        )
        self.assertTrue((out_dir / st.LOCK_NAME).is_file())
        self.assertEqual(
            sorted(p.name for p in (out_dir / RELEASE).iterdir()),
            ["1001.json", "1002.json"],
        )

        q1 = self._quest_file(Q1)
        self.assertEqual(
            q1,
            {
                "release": RELEASE,
                "questId": Q1,
                "version": "7.58",
                "lines": self.fx["expected_q1_lines"],
            },
        )
        self.assertEqual(
            list(q1.keys()), ["release", "questId", "version", "lines"]
        )
        self.assertEqual(list(q1["lines"].keys()), [
            "0",
            "1",
            "2",
            "3",
            "5",
            "6",
            "7",
            "8",
            "9",
            "11",
            "12",
        ])
        for key, entry in q1["lines"].items():
            self.assertEqual(set(entry.keys()), {"en", "ja"})
            self.assertEqual(list(entry.keys()), ["en", "ja"])
            self.assertIsInstance(entry["en"], str)
            self.assertIsInstance(entry["ja"], str)
        # 单语（仅 JA）缺译保留已验证的 JA，缺失的 EN 用空串表示
        self.assertEqual(q1["lines"]["7"], {"en": "", "ja": "日本語の台詞"})
        self.assertEqual(list(q1["lines"]["7"].keys()), ["en", "ja"])
        # 空文本 / 无文本 beat 不写入，也不以文本猜测补齐
        self.assertNotIn("4", q1["lines"])  # 空文本 choice
        self.assertNotIn("10", q1["lines"])  # kind4 过场标记
        self.assertNotIn("13", q1["lines"])  # kind6 结束
        self.assertNotIn("14", q1["lines"])  # kind7 CG
        q2 = self._quest_file(Q2)
        self.assertEqual(
            q2,
            {
                "release": RELEASE,
                "questId": Q2,
                "version": "7.58",
                "lines": {},
            },
        )

        # 精简 JSON 输出格式
        raw_text = (out_dir / RELEASE / "1001.json").read_text(encoding="utf-8")
        self.assertEqual(
            raw_text,
            json.dumps(q1, ensure_ascii=False, separators=(",", ":")) + "\n",
        )
        # 期望保留的章节/任务统计
        kinds = summary["by_kind"]
        self.assertEqual(kinds["0"]["content_exact"], 1)
        self.assertEqual(kinds["1"]["content_exact"], 1)
        self.assertEqual(kinds["1"]["lines"], 1)
        self.assertEqual(kinds["2"]["beats"], 3)
        self.assertEqual(kinds["2"]["empty_text"], 1)
        self.assertEqual(kinds["2"]["lines"], 2)
        self.assertEqual(kinds["3"]["beats"], 4)
        self.assertEqual(kinds["3"]["lines"], 4)
        self.assertEqual(kinds["3"]["bilingual_lines"], 3)
        self.assertEqual(kinds["3"]["monolingual_lines"], 1)
        self.assertEqual(kinds["3"]["ja_only_lines"], 1)
        self.assertEqual(kinds["3"]["content_markup_literal"], 1)
        self.assertEqual(kinds["3"]["content_newline_escaped"], 1)
        self.assertEqual(kinds["4"]["beats"], 1)
        self.assertEqual(kinds["5"]["beats"], 2)
        self.assertEqual(kinds["5"]["empty_text"], 1)
        self.assertEqual(kinds["5"]["lines"], 1)
        self.assertEqual(kinds["6"]["beats"], 2)
        self.assertEqual(kinds["7"]["beats"], 1)
        self.assertEqual(kinds["8"]["beats"], 2)
        self.assertEqual(kinds["8"]["lines"], 2)
        self.assertEqual(kinds["8"]["content_newline_fullwidth"], 1)
        self.assertEqual(
            summary["content_checks"],
            {
                "exact": 8,
                "markup_literal": 1,
                "newline_escaped": 1,
                "newline_fullwidth": 1,
            },
        )

    def test_default_out_is_story_translations(self):
        before_story = _hash_tree(self.story)
        summary = st.export_translations(
            self.story,
            None,
            "7.58",
            reader_out=self.reader,
            mix_dir=self.mix,
        )
        self.assertEqual(summary["out"], str((self.story / "translations").resolve()))
        self.assertEqual(
            summary["release_dir"],
            str((self.story / "translations" / RELEASE).resolve()),
        )
        self.assertTrue(
            (self.story / "translations" / RELEASE / "1001.json").is_file()
        )
        # 主剧情包原文件不变（新增的只有 translations/）
        after_story = _hash_tree(self.story)
        for rel, digest in before_story.items():
            self.assertEqual(after_story.get(rel), digest, rel)
        added = set(after_story) - set(before_story)
        self.assertTrue(all(rel.startswith("translations/") for rel in added))

    def test_repeat_export_replaces_release_atomically(self):
        first = self._export()
        before = _hash_tree(self.out)
        # 已有 release 目录中插入陈旧文件，重跑后应被整个替换掉
        stale = self.out / RELEASE / "9999.json"
        stale.write_text("{}\n", encoding="utf-8")
        second = self._export()
        self.assertEqual(first, second)
        after = _hash_tree(self.out)
        self.assertEqual(before, after)
        self.assertFalse(stale.exists())
        self.assertEqual(
            sorted(p.name for p in self.out.iterdir()),
            [st.LOCK_NAME, RELEASE],
        )
        self.assertEqual(
            sorted(p.name for p in (self.out / RELEASE).iterdir()),
            ["1001.json", "1002.json"],
        )

    def test_out_guard_and_bad_inputs(self):
        with self.assertRaises(st.StoryTranslationError):
            self._export(out=self.story)
        with self.assertRaises(st.StoryTranslationError):
            self._export(out=self.story / RELEASE)
        with self.assertRaises(st.StoryTranslationError):
            self._export(out=self.story / RELEASE / "sub")
        for bad_version in ("", "   ", "a\nb", "x" * 129, None):
            with self.assertRaises(st.StoryTranslationError):
                self._export(version=bad_version)
        # 故事包 manifest/catalog 缺失或非法
        _write_json(self.story / "manifest.json", {"schema": 2, "release": RELEASE, "version": "x"})
        with self.assertRaises(st.StoryTranslationError):
            self._export()

    def test_structural_mismatch_fails_and_keeps_existing(self):
        self._export()
        before = _hash_tree(self.out)
        manifest_before = _hash_tree(self.story)
        # 篡改阅读 beat 文本 -> 时间线对齐失败
        qpath = self.fx["release_dir"] / "quests" / ("%d.json" % Q1)
        qobj = json.loads(qpath.read_text(encoding="utf-8"))
        qobj["beats"][1]["text"] = "被篡改的日志"
        _write_json(qpath, qobj)
        with self.assertRaises(st.StoryTranslationError):
            self._export()
        self.assertEqual(_hash_tree(self.out), before)
        # 无遗留 staging 目录
        self.assertFalse(
            any(p.name.startswith(".staging-") for p in self.out.iterdir())
        )
        _write_json(qpath, json.loads(json.dumps(qobj)))
        qobj["beats"][1]["text"] = "日志一"
        _write_json(qpath, qobj)
        self.assertEqual(_hash_tree(self.story), manifest_before)

    def test_content_verification_failure_is_omitted_not_guessed(self):
        # 将 CHS 日志行改成与阅读 beat 无关的文本：不得猜译，也不得写入 lines
        csv_path = self.mix / "chs" / (SHEET1 + ".csv")
        rows = _read_csv(csv_path)
        for row in rows:
            if len(row) > 2 and row[1] == "TEXT_TEST_001_SEQ_00":
                row[2] = "完全无关的文本"
        _write_csv(csv_path, rows)
        summary = self._export()
        self.assertEqual(summary["unverified"], 1)
        self.assertEqual(len(summary["anomalies"]), 1)
        anomaly = summary["anomalies"][0]
        self.assertEqual(anomaly["questId"], Q1)
        self.assertEqual(anomaly["beat"], 1)
        self.assertEqual(anomaly["kind"], 0)
        self.assertEqual(anomaly["status"], "mismatch")
        q1 = self._quest_file(Q1)
        self.assertNotIn("1", q1["lines"])
        self.assertEqual(summary["lines"], 10)
        self.assertIn("mismatch", summary["content_checks"])
        # 其余可验证的行仍正常输出
        self.assertEqual(q1["lines"]["0"]["en"], "Test Quest")
        self.assertEqual(q1["lines"]["2"]["en"], "Todo one")

    def test_single_language_preserved_and_both_empty_omitted(self):
        def rewrite_row(lang: str, tid: str, text: str) -> None:
            path = self.mix / lang / (SHEET1 + ".csv")
            rows = _read_csv(path)
            for row in rows:
                if len(row) > 2 and row[1] == tid:
                    row[2] = text
            _write_csv(path, rows)

        # JA 缺失、EN 存在：保留 EN，ja 写空串
        rewrite_row("ja", "TEXT_TEST_001_Q3_000_1", "")
        summary = self._export()
        q1 = self._quest_file(Q1)
        self.assertEqual(q1["lines"]["5"], {"en": "Confirm?", "ja": ""})
        self.assertEqual(q1["lines"]["7"], {"en": "", "ja": "日本語の台詞"})
        self.assertEqual(summary["lines"], 11)
        self.assertEqual(summary["bilingual_lines"], 9)
        self.assertEqual(summary["monolingual_lines"], 2)
        self.assertEqual(summary["en_only_lines"], 1)
        self.assertEqual(summary["ja_only_lines"], 1)
        self.assertEqual(summary["omitted_no_translation"], 0)
        self.assertEqual(summary["coverage_text_beats"], 1.0)

        # EN 与 JA 都为空：整行不写入，计入 omitted_no_translation
        rewrite_row("en", "TEXT_TEST_001_TAG2_000_002", "")
        rewrite_row("ja", "TEXT_TEST_001_TAG2_000_002", "")
        summary = self._export()
        q1 = self._quest_file(Q1)
        self.assertNotIn("7", q1["lines"])
        self.assertEqual(q1["lines"]["5"], {"en": "Confirm?", "ja": ""})
        self.assertEqual(summary["lines"], 10)
        self.assertEqual(summary["bilingual_lines"], 9)
        self.assertEqual(summary["monolingual_lines"], 1)
        self.assertEqual(summary["en_only_lines"], 1)
        self.assertEqual(summary["ja_only_lines"], 0)
        self.assertEqual(summary["omitted_no_translation"], 1)
        self.assertAlmostEqual(summary["coverage_text_beats"], 10 / 11, places=6)
        self.assertAlmostEqual(
            summary["bilingual_coverage_text_beats"], 9 / 11, places=6
        )

    def test_blank_translations_count_as_missing(self):
        self.assertEqual(st._translation_text(""), "")
        self.assertEqual(st._translation_text(" \t\n\u3000"), "")
        self.assertEqual(st._translation_text("  keep  "), "  keep  ")

        def rewrite_row(lang: str, tid: str, text: str) -> None:
            path = self.mix / lang / (SHEET1 + ".csv")
            rows = _read_csv(path)
            for row in rows:
                if len(row) > 2 and row[1] == tid:
                    row[2] = text
            _write_csv(path, rows)

        # 仅空白字符的 JA 视为缺译，保留 EN 并写 ja=""
        rewrite_row("ja", "TEXT_TEST_001_Q3_000_1", "  \t \n ")
        summary = self._export()
        q1 = self._quest_file(Q1)
        self.assertEqual(q1["lines"]["5"], {"en": "Confirm?", "ja": ""})
        self.assertEqual(summary["lines"], 11)
        self.assertEqual(summary["bilingual_lines"], 9)
        self.assertEqual(summary["monolingual_lines"], 2)
        self.assertEqual(summary["en_only_lines"], 1)
        self.assertEqual(summary["ja_only_lines"], 1)
        self.assertEqual(summary["blank_translation_fields"], 1)

        # 仅空白字符的 EN/JA 均视为缺译：整行省略；空白字段仍计数
        rewrite_row("en", "TEXT_TEST_001_TAG2_000_002", " \n ")
        rewrite_row("ja", "TEXT_TEST_001_TAG2_000_002", "\u3000\t")
        summary = self._export()
        q1 = self._quest_file(Q1)
        self.assertNotIn("7", q1["lines"])
        self.assertEqual(q1["lines"]["5"], {"en": "Confirm?", "ja": ""})
        self.assertEqual(summary["lines"], 10)
        self.assertEqual(summary["bilingual_lines"], 9)
        self.assertEqual(summary["monolingual_lines"], 1)
        self.assertEqual(summary["en_only_lines"], 1)
        self.assertEqual(summary["ja_only_lines"], 0)
        self.assertEqual(summary["omitted_no_translation"], 1)
        self.assertEqual(summary["blank_translation_fields"], 3)

        # Quest.csv 名称仅空白也按缺译处理
        qcsv = self.mix / "en" / "Quest.csv"
        rows = _read_csv(qcsv)
        for row in rows:
            if len(row) > 1 and row[0] == str(Q1):
                row[1] = "   "
        _write_csv(qcsv, rows)
        summary = self._export()
        q1 = self._quest_file(Q1)
        self.assertEqual(q1["lines"]["0"], {"en": "", "ja": "テストクエスト"})
        self.assertEqual(summary["blank_translation_fields"], 4)
        self.assertEqual(summary["en_only_lines"], 1)
        self.assertEqual(summary["ja_only_lines"], 1)

    def test_content_verification_counterexamples(self):
        # 纯 Highlight / Sheet 参数：没有可见文本证据，任意内容必须拒绝
        self.assertEqual(
            st._verify_chs_content(
                "任意内容", "<Highlight>ObjectParameter(1)</Highlight>", "plain"
            ),
            ("markup_no_evidence", False),
        )
        self.assertEqual(
            st._verify_chs_content(
                "任意内容", "<Sheet(Item,123,0)/>", "plain"
            ),
            ("markup_no_evidence", False),
        )
        self.assertEqual(
            st._verify_chs_content(
                "任意内容", "<If(x)><Sheet(Item,1,0)/></If>", "plain"
            ),
            ("markup_no_evidence", False),
        )
        # 纯 If / Switch：分支内可见内容必须命中，不能任意放行
        self.assertEqual(
            st._verify_chs_content(
                "完全无关", "<If(x)>真实甲<Else/>真实乙</If>", "plain"
            ),
            ("markup_unverified", False),
        )
        self.assertEqual(
            st._verify_chs_content(
                "真实甲", "<If(x)>真实甲<Else/>真实乙</If>", "plain"
            ),
            ("markup_conditional", True),
        )
        switch_raw = (
            "<Switch(PlayerParameter(71))><Case(1)>黑涡团</Case>"
            "<Case(2)>双蛇党</Case></Switch>"
        )
        self.assertEqual(
            st._verify_chs_content("任意内容", switch_raw, "plain"),
            ("markup_unverified", False),
        )
        self.assertEqual(
            st._verify_chs_content("双蛇党", switch_raw, "plain"),
            ("markup_conditional", True),
        )
        # 非条件外层文本匹配时，条件块仍保留（不再被整段删除造成空证据）
        self.assertEqual(
            st._verify_chs_content(
                "前缀真实甲后缀",
                "前缀<If(x)>真实甲<Else/>真实乙</If>后缀",
                "plain",
            ),
            ("markup_conditional", True),
        )
        # 非条件外层文本不匹配仍拒绝；未闭合条件标记 fail-closed
        self.assertEqual(
            st._verify_chs_content(
                "别的",
                "前缀<If(x)>真实甲<Else/>真实乙</If>后缀",
                "plain",
            ),
            ("markup_unverified", False),
        )
        self.assertEqual(
            st._verify_chs_content("任意内容", "<If(x)>真实甲", "plain"),
            ("markup_unverified", False),
        )

        # 端到端：CHS 源键改成纯 Highlight 后，不得凭任意已发布文本写入译文
        csv_path = self.mix / "chs" / (SHEET1 + ".csv")
        rows = _read_csv(csv_path)
        for row in rows:
            if len(row) > 2 and row[1] == "TEXT_TEST_001_Q3_000_1":
                row[2] = "<Highlight>ObjectParameter(1)</Highlight>"
        _write_csv(csv_path, rows)
        summary = self._export()
        q1 = self._quest_file(Q1)
        self.assertNotIn("5", q1["lines"])
        self.assertEqual(summary["unverified"], 1)
        self.assertEqual(summary["anomalies"][0]["status"], "markup_no_evidence")
        self.assertEqual(summary["content_checks"].get("markup_no_evidence"), 1)
        self.assertEqual(q1["lines"]["6"]["en"].startswith("Hello, "), True)

    def test_output_lock_and_replace_failure_recovery(self):
        first = self._export()
        self.assertTrue((self.out / st.LOCK_NAME).is_file())
        before = _hash_tree(self.out)

        # 锁获取失败不得被吞掉；既存译文不受影响
        try:
            import fcntl  # noqa: F401
        except ImportError:
            self.skipTest("fcntl unavailable")
        with unittest.mock.patch("fcntl.flock", side_effect=OSError("busy")):
            with self.assertRaises(st.StoryTranslationError) as cm:
                self._export(version="7.59")
        self.assertIn("锁", str(cm.exception))
        self.assertEqual(_hash_tree(self.out), before)

        # 注入第二次 os.replace 失败：旧 release 必须恢复、暂存清理、错误包装
        real_replace = st.os.replace
        calls = []

        def flaky_replace(src, dst):
            calls.append((src, dst))
            if len(calls) == 2:
                raise OSError("模拟切换失败")
            return real_replace(src, dst)

        with unittest.mock.patch.object(st.os, "replace", side_effect=flaky_replace):
            with self.assertRaises(st.StoryTranslationError) as cm:
                self._export(version="7.59")
        message = str(cm.exception)
        self.assertIn("切换译文目录失败", message)
        self.assertIn("已恢复旧译文目录", message)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self._quest_file(Q1)["version"], first["version"])
        root_names = sorted(p.name for p in self.out.iterdir())
        self.assertEqual(root_names, [st.LOCK_NAME, RELEASE])
        self.assertFalse(
            any(
                name.startswith((".staging-", ".old-"))
                for name in root_names
            )
        )
        # 重试成功，旧文件整体替换
        second = self._export(version="7.59")
        self.assertEqual(second["version"], "7.59")
        self.assertEqual(self._quest_file(Q1)["version"], "7.59")
        self.assertEqual(
            sorted(p.name for p in self.out.iterdir()),
            [st.LOCK_NAME, RELEASE],
        )

    def test_source_key_missing_fails_without_partial(self):
        self._export()
        before = _hash_tree(self.out)
        csv_path = self.mix / "chs" / (SHEET1 + ".csv")
        rows = _read_csv(csv_path)
        rows = [
            r for r in rows if not (len(r) > 1 and r[1] == "TEXT_TEST_001_Q3_000_1")
        ]
        _write_csv(csv_path, rows)
        with self.assertRaises(st.StoryTranslationError) as cm:
            self._export()
        self.assertIn("任务 1001", str(cm.exception))
        self.assertIn("beat 5", str(cm.exception))
        self.assertEqual(_hash_tree(self.out), before)

    def test_pick_window_and_markup_helpers(self):
        rows = [
            {"batch": "0001", "pos": 1, "id": "a"},
            {"batch": "0001", "pos": 2, "id": "b"},
            {"batch": "0001", "pos": 3, "id": "c"},
        ]
        vdur = {"0001_000001": 5.0, "0001_000002": 10.0, "0001_000003": 5.0}
        self.assertEqual(st._pick_window(rows, 10.0, vdur), [rows[1]])
        self.assertEqual(st._pick_window(rows, 0.0, vdur), rows)
        self.assertEqual(st._pick_window(rows, 10.0, {}), rows)
        self.assertEqual(st._pick_window([], 10.0, vdur), [])
        status, ok = st._verify_chs_content(
            "(--)你好", "(-<If(x)>yes<Else/>no</If>-)你好", "plain"
        )
        self.assertEqual((status, ok), ("markup_conditional", True))
        status, ok = st._verify_chs_content(
            "你好，冒险者。",
            "你好，<UIForeground>F20223</UIForeground>冒险者。",
            "plain",
        )
        self.assertEqual((status, ok), ("markup_literal", True))
        status, ok = st._verify_chs_content(
            "别的文本", "你好，<Highlight>ObjectParameter(1)</Highlight>冒险者。", "plain"
        )
        self.assertEqual((status, ok), ("markup_unverified", False))

    def test_cli_export_and_json_summary(self):
        script = Path(st.__file__).resolve()
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--story",
                str(self.story),
                "--out",
                str(self.out),
                "--version",
                "7.58",
                "--reader-out",
                str(self.reader),
                "--mix",
                str(self.mix),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["action"], "translations")
        self.assertEqual(data["release"], RELEASE)
        self.assertEqual(data["lines"], 11)
        self.assertEqual(data["bilingual_lines"], 10)
        self.assertEqual(data["monolingual_lines"], 1)
        self.assertEqual(data["ja_only_lines"], 1)
        self.assertTrue((self.out / RELEASE / "1001.json").is_file())
        self.assertEqual(
            json.loads((self.out / RELEASE / "1001.json").read_text(encoding="utf-8")),
            self._quest_file(Q1),
        )
        # 非法版本：非零退出，不写产物
        out2 = self.root / "translations2"
        proc2 = subprocess.run(
            [
                sys.executable,
                str(script),
                "--story",
                str(self.story),
                "--out",
                str(out2),
                "--version",
                " ",
                "--reader-out",
                str(self.reader),
                "--mix",
                str(self.mix),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.assertNotEqual(proc2.returncode, 0)
        self.assertIn("错误", proc2.stderr)
        self.assertFalse((out2 / RELEASE).exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
