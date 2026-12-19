# 真实浏览器回归（task-17）

`story-e2e.mjs` 使用本机 **Playwright + Chromium** 对「Explore 首页 → 搜索 → 剧情阅读 → 分享/进度/对照 → 前进后退 → 对照页 → 异常」做真实浏览器回归。
测试只在系统临时目录做 Vite 构建与本地服务，不写仓库 `dist`、不改源码、不访问外网；默认拦截并中止所有非测试源 HTTP(S) 请求，最后断言外网请求数为 0。

## 本机环境

- Playwright（Node 包）：优先 `frontend/node_modules/playwright`，本机现有 `/tmp/pw/node_modules/playwright`（v1.65.2），也可用 `E2E_PLAYWRIGHT_MODULE` 指定。
- Chromium：默认扫描 `~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome`（本机为 `/vol1/@appshare/Harness/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome`），也可用 `E2E_CHROMIUM_PATH` 指定；Playwright 默认版本未安装，必须以本机 Chromium 可执行文件启动。
- 真实剧情包：默认 `/tmp/ffxiv-v2-story`（含 `manifest.json`、`<release>/catalog.json`、`quests/`、`translations/`），可用 `--story-dir` / `STORY_PKG` 指定。
- 真实检索索引（仅 `--real-api` / `--index-dir` 需要）：默认 `/tmp/ffxiv-v2-index`，可用 `--index-dir` / `STORY_INDEX_DIR` 指定。

## 运行方式

```bash
# 1) 自动拉起真实 apis/story_search.py（随机空闲端口，结束自动关闭），本地静态服务代理 /api/story/search
node frontend/tests/story-e2e.mjs --real-api --shots-dir /tmp/story-e2e-shots

# 2) 使用已启动的真实 story_search 服务（先自行启动，例如 8787；脚本不负责关闭它）
node frontend/tests/story-e2e.mjs --api-upstream http://127.0.0.1:8787

# 3) 纯本地样例服务（默认模式）：临时构建 + 本地 /api/story/search 用真实剧情包建索引 +
#    /story 静态包 + /api/versions 等旧多语后端 fixture（只用于 /compare 旧搜索）
node frontend/tests/story-e2e.mjs --shots-dir /tmp/story-e2e-shots-mock

# 4) 直接测试已有站点（不再临时构建/起本地服务；需站点同时提供前端、/api/story/search 与 /story）
node frontend/tests/story-e2e.mjs --base-url http://127.0.0.1:8787/
```

常用选项：`--dist DIR` 复用已有构建目录（不改它）、`--no-legacy-mock` 不提供旧后端 mock、`--widths 360,390,768,1440`、`--keep-temp`、`--help`。
环境变量：`E2E_ALLOW_ORIGINS`（逗号分隔，额外允许的本地源；默认只允许测试源，其余外网一律拦截）、`E2E_STORY_SEARCH_PATH`（默认 `/api/story/search`）、`E2E_SHOTS_DIR`、`E2E_BASE_URL`、`E2E_API_UPSTREAM`。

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

## 截图与产物

- 默认输出目录 `/tmp/story-e2e-shots`（`--shots-dir` 可改）；每张路径会打印并写入 `INDEX.txt`。主要文件：
  - 响应式：`home-{360,390,768,1440}.png`、`results-*.png`、`reader-*.png`、`compare-*.png`
  - 主流程：`flow-01-home.png`、`flow-02-results.png`、`flow-03-reader-located.png`、`share-deeplink.png`、`flow-04-translation.png`、`flow-05-continue.png`、`flow-06-continue-reopened.png`、`flow-07-back-restored.png`、`flow-08-forward-reader.png`、`flow-09-compare.png`、`flow-10-compare-results.png`、`flow-11-compare-back.png`
  - 异常：`error-01-search.png`、`error-01-recovered.png`、`error-02-missing-story.png`、`error-03-reader-chunk.png`、`error-04-missing-release.png`、`error-05-release-mismatch.png`、`error-06-empty.png`
- 截图前会等待平滑滚动稳定并移开鼠标（避免 hover 弹层入镜）；「滚动期间」的白块检查单独在不等待滚动结束时截图分析。
- 失败时尽量输出 `failure.png` 与未通过断言详情；默认清理临时构建目录（`--keep-temp` 保留）。
- 本地服务模式中 `/compare` 的旧多语后端（`/api/versions`、`*_data_by_data`）是本地 fixture，仅用于验证旧搜索 UI；`/api/story/search` 与 `/story/**` 在 `--real-api`/`--api-upstream` 下使用真实服务与真实剧情包/译文包。
