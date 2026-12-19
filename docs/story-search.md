# 剧情检索服务与离线索引（`apis/story_search.py`）

本文档说明 2.0 剧情检索的**离线索引构建 CLI**与**独立 Flask WSGI 服务**。它读取
task-5 导出的版本化剧情静态包（`story/manifest.json` + `story/<release>/catalog.json`
+ `story/<release>/quests/<id>.json`），生成独立的 SQLite 索引，并提供
`GET /api/story/search` 给 `Explore.vue` 使用。服务不连接 MySQL、不联网、不依赖旧
`apis/app.py`。

| 文件 | 说明 |
| --- | --- |
| `apis/story_search.py` | 索引构建/校验/服务（唯一实现；标准库 + Flask） |
| `apis/test_story_search.py` | 离线单元测试（合成静态包；`unittest`，共 28 项，含指针切换竞态/复用策略/损坏输入注入测试） |
| `docs/story-search.md` | 本文档（契约、操作、验收、限制） |

运行测试/CLI 建议使用仓库自带虚拟环境（含 Flask 3.1）：

```bash
# 在 FFXIV-Text-Search-Engine/ 下
apis/.venv/bin/python -m unittest apis/test_story_search.py -v
```

---

## 1. API 契约（与 `Explore.vue` / task-12 对齐）

### 1.1 请求

```http
GET /api/story/search?q=关键词&speaker=角色名&chapter=数字章节ID&page=1
```

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `q` | 二选一 | 关键词；**覆盖所有有文本的剧情条目**（对白 kind3、过场台词 kind8、日志 kind0、待办 kind1、选项 kind2、任务标题 kind5 等）。字面子串匹配，1 个字符也有效；最多 **200 字符**（按 URL 解码后的 Python 字符数，含首尾空白）。 |
| `speaker` | 二选一 | 角色名；**折叠后精确匹配** `speaker`（去首尾空白、空白折叠、小写），不做前缀/别名/模糊匹配。最多 **100 字符**。可用于只按角色浏览（无 `q`）。 |
| `chapter` | 否 | 精确限定一个章节/分类篇 ID（主线章节 1..204、分类篇 10001..10063；必须存在于索引）。**仅作范围限定，不代表剧情进度/防剧透**（见 §1.3）。空串视为未提供。 |
| `page` | 否 | 从 1 开始，正整数；默认 1；上限 `1_000_000_000`。每页固定 **20** 条。 |

- `q` 与 `speaker` **至少一个**在折叠后非空；仅空白视为未提供。二者同时提供时取交集。
- `q` 与 `speaker` **互不替代**：`q` 只搜条目正文（不搜 `speaker` 字段）；按角色检索请使用
  `speaker`。`speaker` 也不搜正文。
- 未知查询参数忽略；重复参数取第一个值；不提供 CORS 之外的额外鉴权（只读公开接口）。

### 1.2 成功响应

`200 application/json; charset=utf-8`，字段固定且顺序如下：

```json
{
  "release": "2026-10-06-0000-0000-e110787316f16da030b7",
  "version": "2026.10.06.0000.0000",
  "total": 2045,
  "page": 1,
  "items": [
    {
      "questId": 66047,
      "questName": "英雄之卵",
      "chapterId": 2,
      "chapterTitle": "重生之境2",
      "beat": 10,
      "kind": 8,
      "speaker": "阿尔菲诺",
      "text": "(-!K？？？？阿尔菲诺-)请看在劳班总帅身后的那面乌尔达哈……"
    }
  ]
}
```

- `release` / `version`：来自索引绑定的静态包 manifest；与 `Explore.vue` 本地
  `story/manifest.json` 不一致时前端显示版本提示。
- `total`：满足本次 `q`/`speaker`/`chapter` 条件的**总条数**（不是本页条数）。
- `page`：回显请求页；超出末页时 `items` 为 `[]`、`total` 不变（仍为 200）。
- `items`：每页最多 20 条。`beat` 是该任务在静态包 `quests/{questId}.json` 的
  `beats` 数组中的**零基下标**（不是检索结果序号），可直接用于
  `StoryReader` 的 `beat` / `#story/<questId>/<beat>`。
- `kind` 沿用静态包 beat 类型：0 日志、1 待办、2 选项、3 对白、4 过场标记、5 任务开始
  （文本=任务名）、6 任务结束、7 CG 标记、8 过场台词。当前索引只包含**有正文**的
  beat（kind 0/1/2/3/5/8；kind 4/6/7 无正文；若未来包中有正文的 4/7 也会入索引）。
- 同任务/不同任务的相同文本行均**逐条保留**（每一条都是可精确定位的原始 beat），不做去重。

### 1.3 排序、范围与“防剧透”边界

- **排序固定为剧情顺序 `bid`**：`catalog.chapters` 顺序 → 章节内 `quests` 顺序 →
  `beats` 顺序。分页稳定、可复现；同一页重复请求结果一致。不按相关性重排。
- `chapter` 只限制到指定章节/分类篇；**章节顺序不是剧情时间顺序**：例如第 1 章
  rank 346..589，第 69 章「双剑师任务」rank 含 8 与 1287..1346（RPG 职业/支线穿插）。
  因此本契约不把 `chapter` 宣称为“防剧透进度”。如需按玩家进度屏蔽后续章节，应由
  上层保存进度或另行设计进度参数；当前实现不含 rank/进度字段。
- 排序/分页均按单次索引快照；索引在重建/切换 release 时指针原子切换。

### 1.4 文本折叠与匹配细节

为保证中文/多行正文的字面检索稳定，匹配双方使用同一折叠函数：

1. 连续 Unicode 空白（含换行 `\n`、制表符、全角空格 `\u3000`）折叠为单个 ASCII 空格；
2. 去首尾空白；
3. Unicode 小写（`str.lower()`）。

因此：

- 原文换行处的检索可以用空格跨行命中（如原文 `仓库，\n非工作人员` 可被
  `仓库， 非工作人员` 命中）；**不删除标点**：`仓库，非工作人员` 不命中。
- ASCII 大小写不敏感（`UPPER Case ABC` 可被 `upper case abc` 命中）。
- 标点、全角/半角符号、私用区图标字符（如 `\ue0be`）按原码点参与匹配，不做同义/
  图标替换；查询与原文都必须一致出现。
- 不做分词、不做同义词/模糊/近似匹配；`q` 是折叠后的**字面子串**。
- 内部实现：文本折叠后按 Unicode 码点编码为 `u%05x` token 串，写入 FTS5
  contentless 表（`unicode61`），查询为 token 短语。1 字、2 字、长句、标点都走同一套
  FTS5，不存在 trigram `<3 字符` 退化或 `LIKE` 全表扫描。

### 1.5 占位排除（已确认占位）

索引**只排除“整条文本就是占位模板”的行**，不做宽泛关键词过滤；`PLACEHOLDER_POLICY =
confirmed-placeholders-v1`：

- 精确/模板占位：`空栏`、`删除`、`预计删除`、`★未使用★`、`★削除予定★`，以及形如
  `（★未使用／削除予定★）`、`（★未使用／预定删除★）`、`（未使用/预计删除）`、
  `（★未使用／削除★）`、`（★未使用／予定删除★）`、`（预计删除/未使用）` 等的占位模板
  （允许首尾空白/全角或半角括号/`／` 或 `/`）。
- **不排除**正文中包含这些词的真实句子，例如：
  - `调查书架的空栏`（todo，kind1）
  - `向可可布奇报告完毕。……调查咒术师行会的书架的空栏，确认被拿走的书。`（日志）
  - `就像我们尊崇祖先的规矩，从未使用过祭器一样，……`（对白）
  - `删除水晶`（对白，正文含“删除”）
- 真实包统计：**排除 4,780 行占位**（其中 19 行为独立的 `删除`，旧宽泛正则
  `未使用|削除予定|预计删除|空栏` 会漏掉它们，同时会误排上面 3 条真实句子，旧口径为
  4,764）；总计 294,995 beat 中，空文本排除 7,655（含纯空白），入索引 **282,560** 行。
- 因此 `q=未使用` 会命中 1 条真实台词（“从未使用过祭器”），`q=删除` 会命中 13 条正文
  含“删除”的台词；`q=★未使用`/`q=削除予定`/`q=（未使用/预计删除）` 返回 0。

### 1.6 错误响应

错误统一为 JSON，至少包含前端读取的 `message`，并附稳定 `code`：

```json
{"message": "请至少填写关键词（q）或角色名（speaker）", "code": "missing_query"}
```

| HTTP | `code` | 触发条件 |
| ---: | --- | --- |
| 400 | `missing_query` | `q` 与 `speaker` 均未提供或折叠后为空 |
| 400 | `q_too_long` | `q` 原始长度 > 200 字符 |
| 400 | `speaker_too_long` | `speaker` 原始长度 > 100 字符 |
| 400 | `bad_page` | `page` 非十进制正整数，或不在 1..1,000,000,000 |
| 400 | `bad_chapter` | `chapter` 非十进制正整数，或不在当前索引章节/分类篇中（含断号 190、10012） |
| 404 | `not_found` | 非 `/api/story/search` 路径（`/api/` 下返回 JSON） |
| 405 | `method_not_allowed` | 非 GET（`/api/` 下返回 JSON） |
| 503 | `index_unavailable` | 索引缺失/损坏/current.json 非法/sha256 不匹配/索引 meta 或结构损坏/加载期间指针持续变化/加载失败 |
| 500 | `internal_error` | 未预期异常（服务端日志记录堆栈；响应不泄露细节） |

说明：

- 校验顺序：先取当前索引（不可用即 503），再做参数校验（400）。`chapter` 是否存在需要
  读取索引章节表。
- 参数超长按**原始参数值**计数（未 trim）；`q`/`speaker` 的空白折叠仅用于匹配与空值判断。
- `GET /api/story/health`（非正式契约，运维/联调辅助）：200
  `{"ok":true,"release":...,"version":...,"n_indexed":...}`，索引不可用时 503
  `index_unavailable`。
- 响应头：`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`；
  CORS 默认 `Access-Control-Allow-Origin: *`（可用环境变量 `FFXIV_STORY_CORS` 配置为逗号
  分隔的来源白名单，置空可关闭；仅 GET 只读接口）。

---

## 2. 离线索引构建 CLI

### 2.1 输入与布局

输入：task-5 静态包目录（真实包 `/tmp/ffxiv-v2-story`）：

```text
<story>/
  manifest.json                           {"schema":1,"release":"...","version":"..."}
  <release>/
    catalog.json                          {"chapters":[{"id","title","quests":[{"id","name","sheet"}]}]}
    quests/<questId>.json                 {"id","name","beats":[{"kind","speaker","text"}]}
  translations/...                        （task-13 可选译文包；本工具忽略）
```

构建器只读 JSON，不执行任何 JS/脚本；会校验：manifest 字段与 release 正则、catalog
章节/任务/sheet 唯一性与路径安全、quests 目录文件集合与 catalog 完全一致、任务
`id/name` 一致性、beat 字段类型（kind 非负整数；speaker/text 字符串）。任何不一致都会
**失败且不改变当前索引**。

### 2.2 输出与原子性

```text
<index-dir>/
  current.json                                  当前激活指针（原子切换）
  releases/<release>.sqlite                     按 release 命名的索引 DB
  .build.lock                                   构建互斥锁（fcntl.flock）
```

`current.json` 示例：

```json
{
  "schema": 1,
  "release": "2026-10-06-0000-0000-e110787316f16da030b7",
  "version": "2026.10.06.0000.0000",
  "index": "releases/2026-10-06-0000-0000-e110787316f16da030b7.sqlite",
  "sha256": "1cc634c801dd516629d982004ca775e028be3f465f1d2c8df6a06ddd2954263f",
  "package_digest": "1521766b76aa2820b6a5e780831f008ebee91c7dada0ccd16edf0293292bcdc4",
  "built_at": "2026-12-20T...Z",
  "n_chapters": 265,
  "n_quests": 5215,
  "n_indexed": 282560
}
```

- **staging**：在 `releases/.staging-<pid>-<rand>.sqlite` 中构建并 `VACUUM/ANALYZE`，校验
  schema/count/quick_check 后 `os.replace` 到 `releases/<release>.sqlite`（同文件系统
  原子替换）；随后以“同目录临时文件 + fsync + `os.replace`”原子更新 `current.json`。
- **索引与 release 绑定**：DB `meta` 存 `release`、`version`、`package_digest`
  （catalog + 任务文件 + release/version 的 SHA-256，按 catalog 顺序）、`index_schema`、
  `placeholder_policy`、`builder`/`builder_version` 及计数；`current.json` 同时绑定
  `sha256`。`verify --story` 会用静态包重新校验 catalog/任务文件并重新计算摘要比对；
  静态包损坏（catalog 非 JSON/结构非法、任务文件缺失等）返回可读的 `PackageError`，
  CLI 输出“校验失败: …”而非 traceback；索引 meta/结构损坏（如计数非整数）同样转为
  `IndexUnavailable`（API 503）。
- **幂等复用**：只有同时满足以下条件才复用既有 `releases/<release>.sqlite`
  （`reused=true`，不改写指针/文件，保留 `built_at`）：DB 结构/计数/`quick_check`/sha 校验
  通过；`release`、`version`、`package_digest` 与当前静态包一致；且 `meta` 中
  `index_schema`、`builder`、`builder_version`、`placeholder_policy` 与当前代码常量一致。
  因此修改 `PLACEHOLDER_POLICY`（或匹配器/编码逻辑并同步提升 `BUILDER_VERSION`）后，
  即使 `release`/`package_digest` 未变也会自动重建，不需要手工删除旧索引；旧版程序留下
  的缺字段索引也会自动重建。若 `current.json` 指向同 release 但 `sha256` 与实际文件
  不符（篡改/损坏），视为不可信并重新构建。
- **失败原子性**：校验/构建/暂存失败只清理 staging，`current.json` 与旧 release 文件
  保持不变。
- **发布切换/回滚**：新 release 构建后只替换 `current.json` 指针，旧
  `releases/<old>.sqlite` 保留；切回旧包可用旧静态包重新 `build`（命中复用并原子切回
  指针）。服务在每次请求时按 `current.json` 与当前 DB 文件的时间戳/大小变化重载，无需
  重启；旧连接/旧请求继续读旧文件。
- **重载一致性（指针在加载期间切换）**：`IndexManager.state()` 加载前/后重读
  `current.json` 并重读指针校验 release/sha/DB 路径与已加载状态一致；若发现指针在加载
  期间变化（含 stat 相同但内容被替换的极端情况），最多重试 `POINTER_RELOAD_ATTEMPTS`
  （3 次），成功后缓存签名绑定“实际加载到的指针 + 该状态 DB”，不会出现“新指针 stat +
  旧 DB stat”的锁存。重试耗尽时返回 503 `index_unavailable`（不缓存失败，下一次请求
  继续尝试）；普通加载失败只按当时指针签名缓存，指针变化后自动重试。
- **锁**：同一 index-dir 的 build/switch 通过 `.build.lock`（`flock LOCK_EX`）串行化；
  构建开始会清理上次异常遗留的 `.staging-*.sqlite`。

### 2.3 索引结构（SQLite）

```sql
meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
chapters(cid INTEGER PRIMARY KEY, cord INTEGER NOT NULL UNIQUE, kind INTEGER NOT NULL,
         title TEXT NOT NULL, quest_count INTEGER NOT NULL, beat_count INTEGER NOT NULL);
quests(qid INTEGER PRIMARY KEY, cid INTEGER NOT NULL, cord INTEGER NOT NULL,
       qord INTEGER NOT NULL, name TEXT NOT NULL, sheet TEXT NOT NULL);
beats(bid INTEGER PRIMARY KEY, qid INTEGER NOT NULL, cid INTEGER NOT NULL,
      cord INTEGER NOT NULL, bi INTEGER NOT NULL, kind INTEGER NOT NULL,
      speaker TEXT NOT NULL, speaker_fold TEXT NOT NULL, text TEXT NOT NULL);
CREATE INDEX ix_beats_speaker ON beats(speaker_fold, bid);
CREATE INDEX ix_beats_cord ON beats(cord, bid);
CREATE VIRTUAL TABLE short_fts USING fts5(codes, content='', tokenize='unicode61');
```

`short_fts.rowid = beats.bid`；`codes` 为折叠文本的码点 token 串。`bid` 仅对**已入索引
的文本 beat** 连续编号（0..n_indexed-1），`bi` 始终是原包 `beats` 的零基下标。

真实包索引体积约 **80.4 MB**（DB 文件 80,449,536 字节）；构建耗时约 **15 s**（读取
5,215 个任务 JSON + 282,560 行 FTS 写入 + VACUUM/ANALYZE；本机 Python 3.11.2 /
SQLite 3.40.1）。

### 2.4 命令

```bash
# 构建 / 刷新（默认 --story /tmp/ffxiv-v2-story，--index-dir /tmp/ffxiv-v2-index）
apis/.venv/bin/python apis/story_search.py build \
  --story /tmp/ffxiv-v2-story --index-dir /tmp/ffxiv-v2-index

# 校验当前索引；加 --story 同时校验与静态包 release/version/package_digest 绑定
apis/.venv/bin/python apis/story_search.py verify \
  --story /tmp/ffxiv-v2-story --index-dir /tmp/ffxiv-v2-index

# 本地联调临时服务（不要在交付/验收时作为常驻进程）
apis/.venv/bin/python apis/story_search.py serve \
  --index-dir /tmp/ffxiv-v2-index --host 127.0.0.1 --port 8787
```

环境变量：`FFXIV_STORY_DIR`（build 默认输入）、`FFXIV_STORY_INDEX_DIR`（CLI/WSGI 默认
索引目录）、`FFXIV_STORY_CORS`（见 §1.6）。

`build` 成功输出 JSON 摘要（`reused`、`pointer_changed`、`sha256`、计数、耗时等）；
失败输出中文错误到 stderr 并以非零退出。`verify` 成功输出 JSON，失败非零退出。

### 2.5 WSGI 部署

模块级 `app = create_app()` 是 WSGI 入口，默认读取 `FFXIV_STORY_INDEX_DIR`（缺省
`/tmp/ffxiv-v2-index`）。生产/联调可使用 gunicorn（依赖见 `apis/requirements.txt`；本地
venv 未安装 gunicorn 时可用 Flask `serve` 临时联调）：

```bash
cd FFXIV-Text-Search-Engine
FFXIV_STORY_INDEX_DIR=/tmp/ffxiv-v2-index \
  gunicorn --chdir apis -w 2 -k gthread --threads 4 -b 127.0.0.1:8787 story_search:app
```

也可由 nginx 将 `/api/story/` 反代到该服务，使前端与 API 同源（`Explore.vue` 默认
`/api/story/search`）。前端若通过 `VITE_STORY_API` 直连跨源地址，默认 CORS `*` 可直接
工作；生产可把 `FFXIV_STORY_CORS` 设为前端来源白名单。

---

## 3. 真实静态包验收（2026-12-20，Asia/Shanghai）

输入：`/tmp/ffxiv-v2-story`（`release=2026-10-06-0000-0000-e110787316f16da030b7`，
`version=2026.10.06.0000.0000`）；输出：`/tmp/ffxiv-v2-index`。

构建命令与结果：

```bash
apis/.venv/bin/python apis/story_search.py build \
  --story /tmp/ffxiv-v2-story --index-dir /tmp/ffxiv-v2-index
apis/.venv/bin/python apis/story_search.py verify \
  --story /tmp/ffxiv-v2-story --index-dir /tmp/ffxiv-v2-index
```

| 指标 | 结果 |
| --- | ---: |
| 章节 / 分类篇 | 265（主线 203 + 分类 62） |
| 任务 | 5,215 |
| 静态包 beat 总数 | 294,995 |
| 空文本排除（含纯空白） | 7,655 |
| 已确认占位排除 | **4,780** |
| 入索引文本行 | **282,560** |
| 入索引正文字符数 | 9,428,131 |
| 索引 DB 大小 | 80,449,536 B（约 80.4 MB） |
| `sha256`（DB） | `1cc634c801dd516629d982004ca775e028be3f465f1d2c8df6a06ddd2954263f` |
| `package_digest` | `1521766b76aa2820b6a5e780831f008ebee91c7dada0ccd16edf0293292bcdc4` |
| 首次构建耗时 | 约 15.4 s（build 内部）/ 17.2 s（含进程启动）；热缓存重建约 11.8 s，输出字节/SHA-256 完全一致 |
| 重复构建 | `reused=true`，`pointer_changed=false`，指针字节不变 |
| `verify --story` | `ok=true`，`bound_to_story=true` |
| 单元测试 | `Ran 28 tests ... OK`（新增：指针切换竞态重试/持续切换有界且不缓存失败、复用需匹配 builder/policy、损坏 catalog/任务文件/meta 的友好错误） |

全量映射校验（直接读索引 DB 与 `/tmp/ffxiv-v2-story` 全部任务 JSON 对比）：

- 282,560 条索引行逐条核对 `(questId, beat)` → 静态包 `beats[beat]` 的
  `kind/speaker/text` 与 `chapterId`：**0 不一致**；
- 非索引 beat 共 12,435 条（空/纯空白 7,655 + 占位 4,780）：**全部**属于空文本或确认
  占位；无漏索引正文；
- 抽样/全量翻页核对（`Explore` 会依赖）：`q=阿尔菲诺` 2,045 条 / 103 页、
  `q=水晶` 3,307 条 / 166 页、`speaker=阿尔菲诺` 6,643 条 / 333 页，逐条回查静态包原句
  完全一致；`q=如何加入双剑师行会` 命中 `questId=65637, beat=2, kind=5`；
  `q=海词石窟的潜伏者` 2 条（kind5 标题 + kind2 选项）；占位查询
  `★未使用`/`削除予定`/`预计删除` 均为 0 条。

函数级/Flask `test_client` 热态中位延迟（本机 4 核、无并发；不含公网/反代）：

| 请求 | 命中总数 | 中位耗时 |
| --- | ---: | ---: |
| `q=如何加入双剑师行会` | 1 | ~8 ms（进程首查略高） |
| `q=双剑师` | 192 | ~3 ms |
| `q=阿尔菲诺` | 2,045 | ~14 ms |
| `speaker=阿尔菲诺` | 6,643 | ~2.5 ms |
| `q=水晶`（2 字） | 3,307 | ~19 ms |
| `q=光`（1 字） | 6,707 | ~20–49 ms（波动） |
| `q=水晶&speaker=阿尔菲诺` | 176 | ~15 ms |
| `q=双剑师&chapter=69` | 149 | ~7 ms |
| `q=要说什么？`（大量重复命中） | 595 | ~34 ms |
| `q=阿尔菲诺&page=103` | 2,045 | ~47 ms |

整页爬取（Flask test_client）：`q=阿尔菲诺` 103 页约 26 ms/页；`q=水晶` 166 页约
24 ms/页；`speaker=阿尔菲诺` 333 页约 3.4 ms/页（含 80 MB DB 读缓存热态；单请求只读
连接）。

验收脚本与原始输出在临时目录：`/tmp/story-search-acceptance.txt`（本机验收用，不属于
交付文件；交付文件仅 `apis/story_search.py`、`apis/test_story_search.py`、
`docs/story-search.md`）。

---

## 4. 后续联合测试命令（与 `Explore.vue` / `StoryReader.vue`）

> 说明：此处的服务启动命令供后续联合验收使用；交付/验收任务本身不启动常驻服务。

1. 重新确认静态包与索引（索引已完成，可直接复用）：

```bash
cd FFXIV-Text-Search-Engine
apis/.venv/bin/python apis/story_search.py verify \
  --story /tmp/ffxiv-v2-story --index-dir /tmp/ffxiv-v2-index
```

2. 启动临时检索服务（另开终端，验收完即停；本地端口可按需换）：

```bash
cd FFXIV-Text-Search-Engine
apis/.venv/bin/python apis/story_search.py serve \
  --index-dir /tmp/ffxiv-v2-index --host 127.0.0.1 --port 8787
```

3. 接口冒烟（curl）：

```bash
curl -s 'http://127.0.0.1:8787/api/story/search?q=%E5%A6%82%E4%BD%95%E5%8A%A0%E5%85%A5%E5%8F%8C%E5%89%91%E5%B8%88%E8%A1%8C%E4%BC%9A&page=1'
curl -s 'http://127.0.0.1:8787/api/story/search?q=%E6%B0%B4%E6%99%B6&speaker=%E9%98%BF%E5%B0%94%E8%8F%B2%E8%AF%BA&page=1'
curl -s 'http://127.0.0.1:8787/api/story/search?speaker=%E9%98%BF%E5%B0%94%E8%8F%B2%E8%AF%BA&page=333'
curl -s 'http://127.0.0.1:8787/api/story/health'
```

4. 前端联调（`Explore.vue` 默认请求同源 `/api/story/search`；无 nginx 反代时用
   `VITE_STORY_API` 直连本地服务）：

```bash
cd FFXIV-Text-Search-Engine/frontend
# 仅启动 Vite dev server 做页面联调（不运行写 dist 的构建；验收完停掉）
VITE_STORY_API=http://127.0.0.1:8787/api/story/search npm run dev
```

或者用 nginx/反向代理把 `/api/story/` 指到 `127.0.0.1:8787`，前端保持默认
`VITE_STORY_API`。

5. 联合验收要点：
   - `Explore.vue` 能显示 `release/version`，与本地 `story/manifest.json` 不一致时提示；
   - 搜索 `如何加入双剑师行会` → 唯一命中 任务 65637、`beat=2`、`chapterId=69`，点击进入
     `StoryReader` 并高亮/定位该行（`beat` 零基）；
   - 搜索 `水晶` + 选择角色 `阿尔菲诺` → 176 条；切换分类篇/章节（如 `chapter=69`）→
     149 条（`双剑师`）且不出现其他章节；
   - 翻页（固定 20 条）总数一致、末页不足 20、超页为空；`page` 回到 URL 状态；
   - 1 字 `光`、2 字 `水晶`、占位词（`★未使用` 0 条）、正文含“空栏/未使用/删除”的
     真实句子仍可搜到；
   - 停止服务/删除索引后前端显示失败与重试，旧搜索首页（`/compare`）不受影响。

---

## 5. 已知限制与维护提示

- **单语言**：本索引只覆盖静态包的中文（CHS）文本；不包含多语言翻译。多语言回查
  （可靠键 `(sheet,text_id)` / row key 与近似文本匹配的区分）见 task-9 实验结论；本
  静态包契约未携带 `text_id`/`source_key`，如后续需要多语言回查，应在导出契约/索引中
  增加稳定键，不能凭文本猜测。
- **不防剧透**：`chapter` 仅精确限定范围；章节顺序不是剧情时间顺序，进度屏蔽需上层
  另行设计（rank/进度参数）。
- **字面匹配**：不做标点归一化、简繁转换、全半角折叠、同义词、别名、拼写纠错；折叠
  仅空白与大小写。玩家若输入日文/英文或不同标点可能无命中，这是明确的产品语义。
- **重复行**：为精确定位原句，重复行逐条保留；搜索 `要说什么？` 会有 595 条（其中
  14 条同任务重复）——由前端可做展示折叠/提示，但 API 不丢弃原始位置。
- **占位策略**：`confirmed-placeholders-v1` 是保守的整句模板匹配；如发现新的占位模板，
  更新 `PLACEHOLDER_POLICY` 并重新 `build`——复用判断会比较 `meta.placeholder_policy`
  （以及 `builder`/`builder_version`），即使 `release`/`package_digest` 未变也会自动重建；
  若只改匹配器/编码等语义而不改策略名，必须同步提升 `BUILDER_VERSION`，否则同 release
  仍可能被判定为可复用。旧版 meta 缺这些字段时也会自动重建，无需手工删旧索引。
- **release 变更**：静态包更新（新 release/version）后必须重新 `build`；未重建前服务
  继续返回旧 `release/version`，前端应显示版本不一致；旧 release DB 保留，可回滚（重建
  旧包即可切换指针）。
- **资源**：单索引约 80 MB；服务每请求只读打开 SQLite（无写锁），SQLite 读并发与
  gthread 足够本地/小流量；高并发公网部署需按现有 gunicorn/反代规范压测与限流。Flask
  内置 `serve` 仅用于本地联调，不作为生产常驻。
- **未执行**：未联网、未连接任何 MySQL/线上服务、未提交 git、未启动常驻进程。
