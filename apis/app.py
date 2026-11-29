from flask import Flask,jsonify,request
from flask_restful import Resource, Api, reqparse
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy import desc, func, text, MetaData, Table, create_engine, select, union_all, literal, or_, tuple_
from sqlalchemy.orm import sessionmaker
import configparser
import datetime
import time
from functools import wraps
from flask_cors import CORS
import re
from flask_caching import Cache


# 读取配置文件
config = configparser.ConfigParser()
config.read('config.txt')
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
    """reqparse 统一后处理：限制 page/per_page，去重并限制 languages/versions 表数。"""
    args = parser.parse_args()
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
    langs = [x for x in (args.get('languages') or '').split(',') if x.strip()]
    vers = [x for x in (args.get('versions') or '').split(',') if x.strip()]
    if langs and vers:
        # languages 与 versions 是平行数组，必须成对去重，不能分别去重（否则相同版本会被折叠、语言错位）
        pairs, seen = [], set()
        for lang_item, ver_item in zip(langs, vers):
            lang_item, ver_item = lang_item.strip(), ver_item.strip()
            key = (lang_item, ver_item)
            if not lang_item or not ver_item or key in seen:
                continue
            seen.add(key)
            pairs.append(key)
            if len(pairs) >= MAX_TABLE_COUNT:
                break
        args['languages'] = ','.join(l for l, _ in pairs)
        args['versions'] = ','.join(v for _, v in pairs)
    elif args.get('languages'):
        args['languages'] = ','.join(_dedupe_limited(langs))
    elif args.get('versions'):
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


@app.before_request
def _guard_get_params():
    """入口参数护栏：
    1) data <2 字符（含空串）直接返回空结果，避免 LIKE '%x%'/data='x' 全表扫描；
    2) 校验 language/version/languages/versions 令牌，防止非法值拼入表名。
    """
    if request.method != 'GET':
        return None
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
    for key, pattern in (('language', _LANG_RE), ('version', _VER_RE)):
        for value in request.args.getlist(key):
            if value and not pattern.match(value):
                return jsonify({'message': f'invalid parameter: {key}'}), 400
    for key, pattern in (('languages', _LANG_RE), ('versions', _VER_RE)):
        raw_args = request.args.get(key)
        if not raw_args:
            continue
        for token in raw_args.split(','):
            if token and not pattern.match(token.strip()):
                return jsonify({'message': f'invalid parameter: {key}'}), 400
    if not _ensure_known_pairs():
        return jsonify({'message': 'metadata unavailable'}), 503
    lang = request.args.get('language')
    ver = request.args.get('version')
    if lang and ver and (lang, ver) not in _KNOWN_DATASETS['pairs']:
        return jsonify({'message': 'dataset not found for the requested language/version'}), 404
    langs_raw = request.args.get('languages')
    vers_raw = request.args.get('versions')
    if langs_raw and vers_raw:
        for pair_lang, pair_ver in zip(langs_raw.split(','), vers_raw.split(',')):
            pair_lang, pair_ver = pair_lang.strip(), pair_ver.strip()
            if pair_lang and pair_ver and (pair_lang, pair_ver) not in _KNOWN_DATASETS['pairs']:
                return jsonify({'message': 'dataset not found for the requested language/version'}), 404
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
    version_replaced = version.replace('.', '_')
    table_name = f"{language}_{version_replaced}"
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

def search_across_tables_paginated(data, lang_version_tables, page, per_page):
    all_results = []
    total = 0
    for language, version, table_name in lang_version_tables:
        query = text(f"""
            SELECT id, name, data, path, MATCH (data) AGAINST (:data IN NATURAL LANGUAGE MODE) AS score
            FROM {table_name}
            WHERE MATCH (data) AGAINST (:data IN NATURAL LANGUAGE MODE)
            ORDER BY score DESC
            LIMIT :limit OFFSET :offset
        """)
        # 计算分页参数
        limit = per_page
        offset = (page - 1) * per_page
        query_results = db.session.execute(query, {'data': data, 'limit': limit, 'offset': offset}).fetchall()
      
        # 为每个结果添加语言和版本信息
        for result in query_results:
            all_results.append({
                'id': result[0],
                'name': result[1],
                'data': result[2],
                'path': result[3],
                'score': result[4],
                'language': language,
                'version': version
            })
      
        # 更新总数，假设每个表的数据量相同，这里简化处理
        if total == 0:
            total_query = text(f"""
                SELECT COUNT(*)
                FROM {table_name}
                WHERE MATCH (data) AGAINST (:data IN NATURAL LANGUAGE MODE)
            """)
            total_result = db.session.execute(total_query, {'data': data}).fetchone()
            total = total_result[0]

    db.session.close()

    # 不需要再次排序，因为每个查询已经按score降序排序
    return all_results, total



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
    total_count = 0
    queries = []
    print(datetime.datetime.now())
    # 使用 FULLTEXT(ngram) 索引搜索，避免 LIKE '%...%' 全表扫描；关键词<2字节退化为 LIKE
    use_fts = len(data.strip()) >= 2

    def _count(table_name):
        if use_fts:
            return db.session.execute(
                text(f"SELECT COUNT(*) FROM {table_name} WHERE MATCH(data) AGAINST (:d IN NATURAL LANGUAGE MODE)"),
                {'d': data}).scalar()
        t = Data(table_name)
        return db.session.execute(select(func.count()).select_from(t).where(t.data.like(f"%{data}%"))).scalar()

    def _select(table_name, limit, offset):
        if use_fts:
            return db.session.execute(
                text(f"SELECT id, name, data, path FROM {table_name} WHERE MATCH(data) AGAINST (:d IN NATURAL LANGUAGE MODE) "
                     f"ORDER BY MATCH(data) AGAINST (:d IN NATURAL LANGUAGE MODE) DESC LIMIT :lim OFFSET :off"),
                {'d': data, 'lim': limit, 'off': offset}).fetchall()
        t = Data(table_name)
        stmt = select(t.id, t.name, t.data, t.path).where(t.data.like(f"%{data}%")).limit(limit).offset(offset)
        return db.session.execute(stmt).fetchall()

    # 首先计算总记录数（逐表，使用 FULLTEXT 索引）
    for language, version, table_name in lang_version_tables:
        total_count += _count(table_name)

    # 确定从哪个表格开始查询和跳过多少条记录
    items_to_skip = (page - 1) * per_page
    items_collected = 0

    for language, version, table_name in lang_version_tables:
        if items_collected >= per_page:
            break  # 已收集到足够的条目

        if items_to_skip > 0:
            # 计算当前表格的记录数
            table_count = _count(table_name)
            if items_to_skip >= table_count:
                # 如果需要跳过的条目数大于当前表格的记录数，则跳过这个表格
                items_to_skip -= table_count
                continue
            else:
                # 调整查询以跳过部分记录
                query_results = _select(table_name, per_page - items_collected, items_to_skip)
                items_to_skip = 0  # 重置跳过的条目数，因为已经开始收集数据
        else:
            query_results = _select(table_name, per_page - items_collected, 0)

        for result in query_results:
            queries.append({
                'id': result.id,
                'name': result.name,
                'data': result.data,
                'path': result.path,
                'language': language,
                'version': version
            })
            items_collected += 1
            if items_collected >= per_page:
                break  # 已收集到足够的条目

    pagination_info = {
        'total': total_count,
        'page': page,
        'per_page': per_page
    }
    print(datetime.datetime.now())
    return {
        'data': queries,
        'pagination': pagination_info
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
    total_count = 0
    queries = []
    print(datetime.datetime.now())
    # 使用 FULLTEXT(ngram) 索引做精确短语匹配，避免 data==... 全表扫描；<2字节退化为等值
    use_fts = len(data.strip()) >= 2
    phrase = '"' + data.strip().replace('"', '\\"') + '"'

    def _count(table_name):
        if use_fts:
            return db.session.execute(
                text(f"SELECT COUNT(*) FROM {table_name} WHERE MATCH(data) AGAINST (:d IN BOOLEAN MODE)"),
                {'d': phrase}).scalar()
        t = Data(table_name)
        return db.session.execute(select(func.count()).select_from(t).where(t.data == data)).scalar()

    def _select(table_name, limit, offset):
        if use_fts:
            return db.session.execute(
                text(f"SELECT id, name, data, path FROM {table_name} WHERE MATCH(data) AGAINST (:d IN BOOLEAN MODE) "
                     f"LIMIT :lim OFFSET :off"),
                {'d': phrase, 'lim': limit, 'off': offset}).fetchall()
        t = Data(table_name)
        stmt = select(t.id, t.name, t.data, t.path).where(t.data == data).limit(limit).offset(offset)
        return db.session.execute(stmt).fetchall()

    # 首先计算总记录数（逐表，使用 FULLTEXT 索引）
    for language, version, table_name in lang_version_tables:
        total_count += _count(table_name)

    # 确定从哪个表格开始查询和跳过多少条记录
    items_to_skip = (page - 1) * per_page
    items_collected = 0

    for language, version, table_name in lang_version_tables:
        if items_collected >= per_page:
            break  # 已收集到足够的条目

        if items_to_skip > 0:
            # 计算当前表格的记录数
            table_count = _count(table_name)
            if items_to_skip >= table_count:
                # 如果需要跳过的条目数大于当前表格的记录数，则跳过这个表格
                items_to_skip -= table_count
                continue
            else:
                # 调整查询以跳过部分记录
                query_results = _select(table_name, per_page - items_collected, items_to_skip)
                items_to_skip = 0  # 重置跳过的条目数，因为已经开始收集数据
        else:
            query_results = _select(table_name, per_page - items_collected, 0)

        for result in query_results:
            queries.append({
                'id': result.id,
                'name': result.name,
                'data': result.data,
                'path': result.path,
                'language': language,
                'version': version
            })
            items_collected += 1
            if items_collected >= per_page:
                break  # 已收集到足够的条目

    pagination_info = {
        'total': total_count,
        'page': page,
        'per_page': per_page
    }
    print(datetime.datetime.now())
    return {
        'data': queries,
        'pagination': pagination_info
    }
   
def strict_exact_search_across_tables(data, lang_version_tables, page=1, per_page=10):
    # 严格等值：WHERE CRC32(data)=CRC32(:d) AND data=:d
    # 用 idx_crc 函数索引快速缩小到 CRC32 相同的少量行，再用 data=:d 精查，避免全表扫描。
    total_count = 0
    queries = []
    if not data.strip():
        return {'data': [], 'pagination': {'total': 0, 'page': page, 'per_page': per_page}}
    for language, version, table_name in lang_version_tables:
        total_count += db.session.execute(
            text(f"SELECT COUNT(*) FROM {table_name} WHERE CRC32(data)=CRC32(:d) AND data=:d"),
            {'d': data}).scalar()

    items_to_skip = (page - 1) * per_page
    items_collected = 0
    for language, version, table_name in lang_version_tables:
        if items_collected >= per_page:
            break
        if items_to_skip > 0:
            stmt = text(f"SELECT id, name, data, path FROM {table_name} WHERE CRC32(data)=CRC32(:d) AND data=:d "
                        f"ORDER BY id, path LIMIT :lim OFFSET :off")
            rows = db.session.execute(stmt, {'d': data, 'lim': per_page - items_collected, 'off': items_to_skip}).fetchall()
            items_to_skip = 0
        else:
            stmt = text(f"SELECT id, name, data, path FROM {table_name} WHERE CRC32(data)=CRC32(:d) AND data=:d "
                        f"ORDER BY id, path LIMIT :lim")
            rows = db.session.execute(stmt, {'d': data, 'lim': per_page - items_collected}).fetchall()

        for r in rows:
            queries.append({'id': r.id, 'name': r.name, 'data': r.data, 'path': r.path, 'language': language, 'version': version})
            items_collected += 1
            if items_collected >= per_page:
                break

    return {'data': queries, 'pagination': {'total': total_count, 'page': page, 'per_page': per_page}}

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
            nearrange = args['near_range'] if args['near_range'] else near_range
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
    app.run(debug=True)

