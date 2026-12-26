# 离线持续集成（GitHub Actions）

`.github/workflows/quality.yml` 为 2.0 分支提供最小权限的离线质量门禁：在 PR 与推送到 `2.0` 时执行前端类型检查、临时目录生产构建与合成数据 Python 回归。

工作流只做质量检查：**不部署、不上传构建产物、不使用密钥、不申请写权限、不读取生产配置、不需要游戏数据或本机特殊路径、不连接数据库或线上服务**；测试本身不发起外网请求。前端依赖由受版本控制的 `frontend/package-lock.json` 固定并从官方 `registry.npmjs.org` 安装；Python 运行时依赖由 `apis/requirements.txt` 精确固定，开发环境由 `apis/requirements-dev.txt` 安装。

## 触发与权限

| 项目 | 配置 |
| --- | --- |
| 触发 | `pull_request`（所有 PR，不限目标分支，默认 opened / synchronize / reopened）；`push` 仅 `2.0` 分支。不因 push 到 `main` 或其他分支、标签、定时任务或手动触发而运行 |
| 权限 | 顶层 `permissions: contents: read`，无其他权限；未使用 `pull_request_target`、`secrets`、`environment`、写回仓库或发布步骤 |
| 凭据 | `actions/checkout` 设置 `persist-credentials: false`，避免令牌留在 `.git/config` |
| 并发 | 同一 `github.ref` 的新运行取消旧运行（`cancel-in-progress: true`）；PR 与 `2.0` 推送属于不同 ref，各自独立运行 |
| 环境 | `ubuntu-latest`；Python 3.11；Node.js 24；`timeout-minutes: 20` |

工作流随提交由 GitHub Actions 自动发现，无需创建 secret、environment 或仓库变量；如需强制门禁，由仓库管理员在分支保护中将检查名 `Quality / 离线质量检查` 设为 required（不属于工作流权限范围）。

## 工作流步骤

单个 `quality` job 顺序执行（任一步失败即失败）：

| 步骤 | 命令 / 动作 | 说明 |
| --- | --- | --- |
| 检出 | `actions/checkout@v4`（`persist-credentials: false`） | 浅克隆干净工作树；不保留写凭据 |
| 环境 | `actions/setup-python@v5`（3.11）；`actions/setup-node@v4`（`node-version: "24"`、`cache: npm`、`cache-dependency-path: frontend/package-lock.json`） | Node 24 自带 npm 11，与 `lockfileVersion: 3` 兼容；npm 缓存按已跟踪的 lockfile 哈希 |
| 前端依赖 | `npm ci --no-audit --no-fund`（`frontend/`） | 严格按 `package-lock.json` 重装；lock 与 `package.json` 不一致会直接失败；不执行 `npm install`，不改写 lock |
| 类型检查 | `npm run typecheck`（`vue-tsc --noEmit`） | 不放宽 `tsconfig.json` 或关闭类型 |
| 临时构建 | `npm run build -- --outDir "$RUNNER_TEMP/frontend-dist" --emptyOutDir`（`frontend/`） | 构建到 runner 临时目录，不写仓库 `dist`、不上传；随后断言 `index.html`、`log.html`、`assets/` 存在 |
| Python 依赖 | `python -m pip install --disable-pip-version-check -r apis/requirements-dev.txt` + `python -m pip check` | 使用仓库既有开发依赖清单；不创建 `apis/config.txt` |
| 剧情组件回归 | `PYTHONPATH=scripts python -m unittest discover -s scripts -p 'test_*.py' -v` | 自动发现 `scripts/test_*.py`（当前 6 个文件），运行发布编排、导出、译文、选项包、旧版导入、任务前置包的合成数据测试 |
| 检索与旧接口回归 | `python -m unittest apis/test_story_search.py -v`、`python -m pytest apis/test_api_units.py -q` | SQLite 合成包 + Flask 测试客户端；旧接口用临时配置与 mock，不连 MySQL |

构建不注入 `VITE_BACKEND_URL`、`VITE_STORY_API` 等变量，只做编译期打包，不访问生产地址。CI 不执行浏览器测试、真实数据校验、真实发布根上的发布/激活/回滚或任何部署命令。

当前 npm 11 在干净安装时会对既有 `.npmrc` 的 `shamefully-hoist` / `strict-peer-dependencies` 及 `@parcel/watcher`、`esbuild` 的 install-script 给出非致命警告；实测退出码为 0，`esbuild` 的 `linux-x64` 二进制由 lock 中的可选依赖提供，类型检查与生产构建均通过。不要为消除这些警告而改回 `npm install` 或忽略 lock。

## 合成数据 Python 回归范围

当前工作树快照（HEAD `28ee3af` 加本轮待合并改动，2026-12-26 导出）实测共 **187 项：186 通过、1 项按设计跳过**：

| 测试文件 | 用例数 | 运行依赖 | 覆盖内容 |
| --- | ---: | --- | --- |
| `scripts/test_story_release.py` | 22 | 含 Flask 的 Python | 发布编排 `build/verify/status/activate/rollback/repair`、失败隔离、历史 URL、同 release 多可选包、旧布局升级、普通文件保护、故障注入、选项包共存/回滚，以及前置包命名/校验/共存/失败隔离/修复 |
| `scripts/test_story_export.py` | 22 | 标准库 | 剧情静态包契约、指纹/版本校验、幂等、回滚保留、损坏拒绝与修复、JS 注入/畸形 QRD 拒绝、CLI |
| `scripts/test_story_translations.py` | 13 | 标准库 | 译文包导出、单语保留、缺译/空白/零证据拒绝、内容匹配、锁与替换失败恢复、CLI |
| `scripts/test_story_choices.py` | 7 | 标准库 | 显式 YesNo/Menu 选项解析、CSV 键与题干验证、歧义/重复拒绝、空包合法、`verify` 篡改拒绝、CLI |
| `scripts/test_story_prerequisites.py` | 5 | 标准库 | 任务前置包契约与未知语义、join/lock 与 malformed 边界、导出幂等与输出保护、`verify` 篡改/子集拒绝、CLI 与错误路径（详见 `docs/story-prerequisites.md`） |
| `scripts/test_import_version.py` | 35（跳过 1） | 标准库 | 旧版搜索导入的预检、校验、重复/半成品防护、失败恢复；唯一真实数据预检在无 `../ffxiv-datamining-mixed/chs` 时跳过 |
| `apis/test_story_search.py` | 40 | Flask 3.0.3 / Werkzeug 3.0.3 | 索引构建与校验、短词/角色/章节/分页、指针切换竞态与损坏输入、角色档案、角色按任务出场聚合与排序、完成限定 POST |
| `apis/test_api_units.py` | 43 | pytest + `requirements.txt` 依赖 | 旧接口入口护栏、分页 SQL 构建、内存兜底合并；临时配置把 DB 指向 `127.0.0.1:1` 且 mock 数据库访问，不建立连接 |

说明：

- 所有测试只用 `tempfile` 临时目录与合成 JSON/CSV/SQLite 数据，不引用真实发布根、游戏数据、`apis/config.txt`、`scripts/config.txt` 或固定本机路径；干净 checkout 中直接通过。
- `test_story_release.py` 会以 `sys.executable` 运行 `apis/story_search.py` 等子进程，因此需要能 `import flask, sqlite3` 的解释器；CI 直接使用已安装 `requirements-dev.txt` 的同一 Python，无需 `apis/.venv`，也无需设置 `FFXIV_STORY_PYTHON`。
- `test_import_version.py` 中的真实数据预检用 `unittest.skipUnless` 探测同级 `ffxiv-datamining-mixed/chs` 是否存在，在 CI 的干净 checkout 中必然跳过；这是无游戏数据依赖的预期行为，不要为此下载游戏数据。
- `scripts/` 侧用 `unittest discover -p 'test_*.py'` 自动发现：新增离线脚本测试按 `test_*.py` 命名即可纳入；若测试依赖真实数据，请用 `skipUnless` 等保护（参考 `test_import_version.py`），避免破坏无数据的 CI。`apis/` 侧为显式清单（`test_story_search.py` 用 unittest，`test_api_units.py` 用 pytest），新增 API 测试需加入工作流；需要 MySQL、浏览器或外网的检查不要加入本工作流。
- 用例数随代码变化；改动测试后以 CI/本地实际输出为准并同步更新本表。

### 有意不在 CI 运行

- `frontend/tests/story-e2e.mjs`：真实浏览器回归（Playwright + 本机 Chromium + 真实发布根/索引/选项包，三轮共 991 项，四轮新增测试亦同）保留为本地/预发布验收，入口见 [`docs/2.0.md` §8.3](2.0.md)。
- 真实数据导出/`verify`/译文/选项包/前置包与真实发布根编排（[`docs/2.0.md` §8.2](2.0.md)）、MySQL 导入与旧接口真实联调（[`docs/search-import.md`](search-import.md)）、旧接口 HTTP 冒烟脚本 `apis/apitest.py`、需要 `config.txt` 的 `scripts/load.py`：依赖真实数据、数据库或运行中的服务，不在本离线门禁范围内。
- 部署、线上/预发布验证、产物发布：本工作流不涉及，也没有任何写权限或密钥。

## 依赖版本与 lock 核查

核查时间 2026-12-26，HEAD `28ee3af` 加当前工作树快照。本轮变更只涉及前端 lock 可跟踪化、`.gitignore` 精确移除忽略项、工作流切 `npm ci`/启用 npm 缓存与本文档；**未修改 `package.json`、任一依赖版本或 lock 内容**。

### 前端

- **lock 解除忽略并原样纳入版本控制**：`frontend/package-lock.json` 原是被 `frontend/.gitignore` 忽略的本机文件；本轮把 `.gitignore` 中 `package-lock.json` 一行移除，同时保留 `yarn.lock`、`pnpm-lock.yaml` 忽略（注释改为 `# other package managers' lockfiles`）。文件内容逐字节未动：200,341 字节，SHA-256 `68c3ceea50b9e6828d959306588eb0b41d8750f7fa1bee933bb9b62b09fbb7fd`，`lockfileVersion: 3`；`git check-ignore` 不再命中，提交时需连同本变更一起加入 Git（当前 `git status` 显示为 `?? frontend/package-lock.json`）。
- **与声明一致**：lock 根 `dependencies`/`devDependencies` 与 `package.json` 的 17 个直接依赖名称、版本范围逐项完全一致；`name`/`version` 一致。`package.json` 仍使用 `^` 范围，精确版本由 lock 固定；当前直接安装版本：`vue 3.5.42`、`vue-router 4.6.4`、`vue-i18n 9.14.5`、`element-plus 2.14.5`、`axios 1.20.0`、`js-cookie 3.0.8`、`vite 5.4.21`、`@vitejs/plugin-vue 5.2.4`、`typescript 5.9.3`、`vue-tsc 2.2.12`、`sass 1.104.0`、`unocss 0.58.9`、`unplugin-vue-components 0.26.0`、`vite-ssg 0.23.8`、`@iconify-json/ep 1.2.4`、`@types/node 20.19.43`、`@types/js-cookie 3.0.6`。
- **完整性与来源**：414 个包条目全部带 `resolved`（均为 `https://registry.npmjs.org/...`）与 `sha512` integrity，无缺失；扫描 `_auth`/token/password/secret/credential、本机绝对路径与 `file:` URL、npmmirror/huaweicloud/cnpm/localhost/内网地址、`git+`/`http://` 均 0 命中，无凭据或私有路径。
- **干净安装可复现受测依赖**：在独立临时副本（不含 `node_modules`）中仅从官方源执行 `npm ci --no-audit --no-fund --registry=https://registry.npmjs.org`，19s 安装 356 个包；HTTP 日志中的 356 次 tarball GET 全部指向 `registry.npmjs.org`（日志中唯一的其他 URL 是 `vue-i18n` 弃用提示文本，不是请求）；安装前后 lock 的 SHA-256 不变；`npm ls --all` 为 0 problems。
- **与既有受测依赖一致**：干净安装树中 356 个适用条目版本与 lock 0 不一致，且与变更前仓库既有 `node_modules`（此前本地类型检查/构建/浏览器测试使用的安装树）0 不一致；其余 58 个未安装条目均为非 `linux-x64` 平台的可选二进制包（`@esbuild/*`、`@rollup/rollup-*`、`@parcel/watcher-*`、`fsevents`），属正常现象。
- **干净验证结果**（Node.js 24.22.3 / npm 11.19.1，与 workflow 的 Node 24 一致）：`npm ci` 19s 成功；`npm run typecheck` 9s 通过；`npm run build -- --outDir <临时目录> --emptyOutDir` 28s 通过，产物约 1.1 MB，`index.html`、`log.html`、`assets/` 均存在，未在仓库内生成 `dist/`；快照中 82 个文件（含全部源码与 lock）在安装、类型检查、构建与测试前后 SHA-256 完全一致。
- **后续维护**：升级前端依赖时同时更新 `package.json` 与 `package-lock.json` 并一起提交；CI 的 `npm ci` 会在两者不一致时失败；不要把 `package-lock.json` 再加回 `.gitignore`。若移动 `package.json`/lock 路径，需同步更新 workflow 的 `working-directory` 与 `cache-dependency-path`。

### Python

- `apis/requirements.txt`：35 个运行时包全部用 `==` 精确锁定（Flask 3.0.3、Werkzeug 3.0.3、Jinja2 3.1.4、SQLAlchemy 2.0.31、pandas 2.2.2、numpy 2.0.0 等）；本轮未改动。
- `apis/requirements.lock`：生产 venv `pip freeze` 复现清单（36 个固定包，另含注释头）；与 `requirements.txt` 相比仅多 `packaging==24.2`，其余 35 个版本完全一致。
- `apis/requirements-dev.txt`：`-r requirements.txt` + `pytest>=8,<9`；`pytest` 是唯一未精确固定的直接开发依赖，CI 会解析最新 8.x。
- 工作流安装 `apis/requirements-dev.txt` 后执行 `pip check`。运行时版本由 `requirements.txt` 固定；`packaging` 未列入 `requirements.txt`，由 gunicorn/pytest 作为传递依赖带入（lock 中的生产固定值为 24.2；本地离线模拟使用 26.4，`pip check` 通过）。
- 本地离线验证（当前快照，无外网/无数据库/无真实数据）：在按 `requirements.txt` 固定版本（`packaging 26.4`，另含 pytest 8.4.2 及测试依赖）的环境运行全部 8 个测试文件——脚本侧 `discover` 104 项（1 跳过）、`apis/test_story_search.py` 40 项、`apis/test_api_units.py` 43 项，合计 187 项（186 通过、1 跳过）。另在全新 venv 中从本地 wheel 离线安装 `requirements.txt` 的 35 个固定版本，`pip check` 通过。
- 未做 hash 锁定（requirements 文件不含 `--require-hashes`）；如后续需要更严格的供应链保障，可另行增加 hash 校验。

### GitHub Actions 版本与兼容性

- 动作引用：`actions/checkout@v4`、`actions/setup-python@v5`、`actions/setup-node@v4`，均为官方主版本标签而非 commit SHA；本轮未升级主版本。
- 本轮网络权限仅允许在临时副本访问官方 npm registry，未访问 GitHub/marketplace；因此对动作版本做的是输入兼容性核查与本地运行时验证，未在线核验远端标签或是否有更新主版本：
  - `actions/checkout@v4`：支持 `persist-credentials: false`，与本工作流浅克隆用法兼容。
  - `actions/setup-node@v4`：支持 `node-version: "24"`、`cache: npm`、`cache-dependency-path`；缓存键基于已跟踪的 `frontend/package-lock.json`。本地以同版本 Node.js 24.22.3 / npm 11.19.1 实测 `npm ci`、类型检查与生产构建通过。
  - `actions/setup-python@v5`：支持 `python-version: "3.11"`；`ubuntu-latest`（x86_64）与 lock 中的 `linux-x64` 可选依赖、cp311 wheel 匹配。
  - 结论：现有主版本与 Node 24 / npm 11 / `lockfileVersion: 3` / npm 缓存输入兼容，无需因本次改动升级；首次在 GitHub runner 触发时仍应查看日志确认缓存恢复与包下载成功。
- 加速与加固：已启用 setup-node 的 npm 缓存；未启用 setup-python 缓存（非必需，保持步骤简单）。若后续需要 SHA 固定的供应链策略，可在可联网环境将三个 action 固定到对应 commit SHA 并评估升级到当时主版本，同时配置 Dependabot；这不影响当前只读权限模型。

## 本地复跑与干净验证

在可访问 PyPI / npm 的普通开发机上复跑工作流等价命令：

```bash
# 仓库根
python3 -m venv .venv-ci
.venv-ci/bin/python -m pip install -r apis/requirements-dev.txt
.venv-ci/bin/python -m pip check

PYTHONPATH=scripts .venv-ci/bin/python -m unittest discover -s scripts -p 'test_*.py' -v
.venv-ci/bin/python -m unittest apis/test_story_search.py -v
.venv-ci/bin/python -m pytest apis/test_api_units.py -q

# 前端（先 cd frontend）
npm ci --no-audit --no-fund
npm run typecheck
export RUNNER_TEMP="$(mktemp -d)"
npm run build -- --outDir "$RUNNER_TEMP/frontend-dist" --emptyOutDir
test -f "$RUNNER_TEMP/frontend-dist/index.html"
test -f "$RUNNER_TEMP/frontend-dist/log.html"
```

本轮干净副本验证记录：

1. **快照**：用 `git ls-files -z -co --exclude-standard` 把当前工作树（含已跟踪修改、新增源码/测试、`package-lock.json` 与工作流/文档）导出到独立临时目录，共 82 个文件；不含 `.git`、`node_modules`、`dist`、`.venv`、`__pycache__`、`config.txt` 或真实数据目录。之后仅在该副本内执行安装/构建/测试，未运行仓库内 npm 或改动仓库 `node_modules`。
2. **前端（唯一联网步骤，仅官方 npm registry）**：副本内 `npm ci --no-audit --no-fund --registry=https://registry.npmjs.org` 成功安装 356 包，依赖拉取全部来自 `registry.npmjs.org`；随后离线执行 `npm run typecheck` 与临时目录生产构建，均通过，未写仓库 `dist`；副本 82 个文件 SHA-256 前后一致。
3. **Python（离线）**：在副本中用本地固定版本环境执行 `unittest discover -s scripts -p 'test_*.py' -v` → 104 项 OK（1 跳过，约 3.5 分钟）；`unittest apis/test_story_search.py -v` → 40 项 OK；`pytest apis/test_api_units.py -q` → 43 passed。均为临时目录/合成数据，无外网、无数据库。
4. **未在本地执行的部分**：真实 GitHub Actions runner 运行、action 缓存服务与 Actions 自身下载（受本轮网络范围限制）；真实浏览器 E2E、真实数据发布与 MySQL 联调仍按上文留在本地/预发布流程。若本地 npm 配置指向镜像，可在命令中加 `--registry=https://registry.npmjs.org` 使拉取源与 lock 记录一致。

## 维护约定

- 工作流保持单一 `quality` 检查、只读权限、无 secrets、无部署/发布步骤；不要改为 `pull_request_target`，不要在 PR 触发的步骤中引用密钥或生产配置。
- 新增 `scripts/test_*.py` 离线测试会被自动发现，请在本文档更新用例数与范围；需要真实数据的脚本测试用 `skipUnless` 保护。新增 `apis/` 测试时把它加入 `quality.yml`；需要真实数据、MySQL、浏览器或外网的测试留在本地/预发布流程。
- 前端 lock 已跟踪：升级依赖时同步更新 `package.json` 与 `package-lock.json` 并一起提交，保持 CI 的 `npm ci` 与 `cache-dependency-path` 一致，不要重新忽略 lock；Python 如新增浮动依赖或固定 `pytest` 版本，同步更新 `requirements-dev.txt` 与本文档。
- 升级 CI 的 Python/Node 版本或 Actions 主版本时，在本地按上式在干净副本复跑，并更新「依赖版本与 lock 核查」及兼容性记录。
