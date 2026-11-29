# FFXIV Text Search backend — gunicorn 配置（纳入版本控制）
#
# 设计说明（2026-11-30）：
#   旧做法是把生产机上的 /home/lighthouse/ffxivtext/gunicorn.conf.py 直接
#   放在仓库外 / 或只提交一个 example。example 的问题是会漂移（部署用的不是
#   仓库里那份，无法 review、无语法检查）；直接提交“本体”的问题是把某台机器
#   的路径写死。折中方案：仓库里这一份 gunicorn.conf.py **完全由环境变量驱动**，
#   所有值都有安全默认；生产在 start_servers.sh / systemd 里 export 需要的变量即可。
#   这样：仓库里只有一份、可 review、可 lint；换机器不需要改文件。
#
# 生产（/home/lighthouse/ffxivtext）建议在启动脚本中设置：
#   export FFXIV_ACCESS_LOG=/home/lighthouse/ffxivtext/gunicorn-access.log
#   export FFXIV_ERROR_LOG=/home/lighthouse/ffxivtext/gunicorn-error.log
# 其余参数默认值即当前生产值，无需设置。
#
# 本地开发：直接 `gunicorn -c gunicorn.conf.py app:app`，默认监听 127.0.0.1:5051，
# 日志走 stderr（不写文件）。
import os

_DEFAULT_PROD_DIR = "/home/lighthouse/ffxivtext"


def _env_str(name, default):
    value = os.environ.get(name)
    return value if value else default


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


# 仅当生产目录存在时，默认把访问日志写到该目录；否则走 stderr。
_default_access_log = (
    os.path.join(_DEFAULT_PROD_DIR, "gunicorn-access.log")
    if os.path.isdir(_DEFAULT_PROD_DIR)
    else "-"
)

bind = _env_str("FFXIV_BIND", "127.0.0.1:5051")
workers = _env_int("FFXIV_WORKERS", 2)
worker_class = _env_str("FFXIV_WORKER_CLASS", "gthread")
threads = _env_int("FFXIV_THREADS", 4)
timeout = _env_int("FFXIV_TIMEOUT", 35)
graceful_timeout = _env_int("FFXIV_GRACEFUL_TIMEOUT", 30)
keepalive = _env_int("FFXIV_KEEPALIVE", 2)
max_requests = _env_int("FFXIV_MAX_REQUESTS", 2000)
max_requests_jitter = _env_int("FFXIV_MAX_REQUESTS_JITTER", 200)

accesslog = _env_str("FFXIV_ACCESS_LOG", _default_access_log)
access_log_format = '%(h)s %(t)s "%(r)s" %(s)s %(b)s time=%(L)s pid=%(p)s'
errorlog = _env_str("FFXIV_ERROR_LOG", "-")

# 说明：gthread worker 每 ≤1s 与 master 心跳，timeout 不再是“请求级超时”；
# 请求级超时由 nginx proxy_read_timeout 与连接 read_timeout 共同兜底。
