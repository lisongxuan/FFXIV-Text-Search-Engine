from flask import Flask,jsonify,request
from flask_restful import Resource, Api, reqparse
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy import desc, func, text, MetaData, Table, create_engine, select, union_all, literal, or_, tuple_
from sqlalchemy.orm import sessionmaker
import configparser
import datetime
import os
import time
from functools import wraps
from flask_cors import CORS
import re
from flask_caching import Cache


# 读取配置文件（FFXIV_CONFIG 可指向 CI/临时配置，避免测试依赖未跟踪的 config.txt）
CONFIG_PATH = os.environ.get('FFXIV_CONFIG', 'config.txt')
config = configparser.ConfigParser()
config.read(CONFIG_PATH)
# 获取数据库配置
db_config = config['database']
host = db_config['host']
port = int(db_config['port'])  # 端口号需要转换为整数
user = db_config['user']
password = db_config['password']
database = db_config['database']
api_config = config['api']
near_range = int(api_config['near_range'])
cors=api_config['cors']
app = Flask(__name__)
CORS(app)
api = Api(app)
app.config['SQLALCHEMY_DATABASE_URI'] = f'mysql+pymysql://{user}:{password}@{host}:{port}/{database}'
# 2026-11-27: Flask-SQLAlchemy 3.x 只读取 SQLALCHEMY_ENGINE_OPTIONS；
# 旧 SQLALCHEMY_POOL_* 键在 3.x 被忽略（曾导致 MySQL 重启后连接池死连接返回 500）。
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'pool_size': 5,
    'max_overflow': 10,
    'pool_recycle': 600,
    'pool_pre_ping': True,
    'pool_timeout': 20,
    'connect_args': {
        'connect_timeout': 5,
        'read_timeout': 30,
        'write_timeout': 30,
    },
}
cache = Cache(app, config={'CACHE_TYPE': 'simple', 'CACHE_THRESHOLD': 120, 'CACHE_DEFAULT_TIMEOUT': 90})
db = SQLAlchemy(app)
Base = declarative_base()


class DatasetError(Exception):
    """参数/数据集错误：由入口护栏或 get_table_name 抛出，统一返回 JSON。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@app.errorhandler(DatasetError)
def _handle_dataset_error(exc):
    return jsonify({'message': str(exc)}), exc.status


# 动态表名白名单：<lang>_<version with dots replaced>，例如 cn_7_56 / en_7_05
_TABLE_RE = re.compile(r'^[A-Za-z]{2,3}_\d{1,3}(?:_\d{1,3})*$')

# ---------------- 2026-11-27 慢请求优化（A 类，不含数据库结构变更） ----------------
MAX_PER_PAGE = 100
MAX_PAGE = 500
MAX_TABLE_COUNT = 4
MIN_DATA_LEN = 2
_LANG_RE = re.compile(r'^[A-Za-z]{2,3}$')
_VER_RE = re.compile(r'^\d{1,3}(?:\.\d{1,3})*$')


def _dedupe_limited(values, limit=MAX_TABLE_COUNT):
    out, seen = [], set()
    for value in values:
        value = (value or '').strip()
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
        if len(out) >= limit:
            break
    return out


def parse_limited(parser):
    """reqparse 统一后处理：限制 page/per_page，去重并限制 languages/versions 表数。

    2026-12-01：单值 language/version 也做 strip（护栏校验的是 strip 后的值，
    执行侧必须使用同一个值）；成对参数长度不一致或超过 MAX_TABLE_COUNT 时
    显式报 400，不再静默截断。
    """
    args = parser.parse_args()
    for key in ('language', 'version'):
        value = args.get(key)
        if value is not None:
            args[key] = str(value).strip()
    try:
        page = int(args.get('page') or 1)
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(args.get('per_page') or 10)
    except (TypeError, ValueError):
        per_page = 10
    if 'page' in args:
        args['page'] = max(1, min(page, MAX_PAGE))
    if 'per_page' in args:
        args['per_page'] = max(1, min(per_page, MAX_PER_PAGE))
    langs = [x.strip() for x in (args.get('languages') or '').split(',') if x.strip()]
    vers = [x.strip() for x in (args.get('versions') or '').split(',') if x.strip()]
    if langs and vers:
        if len(langs) != len(vers):
            raise DatasetError('languages and versions must have the same length', 400)
        # languages 与 versions 是平行数组，必须成对去重，不能分别去重（否则相同版本会被折叠、语言错位）
        pairs, seen = [], set()
        for lang_item, ver_item in zip(langs, vers):
            key = (lang_item, ver_item)
            if not lang_item or not ver_item:
                raise DatasetError('empty language/version in languages/versions', 400)
            if key in seen:
                continue
            seen.add(key)
            pairs.append(key)
        if len(pairs) > MAX_TABLE_COUNT:
            raise DatasetError(
                f'too many language/version pairs: {len(pairs)} (max {MAX_TABLE_COUNT})', 400)
        args['languages'] = ','.join(l for l, _ in pairs)
        args['versions'] = ','.join(v for _, v in pairs)
    elif langs:
        args['languages'] = ','.join(_dedupe_limited(langs))
    elif vers:
        args['versions'] = ','.join(_dedupe_limited(vers))
    return args


def count_fulltext_rows(model, data):
    """直接 COUNT(*) FROM table WHERE MATCH(...)；避免 SQLAlchemy Query.count() 生成
    外层 SELECT count(*) FROM (SELECT ...) 的子查询形态（后者会额外扫描/物化）。"""
    return int(db.session.query(func.count()).select_from(model).filter(
        text("MATCH (data) AGAINST (:data IN NATURAL LANGUAGE MODE)")
    ).params(data=data).scalar() or 0)


def cache_if_small(timeout=90):
    """仅缓存小分页查询（page<=2 且 per_page<=20），避免大响应占用进程内内存。"""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                page = int(request.args.get('page', 1))
                per_page = int(request.args.get('per_page', 10))
            except (TypeError, ValueError):
                return fn(*args, **kwargs)
            if 1 <= page <= 2 and 1 <= per_page <= 20:
                return cache.cached(timeout=timeout, query_string=True)(fn)(*args, **kwargs)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


_BUSINESS_PARAM_KEYS = ('data', 'language', 'version', 'languages', 'versions')


@app.before_request
def _guard_get_params():
    """入口参数护栏（2026-11-30 修订）。

    0) 只拦截业务 API：未匹配路由（404 扫描）与静态资源直接放行，避免
       生产上 66% 的扫描流量触发数据库查询；
    1) data 存在但不足 2 字符 → 返回空结果（避免 LIKE '%x%' 全表扫描）；
    2) language/version/languages/versions **出现即不得为空**，且
       languages/versions 必须等长 → 400；
    3) 校验令牌格式，并对照 versions 表校验 (language, version) 组合 → 400/404。
    """
    # HEAD 也会被 Flask 交给 GET handler；只校验 GET 会让 HEAD 绕过全部校验。
    if request.method not in ('GET', 'HEAD'):
        return None
    # (0) 只处理已匹配的业务路由；404 路径/静态资源不查数据库
    if request.url_rule is None or request.endpoint == 'static':
        return None
    if not any(key in request.args for key in _BUSINESS_PARAM_KEYS):
        return None

    # (1) 空参数：出现即不得为空（此前空串会退化成 `_` / `_7_56` 表并 500）
    for key in ('language', 'version'):
        if key in request.args and any(not (value or '').strip()
                                       for value in request.args.getlist(key)):
            return jsonify({'message': f'empty parameter: {key}'}), 400
    for key in ('languages', 'versions'):
        if key in request.args:
            raw = request.args.get(key) or ''
            if not raw.strip() or any(not token.strip() for token in raw.split(',')):
                return jsonify({'message': f'empty parameter: {key}'}), 400

    # (3) 令牌格式
    for key, pattern in (('language', _LANG_RE), ('version', _VER_RE)):
        for value in request.args.getlist(key):
            if not pattern.fullmatch(value.strip()):
                return jsonify({'message': f'invalid parameter: {key}'}), 400
    for key, pattern in (('languages', _LANG_RE), ('versions', _VER_RE)):
        raw = request.args.get(key)
        if raw is None:
            continue
        for token in raw.split(','):
            if not pattern.fullmatch(token.strip()):
                return jsonify({'message': f'invalid parameter: {key}'}), 400

    # (4) languages / versions 必须成对、等长；成对去重后再检查数量上限
    langs_raw = request.args.get('languages')
    vers_raw = request.args.get('versions')
    if (langs_raw is None) != (vers_raw is None):
        return jsonify({'message': 'languages and versions must be provided together'}), 400
    pairs = []
    if langs_raw is not None:
        lang_list = langs_raw.split(',')
        ver_list = vers_raw.split(',')
        if len(lang_list) != len(ver_list):
            return jsonify({'message': 'languages and versions must have the same length'}), 400
        seen = set()
        for pair_lang, pair_ver in zip(lang_list, ver_list):
            key = (pair_lang.strip(), pair_ver.strip())
            if key in seen:
                continue
            seen.add(key)
            pairs.append(key)
        if len(pairs) > MAX_TABLE_COUNT:
            return jsonify({
                'message': f'too many language/version pairs: {len(pairs)} '
                           f'(max {MAX_TABLE_COUNT})'
            }), 400

    if not _ensure_known_pairs():
        return jsonify({'message': 'metadata unavailable'}), 503

    lang = request.args.get('language')
    ver = request.args.get('version')
    if lang and ver and (lang.strip(), ver.strip()) not in _KNOWN_DATASETS['pairs']:
        return jsonify({'message': 'dataset not found for the requested language/version'}), 404
    for pair_lang, pair_ver in pairs:
        if (pair_lang, pair_ver) not in _KNOWN_DATASETS['pairs']:
            return jsonify({'message': 'dataset not found for the requested language/version'}), 404

    # (5) 短 data 的短路必须放在参数校验之后：否则 data=x 会跳过版本合法性检查
    data = request.args.get('data')
    if data is not None and len(data.strip()) < MIN_DATA_LEN:
        try:
            page = int(request.args.get('page', 1))
        except (TypeError, ValueError):
            page = 1
        try:
            per_page = int(request.args.get('per_page', 10))
        except (TypeError, ValueError):
            per_page = 10
        page = max(1, min(page, MAX_PAGE))
        per_page = max(1, min(per_page, MAX_PER_PAGE))
        return jsonify({'data': [], 'pagination': {'page': page, 'per_page': per_page, 'total': 0}}), 200
    return None




_KNOWN_DATASETS = {'pairs': set(), 'loaded_at': 0.0}


def _ensure_known_pairs():
    """缓存 Versions 表中的 (language, version) 组合（300s），用于提前拒绝不存在的表，
    避免把 'table doesn't exist' 变成 500/traceback。"""
    now = time.time()
    if _KNOWN_DATASETS['pairs'] and now - _KNOWN_DATASETS['loaded_at'] < 300:
        return True
    try:
        rows = db.session.execute(select(Versions.language, Versions.version).distinct()).fetchall()
        _KNOWN_DATASETS['pairs'] = {(str(r[0]), str(r[1])) for r in rows if r[0] and r[1]}
        _KNOWN_DATASETS['loaded_at'] = now
        return True
    except Exception:
        return False
# -------------------------------------------------------------------------------

_DATA_MODEL_CACHE = {}


def Data(table_name):
    if not isinstance(table_name, str) or not _TABLE_RE.fullmatch(table_name):
        raise DatasetError('invalid table name', 400)
    cached = _DATA_MODEL_CACHE.get(table_name)
    if cached is not None:
        return cached
    class DynamicDataModel(Base):
        __tablename__ = table_name
        __table_args__ = {'extend_existing': True}  
        id = db.Column(db.Integer, primary_key=True)
        name = db.Column(db.String)
        data = db.Column(db.String)
        path = db.Column(db.String, primary_key=True)
    _DATA_MODEL_CACHE[table_name] = DynamicDataModel
    return DynamicDataModel

class Versions(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    language = db.Column(db.String(255))
    version = db.Column(db.String(255))
    run_date = db.Column(db.DateTime)



def get_table_name(language, version):
    """把 (language, version) 转成动态表名，并做最终白名单校验。

    入口护栏是第一道防线；这里是第二道：即使某个请求路径绕过了护栏
    （历史上 HEAD 就是如此），也绝不允许把用户输入直接拼进 SQL 标识符。
    """
    language = (language or '').strip()
    version = (version or '').strip()
    if not _LANG_RE.fullmatch(language) or not _VER_RE.fullmatch(version):
        raise DatasetError('invalid language/version', 400)
    table_name = f"{language}_{version.replace('.', '_')}"
    pairs = _KNOWN_DATASETS.get('pairs') or set()
    if pairs and (language, version) not in pairs:
        raise DatasetError('dataset not found for the requested language/version', 404)
    if not _TABLE_RE.fullmatch(table_name):
        raise DatasetError('invalid table name', 400)
    return table_name
def parse_query(query):
    # 解析查询字符串
    tokens = re.findall(r'(-?"[^"]+"|\S+)', query)
    search_terms = {
        "exact": [],
        "exclude": [],
        "language_specific": {},
        "filename": "",
        "expression": ""
    }
    for token in tokens:
        if token.startswith('-"') and token.endswith('"'):
            search_terms["exclude"].append(token[2:-1])
        elif token.startswith('"') and token.endswith('"'):
            search_terms["exact"].append(token[1:-1])
        elif token.startswith('-'):
            search_terms["exclude"].append(token[1:])
        elif ':' in token:
            key, value = token.split(':', 1)
            if key in ["cn", "en", "ja"]:
                if key not in search_terms["language_specific"]:
                    search_terms["language_specific"][key] = []
                search_terms["language_specific"][key].append(value)
            elif key == "filename":
                search_terms["filename"] = value
        elif token.startswith('(') and token.endswith(')'):
            search_terms["expression"] = token[1:-1]
        else:
            search_terms["exact"].append(token)
    return search_terms

def search_data(data, query):
  
    search_terms = parse_query(query)
    results = []
    for item in data:
        # 这里添加具体的搜索逻辑
        pass
    return results

# ---------------------------------------------------------------------------
# 跨表（多语言/多版本）搜索统一分页（2026-11-30 重写）
#
# 为什么重写：旧实现对每张表各自 LIMIT/OFFSET 再拼接，导致
#   - 一页返回 表数×per_page 行；
#   - 同一句（同一 (path,id)）在不同版本/语言里重复出现；
#   - total 只取第一张表。
# 新实现把「去重 / 全局排序 / 分页」下推到一条 SQL：
#   - 句子的唯一标识是 (path, id)，跨语言/版本是同一句的不同译法；
#   - UNION ALL + GROUP BY (path,id) 去重，score 取各表最大值；
#   - 再 ORDER BY score DESC, path, id 后 LIMIT/OFFSET；
#   - total 用 UNION(DISTINCT) 计数，与返回行口径一致。
# 单表时走简单路径（不 UNION）。MySQL 8 的 ANY_VALUE 用于 GROUP BY 下取非聚合列。
# ---------------------------------------------------------------------------
_CROSS_TABLE_MODES = ('natural', 'boolean', 'strict')


def _cross_table_where(mode):
    """返回 WHERE 片段（表名/参数均已由调用方校验：表名来自白名单，值走绑定参数）。"""
    if mode == 'strict':
        return "CRC32(data)=CRC32(:kw) AND data=:kw"
    match_mode = 'NATURAL LANGUAGE MODE' if mode == 'natural' else 'BOOLEAN MODE'
    return f"MATCH(data) AGAINST (:kw IN {match_mode})"


def _cross_table_score_expr(mode, where):
    return "0 AS score" if mode == 'strict' else f"{where} AS score"


def _build_cross_table_sql(mode, table_names, page, per_page):
    """构建跨表分页 SQL。

    Returns:
        (page_sql, count_sql, params)
        params 中 'kw' 由调用方填入；lim/off 已填好。
    """
    if mode not in _CROSS_TABLE_MODES:
        raise ValueError(f'unknown cross-table mode: {mode}')
    page = max(1, int(page))
    per_page = max(1, int(per_page))
    params = {'kw': None, 'lim': per_page, 'off': (page - 1) * per_page}
    where = _cross_table_where(mode)
    score_expr = _cross_table_score_expr(mode, where)
    order = 'path ASC, id ASC' if mode == 'strict' else 'score DESC, path ASC, id ASC'

    rows_parts = [
        f"SELECT id, name, data, path, {score_expr} FROM {table_name} WHERE {where}"
        for table_name in table_names
    ]
    if len(rows_parts) == 1:
        page_sql = f"{rows_parts[0]} ORDER BY {order} LIMIT :lim OFFSET :off"
        count_sql = f"SELECT COUNT(*) FROM {table_names[0]} WHERE {where}"
        return page_sql, count_sql, params

    page_sql = (
        "SELECT id, ANY_VALUE(name) AS name, ANY_VALUE(data) AS data, path, MAX(score) AS score "
        "FROM (" + " UNION ALL ".join(rows_parts) + ") AS cross_rows "
        "GROUP BY path, id "
        f"ORDER BY {order} LIMIT :lim OFFSET :off"
    )
    count_parts = [f"SELECT path, id FROM {table_name} WHERE {where}" for table_name in table_names]
    count_sql = "SELECT COUNT(*) FROM (" + " UNION ".join(count_parts) + ") AS cross_keys"
    return page_sql, count_sql, params


def _row_to_dict(row):
    score = row[4] if len(row) > 4 else 0
    return {
        'id': row[0],
        'name': row[1],
        'data': row[2],
        'path': row[3],
        'score': float(score) if score is not None else 0.0,
    }


def _search_across_tables_python_fallback(keyword, table_names, page, per_page, mode, execute=None):
    """SQL 层分页失败时的兜底：每表取前 need 行，在内存里去重/排序/分页。

    注意：total 是「扫描到的唯一 (path,id) 数」，深分页时可能偏小；仅用于兜底。
    """
    need = max(1, min(page * per_page, 2000))
    where = _cross_table_where(mode)
    score_expr = _cross_table_score_expr(mode, where)
    order = 'path ASC, id ASC' if mode == 'strict' else 'score DESC, path ASC, id ASC'
    if execute is None:
        def execute(sql, params):
            return db.session.execute(text(sql), params).fetchall()
    merged = {}
    for table_name in table_names:
        sql = (f"SELECT id, name, data, path, {score_expr} FROM {table_name} "
               f"WHERE {where} ORDER BY {order} LIMIT :lim")
        rows = execute(sql, {'kw': keyword, 'lim': need})
        for row in rows:
            key = (row[3], row[0])
            prev = merged.get(key)
            if prev is None or (row[4] or 0) > (prev[4] or 0):
                merged[key] = row
    ordered = sorted(merged.values(), key=lambda r: (-(r[4] or 0), r[3], r[0]))
    start = (page - 1) * per_page
    return [_row_to_dict(r) for r in ordered[start:start + per_page]], len(ordered)


def _search_across_tables(keyword, lang_version_tables, page, per_page, mode):
    """跨表搜索统一入口：返回 (rows, total)。

    rows 的元素是 dict（id/name/data/path/score），已按全局排序并分页；
    total 是跨表去重后的总条数（与 rows 口径一致）。
    """
    table_names = [item[2] for item in lang_version_tables]
    if not table_names:
        return [], 0
    if mode == 'strict' and not (keyword or '').strip():
        return [], 0
    page_sql, count_sql, params = _build_cross_table_sql(mode, table_names, page, per_page)
    params['kw'] = keyword
    try:
        rows = db.session.execute(text(page_sql), params).fetchall()
        total = db.session.execute(text(count_sql), {'kw': keyword}).scalar() or 0
        return [_row_to_dict(row) for row in rows], int(total)
    except Exception as exc:  # 兜底：不让分页 SQL 的兼容性问题演变成整站 500
        print(f"  Warning - cross-table SQL pagination failed ({type(exc).__name__}); "
              f"falling back to in-memory merge")
        try:
            db.session.rollback()
        except Exception:
            pass
        return _search_across_tables_python_fallback(keyword, table_names, page, per_page, mode)


def search_across_tables_paginated(data, lang_version_tables, page, per_page):
    """多语言/多版本「相似搜索」跨表分页（旧签名保持兼容，返回 (rows, total)）。"""
    return _search_across_tables(data, lang_version_tables, page, per_page, mode='natural')


# ---------------------------------------------------------------------------
# 运维端点：/robots.txt 与 /healthz（2026-12-02）
#
# /healthz 供 NAS 侧 watchdog 轮询：应用存活 + DB 连通 + 最近 5 分钟 nginx 5xx 数。
# 5xx 数从 nginx 的 ffxivapis.access.log 读取（生产 app 以 root 运行）；
# 本地/测试环境日志不存在时返回 None，watchdog 会跳过该项而不是误报。
# ---------------------------------------------------------------------------
_HEALTH_5XX_WINDOW = int(os.environ.get('FFXIV_5XX_WINDOW', '300'))
_HEALTH_15M_WINDOW = 900
_HEALTH_CACHE_SECONDS = 60
_NGINX_ACCESS_LOG = os.environ.get(
    'FFXIV_NGINX_LOG', '/var/log/nginx/ffxivapis.access.log')
_health_stats_cache = {'at': 0.0, 'value': None}
_NGINX_TIME_RE = re.compile(r'\[([^\]]+)\]')
_NGINX_5XX_RE = re.compile(r'"\s+(5\d{2})\s+\d+')


def _recent_http_stats():
    """返回最近 5 分钟/15 分钟的 5xx 与请求数；读不到日志时各项为 None。

    5xx 告警的合理阈值需要「短窗口突发」和「长时间持续」两个视角：
    - 5xx_5m 用于判断是否持续（连续多个检查窗口都有 5xx）；
    - 5xx_15m / requests_15m 用于判断突发规模与占比。
    """
    now = time.time()
    if now - _health_stats_cache['at'] < _HEALTH_CACHE_SECONDS:
        return _health_stats_cache['value']
    stats = {'5xx_5m': None, '5xx_15m': None, 'requests_15m': None}
    try:
        with open(_NGINX_ACCESS_LOG, 'rb') as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 512 * 1024))
            raw = fh.read()
        cutoff_15m = now - _HEALTH_15M_WINDOW
        cutoff_5m = now - _HEALTH_5XX_WINDOW
        count_5m = count_15m = requests_15m = 0
        for line in raw.decode('utf-8', 'replace').splitlines():
            m = _NGINX_TIME_RE.search(line)
            if not m:
                continue
            try:
                ts = datetime.datetime.strptime(
                    m.group(1), '%d/%b/%Y:%H:%M:%S %z').timestamp()
            except ValueError:
                continue
            if ts < cutoff_15m:
                continue
            requests_15m += 1
            if _NGINX_5XX_RE.search(line):
                count_15m += 1
                if ts >= cutoff_5m:
                    count_5m += 1
        stats = {
            '5xx_5m': count_5m,
            '5xx_15m': count_15m,
            'requests_15m': requests_15m,
        }
    except OSError:
        pass
    _health_stats_cache['at'] = now
    _health_stats_cache['value'] = stats
    return stats


def _recent_5xx_count():
    """兼容旧调用：返回最近 5 分钟 5xx 数（日志不可读时为 None）。"""
    return _recent_http_stats().get('5xx_5m')


@app.route('/robots.txt')
def robots_txt():
    resp = app.response_class("User-agent: *\nDisallow: /\n", mimetype='text/plain')
    resp.headers['Cache-Control'] = 'public, max-age=86400'
    return resp


@app.route('/healthz')
def healthz():
    db_ok = True
    try:
        db.session.execute(text('SELECT 1'))
    except Exception:
        db_ok = False
        try:
            db.session.rollback()
        except Exception:
            pass
    stats = _recent_http_stats()
    payload = {
        'status': 'ok' if db_ok else 'degraded',
        'db': 'ok' if db_ok else 'error',
        'recent_5xx': stats.get('5xx_5m'),
        '5xx_5m': stats.get('5xx_5m'),
        '5xx_15m': stats.get('5xx_15m'),
        'requests_15m': stats.get('requests_15m'),
        'window_seconds': _HEALTH_5XX_WINDOW,
        'window_15m_seconds': _HEALTH_15M_WINDOW,
        'ts': datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
    }
    resp = jsonify(payload)
    resp.headers['Cache-Control'] = 'no-store'
    return resp, (200 if db_ok else 503)




class AllVersions(Resource):
    @cache.cached(timeout=3600)  
    def get(self):
        print(datetime.datetime.now())
        versions = Versions.query.all()
        print(datetime.datetime.now())
        return [{'id': v.id, 'language': v.language, 'version': v.version , 'run_date': v.run_date.strftime("%Y-%m-%d %H:%M:%S")} for v in versions]
  
 
class AllLanguages(Resource):
    @cache.cached(timeout=3600)   
    def get(self):
        languages = Versions.query.with_entities(Versions.language).distinct()
        return [lang.language for lang in languages]
class VersionsByLanguage(Resource):
    @cache.cached(timeout=3600)   
    def get(self, language):
        versions = Versions.query.filter_by(language=language).all()
        return [v.version for v in versions]


class LatestVersionOfLanguage(Resource):
    def get(self):
        parser = reqparse.RequestParser()
        parser.add_argument('language', required=True, location='args')
        args = parse_limited(parser)
        latest_version = db.session.query(
            Versions.language,
            func.max(Versions.version).label('latest_version')
        ).filter_by(language=args['language']).group_by(Versions.language).first()
        db.session.close()
        if latest_version:
            # Convert the Row object to a dictionary
            result = {
                'language': latest_version.language,
                'latest_version': latest_version.latest_version
            }
            return jsonify(result)  # Use jsonify to return a JSON response
        else:
            return {'message': 'No data found'}, 404
class LatestVersionByLanguage(Resource):
    def get(self):
        latest_versions = db.session.query(Versions.language, func.max(Versions.version)).group_by(Versions.language).all()
        db.session.close()
        return [{lang: version} for lang, version in latest_versions]

class DataByData(Resource):
    @cache_if_small()
    def get(self):
        print(datetime.datetime.now())
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('language', required=True, location='args')
        parser.add_argument('version', required=True, location='args')
        # 添加分页参数
        parser.add_argument('page', type=int, required=False, default=1, location='args')
        parser.add_argument('per_page', type=int, required=False, default=10, location='args')
        args = parse_limited(parser)

        table_name = get_table_name(args['language'], args['version'])
        data_table = Data(table_name)

        # 计算总数据量
        total = count_fulltext_rows(data_table, args['data'])

        # 修改查询以支持分页
        data = db.session.query(data_table).filter(text("MATCH (data) AGAINST (:data IN NATURAL LANGUAGE MODE)")).params(data=args['data']).paginate(page=args['page'], per_page=args['per_page'], error_out=False).items
        db.session.close()
        print(datetime.datetime.now())
        # 返回数据和分页信息
        return {
            'data': [{'id': d.id, 'name': d.name, 'data': d.data, 'path': d.path} for d in data],
            'pagination': {
                'page': args['page'],
                'per_page': args['per_page'],
                'total': total,
            }
        }

class MultiDataByData(Resource):
    @cache_if_small()
    def get(self):
        print(datetime.datetime.now())
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('language', required=True, location='args')
        parser.add_argument('version', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        # 分页参数保持不变
        parser.add_argument('page', type=int, required=False, default=1, location='args')
        parser.add_argument('per_page', type=int, required=False, default=10, location='args')
        args = parse_limited(parser)

        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        table_name = get_table_name(args['language'], args['version'])
        data_table = Data(table_name)

        # 优化：只查询当前页的数据
        query = db.session.query(data_table).filter(text("MATCH (data) AGAINST (:data IN NATURAL LANGUAGE MODE)")).params(data=args['data'])
        total = count_fulltext_rows(data_table, args['data'])  # 直接 COUNT，避免额外子查询扫描
        data = query.offset((args['page'] - 1) * args['per_page']).limit(args['per_page']).all()

        initResults = [{'id': d.id, 'name': d.name, 'data': d.data, 'path': d.path} for d in data]
        results = []
        paths_ids = set((initresult['path'], initresult['id']) for initresult in initResults)
        if not paths_ids:
            return []  # Or return a meaningful message

        # 构建查询映射
        data_mapping = {}
        for language, version in zip(languages, versions):
            table_name = get_table_name(language, version)
            data_table = Data(table_name)
            # 优化：只查询当前页相关的数据（用 (path,id) 行构造器替代 path IN/ id IN）
            all_data = db.session.query(data_table).filter(
                tuple_(data_table.path, data_table.id).in_(list(paths_ids))
            ).all()
          
            # 将查询结果存储在映射中
            for data in all_data:
                key = (data.path, data.id)
                if key not in data_mapping:
                    data_mapping[key] = []
                data_mapping[key].append({'language': language, 'version': version, 'data': data.data})
        db.session.close()

        # 使用映射填充结果
        for initresult in initResults:
            key = (initresult['path'], initresult['id'])
            result_data = data_mapping.get(key, [])
            results.append({'id': initresult['id'], 'name': initresult['name'], 'data': initresult['data'], 'path': initresult['path'], 'data': result_data})
        print(datetime.datetime.now())
        return {
            'data': results,
            'pagination': {
                'page': args['page'],
                'per_page': args['per_page'],
                'total': total,
            }
        }
  
class MultiLanguagesDataByData(Resource):
    @cache_if_small()
    def get(self):
        print(datetime.datetime.now())
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        parser.add_argument('page', type=int, required=False, default=1, location='args')
        parser.add_argument('per_page', type=int, required=False, default=10, location='args')
        args = parse_limited(parser)

        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        lang_version_tables = [(language, version, get_table_name(language, version)) for language, version in zip(languages, versions)]

        # 优化：直接在数据库层面进行分页处理，避免先加载所有数据到内存
        # 假设search_across_tables函数已经被优化为支持分页
        paginated_initresults, total = search_across_tables_paginated(args['data'], lang_version_tables, args['page'], args['per_page'])

        results = []
        paths_ids = set((initresult['path'], initresult['id']) for initresult in paginated_initresults)
        if not paths_ids:
            return {'data': [], 'pagination': {'page': args['page'], 'per_page': args['per_page'], 'total': total}}
        print(datetime.datetime.now())
        data_mapping = {}
        for language, version in zip(languages, versions):
            table_name = get_table_name(language, version)
            data_table = Data(table_name)
            # 优化：使用更有效的查询条件
            all_data = db.session.query(data_table).filter(
                tuple_(data_table.path, data_table.id).in_(list(paths_ids))
            ).all()
          
            for data in all_data:
                key = (data.path, data.id)
                if key not in data_mapping:
                    data_mapping[key] = []
                data_mapping[key].append({'language': language, 'version': version, 'data': data.data})
        db.session.close()
        print(datetime.datetime.now())
        for initresult in paginated_initresults:
            key = (initresult['path'], initresult['id'])
            result_data = data_mapping.get(key, [])
            results.append({'id': initresult['id'], 'name': initresult['name'], 'data': result_data, 'path': initresult['path']})
        print(datetime.datetime.now())
        return {
            'data': results,
            'pagination': {
                'page': args['page'],
                'per_page': args['per_page'],
                'total': total,
            }
        }


class IncludeMultiDataByData(Resource):
    @cache_if_small()
    def get(self):
        print(datetime.datetime.now())
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('language', required=True, location='args')
        parser.add_argument('version', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        parser.add_argument('page', type=int, required=False, default=1, location='args')
        parser.add_argument('per_page', type=int, required=False, default=10, location='args')
        args = parse_limited(parser)

        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        table_name = get_table_name(args['language'], args['version'])
        table = Data(table_name)

        # 优化分页查询：使用 FULLTEXT 索引（ngram），避免 LIKE '%...%' 全表扫描。
        # ngram 最小分词长度为2，过短关键词退化为 LIKE（低频）。
        m = args['data'].strip()
        if len(m) < 2:
            stmt = select(table.id, table.name, table.data, table.path).where(table.data.like(f"%{m}%"))
            total_query = db.session.execute(select(db.func.count()).select_from(stmt.subquery())).scalar()
            data = db.session.execute(stmt.limit(args['per_page']).offset((args['page'] - 1) * args['per_page'])).fetchall()
        else:
            total_query = db.session.execute(
                text(f"SELECT COUNT(*) FROM {table_name} WHERE MATCH(data) AGAINST (:d IN NATURAL LANGUAGE MODE)"),
                {'d': m}).scalar()
            data = db.session.execute(
                text(f"SELECT id, name, data, path FROM {table_name} WHERE MATCH(data) AGAINST (:d IN NATURAL LANGUAGE MODE) "
                     f"ORDER BY MATCH(data) AGAINST (:d IN NATURAL LANGUAGE MODE) DESC LIMIT :lim OFFSET :off"),
                {'d': m, 'lim': args['per_page'], 'off': (args['page'] - 1) * args['per_page']}).fetchall()
        print(datetime.datetime.now())
        print(datetime.datetime.now())
        initResults = [{'id': d.id, 'name': d.name, 'data': d.data, 'path': d.path} for d in data]

        if not initResults:
            return {'data': [], 'pagination': {'page': args['page'], 'per_page': args['per_page'], 'total': total_query}}

        paths_ids = set((initresult['path'], initresult['id']) for initresult in initResults)
        data_mapping = {}
        for language, version in zip(languages, versions):
            table_name = get_table_name(language, version)
            data_table = Data(table_name)
            # 优化数据检索
            all_data = db.session.query(data_table).filter(
                tuple_(data_table.path, data_table.id).in_(list(paths_ids))
            ).all()
          
            for data in all_data:
                key = (data.path, data.id)
                data_mapping.setdefault(key, []).append({'language': language, 'version': version, 'data': data.data})
        print(datetime.datetime.now())
        results = []
        for initresult in initResults:
            key = (initresult['path'], initresult['id'])
            result_data = data_mapping.get(key, [])
            results.append({'id': initresult['id'], 'name': initresult['name'], 'data': result_data, 'path': initresult['path']})

        return {
            'data': results,
            'pagination': {
                'page': args['page'],
                'per_page': args['per_page'],
                'total': total_query
            }
        }
class ExactMultiDataByData(Resource):
    @cache_if_small()
    def get(self):
        print(datetime.datetime.now())
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('language', required=True, location='args')
        parser.add_argument('version', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        parser.add_argument('page', type=int, required=False, default=1, location='args')  # 分页参数
        parser.add_argument('per_page', type=int, required=False, default=10, location='args')  # 分页参数
        args = parse_limited(parser)

        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        table_name = get_table_name(args['language'], args['version'])
        table = Data(table_name)

        # 分页查询优化：使用 FULLTEXT(ngram) 索引做精确短语匹配，避免 data==... 全表扫描。
        m = args['data'].strip()
        if len(m) < 2:
            stmt = select(table.id, table.name, table.data, table.path).where(table.data == m)
            total_query = db.session.execute(select(func.count()).select_from(stmt.subquery())).scalar()
            data = db.session.execute(stmt.limit(args['per_page']).offset((args['page'] - 1) * args['per_page'])).fetchall()
        else:
            phrase = '"' + m.replace('"', '\\"') + '"'
            total_query = db.session.execute(
                text(f"SELECT COUNT(*) FROM {table_name} WHERE MATCH(data) AGAINST (:d IN BOOLEAN MODE)"),
                {'d': phrase}).scalar()
            data = db.session.execute(
                text(f"SELECT id, name, data, path FROM {table_name} WHERE MATCH(data) AGAINST (:d IN BOOLEAN MODE) "
                     f"LIMIT :lim OFFSET :off"),
                {'d': phrase, 'lim': args['per_page'], 'off': (args['page'] - 1) * args['per_page']}).fetchall()
        initResults = [{'id': d.id, 'name': d.name, 'data': d.data, 'path': d.path} for d in data]
        print(datetime.datetime.now())
        if not initResults:
            return {'data': [], 'pagination': {'page': args['page'], 'per_page': args['per_page'], 'total': total_query}}

        paths_ids = set((initresult['path'], initresult['id']) for initresult in initResults)
        data_mapping = {}
        print(datetime.datetime.now())
        # 优化数据检索
        for language, version in zip(languages, versions):
            table_name = get_table_name(language, version)
            data_table = Data(table_name)
            stmt = select(data_table.id, data_table.data, data_table.path).where(
                tuple_(data_table.path, data_table.id).in_(list(paths_ids))
            )
            all_data = db.session.execute(stmt).fetchall()

            for d in all_data:
                key = (d.path, d.id)
                data_mapping.setdefault(key, []).append({'language': language, 'version': version, 'data': d.data})
        print(datetime.datetime.now())
        results = []
        for initresult in initResults:
            key = (initresult['path'], initresult['id'])
            result_data = data_mapping.get(key, [])
            results.append({'id': initresult['id'], 'name': initresult['name'], 'path': initresult['path'], 'data': result_data})

        db.session.close()
        print(datetime.datetime.now())
        return {
            'data': results,
            'pagination': {
                'page': args['page'],
                'per_page': args['per_page'],
                'total': total_query
            }
        }
def include_search_across_tables(data, lang_version_tables, page=1, per_page=10):
    """多语言/多版本「关键词包含」跨表搜索（跨表去重 + 全局分页）。"""
    rows, total = _search_across_tables(data, lang_version_tables, page, per_page, mode='natural')
    return {
        'data': rows,
        'pagination': {'total': total, 'page': page, 'per_page': per_page},
    }



class IncludeMultiLanguagesDataByData(Resource):
    @cache_if_small()
    def get(self):
        print(datetime.datetime.now())
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        # 解析分页参数
        parser.add_argument('page', type=int, location='args', default=1)
        parser.add_argument('per_page', type=int, location='args', default=10)
        args = parse_limited(parser)

        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        lang_version_tables = [(language, version, get_table_name(language, version)) for language, version in zip(languages, versions)]

        # 传递分页参数
        search_results = include_search_across_tables(args['data'], lang_version_tables, args['page'], args['per_page'])
        if not search_results['data']:
            return {'message': 'No data found for the given parameters', 'data': [], 'pagination': search_results['pagination']}

        paths_ids = set((result['path'], result['id']) for result in search_results['data'])
        data_mapping = {}

        # 构建查询条件
        conditions = [text(f"path = :path_{i} AND id = :id_{i}") for i, _ in enumerate(paths_ids)]
        parameters = {**{f"path_{i}": path for i, (path, _) in enumerate(paths_ids)}, **{f"id_{i}": id for i, (_, id) in enumerate(paths_ids)}}
        print(datetime.datetime.now())
        # 一次性查询所有相关数据
        union_query = union_all(*[
            select(*[literal(language).label('language'), literal(version).label('version'), data_table.data, data_table.path, data_table.id])
            for language, version, table_name in lang_version_tables
            for data_table in [Data(table_name)]
        ])
        subquery = union_query.subquery()
        all_data_query = select(subquery).where(or_(*conditions))
        all_data = db.session.execute(all_data_query, parameters).fetchall()
        print(datetime.datetime.now())
        # 将查询结果存储在映射中
        for data in all_data:
            key = (data.path, data.id)
            data_mapping.setdefault(key, []).append({'language': data.language, 'version': data.version, 'data': data.data})

        # 使用映射填充结果
        results = []
        for initresult in search_results['data']:
            key = (initresult['path'], initresult['id'])
            result_data = data_mapping.get(key, [])
            results.append({'id': initresult['id'], 'name': initresult['name'], 'path': initresult['path'], 'data': result_data})
        print(datetime.datetime.now())
        return {'data': results, 'pagination': search_results['pagination']}
 
def exact_search_across_tables(data, lang_version_tables, page=1, per_page=10):
    """多语言/多版本「短语精确」跨表搜索（跨表去重 + 全局分页）。"""
    keyword = data.strip()
    if len(keyword) < 2:
        # 与单表路径一致：<2 字符退化为等值匹配（避免 BOOLEAN MODE 短语无意义）
        rows, total = _search_across_tables(keyword, lang_version_tables, page, per_page, mode='strict')
    else:
        phrase = '"' + keyword.replace('"', '\\"') + '"'
        rows, total = _search_across_tables(phrase, lang_version_tables, page, per_page, mode='boolean')
    return {
        'data': rows,
        'pagination': {'total': total, 'page': page, 'per_page': per_page},
    }



def strict_exact_search_across_tables(data, lang_version_tables, page=1, per_page=10):
    """多语言/多版本「严格等值」跨表搜索（CRC32+等值，跨表去重 + 全局分页）。"""
    rows, total = _search_across_tables(data, lang_version_tables, page, per_page, mode='strict')
    return {
        'data': rows,
        'pagination': {'total': total, 'page': page, 'per_page': per_page},
    }



class StrictExactMultiLanguagesDataByData(Resource):
    @cache_if_small()
    def get(self):
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        parser.add_argument('page', type=int, location='args', default=1)
        parser.add_argument('per_page', type=int, location='args', default=10)
        args = parse_limited(parser)

        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        lang_version_tables = [(language, version, get_table_name(language, version)) for language, version in zip(languages, versions)]

        search_results = strict_exact_search_across_tables(args['data'], lang_version_tables, args['page'], args['per_page'])
        initresults = search_results['data']
        total = search_results['pagination']['total']
        if not initresults:
            return {'data': [], 'pagination': {'page': args['page'], 'per_page': args['per_page'], 'total': total}}

        paths_ids = set((r['path'], r['id']) for r in initresults)
        data_mapping = {}
        for language, version in zip(languages, versions):
            table_name = get_table_name(language, version)
            data_table = Data(table_name)
            all_data = db.session.query(data_table).filter(
                tuple_(data_table.path, data_table.id).in_(list(paths_ids))
            ).all()
            for d in all_data:
                key = (d.path, d.id)
                data_mapping.setdefault(key, []).append({'language': language, 'version': version, 'data': d.data})
        db.session.close()

        results = []
        for r in initresults:
            key = (r['path'], r['id'])
            results.append({'id': r['id'], 'name': r['name'], 'path': r['path'], 'data': data_mapping.get(key, [])})
        return {'data': results, 'pagination': {'page': args['page'], 'per_page': args['per_page'], 'total': total}}

class StrictExactDataByData(Resource):
    @cache_if_small()
    def get(self):
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('language', required=True, location='args')
        parser.add_argument('version', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        parser.add_argument('page', type=int, required=False, default=1, location='args')
        parser.add_argument('per_page', type=int, required=False, default=10, location='args')
        args = parse_limited(parser)

        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        table_name = get_table_name(args['language'], args['version'])
        table = Data(table_name)

        # 严格等值（CRC32 函数索引加速）：WHERE CRC32(data)=CRC32(:d) AND data=:d
        m = args['data'].strip()
        if not m:
            return {'data': [], 'pagination': {'page': args['page'], 'per_page': args['per_page'], 'total': 0}}
        total_query = db.session.execute(
            text(f"SELECT COUNT(*) FROM {table_name} WHERE CRC32(data)=CRC32(:d) AND data=:d"),
            {'d': m}).scalar()
        data = db.session.execute(
            text(f"SELECT id, name, data, path FROM {table_name} WHERE CRC32(data)=CRC32(:d) AND data=:d "
                 f"ORDER BY id, path LIMIT :lim OFFSET :off"),
            {'d': m, 'lim': args['per_page'], 'off': (args['page'] - 1) * args['per_page']}).fetchall()
        initResults = [{'id': d.id, 'name': d.name, 'data': d.data, 'path': d.path} for d in data]

        if not initResults:
            return {'data': [], 'pagination': {'page': args['page'], 'per_page': args['per_page'], 'total': total_query}}

        paths_ids = set((r['path'], r['id']) for r in initResults)
        data_mapping = {}
        for language, version in zip(languages, versions):
            table_name = get_table_name(language, version)
            data_table = Data(table_name)
            all_data = db.session.query(data_table).filter(
                tuple_(data_table.path, data_table.id).in_(list(paths_ids))
            ).all()
            for d2 in all_data:
                key = (d2.path, d2.id)
                data_mapping.setdefault(key, []).append({'language': language, 'version': version, 'data': d2.data})
        db.session.close()

        results = []
        for r in initResults:
            key = (r['path'], r['id'])
            results.append({'id': r['id'], 'name': r['name'], 'path': r['path'], 'data': data_mapping.get(key, [])})
        return {'data': results, 'pagination': {'page': args['page'], 'per_page': args['per_page'], 'total': total_query}}

class ExactMultiLanguagesDataByData(Resource):
    @cache_if_small()
    def get(self):
        print(datetime.datetime.now())
        parser = reqparse.RequestParser()
        parser.add_argument('data', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        parser.add_argument('page', type=int, location='args', default=1)
        parser.add_argument('per_page', type=int, location='args', default=10)
        args = parse_limited(parser)

        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        lang_version_tables = [(language, version, get_table_name(language, version)) for language, version in zip(languages, versions)]

        search_results = exact_search_across_tables(args['data'], lang_version_tables, args['page'], args['per_page'])
        if not search_results['data']:
            return {'message': 'No data found for the given parameters', 'data': [], 'pagination': search_results['pagination']}

        paths_ids = set((result['path'], result['id']) for result in search_results['data'])
        data_mapping = {}

        conditions = [text(f"path = :path_{i} AND id = :id_{i}") for i, _ in enumerate(paths_ids)]
        parameters = {**{f"path_{i}": path for i, (path, _) in enumerate(paths_ids)}, **{f"id_{i}": id for i, (_, id) in enumerate(paths_ids)}}
        print(datetime.datetime.now())
        union_query = union_all(*[
            select(*[literal(language).label('language'), literal(version).label('version'), data_table.data, data_table.path, data_table.id])
            for language, version, table_name in lang_version_tables
            for data_table in [Data(table_name)]
        ])
        subquery = union_query.subquery()
        all_data_query = select(subquery).where(or_(*conditions))
        all_data = db.session.execute(all_data_query, parameters).fetchall()

        for data in all_data:
            key = (data.path, data.id)
            data_mapping.setdefault(key, []).append({'language': data.language, 'version': data.version, 'data': data.data})

        results = []
        for initresult in search_results['data']:
            key = (initresult['path'], initresult['id'])
            result_data = data_mapping.get(key, [])
            results.append({'id': initresult['id'], 'name': initresult['name'],  'path': initresult['path'], 'data': result_data})
        print(datetime.datetime.now())
        return {'data': results, 'pagination': search_results['pagination']}
  
class DataByPath(Resource):
    def get(self):
        parser = reqparse.RequestParser()
        parser.add_argument('path', required=True, location='args')
        parser.add_argument('language', required=True, location='args')
        parser.add_argument('version', required=True, location='args')
        args = parse_limited(parser)
        table_name = get_table_name(args['language'], args['version'])
        data_table = Data(table_name)
        data = db.session.query(data_table).filter_by(path=args['path']).all()
        db.session.close()
        if data:
            return [{'id': d.id, 'name': d.name, 'data': d.data, 'path': d.path} for d in data]
        else:
            return {'error': 'Data not found'}, 404

class DataAroundPathAndId(Resource):
    def get(self):
        parser = reqparse.RequestParser()
        parser.add_argument('path', required=True, location='args')
        parser.add_argument('id', required=True, type=int, location='args')  # Ensure 'id' is an integer
        parser.add_argument('language', required=True, location='args')
        parser.add_argument('version', required=True, location='args')
        parser.add_argument('near_range', required=False, type=int, location='args')
        args = parse_limited(parser)
        table_name = get_table_name(args['language'], args['version'])
        data_table = Data(table_name)

        if data_table is None:
            return {'error': f"Invalid language/version: {args['language']}/{args['version']}"}, 404
        data = db.session.query(data_table).filter_by(id=args['id'], path=args['path']).first()
        results = []
        if data:
            data_around = db.session.query(data_table).filter_by(path=args['path']).all()
            data_index = data_around.index(data)
            nearrange = args['near_range'] if args['near_range'] is not None else near_range
            start = max(0, data_index - nearrange)
            end = data_index + nearrange + 1
            results = [{'id': d.id, 'name': d.name, 'data': d.data, 'path': d.path} for d in data_around[start:end]]
        else:
            results.append({'error': f'Data not found'})
        db.session.close()
        return results
      
class MultiLanguagesDataByPathAndId(Resource):
    def get(self):
        parser = reqparse.RequestParser()
        parser.add_argument('path', required=True, location='args')
        parser.add_argument('id', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        args = parse_limited(parser)
        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        results = []
        for language, version in zip(languages, versions):
            table_name = get_table_name(language, version)
            data_table = Data(table_name)
            data = db.session.query(data_table).filter_by(path=args['path'], id=args['id']).first()
            if data:
                results.append({'language':language,'version':version,'id': data.id, 'name': data.name, 'data': data.data, 'path': data.path})
            else:
                results.append({'error': f'Data not found for language {language} and version {version}'})
        db.session.close()
        return results

class MultiLanguagesDataAroundName(Resource):
    def get(self):
        print(datetime.datetime.now())
        parser = reqparse.RequestParser()
        parser.add_argument('name', required=True, location='args')
        parser.add_argument('languages', required=True, location='args')
        parser.add_argument('versions', required=True, location='args')
        parser.add_argument('near_range', required=False, type=int, location='args', default=10)
        args = parse_limited(parser)
      
        languages = args['languages'].split(',')
        versions = args['versions'].split(',')
        near_range = args['near_range']
        lang_version_tables = [(language, version, get_table_name(language, version)) for language, version in zip(languages, versions)]
        results = []
        data_mapping = {}
        path_id_pairs = []
        print(datetime.datetime.now())
        # 构建联合查询来查找数据
        union_query = union_all(*[
            select(*[literal(language).label('language'), literal(version).label('version'), data_table.data, data_table.path, data_table.id])
            .where(Data(table_name).name == args['name'])
            for language, version, table_name in lang_version_tables
            for data_table in [Data(table_name)]
        ])

        # 执行查询并收集结果
        query_results = db.session.execute(union_query).fetchall()
        print(datetime.datetime.now())
        for result in query_results:
            if result:
                language = result.language
                version = result.version
                path_id_pairs.append((result.path, result.id))
                near_range = args['near_range'] if args['near_range'] is not None else near_range
                start_index = max(0, result.id - near_range)
                end_index = result.id + near_range

                sql_query = text(f"""
                    SELECT * FROM {get_table_name(language, version)}
                    WHERE path = :path AND id BETWEEN :start_index AND :end_index
                """)
                data_around = db.session.execute(sql_query, {'path': result.path, 'start_index': start_index, 'end_index': end_index}).fetchall()
              
                for d in data_around:
                    key = (d.path, d.id)
                    if key not in data_mapping:
                        data_mapping[key] = {
                            'id': d.id,
                            'name': d.name,
                            'path': d.path,
                            'data': []
                        }
                    data_mapping[key]['data'].append({
                        'language': language,
                        'version': version,
                        'data': d.data
                    })
            else:
                results.append({'error': f'Data not found for language {language} and version {version}'})
      
        db.session.close()
        print(datetime.datetime.now())
        resultList = list(data_mapping.values())
      
        return {
            'data': resultList,
            'pagination': {
                'page': 1,
                'per_page': len(resultList),
                'total': len(resultList),
            }
        }

api.add_resource(AllVersions, '/versions')
api.add_resource(AllLanguages, '/languages')
api.add_resource(VersionsByLanguage, '/versions/<string:language>')
api.add_resource(LatestVersionOfLanguage, '/latest_version')
api.add_resource(LatestVersionByLanguage, '/latest_versions')
api.add_resource(DataByData, '/data_by_data')
api.add_resource(MultiDataByData, '/multi_data_by_data')
api.add_resource(MultiLanguagesDataByData, '/multi_language_data_by_data')
api.add_resource(IncludeMultiDataByData, '/include_multi_data_by_data')
api.add_resource(IncludeMultiLanguagesDataByData, '/include_multi_language_data_by_data')
api.add_resource(ExactMultiDataByData, '/exact_multi_data_by_data')
api.add_resource(ExactMultiLanguagesDataByData, '/exact_multi_language_data_by_data')
api.add_resource(StrictExactDataByData, '/strict_exact_data_by_data')
api.add_resource(StrictExactMultiLanguagesDataByData, '/strict_exact_multi_language_data_by_data')
api.add_resource(DataByPath, '/data_by_path')
api.add_resource(DataAroundPathAndId, '/data_around_path_and_id')
api.add_resource(MultiLanguagesDataByPathAndId, '/multi_language_data_by_path_and_id')
api.add_resource(MultiLanguagesDataAroundName, '/multi_language_data_around_name')

if __name__ == '__main__':
    # 生产走 gunicorn；手工启动时默认关闭 debug，避免 Werkzeug 调试器暴露。
    app.run(debug=os.environ.get('FLASK_DEBUG', '0') == '1')

