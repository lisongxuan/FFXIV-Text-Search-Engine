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
        self.fake_tr = write_fake_translations(self.tmp / "fake_translations.py")
        self._saved_tr = sr.STORY_TRANSLATIONS_SCRIPT
        self.addCleanup(setattr, sr, "STORY_TRANSLATIONS_SCRIPT", self._saved_tr)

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
        self.assertEqual(manifest["release"], build.split("--tr-")[0])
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
