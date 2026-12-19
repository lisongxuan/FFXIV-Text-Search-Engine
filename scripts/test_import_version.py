#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/import_version.py 的离线单测。

运行：
    python3 scripts/test_import_version.py
或：
    python3 -m unittest discover -s scripts -p 'test_import_version.py' -v

约束：全程不联网、不连真实数据库；数据库路径用内存 Fake 模拟（含失败注入）。
真实数据预检只读取同级 ffxiv-datamining-mixed/chs 本地 CSV；若目录不存在则自动跳过。
"""
from __future__ import annotations

import contextlib
import csv
import datetime as dt
import io
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import import_version as iv  # noqa: E402


# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------
def write_csv_file(path: str, rows, *, bom: bool = False, headers=None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    header_rows = headers if headers is not None else [
        ["key", "0", "1"],
        ["#", "", ""],
        ["int32", "str", "str"],
    ]
    encoding = "utf-8-sig" if bom else "utf-8"
    with open(path, "w", encoding=encoding, newline="") as fh:
        writer = csv.writer(fh)
        for row in header_rows:
            writer.writerow(row)
        for row in rows:
            writer.writerow(row)


def make_dataset(files: dict[str, list[tuple]], *, bom_first: bool = True) -> str:
    """创建包含 13 个目录的最小真实结构数据集；返回临时根目录（调用方负责清理）。"""
    root = tempfile.mkdtemp(prefix="ffxiv-import-test-")
    for folder in iv.FOLDERS:
        os.makedirs(os.path.join(root, folder), exist_ok=True)
    for idx, (rel, rows) in enumerate(files.items()):
        write_csv_file(
            os.path.join(root, rel),
            rows,
            bom=(bom_first and idx == 0),
        )
    return root


class FakeDbError(RuntimeError):
    pass


class FakeCursor:
    def __init__(self, db: "FakeDB"):
        self.db = db
        self._row = None
        self.rowcount = 0
        self.closed = False

    def execute(self, sql, params=None):
        self._row = self.db.execute_sql(sql, tuple(params or ()), self)

    def executemany(self, sql, seq):
        self.db.execute_many(sql, list(seq), self)

    def fetchone(self):
        row = self._row
        self._row = None
        return row

    def fetchall(self):
        row = self._row
        self._row = None
        return [] if row is None else [row]

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class FakeConnection:
    def __init__(self, db: "FakeDB"):
        self.db = db
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.cursors: list[FakeCursor] = []

    def cursor(self):
        cursor = FakeCursor(self.db)
        self.cursors.append(cursor)
        return cursor

    def commit(self):
        self.commits += 1
        self.db.events.append("commit")

    def rollback(self):
        self.rollbacks += 1
        self.db.events.append("rollback")

    def close(self):
        self.closed = True
        self.db.events.append("close")


class FakeDB:
    """极简 MySQL/Fake 状态机：只实现 import_version.py 发出的 SQL 形态。"""

    def __init__(self):
        self.tables: dict[str, list[tuple]] = {}
        self.schemas: dict[str, str] = {}
        self.versions: list[tuple] = []
        self.versions_table = False
        self.locks: set[str] = set()
        self.events: list[str] = []
        self.fail: dict[str, object] = {}
        self.deny_lock = False
        self.connect_calls = 0
        self.connections: list[FakeConnection] = []
        self.insert_batches = 0
        self.fts_sql: list[tuple[str, str]] = []
        self.crc_sql: list[str] = []
        self.dropped: list[str] = []

    def factory(self, db_config):
        self.connect_calls += 1
        conn = FakeConnection(self)
        self.connections.append(conn)
        return conn

    def execute_sql(self, sql: str, params: tuple, cursor: FakeCursor):
        norm = " ".join(sql.split())
        if norm.startswith("SELECT GET_LOCK("):
            self.events.append("get_lock")
            if self.deny_lock:
                return (0,)
            name = params[0]
            self.locks.add(name)
            return (1,)
        if norm.startswith("SELECT RELEASE_LOCK("):
            self.locks.discard(params[0])
            self.events.append("release_lock")
            return (1,)
        if norm.startswith("CREATE TABLE IF NOT EXISTS versions"):
            self.versions_table = True
            self.events.append("create_versions_table")
            return None
        if norm.startswith("SELECT COUNT(*) FROM information_schema.tables"):
            table = params[0]
            return (1 if table in self.tables else 0,)
        if norm.startswith("SELECT COUNT(*) FROM versions"):
            lang, ver = params[0], params[1]
            return (
                sum(1 for row in self.versions if row[0] == lang and row[1] == ver),
            )
        if norm.startswith("CREATE TABLE `"):
            table = re.match(r"CREATE TABLE `([^`]+)`", norm).group(1)
            if self.fail.get("create_staging"):
                raise FakeDbError("simulated create staging failure")
            if table in self.tables:
                raise FakeDbError(f"table already exists: {table}")
            self.tables[table] = []
            self.schemas[table] = norm
            self.events.append(f"create_table:{table}")
            return None
        if norm.startswith("SELECT COUNT(*) FROM `"):
            table = re.match(r"SELECT COUNT\(\*\) FROM `([^`]+)`", norm).group(1)
            return (len(self.tables.get(table, [])),)
        if norm.startswith("ALTER TABLE `") and "ADD FULLTEXT(data)" in norm:
            table = re.match(r"ALTER TABLE `([^`]+)`", norm).group(1)
            if self.fail.get("alter_fts"):
                raise FakeDbError("simulated alter fulltext failure")
            self.fts_sql.append((table, norm))
            self.events.append(f"add_fts:{table}")
            return None
        if norm.startswith("ALTER TABLE `") and "ADD INDEX idx_crc" in norm:
            table = re.match(r"ALTER TABLE `([^`]+)`", norm).group(1)
            if self.fail.get("alter_crc"):
                raise FakeDbError("simulated alter crc index failure")
            self.crc_sql.append(norm)
            self.events.append(f"add_crc:{table}")
            return None
        if norm.startswith("RENAME TABLE `"):
            match = re.match(r"RENAME TABLE `([^`]+)` TO `([^`]+)`", norm)
            src, dst = match.group(1), match.group(2)
            if self.fail.get("rename"):
                raise FakeDbError("simulated rename failure")
            if src not in self.tables:
                raise FakeDbError(f"no such staging table: {src}")
            if dst in self.tables:
                raise FakeDbError(f"destination table exists: {dst}")
            self.tables[dst] = self.tables.pop(src)
            self.schemas[dst] = self.schemas.pop(src)
            self.events.append(f"rename:{src}->{dst}")
            return None
        if norm.startswith("DROP TABLE IF EXISTS `"):
            table = re.match(r"DROP TABLE IF EXISTS `([^`]+)`", norm).group(1)
            self.tables.pop(table, None)
            self.schemas.pop(table, None)
            self.dropped.append(table)
            self.events.append(f"drop:{table}")
            return None
        if norm.startswith("INSERT INTO versions"):
            if self.fail.get("version_insert"):
                raise FakeDbError("simulated versions insert failure")
            lang, ver, run_date = params
            self.versions.append((lang, ver, run_date))
            cursor.rowcount = 1
            self.events.append(f"version_insert:{lang}:{ver}")
            return None
        raise FakeDbError(f"unhandled SQL in FakeDB: {norm[:200]}")

    def execute_many(self, sql: str, rows: list[tuple], cursor: FakeCursor):
        norm = " ".join(sql.split())
        match = re.match(
            r"INSERT INTO `([^`]+)` \(id, name, data, path\) VALUES", norm
        )
        if not match:
            raise FakeDbError(f"unhandled executemany SQL: {norm[:200]}")
        table = match.group(1)
        self.insert_batches += 1
        self.events.append(f"insert_batch:{table}:{len(rows)}")
        fail_at = self.fail.get("insert_batch")
        if fail_at is True or fail_at == self.insert_batches:
            raise FakeDbError(f"simulated insert failure at batch {self.insert_batches}")
        if table not in self.tables:
            raise FakeDbError(f"no such table for insert: {table}")
        self.tables[table].extend(rows)
        cursor.rowcount = len(rows)

    def staging_tables(self) -> list[str]:
        return [name for name in self.tables if "__stg_" in name]


def make_plan(files=None, *, language="cn", version="7.58"):
    data = files if files is not None else {
        "quest/001/Test.csv": [
            (0, "TEXT_T_SEQ_00", "甲"),
            (1, "TEXT_T_SEQ_01", "乙"),
            (2, "TEXT_T_SEQ_02", "丙"),
        ]
    }
    root = make_dataset(data)
    return root, iv.run_preflight(language, version, root)


class DatasetMixin:
    def make_root(self, files: dict[str, list[tuple]]) -> str:
        root = make_dataset(files)
        self.addCleanup(shutil.rmtree, root, True)
        return root


# ---------------------------------------------------------------------------
# 1. 语言/版本/表名校验
# ---------------------------------------------------------------------------
class IdentityTests(unittest.TestCase):
    def test_valid_identity_and_table_name(self):
        self.assertEqual(iv.normalize_language(" CN "), "cn")
        self.assertEqual(iv.normalize_version(" 7.58 "), "7.58")
        self.assertEqual(iv.make_table_name("cn", "7.58"), "cn_7_58")
        self.assertEqual(iv.make_table_name("jp", "7.05"), "jp_7_05")
        self.assertEqual(iv.make_table_name("de", "7.58.1"), "de_7_58_1")
        self.assertEqual(iv.make_table_name("kr", "7.58"), "kr_7_58")

    def test_invalid_language(self):
        for bad in ("", "c", "abcd", "zh-cn", "c1", "中文", "z h"):
            with self.subTest(language=bad):
                with self.assertRaises(iv.ImportValidationError):
                    iv.normalize_language(bad)

    def test_invalid_version(self):
        for bad in ("", "7.58h", "v7.58", "7..58", "7.1000", ".58", "7.", "7.58-1", "7.58/1"):
            with self.subTest(version=bad):
                with self.assertRaises(iv.ImportValidationError):
                    iv.normalize_version(bad)

    def test_folders_exactly_13_and_excludes_story(self):
        self.assertEqual(len(iv.FOLDERS), 13)
        self.assertIn("quest", iv.FOLDERS)
        self.assertIn("cut_scene", iv.FOLDERS)
        self.assertIn("warp", iv.FOLDERS)
        self.assertNotIn("story", iv.FOLDERS)
        self.assertEqual(len(set(iv.FOLDERS)), 13)

    def test_quote_identifier_guard(self):
        self.assertEqual(iv._q("cn_7_58"), "`cn_7_58`")
        with self.assertRaises(iv.ImportValidationError):
            iv._q("cn_7_58; DROP TABLE x")


# ---------------------------------------------------------------------------
# 2. 离线预检 / CSV 校验 / 路径
# ---------------------------------------------------------------------------
class PreflightTests(DatasetMixin, unittest.TestCase):
    def test_preflight_synthetic_stats_paths_and_bom(self):
        root = self.make_root(
            {
                "quest/001/Test.csv": [
                    (0, "TEXT_T_SEQ_00", "你好"),
                    (1, "TEXT_T_SEQ_01", ""),
                    (2, "TEXT_T_SEQ_02", "世界"),
                ],
                "content/Note.csv": [(0, "NOTE_KEY", "内容")],
            }
        )
        # 非 CSV 应被忽略；路径必须为 POSIX 相对路径（无目录前缀、无 .csv 之外的变化）
        with open(os.path.join(root, "quest", "001", "ignore.txt"), "w", encoding="utf-8") as fh:
            fh.write("not a csv")
        plan = iv.run_preflight("CN", "7.58", root)
        self.assertEqual(plan.language, "cn")
        self.assertEqual(plan.version, "7.58")
        self.assertEqual(plan.table_name, "cn_7_58")
        self.assertEqual(plan.directory, os.path.abspath(root))
        self.assertEqual(plan.file_count, 2)
        self.assertEqual(plan.row_count, 3)
        self.assertEqual(plan.empty_rows_skipped, 1)
        self.assertEqual(plan.per_folder_files["quest"], 1)
        self.assertEqual(plan.per_folder_files["content"], 1)
        self.assertEqual(plan.per_folder_rows["quest"], 2)
        self.assertEqual(plan.per_folder_rows["content"], 1)
        self.assertEqual(sum(plan.per_folder_files.values()), 2)
        self.assertEqual(sum(plan.per_folder_rows.values()), 3)
        self.assertEqual(set(plan.per_folder_rows), set(iv.FOLDERS))

    def test_preflight_accepts_quoted_multiline_and_extra_columns(self):
        root = self.make_root(
            {
                "quest/002/Quoted.csv": [
                    (7, "TEXT_Q", "第一行\n第二行,带逗号"),
                    (8, "TEXT_Q2", "third", "extra-column-ignored"),
                ]
            }
        )
        plan = iv.run_preflight("cn", "7.58", root)
        self.assertEqual(plan.row_count, 2)

    def test_preflight_duplicate_only_counts_nonempty_rows(self):
        # 空 data 行不写入，因此不与后续同 id 行冲突
        root = self.make_root(
            {"quest/001/Dup.csv": [(1, "K1", ""), (1, "K2", "有效")]}
        )
        plan = iv.run_preflight("cn", "7.58", root)
        self.assertEqual(plan.row_count, 1)
        self.assertEqual(plan.empty_rows_skipped, 1)

    def test_preflight_missing_folder(self):
        root = tempfile.mkdtemp(prefix="ffxiv-import-missing-")
        self.addCleanup(shutil.rmtree, root, True)
        for folder in iv.FOLDERS:
            if folder == "warp":
                continue
            os.makedirs(os.path.join(root, folder))
        with self.assertRaises(iv.ImportValidationError) as cm:
            iv.run_preflight("cn", "7.58", root)
        self.assertIn("warp", str(cm.exception))
        self.assertIn("13", str(cm.exception))

    def test_preflight_rejects_bad_directory_and_empty_dataset(self):
        with self.assertRaises(iv.ImportValidationError):
            iv.run_preflight("cn", "7.58", "/definitely/not/a/real/dir")
        root = self.make_root({})
        with self.assertRaises(iv.ImportValidationError) as cm:
            iv.run_preflight("cn", "7.58", root)
        self.assertIn("未找到任何 .csv", str(cm.exception))

    def test_preflight_rejects_csv_errors(self):
        cases = {
            "invalid-id": (
                {"quest/001/A.csv": [("x", "N", "D")]},
                "id 不是整数",
            ),
            "short-row": (
                {"quest/001/A.csv": [(0, "only-two")]},
                "列数不足",
            ),
            "duplicate-id": (
                {"quest/001/A.csv": [(1, "N1", "D1"), (1, "N2", "D2")]},
                "重复的 id=1",
            ),
            "id-negative": (
                {"quest/001/A.csv": [(-1, "N", "D")]},
                "INT 范围",
            ),
            "id-too-large": (
                {"quest/001/A.csv": [(2_147_483_648, "N", "D")]},
                "INT 范围",
            ),
            "name-too-long": (
                {"quest/001/A.csv": [(1, "N" * 256, "D")]},
                "name 过长",
            ),
        }
        for label, (files, expected) in cases.items():
            with self.subTest(case=label):
                root = make_dataset(files)
                self.addCleanup(shutil.rmtree, root, True)
                with self.assertRaises(iv.ImportValidationError) as cm:
                    iv.run_preflight("cn", "7.58", root)
                self.assertIn(expected, str(cm.exception))

    def test_preflight_rejects_bad_header_and_bad_utf8(self):
        root = self.make_root({})
        bad_header = os.path.join(root, "quest", "BadHeader.csv")
        with open(bad_header, "w", encoding="utf-8") as fh:
            fh.write("key,0,1\n#\n")
        with self.assertRaises(iv.ImportValidationError) as cm:
            iv.run_preflight("cn", "7.58", root)
        self.assertIn("不足 3 行表头", str(cm.exception))

        os.remove(bad_header)
        bad_utf8 = os.path.join(root, "quest", "BadUtf8.csv")
        with open(bad_utf8, "wb") as fh:
            fh.write("key,0,1\n#\nint32,str,str\n".encode("utf-8"))
            fh.write(b"0,\xff\xfe,data\n")
        with self.assertRaises(iv.ImportValidationError) as cm:
            iv.run_preflight("cn", "7.58", root)
        self.assertIn("UTF-8", str(cm.exception))

    def test_preflight_empty_data_row_still_validates_id(self):
        root = self.make_root({"quest/001/A.csv": [("oops", "N", "")]})
        with self.assertRaises(iv.ImportValidationError) as cm:
            iv.run_preflight("cn", "7.58", root)
        self.assertIn("id 不是整数", str(cm.exception))

    def test_preflight_rejects_too_long_path(self):
        root = self.make_root({})
        deep_dir = os.path.join(root, "quest", "a" * 90, "b" * 90, "c" * 90)
        os.makedirs(deep_dir)
        write_csv_file(os.path.join(deep_dir, "d.csv"), [(0, "N", "D")])
        with self.assertRaises(iv.ImportValidationError) as cm:
            iv.run_preflight("cn", "7.58", root)
        self.assertIn("path 过长", str(cm.exception))


# ---------------------------------------------------------------------------
# 3. 配置外置
# ---------------------------------------------------------------------------
class ConfigTests(unittest.TestCase):
    def _write_cfg(self, text: str) -> str:
        fd, path = tempfile.mkstemp(prefix="ffxiv-cfg-", suffix=".ini")
        os.close(fd)
        self.addCleanup(os.remove, path)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_load_db_config_explicit_file(self):
        path = self._write_cfg(
            "[database]\nhost = 127.0.0.1\nport = 33060\nuser = tester\n"
            "password = not-a-real-secret\ndatabase = testdb\n"
        )
        cfg = iv.load_db_config(path)
        self.assertEqual(
            cfg,
            {
                "host": "127.0.0.1",
                "port": 33060,
                "user": "tester",
                "password": "not-a-real-secret",
                "database": "testdb",
            },
        )

    def test_load_db_config_errors(self):
        with self.assertRaises(iv.ImportValidationError):
            iv.load_db_config("")
        with self.assertRaises(iv.ImportValidationError):
            iv.load_db_config("/definitely/not/here.ini")
        bad_section = self._write_cfg("[other]\nhost=x\n")
        with self.assertRaises(iv.ImportValidationError) as cm:
            iv.load_db_config(bad_section)
        self.assertIn("[database]", str(cm.exception))
        missing_key = self._write_cfg("[database]\nhost=x\nport=3306\nuser=u\n")
        with self.assertRaises(iv.ImportValidationError) as cm:
            iv.load_db_config(missing_key)
        self.assertIn("password", str(cm.exception))
        bad_port = self._write_cfg(
            "[database]\nhost=x\nport=abc\nuser=u\npassword=p\ndatabase=d\n"
        )
        with self.assertRaises(iv.ImportValidationError):
            iv.load_db_config(bad_port)


# ---------------------------------------------------------------------------
# 4. 执行（Fake DB）：成功、拒绝、锁、失败恢复
# ---------------------------------------------------------------------------
class ExecuteTests(DatasetMixin, unittest.TestCase):
    CFG = {"host": "h", "port": 3306, "user": "u", "password": "p", "database": "d"}

    def _setup(self, files=None, *, language="cn", version="7.58"):
        root = self.make_root(files or {
            "quest/001/Test.csv": [
                (0, "TEXT_T_SEQ_00", "甲"),
                (1, "TEXT_T_SEQ_01", "乙"),
                (2, "TEXT_T_SEQ_02", "丙"),
            ]
        })
        plan = iv.run_preflight(language, version, root)
        return root, plan, FakeDB()

    def test_execute_success_cn_uses_ngram_and_atomic_order(self):
        _root, plan, db = self._setup()
        run_date = dt.datetime(2026, 12, 20, 1, 2, 3)
        result = iv.execute_import(
            plan,
            self.CFG,
            connect=db.factory,
            batch_size=2,
            staging_token="unit",
            now=run_date,
        )
        self.assertEqual(result.table_name, "cn_7_58")
        self.assertEqual(result.staging_table, "cn_7_58__stg_unit")
        self.assertEqual(result.file_count, 1)
        self.assertEqual(result.row_count, 3)
        self.assertEqual(result.run_date, "2026-12-20 01:02:03")
        # 最终表存在、暂存表不存在、rows 完整
        self.assertIn("cn_7_58", db.tables)
        self.assertEqual(db.staging_tables(), [])
        self.assertEqual(
            db.tables["cn_7_58"],
            [
                (0, "TEXT_T_SEQ_00", "甲", "quest/001/Test.csv"),
                (1, "TEXT_T_SEQ_01", "乙", "quest/001/Test.csv"),
                (2, "TEXT_T_SEQ_02", "丙", "quest/001/Test.csv"),
            ],
        )
        # schema：主键 + idx_name + idx_path + FULLTEXT(ngram) + idx_crc
        schema = db.schemas["cn_7_58"]
        self.assertIn("PRIMARY KEY (id, path)", schema)
        self.assertIn("KEY idx_name (name)", schema)
        self.assertIn("KEY idx_path (path)", schema)
        self.assertEqual(len(db.fts_sql), 1)
        self.assertIn("WITH PARSER ngram", db.fts_sql[0][1])
        self.assertEqual(len(db.crc_sql), 1)
        self.assertIn("((CRC32(data)))", db.crc_sql[0])
        # versions 一行，锁已释放，连接已关闭
        self.assertEqual(db.versions, [("cn", "7.58", run_date)])
        self.assertEqual(db.locks, set())
        self.assertTrue(all(conn.closed for conn in db.connections))
        # 顺序：先加锁→查重→建暂存表→写入→建索引→RENAME→登记 versions→释放锁
        events = db.events
        self.assertLess(events.index("get_lock"), events.index("create_table:cn_7_58__stg_unit"))
        self.assertLess(events.index("add_fts:cn_7_58__stg_unit"), events.index("rename:cn_7_58__stg_unit->cn_7_58"))
        self.assertLess(events.index("rename:cn_7_58__stg_unit->cn_7_58"), events.index("version_insert:cn:7.58"))
        self.assertLess(events.index("version_insert:cn:7.58"), events.index("release_lock"))
        self.assertEqual(
            [e for e in events if e.startswith("insert_batch:")],
            ["insert_batch:cn_7_58__stg_unit:2", "insert_batch:cn_7_58__stg_unit:1"],
        )

    def test_execute_en_uses_default_parser_and_multiple_batches(self):
        _root, plan, db = self._setup(
            {
                "content/A.csv": [
                    (0, "K0", "v0"),
                    (1, "K1", "v1"),
                    (2, "K2", "v2"),
                    (3, "K3", "v3"),
                    (4, "K4", "v4"),
                ],
                "content/Empty.csv": [(0, "K", "")],
            },
            language="en",
        )
        result = iv.execute_import(
            plan, self.CFG, connect=db.factory, batch_size=2, staging_token="en"
        )
        self.assertEqual(result.table_name, "en_7_58")
        self.assertEqual(result.row_count, 5)
        self.assertEqual(len(db.tables["en_7_58"]), 5)
        self.assertEqual(db.fts_sql[0][1].endswith("ADD FULLTEXT(data)"), True)
        self.assertNotIn("WITH PARSER ngram", db.fts_sql[0][1])
        self.assertEqual(
            [e for e in db.events if e.startswith("insert_batch:")],
            [
                "insert_batch:en_7_58__stg_en:2",
                "insert_batch:en_7_58__stg_en:2",
                "insert_batch:en_7_58__stg_en:1",
            ],
        )
        self.assertEqual(db.versions[0][:2], ("en", "7.58"))

    def test_execute_refuses_existing_table(self):
        _root, plan, db = self._setup()
        db.tables["cn_7_58"] = [("old",)]
        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(plan, self.CFG, connect=db.factory, staging_token="unit")
        self.assertIn("已存在", str(cm.exception))
        self.assertIn("7.58.1", str(cm.exception))
        self.assertEqual(db.staging_tables(), [])
        self.assertEqual(db.versions, [])
        self.assertEqual(db.tables["cn_7_58"], [("old",)])
        self.assertEqual(db.locks, set())
        self.assertEqual(db.insert_batches, 0)

    def test_execute_refuses_existing_version(self):
        _root, plan, db = self._setup()
        db.versions.append(("cn", "7.58", dt.datetime(2026, 1, 1)))
        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(plan, self.CFG, connect=db.factory, staging_token="unit")
        self.assertIn("已登记", str(cm.exception))
        self.assertEqual(db.staging_tables(), [])
        self.assertEqual(len(db.versions), 1)
        self.assertEqual(db.locks, set())

    def test_execute_lock_busy_refuses_without_writes(self):
        _root, plan, db = self._setup()
        db.deny_lock = True
        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(plan, self.CFG, connect=db.factory, staging_token="unit")
        self.assertIn("无法获取导入锁", str(cm.exception))
        self.assertEqual(db.tables, {})
        self.assertEqual(db.versions, [])
        self.assertFalse(db.versions_table)
        self.assertEqual(db.insert_batches, 0)
        self.assertEqual(db.locks, set())
        self.assertTrue(db.connections[0].closed)

    def test_execute_connect_failure(self):
        _root, plan, db = self._setup()

        def broken(_cfg):
            raise OSError("connection refused")

        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(plan, self.CFG, connect=broken)
        self.assertIn("数据库连接失败", str(cm.exception))
        self.assertEqual(db.tables, {})

    def test_execute_invalid_batch_and_token_before_connect(self):
        _root, plan, db = self._setup()
        with self.assertRaises(iv.ImportValidationError):
            iv.execute_import(plan, self.CFG, connect=db.factory, batch_size=0)
        with self.assertRaises(iv.ImportValidationError):
            iv.execute_import(plan, self.CFG, connect=db.factory, lock_timeout=-1)
        with self.assertRaises(iv.ImportValidationError):
            iv.execute_import(plan, self.CFG, connect=db.factory, staging_token="Bad-Token")
        self.assertEqual(db.connect_calls, 0)

    def test_execute_insert_failure_cleans_staging(self):
        _root, plan, db = self._setup()
        db.fail["insert_batch"] = 2
        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(
                plan, self.CFG, connect=db.factory, batch_size=1, staging_token="unit"
            )
        message = str(cm.exception)
        self.assertIn("导入失败", message)
        self.assertIn("已清理暂存表", message)
        self.assertNotIn("cn_7_58", db.tables)
        self.assertEqual(db.staging_tables(), [])
        self.assertIn("cn_7_58__stg_unit", db.dropped)
        self.assertEqual(db.versions, [])
        self.assertEqual(db.locks, set())
        self.assertGreaterEqual(db.connections[0].rollbacks, 1)
        self.assertTrue(db.connections[0].closed)

    def test_execute_alter_failures_clean_staging(self):
        for key in ("alter_fts", "alter_crc"):
            with self.subTest(fail=key):
                _root, plan, db = self._setup()
                db.fail[key] = True
                with self.assertRaises(iv.ImportExecutionError) as cm:
                    iv.execute_import(
                        plan, self.CFG, connect=db.factory, staging_token="unit"
                    )
                self.assertIn("已清理暂存表", str(cm.exception))
                self.assertNotIn("cn_7_58", db.tables)
                self.assertEqual(db.staging_tables(), [])
                self.assertEqual(db.versions, [])
                self.assertEqual(db.locks, set())

    def test_execute_rename_failure_cleans_staging(self):
        _root, plan, db = self._setup()
        db.fail["rename"] = True
        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(plan, self.CFG, connect=db.factory, staging_token="unit")
        self.assertIn("已清理暂存表", str(cm.exception))
        self.assertNotIn("cn_7_58", db.tables)
        self.assertEqual(db.staging_tables(), [])
        self.assertEqual(db.versions, [])
        self.assertEqual(db.locks, set())

    def test_execute_version_insert_failure_keeps_table_unregistered_and_documented(self):
        _root, plan, db = self._setup()
        db.fail["version_insert"] = True
        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(plan, self.CFG, connect=db.factory, staging_token="unit")
        message = str(cm.exception)
        self.assertIn("versions 注册失败", message)
        self.assertIn("docs/search-import.md", message)
        self.assertIn("DROP TABLE", message)
        # 目标表已切换且数据完整，但 versions 为空（API 不会当作可用版本）
        self.assertIn("cn_7_58", db.tables)
        self.assertEqual(len(db.tables["cn_7_58"]), 3)
        self.assertEqual(db.staging_tables(), [])
        self.assertEqual(db.versions, [])
        self.assertEqual(db.locks, set())
        self.assertTrue(db.connections[0].closed)
        # 直接重跑会被“目标表已存在”拒绝，符合失败恢复设计
        _root2, plan2, _db2 = self._setup()
        # 复用同一 fake DB 的工厂，确认拒绝
        with self.assertRaises(iv.ImportExecutionError) as cm2:
            iv.execute_import(plan2, self.CFG, connect=db.factory, staging_token="retry")
        self.assertIn("已存在", str(cm2.exception))
        self.assertEqual(db.versions, [])
        self.assertEqual(db.locks, set())

    def test_execute_data_changed_after_preflight_is_detected(self):
        root, plan, db = self._setup()
        # 预检后追加一行（模拟数据在预检与执行之间被改动）
        with open(os.path.join(root, "quest", "001", "Test.csv"), "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow([3, "TEXT_T_SEQ_03", "丁"])
        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(plan, self.CFG, connect=db.factory, staging_token="unit")
        self.assertIn("预检后输入数据发生变化", str(cm.exception))
        self.assertNotIn("cn_7_58", db.tables)
        self.assertEqual(db.staging_tables(), [])
        self.assertEqual(db.versions, [])
        self.assertEqual(db.locks, set())

    def test_execute_create_staging_failure_has_nothing_to_clean(self):
        _root, plan, db = self._setup()
        db.fail["create_staging"] = True
        with self.assertRaises(iv.ImportExecutionError) as cm:
            iv.execute_import(plan, self.CFG, connect=db.factory, staging_token="unit")
        self.assertIn("导入失败", str(cm.exception))
        self.assertEqual(db.tables, {})
        self.assertEqual(db.versions, [])
        self.assertEqual(db.locks, set())


# ---------------------------------------------------------------------------
# 5. CLI 接线（不联网、不读生产配置）
# ---------------------------------------------------------------------------
class CliTests(DatasetMixin, unittest.TestCase):
    def _root(self):
        return self.make_root(
            {
                "quest/001/Test.csv": [
                    (0, "TEXT_T_SEQ_00", "甲"),
                    (1, "TEXT_T_SEQ_01", "乙"),
                ]
            }
        )

    def _run(self, argv, *, connect=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()) as redirected:
            code = iv.main(argv, connect=connect, out=out, err=err)
        self.assertEqual(redirected.getvalue(), "")
        return code, out.getvalue(), err.getvalue()

    def test_cli_preflight_does_not_read_config_or_connect(self):
        root = self._root()

        def must_not_connect(_cfg):
            raise AssertionError("preflight must not connect")

        code, out, err = self._run(
            [
                "--language", "cn",
                "--version", "7.58",
                "--dir", root,
                "--config", "/definitely/not/a/real/prod-config.ini",
            ],
            connect=must_not_connect,
        )
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn("目标表名: cn_7_58", out)
        self.assertIn("有效数据行: 2", out)
        self.assertIn("预检通过", out)
        self.assertIn("未连接数据库", out)

    def test_cli_execute_requires_explicit_config(self):
        root = self._root()

        def must_not_connect(_cfg):
            raise AssertionError("missing --config must not connect")

        code, out, err = self._run(
            ["--language", "cn", "--version", "7.58", "--dir", root, "--execute"],
            connect=must_not_connect,
        )
        self.assertEqual(code, 2)
        self.assertIn("必须显式提供 --config", err)
        self.assertIn("目标表名: cn_7_58", out)  # 预检先通过，随后因缺配置退出

    def test_cli_preflight_bad_version_fails_before_db(self):
        root = self._root()

        def must_not_connect(_cfg):
            raise AssertionError("bad preflight must not connect")

        code, out, err = self._run(
            ["--language", "cn", "--version", "7.58h", "--dir", root, "--execute",
             "--config", "/nope.ini"],
            connect=must_not_connect,
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("预检失败", err)

    def test_cli_execute_with_explicit_config_and_fake_db(self):
        root = self._root()
        fd, cfg_path = tempfile.mkstemp(prefix="ffxiv-cfg-", suffix=".ini")
        os.close(fd)
        self.addCleanup(os.remove, cfg_path)
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write(
                "[database]\nhost = 127.0.0.1\nport = 33060\nuser = tester\n"
                "password = fake\ndatabase = testdb\n"
            )
        db = FakeDB()
        code, out, err = self._run(
            [
                "--language", "cn", "--version", "7.58", "--dir", root,
                "--execute", "--config", cfg_path, "--batch-size", "1",
            ],
            connect=db.factory,
        )
        self.assertEqual(code, 0, msg=f"out={out!r} err={err!r}")
        self.assertEqual(err, "")
        self.assertIn("导入完成", out)
        self.assertIn("cn_7_58", db.tables)
        self.assertEqual(len(db.tables["cn_7_58"]), 2)
        self.assertEqual(db.versions[0][:2], ("cn", "7.58"))
        self.assertEqual(db.locks, set())

    def test_cli_execute_reports_import_failure(self):
        root = self._root()
        fd, cfg_path = tempfile.mkstemp(prefix="ffxiv-cfg-", suffix=".ini")
        os.close(fd)
        self.addCleanup(os.remove, cfg_path)
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write(
                "[database]\nhost = 127.0.0.1\nport = 33060\nuser = tester\n"
                "password = fake\ndatabase = testdb\n"
            )
        db = FakeDB()
        db.fail["version_insert"] = True
        code, out, err = self._run(
            [
                "--language", "cn", "--version", "7.58", "--dir", root,
                "--execute", "--config", cfg_path,
            ],
            connect=db.factory,
        )
        self.assertEqual(code, 1)
        self.assertIn("导入失败", err)
        self.assertIn("versions 注册失败", err)
        self.assertNotIn("导入完成", out)


# ---------------------------------------------------------------------------
# 6. 本地真实数据预检（不连数据库、不联网）
# ---------------------------------------------------------------------------
REAL_MIXED_CHS = Path(__file__).resolve().parents[2] / "ffxiv-datamining-mixed" / "chs"


@unittest.skipUnless(REAL_MIXED_CHS.is_dir(), "本地 ffxiv-datamining-mixed/chs 不存在，跳过真实数据预检")
class RealDataPreflightTests(unittest.TestCase):
    def test_preflight_real_chs_v758(self):
        plan = iv.run_preflight("cn", "7.58", str(REAL_MIXED_CHS))
        self.assertEqual(plan.table_name, "cn_7_58")
        self.assertEqual(plan.file_count, 6713)
        self.assertEqual(plan.row_count, 375813)
        self.assertEqual(plan.empty_rows_skipped, 186427)
        expected_rows = {
            "content": 353,
            "custom": 30592,
            "cut_scene": 26890,
            "dungeon": 120,
            "guild_order": 38,
            "leve": 89,
            "opening": 39,
            "quest": 316762,
            "raid": 391,
            "shop": 24,
            "system": 8,
            "transport": 252,
            "warp": 255,
        }
        expected_files = {
            "content": 9,
            "custom": 991,
            "cut_scene": 98,
            "dungeon": 31,
            "guild_order": 2,
            "leve": 4,
            "opening": 3,
            "quest": 5532,
            "raid": 12,
            "shop": 5,
            "system": 1,
            "transport": 9,
            "warp": 16,
        }
        self.assertEqual(plan.per_folder_rows, expected_rows)
        self.assertEqual(plan.per_folder_files, expected_files)
        self.assertEqual(sum(expected_rows.values()), plan.row_count)
        self.assertEqual(sum(expected_files.values()), plan.file_count)
        # 目录名（cn 的数据源是 chs）不参与表名/路径
        self.assertTrue(plan.directory.endswith(os.sep + "chs"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
