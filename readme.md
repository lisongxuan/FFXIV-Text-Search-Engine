# FFXIV 2.0 候选分支说明

> 2.0 候选分支已推送 GitHub，尚未部署线上。下方为原 1.x 文档，保留原文。

- **入口与阅读**：`#/` 为面向玩家的「艾欧泽亚剧情志」首页（台词/任务名检索、角色/章节筛选、本地剧情目录）；`#/compare` 为旧版多语/版本对照（仅普通模式）；`#/log` 为更新日志；`#/story/<qid>[/<beat>[/<release>]]` 为阅读器深链。阅读器支持定位原句、按需日/英对照、阅读书架与阅读偏好。
- **角色档案与按任务出场**：探索页「角色档案」按说话人名称（规范化）聚合，展示台词数与任务数，支持名称子串搜索、章节限定与每页 20 条；可关注常看角色到本机（上限 50）。点选角色即将该名字作为说话人筛选检索；角色列表本身只展示名称与统计，不展示台词正文或任务标题。每行「按任务」进入独立「按任务浏览 `<角色名>`」视图，按目录首次出场顺序列出出场任务（20 条/页），标注「目录第 N 场」、台词数与「首句：第 beat+1 行」（beat 为零基首次合格台词位置），点击整行从首次合格台词（首句）精确跳读；出场视图只展示任务名/章节/台词数与首句位置，不展示台词正文；普通模式旧/缺失来源版本只打开任务不误标行号，限制模式要求任务已完成且来源版本与当前目录一致，否则拒绝跳读。
- **阅读书架**：阅读器本机保存收藏的具体行（上限 100 条，按行去重、新收藏置顶）、近期阅读任务（上限 12 个，按任务去重，可跳回/删除）与字号/行距/主题偏好；收藏和近期阅读清空需确认；旧 release 记录会标记旧版本。开启「只看已完成」时书架只显示已完成范围内的条目，清空按钮显示「清空可见」，仅清除当前可见项并在确认中提示隐藏项数量，隐藏的未完成项记录保留在本机；普通模式仍为清空全部。数据仅保存在当前浏览器，无账号同步。
- **只看已完成**：手动把任务标记为已完成（探索页目录/检索结果、阅读器内可标记、撤销；「管理进度」面板可筛选/多选/预览确认批量标记或撤销），不自动推断游戏进度；记录按 release 隔离，只有成功载入目录后才绑定当前 release。开启后，探索页目录/章节/搜索/角色与关注/按任务出场/进度管理/继续阅读、阅读器目录/前后任务/收藏与近期、深链与旧对照页均只允许当前 release 的已完成任务（未完成深链只显示提示且不加载正文，对照页显示遮罩）；空集有引导，可随时退出模式恢复普通使用。
- **进度管理与前置建议**：「管理进度」面板支持按任务名或 ID 筛选、多选、预览确认批量标记/撤销；「仅撤销本次批量操作」只保留当前面板内最近一次实际产生变更的批次，要求同一 release、预览已关闭且当前完成集合严格等于该批操作后的快照（期间任何单任务/其它批次/范围变化即失效或拒绝，不改动其它进度）。普通模式可选静态前置包 `story/prerequisites/<release>.json`：`all`=AND 全部必经、`any`=OR 任选其一（互斥、最多一项非空）；真实 5,215 个目录任务中 `all` 4,046 / `any` 93 / 无前置 853 / `unknown` 223（非当前目录 prev ID 164 个 + `lock` 59 个；194 个含已知部分、29 个两数组为空）。建议在标记预览中默认不勾选、仅显式勾选计入确认，遇 unknown/缺条目/非法引用/环即停止且不采用 unknown 部分列表、不按名字猜同名分支；无包/404/坏包仍可手选。限制模式只列出并管理已完成任务，不请求/展示前置建议，不暴露未完成任务。
- **完成限定请求**：开启「只看已完成」时，检索、角色与角色出场查询保留原 query 参数，改为同 URL `POST application/json`，请求体 `{release, questIds}`；空数组返回空结果，过期 release 返回 409 `stale_release`，非法/未知任务 ID 返回 400 `bad_quest_ids`，**绝不回退全库**；统计、角色聚合、出场任务与分页均在限定范围内计算。正常模式仍为 GET；请求体上限 1 MiB，支持当前 release 全部 5,215 个任务 ID。
- **无存储时限制**：`localStorage` 被禁用或不可用不影响普通搜索/阅读；进度标记与「只看已完成」仅在当前页面内存生效，刷新后回到默认普通模式；收藏、近期阅读与阅读偏好只在当前页面有效并提示无法访问本机存储。损坏或非法存储数据会回退默认/保留合法项并提示，不会崩溃。
- **原文选项**：可选静态叠加包 `story/choices/<release>/<qid>.json`（当前真实数据 872 任务 / 881 组 / 2,054 条选项）在 kind2 题干下纯展示原始选项（如 65637 beat 3 为“是”“否”），并注明“条件与分支未还原”；不修改旧 beat、不推测回答、条件或分支，缺包/404/格式异常静默不影响正文。
- **数据与构建**：按 [docs/2.0.md](docs/2.0.md) 用 `scripts/story_release.py` 构建发布根（`story/` 静态包与 `index/` 稳定索引；可选译文、`--with-choices` 选项包与 `--with-prerequisites` 前置包）。`--with-prerequisites` 复用 `scripts/story_prerequisites.py` 生成全部目录任务的 `story/prerequisites/<release>.json` 并只读校验，build 名追加 `--pr-<摘要前8位>`，`release.json` 记录前置包摘要/统计；回滚/切换会先完整校验目标 build（含前置包），目标损坏或摘要不一致则拒绝且不改 current，回滚到无前置包的旧 build 时按 disabled 兼容；当前 release 无前置包时 `/story/prerequisites/<release>.json` 为 404、非当前 release 取最近带包保留 build，旧版本缺少对应元数据/目录时按 disabled 兼容，`verify`/`activate`/`rollback`/`repair` 均覆盖前置包（详见 [docs/story-prerequisites.md](docs/story-prerequisites.md)）。前端生产构建需同源 `GET/POST /api/story/search`、`/api/story/characters` 与 `/api/story/appearances`（`VITE_STORY_API` 为构建期覆盖）；旧对照页仍依赖 `VITE_BACKEND_URL` 指向的旧版搜索后端。
- **回归入口**：`frontend/tests/story-e2e.mjs` 提供真实浏览器回归：`--round2` 覆盖角色档案/关注与阅读书架/设置；`--round3` 覆盖已完成范围隔离与 65637 原文选项；`--round4` 全量（基线+二轮+三轮+四轮）覆盖角色按任务出场与首句跳读、进度管理预览/单次撤销、保守前置建议/同名分支/unknown、真实大图/全选预览性能与输入法组合态 Esc/229、限定隔离及 200 旧响应/越界 questId 拒绝、移动键盘，`--round4-only` 仅四轮；真实环境实测（2026-12-26）`--real-api --round4` **1445/1445 通过（335.1s，0 失败；0 外网/0 意外 console）**，`--round4-only` **455/455 通过（118.3s）**；四轮可用 `--prereqs-dir` 指定前置包根（默认 `<story-dir>/prerequisites`），阶段明细与最新结果见 [frontend/tests/README.md](frontend/tests/README.md) 与当次运行；真实数据验收需 `--real-api`、真实发布根及对应译文/选项/前置包。
- **文档**：[docs/2.0.md](docs/2.0.md)（功能、发布/接入/预览/升级回滚总入口）、[docs/story-search.md](docs/story-search.md)（检索、角色、出场与限定接口）、[docs/story-prerequisites.md](docs/story-prerequisites.md)（任务前置包、223 unknown 边界与进度建议）、[docs/story-import.md](docs/story-import.md)（剧情导出与译文）、[docs/story-choices.md](docs/story-choices.md)（选项包）、[docs/ci.md](docs/ci.md)（离线持续集成）、[docs/staging.md](docs/staging.md)（隔离预发布演练）、[docs/search-import.md](docs/search-import.md)（旧版搜索版本导入）。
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
