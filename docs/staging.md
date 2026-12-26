# 隔离预发布演练（staging）

> 2.0 候选发布的本机离线预发布方案：用**当前工作树快照** + 临时前端构建 + 独立回环 gunicorn + 同源静态/反代 edge，在**私有发布根副本**上演练缓存头、历史/规范 URL 切换回滚、新增接口、深链与有限并发。
>
> 全程不连接生产/外网/旧数据库，不读取生产凭据或配置，不改系统配置，不写仓库；只清理带所有权标记的自建临时工作目录，不删除源发布根或仓库。
>
> **本次实测**（2026-12-26，Asia/Shanghai）：当前工作树（HEAD `28ee3af`，含并行未提交改动）副本 + 只读源 `/tmp/ffxiv-v2-release-iter3`，**157/157 检查通过**（67.7s），服务关闭且端口释放。产物在 `/tmp/ffxiv-v2-staging-iter3/`：`report.json`、`report.md`、`shots/*.png`、`run/`；控制台记录 `/tmp/ffxiv-staging-iter3-run.log`。

---

## 1. 范围

本演练覆盖（工具：`tools/staging/`）：

- **同源路由与缓存头**：HTML、带哈希资源、`/story/**`（含 `prerequisites/`）、`/api/story/**`、缺失资源、路径穿越与旧后端隔离；
- **规范 URL 切换/回滚**：在私有副本上 `activate` 到纯剧情 build、`rollback` 回完整 build——`/story/prerequisites/<release>.json` 与译文/选项规范 URL 是否随当前 build 在 200/no-cache 与 404 间切换、回滚后字节是否恢复；`/story/<release>/...`、`manifest`、API 与 PID 是否稳定；
- **新增角色出场接口**：`GET/POST /api/story/appearances` 的排序、行数/首句、章节与分页、未知/占位、错误矩阵、空集、全 5,215 IDs 与 GET 等价；
- **既有接口回归**：`/api/story/search`、`/api/story/characters`、限定 POST、`/api/story/health`、CORS/缓存头；
- **深链**：HTTP 同源资源链（manifest → catalog → quest → choices → translations → prerequisites）+ 可选真实 Chromium 冒烟（正常深链、限定未完成 gate、限定已完成可读）；
- **有限并发**：8 并发 × 24 = 192 条稳态混合请求（覆盖新接口与既有静态/API）；
- **收尾**：关闭 edge/gunicorn、确认端口关闭、校验源发布根指纹不变、仅清理工具自建工作目录。

**不在本轮**：真实生产反代/TLS/DNS/部署、MySQL 旧后端与 `/compare`、完整浏览器回归（991 项）、容量压测、多 release 历史 URL（详见 [§7](#7-未覆盖的真实生产差异与限制)）。

---

## 2. 工具与安全约束（`tools/staging/`）

| 文件 | 作用 |
| --- | --- |
| `rehearse.py` | 编排器：当前工作树快照 → 临时前端构建 → 私有副本 → 回环 gunicorn/edge → 全部检查 → 报告；退出码 0/1 |
| `edge.py` | Python 标准库同源 edge：静态路由 + 仅 `/api/story/*` 反向代理；**固定绑定 `127.0.0.1`，不提供 host 参数** |
| `browser_smoke.mjs` | 可选 Playwright + Chromium 深链冒烟；不硬编码 Playwright/Chromium 路径，未找到依赖时退出码 3（可由调用方跳过） |
| `test_safety.py` | 离线安全单测（10 项）：工作目录所有权/清理边界、副本切换守卫、edge 缓存策略、工作树快照范围 |

安全约束与实现：

- **无硬编码本机路径**：脚本不含 `/tmp/...`、`/vol...`、预置 venv、Playwright/Chromium 绝对路径；仓库根由脚本位置推导；`--release-root` 必填；解释器/Node/浏览器由参数或 `STAGING_*` 环境变量提供。离线环境不会自动安装任何依赖。
- **必须复制后才切换**：`--release-root` 仅作为只读源复制到 `<work>/release-root`；每次调用 `story_release.py`（含 verify/status/activate/rollback）前执行 `assert_copy_switch_safe()`：要求目标在私有工作目录内、与源根不重叠、副本的 `current` 与 `story` 符号链接都解析在副本内且不指向源根。`activate/rollback` 只传 `--root <work>/release-root`；源发布根在演练前后做内容+符号链接指纹比对。
- **仅清理自建临时目录**：工作目录必须由工具创建或带所有权标记 `.ffxiv-staging-owned`（值 `ffxiv-staging-owned-v1`）；未标记的非空目录、仓库、源发布根、家目录、系统临时目录根及其祖先/后代一律拒绝。成功且未 `--keep-work-dir` 时才删除**整个自建工作目录**；失败或 `--keep-work-dir` 保留。清理前校验标记与目录项只含已知自建条目，发现未知文件则拒绝删除并保留；不触碰任何兄弟路径、源根或仓库。单测覆盖伪造标记、未知文件、受保护路径、复用清理、副本守卫。
- **限回环**：gunicorn 固定 `--bind 127.0.0.1:<空闲端口>`；`edge.py` 固定 `127.0.0.1`；HTTP 客户端用 `http.client` 直连回环、不走环境代理；edge 仅把 `/api/story/*` 转发到固定回环 WSGI，其余 `/api/*` 与 `/__staging/*` 返回 503 `legacy_disabled`；浏览器拦截并中止所有非 staging origin 请求。不连 MySQL/旧后端/生产/外网。
- **不写仓库/不改系统**：工作树仅用 `git ls-files -co --exclude-standard -z` 读取并复制到私有 `src/`（不含 `.git`、`node_modules`、`dist`）；`node_modules` 只读符号链接复用；Vite `--outDir <work>/dist`；构建前后核对仓库受保护产物哈希。不执行 nginx/systemd/iptables/包安装/权限配置。
- **当前工作树快照**：包含已跟踪与未跟踪但未忽略的当前文件（即把未提交并行改动一并带入副本），`git ls-files` 之外的忽略文件（`frontend/dist`、`node_modules`、`__pycache__`）不进入快照；读取的文件权限在副本中规范化为 `0644/0755`（源仓库存在对当前用户可读但复制后不可读的 `000` 文件）。

运行安全单测：

```bash
cd FFXIV-Text-Search-Engine
python3 -m unittest tools/staging/test_safety.py -v   # Ran 10 tests ... OK
```

---

## 3. 本次环境与运行方式

前置条件（全部离线）：

1. git 工作树（当前候选分支，含本轮未提交改动）；Node ≥ 20 与仓库已有 `frontend/node_modules`（本地 Vite/插件，`tools/staging` 不会 `npm install`）；
2. 一个同时含 Flask、Werkzeug、gunicorn 的本地 Python（`--python` 或当前解释器；仓库 `apis/.venv` 未安装 gunicorn，本次使用本地预置 venv，未联网安装）；
3. 只读发布根：一个 release 同时保留“完整（译文+选项+前置）”与“纯剧情”两个 build，且 `current=完整`、`previous=纯剧情`（本次 `/tmp/ffxiv-v2-release-iter3`）；
4. 可选：Playwright 模块与 Chromium（`STAGING_PLAYWRIGHT_MODULE` / `STAGING_CHROMIUM_PATH`；也可用 `--skip-browser` 跳过；`--require-browser` 强制要求）。

本次实跑命令（实际使用的环境路径仅作为运行记录，不是脚本默认值）：

```bash
cd FFXIV-Text-Search-Engine
STAGING_PLAYWRIGHT_MODULE=/tmp/pw/node_modules/playwright \
STAGING_CHROMIUM_PATH=/vol1/@appshare/Harness/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome \
/tmp/ffxiv-baseline-venv-1411357/bin/python tools/staging/rehearse.py \
  --release-root /tmp/ffxiv-v2-release-iter3 \
  --work-dir /tmp/ffxiv-v2-staging-iter3 --keep-work-dir \
  2>&1 | tee /tmp/ffxiv-staging-iter3-run.log
```

- 省略 `--work-dir` 时用 `mkdtemp(prefix="ffxiv-staging-")` 自建并在成功后自动删除；`--keep-work-dir` 保留报告/截图/日志；**失败时自动保留**以便排查。
- 其它参数：`--source-root DIR`（默认脚本所在仓库）、`--python PATH`（默认当前解释器）、`--node NAME_OR_PATH`、`--skip-browser`、`--require-browser`、`--workers N`/`--per-worker N`（默认 8/24）。完整参数见 `--help`。
- 本次环境：Python 3.11.2 / Flask 3.0.3 / Werkzeug 3.0.3 / gunicorn 23.0.0；Node `v24.22.3`；Playwright 1.65.2 + Chromium `151.0.7922.34`；单机共享 CPU、回环无 TLS。

---

## 4. 同源路由与缓存头策略

`edge.py` 区分**契约头**与**演练 edge 的推荐策略**；总指南 [2.0.md](2.0.md) §2.3/§5.3/§7.4 已同步前置包规范 URL 与推荐边缘策略，并明确“隔离演练不等于生产反代已验证”。

| 请求 | Cache-Control | 性质 / 说明 |
| --- | --- | --- |
| `/api/story/*`（search/characters/appearances/health） | Flask 输出 `no-store` + `nosniff` + CORS（默认 `*`、`GET, POST, OPTIONS`、`Content-Type`）；edge 透传不改写 | **契约**（[story-search.md](story-search.md)） |
| `/story/manifest.json` | `no-cache` | **契约**（[2.0.md](2.0.md) §2.3/§5.3） |
| `/story/translations/<release>/*` | `no-cache` | **契约** |
| `/story/choices/<release>/*` | `no-cache` | **契约** |
| `/story/prerequisites/<release>.json` | `no-cache` | **契约（本轮新增）**；规范 URL 随当前 build 切换/回滚，不能 immutable |
| `/story/<release>/*`（catalog、quests） | `public, max-age=31536000, immutable` | **推荐**（不可变 release 内容）；生产反代需实测 |
| `/assets/*`（带内容哈希） | `public, max-age=31536000, immutable` | **推荐** |
| `/`、`/index.html`、`/log.html` | `no-cache` | **推荐** |
| `/favicon.*` | `public, max-age=86400` | **推荐** |
| 缺失/404、edge 错误 | `no-store` | 演练策略；nginx `add_header` 未加 `always` 时不作用于 404 |
| 其它 `/api/*`、`/__staging/*` | 503 `legacy_disabled`，`no-store` | 隔离旧后端/未知 API 禁用 |

其他路由规则：hash 路由不经过服务器；无扩展名未知路径回落 `index.html`；带扩展名的缺失资源返回 404（不掩盖构建缺文件）；`/story` 不列目录、不暴露点文件、拒绝 `..`；`/story` 的稳定链接 `story -> current/view` **每次请求解析**（启动时解析一次会在切换后停留在旧视图，第一轮演练曾据此修正）。

**注意**：仓库 §5.3 的 nginx 片段只显式配置 `manifest/translations/choices/prerequisites` 的 `no-cache`；长缓存/`immutable` 与 HTML `no-cache` 是推荐边缘策略，**生产反代实际头未在本演练验证**。

---

## 5. 本次实测结果（157/157）

分阶段：`setup` 8、`cache` 29、`appearances` 55、`compat` 12、`deep_links` 19、`history` 23、`concurrency` 4、`shutdown` 2、`isolation` 5；失败 0。逐项细节在 `/tmp/ffxiv-v2-staging-iter3/report.json`，可读摘要 `report.md`。

### 5.1 快照、构建与隔离

- 源码：当前工作树快照（HEAD `28ee3af`，86 个文件 / 3,061,815 字节，摘要 `2f69b8c7…`；包含当时 29 条未提交并行改动路径），含 `appearances` API、`--with-prerequisites` 发布开关、前端 `prerequisites.ts`/`AppearanceList.vue` 等。临时前端构建 19.71s。
- 只读源 `/tmp/ffxiv-v2-release-iter3` 指纹前后一致：`c3109bd3…`（16,538 文件 / 325,692,494 字节 / 12 符号链接）；副本守卫通过；仓库受保护产物（`frontend/src/components.d.ts`、`frontend/dist/index.html`、`frontend/package.json`）哈希前后一致。
- 工作目录 `/tmp/ffxiv-v2-staging-iter3` 带所有权标记并保留（本次 `--keep-work-dir`）；未修改任何系统配置。

### 5.2 缓存与静态/API 路由（29 项）

- `GET /` 200 `text/html`、`no-cache`、标题含「艾欧泽亚剧情志」；引用的 JS/CSS 均 200 `immutable` 且类型正确；`/log.html` 200 `no-cache`；缺失 `/assets/__staging_missing__.js` 404 `no-store`；`HEAD /` 200 无响应体 `no-cache`。
- `/story/manifest.json` 200 `no-cache`，release/version 与当前一致；catalog 200 `immutable`（265 章 / 5,215 任务，第 69 章含 65637/65638）；quest 65637 200 `immutable`（25 beats、beat2「如何加入双剑师行会」、beat3「你想要加入双剑师行会吗？」）；译文 200 `no-cache`（7.58、beat2 日/英）；选项 200 `no-cache`（`{"3":["是","否"]}`），无选项任务 66057 的 choices 404 `no-store`。
- **前置包** `/story/prerequisites/<release>.json`：200 `no-cache`、`application/json`、**255,265 字节且与源文件字节一致**；严格 schema（仅 `release`/`quests`，5,215 条，`unknown=223`）；逐条校验键集合 `all/any/unknown`、数组正整数且升序去重、`all`/`any` 互斥、ID 均在目录内；抽样 65637=`{all:[],any:[],unknown:false}`、65638=`{all:[65637],…}`、65564=`{any:[65621,65659,65660],…}`、66216=`{all:[66047],unknown:true}`、67001=`{all:[],any:[],unknown:true}`；缺失前置文件与目录请求 404 `no-store`。
- `/api/story/health`、search、characters 经 edge 均 200、`no-store`、`nosniff`、CORS 完整；`q=如何加入双剑师行会` → total 1、65637/beat2/kind5；`name=隆沃尔德` → 30/4；`OPTIONS /api/story/appearances` 200 且方法含 `GET, POST, OPTIONS`；未定义 `/api/story/__nope__` 404 JSON `not_found`；`/api/versions` 与 `/__staging/legacy__/versions` 503 `legacy_disabled`；`/story/nope/none.json` 404；`/story/../etc/passwd` 被拒且无内容泄露；深链资源链（manifest→catalog→quest→choices→translations→prerequisites）全部 200。

### 5.3 角色出场 `GET/POST /api/story/appearances`（55 项）

| 场景 | 实测结果 |
| --- | --- |
| `GET speaker=隆沃尔德` | total **4**，按目录首次出场 bid 升序：65637（lines 20 / beat 4）→ 65638（3 / 3）→ 65690（2 / 14）→ 65859（5 / 6）；首项完整字段 `{questId:65637, questName:"如何加入双剑师行会", chapterId:69, chapterTitle:"双剑师任务", lines:20, beat:4}`；page2 total 4、items=[] |
| `GET speaker=隆沃尔德&chapter=69` | total **3**、三任务 lines 合计 25、chapterId 均为 69 |
| `GET speaker=阿尔菲诺`（27 页） | total **533**、共 533 条、末页 13 条、lines 合计 **6643**；page1 首 4 项 `(66047,382,10)→(66282,7,12)→(66054,40,3)→(66460,4,13)`、首项完整字段 `{66047, 英雄之卵, 2, 重生之境2, 382, 10}`；page2 首 4 项 `(66711,20,31)→(69410,21,7)→(69411,3,4)→(69412,3,7)` |
| `GET speaker=阿尔菲诺&chapter=2/5/69/1` | chapter=2 total 2（66047、66282）；chapter=5 total 22（前 5 项 66672/66711/69410/69411/69412 顺序正确）；chapter=69、chapter=1 均 total 0 |
| `GET speaker=贾可`（page1/2） | total **21**、合计 lines **462**；page1 前 4 项 `(65638,20,6)→(65640,9,2)→(65646,33,4)→(65662,28,2)`；page2 仅 `(69500,6,55)`；`chapter=69` total **10** |
| `GET speaker=雅·修特拉`（16 页） | total **311**、合计 lines **3128**、首项 `{66079, 海词石窟的潜伏者, 1, 重生之境1, 124, 3}` |
| 未知/系统/占位/通配/注入 speaker | `不存在的人`、`方形通用系统`、`SYSTEM`、`MYSTERYVOICE`、`旁白`、`%`、`_`、`' OR 1=1 --` 全部 200、total 0、items=[] |
| GET 输入错误 | 缺 speaker / 空白 / 仅 chapter → 400 `missing_speaker`；101 字符 → 400 `speaker_too_long`；`chapter=abc/999999` → 400 `bad_chapter`；`page=0` 与 1000 位数字 → 400 `bad_page`（注：5000 位 page 会先触发 gunicorn 4094 字节请求行限制的 HTML 400，属于 WSGI 服务器限制而非 Flask `bad_page`） |
| `POST [65637]`（隆沃尔德/阿尔菲诺/贾可） | 隆沃尔德 total 1（65637/20/4）；阿尔菲诺 0；贾可 0；`chapter=69` 时隆沃尔德 1、贾可 0 |
| `POST [65637,65638]` | 隆沃尔德 total 2（65637/20/4、65638/3/3）；贾可 total 1（65638/20/6）；阿尔菲诺 0 |
| `POST [65637,65646]` | 隆沃尔德 total 1（65637）；贾可 total 1（65646/33/4） |
| `POST [65637,65638,65646]&chapter=69` | 隆沃尔德 total 2（65637、65638）；贾可 total 2（65638、65646） |
| `POST []` | 200 total 0、items=[]、page 回显（空集不回退全库） |
| 全 5,215 IDs POST | 与 GET **响应 JSON 完全相等**：阿尔菲诺 page1/page2、贾可 page1、隆沃尔德 page1 |
| POST 错误矩阵 | 过期 release（含空集）→ 409 `stale_release`；缺 release → 400 `bad_release`；未知/字符串/布尔/缺失 questIds → 400 `bad_quest_ids`；坏/空/null body → 400 `bad_body`；缺 speaker → 400 `missing_speaker`；`text/plain` → 415；>1 MiB → 413；PUT → 405；错误响应均 `{message, code}` 两键且 `no-store`；错误后 GET 阿尔菲诺仍 total 533 |

### 5.4 既有接口兼容（12 项）

GET `q=如何加入双剑师行会` total 1（65637/2/5）；GET `q=双剑师` 192、`q=水晶` 3307；GET characters 3887（首位 阿尔菲诺 6643/533）、`name=隆沃尔德` 30/4；POST search `[65637]` 10、`[65637,65638]` 26、空集 + `q=水晶` 0；POST characters `[65637,65638]` 2（隆沃尔德 23/2、贾可 20/1）；旧 release 409、未知 ID 400；错误后 GET 仍 3307 / 3887。

### 5.5 规范前置 URL 的切换/回滚（23 项）

均在私有副本上执行、gunicorn/edge PID 不变；源发布根未参与写操作。

| 步骤 | 耗时 | 首次命中目标状态 | 结果 |
| --- | ---: | ---: | --- |
| `activate --to 2026-10-06-0000-0000-e110787316f16da030b7`（纯剧情 build，无译文/选项/前置） | 4.97s | 2.8 ms | status current=纯剧情、previous=完整、views_ok；`/story/prerequisites/<release>.json` **404**（同 release 完整 build 仍保留前置包，但不借用）；规范译文/选项 URL 同时 404；`/story/<release>/catalog.json`、`quests/65637.json` 仍 200 immutable 且字节不变；`manifest` 200 no-cache 且 release/version 不变；`/api/story/health` 200 no-store、release/version 不变；appearances GET（隆沃尔德 4）与 POST（`[65637]` → 1）正常；既有 search 正常 |
| `rollback`（默认回完整 build） | 6.49s | 2.0 ms | status current=完整、previous=纯剧情、views_ok；prerequisites 恢复 **200 no-cache 且字节与初始一致**；规范译文/选项恢复 200 no-cache 且字节不变；release catalog/quest 仍 200 immutable 字节不变；manifest 200 no-cache；appearances GET（4）/POST（贾可 `[65637,65638]` → 65638/20/6）与 search 正常 |

- 收尾：默认 `verify` 通过（current=完整、`views_ok=true`、`view_layout=view`）；两个保留 build 逐个 `verify --build` 均通过；最终 `status` current/previous 回到初始值、build 未增删；gunicorn/edge PID 全程不变。
- 说明：iter3 源根只有一个 release 的两个 build，本轮以 build 切换/回滚验证规范前置 URL 的 200↔404 与字节稳定；未新增 release 构建（多 release 历史 URL 见 §7）。

### 5.6 深链（19 项）

- HTTP 资源链全部 200（含 prerequisites，缓存头已分别验证）。
- 真实 Chromium（Playwright 1.65.2 / Chromium 151，拦截非本机请求）18/18：
  - 正常 `#story/65637/2/<release>`：hash 规范保持；`.is-located[data-beat-index="2"]` 文本含「如何加入双剑师行会」；manifest/catalog/quest/choices 同源 200，无失败同源响应；截图 `/tmp/ffxiv-v2-staging-iter3/shots/deeplink-65637.png`。
  - 限定模式（`ffxiv.progress.v1` 仅完成 65637）打开 `#story/65638/2/<release>`：`[data-testid="story-progress-gate"][data-reason="locked"]`，不挂载 `.sr-root`，未请求 `quests/65638.json`，DOM 无「悄然声息的双剑师」或「想要成为双剑师进行工作吗？」；截图 `/tmp/ffxiv-v2-staging-iter3/shots/deeplink-gated-65638.png`（无头 Chromium 默认英文 locale，完整中文文案由 e2e 覆盖）。
  - 同一限定上下文打开已完成 `#story/65637/2/<release>`：正常定位、无 gate、无失败同源响应；截图 `/tmp/ffxiv-v2-staging-iter3/shots/deeplink-limited-allowed-65637.png`。
  - 非本机请求 0、`pageerror` 0、`console.error` 0。

### 5.7 有限并发（4 项）

- 预热 15 类请求各 1 次 → 8 workers × 24 = **192** 条混合请求（search GET/POST、characters GET/POST、appearances GET/POST、manifest/catalog/quest/choices/prerequisites、health）。
- 192/192 成功、0 失败；逐条校验状态、字段/数量与 `no-store`/`no-cache`/`immutable`；edge 访问日志新增 192 行（全部经同源 edge）。
- 延迟样本：p50 **21.43 ms**、p95 **93.86 ms**、p99 **349.96 ms**、max **396.31 ms**、mean **34.70 ms**，总墙钟 0.87s（共享主机有波动；不是容量/压测）。

### 5.8 关闭与清理（7 项）

- edge 退出 -15（SIGTERM）、gunicorn 退出 0；回环 API/edge 端口 `connect_ex` 均失败；无残留 staging 进程。
- 源发布根指纹仍为 `c3109bd3…`；仓库受保护产物哈希不变；所有切换/回滚只作用于 `/tmp/ffxiv-v2-staging-iter3/release-root`。
- 本次 `--keep-work-dir` 保留自建工作目录用于复核；若不带该参数且成功，工具仅删除自身创建并带所有权标记的工作目录；失败时保留。

---

## 6. 协调记录

- 按实测结果与文档维护方同步：总指南 [2.0.md](2.0.md) §2.3/§5.3/§7.4 已加入 `story/prerequisites/<release>.json` 的 `no-cache` 契约与 nginx 片段、并在缓存建议中补充 HTML `no-cache`、`/assets/` 与 `/story/<release>/...` 长缓存/`immutable` 的推荐边缘策略；同时注明“隔离演练结果不代表生产反代已验证”。本文件与 `tools/staging/` 不修改总指南/readme，仅提供实测依据与链接目标。
- 仓库 `tools/staging/` 与 `docs/staging.md` 位于 2.0 分支工作树，需随本轮交付一并提交；`/tmp` 下的演练产物仅作本次验收证据。

---

## 7. 未覆盖的真实生产差异与限制

1. **反代与网络**：`edge.py` 是标准库替身，不是生产 nginx/网关；未覆盖 TLS、HTTP/2、keep-alive、gzip、ETag/Last-Modified/条件请求、Range、请求缓冲、连接上限、限速、WAF、多级缓存/CDN。
2. **缓存头生产配置**：`/api/story/*` 的 `no-store` 与 `manifest`/`translations`/`choices`/`prerequisites` 的 `no-cache` 有代码/文档契约；`/story/<release>/*` 与 `/assets/*` 长缓存、HTML `no-cache` 是推荐策略；**生产反代实际响应头未验证**，且 nginx `add_header` 对 404/条件请求语义与 edge 不同。上线前必须在真实反代配置后实测。
3. **WSGI 进程**：本地单实例 gunicorn 23.0.0（2 workers × 4 gthread，回环）；未使用生产 `gunicorn.conf.py`、进程守护/重启、多实例/多机、日志轮转、真实资源限制；仓库 `apis/.venv` 未安装 gunicorn。
4. **数据范围**：源根仅一个 release 的两个 build（完整/纯剧情）；用 build 切换/回滚验证规范前置 URL（200↔404、no-cache、字节稳定）与 `/story/<release>/...` 稳定；**未新增 release 构建、未在本轮复测多 release 历史 URL**；真实新版本导出/构建耗时与故障恢复由离线回归覆盖，未在本演练重跑。
5. **旧功能**：旧搜索/对照依赖的 MySQL 与旧后端未接入（非 `/api/story/*` 的 `/api` 503；构建期 `VITE_BACKEND_URL=/__staging/legacy__`）；`/compare` 真实数据、旧写接口、旧导入未演练。
6. **浏览器**：仅 3 个深链冒烟；未重复完整 e2e（基线/二轮/三轮/四轮），未覆盖多视口、移动键盘/触控、弱网/慢设备、Firefox/WebKit、真实用户缓存与 `localStorage` 差异、locale 文案；Playwright/Chromium 为外部环境依赖，仓库不携带、不联网安装；未找到时工具自动跳过浏览器而保留 HTTP 深链检查。
7. **并发/性能**：192 条稳态回环请求不是容量/压测；未覆盖切换瞬间并发、长稳压测、内存/CPU/磁盘压力、TLS/反代开销、限流；延迟受共享主机影响。
8. **部署与运维**：未覆盖真实目录权限/属主、发布根落盘/回滚操作、多机/多副本一致性、监控告警、备份恢复、蓝绿/灰度、缓存失效、DNS/证书；本轮未改任何系统配置。
9. **安全/鉴权**：检索接口无鉴权；真实访问控制、WAF、限速、CORS 白名单（本轮默认 `*`，生产可设 `FFXIV_STORY_CORS`）与边缘请求限制未验证。
10. **数据耦合**：断言硬编码本轮数据集固定值（appearances 4/533/21/311 与各 lines/beat、前置 5,215/223/255,265 字节与抽样值、search 192/3307/3887、译文 7.58、选项 65637=是/否等）；换 release 或数据必须更新 `rehearse.py` 中对应预期与 `STALE_RELEASE` 样例；若新数据不含“完整+纯剧情”两个 build 布局需先调整检查。
11. **环境/平台**：依赖 Linux 符号链接语义、大小写敏感文件系统、git 工作树（快照需 `git ls-files`）、预置 `node_modules` 与本地 Python 环境；`/tmp` 证据会随环境清理；`tools/staging` 当前未提交，需随交付提交后长期可用。

---

## 8. 复用建议

- **复跑**：数据根不变时直接执行 §3 命令；换数据/发布根时先更新预期值、抽样与 `--release-root`；新候选代码无需改脚本（自动快照当前工作树）。
- **接入真实反代后**：把 §4 的推荐策略落实到生产配置（尤其 `prerequisites`/`translations`/`choices`/`manifest` 的 `no-cache`、HTML `no-cache`、`/story/<release>/` 与 `/assets/` 的 immutable、`/api/story/` 的 `no-store` 且不丢 query），在预发/生产同构环境用真实域名与证书抓头复核；`docs/2.0.md` 已明确该步不由本演练替代。
- **完整浏览器回归**：按 [frontend/tests/README.md](../frontend/tests/README.md) 跑真实 API + 带选项发布根的全量 e2e；本演练只做深链冒烟，两者互补。
- **保持隔离**：不要把 `edge.py` 或 `VITE_BACKEND_URL` 覆盖用于生产构建/部署；不要将 `--release-root` 指向会被写入的目录（工具会只读源并复制后切换，但源本身应只读）。
- **维护工具**：修改 `tools/staging/` 后运行 `python3 -m unittest tools/staging/test_safety.py -v`；保持 `edge.py` 无 host 参数、`rehearse.py` 无本机路径/预置环境默认值。
