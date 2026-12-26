# 真实浏览器回归（task-17 / task-35 二轮扩展 / task-43 三轮扩展）

`story-e2e.mjs` 使用本机 **Playwright + Chromium** 对「Explore 首页 → 搜索 → 剧情阅读 → 分享/进度/对照 → 前进后退 → 对照页 → 异常」做真实浏览器回归（基线 147 项）。
`--round2` 追加二轮回归：角色档案/关注与结果说话人追踪、阅读器收藏/近期阅读与清空确认、阅读设置刷新、损坏/旧版 localStorage 降级、390px 移动端键盘导航与触控尺寸；`--round2-only` 可只跑二轮用于开发迭代；全量验收为「基线 147 + 二轮」。
`--round3` 追加三轮回归：**只看已完成范围隔离**（Explore 目录/章节/搜索/角色与关注/继续阅读、阅读器目录/前后任务/完成标记/收藏与历史、深链 gate、对照页遮挡、空集与移除、旧 release 隔离、409 自动重载与 400 错误态、切换竞态、禁用/损坏/非法存储容错）、**65637 原始选项**（真实 choices 包、多组/无包/损坏降级），以及 **task-45 回归**（限定模式新关注/重新关注统计隔离与待同步、普通模式同步全量、Explore/角色档案/阅读器 release 切换一致性、限定清空确认仅清可见项与隐藏保留）；`--round3-only` 可只跑三轮用于并行开发；全量验收为「基线 147 + 二轮 + 三轮」，`--round3` 已自动包含二轮。
三轮依赖真实发布数据（release `2026-10-06-0000-0000-e110787316f16da030b7`、真实 total 10/26/20 等）与选项包，请配合 `--real-api` 及带选项发布根（或 `--choices-dir`）运行；纯本地 mock/其它 release 不适合三轮真实数值断言。
当前实测（2026-12-26 14:44，真实 API + 统一带选项/译文发布根 `/tmp/ffxiv-v2-release-choices` 的 story/index/choices；测试快照 Explore 14:26:10 / CharacterBrowser 14:29:53 / App 14:34:10 / StoryReader 14:33:45 / ReadingShelf 14:32:33 / readingShelf.ts 00:32:17 / progress.ts 00:54:59 / dark.ts 01:42:30；task-50/51 最终 mtime 已由 shell/reader 确认）：
- `--real-api --round3` 全量 **991 项通过 / 0 失败**（332.2s，0 外网请求；= 基线 147 + 二轮 + 三轮，0 pageerror/意外 console 错误；三轮段 543 项，含 task-45 新增回归 127 项）。
- 分阶段实测：`favstats` 47/47；`reader,release,clear` 148/148；`--round3-only` 此前基线 416 项；`--real-api --round2-only` 303/303（46.0s）；`--real-api --round2` 旧根 449 项；默认本地 mock `--round2-only` 292 项（跳过真实数值断言）。
测试只在系统临时目录做 Vite 构建与本地服务，不写仓库 `dist`、不改源码、不访问外网；默认拦截并中止所有非测试源 HTTP(S) 请求，最后断言外网请求数为 0。

## 本机环境

- Playwright（Node 包）：优先 `frontend/node_modules/playwright`，本机现有 `/tmp/pw/node_modules/playwright`（v1.65.2），也可用 `E2E_PLAYWRIGHT_MODULE` 指定。
- Chromium：默认扫描 `~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome`（本机为 `/vol1/@appshare/Harness/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome`），也可用 `E2E_CHROMIUM_PATH` 指定；Playwright 默认版本未安装，必须以本机 Chromium 可执行文件启动。
- 真实剧情包：默认 `/tmp/ffxiv-v2-story`（含 `manifest.json`、`<release>/catalog.json`、`quests/`、`translations/`），可用 `--story-dir` / `STORY_PKG` 指定。
- 真实检索索引（仅 `--real-api` / `--index-dir` 需要）：默认 `/tmp/ffxiv-v2-index`，可用 `--index-dir` / `STORY_INDEX_DIR` 指定。
- 真实选项包（仅三轮需要）：`/tmp/ffxiv-v2-choices/<release>/<qid>.json`（task-39 导出，872 文件/881 行/2054 选项）；已并入新发布根 `/tmp/ffxiv-v2-release-choices/story`（task-44，`story` 指向 current/view，同根含 7.58 译文与 `choices/<release>/`；原 `/tmp/ffxiv-v2-release` 未被修改）。e2e 本地服务优先把 `/story/choices/*` 映射到 `--choices-dir` / `STORY_CHOICES_DIR`（默认 `/tmp/ffxiv-v2-choices`），不存在时回退 `<story-dir>/choices`。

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

# 2) 使用已启动的真实 story_search 服务（先自行启动，例如 8787；脚本不负责关闭它）
node frontend/tests/story-e2e.mjs --api-upstream http://127.0.0.1:8787

# 3) 纯本地样例服务（默认模式）：临时构建 + 本地 /api/story/search 用真实剧情包建索引 +
#    /story 静态包 + /api/versions 等旧多语后端 fixture（只用于 /compare 旧搜索）
node frontend/tests/story-e2e.mjs --shots-dir /tmp/story-e2e-shots-mock

# 4) 直接测试已有站点（不再临时构建/起本地服务；需站点同时提供前端、/api/story/search 与 /story）
node frontend/tests/story-e2e.mjs --base-url http://127.0.0.1:8787/
```

常用选项：`--dist DIR` 复用已有构建目录（不改它）、`--no-legacy-mock` 不提供旧后端 mock、`--round2` 追加二轮、`--round2-only` 只跑二轮、`--round3` 全量（基线+二轮+三轮）、`--round3-only` 只跑三轮、`--choices-dir DIR` 选项包根（默认 `/tmp/ffxiv-v2-choices`）、`--widths 360,390,768,1440`、`--keep-temp`、`--help`。
环境变量：`E2E_ALLOW_ORIGINS`（逗号分隔，额外允许的本地源；默认只允许测试源，其余外网一律拦截）、`E2E_STORY_SEARCH_PATH`（默认 `/api/story/search`）、`E2E_STORY_CHARACTERS_PATH`（默认 `/api/story/characters`）、`STORY_CHOICES_DIR`（同 `--choices-dir`）、`E2E_ROUND3_STAGES`（仅调试：逗号分隔阶段过滤，可选 `api,gate,home,explore,reader,choices,storage,race,favstats,release,clear`，默认全部）、`E2E_SHOTS_DIR`、`E2E_BASE_URL`、`E2E_API_UPSTREAM`。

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

## 截图与产物

- 默认输出目录 `/tmp/story-e2e-shots`（`--shots-dir` 可改）；每张路径会打印并写入 `INDEX.txt`。主要文件：
  - 响应式：`home-{360,390,768,1440}.png`、`results-*.png`、`reader-*.png`、`compare-*.png`
  - 主流程：`flow-01-home.png`、`flow-02-results.png`、`flow-03-reader-located.png`、`share-deeplink.png`、`flow-04-translation.png`、`flow-05-continue.png`、`flow-06-continue-reopened.png`、`flow-07-back-restored.png`、`flow-08-forward-reader.png`、`flow-09-compare.png`、`flow-10-compare-results.png`、`flow-11-compare-back.png`
  - 异常：`error-01-search.png`、`error-01-recovered.png`、`error-02-missing-story.png`、`error-03-reader-chunk.png`、`error-04-missing-release.png`、`error-05-release-mismatch.png`、`error-06-empty.png`
  - 二轮（`--round2`）：`r2-characters-list.png`、`r2-characters-filtered.png`、`r2-speaker-tracking.png`、`r2-shelf-open.png`、`r2-shelf-settings.png`、`r2-stale-favorite.png`、`r2-mobile-characters.png`、`r2-mobile-shelf.png`
  - 三轮（`--round3`）：`r3-scope-results.png`、`r3-reader-choices-65637.png`、`r3-choices-65646.png`、`r3-task45-favorite-sync.png`、`r3-task45-refollow-sync.png`、`r3-task45-release-switch-reader.png`（输出目录如 `/tmp/story-e2e-shots-round3*` / `/tmp/story-e2e-shots-task53*`）
- 截图前会等待平滑滚动稳定并移开鼠标（避免 hover 弹层入镜）；「滚动期间」的白块检查单独在不等待滚动结束时截图分析。
- 失败时尽量输出 `failure.png` 与未通过断言详情；默认清理临时构建目录（`--keep-temp` 保留）。
- 本地服务模式中 `/compare` 的旧多语后端（`/api/versions`、`*_data_by_data`）是本地 fixture，仅用于验证旧搜索 UI；`/api/story/search` 与 `/story/**` 在 `--real-api`/`--api-upstream` 下使用真实服务与真实剧情包/译文包。
- 最终全量回归（2026-12-26 14:38–14:44，真实 API + `/tmp/ffxiv-v2-release-choices` 的 story/index/choices）：`--real-api --round3` **991/991 PASS（332.2s）**，0 外网请求、0 pageerror/意外 console 错误；临时构建 41.8s，未写仓库 `dist`；日志 `/tmp/task53-full-e2e.log`；截图 `/tmp/story-e2e-shots-task53/`（49 张 PNG + `INDEX.txt`，含 `r3-task45-favorite-sync.png`、`r3-task45-refollow-sync.png`、`r3-task45-release-switch-reader.png` 及基线/二轮/既有三轮全套）。基线 147 与二轮 303 在新阅读器/choices 下全部通过；仅移动端键盘用例进入无选项包任务 66047 时放行预期 `choices/66047.json` 404 资源日志（无选项/无 UI 错误）。`composables/dark.ts` 修复后禁用存储场景零 console/page 错误，三轮已去掉 SecurityError 豁免并严格断言。task-45 回归（关注统计隔离/待同步、Explore+角色档案+阅读器 release 切换、限定清空确认文案与隐藏保留）在 shell task-50 / reader task-51 最终版上全部通过；`reader,release,clear` 与 `favstats` 分阶段结果见上。
