# FFXIV 2.0 候选分支说明

> 2.0 候选分支已推送 GitHub，尚未部署线上。下方为原 1.x 文档，保留原文。

- **入口与阅读**：`#/` 为面向玩家的「艾欧泽亚剧情志」首页（台词/任务名检索、角色/章节筛选、本地剧情目录）；`#/compare` 为旧版多语/版本对照（仅普通模式）；`#/log` 为更新日志；`#/story/<qid>[/<beat>[/<release>]]` 为阅读器深链。阅读器支持定位原句、按需日/英对照、阅读书架与阅读偏好。
- **角色档案**：探索页「角色档案」按说话人名称（规范化）聚合，展示台词数与任务数，支持名称子串搜索、章节限定与每页 20 条；可关注常看角色到本机（上限 50）。点选角色即将该名字作为说话人筛选检索；档案只展示名称与统计，不展示正文或任务标题。
- **阅读书架**：阅读器本机保存收藏的具体行（上限 100 条，按行去重、新收藏置顶）、近期阅读任务（上限 12 个，按任务去重，可跳回/删除）与字号/行距/主题偏好；收藏和近期阅读清空需确认；旧 release 记录会标记旧版本。开启「只看已完成」时书架只显示已完成范围内的条目，清空按钮显示「清空可见」，仅清除当前可见项并在确认中提示隐藏项数量，隐藏的未完成项记录保留在本机；普通模式仍为清空全部。数据仅保存在当前浏览器，无账号同步。
- **只看已完成**：手动把任务标记为已完成（探索页目录/检索结果与阅读器内可标记、撤销），不自动推断游戏进度；记录按 release 隔离，只有成功载入目录后才绑定当前 release。开启后，探索页目录/章节/搜索/角色与关注/继续阅读、阅读器目录/前后任务/收藏与近期、深链与旧对照页均只允许当前 release 的已完成任务（未完成深链只显示提示且不加载正文，对照页显示遮罩）；空集有引导，可随时退出模式恢复普通使用。
- **完成限定请求**：开启「只看已完成」时，检索与角色查询保留原 query 参数，改为同 URL `POST application/json`，请求体 `{release, questIds}`；空数组返回空结果，过期 release 返回 409 `stale_release`，非法/未知任务 ID 返回 400 `bad_quest_ids`，**绝不回退全库**；统计、角色聚合与分页均在限定范围内计算。正常模式仍为 GET；请求体上限 1 MiB，支持当前 release 全部 5,215 个任务 ID。
- **无存储时限制**：`localStorage` 被禁用或不可用不影响普通搜索/阅读；进度标记与「只看已完成」仅在当前页面内存生效，刷新后回到默认普通模式；收藏、近期阅读与阅读偏好只在当前页面有效并提示无法访问本机存储。损坏或非法存储数据会回退默认/保留合法项并提示，不会崩溃。
- **原文选项**：可选静态叠加包 `story/choices/<release>/<qid>.json`（当前真实数据 872 任务 / 881 组 / 2,054 条选项）在 kind2 题干下纯展示原始选项（如 65637 beat 3 为“是”“否”），并注明“条件与分支未还原”；不修改旧 beat、不推测回答、条件或分支，缺包/404/格式异常静默不影响正文。
- **数据与构建**：按 [docs/2.0.md](docs/2.0.md) 用 `scripts/story_release.py` 构建发布根（`story/` 静态包与 `index/` 稳定索引；可选译文与 `--with-choices` 选项包）；前端生产构建需同源 `GET/POST /api/story/search` 与 `/api/story/characters`（`VITE_STORY_API` 为构建期覆盖）；旧对照页仍依赖 `VITE_BACKEND_URL` 指向的旧版搜索后端。
- **回归入口**：`frontend/tests/story-e2e.mjs` 提供真实浏览器回归：`--round2` 覆盖角色档案/关注与阅读书架/设置；`--round3` 覆盖已完成范围隔离与 65637 原文选项（含二轮与基线；`--round3-only` 只跑三轮；需 `--real-api`、真实发布根及含 `choices/` 的静态包）；详见 [frontend/tests/README.md](frontend/tests/README.md)。
- **文档**：[docs/2.0.md](docs/2.0.md)（功能、发布/接入/预览/升级回滚总入口）、[docs/story-search.md](docs/story-search.md)（检索、角色与限定接口）、[docs/story-import.md](docs/story-import.md)（剧情导出与译文）、[docs/story-choices.md](docs/story-choices.md)（选项包）、[docs/search-import.md](docs/search-import.md)（旧版搜索版本导入）。
- **状态**：2.0 候选分支已推送 GitHub，尚未部署线上。

---

# 介绍

## 最终幻想14文本搜索器

搜索游戏内各种剧情文本，对 [https://strings.wakingsands.com/](https://strings.wakingsands.com/) 拙劣的模仿，并添加了一些无用的功能。

### 特性

- 支持四种搜索方式：
  - **关键词匹配搜索**：返回包含输入关键词的内容（按分词命中）
  - **相似搜索**：按相关度从高到低返回相似内容
  - **短语精确搜索**：返回包含与输入完全一致短语的内容
  - **完全等值搜索**：返回整段文本与输入逐字完全相等的条目
- 支持自定义搜索版本
- 支持自定义搜索语言
- 支持跨版本搜索对比
- 用户界面语言切换（中文，英语）

### 部署地址

[https://ffxivtext.arkady14.site/](https://ffxivtext.arkady14.site/)

*部署在最便宜的服务器上，速度就莫期待了:)
**优化了下，好像快多了！

---

# Introduction

## Final Fantasy XIV Text Searcher

A tool for searching various story/dialogue texts in the game, a lame imitation of [https://strings.wakingsands.com/](https://strings.wakingsands.com/), with some additional useless features.

### Features
- Four search modes:
  - **Keyword Match**: entries containing the keywords of your input
  - **Similar (by relevance)**: entries ranked by relevance to your input
  - **Exact Phrase**: entries containing your input as an exact phrase
  - **Exact Match** : entries whose entire text equals your input exactly
- Allows custom search versions
- Supports custom search languages
- Enables cross-version search
- Multi-language user interface (currently supports Chinese and English)

### Deployment

[https://ffxivtext.arkady14.site/](https://ffxivtext.arkady14.site/)

*Hosted on the cheapest server, so don't expect any performance :)
**Optimized, seems a lot faster!
