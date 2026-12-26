# 真实浏览器回归（task-17 / task-35 二轮扩展 / task-43 三轮扩展 / 第三迭代四轮扩展）

`story-e2e.mjs` 使用本机 **Playwright + Chromium** 对「Explore 首页 → 搜索 → 剧情阅读 → 分享/进度/对照 → 前进后退 → 对照页 → 异常」做真实浏览器回归（基线 147 项）。
`--round2` 追加二轮回归：角色档案/关注与结果说话人追踪、阅读器收藏/近期阅读与清空确认、阅读设置刷新、损坏/旧版 localStorage 降级、390px 移动端键盘导航与触控尺寸；`--round2-only` 可只跑二轮用于开发迭代；全量验收为「基线 147 + 二轮」。
`--round3` 追加三轮回归：**只看已完成范围隔离**（Explore 目录/章节/搜索/角色与关注/继续阅读、阅读器目录/前后任务/完成标记/收藏与历史、深链 gate、对照页遮挡、空集与移除、旧 release 隔离、409 自动重载与 400 错误态、切换竞态、禁用/损坏/非法存储容错）、**65637 原始选项**（真实 choices 包、多组/无包/损坏降级），以及 **task-45 回归**（限定模式新关注/重新关注统计隔离与待同步、普通模式同步全量、Explore/角色档案/阅读器 release 切换一致性、限定清空确认仅清可见项与隐藏保留）；`--round3-only` 可只跑三轮用于并行开发；全量验收为「基线 147 + 二轮 + 三轮」，`--round3` 已自动包含二轮。
三轮依赖真实发布数据（release `2026-10-06-0000-0000-e110787316f16da030b7`、真实 total 10/26/20 等）与选项包，请配合 `--real-api` 及带选项发布根（或 `--choices-dir`）运行；纯本地 mock/其它 release 不适合三轮真实数值断言。
`--round4` 追加第三迭代四轮回归：**角色出场列表与精确跳读**（按任务浏览、目录顺序、分页/章节、响应 release 与 manifest 不一致不误标）、**进度管理面板**（筛选/多选/批量标记预览/仅本次撤销/批量撤销、同名 OR 分支与未知前置、缺包/坏包手选、真实大图 70914/70343 与全选 5,215 预览耗时/不冻结、输入法组合态 Esc/229 不误关）、**限定范围隔离**（管理器/出场列表/旧 release 拒绝/无 GET 回退；搜索/角色/出场 200 旧 release 与同版越界 questId 整包拒绝、单 POST/0 GET/无自动重载/关注不污染）、**390px 移动键盘与焦点/Esc 层级**，以及 **阅读器选项重构回归**；`--round4-only` 可只跑四轮；全量验收为「基线 147 + 二轮 + 三轮 + 四轮」，`--round4` 已自动包含前三轮。四轮依赖真实 `/api/story/appearances`、真实前置包 `story/prerequisites/<release>.json` 与带译文/选项/前置的统一发布根（第三迭代 `/tmp/ffxiv-v2-release-iter3`，或 `--prereqs-dir` 叠加），需 `--real-api`。
当前实测（2026-12-26 21:21–21:29，真实 API + 统一第三迭代发布根 `/tmp/ffxiv-v2-release-iter3` 的 story/index/choices；定稿快照 Explore 21:07:57 / CharacterBrowser 21:17:27 / AppearanceList 21:08:28 / characterApi 20:06:58 / prerequisites 21:08:54 / ProgressManager 21:07:22 / progress 20:03:16 / StoryReader 20:21:38 / StoryChoices 20:21:19 / storyChoices 20:21:19 / apis/story_search.py 20:00:37；各 owner 最终版 mtime 已确认）：
- `--real-api --round4` 全量 **1445 项通过 / 0 失败**（335.1s，0 外网请求；= 基线 147 + 二轮 + 三轮段 990 项 + 四轮段 455 项（含共享外网断言）；0 pageerror/意外 console 错误）；`--real-api --round4-only` **455 项通过 / 0 失败**（118.3s）。
- 分阶段实测：四轮段 `api,prereqs` 140 / `manager` 127 / `appearances` 44 / `scope` 103 / `mobile` 32 / `reader` 13 均通过（合并 455 项含共享外网断言；新增 70914/70343、全选 5215、IME Esc/229、限定 200 旧 release/越界 questId 回归 93 项）；`--real-api --round3` 旧根 991 项仍保持通过（新 `StoryChoices` 拆分后 round3 choices 在全量中通过）；`--real-api --round2-only` 303 项；默认本地 mock `--round2-only` 292 项（跳过真实数值断言）。
测试只在系统临时目录做 Vite 构建与本地服务，不写仓库 `dist`、不改源码、不访问外网；默认拦截并中止所有非测试源 HTTP(S) 请求，最后断言外网请求数为 0。

## 本机环境

- Playwright（Node 包）：优先 `frontend/node_modules/playwright`，本机现有 `/tmp/pw/node_modules/playwright`（v1.65.2），也可用 `E2E_PLAYWRIGHT_MODULE` 指定。
- Chromium：默认扫描 `~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome`（本机为 `/vol1/@appshare/Harness/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome`），也可用 `E2E_CHROMIUM_PATH` 指定；Playwright 默认版本未安装，必须以本机 Chromium 可执行文件启动。
- 真实剧情包：默认 `/tmp/ffxiv-v2-story`（含 `manifest.json`、`<release>/catalog.json`、`quests/`、`translations/`），可用 `--story-dir` / `STORY_PKG` 指定。
- 真实检索索引（仅 `--real-api` / `--index-dir` 需要）：默认 `/tmp/ffxiv-v2-index`，可用 `--index-dir` / `STORY_INDEX_DIR` 指定。
- 真实选项包（仅三轮需要）：`/tmp/ffxiv-v2-choices/<release>/<qid>.json`（task-39 导出，872 文件/881 行/2054 选项）；已并入新发布根 `/tmp/ffxiv-v2-release-choices/story`（task-44，`story` 指向 current/view，同根含 7.58 译文与 `choices/<release>/`；原 `/tmp/ffxiv-v2-release` 未被修改）。e2e 本地服务优先把 `/story/choices/*` 映射到 `--choices-dir` / `STORY_CHOICES_DIR`（默认 `/tmp/ffxiv-v2-choices`），不存在时回退 `<story-dir>/choices`。
- 真实前置包（仅四轮需要）：`story/prerequisites/<release>.json = {release, quests:{"<qid>":{all:number[],any:number[],unknown:boolean}}}`（真实全量 5,215 项；known all 4,046 / any 93 / none 853 / unknown 223）。独立全量在 `/tmp/ffxiv-v2-prerequisites/<release>.json`（小切片 `/tmp/ffxiv-v2-prerequisites-small/`），已并入统一第三迭代发布根 `/tmp/ffxiv-v2-release-iter3/story`（含 7.58 译文 + 选项 + 前置；`current` 为带 `--pr` 的构建）。e2e 本地服务优先把 `/story/prerequisites/*` 映射到 `--prereqs-dir` / `STORY_PREREQUISITES_DIR`，否则回退 `<story-dir>/prerequisites`。
- 真实出场接口（仅四轮）：四轮使用 `apis/story_search.py` 的 `GET/POST /api/story/appearances`（旧版后端会 404，需当前工作树真实 API）；路径可用 `E2E_STORY_APPEARANCES_PATH` 覆盖。

## 运行方式

```bash
# 1) 自动拉起真实 apis/story_search.py（随机空闲端口，结束自动关闭），本地静态服务代理 /api/story/search
node frontend/tests/story-e2e.mjs --real-api --shots-dir /tmp/story-e2e-shots

# 1b) 二轮全量（真实 API + 真实包/索引；= 基线 147 + 二轮角色/收藏/设置/存储/键盘）
node frontend/tests/story-e2e.mjs --real-api --round2 \
  --story-dir /tmp/ffxiv-v2-release/story \
  --index-dir /tmp/ffxiv-v2-release/index \
  --shots-dir /tmp/story-e2e-shots-round2

# 1c) 仅二轮（跳过基线，便于并行开发时快速验证新增功能）
node frontend/tests/story-e2e.mjs --real-api --round2-only \
  --story-dir /tmp/ffxiv-v2-release/story \
  --index-dir /tmp/ffxiv-v2-release/index \
  --shots-dir /tmp/story-e2e-shots-round2-dev

# 1d) 三轮全量验收（= 基线 147 + 二轮 + 三轮；真实 API + 统一带选项/译文发布根）
node frontend/tests/story-e2e.mjs --real-api --round3 \
  --story-dir /tmp/ffxiv-v2-release-choices/story \
  --index-dir /tmp/ffxiv-v2-release-choices/index \
  --choices-dir /tmp/ffxiv-v2-release-choices/story/choices \
  --shots-dir /tmp/story-e2e-shots-task53

# 1e) 仅三轮（开发/定位用；可加 E2E_ROUND3_STAGES=api,gate,home,explore,reader,choices,storage,race,favstats,release,clear 只跑指定阶段）
node frontend/tests/story-e2e.mjs --real-api --round3-only \
  --story-dir /tmp/ffxiv-v2-release-choices/story \
  --index-dir /tmp/ffxiv-v2-release/index \
  --choices-dir /tmp/ffxiv-v2-release-choices/story/choices \
  --shots-dir /tmp/story-e2e-shots-round3-dev

# 1f) 旧发布根 + 独立 options 包叠加（不改共享根）
node frontend/tests/story-e2e.mjs --real-api --round3 \
  --story-dir /tmp/ffxiv-v2-release/story \
  --index-dir /tmp/ffxiv-v2-release/index \
  --choices-dir /tmp/ffxiv-v2-choices \
  --shots-dir /tmp/story-e2e-shots-round3-oldroot

# 1g) 四轮全量验收（= 基线 147 + 二轮 + 三轮 + 四轮；统一第三迭代发布根：译文+选项+前置）
node frontend/tests/story-e2e.mjs --real-api --round4 \
  --story-dir /tmp/ffxiv-v2-release-iter3/story \
  --index-dir /tmp/ffxiv-v2-release-iter3/index \
  --choices-dir /tmp/ffxiv-v2-release-iter3/story/choices \
  --shots-dir /tmp/story-e2e-shots-round4

# 1h) 仅四轮（开发/定位用；可加 E2E_ROUND4_STAGES=api,prereqs,appearances,manager,scope,mobile,reader 只跑指定阶段）
node frontend/tests/story-e2e.mjs --real-api --round4-only \
  --story-dir /tmp/ffxiv-v2-release-iter3/story \
  --index-dir /tmp/ffxiv-v2-release-iter3/index \
  --choices-dir /tmp/ffxiv-v2-release-iter3/story/choices \
  --shots-dir /tmp/story-e2e-shots-round4-dev

# 2) 使用已启动的真实 story_search 服务（先自行启动，例如 8787；脚本不负责关闭它）
node frontend/tests/story-e2e.mjs --api-upstream http://127.0.0.1:8787

# 3) 纯本地样例服务（默认模式）：临时构建 + 本地 /api/story/search 用真实剧情包建索引 +
#    /story 静态包 + /api/versions 等旧多语后端 fixture（只用于 /compare 旧搜索）
node frontend/tests/story-e2e.mjs --shots-dir /tmp/story-e2e-shots-mock

# 4) 直接测试已有站点（不再临时构建/起本地服务；需站点同时提供前端、/api/story/search 与 /story）
node frontend/tests/story-e2e.mjs --base-url http://127.0.0.1:8787/
```

常用选项：`--dist DIR` 复用已有构建目录（不改它）、`--no-legacy-mock` 不提供旧后端 mock、`--round2` 追加二轮、`--round2-only` 只跑二轮、`--round3` 全量（基线+二轮+三轮）、`--round3-only` 只跑三轮、`--round4` 全量（基线+二轮+三轮+四轮）、`--round4-only` 只跑四轮、`--choices-dir DIR` 选项包根（默认 `/tmp/ffxiv-v2-choices`）、`--prereqs-dir DIR` 前置包叠加根（默认 `<story-dir>/prerequisites`）、`--widths 360,390,768,1440`、`--keep-temp`、`--help`。
环境变量：`E2E_ALLOW_ORIGINS`（逗号分隔，额外允许的本地源；默认只允许测试源，其余外网一律拦截）、`E2E_STORY_SEARCH_PATH`（默认 `/api/story/search`）、`E2E_STORY_CHARACTERS_PATH`（默认 `/api/story/characters`）、`E2E_STORY_APPEARANCES_PATH`（默认 `/api/story/appearances`）、`STORY_CHOICES_DIR`（同 `--choices-dir`）、`STORY_PREREQUISITES_DIR`（同 `--prereqs-dir`）、`E2E_ROUND3_STAGES`（仅调试：逗号分隔阶段过滤，可选 `api,gate,home,explore,reader,choices,storage,race,favstats,release,clear`，默认全部）、`E2E_ROUND4_STAGES`（仅调试：可选 `api,prereqs,appearances,manager,scope,mobile,reader`，默认全部）、`E2E_SHOTS_DIR`、`E2E_BASE_URL`、`E2E_API_UPSTREAM`。

`--real-api` 等价的真实接口命令（脚本会选空闲端口并自动关闭）：

```bash
apis/.venv/bin/python apis/story_search.py serve --index-dir /tmp/ffxiv-v2-index --host 127.0.0.1 --port <空闲端口>
```

## 覆盖范围

- **响应式**：360×844、390×844、768×1024、1440×900 下的 Explore 首页、搜索结果、「雪绒花商会」点入阅读器、`/compare` 对照页截图与无横向溢出断言；移动端使用 `isMobile/hasTouch/deviceScaleFactor:2`。
- **主流程**：`/#/` 搜「雪绒花商会」→ 取真实接口首条结果 → 点「在剧情中阅读」→ 断言 URL 规范化为 `#story/<qid>/<beat>/<release>`、定位条行号正确、目标 beat 高亮；复制分享链接不改地址栏、新上下文打开分享深链定位同一行；打开定位行「对照」并验证 **真实译文包**（`/story/translations/<release>/<questId>.json`，真实日/英文本、版本 `7.58`，非 fixture；包中无该行时才退回 fixture 验证组件）；`localStorage['ffxiv.read.v1']` 进度写入、关闭后「继续阅读」卡片、刷新后继续阅读按记录 beat/release 定位；浏览器后退关闭阅读器并恢复搜索、前进恢复阅读器定位；`/compare` 对照页标题/旧搜索/返回探索/前进后退恢复。
- **异常**：检索 503 错误态与「重新检索」恢复；无结果空态；剧情包 404 时目录显示不可用、台词检索仍可用；阅读器 chunk 加载失败显示错误遮罩，点「重试」整页刷新后恢复（浏览器会按 URL 缓存失败的动态 `import()`，单纯重挂载无法重试）；`#story/<qid>/<beat>` 缺 release 与 release 不一致时只打开任务、提示且不误标任何行；`#story/abc` 等非法 hash 回首页。
- **白块/画布（回归重点）**：搜索后 `scrollIntoView({behavior:'smooth'})` 期间不等待滚动结束即截图，检查顶部 40% 像素白色占比 < 2%，并断言 `html/body` 画布为 Explore 深色 `rgb(11, 16, 22)`。历史问题：仅给 `.ex` 背景、`html/body` 透明时，平滑滚动/截图栅格化期间会露出默认白画布（顶部白块）；现由 `App.vue` 按路由设置画布背景（Explore/Story 深色，其余用 `--ep-bg-color`）+ 测试断言防回归。
- **无横向溢出**：使用目标视口宽度与 `document.documentElement.clientWidth/scrollWidth`、`body.scrollWidth` 断言（移动端布局视口可能被溢出内容撑大，不能只看 `window.innerWidth`）。`/compare` 页头导航在 ≤1240px 换行收拢，`.story-entry` 等使用 `box-sizing:border-box`。
- **外网拦截**：`context.route('**/*')` 放行测试源（及 `E2E_ALLOW_ORIGINS`），其余请求中止并记录，最终必须为 0。
- **二轮（`--round2`）**：
  - 角色接口契约：`GET /api/story/characters?name=&page=&chapter=`（20/页、`{release,version,total,page,items:[{name,lines,quests}]}`）；分页/超末页、name 子串（`阿尔菲诺`/单字`阿`）、`chapter=69` 限定、空 name 浏览全部、400 `bad_page`/`bad_chapter`/`name_too_long`、未知参数忽略；真实 API 模式下额外断言真实数值（全量 3887 位、阿尔菲诺 6643/533、隆沃尔德 30/4、chapter=69 首位贾可 313/10、第 2 页首位埃伦维尔 1055/102）。
  - 角色档案 UI：`角色档案`入口 → 对话框打开/焦点进搜索框/aria-modal/滚动锁/无剧透/只调角色接口；按名搜索、空态清空、503 错误态与重试；关注/取消关注写入 `ffxiv.characters.v1`、刷新恢复、新关注置顶；沿用当前 `chapter` 范围；点选角色发真实 `/api/story/search`（保留 q/chapter、设置 speaker、page=1 归一、关闭弹层、焦点回入口）；结果对白说话人可点击覆盖 speaker（保留 q）、当前说话人 `is-active/aria-pressed` 且重复点击不发请求；任务开始/旁白不渲染为按钮。
  - 阅读书架：行内收藏 `ffxiv.read.favorites.v1`、面板收藏/当前行/摘录/旧版本；第二条收藏置顶与单条删除；收藏/近期阅读清空需内联确认（Esc/取消/确认三态与焦点回退）；刷新后收藏、近期阅读、`ffxiv.read.prefs.v1` 与既有 `ffxiv.read.v1` 进度恢复；近期阅读跳回定位、清空后停留期间不被进度写回、切换任务重新记录与单条删除；旧 release 收藏/历史标 `data-stale=true` 与「旧版本」，跳转只开任务不按旧 beat 误标并提示版本不一致。
  - 阅读设置：默认 `ink/md/normal`（桌面 17px/1.95）；切换 `xl/relaxed/paper` 后根 `data-*`/class、`--sr-body-size`/`--sr-body-leading`、`.sr-article .sr-text` 实际字号/行高/颜色与 `ffxiv.read.prefs.v1` 生效且不发网络请求；刷新后保持；移动端默认 16px/1.9、`lg/relaxed` 为 18px/2.15（≥16px）。
  - 损坏/旧版存储：全部根损坏（favorites/recent/prefs/read.v1/characters.v1）→ 首页/角色档案/阅读器不崩、回退默认、面板提示“检测到本机阅读数据异常…恢复默认值”、关闭提示后重新写入合法 schema；部分异常（合法项+坏项、prefs 非法字段）→ 保留合法项、`部分本机阅读数据异常…` 提示、非法字段逐项回退默认。
  - 移动端（390px）键盘：Enter 提交搜索/激活说话人筛选；角色弹层 Enter 打开、Tab/Shift+Tab 焦点循环、Esc 回入口、Space 关注、Enter 选角筛选；书架 Enter 打开/焦点落 `#sr-shelf`、Tab 循环、Esc 层级（先取消清空确认→再关面板→再关阅读器）、关闭回 toggle；设置项键盘切换、触控尺寸（角色关闭/行/关注≥44px，书架按钮≥44px，设置≥40px）、输入≥16px、角色弹层与书架无横向溢出。
  - 真实数值断言（角色总数/各角色 lines、quests）仅在 `--real-api`/`--api-upstream`/`--base-url` 时启用；纯本地 mock 模式由 `buildMockStoryIndex` 现场聚合角色，便于功能自测。二轮测试不修改 `ffxiv.read.v1` 之外的 baseline 断言；基线不带 `--round2` 时仍为原来的 147 项。
  - **三轮（`--round3` / `--round3-only`，task-43）**：依赖真实 API + 真实发布根（含译文/选项包）与真实 65637 等数据。
    - POST 限定接口契约：同 URL 保留 query，`application/json` body `{release,questIds}`；空数组→200 `total:0`/page 回显/`items:[]`；`[65637]` q=双剑师 total 10、雪绒花商会 4、水晶 0、speaker=隆沃尔德 20、chapter=69 total 10；`[65637,65638]` 双剑师 total 26/page2 6、speaker=贾可 20、characters 隆沃尔德 23/2 + 贾可 20/1；`[65637]` characters 隆沃尔德 20/1、name=贾可 0、page2 空；重复/顺序无关；全量 5,215 questIds 与 GET 逐项一致；415/413/400 `bad_body`/`bad_release`/`bad_quest_ids`/409 `stale_release`/405/400 `missing_query`；错误后 GET 仍为 3307/3887，绝不回退全库。
    - App 深链 gate：enabled 下未完成 `#story/65638/...` 显示 `story-progress-gate[data-reason="locked"]`（`alertdialog`/`aria-modal`、标题「该任务尚未标记完成」、返回首页/退出按钮），不挂载 StoryReader、不请求 quest JSON、不泄漏标题/正文、不改存储；已完成 65637 深链直接正常阅读；locked 点退出→普通模式挂载阅读器并持久化 `enabled=false`；目录 404→`unavailable` gate + 重试，重试成功后才绑定 release 并挂载。
    - Home 对照页遮挡：enabled 深链 `#/compare` 只渲染 `home-progress-lock`（`alertdialog`、标题「对照页已隐藏」、返回首页/退出），普通对照 DOM/结果不渲染、零旧后端 `/api/versions`/`*_data_by_data` 请求；返回首页→`#/`；退出→`enabled=false`、恢复普通对照并请求 `/api/versions`；普通模式无遮挡不变。
    - Explore 范围隔离：预置 enabled+[65637] 目录只显示第 69 章/1 任务、`只看已完成 · 1 章 · 1 个任务`、章节下拉仅已完成章节、无 265/5,215 全库统计、不出现 65638 等未完成章节/任务；`q=双剑师` POST body `{release,questIds:[65637]}`、保留 q/page、结果仅 65637（10 条）、结果 scope 标签/汇总/完成标记；说话人追踪仍 POST 保留 q；`q=水晶` 限定空态且 POST 仍 `[65637]`；结果卡片撤销唯一完成项→自动 POST `[]`、旧结果立即清空、空集结果/目录指引、统计 0 章 0 任务、章节下拉仅「全部已完成章节」、URL q 保留；退出模式恢复 GET 全库/目录统计；普通模式搜索结果与目录标记完成不重查/不改 URL、同任务多命中同步、可撤销；再次开启自动以当前 query POST。
    - 空集/旧 release/角色与关注：enabled+`[]` 时目录/结果空态、搜索与角色均 POST `{release,questIds:[]}`（不省略、无 GET）、角色 `只看已完成 · 共 0 位角色`、缓存关注不显示/不泄露、弹层退出后自动 GET 全量；`byRelease` 仅有旧 release 时当前 release 完成集为空、不发送旧 ID、旧记录保留、对应深链 locked；限制角色 POST 保留 page/name、只显示已完成范围角色与限定统计、我的关注仅交集（未完成关注隐藏、取消唯一可见关注不回落缓存）、限制加载不回写本地全量 counts、不 GET。
    - 409/400 进度错误：模拟 POST 首次 409 `stale_release`→自动强制重载 catalog 一次并以当前 query 重跑 POST 成功（2 POST/0 GET、无残留错误）；模拟 400 `bad_quest_ids`→`results-progress-error` 标题「已完成范围无效」+重新载入目录/退出，不 GET 回退；退出恢复普通 GET 结果。
    - 阅读器范围隔离：限制模式根 `data-progress-enabled=true/bound=true`、完成按钮「已完成 · 点击撤销」、目录元信息 `只看已完成 · 1 个任务 · 1 章`、目录不含未完成 65638、单完成项无 `.sr-pager`；多完成项（[65637,65638]）前后任务仅来自已完成序列且可翻到 65638；书架收藏/近期计数只计允许项、不泄露未完成任务名、旧 release 收藏在当前任务已完成时保留并标旧版本；限制模式清空收藏仅清可见项（确认数量=可见数），隐藏未完成收藏保留在存储；阅读器撤销完成→App 立即卸载 reader 显示 locked gate、无标题/正文泄漏、存储 ids=[]；gate 退出→普通模式恢复目录全量/分页/选项，隐藏收藏重新出现；普通模式阅读器标记完成只改完成集、再开启只看已完成（当前已完成）保持阅读并过滤目录/分页/收藏；阅读器内关闭只看已完成恢复普通目录且保留完成集。
    - 原始选项（真实 65637）：静态包 65637 `{"3":["是","否"]}`、67669 beat2 三选项/beat126 是、否、66057 choices 404；阅读器 65637 beat3 题干下 `choice-options` 两项 `是`/`否`+说明「条件与分支未还原」、纯静态无按钮/链接/输入、位于题干 `.sr-text` 后、仅一个 beat 有选项、choices 请求一次；65646 三选项；67669 beat2 三项、beat126 两项、未导出选项的 kind2 beat143 不渲染且选项只在 beat2/126；66057 有 kind2 无包实际 404→无选项节点/容器/错误态、正文与定位正常；损坏 choices JSON→静默无选项、题干/正文正常、无错误。
    - 存储容错：`localStorage` 被禁（getItem/setItem/removeItem 抛错）时页面/目录/普通 GET 正常，内存标记+开启限制仍 POST `[65637]` 并隔离结果，刷新回默认普通模式；损坏进度 JSON 回默认并可写回合法 schema；非法字段清洗（仅保留正安全整数去重升序）；合法但未知 ID 999999 进入 POST 被 400 `bad_quest_ids` 拒绝→「已完成范围无效」→退出恢复 GET。注：`composables/dark.ts` 已修复为存储不可用时使用无存储主题状态，禁用存储场景不再产生 VueUse `SecurityError` 控制台错误，三轮同样严格断言无 pageerror、无控制台错误；无 choices 的任务会自然产生同源 404 资源日志，对应上下文单独放行。
    - 切换竞态（`page.route` 挂起旧请求）：R1 普通 GET 在途时开启只看已完成→立即 POST `[65637]` 并渲染限定 10 条；释放挂起旧 GET 后无未完成项闪现/泄漏（MutationObserver 记录零泄漏）、结果保持限定、请求 GET×1+POST×1、开关持久化；R2 限定 POST 在途时在目录撤销 65637→立即 POST `[]` 并进入空集指引；释放旧 POST 后保持空集、无旧 65637 命中泄漏、存储 ids=[]、全程无 GET。
    - task-45 回归（`favstats` / `release` / `clear` 阶段，默认随 `--round3` 执行）：
      * 限定关注统计隔离：`ffxiv.characters.v1` 全量记录为 `{name,lines,quests,release,version,savedAt}`、待同步记录精确为 `{name,pendingSync:true}`。限定模式新关注只存 pending（不写 20/1 过滤统计）；取消既有全量关注后再关注只存 pending（不写 20/1，也不恢复已删 30/4）；未取消的全量快照/未完成关注缓存保持不变；限定模式待同步关注行 `data-pending-sync=true` 仍显示当前限定统计且不出现“待同步”文案。普通模式待同步关注 `.char-fav-stats` 精确显示「待同步」（`.char-fav-pending`、title 说明待同步）、`data-pending-sync=true`，当前页未命中保持 pending 不伪造数字；普通 GET 按名命中后 pending 转全量（隆沃尔德 30/4 + release/version/savedAt，无 `pendingSync`）、`data-pending-sync=false`、统计恢复全量；脏 pending（带 20/1）读取即清洗为待同步、命中后写干净全量。
      * release 切换一致性：Explore 限定搜索 409 → 强制重载挂起新 manifest 期间，`.ex` 的 `data-progress-scope-ready=false`、`data-completed-only=true`、绑定 A 与 manifest 不一致、旧结果/章节清空、0 搜索 GET/POST、0 角色请求；释放 release B 后 `scope-ready=true` 且 `data-progress-release===data-manifest-release===B`，仅 POST `{release:B,questIds:[]}`（不沿用 A ID/内容/无 GET），目录/结果空集指引、各 release 完成集隔离保留。CharacterBrowser 同样注入 409：`.char-dialog` 四属性在挂起期间 `scope-ready=false`、旧行/旧关注清空、0 GET/POST；恢复后 `progress-release===manifest-release===B`、只 POST B+`[]`、空集指引与 `只看已完成 · 共 0 位角色`，Explore 同步为 B 空集。阅读器切版：先以 A 打开 65637，目录强制重载挂起后释放为 release B（同名任务 65637 的 B 版标题/正文/choices 不同）→ App `readerKey` 含 release，阅读器重新挂载，展示 B 版标题/正文/choices（是/否）、重新请求 B catalog/quest/choices、`data-progress-bound=true`、无 gate/内部 locked、普通模式保持。
      * 限定清空确认：限定模式收藏/近期阅读清空按钮 aria 为「仅清空当前可见的收藏，未显示的收藏保留」「仅清空当前可见的近期阅读记录，未显示的记录保留」；确认文案为「确认仅清空当前可见的全部 N 条收藏？未显示的 M 条收藏将保留，退出只看已完成模式后可查看。此操作不可恢复。」（近期阅读同理）；确认按钮「确认仅清空可见」；N=可见数、M=隐藏数。确认近期阅读清空后仅移除可见 65637、隐藏 65638 保留在 localStorage、收藏存储不受影响；退出限定后隐藏的 65638 收藏/历史重新出现。普通模式 aria/确认/确认按钮文案保持原样（清空全部收藏 / 清空近期阅读历史；确认清空全部 N 条…不可恢复；确认清空），清空收藏/近期均清全部（含旧 release/未完成项）。
    - **四轮（`--round4` / `--round4-only`，第三迭代）**：依赖真实 `/api/story/appearances`、真实前置包与统一带选项/译文/前置发布根；真实数值仅在 `--real-api`/`--api-upstream`/`--base-url` 启用。
      * 出场接口契约 `/api/story/appearances`：GET/POST 同 URL 保留 speaker/chapter/page；真实数值（隆沃尔德 4 项 65637/65638/65690/65859 及各自 lines/beat；阿尔菲诺 533 / page27 13 / chapter2 2 / chapter5 22 / chapter1&69 0；贾可 21 / page2 69500 / chapter69 10；雅·修特拉 311）；空/未知/系统占位/旁白 total0；`missing_speaker`/`speaker_too_long`/`bad_chapter`/`bad_page`；限定 POST `[65637]`/`[65637,65638]`/`[65637,65646]`/`[]`、重复乱序、全量 5,215 IDs 与 GET 逐项一致；409/400/415/413/405 错误矩阵与校验顺序；错误后 GET 不变。
      * 前置包契约：`story/prerequisites/<release>.json` 真实全量 5,215 项；known all 4,046 / any 93 / none 853 / unknown 223（unknown 内 all 187 / any 7 / none 29）；结构精确 `{all,any,unknown}`、数组升序去重、ID 属于当前目录、all/any 互斥；样例 65637/65638/65646/65635/65564/65571/66049/68779/66557/66216/67001；同名 OR 分支 65564 的 65621/65659/65660 同名「冒险者入门」且纯 ID 保守闭包仅 `[65575]`（不包含三个分支、不按名合并）；65571 仅 `[65559,65583]`；unknown 68779/66557/66216/67001 停止且不采用已知 all/any；多选/已完成扣除闭包期望。
      * 角色出场列表与精确跳读：角色行「按任务」→ 出场视图（`.char-dialog[data-view="appearances"]`、`.appearance-panel[data-speaker/data-page/data-total/data-release/data-version/data-manifest-release]`；目录第 N 场/首句 1-based/台词/章节/aria/从首句跳读）；隆沃尔德 4 项顺序与跨章章节；贾可 21 项 2 页翻页与返回焦点；章节 69 隆沃尔德 3 项；点行 65638 beat3 → `#story/65638/3/<release>` 定位第 4 行；原点选角色筛选与关注筛选路径仍保留；**响应 release 与 manifest 不一致不误标**：旧合法 release 响应行展示且 `data-release/data-version` 保留原值，点击跳读保留 old `linkRelease`（hash `#story/.../old-release-e2e`），阅读器 `.sr-locator.is-release-mismatch`/「无法准确定位指定行」/note 含旧与当前 release、无 `.is-located`、不请求 old 静态资源、Reader 仅读取当前 manifest/catalog 至多 1 次；缺/非法 release → `出场任务加载失败`/`invalid payload`/`appearance-retry`、无行、`data-total=0`、`appearance-total=出场任务未载入`、无自动重试/无目录重载/无导航，恢复后重试成功。
      * 进度管理面板：入口/对话框/标题/范围/已选计数/筛选/全量 80 行 + 显示更多 160/全选/清空选择；65638 预览建议 `[65637]` 默认未勾选、直接确认仅标记 65638、仅本次撤销回滚且保留旧 release 桶；同名分支 65564 预览仅建议 `[65575]`（不列 65621/65659/65660）、取消预览后重进默认未勾选、勾选后确认标记 2 项且不标记任何分支；未知 68779 无建议 + 不明确/停止提示、不出现 68837、仅确认自身；多选 [65638,65646] 跨筛选保留选择、建议 `[65637,65640]`、默认仅标记所选 2 项；已有完成项保护（已完成前置不再建议 65637）、批量撤销、批量撤销后仅本次撤销恢复；无包 404 / 坏包 invalid 时提示并仍可手选批量标记与撤销。
      * 真实大图与全选 5215 预览（性能/不冻结/新文案）：真实 `70914`（闭包 962、unknown）与 `70343`（闭包 819、unknown）各自打开预览 **<2000ms** 且前置区渲染 200 行、无 pageerror/console；建议按目录顺序首 5 项 `66049 青叶的思考 / 69392 花蜜之路 / 66245 另类的招呼 / 66246 诱人的特产 / 66251 初次接触`、第 200 项 `67116 前往伊修加德`、隐藏第 201 项 67117 不渲染；`manager-prereq-lead`「以下是开始前必须先完成的任务；默认不勾选，勾选后才会随本次一并标记。」、小节标题「需要先完成的前置任务」、pill「前置」、溢出提示「仅显示前 200 项前置任务；未显示的不会自动勾选。」、未知 note「部分前置关系还不明确，可能还有未列出的前置，这里不继续猜测。需要的话可在任务列表中手动选择。」、预览内无重复 `manager-prereq-status`；默认全未勾选、确认仅 1 项、无 foot hint；勾选 1 个前置 → 确认 2 项 + `pm-foot-hint`「将一并标记已勾选的 1 项前置任务。」、取消勾选恢复。全选 5215：`manager-selected-count`「已选 5215 项」、打开预览 **<2000ms** 且仅渲染前 200 行、溢出提示「仅显示前 200 项，确认时仍会处理全部 5215 项。」、summary「将标记所选的 5215 项未完成任务。」、确认「确认标记 5215 项」、无 lead/note/前置行、空态「没有需要额外勾选的前置任务。」（全选早退不带 unknown/环提示）、无新增前置请求；取消 **<2000ms** 返回列表且仍保留已选 5215、不写入进度（当前 []、旧 release 桶不动）、清空选择归 0。
      * 输入法组合态 Esc 与 keyCode 229（不误关）：ProgressManager 列表筛选框 `Escape+isComposing:true`、`Escape+keyCode:229,isComposing:false`、`Process/keyCode:229`（window 层）均保持面板打开且焦点保持；预览标题/预览区派发 `isComposing` 与 `keyCode:229` 的 Esc 保持预览；真实 Esc 才在预览层返回列表并回焦 `manager-preview`、在列表层关闭并回焦 `progress-manager-open`。CharacterBrowser 出场视图与角色列表两层同样对 `isComposing`/`keyCode:229` 的 Esc 不退出/不关闭（`appearance-panel` 保持、`data-view=appearances`），真实 Esc 先后退出出场视图（回焦原 `char-appear-btn`）→ 关闭弹层（回焦 `character-entry`）。
      * 限定范围隔离：管理器只列当前 release 已完成项（无未完成任务名/ID/全库统计/前置区/无包请求）、筛选未完成 ID 无匹配、批量撤销+仅本次撤销、旧 release 桶不动、无 search/characters/appearances GET 回退；出场列表 POST 保留 speaker/page/body `{release,questIds}`、仅已完成项、不泄露未完成出场任务、无 GET/无前置请求、精确跳读；限定空出场（ids>0）→空态 + 退出只看已完成自动 GET 4 项；503 错误重试仍 POST（无 GET 回退）；限定响应旧 release → 响应层「已完成范围无效」进度错误（0 行/`data-total=0`/`appearance-total=出场任务未载入`/progress-reload+exit/仅 1 POST/无自动重载/不导航/hash 不变），错误内退出后普通 GET 恢复；限定响应非法 release → invalid payload 普通错误态（仅 retry，无 progress 按钮），恢复后重试/精确跳读；Reader 直达 `#story/<qid>`（无 beat）仅打开任务不误标、`#story/<qid>/<beat>` 缺 release 提示缺少版本标识且不误定位。
      * 限定异常响应（200 旧 release / 同版越界 questId）：限定搜索 200 旧 release → `results-progress-error`「已完成范围无效 / 检索结果版本与当前剧情目录不一致…」、0 `.ex-hit`、无旧任务/角色/台词、`.ex-results[data-release=""]`、summary 保留「只看已完成」+「检索未完成」、仅 `results-progress-reload`/`results-progress-exit`（无 `search-retry`）、1 POST（保留 q/page、body `{release,questIds:[65637]}`）/0 GET、无自动重试/无 manifest/catalog 重载；错误内退出只看已完成 → 自动 1 次普通 GET 重查成功（POST×1+GET×1），不改进度与旧桶。限定搜索同版越界 questId（混合允许项+越界项）→ 整包拒绝、desc「检索结果包含当前已完成范围之外的任务；…」、合法与越界项均不展示、无命中、仅进度按钮；点「重新载入目录」仍 POST 重查（第 2 次 POST、0 GET）不展示越界项。普通模式 200 旧 release 搜索照常展示（无进度错误/无范围标签、`data-release=old-release-e2e`、summary 含数据版本、1 GET/0 POST）。限定角色 200 旧 release → `character-error`「已完成范围无效 / 角色统计版本与当前剧情目录不一致…」、0 `.char-row`/`.char-fav-row`、`.char-total`「角色档案未载入」、仅 `char-progress-reload`/`char-progress-exit`（无 `character-retry`）、1 POST（body `{release,questIds:[65637]}`）/0 GET、无自动重试/无 manifest/catalog 重载、`ffxiv.characters.v1` 前后逐字节一致（既有全量+待同步记录不污染）、退出只看已完成自动 GET 重查成功；旧 release+`items:[]` 仍报进度错误不显示空态。限定出场同版越界 questId（混合合法+越界）→ `appearance-error`「已完成范围无效 / 出场任务包含当前已完成范围之外的任务…」、整包拒绝（合法/越界均无行、`data-total=0`、`appearance-total=出场任务未载入`）、仅 `appearance-progress-reload`/`appearance-progress-exit`、1 POST/0 GET、无自动重载/不导航/不关弹层，退出只看已完成自动 GET 重载 4 项。
      * 390px 移动键盘：进度管理 Enter 打开焦点落筛选、Tab 焦点循环、Space 勾选任务/前置、Enter 预览/确认/仅本次撤销、触控高度 ≥44px、Esc 预览→列表回焦预览按钮 / 列表→关闭回入口、无横向溢出；角色出场「按任务」入口 44×44、行高 ≥60、Enter 进入后焦点落返回、行 Enter 精确定位第 4 行、Esc 回角色列表并回焦原入口 / 再 Esc 关闭回角色入口、贾可分页上一页/下一页 ≥44×44 键盘翻页、无横向溢出。
      * 阅读器选项重构回归（StoryChoices 拆分后选择器/行为不变）：65637 beat3「是/否」+说明+纯静态无按钮/链接/输入/可聚焦元素+位于题干之后+每 (release,qid) 请求一次；67669 beat2 三选项、beat143 无选项且选项只在 beat2/126；限定模式已完成 65637 选项正常；未完成 65638 深链被 locked gate 拦截、不挂载阅读器且不请求/不显示 65638 choices。

## 截图与产物

- 默认输出目录 `/tmp/story-e2e-shots`（`--shots-dir` 可改）；每张路径会打印并写入 `INDEX.txt`。主要文件：
  - 响应式：`home-{360,390,768,1440}.png`、`results-*.png`、`reader-*.png`、`compare-*.png`
  - 主流程：`flow-01-home.png`、`flow-02-results.png`、`flow-03-reader-located.png`、`share-deeplink.png`、`flow-04-translation.png`、`flow-05-continue.png`、`flow-06-continue-reopened.png`、`flow-07-back-restored.png`、`flow-08-forward-reader.png`、`flow-09-compare.png`、`flow-10-compare-results.png`、`flow-11-compare-back.png`
  - 异常：`error-01-search.png`、`error-01-recovered.png`、`error-02-missing-story.png`、`error-03-reader-chunk.png`、`error-04-missing-release.png`、`error-05-release-mismatch.png`、`error-06-empty.png`
  - 二轮（`--round2`）：`r2-characters-list.png`、`r2-characters-filtered.png`、`r2-speaker-tracking.png`、`r2-shelf-open.png`、`r2-shelf-settings.png`、`r2-stale-favorite.png`、`r2-mobile-characters.png`、`r2-mobile-shelf.png`
  - 三轮（`--round3`）：`r3-scope-results.png`、`r3-reader-choices-65637.png`、`r3-choices-65646.png`、`r3-task45-favorite-sync.png`、`r3-task45-refollow-sync.png`、`r3-task45-release-switch-reader.png`（输出目录如 `/tmp/story-e2e-shots-round3*` / `/tmp/story-e2e-shots-task53*`）
  - 四轮（`--round4`）：`r4-appearances-longwoerde.png`、`r4-appearances-jia-ke-page2.png`、`r4-appearances-chapter69.png`、`r4-appearances-old-release.png`、`r4-manager-preview-prereq.png`、`r4-manager-same-name-preview.png`、`r4-manager-list.png`、`r4-manager-large-70914.png`、`r4-manager-large-70343.png`、`r4-manager-select-all-preview.png`、`r4-manager-restricted.png`、`r4-appearances-restricted.png`、`r4-appearance-oob-exit-recovered.png`、`r4-mobile-manager-preview.png`、`r4-mobile-appearances.png`、`r4-mobile-appearances-page2.png`（输出目录如 `/tmp/story-e2e-shots-round4*` / `/tmp/story-e2e-shots-task61*` / `/tmp/story-e2e-shots-task69*`）
- 截图前会等待平滑滚动稳定并移开鼠标（避免 hover 弹层入镜）；「滚动期间」的白块检查单独在不等待滚动结束时截图分析。
- 失败时尽量输出 `failure.png` 与未通过断言详情；默认清理临时构建目录（`--keep-temp` 保留）。
- 本地服务模式中 `/compare` 的旧多语后端（`/api/versions`、`*_data_by_data`）是本地 fixture，仅用于验证旧搜索 UI；`/api/story/search` 与 `/story/**` 在 `--real-api`/`--api-upstream` 下使用真实服务与真实剧情包/译文包。
- 最终全量回归（2026-12-26 21:21–21:29，真实 API + 统一第三迭代发布根 `/tmp/ffxiv-v2-release-iter3` 的 story/index/choices；定稿快照 mtimes 见上）：`--real-api --round4` **1445/1445 PASS（335.1s）**，0 外网请求、0 pageerror/意外 console 错误；临时构建 12.7s，未写仓库 `dist`；日志 `/tmp/task69-full-e2e.log`；截图 `/tmp/story-e2e-shots-task69-full/`（65 张 PNG + `INDEX.txt`，含 16 张 `r4-*.png` 及基线/二轮/三轮全套）。其中基线+二轮+三轮段 990 项与四轮段 455 项全部通过：round3 choices 回归在 `StoryChoices.vue`/`storyChoices.ts` 拆分后选择器/行为一致；四轮覆盖角色出场与精确跳读、进度管理批量预览/仅本次撤销、同名 OR 分支/未知前置、限定范围隔离、390px 移动键盘、「响应 release 与 manifest 不一致不误标」，以及本轮 4 项独立复核发现回归——① 真实 `70914`/`70343` 大图预览 **<2000ms**（200 行建议+未知提示+不冻结）、全选 5,215 预览/取消 **<2000ms** 且不写进度；② 输入法组合态 Esc / `keyCode 229` 在 ProgressManager 列表/预览与 CharacterBrowser 出场/列表均不误关，真实 Esc 层级与焦点回退正常；③ 限定搜索/角色 200 旧 release 整包拒绝（`results-progress-error`/`character-error`，0 旧命中/旧行、关注存储逐字节不变、单 POST/0 GET/无自动重载/无目录重载）；④ 限定搜索/出场同版越界 questId 整包拒绝（不展示任何合法/越界项、`appearance-total`「出场任务未载入」、单 POST/0 GET），退出只看已完成自动 GET 恢复；普通模式 200 旧 release 搜索/出场仍照常展示。`--round4-only` 独立跑 **455/455 PASS（118.3s，0 外网）**，日志 `/tmp/task69-round4-only.log`、截图 `/tmp/story-e2e-shots-task69-round4/`（16 张 `r4-*.png`）。旧三轮专项基线（991/864/416）与 task-45 回归结果保留于历史记录，以本次 `--round4` 为准。
