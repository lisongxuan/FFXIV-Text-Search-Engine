"""FFXIV 搜索 API 单元测试（不依赖 MySQL / 不访问网络）。

运行（在 FFXIV-Text-Search-Engine/apis 目录）：
    pytest test_api_units.py -q
或：
    python -m pytest test_api_units.py -q

覆盖 2026-11-30 改动：
- 入口护栏：404/静态路径不查 DB；空参数 400；languages/versions 等长；未知组合 404；
- 跨表分页 SQL 构建（UNION ALL + GROUP BY (path,id) + 全局排序/分页 + UNION 去重计数）；
- 兜底内存合并：按 (path,id) 去重、按 score 排序、正确切页。
"""

import importlib
import os
import sys
import pathlib

import pytest

APIS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(APIS_DIR))


@pytest.fixture(scope="session")
def app_module(tmp_path_factory):
    """导入 app.py。

    2026-12-01：通过 FFXIV_CONFIG 指向临时配置，测试不再依赖未跟踪的 apis/config.txt，
    干净 clone / CI 也能直接跑。数据库只配置不连接（host 127.0.0.1:1）。
    """
    cfg = tmp_path_factory.mktemp("ffxiv-cfg") / "config.txt"
    cfg.write_text(
        "[database]\nhost=127.0.0.1\nport=1\nuser=u\npassword=p\ndatabase=d\n\n"
        "[api]\nnear_range=10\ncors=*\n",
        encoding="utf-8",
    )
    os.environ["FFXIV_CONFIG"] = str(cfg)
    old_cwd = os.getcwd()
    os.chdir(APIS_DIR)
    try:
        module = importlib.import_module("app")
        return module
    finally:
        os.chdir(old_cwd)


@pytest.fixture()
def guard_env(app_module, monkeypatch):
    """让护栏不依赖真实数据库：mock 已知 (language, version) 集合。"""
    monkeypatch.setattr(app_module, "_ensure_known_pairs", lambda: True)
    monkeypatch.setattr(app_module, "_KNOWN_DATASETS", {
        "pairs": {
            ("cn", "7.56"), ("jp", "7.56"), ("en", "7.56"),
            ("cn", "7.5"), ("jp", "7.5"),
        },
        "loaded_at": 1e18,
    })
    return app_module


def _run_guard(module, path, method="GET"):
    with module.app.test_request_context(path, method=method):
        return module._guard_get_params()


def _status(result):
    if result is None:
        return None
    return result[1]


# ---------------------------------------------------------------------------
# 入口护栏
# ---------------------------------------------------------------------------
def test_404_path_does_not_touch_db(app_module, monkeypatch):
    def boom():
        raise AssertionError("_ensure_known_pairs should not be called for 404 paths")

    monkeypatch.setattr(app_module, "_ensure_known_pairs", boom)
    assert _run_guard(app_module, "/definitely-not-a-route") is None


def test_static_path_does_not_touch_db(app_module, monkeypatch):
    def boom():
        raise AssertionError("_ensure_known_pairs should not be called for static files")

    monkeypatch.setattr(app_module, "_ensure_known_pairs", boom)
    assert _run_guard(app_module, "/static/js/app.js") is None


def test_non_business_route_skips_guard(app_module, monkeypatch):
    def boom():
        raise AssertionError("_ensure_known_pairs should not be called without business params")

    monkeypatch.setattr(app_module, "_ensure_known_pairs", boom)
    assert _run_guard(app_module, "/versions") is None


def test_short_data_returns_empty_200(guard_env):
    result = _run_guard(guard_env, "/data_by_data?data=%E4%BC%8A&language=cn&version=7.56")
    assert _status(result) == 200
    payload = result[0].get_json()
    assert payload["data"] == []
    assert payload["pagination"]["total"] == 0


def test_empty_single_language_returns_400(guard_env):
    result = _run_guard(guard_env, "/data_by_data?data=abcd&language=&version=7.56")
    assert _status(result) == 400


def test_empty_versions_list_returns_400(guard_env):
    result = _run_guard(
        guard_env,
        "/include_multi_data_by_data?data=abcd&language=cn&version=7.56&languages=cn,jp&versions=",
    )
    assert _status(result) == 400


def test_empty_languages_list_returns_400(guard_env):
    result = _run_guard(
        guard_env,
        "/include_multi_data_by_data?data=abcd&language=cn&version=7.56&languages=&versions=7.56",
    )
    assert _status(result) == 400


def test_list_length_mismatch_returns_400(guard_env):
    result = _run_guard(
        guard_env,
        "/include_multi_data_by_data?data=abcd&language=cn&version=7.56&languages=cn,jp&versions=7.56",
    )
    assert _status(result) == 400


def test_invalid_version_token_returns_400(guard_env):
    result = _run_guard(guard_env, "/data_by_data?data=abcd&language=cn&version=abc")
    assert _status(result) == 400


def test_unknown_pair_returns_404(guard_env):
    result = _run_guard(guard_env, "/data_by_data?data=abcd&language=cn&version=9.99")
    assert _status(result) == 404


def test_valid_multi_language_request_passes(guard_env):
    result = _run_guard(
        guard_env,
        "/include_multi_data_by_data?data=abcd&language=cn&version=7.56"
        "&languages=cn,jp&versions=7.56,7.56",
    )
    assert result is None

# --- 2026-12-01 安全/一致性回归 -------------------------------------------
def test_head_is_guarded_like_get(guard_env):
    """HEAD 也必须走参数校验（Flask 自动把 HEAD 交给 GET handler）。"""
    result = _run_guard(
        guard_env,
        "/data_by_data?data=abcd&language=zz&version=9.9",
        method="HEAD",
    )
    assert _status(result) == 404


def test_head_valid_request_passes(guard_env):
    result = _run_guard(
        guard_env,
        "/data_by_data?data=abcd&language=cn&version=7.56",
        method="HEAD",
    )
    assert result is None


def test_head_invalid_pair_via_client(guard_env):
    """经 Flask test_client 验证：HEAD 也返回 JSON 404，不会落到 500。"""
    client = guard_env.app.test_client()
    resp = client.head("/data_by_data?data=abcd&language=zz&version=9.9")
    assert resp.status_code == 404
    # HEAD 按 HTTP 规范不返回 body；状态码与 GET 一致即可


def test_get_invalid_pair_via_client(guard_env):
    client = guard_env.app.test_client()
    resp = client.get("/data_by_data?data=abcd&language=zz&version=9.9")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 运维端点：/robots.txt 与 /healthz
# ---------------------------------------------------------------------------
class _HealthDB:
    class session:
        @staticmethod
        def execute(*args, **kwargs):
            return None

        @staticmethod
        def rollback():
            pass


class _HealthDBError(_HealthDB):
    class session:
        @staticmethod
        def execute(*args, **kwargs):
            raise RuntimeError("db down")

        @staticmethod
        def rollback():
            pass


def test_robots_txt(app_module):
    client = app_module.app.test_client()
    resp = client.get("/robots.txt")
    assert resp.status_code == 200
    assert resp.mimetype == "text/plain"
    assert b"Disallow: /" in resp.data


def test_healthz_ok(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "db", _HealthDB())
    monkeypatch.setattr(app_module, "_recent_http_stats", lambda: {"5xx_5m": 0, "5xx_15m": 0, "requests_15m": 10})
    resp = app_module.app.test_client().get("/healthz")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["status"] == "ok"
    assert payload["db"] == "ok"
    assert payload["recent_5xx"] == 0


def test_healthz_db_error(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "db", _HealthDBError())
    monkeypatch.setattr(app_module, "_recent_http_stats", lambda: {"5xx_5m": 0, "5xx_15m": 0, "requests_15m": 10})
    resp = app_module.app.test_client().get("/healthz")
    assert resp.status_code == 503
    payload = resp.get_json()
    assert payload["db"] == "error"
    assert payload["status"] == "degraded"


def test_healthz_reports_5xx_without_failing(app_module, monkeypatch):
    # 单个 5xx 不应让 /healthz 变成失败状态；是否告警由 watchdog 的阈值决定。
    monkeypatch.setattr(app_module, "db", _HealthDB())
    monkeypatch.setattr(app_module, "_recent_http_stats", lambda: {
        "5xx_5m": 1, "5xx_15m": 1, "requests_15m": 10})
    resp = app_module.app.test_client().get("/healthz")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["status"] == "ok"
    assert payload["recent_5xx"] == 1
    assert payload["5xx_15m"] == 1


def test_recent_5xx_count_parses_log(app_module, monkeypatch, tmp_path):
    log = tmp_path / "access.log"
    log.write_text(
        '1.2.3.4 [02/Dec/2026:22:00:00 +0800] "GET /a HTTP/2.0" 500 1 rt=0.1\n'
        '1.2.3.4 [02/Dec/2026:22:00:01 +0800] "GET /b HTTP/2.0" 200 1 rt=0.1\n'
        '1.2.3.4 [02/Dec/2026:22:00:02 +0800] "GET /c HTTP/2.0" 502 1 rt=0.1\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(app_module, "_NGINX_ACCESS_LOG", str(log))
    monkeypatch.setattr(app_module, "_HEALTH_15M_WINDOW", 10 ** 9)
    monkeypatch.setattr(app_module, "_health_stats_cache", {"at": 0.0, "value": None})
    stats = app_module._recent_http_stats()
    assert stats["5xx_15m"] == 2
    assert stats["requests_15m"] == 3


def test_recent_5xx_count_window_filters_old(app_module, monkeypatch, tmp_path):
    log = tmp_path / "access.log"
    log.write_text(
        '1.2.3.4 [01/Jan/2020:00:00:00 +0800] "GET /old HTTP/2.0" 500 1 rt=0.1\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(app_module, "_NGINX_ACCESS_LOG", str(log))
    monkeypatch.setattr(app_module, "_health_stats_cache", {"at": 0.0, "value": None})
    stats = app_module._recent_http_stats()
    assert stats["5xx_15m"] == 0
    assert stats["requests_15m"] == 0


def test_recent_5xx_count_missing_log_returns_none(app_module, monkeypatch, tmp_path):
    monkeypatch.setattr(app_module, "_NGINX_ACCESS_LOG", str(tmp_path / "missing.log"))
    monkeypatch.setattr(app_module, "_health_stats_cache", {"at": 0.0, "value": None})
    stats = app_module._recent_http_stats()
    assert stats["5xx_5m"] is None and stats["5xx_15m"] is None


@pytest.mark.parametrize("lang", ["cn%20", "%20cn", "cn%09"])
def test_padded_single_language_is_normalized(guard_env, lang):
    """单值前后空白应被规范化（而不是通过校验后拿原始值拼表名导致 500）。"""
    result = _run_guard(
        guard_env,
        f"/data_by_data?data=abcd&language={lang}&version=7.56",
    )
    assert result is None


def test_too_many_pairs_returns_400(guard_env):
    result = _run_guard(
        guard_env,
        "/include_multi_data_by_data?data=abcd&language=cn&version=7.56"
        "&languages=cn,cn,cn,cn,cn&versions=7.56,7.5,7.45,7.4,7.3",
    )
    assert _status(result) == 400


def test_short_data_still_validates_version(guard_env):
    """data 短于 2 不应绕过参数校验（旧实现会先返回 200）。"""
    result = _run_guard(
        guard_env,
        "/data_by_data?data=x&language=cn&version=9.99",
    )
    assert _status(result) == 404


def test_get_table_name_rejects_injection(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "_KNOWN_DATASETS", {
        "pairs": {("cn", "7.56")}, "loaded_at": 1e18,
    })
    with pytest.raises(app_module.DatasetError):
        app_module.get_table_name("cn WHERE 1=0 --", "7.56")
    assert app_module.get_table_name("cn", "7.56 ") == "cn_7_56"
    assert app_module.get_table_name(" cn ", "7.56") == "cn_7_56"
    with pytest.raises(app_module.DatasetError):
        app_module.get_table_name("zz", "7.56")


def test_data_rejects_invalid_table_name(app_module):
    with pytest.raises(app_module.DatasetError):
        app_module.Data("cn;DROP TABLE x")
    with pytest.raises(app_module.DatasetError):
        app_module.Data("_")


# ---------------------------------------------------------------------------
# parse_limited：成对去重 + 上限
# ---------------------------------------------------------------------------
class _FakeParser:
    def __init__(self, args):
        self._args = args

    def parse_args(self):
        return dict(self._args)


def test_parse_limited_keeps_pairs_aligned(app_module):
    parser = _FakeParser({
        "data": "x",
        "languages": "cn,cn,jp,en",
        "versions": "7.56,7.5,7.56,7.56",
        "page": 1,
        "per_page": 10,
    })
    args = app_module.parse_limited(parser)
    langs = args["languages"].split(",")
    vers = args["versions"].split(",")
    assert len(langs) == len(vers)
    # 同一 (lang, version) 组合只保留一次，且语言/版本不串位
    assert len(set(zip(langs, vers))) == len(langs)
    assert len(langs) <= app_module.MAX_TABLE_COUNT


def test_parse_limited_caps_page_and_per_page(app_module):
    parser = _FakeParser({"data": "x", "page": 10 ** 6, "per_page": 10 ** 6})
    args = app_module.parse_limited(parser)
    assert args["page"] == app_module.MAX_PAGE
    assert args["per_page"] == app_module.MAX_PER_PAGE


def test_parse_limited_rejects_too_many_pairs(app_module):
    parser = _FakeParser({
        "data": "x",
        "languages": "cn,cn,cn,cn,cn",
        "versions": "7.56,7.5,7.45,7.4,7.3",
    })
    with pytest.raises(app_module.DatasetError):
        app_module.parse_limited(parser)


def test_parse_limited_strips_single_values(app_module):
    parser = _FakeParser({"data": "x", "language": " cn ", "version": " 7.56 "})
    args = app_module.parse_limited(parser)
    assert args["language"] == "cn"
    assert args["version"] == "7.56"


# ---------------------------------------------------------------------------
# 跨表分页 SQL 构建
# ---------------------------------------------------------------------------
def test_build_cross_table_sql_single_table(app_module):
    page_sql, count_sql, params = app_module._build_cross_table_sql(
        "natural", ["cn_7_56"], page=2, per_page=10)
    assert "UNION ALL" not in page_sql
    assert "LIMIT :lim OFFSET :off" in page_sql
    assert params == {"kw": None, "lim": 10, "off": 10}
    assert count_sql.startswith("SELECT COUNT(*) FROM cn_7_56")


def test_build_cross_table_sql_multi_table_dedup(app_module):
    page_sql, count_sql, params = app_module._build_cross_table_sql(
        "natural", ["cn_7_56", "cn_7_5"], page=1, per_page=5)
    # 去重 + 全局排序 + 全局分页
    assert "UNION ALL" in page_sql
    assert "GROUP BY path, id" in page_sql
    assert "ANY_VALUE(name)" in page_sql
    assert "ORDER BY score DESC, path ASC, id ASC" in page_sql
    assert "LIMIT :lim OFFSET :off" in page_sql
    # total 与返回行同口径：UNION(DISTINCT) 计数
    assert count_sql.startswith("SELECT COUNT(*) FROM (")
    assert " UNION " in count_sql
    assert params["lim"] == 5 and params["off"] == 0


def test_build_cross_table_sql_boolean_mode(app_module):
    page_sql, _, _ = app_module._build_cross_table_sql(
        "boolean", ["cn_7_56", "jp_7_56"], page=1, per_page=10)
    assert "IN BOOLEAN MODE" in page_sql


def test_build_cross_table_sql_strict_mode(app_module):
    page_sql, count_sql, _ = app_module._build_cross_table_sql(
        "strict", ["cn_7_56", "jp_7_56"], page=1, per_page=10)
    assert "CRC32(data)=CRC32(:kw)" in page_sql
    assert "0 AS score" in page_sql
    assert "ORDER BY path ASC, id ASC" in page_sql
    assert "CRC32(data)=CRC32(:kw)" in count_sql


def test_build_cross_table_sql_rejects_unknown_mode(app_module):
    with pytest.raises(ValueError):
        app_module._build_cross_table_sql("nope", ["cn_7_56"], 1, 10)


# ---------------------------------------------------------------------------
# 兜底内存合并：去重 / 排序 / 切页
# ---------------------------------------------------------------------------
def test_fallback_merge_dedupes_and_paginates(app_module):
    # (id, name, data, path, score)
    page1 = [
        (1, "n1", "said the same thing", "a/1.csv", 9.0),
        (2, "n2", "another sentence", "a/2.csv", 5.0),
        (1, "n1", "said the same thing", "a/1.csv", 7.0),   # 重复 (path,id)，score 更低
    ]
    page2 = [
        (3, "n3", "third sentence", "a/3.csv", 8.0),
        (2, "n2", "another sentence", "a/2.csv", 6.0),      # 重复
    ]
    datasets = [page1, page2]

    def fake_execute(sql, params):
        return datasets.pop(0)

    rows, total = app_module._search_across_tables_python_fallback(
        "kw", ["cn_7_56", "cn_7_5"], page=1, per_page=2, mode="natural",
        execute=fake_execute)
    # 去重后 3 条，按 score 降序：a/1(9.0), a/3(8.0), a/2(6.0)
    assert total == 3
    assert [r["path"] for r in rows] == ["a/1.csv", "a/3.csv"]
    assert rows[0]["score"] == 9.0

    datasets = [page1, page2]
    rows2, total2 = app_module._search_across_tables_python_fallback(
        "kw", ["cn_7_56", "cn_7_5"], page=2, per_page=2, mode="natural",
        execute=lambda sql, params: datasets.pop(0))
    assert total2 == 3
    assert [r["path"] for r in rows2] == ["a/2.csv"]


# ---------------------------------------------------------------------------
# _search_across_tables：执行路径（用 fake DB 验证 SQL 执行与结果映射）
# ---------------------------------------------------------------------------
class _FakeResult:
    def __init__(self, rows=None, scalar=None):
        self._rows = rows or []
        self._scalar = scalar

    def fetchall(self):
        return self._rows

    def scalar(self):
        return self._scalar


class _FakeSession:
    def __init__(self, page_rows, total):
        self.page_rows = page_rows
        self.total = total
        self.sqls = []

    def execute(self, sql, params=None):
        self.sqls.append(str(sql))
        if "COUNT(*)" in str(sql):
            return _FakeResult(scalar=self.total)
        return _FakeResult(rows=self.page_rows)

    def rollback(self):
        pass


class _FakeDB:
    def __init__(self, page_rows, total):
        self.session = _FakeSession(page_rows, total)


def test_search_across_tables_executes_and_maps(app_module, monkeypatch):
    fake = _FakeDB(
        page_rows=[(7, "n7", "text 7", "q/7.csv", 3.5), (8, "n8", "text 8", "q/8.csv", 1.0)],
        total=42,
    )
    monkeypatch.setattr(app_module, "db", fake)
    rows, total = app_module._search_across_tables(
        "kw", [("cn", "7.56", "cn_7_56"), ("cn", "7.5", "cn_7_5")], page=2, per_page=2, mode="natural")
    assert total == 42
    assert rows == [
        {"id": 7, "name": "n7", "data": "text 7", "path": "q/7.csv", "score": 3.5},
        {"id": 8, "name": "n8", "data": "text 8", "path": "q/8.csv", "score": 1.0},
    ]
    page_sql, count_sql = fake.session.sqls[0], fake.session.sqls[1]
    assert "UNION ALL" in page_sql and "GROUP BY path, id" in page_sql
    assert "COUNT(*)" in count_sql


def test_search_across_tables_single_table_avoids_union(app_module, monkeypatch):
    fake = _FakeDB(page_rows=[(1, "n1", "t", "p.csv", 2.0)], total=1)
    monkeypatch.setattr(app_module, "db", fake)
    rows, total = app_module._search_across_tables(
        "kw", [("cn", "7.56", "cn_7_56")], page=1, per_page=10, mode="natural")
    assert total == 1 and rows[0]["id"] == 1
    assert "UNION" not in fake.session.sqls[0]


def test_search_across_tables_strict_empty_keyword(app_module):
    rows, total = app_module._search_across_tables(
        "   ", [("cn", "7.56", "cn_7_56")], page=1, per_page=10, mode="strict")
    assert (rows, total) == ([], 0)


# ---------------------------------------------------------------------------
# data_around_path_and_id：显式 near_range=0 只返回当前行；未指定沿用配置
# ---------------------------------------------------------------------------
class _FakePathRow:
    def __init__(self, id_, name, data, path):
        self.id = id_
        self.name = name
        self.data = data
        self.path = path


class _FakePathQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter_by(self, **kwargs):
        return _FakePathQuery(
            [r for r in self._rows if all(getattr(r, key) == value for key, value in kwargs.items())]
        )

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)


class _FakePathSession:
    def __init__(self, rows):
        self._rows = rows
        self.closed = False

    def query(self, table):
        return _FakePathQuery(self._rows)

    def close(self):
        self.closed = True


class _FakePathDB:
    def __init__(self, rows):
        self.session = _FakePathSession(rows)


def test_data_around_path_and_id_zero_near_range_only_current(
    app_module, guard_env, monkeypatch
):
    path = "quest/001/Test.csv"
    rows = [_FakePathRow(i, "TEXT_%d" % i, "line %d" % i, path) for i in range(1, 11)]
    rows.append(_FakePathRow(5, "OTHER", "other path", "quest/002/Other.csv"))
    monkeypatch.setattr(app_module, "Data", lambda table_name: table_name)
    monkeypatch.setattr(app_module, "db", _FakePathDB(rows))
    monkeypatch.setattr(app_module, "near_range", 2)
    client = app_module.app.test_client()

    def get_ids(**extra):
        params = {"path": path, "id": 5, "language": "cn", "version": "7.56"}
        params.update(extra)
        resp = client.get("/data_around_path_and_id", query_string=params)
        assert resp.status_code == 200, resp.data
        payload = resp.get_json()
        assert isinstance(payload, list), payload
        return [item["id"] for item in payload]

    # 显式 near_range=0 只返回当前行（不得回退到配置 near_range=2）。
    assert get_ids(near_range=0) == [5]
    # 未指定时沿用配置 near_range=2（同 path 共 10 行，id=5 位于索引 4）。
    assert get_ids() == [3, 4, 5, 6, 7]
    # 显式非零参数保持原有语义。
    assert get_ids(near_range=1) == [4, 5, 6]
