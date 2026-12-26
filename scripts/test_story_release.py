#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/story_release.py 的离线回归测试（标准库 unittest + 小型合成数据）。

覆盖：
  * build（剧情静态包 + 索引；可选译文使用合成测试替身验证编排/校验/摘要/命名）
  * 失败隔离（导出失败、译文失败/校验失败、非法参数；current/previous/versions/staging 不变）
  * 复用（同 build 幂等，不重写指针/版本目录）
  * 原子激活/回滚/--no-activate/previous 语义、稳定视图
  * 损坏拒绝（故事包/索引/译文/元数据/稳定视图被破坏时 verify/activate/rollback 拒绝且不改 current）

运行（在 FFXIV-Text-Search-Engine/ 下）：
    apis/.venv/bin/python -m unittest scripts/test_story_release.py -v
或（系统 Python 会自动探测仓库内 apis/.venv 的 Flask 解释器）：
    python3 -m unittest scripts/test_story_release.py -v

真实上游与真实译文脚本的全量验收见 docs/2.0.md；本文件不联网、不连数据库。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import story_release as sr  # noqa: E402

RELEASE_SCRIPT = str(HERE / "story_release.py")


# --------------------------------------------------------------------------- #
# 合成数据：最小 rd 源（供真实 story_export.py/story_search.py 使用）
# --------------------------------------------------------------------------- #

def _write_qrd(path: Path, qrd_id: int, payload) -> None:
    path.write_text("QRD(%d,%s);\n" % (qrd_id, json.dumps(payload, ensure_ascii=False,
                                                          separators=(",", ":"))),
                    encoding="utf-8")


def write_rd_fixture(source: Path, marker: str = "v1") -> Path:
    source.mkdir(parents=True, exist_ok=True)
    q1001_beats = [
        [5, "", "", "任务一", None],
        [3, "TAG1", "甲", "台词一", None],
        [3, "TAG1", "甲", "重复台词", None],       # 同任务不同位置重复行
        [3, "TAG1", "甲", "重复台词", None],
        [7, "", "2.0 片头 CG", "", None, 0],
        [4, "CUT_SCENE_01", "", "", None, [30, 10]],
        [8, "乙", "乙", "过场台词", None],
        [0, "", "", "日志行-%s" % marker, [1, 1, 1.0, 2.0]],
        [2, "", "", "选项？", None],
        [6, "", "", "", None],
    ]
    q1002_beats = [
        [1, "", "", "待办-%s" % marker, None],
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
        {"q": 1001, "name": "任务一", "sheet": "quest/001/Foo", "level": None,
         "cat": 1, "beats": q1001_beats},
        {"q": 1002, "name": "任务二", "sheet": "quest/001/Bar", "level": 5,
         "cat": 1, "beats": q1002_beats},
    ]
    c002 = [
        {"q": 1003, "name": "第三任务", "sheet": "quest/002/Baz", "level": None,
         "cat": 2, "beats": q1003_beats},
    ]
    x001 = [
        {"q": 1004, "name": "分类任务", "sheet": "quest/009/Qux", "level": None,
         "cat": 50, "beats": q1004_beats},
    ]
    _write_qrd(source / "c001.js", 1, c001)
    _write_qrd(source / "c002.js", 2, c002)
    _write_qrd(source / "x001.js", 10001, x001)

    def counts(quests):
        beats = sum(len(q["beats"]) for q in quests)
        chars = sum(len(b[3] or "") for q in quests for b in q["beats"])
        return beats, chars

    b1, c1 = counts(c001)
    b2, c2 = counts(c002)
    bx, cx = counts(x001)
    index = {
        "n_chapters": 2,
        "n_groups": 1,
        "n_quests": 4,
        "n_chars": c1 + c2 + cx,
        "chapters": [
            {"id": 1, "title": "重生之境1", "quests": 2, "beats": b1,
             "file": "c001", "exp": 0},
            {"id": 2, "title": "苍穹之禁城1", "quests": 1, "beats": b2,
             "file": "c002", "exp": 1},
        ],
        "groups": [
            {"id": 10001, "sid": "x001", "title": "分类任务组", "section": "支线任务",
             "quests": 1, "beats": bx},
        ],
    }
    (source / "index.json").write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")) + "\n",
                                       encoding="utf-8")
    (source / "index.js").write_text("QRDIDX({});\n", encoding="utf-8")
    return source


# --------------------------------------------------------------------------- #
# 合成测试替身：模拟 scripts/story_translations.py 的 CLI/输出契约（仅测试编排）
# --------------------------------------------------------------------------- #

FAKE_TRANSLATIONS = r'''#!/usr/bin/env python3
import argparse, json, os, sys
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--story", required=True)
p.add_argument("--out", required=True)
p.add_argument("--version", default="7.58")
p.add_argument("--reader-out", default=None)
p.add_argument("--mix", default=None)
a = p.parse_args()
if os.environ.get("FAKE_TR_FAIL"):
    print("fake translation failure", file=sys.stderr)
    sys.exit(3)
mode = os.environ.get("FAKE_TR_MODE", "ok")
story = Path(a.story)
manifest = json.loads((story / "manifest.json").read_text(encoding="utf-8"))
release = manifest["release"]
cat = json.loads((story / release / "catalog.json").read_text(encoding="utf-8"))
quests = [q["id"] for ch in cat["chapters"] for q in ch["quests"]]
out = Path(a.out) / release
out.mkdir(parents=True, exist_ok=True)
total_lines = 0
files = 0
for idx, qid in enumerate(quests):
    if mode == "missing_file" and idx == 0:
        continue
    qd = json.loads((story / release / "quests" / ("%d.json" % qid)).read_text(encoding="utf-8"))
    lines = {}
    for bi, beat in enumerate(qd["beats"]):
        txt = beat["text"]
        if not txt.strip():
            continue
        if mode == "bad_double_empty" and idx == 0 and not lines:
            lines[str(bi)] = {"en": "", "ja": ""}
            continue
        if mode == "mono" and (bi % 2 == 0):
            lines[str(bi)] = {"en": "", "ja": "JA " + txt}
        else:
            lines[str(bi)] = {"en": "EN " + txt, "ja": "JA " + txt}
    obj = {"release": release, "questId": qid, "version": a.version, "lines": lines}
    (out / ("%d.json" % qid)).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
                                        encoding="utf-8")
    files += 1
    total_lines += len(lines)
print(json.dumps({"ok": True, "action": "translations", "release": release,
                  "version": a.version, "quests": len(quests), "quest_files": files,
                  "lines": total_lines}, ensure_ascii=False))
'''


def write_fake_translations(path: Path) -> Path:
    path.write_text(FAKE_TRANSLATIONS, encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# 合成测试替身：模拟 scripts/story_choices.py 的 export/verify CLI/输出契约
# --------------------------------------------------------------------------- #

FAKE_CHOICES = r'''#!/usr/bin/env python3
import argparse, hashlib, json, os, sys
from pathlib import Path

HEADER = b"ffxiv-story-choices-v1\n"


def load_story(story):
    story = Path(story)
    release = json.loads((story / "manifest.json").read_text(encoding="utf-8"))["release"]
    cat = json.loads((story / release / "catalog.json").read_text(encoding="utf-8"))
    qids = [q["id"] for ch in cat["chapters"] for q in ch["quests"]]
    quests = {
        qid: json.loads((story / release / "quests" / ("%d.json" % qid)).read_text(encoding="utf-8"))
        for qid in qids
    }
    return story, release, qids, quests


def canonical_int(text):
    return isinstance(text, str) and text.isdigit() and str(int(text)) == text and int(text) >= 0


def verify_tree(release, qids, quests, rel_dir):
    rel_dir = Path(rel_dir)
    if not rel_dir.is_dir():
        raise ValueError("缺少选项 release 目录")
    items = []
    for p in rel_dir.iterdir():
        if p.is_dir() or not p.is_file():
            raise ValueError("选项目录存在异常条目: %s" % p.name)
        if not p.name.endswith(".json") or not p.name[:-5].isdigit():
            raise ValueError("选项文件名非法: %s" % p.name)
        qid = int(p.name[:-5])
        if qid <= 0 or ("%d.json" % qid) != p.name:
            raise ValueError("选项文件名非法: %s" % p.name)
        items.append((qid, p))
    items.sort()
    h = hashlib.sha256(HEADER)
    files = lines = options = total_bytes = 0
    qid_set = set(qids)
    for qid, p in items:
        if qid not in qid_set:
            raise ValueError("选项文件对应任务不在 catalog: %s" % p.name)
        raw = p.read_bytes()
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError("选项文件不是有效 JSON: %s: %s" % (p.name, exc))
        if not isinstance(obj, dict) or set(obj.keys()) != {"release", "questId", "lines"}:
            raise ValueError("选项文件字段必须且只能为 release/questId/lines: %s" % p.name)
        if obj.get("release") != release or obj.get("questId") != qid:
            raise ValueError("选项文件元数据不匹配: %s" % p.name)
        beats = quests[qid]["beats"]
        lines_obj = obj.get("lines")
        if not isinstance(lines_obj, dict) or not lines_obj:
            raise ValueError("选项 lines 必须是非空对象: %s" % p.name)
        for k, v in lines_obj.items():
            if not canonical_int(k):
                raise ValueError("选项 beat 键非法: %s :: %r" % (p.name, k))
            bi = int(k)
            if bi >= len(beats):
                raise ValueError("选项 beat 越界: %s :: %s" % (p.name, k))
            if beats[bi].get("kind") != 2:
                raise ValueError("选项 beat 必须指向 kind2 题干: %s :: %s" % (p.name, k))
            if not isinstance(v, list) or len(v) < 2:
                raise ValueError("选项数组至少 2 项: %s :: %s" % (p.name, k))
            for opt in v:
                if not isinstance(opt, str) or not opt.strip():
                    raise ValueError("选项文本必须非空: %s :: %s" % (p.name, k))
                if "<" in opt:
                    raise ValueError("选项文本不能含标记: %s :: %s" % (p.name, k))
            if len(set(v)) != len(v):
                raise ValueError("选项文本重复: %s :: %s" % (p.name, k))
            options += len(v)
        lines += len(lines_obj)
        files += 1
        total_bytes += len(raw)
        h.update(p.name.encode("utf-8") + b"\0" + raw + b"\0")
    return {"files": files, "lines": lines, "options": options, "bytes": total_bytes,
            "digest": h.hexdigest()}


if len(sys.argv) > 1 and sys.argv[1] == "verify":
    p = argparse.ArgumentParser()
    p.add_argument("--story", required=True)
    p.add_argument("--choices", default=None)
    a = p.parse_args(sys.argv[2:])
    story, release, qids, quests = load_story(a.story)
    choices = Path(a.choices) if a.choices else story / "choices"
    rel_dir = choices / release
    try:
        stats = verify_tree(release, qids, quests, rel_dir)
    except Exception as exc:
        print("选项校验失败: %s" % exc, file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"ok": True, "action": "verify-choices", "story": str(story),
                      "release": release, "choices": str(choices), "release_dir": str(rel_dir),
                      **stats}, ensure_ascii=False))
    sys.exit(0)

p = argparse.ArgumentParser()
p.add_argument("--story", required=True)
p.add_argument("--out", required=True)
p.add_argument("--reader-out", default=None)
p.add_argument("--mix", default=None)
a = p.parse_args()
if os.environ.get("FAKE_CH_FAIL"):
    print("fake choices failure", file=sys.stderr)
    sys.exit(3)
mode = os.environ.get("FAKE_CH_MODE", "ok")
story, release, qids, quests = load_story(a.story)
out = Path(a.out)
rel_dir = out / release
rel_dir.mkdir(parents=True, exist_ok=True)
target = None
for qid in qids:
    k2s = [bi for bi, b in enumerate(quests[qid]["beats"]) if b["kind"] == 2]
    if k2s:
        if target is None:
            target = (qid, k2s[0], quests[qid]["beats"])
        if mode == "empty":
            continue
        lines = {str(k2s[0]): ["是", "否"]}
        obj = {"release": release, "questId": qid, "lines": lines}
        raw = None
        if qid == target[0]:
            if mode == "bad_kind":
                non2 = next(i for i, b in enumerate(quests[qid]["beats"]) if b["kind"] != 2)
                obj["lines"] = {str(non2): ["是", "否"]}
            elif mode == "bad_extra":
                obj["extra"] = 1
            elif mode == "bad_single":
                obj["lines"] = {str(k2s[0]): ["是"]}
            elif mode == "bad_dup":
                obj["lines"] = {str(k2s[0]): ["是", "是"]}
            elif mode == "bad_beat_oob":
                obj["lines"] = {"999": ["是", "否"]}
            elif mode == "bad_release":
                obj["release"] = "other-release"
            elif mode == "bad_json":
                raw = b"{broken"
            elif mode == "no_dir":
                continue
            elif mode == "summary_mismatch":
                pass
        if raw is None:
            raw = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        (rel_dir / ("%d.json" % qid)).write_bytes(raw)
if mode == "no_dir":
    if rel_dir.exists():
        for p in rel_dir.iterdir():
            p.unlink()
        rel_dir.rmdir()
try:
    stats = verify_tree(release, qids, quests, rel_dir)
except Exception:
    stats = {"files": 0, "lines": 0, "options": 0, "bytes": 0,
             "digest": hashlib.sha256(HEADER).hexdigest()}
summary = {"ok": True, "action": "choices", "story": str(story), "release": release,
           "out": str(out), "release_dir": str(rel_dir)}
summary.update(stats)
if mode == "summary_mismatch":
    summary["quest_files"] = stats["files"] + 1
else:
    summary["quests"] = len(qids)
    summary["quest_files"] = stats["files"]
    summary["quests_with_choices"] = stats["files"]
print(json.dumps(summary, ensure_ascii=False))
'''


def write_fake_choices(path: Path) -> Path:
    path.write_text(FAKE_CHOICES, encoding="utf-8")
    return path


def write_prereq_fixture(reader: Path) -> Path:
    """合成 quest/prereq.json（供真实 story_prerequisites.py 集成测试）。"""
    raw = {
        "1001": {"prev": [1004, 1002], "join": 1, "lock": [], "lockJoin": 2},
        "1002": {"prev": [1004], "join": 2, "lock": [], "lockJoin": 2},
        "1003": {"prev": [1002], "join": 1, "lock": [1004], "lockJoin": 2},
        "9999": {"prev": [1001], "join": 1, "lock": [], "lockJoin": 2},
    }
    p = reader / "quest" / "prereq.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(raw, ensure_ascii=False, separators=(",", ":")) + "\n",
                 encoding="utf-8")
    return reader


# --------------------------------------------------------------------------- #
# 测试辅助
# --------------------------------------------------------------------------- #

def run_main(argv, env: dict | None = None):
    """进程内调用 story_release.main，捕获 stdout(JSON)/stderr 与返回码。"""
    out, err = io.StringIO(), io.StringIO()
    env = env or {}
    with mock.patch.dict(os.environ, env, clear=False):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = sr.main([str(x) for x in argv])
    return rc, out.getvalue(), err.getvalue()


class ReleaseTestBase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="story-release-test-")
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.root = self.tmp / "release-root"
        self.rd = write_rd_fixture(self.tmp / "rd")
        self.reader_pr = write_prereq_fixture(self.tmp / "reader-pr")
        self.fake_tr = write_fake_translations(self.tmp / "fake_translations.py")
        self.fake_ch = write_fake_choices(self.tmp / "fake_choices.py")
        self._saved_tr = sr.STORY_TRANSLATIONS_SCRIPT
        self.addCleanup(setattr, sr, "STORY_TRANSLATIONS_SCRIPT", self._saved_tr)
        self._saved_ch = sr.STORY_CHOICES_SCRIPT
        self.addCleanup(setattr, sr, "STORY_CHOICES_SCRIPT", self._saved_ch)
        self._saved_pr = sr.STORY_PREREQUISITES_SCRIPT
        self.addCleanup(setattr, sr, "STORY_PREREQUISITES_SCRIPT", self._saved_pr)

    def build(self, version="v1", extra=(), env=None, expect=0):
        rc, out, err = run_main(
            ["build", "--root", str(self.root), "--version", version,
             "--source", str(self.rd), *extra],
            env=env,
        )
        if expect == 0:
            self.assertEqual(rc, 0, "build 失败:\n" + err)
            return json.loads(out), err
        self.assertEqual(rc, expect, "预期 build 退出码 %s；stderr:\n%s" % (expect, err))
        return None, err

    def run_cmd(self, sub, *extra, env=None, expect=0):
        rc, out, err = run_main([sub, "--root", str(self.root), *extra], env=env)
        data = None
        if out.strip():
            try:
                data = json.loads(out)
            except json.JSONDecodeError:
                data = None
        if expect == 0:
            self.assertEqual(rc, 0, "%s 失败:\n%s" % (sub, err))
            self.assertIsInstance(data, dict, "%s 未输出 JSON: %r" % (sub, out[:200]))
            return data, err
        self.assertEqual(rc, expect, "%s 预期退出码 %s；stderr:\n%s" % (sub, expect, err))
        return data, err

    def verify(self, *extra, expect=0):
        return self.run_cmd("verify", *extra, expect=expect)

    def status(self, expect=0):
        return self.run_cmd("status", expect=expect)

    def symlink(self, name):
        return os.readlink(str(self.root / name))

    def builds(self):
        vd = self.root / "versions"
        return sorted(p.name for p in vd.iterdir() if p.is_dir()) if vd.is_dir() else []

    def staging_left(self):
        st = self.root / ".staging"
        return sorted(p.name for p in st.iterdir()) if st.is_dir() else []

    def assert_current(self, current, previous=None):
        self.assertEqual(self.symlink("current"), "versions/" + current)
        if previous is None:
            self.assertFalse((self.root / "previous").is_symlink())
        else:
            self.assertEqual(self.symlink("previous"), "versions/" + previous)

    def assert_views(self):
        self.assertEqual(self.symlink("story"), "current/view")
        self.assertEqual(self.symlink("index/current.json"), "../current/index/current.json")
        self.assertEqual(self.symlink("index/releases"), "../current/index/releases")
        manifest = json.loads((self.root / "story" / "manifest.json").read_text(encoding="utf-8"))
        build = self.symlink("current").split("/", 1)[1]
        self.assertEqual(manifest["release"], build.split("--tr-")[0].split("--ch-")[0].split("--pr-")[0])
        view = self.root / "versions" / build / "view"
        self.assertTrue(view.is_dir() and not view.is_symlink())
        self.assertEqual(os.readlink(str(view / "manifest.json")), "../story/manifest.json")
        return manifest

    def make_legacy_layout(self):
        """把当前新版根目录回退成 v1 布局（story -> current/story、无 view 目录）。"""
        vd = self.root / "versions"
        for d in vd.iterdir():
            if d.is_dir():
                shutil.rmtree(d / "view", ignore_errors=True)
        os.unlink(str(self.root / "story"))
        os.symlink("current/story", str(self.root / "story"))

    def link_state(self, name):
        p = self.root / name
        kind = sr._path_kind(p)
        return kind, (os.readlink(str(p)) if kind == "symlink" else None)

    def story_file_text(self, release, quest_id):
        return (self.root / "story" / release / "quests" / ("%d.json" % quest_id)).read_text(encoding="utf-8")

    def translation_version(self, release, quest_id=1001):
        p = self.root / "story" / "translations" / release / ("%d.json" % quest_id)
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))["version"]


# --------------------------------------------------------------------------- #
# 测试
# --------------------------------------------------------------------------- #

class BuildVerifyTests(ReleaseTestBase):
    def test_build_verify_status_and_stable_views(self):
        summary, _ = self.build("v1")
        build = summary["build"]
        release = summary["release"]
        self.assertTrue(summary["ok"])
        self.assertTrue(summary["activated"])
        self.assertTrue(summary["changed"])
        self.assertFalse(summary["reused"])
        self.assertEqual(summary["current"], build)
        self.assertIsNone(summary["previous"])
        self.assertEqual(build, release)                    # 无译文 build=release
        self.assertEqual(summary["translations"]["enabled"], False)
        self.assertEqual(summary["story"]["quests"], 4)
        self.assertEqual(summary["story"]["beats"], 16)
        self.assertEqual(summary["index"]["n_indexed"], 12)  # 16 beat - 空文本(kind 7/4/6/6) 4 行
        self.assert_current(build, None)
        self.assert_views()
        self.assertEqual(self.staging_left(), [])
        # 版本目录内容
        vdir = self.root / "versions" / build
        for rel in ("story/manifest.json", "story/" + release + "/catalog.json",
                    "index/current.json", "index/releases/" + release + ".sqlite", "release.json"):
            self.assertTrue((vdir / rel).exists(), rel)
        meta = json.loads((vdir / "release.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["build"], build)
        self.assertEqual(meta["version"], "v1")
        self.assertEqual(meta["translations"]["enabled"], False)
        # verify
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertTrue(v["views_ok"])
        self.assertEqual(v["build"], build)
        self.assertTrue(v["is_current"])
        self.assertEqual(v["story"]["digest"], summary["story"]["digest"])
        # status
        st, _ = self.status()
        self.assertTrue(st["ok"])
        self.assertEqual(st["current"], build)
        self.assertIsNone(st["previous"])
        self.assertEqual([b["build"] for b in st["builds"]], [build])
        self.assertTrue(st["builds"][0]["is_current"])

    def test_rebuild_reuses_existing_version_idempotently(self):
        first, _ = self.build("v1")
        build = first["build"]
        pointer_bytes = (self.root / "current").is_symlink()
        release_json_before = (self.root / "versions" / build / "release.json").read_bytes()
        before_builds = self.builds()
        # 第二次 --no-activate：应复用同一 build，不切换/不改写。
        second, err = self.build("v1", ["--no-activate"])
        self.assertTrue(second["reused"])
        self.assertFalse(second["changed"])
        self.assertFalse(second["activated"])
        self.assertEqual(second["build"], build)
        self.assertEqual(second["current"], build)
        self.assertEqual(self.builds(), before_builds)
        self.assertEqual((self.root / "versions" / build / "release.json").read_bytes(), release_json_before)
        self.assertTrue(pointer_bytes)
        self.assertEqual(self.staging_left(), [])
        self.assertIn("复用", err)
        v, _ = self.verify()
        self.assertTrue(v["ok"])

    def test_failure_isolation_and_invalid_args(self):
        first, _ = self.build("v1")
        build = first["build"]
        before_versions = self.builds()
        before_manifest = (self.root / "story" / "manifest.json").read_bytes()
        # 1) 导出失败（坏 source）
        rc, out, err = run_main(["build", "--root", str(self.root), "--version", "v-bad",
                                 "--source", str(self.tmp / "missing-rd")])
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("剧情导出", err)
        self.assert_current(build, None)
        self.assertEqual(self.builds(), before_versions)
        self.assertEqual((self.root / "story" / "manifest.json").read_bytes(), before_manifest)
        self.assertEqual(self.staging_left(), [])
        # 2) 参数组合错误
        for extra in (["--with-translations"], ["--translations-version", "7.58"],
                      ["--with-translations", "--mix", str(self.tmp)]):
            rc, _, err = run_main(["build", "--root", str(self.root), "--version", "v2",
                                   "--source", str(self.rd), *extra])
            self.assertNotEqual(rc, 0, extra)
        # 3) 无 --root / activate 不存在目标 / 未知命令
        with mock.patch.dict(os.environ, {sr.ROOT_ENV: ""}, clear=False):
            rc, _, err = run_main(["status"])
            self.assertNotEqual(rc, 0)
            self.assertIn("--root", err)
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", "does-not-exist"])
        self.assertNotEqual(rc, 0)
        self.assertIn("版本不存在", err)
        self.assert_current(build, None)

    def test_cli_subprocess_exit_codes_and_json(self):
        # 真实子进程路径（--help / 缺 root 错误 / status JSON）。
        r = subprocess.run([sys.executable, RELEASE_SCRIPT, "--help"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("build", r.stdout)
        r = subprocess.run([sys.executable, RELEASE_SCRIPT, "status"], capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if k != sr.ROOT_ENV})
        self.assertEqual(r.returncode, 1)
        self.assertIn("--root", r.stderr)
        first, _ = self.build("v1")
        r = subprocess.run([sys.executable, RELEASE_SCRIPT, "status", "--root", str(self.root)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["current"], first["build"])


class TranslationBuildTests(ReleaseTestBase):
    def setUp(self):
        super().setUp()
        sr.STORY_TRANSLATIONS_SCRIPT = self.fake_tr

    def test_optional_translations_monolingual_naming_and_verify(self):
        a, _ = self.build("v1")
        self.assertFalse(a["translations"]["enabled"])
        b, _ = self.build("v2", ["--with-translations", "--translations-version", "7.58"],
                          env={"FAKE_TR_MODE": "mono"})
        self.assertTrue(b["translations"]["enabled"])
        self.assertEqual(b["translations"]["version"], "7.58")
        self.assertGreater(b["translations"]["lines"], 0)
        self.assertEqual(b["translations"]["files"], 4)
        self.assertEqual(b["current"], b["build"])
        self.assertEqual(b["previous"], a["build"])
        self.assertRegex(b["build"], r"--tr-7\.58-[0-9a-f]{8}$")
        self.assertTrue(b["build"].startswith(b["release"] + "--tr-7.58-"))
        self.assert_current(b["build"], a["build"])
        self.assert_views()
        # 译文文件：单语允许一侧空串，摘要与 release.json 一致。
        rel = b["release"]
        tr_root = self.root / "versions" / b["build"] / "story" / "translations" / rel
        files = sorted(p.name for p in tr_root.iterdir())
        self.assertEqual(files, ["1001.json", "1002.json", "1003.json", "1004.json"])
        obj = json.loads((tr_root / "1001.json").read_text(encoding="utf-8"))
        self.assertEqual(obj["release"], rel)
        self.assertEqual(obj["version"], "7.58")
        self.assertIn("0", obj["lines"])
        self.assertTrue(any(v["en"] == "" and v["ja"] for v in obj["lines"].values()))
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["translations"]["enabled"], True)
        self.assertEqual(v["translations"]["version"], "7.58")
        self.assertEqual(v["translations"]["lines"], b["translations"]["lines"])
        self.assertEqual(v["translations"]["files"], 4)
        # 稳定视图可读到译文文件（随 current）
        self.assertTrue((self.root / "story" / "translations" / rel / "1001.json").is_file())
        # 不同译文版本 → 不同 build 名（同一 release/内容，前缀不同）；--translation-version 别名可用。
        c, _ = self.build("v2", ["--with-translations", "--translation-version", "7.59"],
                          env={"FAKE_TR_MODE": "mono"})
        self.assertTrue(c["build"].startswith(c["release"] + "--tr-7.59-"))
        self.assertNotEqual(c["build"], b["build"])
        self.assertEqual(c["previous"], b["build"])
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["translations"]["version"], "7.59")

    def test_translation_failure_modes_do_not_change_current(self):
        base, _ = self.build("v1")
        build = base["build"]
        before = self.builds()
        # 1) 译文脚本失败退出
        rc, out, err = run_main(["build", "--root", str(self.root), "--version", "v2",
                                 "--source", str(self.rd), "--with-translations",
                                 "--translations-version", "7.58"],
                                env={"FAKE_TR_FAIL": "1"})
        self.assertNotEqual(rc, 0)
        self.assertIn("译文构建", err)
        self.assert_current(build, None)
        self.assertEqual(self.builds(), before)
        self.assertEqual(self.staging_left(), [])
        # 2) 译文内容出现 en/ja 双空行 → 编排层结构校验拒绝
        rc, _, err = run_main(["build", "--root", str(self.root), "--version", "v2",
                               "--source", str(self.rd), "--with-translations",
                               "--translations-version", "7.58"],
                              env={"FAKE_TR_MODE": "bad_double_empty"})
        self.assertNotEqual(rc, 0)
        self.assertIn("双空", err)
        self.assert_current(build, None)
        self.assertEqual(self.builds(), before)
        self.assertEqual(self.staging_left(), [])
        # 3) 译文文件集合缺失 → 拒绝
        rc, _, err = run_main(["build", "--root", str(self.root), "--version", "v2",
                               "--source", str(self.rd), "--with-translations",
                               "--translations-version", "7.58"],
                              env={"FAKE_TR_MODE": "missing_file"})
        self.assertNotEqual(rc, 0)
        self.assertIn("译文", err)
        self.assert_current(build, None)
        self.assertEqual(self.builds(), before)
        self.assert_views()

    def test_corrupt_translation_package_rejected(self):
        base, _ = self.build("v1")
        tr, _ = self.build("v2", ["--with-translations", "--translations-version", "7.58"],
                           env={"FAKE_TR_MODE": "mono"})
        self.assert_current(tr["build"], base["build"])
        rel = tr["release"]
        # 篡改当前译文（写入双空行）→ verify 失败；回滚仍可切回 base（校验目标 base）。
        p = self.root / "versions" / tr["build"] / "story" / "translations" / rel / "1001.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["lines"]["0"] = {"en": "", "ja": ""}
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        data, _err = self.verify(expect=1)
        self.assertFalse(data["ok"])
        self.assertIn("双空", (data.get("target_error") or "") + (data.get("view_error") or ""))
        # 试图激活损坏的当前版本（目标=当前）也会完整校验失败；使用另一个完好版本作目标。
        # 先确认损坏的当前版本不会被 activate/rollback 误切。
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", tr["build"]])
        self.assertNotEqual(rc, 0)
        self.assert_current(tr["build"], base["build"])
        # rollback 到 base 成功（base 完好），current=base, previous=tr。
        rb, _ = self.run_cmd("rollback")
        self.assertTrue(rb["ok"])
        self.assert_current(base["build"], tr["build"])
        # 试图 activate 损坏的 tr 被拒绝，current/previous 不变。
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", tr["build"]])
        self.assertNotEqual(rc, 0)
        self.assertIn("译文", err)
        self.assert_current(base["build"], tr["build"])


class ActivationRollbackTests(ReleaseTestBase):
    def test_activate_rollback_no_activate_and_previous_semantics(self):
        a, _ = self.build("v1")
        b, _ = self.build("v2")
        A, B = a["build"], b["build"]
        self.assert_current(B, A)
        # rollback -> A, previous=B
        rb, _ = self.run_cmd("rollback")
        self.assertTrue(rb["changed"])
        self.assertEqual(rb["build"], A)
        self.assert_current(A, B)
        self.assertEqual(self.assert_views()["version"], "v1")
        # 再 rollback -> B, previous=A（最近两版本切换）
        rb2, _ = self.run_cmd("rollback")
        self.assertTrue(rb2["changed"])
        self.assert_current(B, A)
        # rollback --to 指定版本
        rb3, _ = self.run_cmd("rollback", "--to", A)
        self.assertEqual(rb3["build"], A)
        self.assert_current(A, B)
        # activate 已是当前 -> no-op；previous 保持
        same, _ = self.run_cmd("activate", "--to", A)
        self.assertFalse(same["changed"])
        self.assert_current(A, B)
        # --no-activate 构建 C：不改变 current/previous
        c, _ = self.build("v3", ["--no-activate"])
        C = c["build"]
        self.assertFalse(c["activated"])
        self.assertFalse(c["changed"])
        self.assert_current(A, B)
        self.assertEqual(sorted([A, B, C]), self.builds())
        # activate C -> current=C, previous=A
        act, _ = self.run_cmd("activate", "--to", C)
        self.assertTrue(act["changed"])
        self.assert_current(C, A)
        self.assertEqual(self.assert_views()["version"], "v3")
        # rollback -> A, previous=C
        rb4, _ = self.run_cmd("rollback")
        self.assert_current(A, C)
        # 无效 activate 不改 current/previous
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", "nope"])
        self.assertNotEqual(rc, 0)
        self.assert_current(A, C)
        # 各版本 verify（--build 非当前也可校验）
        for bid in (A, B, C):
            v, _ = self.verify("--build", bid)
            self.assertTrue(v["ok"])
            self.assertEqual(v["build"], bid)
            self.assertFalse(v["views_ok"] is False)

    def test_corrupt_build_and_view_rejection(self):
        a, _ = self.build("v1")
        b, _ = self.build("v2")
        A, B = a["build"], b["build"]
        self.assert_current(B, A)
        rel_a = a["release"]
        # 1) 损坏目标 A 的索引 DB（当前是 B，A 仅为 previous）
        idx = self.root / "versions" / A / "index" / "releases" / (rel_a + ".sqlite")
        idx.write_bytes(b"not a database")
        before_views = (self.root / "story" / "manifest.json").read_bytes()
        rc, _, err = run_main(["rollback", "--root", str(self.root)])
        self.assertNotEqual(rc, 0)
        self.assertIn("校验", err)
        self.assert_current(B, A)                        # 回滚失败不改 current/previous
        self.assertEqual((self.root / "story" / "manifest.json").read_bytes(), before_views)
        data, _err = self.verify("--build", A, expect=1)
        self.assertFalse(data["ok"])
        self.assertIn("校验", data.get("target_error") or "")
        # 2) 损坏 release.json 的 A → activate 拒绝
        (self.root / "versions" / A / "release.json").write_text("{broken", encoding="utf-8")
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", A])
        self.assertNotEqual(rc, 0)
        self.assert_current(B, A)
        # 3) 损坏当前 B 的故事 manifest → verify 报错；rollback 到完好 A? A 已损坏，应拒绝；
        #    修复 A 后 rollback 可成功（证明损坏拒绝不是不可恢复的）。
        # 先恢复 A 的索引 DB 与 release.json 以测试视图损坏。
        c, _ = self.build("v3")  # 新版本 C 完好，current=C, previous=B
        C = c["build"]
        self.assert_current(C, B)
        # 篡改稳定视图 story → 指向错误目标（仍是符号链接，可由 repair 修复；普通文件一律拒绝）
        os.unlink(str(self.root / "story"))
        os.symlink("current/index", str(self.root / "story"))
        v, _err = self.verify(expect=1)
        self.assertFalse(v["ok"])
        self.assertFalse(v["views_ok"])
        self.assertIn("非预期目标", v["view_error"] or "")
        self.assertIn("repair", v["view_error"] or "")
        # activate 到 B（有效目标）会先被视图预检拒绝，current 不变
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", B])
        self.assertNotEqual(rc, 0)
        self.assertIn("repair", err)
        self.assert_current(C, B)
        # repair --to B 修复错误 symlink、重建视图并切换：previous 记录旧 current C。
        rp, _ = self.run_cmd("repair", "--to", B)
        self.assertTrue(rp["ok"])
        self.assertEqual(rp["current"], B)
        self.assertEqual(rp["previous"], C)
        self.assert_current(B, C)
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])

    def test_corrupt_current_symlink_status_verify_and_activate_recovery(self):
        a, _ = self.build("v1")
        A = a["build"]
        # 将 current 指向不存在版本
        os.unlink(str(self.root / "current"))
        os.symlink("versions/no-such-build", str(self.root / "current"))
        st, _ = self.status(expect=1)
        self.assertFalse(st["ok"])
        self.assertIn("current", st["current_error"] or "")
        self.assertFalse(st["views_ok"])
        data, _err = self.verify(expect=1)
        self.assertFalse(data["ok"])
        self.assertIn("current", data["current_error"] or "")
        # activate 到合法版本：损坏的 current 视为旧 current 无效，显式恢复 current=A；不覆盖普通文件。
        act, _ = self.run_cmd("activate", "--to", A)
        self.assertTrue(act["changed"])
        self.assert_current(A, None)
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 再次损坏（缺失 current），rollback 默认无 previous → 报错；repair --to 可恢复。
        os.unlink(str(self.root / "current"))
        rc, _, err = run_main(["rollback", "--root", str(self.root)])
        self.assertNotEqual(rc, 0)
        self.assertIn("previous", err)
        rp, _ = self.run_cmd("repair", "--to", A)
        self.assertTrue(rp["ok"])
        self.assertEqual(rp["current"], A)
        v, _ = self.verify()
        self.assertTrue(v["ok"])


class HistoryAndRecoveryTests(ReleaseTestBase):
    """task-27：历史静态 URL、同 release 译文、旧布局升级、previous==current、故障恢复、普通文件、修复。"""

    def test_historical_release_urls_and_same_release_translations(self):
        sr.STORY_TRANSLATIONS_SCRIPT = self.fake_tr
        A, _ = self.build("v1")                                          # R1 无译文
        B, _ = self.build("v2", ["--with-translations", "--translations-version", "7.58"],
                          env={"FAKE_TR_MODE": "mono"})                  # R2 + 7.58
        C, _ = self.build("v2", ["--with-translations", "--translations-version", "7.59"],
                          env={"FAKE_TR_MODE": "mono"})                  # R2 + 7.59（同 release 不同译文）
        D, _ = self.build("v1", ["--with-translations", "--translations-version", "7.58"],
                          env={"FAKE_TR_MODE": "mono"})                  # R1 + 7.58（与 A 同 release）
        R1, R2 = A["release"], B["release"]
        self.assertNotEqual(R1, R2)
        self.assertEqual(A["release"], D["release"])
        self.assertEqual(B["release"], C["release"])
        self.assertNotEqual(B["build"], C["build"])
        self.assertNotEqual(A["build"], D["build"])
        self.assert_current(D["build"], C["build"])
        self.assert_views()
        # 当前 D（R1+译文）：历史 R2 URL 与译文链接均可用；R1 译文为 active 的 7.58。
        for rel in (R1, R2):
            self.assertTrue((self.root / "story" / rel / "catalog.json").is_file(), rel)
            self.assertTrue((self.root / "story" / rel / "quests" / "1001.json").is_file(), rel)
            self.assertTrue(os.path.islink(str(self.root / "story" / rel)))
        self.assertEqual(self.translation_version(R1), "7.58")
        self.assertEqual(self.translation_version(R2), "7.59")  # 非当前 release 取最近带译文保留 build（C）
        # rollback → C（同 release R2 的 7.59）；R1 历史译文仍为 D 的 7.58。
        rb, _ = self.run_cmd("rollback")
        self.assertEqual(rb["build"], C["build"])
        self.assert_current(C["build"], D["build"])
        self.assertEqual(self.translation_version(R2), "7.59")
        self.assertEqual(self.translation_version(R1), "7.58")
        # activate 同 release R2 但译文 7.58 的 B：规范译文 URL 跟随 active build。
        self.run_cmd("activate", "--to", B["build"])
        self.assert_current(B["build"], C["build"])
        self.assertEqual(self.translation_version(R2), "7.58")
        self.assertEqual(self.translation_version(R1), "7.58")
        # activate A（R1 无译文）：R1 译文链接不存在（404）；R2 历史译文仍在；两 release 故事 URL 仍可用。
        self.run_cmd("activate", "--to", A["build"])
        self.assert_current(A["build"], B["build"])
        self.assertIsNone(self.translation_version(R1))
        self.assertIn(self.translation_version(R2), ("7.58", "7.59"))
        for rel in (R1, R2):
            self.assertTrue((self.root / "story" / rel / "catalog.json").is_file(), rel)
        # activate D：R1 译文恢复；verify 全过。
        self.run_cmd("activate", "--to", D["build"])
        self.assertEqual(self.translation_version(R1), "7.58")
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertTrue(v["views_ok"])

    def test_legacy_layout_upgrade_by_rebuild_and_activate(self):
        A, _ = self.build("v1")
        B, _ = self.build("v2")
        R1, R2 = A["release"], B["release"]
        self.assert_current(B["build"], A["build"])
        # 模拟旧版布局：story -> current/story，且各版本无 view/ 目录。
        self.make_legacy_layout()
        self.assertEqual(self.symlink("story"), "current/story")
        self.assertFalse((self.root / "story" / R1 / "catalog.json").exists())  # 旧布局旧 release 404
        v, _ = self.verify(expect=1)
        self.assertFalse(v["ok"])
        self.assertFalse(v["views_ok"])
        self.assertEqual(v["view_layout"], "legacy")
        self.assertIn("旧版", v["view_error"] or "")
        self.assertIn("repair", v["view_error"] or "")
        # 1) `--no-activate` 构建新版本会自动升级当前视图（不改 current/previous），旧 release URL 恢复。
        C, _ = self.build("v3", ["--no-activate"])
        self.assert_current(B["build"], A["build"])
        self.assertEqual(self.symlink("story"), "current/view")
        self.assert_views()
        for rel in (R1, R2, C["release"]):
            self.assertTrue((self.root / "story" / rel / "catalog.json").is_file(), rel)
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 2) 再次回退成旧布局，`activate --to A` 正常升级并切换（保留 previous=B）。
        self.make_legacy_layout()
        v, _ = self.verify(expect=1)
        self.assertEqual(v["view_layout"], "legacy")
        act, _ = self.run_cmd("activate", "--to", A["build"])
        self.assertTrue(act["changed"])
        self.assert_current(A["build"], B["build"])
        self.assertEqual(self.symlink("story"), "current/view")
        for rel in (R1, R2, C["release"]):
            self.assertTrue((self.root / "story" / rel / "catalog.json").is_file(), rel)
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertTrue(v["views_ok"])

    def test_previous_equals_current_rejected_and_repaired(self):
        A, _ = self.build("v1")
        B, _ = self.build("v2")
        cur, prev = B["build"], A["build"]
        # 人工制造 previous==current 异常（正常实现不会产生）。
        os.unlink(str(self.root / "previous"))
        os.symlink("versions/" + cur, str(self.root / "previous"))
        st, _ = self.status(expect=1)
        self.assertFalse(st["ok"])
        self.assertIn("previous 与 current 相同", st["previous_error"] or "")
        self.assertTrue(st["views_ok"])
        v, _ = self.verify(expect=1)
        self.assertFalse(v["ok"])
        self.assertIn("previous 与 current 相同", v["previous_error"] or "")
        self.assertIsNone(v["target_error"])
        self.assertTrue(v["views_ok"])
        # rollback 默认必须报错，不能静默 no-op。
        rc, _, err = run_main(["rollback", "--root", str(self.root)])
        self.assertNotEqual(rc, 0)
        self.assertIn("previous 与 current 相同", err)
        self.assertIn("拒绝静默回滚", err)
        self.assert_current(cur, cur)
        # rollback --to 当前版本也拒绝。
        rc, _, err = run_main(["rollback", "--root", str(self.root), "--to", cur])
        self.assertNotEqual(rc, 0)
        self.assertIn("即当前版本", err)
        self.assert_current(cur, cur)
        # repair 清理异常 previous（不编造更早历史）。
        rp, _ = self.run_cmd("repair")
        self.assertTrue(rp["ok"])
        self.assertTrue(rp["changed"])
        self.assertIn("previous", rp["repaired"])
        self.assert_current(cur, None)
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 再制造一次：activate --to 当前版本亦顺手清理 previous 异常，且不报错。
        os.symlink("versions/" + cur, str(self.root / "previous"))
        act, _ = self.run_cmd("activate", "--to", cur)
        self.assertFalse(act["changed"])
        self.assertIsNone(act["previous"])
        self.assert_current(cur, None)
        v, _ = self.verify()
        self.assertTrue(v["ok"])

    def test_switch_fault_injection_restores_state(self):
        A, _ = self.build("v1")
        B, _ = self.build("v2")
        cur, prev = B["build"], A["build"]
        self.assert_current(cur, prev)
        orig = sr._atomic_symlink

        # 1) 回滚时 current 写入失败：previous 必须恢复为原值，current 保持 B，视图一致。
        def fail_current(target, link_path):
            if Path(link_path) == self.root / "current":
                raise OSError("injected current failure")
            return orig(target, link_path)

        with mock.patch.object(sr, "_atomic_symlink", side_effect=fail_current):
            rc, out, err = run_main(["rollback", "--root", str(self.root)])
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("切换失败", err)
        self.assert_current(cur, prev)
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])

        # 2) activate 时 previous 首次写入失败：已恢复 previous，current 保持 B。
        failed = {"n": 0}

        def fail_previous(target, link_path):
            if Path(link_path) == self.root / "previous" and failed["n"] == 0:
                failed["n"] += 1
                raise OSError("injected previous failure")
            return orig(target, link_path)

        with mock.patch.object(sr, "_atomic_symlink", side_effect=fail_previous):
            rc, out, err = run_main(["activate", "--root", str(self.root), "--to", A["build"]])
        self.assertNotEqual(rc, 0)
        self.assertIn("切换失败", err)
        self.assert_current(cur, prev)
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 故障解除后正常回滚可用。
        rb, _ = self.run_cmd("rollback")
        self.assertEqual(rb["build"], prev)
        self.assert_current(prev, cur)

        # 3) 首次 build 在写 current 时失败：不应留下悬空 story/index 视图；版本目录保留可随后 activate。
        root2 = self.tmp / "root2"
        def fail_first_current(target, link_path):
            if Path(link_path) == root2 / "current":
                raise OSError("injected first current failure")
            return orig(target, link_path)

        with mock.patch.object(sr, "_atomic_symlink", side_effect=fail_first_current):
            rc, out, err = run_main(["build", "--root", str(root2), "--version", "v1",
                                     "--source", str(self.rd)])
        self.assertNotEqual(rc, 0)
        self.assertIn("切换失败", err)
        self.assertFalse((root2 / "current").exists() or (root2 / "current").is_symlink())
        self.assertFalse((root2 / "previous").is_symlink())
        self.assertFalse((root2 / "story").exists() or (root2 / "story").is_symlink())
        self.assertFalse((root2 / "index").exists() or (root2 / "index").is_symlink())
        build_id = A["release"]
        self.assertEqual(sorted(p.name for p in (root2 / "versions").iterdir()), [build_id])
        rc, out, err = run_main(["verify", "--root", str(root2)])
        self.assertEqual(rc, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertIn("current", payload["current_error"] or "")
        act, _ = self.run_cmd_for(root2, "activate", "--to", build_id)
        self.assertTrue(act["ok"])
        self.assertEqual(os.readlink(str(root2 / "current")), "versions/" + build_id)
        self.assertEqual(os.readlink(str(root2 / "story")), "current/view")
        v, _ = self.run_cmd_for(root2, "verify")
        self.assertTrue(v["ok"])

    def test_ordinary_files_never_overwritten(self):
        A, _ = self.build("v1")
        # 1) previous 为普通文件：activate 必须拒绝且不覆盖文件。
        B, _ = self.build("v2", ["--no-activate"])
        prev_file = self.root / "previous"
        prev_file.write_text("KEEP-PREV", encoding="utf-8")
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", B["build"]])
        self.assertNotEqual(rc, 0)
        self.assertIn("拒绝覆盖普通文件", err)
        self.assertEqual(prev_file.read_text(encoding="utf-8"), "KEEP-PREV")
        self.assert_current(A["build"], None)
        prev_file.unlink()
        act, _ = self.run_cmd("activate", "--to", B["build"])
        self.assertTrue(act["changed"])
        self.assert_current(B["build"], A["build"])
        # 2) current 为普通文件：activate/repair 都拒绝且不覆盖；手工移除后可 repair 恢复。
        cur_path = self.root / "current"
        os.unlink(str(cur_path))
        cur_path.write_text("KEEP-CURRENT", encoding="utf-8")
        for argv in (["activate", "--root", str(self.root), "--to", A["build"]],
                     ["repair", "--root", str(self.root)]):
            rc, _, err = run_main(argv)
            self.assertNotEqual(rc, 0)
            self.assertIn("拒绝覆盖普通文件", err)
            self.assertEqual(cur_path.read_text(encoding="utf-8"), "KEEP-CURRENT")
        cur_path.unlink()
        rp, _ = self.run_cmd("repair")
        self.assertTrue(rp["ok"])
        self.assert_current(A["build"], None)     # 旧 current 无效；旧 previous=B 保留（!=A）
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 3) story 为普通文件：activate/repair 都拒绝；移除后 repair 修复。
        story_path = self.root / "story"
        os.unlink(str(story_path))
        story_path.write_text("KEEP-STORY", encoding="utf-8")
        for argv in (["activate", "--root", str(self.root), "--to", B["build"]],
                     ["repair", "--root", str(self.root)]):
            rc, _, err = run_main(argv)
            self.assertNotEqual(rc, 0)
            self.assertIn("拒绝覆盖普通文件", err)
            self.assertEqual(story_path.read_text(encoding="utf-8"), "KEEP-STORY")
        story_path.unlink()
        rp, _ = self.run_cmd("repair")
        self.assertTrue(rp["ok"])
        self.assertEqual(self.symlink("story"), "current/view")
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 4) index/current.json 为普通文件：activate/repair 拒绝且文件不变；移除后 repair 修复。
        idx_cur = self.root / "index" / "current.json"
        os.unlink(str(idx_cur))
        idx_cur.write_text("KEEP-IDX", encoding="utf-8")
        for argv in (["activate", "--root", str(self.root), "--to", B["build"]],
                     ["repair", "--root", str(self.root)]):
            rc, _, err = run_main(argv)
            self.assertNotEqual(rc, 0)
            self.assertIn("拒绝覆盖普通文件", err)
            self.assertEqual(idx_cur.read_text(encoding="utf-8"), "KEEP-IDX")
        idx_cur.unlink()
        rp, _ = self.run_cmd("repair")
        self.assertTrue(rp["ok"])
        self.assertEqual(self.symlink("index/current.json"), "../current/index/current.json")
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 5) 目标版本 view 被普通文件占用：activate 拒绝且不覆盖；移除后可正常激活。
        C, _ = self.build("v3", ["--no-activate"])
        view_file = self.root / "versions" / C["build"] / "view"
        view_file.write_text("KEEP-VIEW", encoding="utf-8")
        before_current = self.symlink("current")
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", C["build"]])
        self.assertNotEqual(rc, 0)
        self.assertIn("拒绝覆盖普通文件", err)
        self.assertEqual(view_file.read_text(encoding="utf-8"), "KEEP-VIEW")
        self.assertEqual(self.symlink("current"), before_current)
        view_file.unlink()
        act, _ = self.run_cmd("activate", "--to", C["build"])
        self.assertTrue(act["changed"])
        v, _ = self.verify()
        self.assertTrue(v["ok"])

    def test_repair_damaged_current_and_empty_root(self):
        # 空根：status/verify 都输出 JSON ok=false 且退出码 1，不抛裸异常。
        empty_root = self.tmp / "empty-root"
        rc, out, err = run_main(["status", "--root", str(empty_root)])
        self.assertEqual(rc, 1)
        st = json.loads(out)
        self.assertFalse(st["ok"])
        self.assertIsNone(st["current"])
        self.assertIn("current", st["current_error"] or "")
        rc, out, err = run_main(["verify", "--root", str(empty_root)])
        self.assertEqual(rc, 1)
        v = json.loads(out)
        self.assertFalse(v["ok"])
        self.assertIsNone(v["current"])
        self.assertIn("current", v["current_error"] or "")
        # 损坏 current + previous 有效：rollback 可直接恢复（不要求 current 有效）。
        A, _ = self.build("v1")
        B, _ = self.build("v2")
        self.assert_current(B["build"], A["build"])
        os.unlink(str(self.root / "current"))
        os.symlink("versions/missing-build", str(self.root / "current"))
        rb, _ = self.run_cmd("rollback")
        self.assertEqual(rb["build"], A["build"])
        self.assert_current(A["build"], None)
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # current 损坏 + previous 损坏：repair 自动选最近有效保留版本，previous 清空。
        self.run_cmd("activate", "--to", B["build"])     # current B, previous A
        self.assert_current(B["build"], A["build"])
        os.unlink(str(self.root / "current"))
        os.symlink("versions/gone-current", str(self.root / "current"))
        os.unlink(str(self.root / "previous"))
        os.symlink("versions/gone-previous", str(self.root / "previous"))
        st, _ = self.status(expect=1)
        self.assertFalse(st["ok"])
        self.assertIn("current", st["current_error"] or "")
        self.assertIn("previous", st["previous_error"] or "")
        rp, _ = self.run_cmd("repair")
        self.assertTrue(rp["ok"])
        self.assertEqual(rp["current"], B["build"])
        self.assertIsNone(rp["previous"])
        self.assert_current(B["build"], None)
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # repair --to 指定目标：旧 current 有效则保留为 previous。
        rp2, _ = self.run_cmd("repair", "--to", A["build"])
        self.assertEqual(rp2["current"], A["build"])
        self.assertEqual(rp2["previous"], B["build"])
        self.assert_current(A["build"], B["build"])
        v, _ = self.verify()
        self.assertTrue(v["ok"])

    def run_cmd_for(self, root, sub, *extra, expect=0):
        rc, out, err = run_main([sub, "--root", str(root), *extra])
        data = json.loads(out) if out.strip() else None
        if expect == 0:
            self.assertEqual(rc, 0, "%s 失败:\n%s" % (sub, err))
            self.assertIsInstance(data, dict)
        else:
            self.assertEqual(rc, expect, "%s 预期退出码 %s；stderr:\n%s" % (sub, expect, err))
        return data, err


class ChoicesBuildTests(ReleaseTestBase):
    """task-44：--with-choices 版本命名/校验/历史视图/回滚/共存/旧布局兼容。"""

    def test_choices_naming_verify_views_and_coexistence(self):
        sr.STORY_CHOICES_SCRIPT = self.fake_ch
        sr.STORY_TRANSLATIONS_SCRIPT = self.fake_tr
        A, _ = self.build("v1")
        R1 = A["release"]
        self.assertEqual(A["build"], R1)
        self.assertFalse(A["choices"]["enabled"])
        self.assertIsNone(A["choices"]["digest"])
        self.assertIsNone(A["choices"]["files"])
        self.assertIsNone(A["choices"]["lines"])
        self.assertIsNone(A["choices"]["options"])
        self.assertIsNone(A["choices"]["bytes"])
        self.assertFalse(A["translations"]["enabled"])
        self.assert_current(A["build"], None)
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["choices"], {"enabled": False})
        # 新版 view 即使无选项包也带一个空 choices 目录。
        view_a = self.root / "versions" / A["build"] / "view"
        self.assertTrue((view_a / "translations").is_dir())
        self.assertTrue((view_a / "choices").is_dir())
        self.assertEqual(list((view_a / "choices").iterdir()), [])
        meta_a = json.loads((self.root / "versions" / A["build"] / "release.json").read_text(encoding="utf-8"))
        self.assertFalse(meta_a["choices"]["enabled"])
        self.assertIsNone(meta_a["choices"]["digest"])
        # 仅选项包：build=R1--ch-<choices digest 前8位>；base/choices 同 release 并存。
        B, _ = self.build("v1", ["--with-choices"])
        self.assertEqual(B["build"], R1 + "--ch-" + B["choices"]["digest"][:8])
        self.assertNotEqual(B["build"], A["build"])
        self.assertTrue(B["choices"]["enabled"])
        self.assertEqual(B["choices"]["files"], 1)
        self.assertEqual(B["choices"]["lines"], 1)
        self.assertEqual(B["choices"]["options"], 2)
        self.assertGreater(B["choices"]["bytes"], 0)
        self.assertFalse(B["translations"]["enabled"])
        self.assert_current(B["build"], A["build"])
        self.assert_views()
        ch_file = self.root / "versions" / B["build"] / "story" / "choices" / B["release"] / "1001.json"
        self.assertEqual(json.loads(ch_file.read_text(encoding="utf-8")),
                         {"release": R1, "questId": 1001, "lines": {"8": ["是", "否"]}})
        self.assertTrue((self.root / "story" / "choices" / R1 / "1001.json").is_file())
        view_b = self.root / "versions" / B["build"] / "view"
        self.assertEqual(os.readlink(str(view_b / "choices" / R1)),
                         "../../../%s/story/choices/%s" % (B["build"], R1))
        self.assertFalse((view_b / "translations" / R1).exists())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["choices"], B["choices"])
        meta_b = json.loads((self.root / "versions" / B["build"] / "release.json").read_text(encoding="utf-8"))
        self.assertEqual(meta_b["choices"], B["choices"])
        # 同时带译文+选项：release--tr-<tv>-<tr8>--ch-<ch8>；同 release 三种包并存。
        C, _ = self.build("v1", ["--with-choices", "--with-translations",
                                 "--translations-version", "7.58"],
                          env={"FAKE_TR_MODE": "mono"})
        self.assertEqual(
            C["build"],
            R1 + "--tr-7.58-" + C["translations"]["digest"][:8] + "--ch-" + C["choices"]["digest"][:8],
        )
        self.assertTrue(C["choices"]["enabled"])
        self.assertTrue(C["translations"]["enabled"])
        self.assert_current(C["build"], B["build"])
        self.assert_views()
        view_c = self.root / "versions" / C["build"] / "view"
        self.assertEqual(os.readlink(str(view_c / "choices" / R1)),
                         "../../../%s/story/choices/%s" % (C["build"], R1))
        self.assertEqual(os.readlink(str(view_c / "translations" / R1)),
                         "../../../%s/story/translations/%s" % (C["build"], R1))
        self.assertTrue((self.root / "story" / "choices" / R1 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "translations" / R1 / "1001.json").is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["choices"], C["choices"])
        self.assertEqual(v["translations"]["version"], "7.58")
        # 第二个 release 的 choices+译文版本；当前 view 保留两 release 的选项/译文规范链接。
        D, _ = self.build("v2", ["--with-choices", "--with-translations",
                                 "--translations-version", "7.58"],
                          env={"FAKE_TR_MODE": "mono"})
        R2 = D["release"]
        self.assertNotEqual(R1, R2)
        self.assertEqual(
            D["build"],
            R2 + "--tr-7.58-" + D["translations"]["digest"][:8] + "--ch-" + D["choices"]["digest"][:8],
        )
        self.assert_current(D["build"], C["build"])
        self.assert_views()
        view_d = self.root / "versions" / D["build"] / "view"
        self.assertEqual(os.readlink(str(view_d / "choices" / R2)),
                         "../../../%s/story/choices/%s" % (D["build"], R2))
        self.assertEqual(os.readlink(str(view_d / "choices" / R1)),
                         "../../../%s/story/choices/%s" % (C["build"], R1))
        self.assertEqual(os.readlink(str(view_d / "translations" / R1)),
                         "../../../%s/story/translations/%s" % (C["build"], R1))
        self.assertEqual(os.readlink(str(view_d / "translations" / R2)),
                         "../../../%s/story/translations/%s" % (D["build"], R2))
        self.assertTrue((self.root / "story" / "choices" / R1 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "choices" / R2 / "1001.json").is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 回滚到 C（R1 译文+选项）：R2 的 choices/译文仍作为历史链接保留。
        rb, _ = self.run_cmd("rollback")
        self.assertEqual(rb["build"], C["build"])
        self.assert_current(C["build"], D["build"])
        view_c2 = self.root / "versions" / C["build"] / "view"
        self.assertEqual(os.readlink(str(view_c2 / "choices" / R2)),
                         "../../../%s/story/choices/%s" % (D["build"], R2))
        self.assertEqual(os.readlink(str(view_c2 / "choices" / R1)),
                         "../../../%s/story/choices/%s" % (C["build"], R1))
        self.assertTrue((self.root / "story" / "choices" / R1 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "choices" / R2 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "translations" / R1 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "translations" / R2 / "1001.json").is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 切到仅选项 build B（同 R1 无译文）：当前 release 跟随当前 build，R1 译文消失；
        # R1 选项仍为 B 的选项，R2 历史 choices/译文保留。
        self.run_cmd("activate", "--to", B["build"])
        self.assert_current(B["build"], C["build"])
        self.assertTrue((self.root / "story" / "choices" / R1 / "1001.json").is_file())
        self.assertFalse((self.root / "story" / "translations" / R1 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "choices" / R2 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "translations" / R2 / "1001.json").is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 切到 base A（同 R1 无选项无译文）：当前 release 的 choices/译文均不暴露（404），
        # 即使同 release 的 B/C 带选项/译文；R2 历史链接保留。
        self.run_cmd("activate", "--to", A["build"])
        self.assert_current(A["build"], B["build"])
        self.assertFalse((self.root / "story" / "choices" / R1).exists())
        self.assertFalse((self.root / "story" / "translations" / R1).exists())
        self.assertTrue((self.root / "story" / "choices" / R2 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "translations" / R2 / "1001.json").is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # --no-activate 新 release 的选项包：不改 current/previous，但刷新当前视图纳入历史链接。
        E, _ = self.build("v3", ["--with-choices", "--no-activate"])
        R3 = E["release"]
        self.assertEqual(E["build"], R3 + "--ch-" + E["choices"]["digest"][:8])
        self.assertFalse(E["activated"])
        self.assert_current(A["build"], B["build"])
        self.assertTrue((self.root / "story" / "choices" / R3 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "choices" / R2 / "1001.json").is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])

    def test_empty_choices_package_valid_and_old_layout_compatible(self):
        sr.STORY_CHOICES_SCRIPT = self.fake_ch
        A, _ = self.build("v1")
        R1 = A["release"]
        # 模拟 task-44 之前的旧版本/旧视图：release.json 无 choices 字段、view 无 choices 目录。
        meta_path = self.root / "versions" / A["build"] / "release.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("choices", None)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        shutil.rmtree(self.root / "versions" / A["build"] / "view" / "choices")
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["choices"], {"enabled": False})
        st, _ = self.status()
        self.assertTrue(st["ok"])
        self.assertEqual(st["builds"][0]["choices"]["enabled"], False)
        # 旧布局仍可回滚/激活/修复。
        self.run_cmd("activate", "--to", A["build"])
        self.run_cmd("repair")
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 空选项包：合法启用（files=0/lines=0/options=0），与 disabled 区分（build 名/元数据/视图链接）。
        B, _ = self.build("v1", ["--with-choices"], env={"FAKE_CH_MODE": "empty"})
        self.assertEqual(B["build"], R1 + "--ch-" + B["choices"]["digest"][:8])
        self.assertTrue(B["choices"]["enabled"])
        self.assertEqual(B["choices"]["files"], 0)
        self.assertEqual(B["choices"]["lines"], 0)
        self.assertEqual(B["choices"]["options"], 0)
        self.assertEqual(B["choices"]["bytes"], 0)
        self.assertEqual(B["build"], R1 + "--ch-" + __import__("hashlib").sha256(
            b"ffxiv-story-choices-v1\n").hexdigest()[:8])
        self.assert_current(B["build"], A["build"])
        self.assertTrue((self.root / "versions" / B["build"] / "view" / "choices" / R1).is_symlink())
        self.assertTrue((self.root / "story" / "choices" / R1).is_dir())
        self.assertEqual(list((self.root / "story" / "choices" / R1).iterdir()), [])
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["choices"]["files"], 0)
        # base 与空选项包并存；回滚 base 时当前 release 的 choices 链接消失（不误暴露空目录）。
        rb, _ = self.run_cmd("rollback")
        self.assertEqual(rb["build"], A["build"])
        self.assertFalse((self.root / "story" / "choices" / R1).exists())
        v, _ = self.verify()
        self.assertTrue(v["ok"])

    def test_choices_failure_isolation_corruption_and_view_repair(self):
        sr.STORY_CHOICES_SCRIPT = self.fake_ch
        A, _ = self.build("v1")
        R1 = A["release"]
        # 非法参数组合：--translations-version 仍只允许配合 --with-translations；
        # --reader-out/--mix 需至少一个可选包开关。
        for extra, needle in [
            (["--with-choices", "--translations-version", "7.58"], "translations-version"),
            (["--with-choices", "--with-translations"], "translations-version"),
            (["--reader-out", str(self.tmp)], "reader-out"),
            (["--mix", str(self.tmp)], "mix"),
        ]:
            rc, _, err = run_main(["build", "--root", str(self.root), "--version", "v2",
                                   "--source", str(self.rd), *extra])
            self.assertNotEqual(rc, 0, extra)
            self.assertIn(needle, err, extra)
        self.assert_current(A["build"], None)
        self.assertEqual(self.builds(), [A["build"]])
        self.assertEqual(self.staging_left(), [])
        # 生成器失败/输出损坏/摘要不一致：一律失败隔离，不发布版本、不改 current/previous。
        envs = [
            {"FAKE_CH_FAIL": "1"},
            {"FAKE_CH_MODE": "bad_kind"},
            {"FAKE_CH_MODE": "bad_extra"},
            {"FAKE_CH_MODE": "bad_single"},
            {"FAKE_CH_MODE": "bad_dup"},
            {"FAKE_CH_MODE": "bad_json"},
            {"FAKE_CH_MODE": "bad_beat_oob"},
            {"FAKE_CH_MODE": "bad_release"},
            {"FAKE_CH_MODE": "no_dir"},
            {"FAKE_CH_MODE": "summary_mismatch"},
        ]
        for env in envs:
            with self.subTest(env=env):
                self.build("v2", ["--with-choices"], env=env, expect=1)
                self.assert_current(A["build"], None)
                self.assertEqual(self.builds(), [A["build"]])
                self.assertEqual(self.staging_left(), [])
                self.assert_views()
                v, _ = self.verify()
                self.assertTrue(v["ok"])
        # 失败后正常选项构建仍成功，证明 staging/校验可恢复。
        B, _ = self.build("v2", ["--with-choices"])
        self.assert_current(B["build"], A["build"])
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 损坏当前版本的选项文件：verify 失败（JSON/选项校验），但不影响回滚到完好的 base。
        ch_file = self.root / "versions" / B["build"] / "story" / "choices" / B["release"] / "1001.json"
        ch_file.write_text("{broken", encoding="utf-8")
        data, _err = self.verify(expect=1)
        self.assertFalse(data["ok"])
        self.assertIn("选项", (data.get("target_error") or "") + (data.get("view_error") or ""))
        rb, _ = self.run_cmd("rollback")
        self.assertEqual(rb["build"], A["build"])
        self.assert_current(A["build"], B["build"])
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", B["build"]])
        self.assertNotEqual(rc, 0)
        self.assertIn("选项", err)
        self.assert_current(A["build"], B["build"])
        # 重新构建完好选项版本 C；篡改稳定视图中的 choices 链接 → verify/activate 拒绝，repair 可修。
        C, _ = self.build("v3", ["--with-choices"])
        self.assert_current(C["build"], A["build"])
        view_link = self.root / "versions" / C["build"] / "view" / "choices" / C["release"]
        os.unlink(str(view_link))
        os.symlink("../../does-not-exist", str(view_link))
        data, _err = self.verify(expect=1)
        self.assertFalse(data["ok"])
        self.assertFalse(data["views_ok"])
        self.assertIn("choices", data.get("view_error") or "")
        rp, _ = self.run_cmd("repair")
        self.assertTrue(rp["ok"])
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertTrue((self.root / "story" / "choices" / C["release"] / "1001.json").is_file())


class PrerequisitesBuildTests(ReleaseTestBase):
    """task-59：--with-prerequisites 版本命名/校验/历史视图/回滚/共存/旧布局兼容。"""

    def test_prerequisites_naming_verify_views_and_coexistence(self):
        sr.STORY_CHOICES_SCRIPT = self.fake_ch
        sr.STORY_TRANSLATIONS_SCRIPT = self.fake_tr
        A, _ = self.build("v1")
        R1 = A["release"]
        self.assertFalse(A["prerequisites"]["enabled"])
        self.assertIsNone(A["prerequisites"]["digest"])
        self.assertIsNone(A["prerequisites"]["quests"])
        self.assertIsNone(A["prerequisites"]["unknown"])
        self.assertIsNone(A["prerequisites"]["bytes"])
        self.assert_current(A["build"], None)
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["prerequisites"], {"enabled": False})
        view_a = self.root / "versions" / A["build"] / "view"
        self.assertTrue((view_a / "translations").is_dir())
        self.assertTrue((view_a / "choices").is_dir())
        self.assertTrue((view_a / "prerequisites").is_dir())
        self.assertEqual(list((view_a / "prerequisites").iterdir()), [])

        # 仅前置包：build=R1--pr-<digest8>；文件为 story/prerequisites/<release>.json。
        B, _ = self.build(
            "v1", ["--with-prerequisites", "--reader-out", str(self.reader_pr)]
        )
        self.assertEqual(B["build"], R1 + "--pr-" + B["prerequisites"]["digest"][:8])
        self.assertNotEqual(B["build"], A["build"])
        self.assertTrue(B["prerequisites"]["enabled"])
        self.assertEqual(B["prerequisites"]["quests"], 4)
        self.assertEqual(B["prerequisites"]["unknown"], 1)
        self.assertGreater(B["prerequisites"]["bytes"], 0)
        self.assertEqual(len(B["prerequisites"]["digest"]), 64)
        self.assertFalse(B["translations"]["enabled"])
        self.assertFalse(B["choices"]["enabled"])
        self.assert_current(B["build"], A["build"])
        self.assert_views()
        pr_file = (
            self.root / "versions" / B["build"] / "story" / "prerequisites"
            / (R1 + ".json")
        )
        self.assertTrue(pr_file.is_file())
        pkg = json.loads(pr_file.read_text(encoding="utf-8"))
        self.assertEqual(pkg["release"], R1)
        self.assertEqual(
            pkg["quests"],
            {
                "1001": {"all": [1002, 1004], "any": [], "unknown": False},
                "1002": {"all": [], "any": [1004], "unknown": False},
                "1003": {"all": [1002], "any": [], "unknown": True},
                "1004": {"all": [], "any": [], "unknown": False},
            },
        )
        view_b = self.root / "versions" / B["build"] / "view"
        self.assertEqual(
            os.readlink(str(view_b / "prerequisites" / (R1 + ".json"))),
            "../../../%s/story/prerequisites/%s.json" % (B["build"], R1),
        )
        self.assertTrue((self.root / "story" / "prerequisites" / (R1 + ".json")).is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["prerequisites"], B["prerequisites"])
        meta_b = json.loads(
            (self.root / "versions" / B["build"] / "release.json").read_text(encoding="utf-8")
        )
        self.assertEqual(meta_b["prerequisites"], B["prerequisites"])

        # 重复构建幂等复用（不改变 current/版本）。
        B2, _ = self.build(
            "v1", ["--with-prerequisites", "--reader-out", str(self.reader_pr)]
        )
        self.assertTrue(B2["reused"])
        self.assertEqual(B2["build"], B["build"])
        self.assertEqual(B2["prerequisites"], B["prerequisites"])

        # 三包组合：tr + ch + pr 后缀顺序；verify/视图/元数据全部启用。
        C, _ = self.build(
            "v1",
            [
                "--with-translations", "--translations-version", "7.58",
                "--with-choices", "--with-prerequisites",
                "--reader-out", str(self.reader_pr),
            ],
        )
        expected_c = (
            R1 + "--tr-7.58-" + C["translations"]["digest"][:8]
            + "--ch-" + C["choices"]["digest"][:8]
            + "--pr-" + C["prerequisites"]["digest"][:8]
        )
        self.assertEqual(C["build"], expected_c)
        self.assertTrue(C["translations"]["enabled"])
        self.assertTrue(C["choices"]["enabled"])
        self.assertTrue(C["prerequisites"]["enabled"])
        self.assertEqual(C["prerequisites"], B["prerequisites"])
        self.assert_current(C["build"], B["build"])
        self.assert_views()
        view_c = self.root / "versions" / C["build"] / "view"
        self.assertEqual(
            os.readlink(str(view_c / "prerequisites" / (R1 + ".json"))),
            "../../../%s/story/prerequisites/%s.json" % (C["build"], R1),
        )
        self.assertTrue((self.root / "story" / "translations" / R1 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "choices" / R1 / "1001.json").is_file())
        self.assertTrue((self.root / "story" / "prerequisites" / (R1 + ".json")).is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["prerequisites"], C["prerequisites"])

        # 历史 release 视图：当前 release 跟随当前 build（无前置包则 404），
        # 非当前 release 取最近带前置包的保留 build。
        E, _ = self.build(
            "v2", ["--with-prerequisites", "--reader-out", str(self.reader_pr)]
        )
        R2 = E["release"]
        self.assertEqual(E["build"], R2 + "--pr-" + E["prerequisites"]["digest"][:8])
        self.assert_current(E["build"], C["build"])
        self.assert_views()
        self.assertTrue((self.root / "story" / "prerequisites" / (R2 + ".json")).is_file())
        # 当前 release=R2；R1 作为历史 release 取最近带前置包 build（C）暴露。
        self.assertTrue(
            (self.root / "story" / "prerequisites" / (R1 + ".json")).exists()
        )
        self.run_cmd("activate", "--to", B["build"])
        self.assert_current(B["build"], E["build"])
        self.assert_views()
        self.assertTrue((self.root / "story" / "prerequisites" / (R1 + ".json")).is_file())
        self.assertTrue((self.root / "story" / "prerequisites" / (R2 + ".json")).is_file())
        self.run_cmd("activate", "--to", A["build"])
        self.assert_current(A["build"], B["build"])
        self.assert_views()
        self.assertFalse(
            (self.root / "story" / "prerequisites" / (R1 + ".json")).exists()
        )
        self.assertTrue((self.root / "story" / "prerequisites" / (R2 + ".json")).is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.run_cmd("activate", "--to", B["build"])
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertTrue((self.root / "story" / "prerequisites" / (R1 + ".json")).is_file())

    def test_prerequisites_old_layout_compatible(self):
        A, _ = self.build("v1")
        R1 = A["release"]
        # 模拟旧版本/旧视图：release.json 无 prerequisites 字段、view 无 prerequisites 目录。
        meta_path = self.root / "versions" / A["build"] / "release.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("prerequisites", None)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        shutil.rmtree(self.root / "versions" / A["build"] / "view" / "prerequisites")
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["prerequisites"], {"enabled": False})
        st, _ = self.status()
        self.assertTrue(st["ok"])
        self.assertFalse(st["builds"][0]["prerequisites"]["enabled"])
        self.run_cmd("activate", "--to", A["build"])
        self.run_cmd("repair")
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 后续带前置包构建可正常建立 view/prerequisites 链接。
        B, _ = self.build(
            "v1", ["--with-prerequisites", "--reader-out", str(self.reader_pr)]
        )
        self.assert_current(B["build"], A["build"])
        self.assert_views()
        self.assertTrue((self.root / "story" / "prerequisites" / (R1 + ".json")).is_file())
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertEqual(v["prerequisites"]["enabled"], True)

    def test_prerequisites_failure_isolation_tamper_and_repair(self):
        A, _ = self.build("v1")
        # 前置源缺失：staging 失败不影响 current/versions/staging。
        src = self.reader_pr / "quest" / "prereq.json"
        backup = src.read_bytes()
        src.unlink()
        try:
            self.build(
                "v2",
                ["--with-prerequisites", "--reader-out", str(self.reader_pr)],
                expect=1,
            )
        finally:
            src.write_bytes(backup)
        self.assertEqual(self.builds(), [A["build"]])
        self.assertEqual(self.staging_left(), [])
        self.assert_current(A["build"], None)
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # --mix 仅在带译文/选项包时有效（仅前置包时拒绝）。
        self.build(
            "v2",
            [
                "--with-prerequisites", "--reader-out", str(self.reader_pr),
                "--mix", str(self.tmp),
            ],
            expect=1,
        )

        B, _ = self.build(
            "v2", ["--with-prerequisites", "--reader-out", str(self.reader_pr)]
        )
        R2 = B["release"]
        self.assert_current(B["build"], A["build"])
        self.assert_views()
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 损坏当前版本前置包：verify 失败；回滚到完好 A 成功；activate 到坏 B 被拒绝。
        pr_file = (
            self.root / "versions" / B["build"] / "story" / "prerequisites"
            / (R2 + ".json")
        )
        good_bytes = pr_file.read_bytes()
        pr_file.write_text("{broken", encoding="utf-8")
        data, _err = self.verify(expect=1)
        self.assertFalse(data["ok"])
        self.assertIn(
            "前置", (data.get("target_error") or "") + (data.get("view_error") or "")
        )
        rb, _ = self.run_cmd("rollback")
        self.assertEqual(rb["build"], A["build"])
        self.assert_current(A["build"], B["build"])
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        rc, _, err = run_main(["activate", "--root", str(self.root), "--to", B["build"]])
        self.assertNotEqual(rc, 0)
        self.assertIn("前置", err)
        self.assert_current(A["build"], B["build"])
        # 修复源并重建 v3 前置版本；篡改元数据统计 → verify 拒绝；恢复后正常。
        pr_file.write_bytes(good_bytes)
        C, _ = self.build(
            "v3", ["--with-prerequisites", "--reader-out", str(self.reader_pr)]
        )
        R3 = C["release"]
        self.assert_current(C["build"], A["build"])
        self.assert_views()
        meta_path = self.root / "versions" / C["build"] / "release.json"
        good_meta = meta_path.read_bytes()
        meta = json.loads(good_meta.decode("utf-8"))
        meta["prerequisites"]["unknown"] += 1
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        data, _err = self.verify(expect=1)
        self.assertFalse(data["ok"])
        self.assertIn(
            "前置", (data.get("target_error") or "") + (data.get("view_error") or "")
        )
        meta_path.write_bytes(good_meta)
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        # 篡改稳定视图中的 prerequisites 链接 → verify/activate 拒绝，repair 可修。
        view_link = (
            self.root / "versions" / C["build"] / "view" / "prerequisites"
            / (R3 + ".json")
        )
        os.unlink(str(view_link))
        os.symlink("../../does-not-exist", str(view_link))
        data, _err = self.verify(expect=1)
        self.assertFalse(data["ok"])
        self.assertFalse(data["views_ok"])
        self.assertIn("prerequisites", data.get("view_error") or "")
        rp, _ = self.run_cmd("repair")
        self.assertTrue(rp["ok"])
        v, _ = self.verify()
        self.assertTrue(v["ok"])
        self.assertTrue(
            (self.root / "story" / "prerequisites" / (R3 + ".json")).is_file()
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
