#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""story_choices.py 的单元测试（仅标准库）。"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import story_choices as sc


RELEASE = "2026-10-06-0000-0000-test"


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def _write_csv(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["key", "0", "1"])
        writer.writerow(["#", "", ""])
        writer.writerow(["int32", "str", "str"])
        for row_key, tid, text in rows:
            writer.writerow([row_key, tid, text])


def make_fixture(root: Path):
    """合成 15 个小任务，覆盖接受、拒绝、歧义与去重路径。"""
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
    quests = []
    condition_quests = {}
    beats_by_q = {}
    csv_by_sheet = {}

    def add(
        qid: int,
        name: str,
        sheet: str,
        beats,
        rows,
        exprs,
    ) -> None:
        quests.append({"id": qid, "name": name, "sheet": sheet})
        beats_by_q[qid] = beats
        if rows is not None:
            csv_by_sheet[sheet] = rows
        condition_quests[sheet.lower()] = [
            {"scene": "OnScene%05d" % i, "neg": bool(i % 2), "expr": e}
            for i, e in enumerate(exprs)
        ]

    def beats(extra):
        out = [{"kind": 5, "speaker": "", "text": "任务"}]
        for kind, speaker, text in extra:
            out.append({"kind": kind, "speaker": speaker, "text": text})
        out.append({"kind": 6, "speaker": "", "text": ""})
        return out

    # 1: 恢复缺失的是/否选项（类似真实 65637）。
    add(
        2001,
        "接受测试",
        "quest/001/Test_001",
        beats(
            [
                (3, "甲", "序言"),
                (2, "", "要接受吗？"),
                (3, "甲", "结束"),
            ]
        ),
        [
            ("", "TEXT_TEST_001_Q1_000_001", "要接受吗？"),
            ("", "TEXT_TEST_001_A1_000_002", "是"),
            ("", "TEXT_TEST_001_A1_000_003", "否"),
        ],
        [
            "(YesNo(TEXT_TEST_001_Q1_000_001, TEXT_TEST_001_A1_000_002, "
            "TEXT_TEST_001_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 2: 答案已作为 kind2 平铺在正文。
    add(
        2002,
        "平铺答案",
        "quest/002/Test_002",
        beats(
            [
                (2, "", "要开始吗？"),
                (2, "", "是"),
                (2, "", "否"),
            ]
        ),
        [
            ("", "TEXT_TEST_002_Q1_000_001", "要开始吗？"),
            ("", "TEXT_TEST_002_A1_000_002", "是"),
            ("", "TEXT_TEST_002_A1_000_003", "否"),
        ],
        [
            "(YesNo(TEXT_TEST_002_Q1_000_001, TEXT_TEST_002_A1_000_002, "
            "TEXT_TEST_002_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 3: 同一任务两个 Menu 组（多行）。
    add(
        2003,
        "多组任务",
        "quest/003/Test_003",
        beats(
            [
                (2, "", "要做什么？"),
                (3, "甲", "——"),
                (2, "", "要喝什么？"),
                (3, "甲", "——"),
            ]
        ),
        [
            ("", "TEXT_TEST_003_Q1_000_001", "要做什么？"),
            ("", "TEXT_TEST_003_A1_000_002", "报上名字"),
            ("", "TEXT_TEST_003_A1_000_003", "说明来意"),
            ("", "TEXT_TEST_003_Q2_000_004", "要喝什么？"),
            ("", "TEXT_TEST_003_A2_000_005", "麦酒"),
            ("", "TEXT_TEST_003_A2_000_006", "果汁"),
            ("", "TEXT_TEST_003_A2_000_007", "水"),
        ],
        [
            "(Menu(TEXT_TEST_003_Q1_000_001, TEXT_TEST_003_A1_000_002, "
            "TEXT_TEST_003_A1_000_003)) == 1",
            "(Menu(TEXT_TEST_003_Q2_000_004, TEXT_TEST_003_A2_000_005, "
            "TEXT_TEST_003_A2_000_006, TEXT_TEST_003_A2_000_007)) == 1",
        ],
    )
    # 4: 题干在 kind2 中重复出现。
    add(
        2004,
        "重复题干",
        "quest/004/Test_004",
        beats(
            [
                (2, "", "要去吗？"),
                (3, "甲", "——"),
                (2, "", "要去吗？"),
            ]
        ),
        [
            ("", "TEXT_TEST_004_Q1_000_001", "要去吗？"),
            ("", "TEXT_TEST_004_A1_000_002", "是"),
            ("", "TEXT_TEST_004_A1_000_003", "否"),
        ],
        [
            "(YesNo(TEXT_TEST_004_Q1_000_001, TEXT_TEST_004_A1_000_002, "
            "TEXT_TEST_004_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 5: 同 prompt key 不同 Menu/YesNo 变体。
    add(
        2005,
        "同题歧义",
        "quest/005/Test_005",
        beats([(2, "", "选哪个？")]),
        [
            ("", "TEXT_TEST_005_Q1_000_001", "选哪个？"),
            ("", "TEXT_TEST_005_A1_000_002", "甲"),
            ("", "TEXT_TEST_005_A1_000_003", "乙"),
            ("", "TEXT_TEST_005_A1_000_004", "丙"),
        ],
        [
            "(Menu(TEXT_TEST_005_Q1_000_001, TEXT_TEST_005_A1_000_002, "
            "TEXT_TEST_005_A1_000_003)) == 1",
            "(Menu(TEXT_TEST_005_Q1_000_001, TEXT_TEST_005_A1_000_002, "
            "TEXT_TEST_005_A1_000_003, TEXT_TEST_005_A1_000_004)) == 1",
        ],
    )
    # 6: 选项含条件标记。
    add(
        2006,
        "条件标记",
        "quest/006/Test_006",
        beats([(2, "", "要使用吗？")]),
        [
            ("", "TEXT_TEST_006_Q1_000_001", "要使用吗？"),
            ("", "TEXT_TEST_006_A1_000_002", "是"),
            ("", "TEXT_TEST_006_A1_000_003", "<Sheet(Item,1,0)/>"),
        ],
        [
            "(YesNo(TEXT_TEST_006_Q1_000_001, TEXT_TEST_006_A1_000_002, "
            "TEXT_TEST_006_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 7: CSV 缺键。
    add(
        2007,
        "缺键",
        "quest/007/Test_007",
        beats([(2, "", "缺键吗？")]),
        [
            ("", "TEXT_TEST_007_Q1_000_001", "缺键吗？"),
            ("", "TEXT_TEST_007_A1_000_002", "是"),
        ],
        [
            "(YesNo(TEXT_TEST_007_Q1_000_001, TEXT_TEST_007_A1_000_002, "
            "TEXT_TEST_007_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 8: CSV 空文本。
    add(
        2008,
        "空文本",
        "quest/008/Test_008",
        beats([(2, "", "空文本？")]),
        [
            ("", "TEXT_TEST_008_Q1_000_001", "空文本？"),
            ("", "TEXT_TEST_008_A1_000_002", "是"),
            ("", "TEXT_TEST_008_A1_000_003", "  "),
        ],
        [
            "(YesNo(TEXT_TEST_008_Q1_000_001, TEXT_TEST_008_A1_000_002, "
            "TEXT_TEST_008_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 9: 选项文本重复。
    add(
        2009,
        "重复选项",
        "quest/009/Test_009",
        beats([(2, "", "重复选项？")]),
        [
            ("", "TEXT_TEST_009_Q1_000_001", "重复选项？"),
            ("", "TEXT_TEST_009_A1_000_002", "是"),
            ("", "TEXT_TEST_009_A1_000_003", "是"),
        ],
        [
            "(YesNo(TEXT_TEST_009_Q1_000_001, TEXT_TEST_009_A1_000_002, "
            "TEXT_TEST_009_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 10: 占位选项。
    add(
        2010,
        "占位选项",
        "quest/010/Test_010",
        beats([(2, "", "占位选项？")]),
        [
            ("", "TEXT_TEST_010_Q1_000_001", "占位选项？"),
            ("", "TEXT_TEST_010_A1_000_002", "是"),
            ("", "TEXT_TEST_010_A1_000_003", "（★未使用／削除予定★）"),
        ],
        [
            "(YesNo(TEXT_TEST_010_Q1_000_001, TEXT_TEST_010_A1_000_002, "
            "TEXT_TEST_010_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 11: 选项文本已在正文非 kind2 行出现。
    add(
        2011,
        "正文已有",
        "quest/011/Test_011",
        beats(
            [
                (2, "", "正文已有？"),
                (3, "甲", "继续"),
            ]
        ),
        [
            ("", "TEXT_TEST_011_Q1_000_001", "正文已有？"),
            ("", "TEXT_TEST_011_A1_000_002", "继续"),
            ("", "TEXT_TEST_011_A1_000_003", "取消"),
        ],
        [
            "(YesNo(TEXT_TEST_011_Q1_000_001, TEXT_TEST_011_A1_000_002, "
            "TEXT_TEST_011_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 12: 题干不在已发布 kind2 中。
    add(
        2012,
        "未发布题干",
        "quest/012/Test_012",
        beats([(3, "甲", "无关文本")]),
        [
            ("", "TEXT_TEST_012_Q1_000_001", "未发布题干？"),
            ("", "TEXT_TEST_012_A1_000_002", "是"),
            ("", "TEXT_TEST_012_A1_000_003", "否"),
        ],
        [
            "(YesNo(TEXT_TEST_012_Q1_000_001, TEXT_TEST_012_A1_000_002, "
            "TEXT_TEST_012_A1_000_003, DEFAULT_NO)) == true"
        ],
    )
    # 13: 无法解析的 YesNo/Menu 调参形式（无 CSV 也能跳过）。
    add(
        2013,
        "不支持参数",
        "quest/013/Test_013",
        beats([]),
        None,
        [
            "(YesNo(TEXT_UNSUP_Q1)) == true",
            "(YesNo(TEXT_UNSUP_Q2, nil, nil, DEFAULT_NO)) == true",
            "(Menu()) == true",
            "(Menu(TEXT_UNSUP_Q3, {}[1], TEXT_UNSUP_A2)) == true",
            "(Menu(R13)) == true",
        ],
    )
    # 14: 两组不同 prompt key 解析成同一题干文本并命中同一 beat。
    add(
        2014,
        "题干冲突",
        "quest/014/Test_014",
        beats([(2, "", "如何作答？")]),
        [
            ("", "TEXT_TEST_014_Q1_000_001", "如何作答？"),
            ("", "TEXT_TEST_014_A1_000_002", "甲"),
            ("", "TEXT_TEST_014_A1_000_003", "乙"),
            ("", "TEXT_TEST_014_Q2_000_004", "如何作答？"),
            ("", "TEXT_TEST_014_A2_000_005", "丙"),
            ("", "TEXT_TEST_014_A2_000_006", "丁"),
        ],
        [
            "(Menu(TEXT_TEST_014_Q1_000_001, TEXT_TEST_014_A1_000_002, "
            "TEXT_TEST_014_A1_000_003)) == 1",
            "(Menu(TEXT_TEST_014_Q2_000_004, TEXT_TEST_014_A2_000_005, "
            "TEXT_TEST_014_A2_000_006)) == 1",
        ],
    )
    # 15: 同一调用跨 scene/neg 重复出现应去重；另有非目录条件应忽略。
    add(
        2015,
        "去重任务",
        "quest/015/Test_015",
        beats([(2, "", "确认吗？")]),
        [
            ("", "TEXT_TEST_015_Q1_000_001", "确认吗？"),
            ("", "TEXT_TEST_015_A1_000_002", "是"),
            ("", "TEXT_TEST_015_A1_000_003", "否"),
        ],
        [
            "(YesNo(TEXT_TEST_015_Q1_000_001, TEXT_TEST_015_A1_000_002, "
            "TEXT_TEST_015_A1_000_003, DEFAULT_NO)) == true",
            "(YesNo(TEXT_TEST_015_Q1_000_001, TEXT_TEST_015_A1_000_002, "
            "TEXT_TEST_015_A1_000_003, DEFAULT_NO)) == false",
        ],
    )
    condition_quests["quest/999/ghost_999"] = [
        {
            "scene": "OnScene00000",
            "neg": False,
            "expr": "(YesNo(TEXT_GHOST_Q1, TEXT_GHOST_A1, TEXT_GHOST_A2)) == true",
        }
    ]

    _write_json(
        release_dir / "catalog.json",
        {"chapters": [{"id": 1, "title": "测试章", "quests": quests}]},
    )
    for qid, bs in beats_by_q.items():
        q = next(x for x in quests if x["id"] == qid)
        _write_json(
            release_dir / "quests" / ("%d.json" % qid),
            {"id": qid, "name": q["name"], "beats": bs},
        )
    for sheet, rows in csv_by_sheet.items():
        _write_csv(mix / "chs" / (sheet + ".csv"), rows)
    _write_json(
        reader / "lua" / "conditions.json",
        {"stats": {}, "quests": condition_quests},
    )
    return story, reader, mix


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _hash_tree(root: Path):
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(
                p.read_bytes()
            ).hexdigest()
    return out


def _expected_digest(release_dir: Path) -> str:
    h = hashlib.sha256()
    h.update(b"ffxiv-story-choices-v1\n")
    files = sorted(
        release_dir.glob("*.json"), key=lambda p: int(p.stem)
    )
    for p in files:
        raw = p.read_bytes()
        h.update(p.name.encode("utf-8") + b"\0" + raw + b"\0")
    return h.hexdigest()


class StoryChoicesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="story-choices-test-"))
        self.story, self.reader, self.mix = make_fixture(self.tmp)
        self.out = self.tmp / "choices"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _export(self, **kwargs):
        params = {
            "story_dir": str(self.story),
            "out_dir": str(self.out),
            "reader_out": str(self.reader),
            "mix_dir": str(self.mix),
        }
        params.update(kwargs)
        return sc.export_choices(**params)

    def _out_file(self, qid):
        return self.out / RELEASE / ("%d.json" % qid)

    def test_export_contract_recovery_and_multi_group(self):
        summary = self._export()
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["action"], "choices")
        self.assertEqual(summary["release"], RELEASE)
        self.assertEqual(summary["quests"], 15)
        self.assertEqual(summary["quest_files"], 3)
        self.assertEqual(summary["quests_with_choices"], 3)
        self.assertEqual(summary["lines"], 4)
        self.assertEqual(summary["options"], 9)
        self.assertEqual(summary["digest"], _expected_digest(self.out / RELEASE))
        self.assertEqual(
            summary["bytes"],
            sum(
                p.stat().st_size
                for p in (self.out / RELEASE).iterdir()
                if p.is_file()
            ),
        )
        self.assertEqual(summary["by_source"], {"Menu": 2, "YesNo": 2})
        self.assertEqual(summary["by_option_count"], {"2": 3, "3": 1})
        self.assertEqual(summary["calls"], 23)
        self.assertEqual(summary["call_groups"], 22)
        self.assertEqual(
            summary["unsupported_call_groups"],
            {"bad_option_args": 3, "bad_prompt_arg": 2},
        )
        self.assertEqual(summary["prompt_groups"], 16)
        self.assertEqual(
            summary["rejected"],
            {
                "ambiguous_beat_conflict": 2,
                "ambiguous_prompt_beat": 1,
                "ambiguous_same_prompt_key": 1,
                "csv_key_missing": 1,
                "duplicate_option_text": 1,
                "empty_text": 1,
                "markup_condition": 1,
                "option_already_in_body": 1,
                "option_already_in_kind2": 1,
                "placeholder_text": 1,
                "prompt_not_in_published_kind2": 1,
            },
        )
        # 类比真实 65637：恢复缺失的是/否选项，beat 下标保持不变。
        self.assertEqual(
            _read_json(self._out_file(2001)),
            {
                "release": RELEASE,
                "questId": 2001,
                "lines": {"2": ["是", "否"]},
            },
        )
        self.assertEqual(
            _read_json(self._out_file(2003)),
            {
                "release": RELEASE,
                "questId": 2003,
                "lines": {"1": ["报上名字", "说明来意"], "3": ["麦酒", "果汁", "水"]},
            },
        )
        self.assertEqual(
            _read_json(self._out_file(2015))["lines"], {"1": ["是", "否"]}
        )
        # 拒绝任务不产生文件
        for qid in range(2002, 2015):
            if qid in (2003,):
                continue
            self.assertFalse(self._out_file(qid).exists(), qid)
        self.assertTrue((self.out / sc.LOCK_NAME).is_file())
        self.assertEqual(
            sorted(p.name for p in self.out.iterdir()),
            [sc.LOCK_NAME, RELEASE],
        )
        files = sorted(p.name for p in (self.out / RELEASE).iterdir())
        self.assertEqual(files, ["2001.json", "2003.json", "2015.json"])
        # 主剧情包未被修改
        self.assertEqual(
            _read_json(self.story / "manifest.json")["release"], RELEASE
        )

    def test_repeat_export_replaces_atomically(self):
        first = self._export()
        self.assertEqual(first["lines"], 4)
        stale = self.out / RELEASE / "9999.json"
        stale.write_text("stale", encoding="utf-8")
        second = self._export()
        self.assertEqual(second["lines"], 4)
        self.assertEqual(second["digest"], first["digest"])
        self.assertFalse(stale.exists())
        self.assertEqual(
            sorted(p.name for p in self.out.iterdir()),
            [sc.LOCK_NAME, RELEASE],
        )
        self.assertFalse(
            any(p.name.startswith((".staging-", ".old-")) for p in self.out.iterdir())
        )

    def test_lock_failure_and_replace_failure_recovery(self):
        try:
            import fcntl  # noqa: F401
        except ImportError:
            self.skipTest("fcntl unavailable")
        self._export()
        target = self.out / RELEASE
        before = {
            p.name: p.read_bytes() for p in target.iterdir() if p.is_file()
        }
        with unittest.mock.patch("fcntl.flock", side_effect=OSError("busy")):
            with self.assertRaises(sc.StoryChoicesError) as cm:
                self._export()
        self.assertIn("锁", str(cm.exception))
        self.assertEqual(
            {p.name: p.read_bytes() for p in target.iterdir() if p.is_file()},
            before,
        )

        real_replace = sc.os.replace
        calls = []

        def flaky_replace(src, dst):
            calls.append((src, dst))
            if len(calls) == 2:
                raise OSError("模拟切换失败")
            return real_replace(src, dst)

        with unittest.mock.patch.object(sc.os, "replace", side_effect=flaky_replace):
            with self.assertRaises(sc.StoryChoicesError) as cm:
                self._export()
        message = str(cm.exception)
        self.assertIn("切换选项目录失败", message)
        self.assertIn("已恢复旧选项目录", message)
        self.assertEqual(
            {p.name: p.read_bytes() for p in target.iterdir() if p.is_file()},
            before,
        )
        self.assertFalse(
            any(p.name.startswith((".staging-", ".old-")) for p in self.out.iterdir())
        )

    def test_verify_package_empty_and_tamper_rejection(self):
        summary = self._export()
        before = _hash_tree(self.out)
        v = sc.verify_choices(
            story_dir=str(self.story), choices_dir=str(self.out)
        )
        self.assertEqual(_hash_tree(self.out), before)
        self.assertTrue(v["ok"])
        self.assertEqual(v["action"], "verify-choices")
        self.assertEqual(v["release"], RELEASE)
        self.assertEqual(v["files"], 3)
        self.assertEqual(v["lines"], 4)
        self.assertEqual(v["options"], 9)
        self.assertEqual(v["digest"], summary["digest"])
        self.assertEqual(v["bytes"], summary["bytes"])

        # 空 release 目录是合法空包
        empty = self.tmp / "empty-choices"
        (empty / RELEASE).mkdir(parents=True)
        ev = sc.verify_choices(
            story_dir=str(self.story), choices_dir=str(empty)
        )
        self.assertEqual(
            (ev["files"], ev["lines"], ev["options"]), (0, 0, 0)
        )
        self.assertEqual(
            ev["digest"],
            hashlib.sha256(b"ffxiv-story-choices-v1\n").hexdigest(),
        )

        def tamper_case(name, mutate):
            dst = self.tmp / ("tamper-" + name)
            shutil.copytree(self.out, dst)
            mutate(dst / RELEASE)
            with self.assertRaises(sc.StoryChoicesError):
                sc.verify_choices(
                    story_dir=str(self.story), choices_dir=str(dst)
                )

        def edit_json(path: Path, fn):
            obj = _read_json(path)
            fn(obj)
            path.write_text(
                json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )

        tamper_case(
            "extra-field",
            lambda d: edit_json(
                d / "2001.json", lambda o: o.update({"version": "x"})
            ),
        )
        tamper_case(
            "wrong-release",
            lambda d: edit_json(
                d / "2001.json", lambda o: o.update({"release": "other"})
            ),
        )
        tamper_case(
            "beat-not-kind2",
            lambda d: edit_json(
                d / "2001.json",
                lambda o: o.update({"lines": {"0": ["是", "否"]}}),
            ),
        )
        tamper_case(
            "dup-option",
            lambda d: edit_json(
                d / "2001.json",
                lambda o: o.update({"lines": {"2": ["是", "是"]}}),
            ),
        )
        tamper_case(
            "one-option",
            lambda d: edit_json(
                d / "2001.json",
                lambda o: o.update({"lines": {"2": ["是"]}}),
            ),
        )
        tamper_case(
            "placeholder",
            lambda d: edit_json(
                d / "2001.json",
                lambda o: o.update(
                    {"lines": {"2": ["是", "（★未使用／削除予定★）"]}}
                ),
            ),
        )
        tamper_case(
            "body-dup",
            lambda d: edit_json(
                d / "2001.json",
                lambda o: o.update({"lines": {"2": ["序言", "否"]}}),
            ),
        )
        tamper_case(
            "unknown-qid",
            lambda d: (d / "9999.json").write_text(
                (d / "2001.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            ),
        )
        tamper_case(
            "non-json-file",
            lambda d: (d / "note.txt").write_text("x", encoding="utf-8"),
        )

        missing = self.tmp / "missing-release"
        missing.mkdir()
        with self.assertRaises(sc.StoryChoicesError):
            sc.verify_choices(
                story_dir=str(self.story), choices_dir=str(missing)
            )
        with self.assertRaises(sc.StoryChoicesError):
            sc.verify_choices(
                story_dir=str(self.story), choices_dir=str(self.tmp / "nope")
            )

    def test_out_guard_and_invalid_inputs(self):
        for bad_out in (
            self.story,
            self.story / RELEASE,
            self.story / RELEASE / "quests",
            self.story / "translations",
            self.story / "translations" / RELEASE,
        ):
            with self.assertRaises(sc.StoryChoicesError):
                self._export(out_dir=str(bad_out))
        self.assertFalse((self.story / "translations").exists())
        self.assertFalse(self._out_file(2001).exists())

        empty_reader = self.tmp / "empty-reader"
        empty_reader.mkdir()
        with self.assertRaises(sc.StoryChoicesError):
            self._export(reader_out=str(empty_reader))
        with self.assertRaises(sc.StoryChoicesError):
            self._export(mix_dir=str(self.tmp / "missing-mix"))

        # 条件根结构非法
        cond_path = self.reader / "lua" / "conditions.json"
        orig = cond_path.read_bytes()
        cond_path.write_text('{"quests":[]}\n', encoding="utf-8")
        with self.assertRaises(sc.StoryChoicesError):
            self._export()
        cond_path.write_bytes(orig)

        # 缺少 CSV 文件（结构错误）
        csv_path = self.mix / "chs" / "quest" / "001" / "Test_001.csv"
        backup = csv_path.read_bytes()
        csv_path.unlink()
        with self.assertRaises(sc.StoryChoicesError):
            self._export()
        csv_path.write_bytes(backup)

        # 条件数组元素非法
        _write_json(
            cond_path,
            {"quests": {"quest/001/test_001": [{"expr": 123}]}},
        )
        with self.assertRaises(sc.StoryChoicesError):
            self._export()

    def test_condition_parser_helpers(self):
        expr = (
            '(Menu(TEXT_A_Q1, TEXT_A_A1, TEXT_A_A2)) > 0 and '
            '(YesNo(TEXT_B_Q1, TEXT_B_A1, TEXT_B_A2, DEFAULT_NO)) == true'
        )
        calls = sc._extract_calls(expr)
        self.assertEqual(
            calls,
            [
                ("Menu", ["TEXT_A_Q1", "TEXT_A_A1", "TEXT_A_A2"]),
                (
                    "YesNo",
                    ["TEXT_B_Q1", "TEXT_B_A1", "TEXT_B_A2", "DEFAULT_NO"],
                ),
            ],
        )
        parsed, reason = sc._parse_call("YesNo", calls[1][1])
        self.assertIsNone(reason)
        self.assertEqual(
            parsed,
            ("TEXT_B_Q1", ("TEXT_B_A1", "TEXT_B_A2"), "DEFAULT_NO"),
        )
        self.assertEqual(sc._parse_call("Menu", []), (None, "bad_prompt_arg"))
        self.assertEqual(
            sc._parse_call("YesNo", ["TEXT_Q"]),
            (None, "bad_option_args"),
        )
        self.assertEqual(
            sc._parse_call("Menu", ["TEXT_Q", "TEXT_A1"]),
            (None, "bad_option_args"),
        )
        self.assertTrue(sc._has_markup("<If(x)>a</If>"))
        self.assertTrue(sc._has_placeholder("（★未使用／削除予定★）"))
        self.assertFalse(sc._has_placeholder("无"))

    def test_cli_export_and_json_summary(self):
        script = Path(sc.__file__).resolve()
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
                "--reader-out",
                str(self.reader),
                "--mix",
                str(self.mix),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["action"], "choices")
        self.assertEqual(data["release"], RELEASE)
        self.assertEqual(data["lines"], 4)
        self.assertEqual(data["quest_files"], 3)
        self.assertEqual(data["out"], str(self.out.resolve()))
        self.assertEqual(
            data["release_dir"], str((self.out / RELEASE).resolve())
        )
        self.assertEqual(
            _read_json(self._out_file(2001))["lines"], {"2": ["是", "否"]}
        )

        proc_verify = subprocess.run(
            [
                sys.executable,
                str(script),
                "verify",
                "--story",
                str(self.story),
                "--choices",
                str(self.out),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc_verify.returncode, 0, proc_verify.stderr)
        vdata = json.loads(proc_verify.stdout)
        self.assertTrue(vdata["ok"])
        self.assertEqual(vdata["action"], "verify-choices")
        self.assertEqual(vdata["files"], 3)
        self.assertEqual(vdata["digest"], data["digest"])

        # CLI 错误路径：非零退出 + stderr 中文错误
        proc_bad = subprocess.run(
            [
                sys.executable,
                str(script),
                "--story",
                str(self.story),
                "--out",
                str(self.story),
                "--reader-out",
                str(self.reader),
                "--mix",
                str(self.mix),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc_bad.returncode, 1)
        self.assertIn("错误", proc_bad.stderr)

        proc_bad_verify = subprocess.run(
            [
                sys.executable,
                str(script),
                "verify",
                "--story",
                str(self.story),
                "--choices",
                str(self.tmp / "nope"),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc_bad_verify.returncode, 1)
        self.assertIn("错误", proc_bad_verify.stderr)


if __name__ == "__main__":
    unittest.main()
