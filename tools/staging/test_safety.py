#!/usr/bin/env python3
"""Offline safety tests for tools/staging (stdlib unittest, no network).

Run from the repository root:
    python3 -m unittest tools/staging/test_safety.py -v
(or with any Python 3.11+; no Flask/gunicorn required).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import edge  # noqa: E402
import rehearse  # noqa: E402


class WorkDirSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="ffxiv-staging-test-")).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        (self.repo / ".git").mkdir()
        self.release = self.tmp / "release"
        self.release.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_fresh_workdir_is_owned_and_only_itself_removed(self) -> None:
        wd = self.tmp / "work"
        sibling = self.tmp / "sibling-keep.txt"
        sibling.write_text("keep", encoding="utf-8")
        got, created = rehearse.prepare_work_dir(wd, self.repo, self.release)
        self.assertEqual(got, wd.resolve())
        self.assertTrue(created)
        self.assertTrue(rehearse.workdir_owned(wd))
        (wd / "src").write_text("x", encoding="utf-8")
        ok, why = rehearse.cleanup_owned_workdir(wd, self.repo, self.release)
        self.assertTrue(ok, why)
        self.assertFalse(wd.exists())
        self.assertTrue(sibling.exists(), "cleanup must not touch sibling paths")

    def test_refuses_unowned_nonempty_and_protected_dirs(self) -> None:
        foreign = self.tmp / "foreign"
        foreign.mkdir()
        (foreign / "keep.txt").write_text("user data", encoding="utf-8")
        with self.assertRaises(SystemExit):
            rehearse.prepare_work_dir(foreign, self.repo, self.release)
        self.assertTrue((foreign / "keep.txt").exists())
        for protected in (self.repo, self.release, Path.home(), Path("/")):
            with self.assertRaises(SystemExit):
                rehearse.prepare_work_dir(protected, self.repo, self.release)
        with self.assertRaises(SystemExit):
            rehearse.prepare_work_dir(self.tmp, self.repo, self.release)

    def test_cleanup_refuses_unknown_entries_and_forged_marker(self) -> None:
        wd = self.tmp / "owned"
        wd.mkdir()
        (wd / rehearse.MARKER).write_text(rehearse.MARKER_VALUE + "\n", encoding="utf-8")
        (wd / "user-note.txt").write_text("do not delete", encoding="utf-8")
        ok, why = rehearse.cleanup_owned_workdir(wd, self.repo, self.release)
        self.assertFalse(ok)
        self.assertIn("unexpected", why)
        self.assertTrue((wd / "user-note.txt").exists())
        # forged / missing marker is never removed
        (wd / rehearse.MARKER).write_text("not-ours\n", encoding="utf-8")
        ok, why = rehearse.cleanup_owned_workdir(wd, self.repo, self.release)
        self.assertFalse(ok)
        self.assertTrue(wd.exists())

    def test_owned_reuse_cleans_only_known_children(self) -> None:
        wd = self.tmp / "reuse"
        wd.mkdir()
        (wd / rehearse.MARKER).write_text(rehearse.MARKER_VALUE + "\n", encoding="utf-8")
        (wd / "src").mkdir()
        (wd / "src" / "old").write_text("x", encoding="utf-8")
        (wd / "unrelated").mkdir()
        got, created = rehearse.prepare_work_dir(wd, self.repo, self.release)
        self.assertFalse(created)
        self.assertFalse((wd / "src").exists())
        self.assertTrue((wd / "unrelated").is_dir(), "unknown child kept for manual review")


class CopySwitchSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="ffxiv-staging-test-")).resolve()
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.source = self.tmp / "source"
        self.copy = self.work / "release-root"
        for root in (self.source, self.copy):
            (root / "versions" / "build-a" / "story").mkdir(parents=True)
            (root / "versions" / "build-a" / "story" / "manifest.json").write_text("{}", encoding="utf-8")
            (root / "story").symlink_to("current/view", target_is_directory=True)
            (root / "current").symlink_to("versions/build-a", target_is_directory=True)
            (root / "versions" / "build-a" / "view").mkdir()
            (root / "versions" / "build-a" / "view" / "manifest.json").write_text("{}", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_copy_inside_workdir_is_accepted(self) -> None:
        rehearse.assert_copy_switch_safe(self.copy, self.source, self.work)

    def test_switching_on_source_or_outside_copy_is_rejected(self) -> None:
        with self.assertRaises(RuntimeError):
            rehearse.assert_copy_switch_safe(self.source, self.source, self.work)
        with self.assertRaises(RuntimeError):
            rehearse.assert_copy_switch_safe(self.source, self.copy, self.work)
        outside = self.tmp / "outside"
        shutil.copytree(self.copy, outside, symlinks=True)
        with self.assertRaises(RuntimeError):
            rehearse.assert_copy_switch_safe(outside, self.source, self.work)

    def test_copy_current_symlinked_back_to_source_is_rejected(self) -> None:
        bad = self.work / "bad-copy"
        shutil.copytree(self.copy, bad, symlinks=True)
        (bad / "current").unlink()
        (bad / "current").symlink_to(self.source / "versions" / "build-a", target_is_directory=True)
        with self.assertRaises(RuntimeError):
            rehearse.assert_copy_switch_safe(bad, self.source, self.work)


class EdgePolicyTests(unittest.TestCase):
    def test_loopback_constant(self) -> None:
        self.assertEqual(edge.LOOPBACK, "127.0.0.1")
        self.assertNotIn("--host", Path(edge.__file__).read_text(encoding="utf-8"))

    def test_cache_policy(self) -> None:
        no_store_first = edge.cache_policy("/story/manifest.json")
        self.assertEqual(no_store_first, "no-cache")
        self.assertEqual(edge.cache_policy("/story/translations/r/1.json"), "no-cache")
        self.assertEqual(edge.cache_policy("/story/choices/r/1.json"), "no-cache")
        self.assertEqual(edge.cache_policy("/story/prerequisites/r.json"), "no-cache")
        self.assertEqual(edge.cache_policy("/story/r/catalog.json"), "public, max-age=31536000, immutable")
        self.assertEqual(edge.cache_policy("/story/r/quests/1.json"), "public, max-age=31536000, immutable")
        self.assertEqual(edge.cache_policy("/assets/main-abc.js"), "public, max-age=31536000, immutable")
        self.assertEqual(edge.cache_policy("/"), "no-cache")
        self.assertEqual(edge.cache_policy("/log.html"), "no-cache")


class SnapshotTests(unittest.TestCase):
    def test_snapshot_copies_tracked_and_untracked_but_not_ignored(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git not available")
        tmp = Path(tempfile.mkdtemp(prefix="ffxiv-staging-test-")).resolve()
        try:
            repo = tmp / "repo"
            repo.mkdir()
            env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=env)
            (repo / ".gitignore").write_text("frontend/node_modules/\nfrontend/dist/\n", encoding="utf-8")
            (repo / "tracked.txt").write_text("tracked", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True, env=env)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True, env=env)
            (repo / "tracked.txt").write_text("modified in worktree", encoding="utf-8")
            (repo / "untracked.txt").write_text("untracked", encoding="utf-8")
            (repo / "frontend" / "node_modules").mkdir(parents=True)
            (repo / "frontend" / "node_modules" / "x.js").write_text("ignored", encoding="utf-8")
            (repo / "frontend" / "dist").mkdir(parents=True)
            (repo / "frontend" / "dist" / "index.html").write_text("ignored", encoding="utf-8")
            dest = tmp / "snap"
            run_dir = tmp / "run"
            run_dir.mkdir()
            meta = rehearse.snapshot_worktree(repo, dest, run_dir)
            self.assertEqual((dest / "tracked.txt").read_text(encoding="utf-8"), "modified in worktree")
            self.assertEqual((dest / "untracked.txt").read_text(encoding="utf-8"), "untracked")
            self.assertFalse((dest / "frontend" / "node_modules").exists())
            self.assertFalse((dest / "frontend" / "dist").exists())
            self.assertFalse((dest / ".git").exists())
            self.assertEqual(meta["files"], 3)
            self.assertEqual(meta["head"], subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], stdout=subprocess.PIPE, check=True
            ).stdout.decode().strip())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
