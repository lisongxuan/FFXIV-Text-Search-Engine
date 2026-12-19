#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可复现的搜索版本导入工具（非交互；默认只做离线预检）。

目标（2.0 数据导入）：
  * 不修改旧脚本 scripts/load.py，不修改线上 API；复用其表名、字段与索引约定；
  * 只导入固定的 13 个文本目录，忽略 story/ 与根目录 CSV；
  * 默认离线预检（dry-run）：不读数据库配置、不连数据库、不写任何数据；
  * 只有显式传入 --execute --config <ini> 才连接 MySQL 并写入；
  * 通过暂存表 + RENAME TABLE + versions 登记的顺序，避免失败时留下半成品版本；
  * 导入期间用 MySQL GET_LOCK 做并发保护；目标表或 versions 记录已存在时拒绝导入；
  * 热修必须使用新的纯数字版本号（如 7.58.1），不能覆盖已有版本。

数据来源：ffxiv-datamining-mixed 的某个语言根目录（如 .../ffxiv-datamining-mixed/chs）。
CSV 约定与 scripts/load.py 一致：跳过前 3 行表头，取 row[0]=id、row[1]=name、
row[2]=data；data 为空的行跳过；path 为相对语言根目录的 POSIX 路径（如
quest/014/BanAll010_01465.csv）。

本模块的测试见 scripts/test_import_version.py（完全离线，不联网、不连接实际数据库）。
"""
from __future__ import annotations

import argparse
import configparser
import csv
import datetime as _datetime
import hashlib
import os
import re
import secrets
import sys
from dataclasses import dataclass
from typing import Callable, Iterator, Optional, TextIO

# 与线上库实际导入范围一致：13 个嵌套文本目录（经只读 /data_by_path 探测核对）。
# 注意：story/ 与根目录 CSV 不在导入范围；旧 load.py 依赖数据库中的 folders 表，
# 本工具不再依赖该表，固定使用下面的清单。
FOLDERS: tuple[str, ...] = (
    "content",
    "custom",
    "cut_scene",
    "dungeon",
    "guild_order",
    "leve",
    "opening",
    "quest",
    "raid",
    "shop",
    "system",
    "transport",
    "warp",
)
EXPECTED_FOLDERS = FOLDERS

CJK_LANGUAGES = frozenset({"cn", "jp"})
LANG_RE = re.compile(r"^[a-z]{2,3}$")
VERSION_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3})*$")
TABLE_RE = re.compile(r"^[a-z]{2,3}_\d{1,3}(?:_\d{1,3})*$")
TOKEN_RE = re.compile(r"^[a-z0-9]{1,12}$")

MAX_IDENTIFIER_LEN = 64
MAX_INT = 2_147_483_647
MAX_NAME_LEN = 255
MAX_PATH_LEN = 255
MAX_LOCK_NAME_LEN = 64
DEFAULT_BATCH_SIZE = 1000
MAX_BATCH_SIZE = 10000
DEFAULT_LOCK_TIMEOUT = 10
MAX_LOCK_TIMEOUT = 600
LOCK_PREFIX = "ffxiv_import:"

VERSIONS_DDL = """
CREATE TABLE IF NOT EXISTS versions (
    id INT AUTO_INCREMENT,
    language VARCHAR(255),
    version VARCHAR(255),
    run_date DATETIME,
    PRIMARY KEY (id)
)
"""

_TABLE_EXISTS_SQL = (
    "SELECT COUNT(*) FROM information_schema.tables "
    "WHERE table_schema = DATABASE() AND table_name = %s"
)
_VERSION_EXISTS_SQL = (
    "SELECT COUNT(*) FROM versions WHERE language = %s AND version = %s"
)
_INSERT_VERSIONS_SQL = (
    "INSERT INTO versions (language, version, run_date) VALUES (%s, %s, %s)"
)


class ImportValidationError(ValueError):
    """输入数据/参数/配置校验失败（发生在连接数据库之前）。"""


class ImportExecutionError(RuntimeError):
    """导入执行阶段失败（数据库、锁、写入、RENAME、versions 注册等）。"""


@dataclass(frozen=True)
class CsvFile:
    folder: str
    relpath: str
    abspath: str


@dataclass(frozen=True)
class PreflightPlan:
    language: str
    version: str
    table_name: str
    directory: str
    file_count: int
    row_count: int
    empty_rows_skipped: int
    per_folder_rows: dict[str, int]
    per_folder_files: dict[str, int]


@dataclass(frozen=True)
class ImportResult:
    table_name: str
    staging_table: str
    file_count: int
    row_count: int
    lock_name: str
    batch_size: int
    run_date: str


def _q(identifier: str) -> str:
    """给已校验的表名加反引号（标识符只来自本模块的严格正则校验）。"""
    if not TABLE_RE.fullmatch(identifier) and not re.fullmatch(
        r"^[a-z0-9_]{1,64}$", identifier
    ):
        raise ImportValidationError(f"非法标识符：{identifier!r}")
    return "`" + identifier.replace("`", "``") + "`"


def normalize_language(language: str) -> str:
    value = (language or "").strip().lower()
    if not LANG_RE.fullmatch(value):
        raise ImportValidationError(
            f"语言代码非法：{language!r}；要求 2–3 个小写字母（如 cn、en、jp、de、fr、kr）"
        )
    return value


def normalize_version(version: str) -> str:
    value = (version or "").strip()
    if not VERSION_RE.fullmatch(value):
        raise ImportValidationError(
            f"版本号非法：{version!r}；只接受纯数字点分格式（每段 1–3 位数字，如 7.58 或热修 7.58.1），"
            "不接受 7.58h / v7.58 等写法"
        )
    return value


def make_table_name(language: str, version: str) -> str:
    lang = normalize_language(language)
    ver = normalize_version(version)
    table = f"{lang}_{ver.replace('.', '_')}"
    if not TABLE_RE.fullmatch(table) or len(table) > MAX_IDENTIFIER_LEN:
        raise ImportValidationError(f"表名非法或过长：{table!r}（需符合 <lang>_<ver> 且 ≤64 字符）")
    return table


def validate_directory(directory: str) -> str:
    raw = (directory or "").strip()
    if not raw:
        raise ImportValidationError("必须提供数据目录 --dir（某个语言的解包根目录，如 .../ffxiv-datamining-mixed/chs）")
    abs_dir = os.path.abspath(os.path.expanduser(raw))
    if not os.path.isdir(abs_dir):
        raise ImportValidationError(f"数据目录不存在或不是目录：{abs_dir}")
    missing = [name for name in FOLDERS if not os.path.isdir(os.path.join(abs_dir, name))]
    if missing:
        raise ImportValidationError(
            "数据目录缺少以下导入目录：" + ", ".join(missing)
            + f"；请确认 {abs_dir} 是某个语言的解包根目录（应包含 13 个文本子目录），"
              "而不是仓库根目录或语言父目录"
        )
    return abs_dir


def discover_csv_files(abs_dir: str) -> list[CsvFile]:
    """按固定目录顺序收集 13 个目录下的 .csv，返回 POSIX 相对路径。"""
    files: list[CsvFile] = []
    for folder in FOLDERS:
        base = os.path.join(abs_dir, folder)
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for filename in sorted(filenames):
                if not filename.endswith(".csv"):
                    continue
                abspath = os.path.join(dirpath, filename)
                relpath = os.path.relpath(abspath, abs_dir).replace(os.sep, "/")
                # 防御 Windows 风格分隔符；线上 path 统一为 POSIX 形式。
                relpath = relpath.replace("\\", "/")
                if not relpath.startswith(folder + "/"):
                    raise ImportValidationError(
                        f"内部路径异常（不在预期目录 {folder}/ 下）：{relpath}"
                    )
                if len(relpath) > MAX_PATH_LEN:
                    raise ImportValidationError(
                        f"path 过长（{len(relpath)} > {MAX_PATH_LEN}）：{relpath}"
                    )
                files.append(CsvFile(folder=folder, relpath=relpath, abspath=abspath))
    return files


def iter_raw_rows(csv_file: CsvFile) -> Iterator[tuple[int, int, str, str]]:
    """逐行解析单个 CSV，产出 (line_no, id, name, data)。

    与 load.py 一致：跳过 3 行表头；data 为空的行由调用方决定跳过。
    与 load.py 不同：格式错误直接抛 ImportValidationError，而不是静默跳过。
    """
    try:
        fh = open(csv_file.abspath, "r", encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise ImportValidationError(f"无法读取 CSV {csv_file.relpath}: {exc}") from exc
    try:
        with fh:
            reader = csv.reader(fh)
            try:
                for _ in range(3):
                    next(reader)
            except StopIteration:
                raise ImportValidationError(
                    f"{csv_file.relpath}: CSV 不足 3 行表头，不符合解包格式"
                ) from None
            except csv.Error as exc:
                raise ImportValidationError(
                    f"{csv_file.relpath}: CSV 表头解析错误: {exc}"
                ) from exc
            for line_no, row in enumerate(reader, start=4):
                if not row:
                    # 忽略纯空行（不产生记录）；短行仍然报错。
                    continue
                if len(row) < 3:
                    raise ImportValidationError(
                        f"{csv_file.relpath}:{line_no}: 列数不足 3（需要 id,name,data，实际 {len(row)} 列）"
                    )
                raw_id = row[0]
                try:
                    rid = int(raw_id)
                except (TypeError, ValueError):
                    raise ImportValidationError(
                        f"{csv_file.relpath}:{line_no}: id 不是整数: {raw_id!r}"
                    ) from None
                if rid < 0 or rid > MAX_INT:
                    raise ImportValidationError(
                        f"{csv_file.relpath}:{line_no}: id 超出 INT 范围: {rid}"
                    )
                name = row[1]
                data = row[2]
                if len(name) > MAX_NAME_LEN:
                    raise ImportValidationError(
                        f"{csv_file.relpath}:{line_no}: name 过长（{len(name)} > {MAX_NAME_LEN}）"
                    )
                yield line_no, rid, name, data
    except UnicodeDecodeError as exc:
        raise ImportValidationError(
            f"{csv_file.relpath}: 不是有效的 UTF-8 文本: {exc}"
        ) from exc
    except csv.Error as exc:
        raise ImportValidationError(f"{csv_file.relpath}: CSV 解析错误: {exc}") from exc


def _new_stats() -> dict[str, object]:
    return {
        "rows": 0,
        "empty": 0,
        "per_folder": {name: 0 for name in FOLDERS},
    }


def iter_import_rows(
    files: list[CsvFile], stats: dict[str, object]
) -> Iterator[tuple[str, int, str, str]]:
    """产出将写入数据库的行：(path, id, name, data)。

    同时更新 stats；同一 CSV 内重复 id（主键 (id,path) 冲突）直接报错。
    """
    per_folder = stats["per_folder"]
    assert isinstance(per_folder, dict)
    for csv_file in files:
        seen_ids: set[int] = set()
        for line_no, rid, name, data in iter_raw_rows(csv_file):
            if not data:
                stats["empty"] = int(stats["empty"]) + 1
                continue
            if rid in seen_ids:
                raise ImportValidationError(
                    f"{csv_file.relpath}:{line_no}: 重复的 id={rid}（同一 CSV 内主键 (id,path) 冲突）"
                )
            seen_ids.add(rid)
            stats["rows"] = int(stats["rows"]) + 1
            per_folder[csv_file.folder] = int(per_folder[csv_file.folder]) + 1
            yield csv_file.relpath, rid, name, data


def run_preflight(language: str, version: str, directory: str) -> PreflightPlan:
    """离线预检：只读本地 CSV，不读配置、不连接数据库、不写入任何数据。"""
    lang = normalize_language(language)
    ver = normalize_version(version)
    table_name = make_table_name(lang, ver)
    abs_dir = validate_directory(directory)
    files = discover_csv_files(abs_dir)
    if not files:
        raise ImportValidationError(f"在 {abs_dir} 的 13 个目录中未找到任何 .csv 文件")
    per_folder_files = {name: 0 for name in FOLDERS}
    for csv_file in files:
        per_folder_files[csv_file.folder] += 1
    stats = _new_stats()
    for _ in iter_import_rows(files, stats):
        pass  # 流式扫描，不在内存里保存全量行
    row_count = int(stats["rows"])
    if row_count <= 0:
        raise ImportValidationError("没有任何有效数据行（所有 CSV 的 data 均为空）")
    per_folder_rows = stats["per_folder"]
    assert isinstance(per_folder_rows, dict)
    return PreflightPlan(
        language=lang,
        version=ver,
        table_name=table_name,
        directory=abs_dir,
        file_count=len(files),
        row_count=row_count,
        empty_rows_skipped=int(stats["empty"]),
        per_folder_rows={name: int(per_folder_rows[name]) for name in FOLDERS},
        per_folder_files=per_folder_files,
    )


def load_db_config(path: str) -> dict[str, object]:
    """读取显式指定的数据库 INI 配置（[database] 段），绝不读取任何默认/生产配置。"""
    raw = (path or "").strip()
    if not raw:
        raise ImportValidationError("必须显式提供数据库配置路径 --config")
    cfg_path = os.path.abspath(os.path.expanduser(raw))
    parser = configparser.ConfigParser(interpolation=None)
    try:
        read_ok = parser.read(cfg_path, encoding="utf-8")
    except (configparser.Error, OSError) as exc:
        raise ImportValidationError(f"读取数据库配置失败：{cfg_path}: {exc}") from exc
    if not read_ok:
        raise ImportValidationError(
            f"数据库配置文件不存在或不可读：{cfg_path}（本脚本不会读取 scripts/config.txt、"
            "apis/config.txt 或任何默认配置，必须显式传入 --config）"
        )
    if not parser.has_section("database"):
        raise ImportValidationError(f"数据库配置缺少 [database] 段：{cfg_path}")
    required = ("host", "port", "user", "password", "database")
    missing = [key for key in required if not parser.has_option("database", key)]
    if missing:
        raise ImportValidationError(
            f"数据库配置 [database] 缺少字段：{', '.join(missing)}（{cfg_path}）"
        )
    host = parser.get("database", "host").strip()
    user = parser.get("database", "user").strip()
    password = parser.get("database", "password")
    database = parser.get("database", "database").strip()
    port_raw = parser.get("database", "port").strip()
    if not host or not user or not database:
        raise ImportValidationError("数据库配置的 host/user/database 不能为空")
    try:
        port = int(port_raw)
    except ValueError:
        raise ImportValidationError(f"数据库配置 port 不是整数：{port_raw!r}") from None
    if not (1 <= port <= 65535):
        raise ImportValidationError(f"数据库配置 port 超出范围 1..65535：{port}")
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "database": database,
    }


def _lock_name(table_name: str) -> str:
    name = LOCK_PREFIX + table_name
    if len(name) > MAX_LOCK_NAME_LEN:
        digest = hashlib.sha1(table_name.encode("utf-8")).hexdigest()[:32]
        name = LOCK_PREFIX + "sha1_" + digest
    return name


def _staging_table_name(table_name: str, token: str) -> str:
    if not TOKEN_RE.fullmatch(token):
        raise ImportValidationError(f"staging token 非法：{token!r}")
    staging = f"{table_name}__stg_{token}"
    if len(staging) > MAX_IDENTIFIER_LEN or not re.fullmatch(r"[a-z0-9_]+", staging):
        raise ImportValidationError(f"暂存表名非法或过长：{staging!r}")
    return staging


def _staging_ddl(table_name: str) -> str:
    # 与 scripts/load.py 新建表时的字段、主键和 idx_name/idx_path 保持一致；
    # FULLTEXT(data) 与 idx_crc 在数据装载完成后再创建（同样与 load.py 最终 schema 对齐）。
    t = _q(table_name)
    return (
        f"CREATE TABLE {t} (\n"
        "        id INT,\n"
        "        name VARCHAR(255),\n"
        "        data LONGTEXT,\n"
        "        path VARCHAR(255),\n"
        "        PRIMARY KEY (id, path),\n"
        "        KEY idx_name (name),\n"
        "        KEY idx_path (path)\n"
        "    )"
    )


def _fts_suffix(language: str) -> str:
    return " WITH PARSER ngram" if language in CJK_LANGUAGES else ""


def _fetch_scalar(cursor, sql: str, params: tuple = ()) -> int:
    cursor.execute(sql, params)
    row = cursor.fetchone()
    if not row:
        return 0
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return 0


def _default_connect(db_config: dict[str, object]):
    try:
        import pymysql  # 延迟导入：离线预检不需要数据库驱动
    except ImportError as exc:  # pragma: no cover - 由真实环境决定
        raise ImportExecutionError(
            "未安装 pymysql（离线预检不需要；--execute 请在合适的虚拟环境安装 pymysql）"
        ) from exc
    return pymysql.connect(
        host=str(db_config["host"]),
        port=int(db_config["port"]),
        user=str(db_config["user"]),
        password=str(db_config["password"]),
        database=str(db_config["database"]),
        charset="utf8mb4",
        autocommit=False,
        connect_timeout=10,
        read_timeout=120,
        write_timeout=120,
    )


def _assert_target_absent(cursor, table_name: str, language: str, version: str) -> None:
    if _fetch_scalar(cursor, _TABLE_EXISTS_SQL, (table_name,)) > 0:
        raise ImportExecutionError(
            f"目标表 {table_name} 已存在，拒绝覆盖。热修或修订请使用新的纯数字版本号"
            "（例如 7.58.1）重新预检/导入；若确认是上次失败遗留，请按 docs/search-import.md "
            "核对后清理，不要直接重复导入。"
        )
    if _fetch_scalar(cursor, _VERSION_EXISTS_SQL, (language, version)) > 0:
        raise ImportExecutionError(
            f"versions 已登记 ({language}, {version})，拒绝重复导入。"
            "需要更新文本请使用新的纯数字版本号（如 7.58.1）。"
        )


def execute_import(
    plan: PreflightPlan,
    db_config: dict[str, object],
    *,
    connect: Optional[Callable[[dict[str, object]], object]] = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    lock_timeout: int = DEFAULT_LOCK_TIMEOUT,
    staging_token: Optional[str] = None,
    now: Optional[_datetime.datetime] = None,
) -> ImportResult:
    """显式执行导入：连接 MySQL，写入 staging → 建索引 → RENAME → 登记 versions。

    connect 可注入（测试用 Fake）；默认使用 pymysql。所有失败路径都会尝试释放锁并关闭连接。
    """
    if not isinstance(batch_size, int) or not (1 <= batch_size <= MAX_BATCH_SIZE):
        raise ImportValidationError(f"batch_size 必须在 1..{MAX_BATCH_SIZE} 之间：{batch_size!r}")
    if not isinstance(lock_timeout, int) or not (0 <= lock_timeout <= MAX_LOCK_TIMEOUT):
        raise ImportValidationError(f"lock_timeout 必须在 0..{MAX_LOCK_TIMEOUT} 之间：{lock_timeout!r}")
    token = staging_token if staging_token is not None else secrets.token_hex(4)
    staging = _staging_table_name(plan.table_name, token)
    lock_name = _lock_name(plan.table_name)
    connect_fn = connect or _default_connect

    try:
        conn = connect_fn(db_config)
    except ImportExecutionError:
        raise
    except Exception as exc:
        raise ImportExecutionError(f"数据库连接失败：{exc}") from exc

    cursor = None
    lock_acquired = False
    staging_created = False
    renamed = False
    version_inserted = False
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT GET_LOCK(%s, %s)", (lock_name, lock_timeout))
        lock_row = cursor.fetchone()
        if not lock_row or int(lock_row[0] or 0) != 1:
            raise ImportExecutionError(
                f"无法获取导入锁 {lock_name!r}（另一个导入可能正在运行，等待 {lock_timeout}s 超时）；"
                "未做任何写入，请稍后重试"
            )
        lock_acquired = True

        # 复用与 load.py 相同的 versions 表结构；已存在则无操作。
        cursor.execute(VERSIONS_DDL)
        conn.commit()

        _assert_target_absent(cursor, plan.table_name, plan.language, plan.version)

        cursor.execute(_staging_ddl(staging))
        conn.commit()
        staging_created = True

        # 二次扫描并流式写入暂存表；同时检测预检后输入是否发生变化。
        files = discover_csv_files(plan.directory)
        stats = _new_stats()
        inserted = 0
        batch: list[tuple[int, str, str, str]] = []
        insert_sql = (
            f"INSERT INTO {_q(staging)} (id, name, data, path) VALUES (%s, %s, %s, %s)"
        )
        for relpath, rid, name, data in iter_import_rows(files, stats):
            batch.append((rid, name, data, relpath))
            inserted += 1
            if len(batch) >= batch_size:
                cursor.executemany(insert_sql, batch)
                conn.commit()
                batch = []
        if batch:
            cursor.executemany(insert_sql, batch)
            conn.commit()
            batch = []

        if (
            len(files) != plan.file_count
            or inserted != plan.row_count
            or int(stats["empty"]) != plan.empty_rows_skipped
        ):
            raise ImportExecutionError(
                "预检后输入数据发生变化："
                f"文件 {len(files)}（预检 {plan.file_count}）、"
                f"有效行 {inserted}（预检 {plan.row_count}）、"
                f"空行 {stats['empty']}（预检 {plan.empty_rows_skipped}）；已中止，未切换目标表"
            )

        staged_count = _fetch_scalar(cursor, f"SELECT COUNT(*) FROM {_q(staging)}")
        if staged_count != inserted:
            raise ImportExecutionError(
                f"暂存表行数校验失败：写入 {inserted} 行，COUNT(*)={staged_count}"
            )

        # 与 load.py 最终 schema 对齐：FULLTEXT(data)（cn/jp 用 ngram）+ idx_crc。
        cursor.execute(
            f"ALTER TABLE {_q(staging)} ADD FULLTEXT(data){_fts_suffix(plan.language)}"
        )
        conn.commit()
        cursor.execute(
            f"ALTER TABLE {_q(staging)} ADD INDEX idx_crc ((CRC32(data)))"
        )
        conn.commit()

        # 切换前在锁内再确认一次，避免手工/外部并发创建同名表或版本记录。
        _assert_target_absent(cursor, plan.table_name, plan.language, plan.version)

        cursor.execute(f"RENAME TABLE {_q(staging)} TO {_q(plan.table_name)}")
        # MySQL 的 RENAME TABLE 是原子 DDL 且会隐式提交；execute 返回即视为已切换。
        renamed = True
        staging_created = False
        conn.commit()

        run_date = now if now is not None else _datetime.datetime.now()
        cursor.execute(
            _INSERT_VERSIONS_SQL, (plan.language, plan.version, run_date)
        )
        if getattr(cursor, "rowcount", 1) != 1:
            raise ImportExecutionError(
                f"versions 注册失败：插入 rowcount={getattr(cursor, 'rowcount', None)!r}"
            )
        conn.commit()
        version_inserted = True
        return ImportResult(
            table_name=plan.table_name,
            staging_table=staging,
            file_count=plan.file_count,
            row_count=plan.row_count,
            lock_name=lock_name,
            batch_size=batch_size,
            run_date=run_date.strftime("%Y-%m-%d %H:%M:%S"),
        )
    except Exception as exc:  # noqa: BLE001 - 统一包装为可读的导入失败信息
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        cleanup_note = ""
        if staging_created and not renamed:
            try:
                cleanup_cursor = conn.cursor()
                try:
                    cleanup_cursor.execute(f"DROP TABLE IF EXISTS {_q(staging)}")
                    conn.commit()
                finally:
                    try:
                        cleanup_cursor.close()
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as drop_exc:  # noqa: BLE001
                cleanup_note = (
                    f"；清理暂存表失败，请人工执行 DROP TABLE IF EXISTS {_q(staging)}"
                    f"（{drop_exc}）"
                )
            else:
                cleanup_note = "；已清理暂存表"
        if renamed and not version_inserted:
            raise ImportExecutionError(
                f"导入未完成：目标表 {plan.table_name} 已切换成功，但 versions 注册失败（{exc}）。"
                "该表尚未出现在 versions 中，API 不会把它当作可用版本；请按 docs/search-import.md "
                f"的“失败恢复”处理：核验数据后手工补写 versions 记录，或 DROP TABLE {_q(plan.table_name)} 后重跑。"
                + cleanup_note
            ) from exc
        if staging_created:
            raise ImportExecutionError(
                f"导入失败，目标表 {plan.table_name} 与 versions 均未改动{cleanup_note}；原因：{exc}"
            ) from exc
        raise ImportExecutionError(
            f"导入失败，目标表 {plan.table_name} 与 versions 均未改动；原因：{exc}"
        ) from exc
    finally:
        if lock_acquired and cursor is not None:
            try:
                cursor.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
            except Exception:  # noqa: BLE001
                pass
        if cursor is not None:
            try:
                cursor.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def format_plan(plan: PreflightPlan) -> str:
    lines = [
        f"目标语言: {plan.language}",
        f"目标版本: {plan.version}",
        f"目标表名: {plan.table_name}",
        f"数据目录: {plan.directory}",
        f"导入目录(13): {', '.join(FOLDERS)}",
        f"CSV 文件数: {plan.file_count}",
        f"有效数据行: {plan.row_count}（空 data 跳过 {plan.empty_rows_skipped} 行）",
        "各目录文件数: " + ", ".join(
            f"{name}={plan.per_folder_files[name]}" for name in FOLDERS
        ),
        "各目录有效行数: " + ", ".join(
            f"{name}={plan.per_folder_rows[name]}" for name in FOLDERS
        ),
    ]
    return "\n".join(lines)


def format_result(result: ImportResult) -> str:
    return "\n".join(
        [
            f"导入完成: 表 {result.table_name}（{result.file_count} 个文件，{result.row_count} 行）",
            f"versions 已登记: ({result.run_date} 时间戳)；暂存表 {result.staging_table} 已切换为目标表",
            f"锁名: {result.lock_name}（已释放）",
            "提示：API worker 有进程内缓存（/versions 最长 3600s，_KNOWN_DATASETS 300s）；"
            "导入后请重启 worker 或等待过期再验证。",
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="import_version.py",
        description=(
            "可复现的搜索版本导入（默认仅离线预检；--execute 才连接 MySQL 写入）。"
            "旧 scripts/load.py 保持不变。"
        ),
        epilog=(
            "示例（离线预检，不连数据库）:\n"
            "  python scripts/import_version.py --language cn --version 7.58 \\\n"
            "      --dir ../ffxiv-datamining-mixed/chs\n\n"
            "示例（显式写入；配置必须显式提供，脚本不会读取仓库里的 config.txt）:\n"
            "  python scripts/import_version.py --language cn --version 7.58 \\\n"
            "      --dir ../ffxiv-datamining-mixed/chs \\\n"
            "      --execute --config /path/to/search-db.ini\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--language", required=True, help="语言代码（小写 2–3 字母，如 cn/en/jp）")
    parser.add_argument(
        "--version",
        required=True,
        help="纯数字点分版本号（如 7.58；热修使用新版本号如 7.58.1；不接受 7.58h）",
    )
    parser.add_argument(
        "--dir",
        "--directory",
        dest="directory",
        required=True,
        help="某个语言的解包根目录（含 13 个文本子目录，如 .../ffxiv-datamining-mixed/chs）",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="显式执行写入 MySQL；不传时只做离线预检",
    )
    parser.add_argument(
        "--config",
        help="数据库配置 INI 路径（仅 --execute 使用；必须显式提供，不读取任何默认/生产配置）",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"每批写入行数（1..{MAX_BATCH_SIZE}，默认 {DEFAULT_BATCH_SIZE}）",
    )
    parser.add_argument(
        "--lock-timeout",
        type=int,
        default=DEFAULT_LOCK_TIMEOUT,
        help=f"GET_LOCK 等待秒数（0..{MAX_LOCK_TIMEOUT}，默认 {DEFAULT_LOCK_TIMEOUT}）",
    )
    return parser


def main(
    argv: Optional[list[str]] = None,
    *,
    connect: Optional[Callable[[dict[str, object]], object]] = None,
    out: Optional[TextIO] = None,
    err: Optional[TextIO] = None,
) -> int:
    out_stream = out if out is not None else sys.stdout
    err_stream = err if err is not None else sys.stderr
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        plan = run_preflight(args.language, args.version, args.directory)
    except (ImportValidationError, OSError) as exc:
        print(f"预检失败：{exc}", file=err_stream)
        return 1
    print(format_plan(plan), file=out_stream)
    if not args.execute:
        print(
            "预检通过（离线模式：未读取数据库配置、未连接数据库、未写入任何数据）。"
            "如需写入 MySQL，请显式加 --execute --config <ini>。",
            file=out_stream,
        )
        return 0

    if not args.config:
        print(
            "错误：--execute 必须显式提供 --config <数据库配置.ini>；"
            "本脚本不会读取 scripts/config.txt、apis/config.txt 或任何默认/生产配置。",
            file=err_stream,
        )
        return 2
    try:
        db_config = load_db_config(args.config)
        result = execute_import(
            plan,
            db_config,
            connect=connect,
            batch_size=args.batch_size,
            lock_timeout=args.lock_timeout,
        )
    except (ImportValidationError, ImportExecutionError, OSError) as exc:
        print(f"导入失败：{exc}", file=err_stream)
        return 1
    print(format_result(result), file=out_stream)
    return 0


if __name__ == "__main__":
    sys.exit(main())
