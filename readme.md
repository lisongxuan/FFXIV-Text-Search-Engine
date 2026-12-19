# FFXIV 2.0 本地候选版

> 本地 2.0 分支候选版归档说明；下方为原 1.x 文档，保留原文。

- **入口**：`#/` 为面向玩家的「艾欧泽亚剧情志」剧情检索首页（台词/任务名/关键词 + 角色/章节筛选、本地剧情目录）；`#/compare` 保留旧版多语/版本对照搜索，`#/log` 保留更新日志；`#/story/<qid>[/<beat>[/<release>]]` 为阅读器深链；点开命中即可在剧情阅读器中定位原句并按需对照日/英译文。
- **运行依赖**：前端生产构建产物 + `${BASE}story/` 静态剧情/译文包 + 同源 `GET /api/story/search` 检索服务（默认 `/api/story/search`，可在构建期用 `VITE_STORY_API` 覆盖）；旧对照页仍依赖 `VITE_BACKEND_URL` 指向的旧版搜索后端。
- **数据与发布根**：按 [docs/2.0.md](docs/2.0.md) 用 `scripts/story_release.py` 构建发布根，其 `story/` 与 `index/` 分别作为静态包与稳定索引视图；验收态示例为 `/tmp/ffxiv-v2-release`，生产请以真实来源版本新建干净发布根，勿复用验收测试版本。
- **文档**：[docs/2.0.md](docs/2.0.md)（发布/接入/预览/升级回滚总入口）、[docs/story-search.md](docs/story-search.md)（检索服务与索引）、[docs/story-import.md](docs/story-import.md)（剧情导出与译文）、[docs/search-import.md](docs/search-import.md)（旧版搜索版本导入）。
- **状态**：本地 2.0 候选版；未推送、未合并、未部署线上。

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
