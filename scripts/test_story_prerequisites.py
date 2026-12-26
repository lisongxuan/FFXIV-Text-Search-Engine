#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""story_prerequisites.py 的单元测试（仅标准库）。"""

from __future__ import annotations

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

import story_prerequisites as sp


RELEASE = "2026-10-06-0000-0000-test"
QIDS = list(range(1001, 1014))


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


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


def make_fixture(root: Path):
    story = root / "story"
    reader = root / "reader"
    _write_json(
        story / "manifest.json",
        {
            "schema": 1,
            "release": RELEASE,
            "version": "2026.10.06.0000.0000",
        },
    )
    quests = [
        {
            "id": qid,
            "name": "任务%d" % qid,
            "sheet": "quest/001/Test_%04d" % qid,
        }
        for qid in QIDS
    ]
    _write_json(
        story / RELEASE / "catalog.json",
        {"chapters": [{"id": 1, "title": "测试章", "quests": quests}]},
    )
    raw = {
        "1002": {"prev": [1001], "join": 1, "lock": [], "lockJoin": 2},
        "1003": {"prev": [1002, 1001, 1002], "join": 1, "lock": [], "lockJoin": 2},
        "1004": {"prev": [1001, 1002], "join": 2, "lock": [], "lockJoin": 2},
        "1005": {"prev": [1001], "join": 2, "lock": [], "lockJoin": 2},
        "1006": {"prev": [1002, 999], "join": 1, "lock": [], "lockJoin": 2},
        "1007": {"prev": [999, 1001], "join": 2, "lock": [], "lockJoin": 2},
        "1008": {"prev": [], "join": 1, "lock": [1009, 1010], "lockJoin": 2},
        "1009": {"prev": [1001], "join": 1, "lock": [1008], "lockJoin": 2},
        "1010": {"prev": [], "join": 0, "lock": [], "lockJoin": 2},
        "1011": "bad-entry",
        "1012": {"prev": [1002, "1001"], "join": 1, "lock": [], "lockJoin": 2},
        "1013": {"prev": [1001], "join": 3, "lock": [], "lockJoin": 2},
        "9999": {"prev": [1001], "join": 1, "lock": [], "lockJoin": 2},
    }
    _write_json(reader / "quest" / "prereq.json", raw)
    return story, reader


class StoryPrerequisitesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="story-prereq-test-"))
        self.story, self.reader = make_fixture(self.tmp)
        self.out = self.tmp / "prereqs"
        self.file = self.out / (RELEASE + ".json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _export(self, **kwargs):
        params = {
            "story_dir": str(self.story),
            "out_dir": str(self.out),
            "reader_out": str(self.reader),
        }
        params.update(kwargs)
        return sp.export_prerequisites(**params)

    def test_export_contract_unknown_semantics_and_verify(self):
        summary = self._export()
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["action"], "prerequisites")
        self.assertEqual(summary["release"], RELEASE)
        self.assertEqual(summary["version"], "2026.10.06.0000.0000")
        self.assertEqual(summary["quests"], 13)
        self.assertEqual(summary["catalog_quests"], 13)
        self.assertEqual(
            summary["counts"],
            {"all": 2, "any": 2, "none": 2, "unknown": 7},
        )
        self.assertEqual(summary["unknown"], 7)
        self.assertEqual(summary["unknown_with_known"], 4)
        self.assertEqual(summary["unknown_empty"], 3)
        self.assertEqual(
            summary["unknown_reasons"],
            {
                "invalid_prev": 3,
                "lock": 2,
                "malformed_entry": 1,
                "unsupported_join": 1,
            },
        )
        raw = self.file.read_bytes()
        obj = json.loads(raw.decode("utf-8"))
        self.assertEqual(set(obj.keys()), {"release", "quests"})
        self.assertEqual(obj["release"], RELEASE)
        q = obj["quests"]
        self.assertEqual(
            list(q.keys()), [str(x) for x in sorted(QIDS)]
        )
        self.assertEqual(
            q["1001"], {"all": [], "any": [], "unknown": False}
        )
        self.assertEqual(
            q["1002"], {"all": [1001], "any": [], "unknown": False}
        )
        self.assertEqual(
            q["1003"], {"all": [1001, 1002], "any": [], "unknown": False}
        )
        self.assertEqual(
            q["1004"], {"all": [], "any": [1001, 1002], "unknown": False}
        )
        self.assertEqual(
            q["1005"], {"all": [], "any": [1001], "unknown": False}
        )
        self.assertEqual(
            q["1006"], {"all": [1002], "any": [], "unknown": True}
        )
        self.assertEqual(
            q["1007"], {"all": [], "any": [1001], "unknown": True}
        )
        self.assertEqual(
            q["1008"], {"all": [], "any": [], "unknown": True}
        )
        self.assertEqual(
            q["1009"], {"all": [1001], "any": [], "unknown": True}
        )
        self.assertEqual(
            q["1010"], {"all": [], "any": [], "unknown": False}
        )
        self.assertEqual(
            q["1011"], {"all": [], "any": [], "unknown": True}
        )
        self.assertEqual(
            q["1012"], {"all": [1002], "any": [], "unknown": True}
        )
        self.assertEqual(
            q["1013"], {"all": [], "any": [], "unknown": True}
        )
        self.assertNotIn("9999", q)
        self.assertEqual(
            summary["digest"],
            hashlib.sha256(
                b"ffxiv-story-prerequisites-v1\n" + raw
            ).hexdigest(),
        )
        self.assertEqual(summary["bytes"], len(raw))

        before = _hash_tree(self.out)
        v = sp.verify_prerequisites(
            story_dir=str(self.story), prerequisites_dir=str(self.out)
        )
        self.assertEqual(_hash_tree(self.out), before)
        self.assertTrue(v["ok"])
        self.assertEqual(v["action"], "verify-prerequisites")
        self.assertEqual(v["release"], RELEASE)
        self.assertEqual(v["quests"], 13)
        self.assertFalse(v["subset"])
        self.assertEqual(v["counts"], summary["counts"])
        self.assertEqual(v["digest"], summary["digest"])
        self.assertEqual(v["bytes"], summary["bytes"])

    def test_verify_tamper_and_subset(self):
        self._export()
        base = self.file.read_bytes()
        original = json.loads(base.decode("utf-8"))

        def expect_error(mutator, raw_mutator=None, allow_subset=False):
            dst = self.tmp / ("tamper-%d" % id(mutator))
            dst.mkdir(parents=True, exist_ok=True)
            if raw_mutator is not None:
                (dst / (RELEASE + ".json")).write_bytes(raw_mutator(base))
            else:
                obj = json.loads(base.decode("utf-8"))
                mutator(obj)
                (dst / (RELEASE + ".json")).write_text(
                    json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
                    + "\n",
                    encoding="utf-8",
                )
            with self.assertRaises(sp.StoryPrerequisitesError):
                sp.verify_prerequisites(
                    story_dir=str(self.story),
                    prerequisites_dir=str(dst),
                    allow_subset=allow_subset,
                )

        expect_error(lambda o: o.update({"release": "other"}))
        expect_error(lambda o: o.update({"version": "x"}))
        expect_error(lambda o: o["quests"].pop("1001"))
        expect_error(lambda o: o["quests"].update({"9999": {"all": [], "any": [], "unknown": False}}))
        expect_error(lambda o: o["quests"]["1001"].update({"extra": 1}))
        expect_error(lambda o: o["quests"]["1001"].update({"unknown": 1}))
        expect_error(lambda o: o["quests"]["1001"].update({"all": [1002], "any": [1003]}))
        expect_error(lambda o: o["quests"]["1001"].update({"all": [1001, 1001]}))
        expect_error(lambda o: o["quests"]["1001"].update({"all": [1003, 1002]}))
        expect_error(lambda o: o["quests"]["1001"].update({"all": [9999]}))
        expect_error(lambda o: o["quests"]["1001"].update({"all": ["1002"]}))
        expect_error(lambda o: o["quests"]["1001"].update({"unknown": "false"}))
        expect_error(lambda o: o.update({"quests": []}))
        expect_error(lambda o: None, raw_mutator=lambda b: b"{bad")
        expect_error(
            lambda o: None,
            raw_mutator=lambda b: b'{"release":"x","release":"y","quests":{}}',
        )

        # 子集（仅 1001/1002）默认拒绝，--allow-subset 通过
        sub = self.tmp / "subset"
        sub.mkdir()
        sub_obj = {
            "release": RELEASE,
            "quests": {
                "1001": {"all": [], "any": [], "unknown": False},
                "1002": {"all": [1001], "any": [], "unknown": False},
            },
        }
        _write_json(sub / (RELEASE + ".json"), sub_obj)
        with self.assertRaises(sp.StoryPrerequisitesError):
            sp.verify_prerequisites(
                story_dir=str(self.story), prerequisites_dir=str(sub)
            )
        v = sp.verify_prerequisites(
            story_dir=str(self.story),
            prerequisites_dir=str(sub),
            allow_subset=True,
        )
        self.assertTrue(v["ok"])
        self.assertEqual(v["quests"], 2)
        self.assertEqual(v["catalog_quests"], 13)
        self.assertTrue(v["subset"])
        self.assertEqual(v["counts"]["all"], 1)
        self.assertEqual(v["counts"]["none"], 1)

        # 缺少包/文件/目录
        with self.assertRaises(sp.StoryPrerequisitesError):
            sp.verify_prerequisites(
                story_dir=str(self.story),
                prerequisites_dir=str(self.tmp / "nope"),
            )
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaises(sp.StoryPrerequisitesError):
            sp.verify_prerequisites(
                story_dir=str(self.story),
                prerequisites_dir=str(empty),
            )
        self.assertEqual(original["release"], RELEASE)

    def test_malformed_lock_and_join_edge_cases(self):
        raw = {
            "1001": {
                "prev": [1002],
                "join": 1,
                "lock": "bad-lock",
                "lockJoin": 2,
            },
            "1002": {
                "prev": [1001],
                "join": 1,
                "lock": [1003],
                "lockJoin": 1,
            },
            "1003": {"prev": None, "join": 1, "lock": [], "lockJoin": 2},
        }
        entries, stats = sp._build_entries(QIDS[:3], raw)
        self.assertTrue(entries["1001"]["unknown"])
        self.assertTrue(entries["1002"]["unknown"])
        self.assertIn("malformed_lock", stats["unknown_reasons"])
        self.assertIn("lock", stats["unknown_reasons"])
        self.assertIn("unsupported_lock_join", stats["unknown_reasons"])
        self.assertFalse(entries["1003"]["unknown"])
        self.assertEqual(entries["1003"]["all"], [])
        # all/any 永不同时非空
        for entry in entries.values():
            self.assertFalse(entry["all"] and entry["any"])

    def test_out_guard_errors_repeat_and_lock(self):
        for bad_out in (
            self.story,
            self.story / RELEASE,
            self.story / RELEASE / "quests",
            self.story / "translations",
            self.story / "choices",
        ):
            with self.assertRaises(sp.StoryPrerequisitesError):
                self._export(out_dir=str(bad_out))
        self.assertFalse((self.story / "translations").exists())
        self.assertFalse((self.story / "choices").exists())

        with self.assertRaises(sp.StoryPrerequisitesError):
            self._export(reader_out=str(self.tmp / "missing-reader"))

        raw_path = self.reader / "quest" / "prereq.json"
        backup = raw_path.read_bytes()
        raw_path.write_text("[]\n", encoding="utf-8")
        with self.assertRaises(sp.StoryPrerequisitesError):
            self._export()
        raw_path.write_bytes(backup)

        first = self._export()
        raw1 = self.file.read_bytes()
        second = self._export()
        self.assertEqual(first["digest"], second["digest"])
        self.assertEqual(self.file.read_bytes(), raw1)
        self.assertTrue((self.out / sp.LOCK_NAME).is_file())
        self.assertFalse(
            any(p.name.startswith(".tmp-") for p in self.out.iterdir())
        )

        # 锁失败不吞
        try:
            import fcntl  # noqa: F401
        except ImportError:
            self.skipTest("fcntl unavailable")
        with unittest.mock.patch("fcntl.flock", side_effect=OSError("busy")):
            with self.assertRaises(sp.StoryPrerequisitesError) as cm:
                self._export()
        self.assertIn("锁", str(cm.exception))
        self.assertEqual(self.file.read_bytes(), raw1)

        # 原子替换失败保留旧文件且清理临时文件
        real_replace = sp.os.replace
        calls = []

        def fail_replace(src, dst):
            calls.append((src, dst))
            raise OSError("模拟写入失败")

        with unittest.mock.patch.object(sp.os, "replace", side_effect=fail_replace):
            with self.assertRaises(sp.StoryPrerequisitesError):
                self._export()
        self.assertEqual(self.file.read_bytes(), raw1)
        self.assertFalse(
            any(p.name.startswith(".tmp-") for p in self.out.iterdir())
        )

    def test_cli_export_verify_and_errors(self):
        script = Path(sp.__file__).resolve()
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
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["release"], RELEASE)
        self.assertEqual(data["quests"], 13)
        self.assertEqual(data["counts"]["unknown"], 7)
        self.assertEqual(data["file"], str(self.file.resolve()))

        proc_v = subprocess.run(
            [
                sys.executable,
                str(script),
                "verify",
                "--story",
                str(self.story),
                "--prerequisites",
                str(self.out),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc_v.returncode, 0, proc_v.stderr)
        vdata = json.loads(proc_v.stdout)
        self.assertTrue(vdata["ok"])
        self.assertEqual(vdata["action"], "verify-prerequisites")
        self.assertEqual(vdata["digest"], data["digest"])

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
                "--prerequisites",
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
