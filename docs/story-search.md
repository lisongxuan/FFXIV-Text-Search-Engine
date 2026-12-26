# 剧情检索服务与离线索引（`apis/story_search.py`）

本文档说明 2.0 剧情检索的**离线索引构建 CLI**与**独立 Flask WSGI 服务**。它读取
task-5 导出的版本化剧情静态包（`story/manifest.json` + `story/<release>/catalog.json`
+ `story/<release>/quests/<id>.json`），生成独立的 SQLite 索引，并提供
`GET /api/story/search`（`Explore.vue`）、`GET /api/story/characters`（角色档案，
`CharacterBrowser.vue`）与 `GET /api/story/appearances`（按任务聚合的角色出场，
`AppearanceList.vue`）给 2.0 前端使用；三者还支持“只看已完成”限定模式的同 URL POST
`{release, questIds}`（见 §1.8/§1.9）。服务不连接 MySQL、不联网、不依赖旧 `apis/app.py`。

| 文件 | 说明 |
| --- | --- |
| `apis/story_search.py` | 索引构建/校验/服务（唯一实现；标准库 + Flask） |
| `apis/test_story_search.py` | 离线单元测试（合成静态包；`unittest`，共 40 项，含指针切换竞态/复用策略/损坏输入注入/角色档案过滤与章节分页/角色出场聚合排序/限定完成模式 POST 测试） |
| `docs/story-search.md` | 本文档（契约、操作、验收、限制） |

运行测试/CLI 建议使用仓库自带虚拟环境（含 Flask 3.1）：

```bash
# 在 FFXIV-Text-Search-Engine/ 下
apis/.venv/bin/python -m unittest apis/test_story_search.py -v
```

---

## 1. API 契约（与 `Explore.vue` / `CharacterBrowser.vue` 对齐）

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

| HTTP | `code` | 触发条件（适用接口） |
| ---: | --- | --- |
| 400 | `missing_query` | `/search`：`q` 与 `speaker` 均未提供或折叠后为空 |
| 400 | `q_too_long` | `/search`：`q` 原始长度 > 200 字符 |
| 400 | `speaker_too_long` | `/search`、`/appearances`：`speaker` 原始长度 > 100 字符 |
| 400 | `missing_speaker` | `/appearances`：`speaker` 缺失或折叠后为空（`/search` 的 `missing_query` 不变） |
| 400 | `name_too_long` | `/characters`：`name` 原始长度 > 100 字符（未 trim 计数；空/纯空白合法） |
| 400 | `bad_page` | 三接口：`page` 非十进制正整数，或不在 1..1,000,000,000（超长数字串也不会 500，按 400 处理） |
| 400 | `bad_chapter` | 三接口：`chapter` 非十进制正整数，或不在当前索引章节/分类篇中（含断号 190、10012）；`/characters` 可单独使用 `chapter`；`/appearances` 仍必须有 `speaker` |
| 400 | `bad_body` | POST 限定模式：空 body / 非法 UTF-8 JSON / JSON 非对象 |
| 400 | `bad_release` | POST 限定模式：body 的 `release` 缺失、非字符串、空、超 128 字符或非法格式 |
| 409 | `stale_release` | POST 限定模式：`release` 为合法字符串但不等于当前索引 release（过期/不匹配；空 questIds 也拒绝；绝不回退全库） |
| 400 | `bad_quest_ids` | POST 限定模式：`questIds` 缺失/非数组；元素为 bool、浮点、字符串、≤0、>2^53-1（非安全整数）或当前 release 不存在的任务 ID（重复合法 ID 允许并去重） |
| 413 | `payload_too_large` | POST 限定模式：body 超过 1 MiB（5,215 个 ID 约 36 KB，可正常） |
| 415 | `unsupported_media_type` | POST 限定模式：Content-Type 不是 application/json |
| 404 | `not_found` | 非 `/api/story/search`、`/api/story/characters`、`/api/story/appearances` 等 `/api/` 路径（`/api/` 下返回 JSON） |
| 405 | `method_not_allowed` | 非 GET/POST/OPTIONS（`/api/` 下返回 JSON；`/api/story/health` 仍只 GET） |
| 503 | `index_unavailable` | 三接口：索引缺失/损坏/current.json 非法/sha256 不匹配/索引 meta 或结构损坏/加载期间指针持续变化/加载失败 |
| 500 | `internal_error` | 未预期异常（服务端日志记录堆栈；响应不泄露细节） |

说明：

- 校验顺序：先取当前索引（不可用即 503），再做 query 参数校验（400），POST 再做
  Content-Type/body 大小/JSON → body 结构 → release（400/409）→ questIds（400）。
  `chapter` 是否存在需要读取索引章节表。
- 参数超长按**原始参数值**计数（未 trim）；`q`/`speaker` 的空白折叠仅用于匹配与空值判断。
- `GET /api/story/health`（非正式契约，运维/联调辅助）：200
  `{"ok":true,"release":...,"version":...,"n_indexed":...}`，索引不可用时 503
  `index_unavailable`。
- 响应头：`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`；
  CORS 默认 `Access-Control-Allow-Origin: *`（可用环境变量 `FFXIV_STORY_CORS` 配置为逗号
  分隔的来源白名单，置空可关闭）；同时输出
  `Access-Control-Allow-Methods: GET, POST, OPTIONS`、
  `Access-Control-Allow-Headers: Content-Type`（支持跨源 `VITE_STORY_API` POST 预检；
  同源无需预检）。

### 1.7 角色档案：`GET /api/story/characters`

```http
GET /api/story/characters?name=可选名字子串&page=1&chapter=可选章节ID
```

与 `/api/story/search` 共用同一份索引/加载器/错误与 CORS/缓存头，但**不需要重建索引或改
schema**：只读现有 `beats` 表按 `speaker_fold` 实时聚合，兼容旧版已构建的索引。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `name` | 否 | 可选名字子串；最多 **100 字符**（原始值，超长 400 `name_too_long`）。折叠规则与 `/search` 相同（去首尾空白、Unicode 空白折叠、小写）后对**说话人名字**做字面子串匹配；大小写不敏感、多余空格等价于规范空格，`%`/`_` 不作通配符（`instr`）。**不匹配正文**、不做别名/标签清洗。空串或纯空白视为未提供 → 列出全部角色。 |
| `chapter` | 否 | 精确限定章节/分类篇 ID（规则与 `/search` 完全相同：必须存在；空串视为未提供）。**可单独使用**（不需要 `name`），与 `name` 同时提供时取交集。仅作范围限定，不代表剧情进度/防剧透。 |
| `page` | 否 | 从 1 开始，默认 1，上限 `1_000_000_000`；每页固定 **20** 条；非法/越界 400 `bad_page`；超出末页返回 200、`items=[]`、`total` 不变、`page` 回显。未知查询参数忽略，重复参数取第一个值。 |

成功响应 `200 application/json; charset=utf-8`，字段固定且顺序如下：

```json
{
  "release": "2026-10-06-0000-0000-e110787316f16da030b7",
  "version": "2026.10.06.0000.0000",
  "total": 3887,
  "page": 1,
  "items": [
    {"name": "阿尔菲诺", "lines": 6643, "quests": 533},
    {"name": "阿莉塞", "lines": 3773, "quests": 383}
  ]
}
```

统计口径与边界：

- **只统计 kind 3（对白）/ kind 8（过场台词）** 且说话人明确的已索引行；kind 0/1/2/5 等
  不计入。空文本/已确认占位文本的 beat 已在构建索引时排除，不产生行数。
- `name`：`beats.speaker` 的原始显示名（未去 SeString 标签、未做中英别名映射；当前数据
  无同折叠名多写法；若未来出现，按折叠名聚合、取字典序最小的原始名，确定性）。
- `lines`：该角色在范围内的 **kind3/8 行数，不去重**（同一句在不同/相同位置重复出现
  照算；与 `/api/story/search?speaker=<name>` 的 `total` 对未被过滤的名字一致）。
- `quests`：这些行涉及的**去重任务数**（`COUNT(DISTINCT qid)`），不是出现次数；
  `1 <= quests <= lines`；随 `chapter`/`name` 范围收窄。
- 排序固定为 `lines DESC, name ASC, speaker_fold ASC`（稳定、可复现）；同页重复请求一致。
- `total` 为过滤后的角色总数（不是行数）；`release`/`version` 来自当前索引绑定 manifest。

**系统/占位/非角色说话人过滤**（固定保守规则，见 `is_excluded_character_name`）：

1. 折叠后为空、纯空白或纯符号（没有任何字母/数字/文字）；
2. 名字含“系统”：`方形通用系统`、`训练系统`；
3. `SYSTEM` 前缀：`SYSTEM`、`SYSTEM_000`…、`SYSTEM_NONE_VOICE`；
4. 含 `_NONE_VOICE`：`SONGALAMHIGO_NONE_VOICE` 等；
5. `ANNOUNCE`、`MYSTERYVOICE`、`旁白`、`*NARRATION`（如 `LYSENARRATION`）等播报/旁白/未知声音；
6. 内部占位 ID：`NAME_000_000` 形式（`ARUHNSENNA_000_001`、`METEM_000_200`、`VARIS_900_003` 等）；
7. 整名恰为已确认占位文本（`空栏`、`删除`、`（★未使用…）` 等）。

明确**保留**真实角色标签（即使原始数据是英文/带符号/带问号）：`LAHABREAEORZEA`、
`HYDAELYN`、`高个子的水妖族？`、`●アルディス`、`SAILORPANICVOICEA`、`2B`、`N-7000`、
`第789团辅祭 巴戈` 等。过滤只影响角色档案聚合，不改变 `/api/story/search` 的结果。

真实索引（`/tmp/ffxiv-v2-index`，release `2026-10-06-0000-0000-e110787316f16da030b7`）
口径：kind3/8 非空说话人原始 3,920 个名字 / 202,357 行；过滤 33 个名字 / 8,779 行后
**3,887 个角色 / 193,578 行**（`total=3887`，逐页求和 = 193,578；系统标签不再占据榜首）。

### 1.8 限定“只看已完成”模式：同 URL POST `{release, questIds}`

普通模式（GET）完全不变。前端 `progress.ts`（`useProgress()`）开启“只看已完成”时，检索与
角色档案**保留现有 URL 与 query 参数**，仅把方法改为 POST，并携带 JSON body：

```http
POST /api/story/search?q=双剑师&speaker=隆沃尔德&chapter=69&page=1
Content-Type: application/json

{"release":"2026-10-06-0000-0000-e110787316f16da030b7","questIds":[65637,65638]}
```

```http
POST /api/story/characters?name=阿尔&chapter=69&page=1
Content-Type: application/json

{"release":"2026-10-06-0000-0000-e110787316f16da030b7","questIds":[65637]}
```

**请求与校验**

- `Content-Type: application/json`（可带 charset）；body 必须是 JSON 对象，字段
  `release`（字符串）与 `questIds`（数字数组）；额外字段忽略。
- `release` 必须等于当前索引绑定的 `release`（来自当前目录/索引）；等于旧 release 或
  其它合法字符串 → **409 `stale_release`**（含空数组也拒绝），前端应重载目录/重绑后用新
  release 重跑 POST，不能回退 GET。
- `questIds` 必须是当前 release 的**正整数任务 ID**（JS 安全整数，≤2^53-1）；缺失、非数组、
  bool/浮点/字符串/≤0/非安全整数、或不在当前索引 `quests` 中（如 1、999999）→
  **400 `bad_quest_ids`**。重复合法 ID 允许并去重，顺序无关；**没有额外条数上限**（只受
  1 MiB body 限制；5,215 个全部任务 ID 约 36.6 KB，10,430 条重复约 73 KB 均可接受）；
  合法唯一 ID 最多等于当前索引任务数（5,215），更多只能靠重复，否则按未知 ID 拒绝。
- **空数组 `questIds: []` 是合法输入**：返回 200 同包络、`total=0`、`items=[]`、`page`
  回显请求页、`release/version` 仍为当前索引值——**绝不回退全库**（即使 `page=7`、
  `name=阿` 也是空）。
- 原有 query 参数校验完全保留：search 仍必须 `q` 或 `speaker` 至少一个（仅 `questIds`
  或仅 `chapter=69` 仍是 400 `missing_query`）；page/chapter/name 长度等规则与 GET 相同；
  空 `questIds` 也会校验 release 与 query。校验顺序：索引 → query → Content-Type/body
  大小/JSON → body 结构 → release（400/409）→ questIds（400）。
- 任何错误（400/409/413/415/503）与空集合都**不回退全库**、不执行未过滤查询；错误响应
  仍是 `{message, code}` 两键。方法：GET/POST 支持；PUT/DELETE/PATCH → 405；
  OPTIONS 预检自动 200 并带 CORS 头；`/api/story/health` 仍只 GET。

**响应与过滤语义（与 GET 同形）**

- 成功 200 包络与 GET 完全一致：
  - `/api/story/search`：`{release, version, total, page, items:[...]}`；`total` 与当前页
    `items` 都只统计 `qid ∈ questIds` 的命中；`q`/`speaker`/`chapter` 与完成集合取交集。
  - `/api/story/characters`：`{release, version, total, page, items:[{name,lines,quests}]}`；
    `lines`、`quests`（去重任务数）、`total`、排序、分页全部只基于 `questIds` 内 kind3/8
    有效行——过滤发生在 SQL `JOIN` 后、`GROUP BY` 聚合与分页之前，不是取全库后由前端裁剪。
- 实现：每次 POST 在只读 SQLite 连接中建立连接私有 `TEMP TABLE progress_qids(qid PRIMARY KEY)`
  并装入合法完成 ID，查询通过 `JOIN temp.progress_qids` 过滤（避开 SQLite 变量个数上限；
  对现有索引只读、不改 schema、不需要重建）；search 的 `COUNT(*)` 与 `LIMIT/OFFSET` 均在
  JOIN 之后；characters 的 `COUNT(*)`/`COUNT(DISTINCT qid)` 在 JOIN 之后的 `GROUP BY` 中。
- 空集合提前返回空，不打开/不查询数据库（索引仍先加载/校验）。characters 的过滤后结果按
  `(chapter, name 折叠, sorted questIds)` 在当前 `IndexState` 快照内缓存（最多 8 组，随
  release 切换自动失效）；同一完成集合翻页/重复请求 <~2 ms，首次该集合的聚合约
  0.12–0.18 s（5,215 全量/大集合；见 §3.2）；普通模式缓存独立、绝不复用。
- 真实示例（详见 §3.2）：`questIds:[65637]` 时 search `q=双剑师` → 10 条、`q=雪绒花商会`
  → 4 条、`q=水晶` → 0 条、`speaker=隆沃尔德` → 20 条；characters → 仅
  `{隆沃尔德,20,1}`；`questIds:[65637,65638]` → characters `[{隆沃尔德,23,2},{贾可,20,1}]`；
  全 5,215 个 ID 时结果与 GET 逐字节一致。

### 1.9 角色出场（按任务聚合）：`GET/POST /api/story/appearances`

```http
GET /api/story/appearances?speaker=完整名&page=1&chapter=可选章节ID
```

给定一个**完整角色名**，返回该角色出场的任务列表（每任务一行），按该任务**首次出场
bid 升序**（即目录/剧情顺序：`catalog.chapters` → 任务 → beat；不是按 questId、章节号、
行数或名字重排），用于角色档案的“出场任务”翻阅与精确跳读。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `speaker` | **是** | 完整角色名；与 `/search?speaker=` 相同的 `fold_text` 折叠（去首尾空白、Unicode 空白折叠、小写）后做**完整名精确匹配**；不做子串/别名/标签清洗。缺省、空串或纯空白 → 400 `missing_speaker`；原始长度 > 100 字符 → 400 `speaker_too_long`。 |
| `chapter` | 否 | 精确限定章节/分类篇 ID（规则同其它接口：必须存在；空串视为未提供）；只统计该章节内该角色的任务/行。 |
| `page` | 否 | 从 1 开始，默认 1，上限 `1_000_000_000`；每页固定 **20** 条；非法/越界 400 `bad_page`；超出末页 200 `items=[]`、`total` 不变、`page` 回显。未知查询参数忽略，重复参数取第一个值。 |

成功响应 `200 application/json; charset=utf-8`，字段固定且顺序如下：

```json
{
  "release": "2026-10-06-0000-0000-e110787316f16da030b7",
  "version": "2026.10.06.0000.0000",
  "total": 4,
  "page": 1,
  "items": [
    {"questId": 65637, "questName": "如何加入双剑师行会",
     "chapterId": 69, "chapterTitle": "双剑师任务", "lines": 20, "beat": 4}
  ]
}
```

统计与过滤口径（**严格先过滤再聚合/分页**）：

- 只统计已索引的 **kind 3（对白）/ kind 8（过场台词）** 行；kind 0/1/2/5 等不计入
  （即使人工数据中这些 kind 带了 speaker）；空文本/已确认占位文本的 beat 已在建索引时
  排除，不参与行数或首句定位。
- `speaker` 按 `speaker_fold` 精确匹配（与角色档案/搜索同一折叠函数）；不匹配正文。
  系统/占位/旁白说话人（与 `/characters` 同一 `is_excluded_character_name` 过滤：
  方形通用系统、`SYSTEM*`、`*_NONE_VOICE`、`ANNOUNCE`、`MYSTERYVOICE`、`旁白`、
  `*NARRATION`、`NAME_000_000` 占位 ID、空/纯符号等）→ 200 `total=0, items=[]`，不泄漏；
  未知角色/无出场同样 200 `total=0`。
- 每任务最多一行：`lines` = 该任务内该说话人的合格 kind3/8 行数（**不去重**）；
  `beat` = 该任务内按剧情顺序**第一句**合格行的零基 beat 下标（即该任务内
  `MIN(b.bid)` 对应行的 `bi`；kind3/kind8 均可，不一定是 kind2 题干）。
- `questName` / `chapterId` / `chapterTitle` 来自索引绑定的 `quests`/`chapters`；
  `total` = 范围内该角色出场的**去重任务数**（不是行数）；`1 <= lines`、`0 <= beat`。
- 排序：`MIN(b.bid)` 升序；`bid` 是索引构建时的全局剧情顺序（章节顺序 → 任务顺序 →
  beat 顺序），因此跨章节时较早章节的任务排在前面，即使其 questId 更大或行数更少。
- `chapter` 过滤在 `GROUP BY`/`COUNT`/`MIN` 之前生效；未完成/未知章节按 §1.6 返回 400。

限定“只看已完成”模式：与 §1.8 完全相同的同 URL POST、query 保留、body
`{release, questIds}`、错误码/状态码与校验顺序：

```http
POST /api/story/appearances?speaker=贾可&chapter=69&page=1
Content-Type: application/json

{"release":"2026-10-06-0000-0000-e110787316f16da030b7","questIds":[65637,65638,65646]}
```

- 完成集合在 `GROUP BY b.qid` / `COUNT(*)` / `MIN(b.bid)` / 分页之前通过连接私有
  `TEMP TABLE progress_qids` JOIN 过滤；`lines`/`beat`/`total` 均只基于 `questIds`
  内任务；`questIds:[]` → 200 `{total:0,page:回显,items:[]}`；过期 release →
  409 `stale_release`；非法/未知 ID → 400 `bad_quest_ids`；非 JSON/坏 body → 415/400；
  空 body/非对象 → 400；超 1 MiB → 413；任何错误/空集**绝不回退全库**。重复合法 ID
  允许并去重、顺序无关、支持 ≥5,215 IDs；`speaker` 仍必填。
- `/search`、`/characters`、health 与旧协议完全不变；`missing_speaker` 只用于
  `/appearances`。CORS/OPTIONS/PUT 405 与其它端点相同。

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
| 单元测试 | 当时 `Ran 28 tests ... OK`（后续新增角色档案 6 项 + 限定完成模式 3 项 + 角色出场 3 项后共 40 项，见 §3.1/§3.2/§3.3；早期新增：指针切换竞态重试/持续切换有界且不缓存失败、复用需匹配 builder/policy、损坏 catalog/任务文件/meta 的友好错误） |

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

### 3.1 角色档案验收（`/api/story/characters`，2026-12-26）

输入仍是现有 `/tmp/ffxiv-v2-index`（**未重建索引、未改 schema/current.json**；sha256 与
mtime 前后一致，`/api/story/search` 原 28 项测试保持通过）。真实统计与接口实测：

| 指标（kind3/8 且说话人非空白） | 数值 |
| --- | ---: |
| kind3 / kind8 入索引行 | 202,984 / 29,681 |
| 其中空说话人（kind3） | 30,308 |
| 原始非空说话人名字 / 行数 | 3,920 / 202,357 |
| 过滤系统/占位/旁白/内部占位 ID 名字 / 行数 | 33 / 8,779（方形通用系统 8,055；训练系统 2；SYSTEM* 43；NONE_VOICE 8；ANNOUNCE 10；MYSTERYVOICE 572；旁白 30；LYSENARRATION 26；占位 ID 33） |
| **返回角色名字 / 行数** | **3,887 / 193,578**（逐页求和一致；`total=3887`） |
| 全量遍历（196 次请求，含末尾空页） | 3,887 个唯一名字，顺序严格满足 `lines DESC, name ASC`，约 79 ms（暖缓存） |

真实样例（Flask `test_client` 实测；`release=2026-10-06-0000-0000-e110787316f16da030b7`，
`version=2026.10.06.0000.0000`）：

| 请求 | 结果 |
| --- | --- |
| 无参数 / `name=` / `name=` 纯空白 | `total=3887`；前 5：阿尔菲诺 6643/533、阿莉塞 3773/383、雅·修特拉 3128/311、乌克·拉玛特 2415/114、西德 2134/120 |
| `name=阿尔菲诺` | `total=1`，`{name:"阿尔菲诺", lines:6643, quests:533}`；`/api/story/search?speaker=阿尔菲诺` `total=6643`，DB 去重任务 533，一致 |
| `name=隆沃尔德` | `total=1`，`{name:"隆沃尔德", lines:30, quests:4}`（`/search?speaker=隆沃尔德` 30） |
| `name=不存在的人` | `total=0`，`items=[]` |
| `chapter=69` | `total=19`；前 5：贾可 313/10、佩利姆·哈乌利姆 85/7、维·凯碧 75/8、米莉拉拉 72/6、海盗的手下 42/4 |
| `chapter=69&name=贾可` | `total=1`，`{name:"贾可", lines:313, quests:10}`（无章节限定时贾可整体为 462/21） |
| `name=阿`（单字） | `total=171`；前 3：阿尔菲诺 6643/533、阿莉塞 3773/383、吉莉·阿里亚珀 495/30 |
| `page=2` | `total=3887`；前 3：埃伦维尔 1055/102、LAHABREAEORZEA 857/6、爱梅特赛尔克 853/49 |
| `page=999` | 200，`items=[]`，`total=3887`，`page=999` |
| `name=%E9%98%BF%E5%B0%94`（URL 编码“阿尔”） | 200，`total=34` |

交叉核对（接口 vs `/search?speaker=` vs DB 去重任务/行数，全部一致）：阿尔菲诺 6643/533、
阿莉塞 3773/383、雅·修特拉 3128/311、贾可 462/21、隆沃尔德 30/4、LAHABREAEORZEA 857/6、
高个子的水妖族？ 20/3。过滤项（`方形通用系统`、`训练系统`、`SYSTEM`、`SYSTEM_NONE_VOICE`、
`ANNOUNCE`、`MYSTERYVOICE`、`旁白`、`LYSENARRATION`、`ARUHNSENNA_000_001`、
`SONGALAMHIGO_NONE_VOICE` 等）均不在任何页；`LAHABREAEORZEA`、`HYDAELYN`、
`高个子的水妖族？`、`●アルディス`、`SAILORPANICVOICEA`、`2B`、`N-7000` 保留。

输入/错误/兼容实测：

- `name` 101 字符 → 400 `name_too_long`；100 字符 → 200（无匹配 total=0）。
- `page=0/-1/abc/1.5/+1/1000000001` 与 5000 位数字串 → 400 `bad_page`（不 500）；
  `chapter=abc/0/-1/999999` 与 5000 位数字串 → 400 `bad_chapter`。
- `name=%`、`name=_`、`name=*`、`name="' OR 1=1 --"` 按字面匹配 → total=0；
  `name` 只匹配名字（`name=甲A1` 等正文不命中）；`name=系统/SYSTEM` → 0（已被过滤）。
- `GET /api/story/characters?...` 响应头：`application/json`、`Cache-Control: no-store`、
  `X-Content-Type-Options: nosniff`、CORS `*`；字段顺序
  `release,version,total,page,items` 与 `name,lines,quests`。
- PUT（以及其它未允许方法）→ 405 `method_not_allowed`；未知路径 → 404 `not_found`；缺失索引临时目录（/tmp 副本）
  → 503 `index_unavailable`（不触碰真实索引）。`/tmp/ffxiv-v2-release/index` 稳定视图亦可直接
  返回相同结果（阿尔菲诺 6643/533）。
- 真实性能（本机 Flask `test_client`，只读现有 80.4 MB 索引）：

| 场景 | 延迟 |
| --- | ---: |
| 全新 app 首个 `/characters` 请求（含索引加载/sha256 校验 + 首次全量聚合） | 约 0.43–0.45 s（一次） |
| 全新 app 先 `/search` 加载索引（约 0.24 s），随后首个 `/characters` 冷聚合 | 约 0.18 s（一次） |
| 暖缓存全量 page1 / page2 | p50 0.34 / 0.31 ms，p95 0.40 / 0.36 ms |
| 暖缓存 `name=阿尔` / `name=阿尔菲诺` | p50 0.59 / 0.58 ms，p95 0.70 / 0.66 ms |
| `chapter=69` / `chapter=69&name=贾可`（每次 DB 聚合） | p50 1.87 / 1.31 ms，p95 2.83 / 1.60 ms |
| 超末页 `page=999` | p50 0.30 ms |
| 8 线程 × 200 混合请求（各自 test_client） | 总约 200 ms；p50 5.57 ms，p95 18.70 ms，p99 22.18 ms，max 24.90 ms，错误 0 |

实现：无 chapter 的全量角色统计在首次请求时按当前 `IndexState` 快照惰性聚合（3,887 个
短元组缓存，内存很小；`name` 子串过滤在缓存上完成）；章节查询直接带 `cord` 条件走现有
`ix_beats_cord`，约 2–3 ms；索引 release 切换产生新 State，缓存自动失效（单测覆盖）。
首次冷启动成本来自已有索引加载/sha 校验与一次全表聚合，不影响后续请求。

测试：`apis/.venv/bin/python -m unittest apis/test_story_search.py` → **`Ran 34 tests ... OK`（task-40 前）**
（当时；原 28 项 + 角色档案 6 项：名字过滤纯函数、默认排序/过滤/分页、name 子串/折叠/字面量、
chapter 限定与组合、分页/输入错误/响应头/方法、缺失索引 503 与 release 切换缓存刷新）；
task-40 再加限定完成模式 3 项后共 37 项（见 §3.2）。真实回归使用只读的
`/tmp/ffxiv-v2-index`（未改共享索引/发布根）。本节原始输出保存在临时目录
`/tmp/task33-acceptance.txt`（验收临时文件，不属于交付物）。

### 3.2 限定“只看已完成”POST 验收（2026-12-26）

仍使用现有只读索引 `/tmp/ffxiv-v2-index`（release `2026-10-06-0000-0000-e110787316f16da030b7`，
5,215 个任务 ID；**索引未重建、未改 schema/current.json；sha256 `1cc634c8…4263f` 与 mtime
前后一致**）；普通 GET、`/api/story/search` 原 28 项与角色档案 6 项保持通过；全部测试 37 项
通过（task-57 后共 40 项）。真实 POST 验收（`/tmp/task40-acceptance.txt`）：

**任务子集/空集/多任务示例**

| 请求（POST body 均含 `release`） | 结果 |
| --- | --- |
| `questIds:[65637]` + search `q=双剑师` | 200 `total=10`，10 条全在任务 65637 |
| `questIds:[65637]` + search `q=雪绒花商会` | 200 `total=4` |
| `questIds:[65637]` + search `q=水晶` | 200 `total=0`，`items=[]`（GET 同 query 为 3307） |
| `questIds:[65637]` + search `speaker=隆沃尔德` | 200 `total=20`（GET 为 30） |
| `questIds:[65637]` + search `q=双剑师&chapter=69` | 200 `total=10` |
| `questIds:[65637]` + search 无 q / 仅 `chapter=69` | 400 `missing_query`（query 规则保留） |
| `questIds:[65637]` + characters（无 name/chapter） | 200 `total=1`，`[{隆沃尔德,20,1}]`；page2 `items=[]`、total 1；`name=贾可` → 0；`name=隆沃尔德` → 20/1 |
| `questIds:[]` + search `q=水晶`（page=1 / page=7） | 200 `total=0`，`items=[]`，page 回显 1 / 7 |
| `questIds:[]` + characters（page=1 / page=7&name=阿） | 200 `total=0`，`items=[]`，page 回显 |
| `questIds:[65637,65638]` + search `q=双剑师` | 200 `total=26`（page1 20、page2 6） |
| `questIds:[65637,65638]` + search `q=水晶` / `speaker=贾可` | 0 / 20（第 1 页 20 条） |
| `questIds:[65637,65638]` + characters | 200 `total=2`，`[{隆沃尔德,23,2},{贾可,20,1}]`（lines 降序）；page2 空；`name=贾可`→20/1，`name=隆沃尔德`→23/2，`name=阿尔菲诺`→0 |

对照普通 GET：characters 全量 total 3887（首位阿尔菲诺 6643/533）；`name=贾可` total2
（贾可 462/21、双刃 贾可 71/8）；`name=隆沃尔德` total1 30/4；`chapter=69` total19
（贾可 313/10、佩利姆·哈乌利姆 85/7、维·凯碧 75/8、米莉拉拉 72/6、海盗的手下 42/4）。
可见 POST 子集的 lines/quests/total 是过滤后的统计（如隆沃尔德 [65637] 20/1、[65637,65638]
23/2，而不是全量 30/4；贾可 [65637,65638] 20/1，而不是全量 462/21）。

**多任务/分页/全 5,215 ID 校验**

- 全 5,215 个任务 ID（body **36,575 字节**）POST 与 GET 逐字节/逐项相等：search
  `q=水晶` page1/2/166（total 3307）、`q=阿尔菲诺`（2045）、`speaker=阿尔菲诺`（6643）、
  `q=水晶&speaker=阿尔菲诺`（176）、`q=双剑师&chapter=69` page1/5（149）；characters
  page1/2/195（total 3887）、`name=阿尔菲诺`、`chapter=69`（19）、`name=配`。
- 完成集合子集的 characters 与直接 SQL（JOIN 完成集合后按 kind3/8 + 过滤规则聚合）逐项一致：
  - chapter 1（66 个任务）→ total **75**，4 页（20/20/20/15），逐页与 SQL 一致；
  - chapter 10001（215 个任务）→ total **249**，13 页（末页 9 条），逐页一致；
  - chapter 69（11 个任务）→ total 19，与 GET `chapter=69` 完全一致；
  - 任务 `[65637]` → 1 人；`[65637,65638]` → 2 人；`[65637,66047,66055]` → 26 人（2 页），
    均与 SQL 相符。
- 搜索完成集合 chapter 69 的 11 个任务 + `q=双剑师&chapter=69` → total 149，与 GET 同条件
  完全一致；`q=水晶&chapter=69` → 0。
- 重复/超 5,215 条：`[65637,65638] × 3000`（6,000 项）→ 200，与 `[65637,65638]` 完全相同；
  全 5,215 IDs ×2（10,430 项，**73,080 字节**）→ 200，与 GET 完全相同；>1 MiB body →
  413 `payload_too_large`。

**错误/不回退/预检实测**

- `text/plain` → 415 `unsupported_media_type`；空 body、`{`、`[]`、`"x"`、`null`、`1` →
  400 `bad_body`；缺 release、null/123/空串/`bad release!` → 400 `bad_release`；
  `release="2026-10-06-0000-0000-OLD"`（含 `questIds:[]`）→ 409 `stale_release`；
  缺 questIds / 字符串 / 数字 / 对象 → 400 `bad_quest_ids`；元素 `true`、`65637.0`、
  `"65637"`、`0`、`-65637`、`2**53`、`999999`、`1` → 全部 400 `bad_quest_ids`。
- 上述错误后 GET 仍为 q=水晶 3307 / characters 3887（未被污染/未回退）；错误响应严格
  `{message, code}` 两键、JSON、`Cache-Control: no-store`。
- `OPTIONS /api/story/characters` 预检 → 200，`Access-Control-Allow-Origin: *`、
  `Access-Control-Allow-Methods: GET, POST, OPTIONS`、
  `Access-Control-Allow-Headers: Content-Type`；POST 响应同头。

**真实性能（只读 80.4 MB 索引，Flask `test_client`；最终含过滤结果缓存）**

| 请求（5,215 IDs body 36.6 KB，除注明外） | 命中/结果 | 延迟 |
| --- | ---: | ---: |
| POST search `q=水晶` page1 | 3307 | p50 17.99 ms，p95 29.69 ms（偶发调度毛刺） |
| POST search `q=水晶` page166 | 3307 | p50 18.02 ms，p95 19.92 ms |
| POST search `speaker=阿尔菲诺` page1 | 6643 | p50 12.02 ms，p95 13.09 ms |
| POST search `q=双剑师&chapter=69`（chapter 69 的 11 个 ID） | 149 | p50 1.77 ms，p95 1.99 ms |
| POST search 空 `questIds` | 0 | p50 0.35 ms，p95 0.41 ms |
| POST characters 全量 page1（首次聚合） | 3887 角色 | 首次 179.1 ms；同集合 page2 暖缓存 p50 1.89 ms，p95 2.07 ms |
| POST characters 全量 `name=阿尔`（首次聚合） | 34 角色 | 首次 45.6 ms；暖缓存 p50 1.97 ms，p95 2.10 ms |
| POST characters chapter 69 的 11 个 ID（无 chapter 参数，首次） | 19 角色 | 首次 123.8 ms；暖缓存 p50 0.39 ms，p95 0.55 ms |
| POST characters 同集合 + `chapter=69` | 19 角色 | 首次 1.72 ms；暖缓存 p50 0.34 ms，p95 0.37 ms |
| POST characters 空 `questIds` page=2 | 0 | p50 0.29 ms，p95 0.39 ms |
| 全新 app 首个 POST characters 全量（含索引加载/sha 校验） | 3887 | 约 0.46 s（一次性） |
| 新 app 先 GET search 加载索引（约 0.38 s）再首个 POST characters 全量 | 3887 | 约 0.29 s（一次性冷聚合） |
| 8 线程 × 40 混合小/空请求（ch69 search/characters + 空集） | — | 总 94.8 ms；p50 6.26 ms，p95 24.3 ms，max 31.36 ms，错误 0 |

实现说明：全量/子集首次聚合需扫描 `beats` 并通过 `TEMP TABLE` 过滤（大集合约
0.12–0.18 s）；过滤后角色统计在 `IndexState` 内按 `(chapter, name, sorted questIds)` 缓存
（最多 8 组，release 切换自动失效），因此翻页/重复请求 ~0.3–2 ms；带 `chapter` 且走
`ix_beats_cord` 的过滤可低至 ~1.7 ms 首次。空集合不查库。索引只读、不重建、不落盘。
测试：`apis/.venv/bin/python -m unittest apis/test_story_search.py` → **Ran 37 tests ... OK**
（task-44 时；原 37 = 34 + 3 项限定模式：search 过滤/计数/分页前过滤、POST 错误矩阵/不回退/
OPTIONS CORS、characters 聚合前过滤/分页/缓存隔离；task-57 新增角色出场后共 40 项，见 §3.3）。

### 3.3 角色出场验收（`/api/story/appearances`，2026-12-26）

仍使用只读现有 `/tmp/ffxiv-v2-index`（release `2026-10-06-0000-0000-e110787316f16da030b7`，
**未重建索引、未改 schema/current.json；sha256 `1cc634c8…4263f` 与 mtime 前后一致**）；
旧 `/search`、`/characters` 与限定模式协议完全未改。真实实测（原始输出
`/tmp/task57-acceptance.txt`）：

| 请求 | 结果（真实值） |
| --- | --- |
| `speaker=隆沃尔德` | total **4**：`65637/如何加入双剑师行会/69/双剑师任务/lines20/beat4`、`65638/悄然声息的双剑师/69/3/3`、`65690/黑市商人之死/69/2/14`、`65859/辗转于商会间/10006/黑衣森林支线任务/5/6`；page2 `items=[]` |
| `speaker=隆沃尔德&chapter=69` | total **3**（65637、65638、65690）；sum_lines 25 |
| `speaker=阿尔菲诺` | total **533**；page1 首 4：`66047/英雄之卵/2/重生之境2/382/10`、`66282/从森林归来/2/7/12`、`66054/远方来客/4/40/3`、`66460/冷淡的前哨/4/4/13`；page2 首 4：`66711/5/20/31`、`69410/5/21/7`、`69411/5/3/4`、`69412/5/3/7`；page27 13 条；sum_lines 6643 |
| `speaker=阿尔菲诺&chapter=2` | total **2**（66047 382/10、66282 7/12）；`&chapter=5` total **22**（首 66672 4/15、66711 20/31、69410 21/7、69411 3/4、69412 3/7）；`&chapter=69`/`chapter=1` total 0 |
| `speaker=贾可` | total **21**；page1 首 4：`65638/69/20/6`、`65640/双剑于手/69/9/2`、`65646/破烂粉碎团/69/33/4`、`65662/中饱私腹/69/28/2`；page2 `69500/金碟游乐场的接待员/10001/军队任务/6/55`；`&chapter=69` total **10**；sum_lines 462 |
| `speaker=雅·修特拉` | total **311**（首 `66079/海词石窟的潜伏者/1/重生之境1/124/3`）；sum_lines 3128 |
| 未知/系统/占位 | `不存在的人`、`方形通用系统`、`SYSTEM`、`MYSTERYVOICE`、`旁白`、`%`、`_`、SQL 片段 → 200 `total=0, items=[]`；`speaker=`/缺省/仅 chapter → 400 `missing_speaker`；101 字符 → `speaker_too_long`；`chapter=abc/999999`→`bad_chapter`；`page=0/5000位数字`→`bad_page` |
| 限定 POST `[65637]` | 隆沃尔德 total1 `65637/20/4`；阿尔菲诺 total0；贾可 total0；`&chapter=69` 隆沃尔德 1、贾可 0 |
| 限定 POST `[65637,65638]` | 隆沃尔德 total2（`65637/20/4`、`65638/3/3`）；贾可 total1（`65638/20/6`）；阿尔菲诺 total0 |
| 限定 POST `[65637,65646]` | 隆沃尔德 total1（65637）；贾可 total1（`65646/33/4`）；阿尔菲诺 0 |
| 限定 POST `[65637,65638,65646]` | 隆沃尔德 2（65637,65638）；贾可 2（65638,65646）；阿尔菲诺 0 |
| 限定 POST `[]` | 200 `{total:0,page:回显,items:[]}`；全 5,215 IDs POST 与 GET 逐项一致（阿尔菲诺 533/贾可 21/隆沃尔德 4，page1/page2） |

全量遍历与直接 SQL/角色档案交叉核对：
- 阿尔菲诺 533 任务 / sum_lines 6643；贾可 21 / 462；隆沃尔德 4 / 30；雅·修特拉 311 /
  3128——每个任务的 `questId/questName/chapterId/chapterTitle/lines/beat` 与直接 SQL
  （`GROUP BY qid`、`COUNT(*)`、`MIN(bid)` 对应 `bi`，按 `MIN(bid)` 升序）**逐项一致**，
  且 `sum_lines` 与 `/api/story/characters` 的 `lines`、任务数与 `quests` 完全一致。
- chapter 过滤：`隆沃尔德&69`（3/25 行）、`贾可&69`（10/313 行）、`阿尔菲诺&2`（2/389 行）、
  `阿尔菲诺&5`（22/275 行）均与直接 SQL 逐项一致；`chapter=2` 只含该章任务。
- 输入/错误：`text/plain` → 415；坏 JSON/空 body → 400 `bad_body`；`release=OLD` →
  409 `stale_release`（含空数组）；未知/布尔/浮点/`999999` ID → 400 `bad_quest_ids`；
  缺 speaker → 400 `missing_speaker`；`page=0`/`chapter=abc` → 400；缺失索引临时目录 →
  503 `index_unavailable`；PUT → 405；OPTIONS → 200 + CORS 头；错误后 GET 仍正常
  （未回退/未污染）。

真实性能（只读 80.4 MB 索引，Flask `test_client`；状态已加载后）：

| 请求 | 延迟（p50 / p95 / max） |
| --- | ---: |
| GET `speaker=阿尔菲诺` page1 | 9.47 / 13.13 / 15.92 ms |
| GET `speaker=阿尔菲诺` page27 | 9.16 / 10.27 / 10.53 ms |
| GET `speaker=阿尔菲诺&chapter=5` | 5.99 / 8.61 / 10.95 ms |
| GET `speaker=隆沃尔德` | 1.19 / 2.12 / 3.88 ms |
| GET `speaker=贾可` page2 | 1.50 / 1.89 / 2.01 ms |
| POST 全 5,215 IDs `speaker=阿尔菲诺` page1 | 19.80 / 25.38 / 28.63 ms |
| POST chapter 69 的 11 个 ID `speaker=贾可` | 1.37 / 1.90 / 2.25 ms |
| POST 空 `questIds` `speaker=阿尔菲诺` | 0.47 / 0.51 / 0.77 ms |
| 全新 app 首个 GET `阿尔菲诺`（含索引加载/sha 校验） | 约 206.8 ms（一次性）；先 `/health` 加载后首个约 8.6 ms |

实现：`/appearances` 使用 `beats.speaker_fold = ?` 现有索引 `ix_beats_speaker`，按 qid
`GROUP BY` 取 `COUNT(*)`/`MIN(b.bid)` 并按 `MIN(b.bid)` 升序；仅对当前页 ≤20 行回查
`beats.bid` 取 `bi`；`chapter` 用 `cord` 索引条件；限定模式在查询前装入 `TEMP TABLE
progress_qids` 并 JOIN，过滤先于聚合/分页；空集合不查库；无新状态/缓存/索引变更。
测试：`apis/.venv/bin/python -m unittest apis/test_story_search.py` → **Ran 40 tests ... OK**
（task-57 新增 `AppearanceApiTests` 3 项：GET 排序/行数/首句/章节/分页、speaker 折叠/过滤/
输入错误/响应头、限定模式过滤/聚合/分页/全量等价；并把 appearances 纳入共享 POST 错误矩阵
与 query 错误覆盖）。

---

## 4. 后续联合测试命令（与 `Explore.vue` / `StoryReader.vue` / `CharacterBrowser.vue`）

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
curl -s 'http://127.0.0.1:8787/api/story/characters?name=%E9%98%BF%E5%B0%94%E8%8F%B2%E8%AF%BA&page=1'
curl -s 'http://127.0.0.1:8787/api/story/characters?chapter=69&page=1'
curl -s 'http://127.0.0.1:8787/api/story/appearances?speaker=%E9%9A%86%E6%B2%83%E5%B0%94%E5%BE%B7&page=1'
curl -s 'http://127.0.0.1:8787/api/story/appearances?speaker=%E9%98%BF%E5%B0%94%E8%8F%B2%E8%AF%BA&chapter=5&page=1'
# 限定“只看已完成”：同 URL POST JSON（release 用当前索引 manifest.release；questIds 为已完成任务）
curl -s -X POST 'http://127.0.0.1:8787/api/story/search?q=%E5%8F%8C%E5%89%91%E5%B8%88&page=1' \
  -H 'Content-Type: application/json' \
  --data '{"release":"2026-10-06-0000-0000-e110787316f16da030b7","questIds":[65637,65638]}'
curl -s -X POST 'http://127.0.0.1:8787/api/story/characters?chapter=69' \
  -H 'Content-Type: application/json' \
  --data '{"release":"2026-10-06-0000-0000-e110787316f16da030b7","questIds":[65637,65638]}'
curl -s -X POST 'http://127.0.0.1:8787/api/story/characters' \
  -H 'Content-Type: application/json' \
  --data '{"release":"2026-10-06-0000-0000-e110787316f16da030b7","questIds":[]}'
curl -s -X POST 'http://127.0.0.1:8787/api/story/appearances?speaker=%E8%B4%BE%E5%8F%AF&chapter=69&page=1' \
  -H 'Content-Type: application/json' \
  --data '{"release":"2026-10-06-0000-0000-e110787316f16da030b7","questIds":[65637,65638,65646]}'
curl -s 'http://127.0.0.1:8787/api/story/health'
```

4. 前端联调（`Explore.vue` 默认请求同源 `/api/story/search`；无 nginx 反代时用
   `VITE_STORY_API` 直连本地服务；`CharacterBrowser.vue` 默认请求同源
   `/api/story/characters`，用 nginx 反代 `/api/story/` 时两者一起覆盖；若本地 mock/代理
   只转发 `/api/story/search`，需把 `/api/story/characters`、`/api/story/appearances`（及 health）
   一并转发到 8787；
   限定模式 POST 需透传 query、请求体与 `Content-Type: application/json`，本地 mock 模式
   也要按 `questIds` 过滤三个端点）：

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
   - 角色入口：`GET /api/story/characters` 返回 `total=3887`，首位阿尔菲诺 `6643/533`；
     `name=阿尔菲诺` 仅 1 项；`chapter=69` 19 项（贾可 `313/10` 居首）；`name=阿` 171 项；
     翻页/超页/非法 `page`/`chapter`/`name` 与 503 错误态正常；系统/占位标签
     （方形通用系统、SYSTEM_*、MYSTERYVOICE 等）不出现在角色列表；点击角色可设置
     `speaker` 精确筛选已有搜索；
   - 角色出场：`GET /api/story/appearances?speaker=隆沃尔德` → total 4（65637 `20/4` 等，
     按首次出场 bid 升序）；`speaker=阿尔菲诺` → 533 任务（27 页，page27 13 条，
     `chapter=5` 22 条）；`speaker=贾可` → 21（`chapter=69` 10）；未知/系统说话人 → 空；
     缺 speaker → 400 `missing_speaker`；`beat` 指向首句零基位置、`lines` 为该任务行数；
     限定 POST `[65637]` 隆沃尔德 1 项/阿尔菲诺 0；`[65637,65638]` 隆沃尔德 2 项/
     贾可 1 项；`[]` → 200 空；全 5,215 IDs 与 GET 一致；409/400/415/413 与其它端点一致；
   - 限定“只看已完成”（同 URL POST，保留 q/speaker/chapter/name/page）：
     `{release:当前release, questIds:[65637]}` 时 `q=双剑师` 10 条、`speaker=隆沃尔德`
     20 条、`q=水晶` 0 条，characters 仅隆沃尔德 `20/1`；`[65637,65638]` 时 search
     `q=双剑师` 26 条（20+6 分页）、characters 2 人（隆沃尔德 23/2、贾可 20/1）；
     `questIds:[]` 返回 200 `total=0/items=[]`（绝不回退全库）；过期 release → 409
     `stale_release`、非法/未知 ID → 400 `bad_quest_ids`、非 JSON/坏 body → 415/400；
     全部 5,215 IDs 与 GET 结果一致；前端 409 应重载目录后重绑 release 再重跑 POST，
     绝不自动回退 GET；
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
- **角色档案口径**：只聚合索引 `beats` 中 kind3/8 且有明确说话人的行；过滤规则是保守
  常量（`is_excluded_character_name`），如后续数据出现新的系统/占位标签需更新该函数
  （只影响查询，不需重建索引）。`name` 只做折叠后子串匹配，不做别名映射、SeString 标签
  清洗或中英合并；原始英文标签（如 `LAHABREAEORZEA`/`HYDAELYN`）按原样展示，如需中文名
  应在数据层/上游统一。`lines` 不去重、`quests` 去重任务数；`chapter` 仅精确范围限定，
  仍不提供防剧透进度。
- **角色档案性能**：无 `chapter` 的全量统计按当前 `IndexState` 惰性缓存（一次约 0.18 s
  聚合，外加索引加载/校验；之后 <1 ms）；首次请求冷启动较长，纯 `/search` 部署可先
  `/health` 或先搜索预热。`chapter` 查询每次走 DB 聚合约 2–3 ms；缓存随 release 切换
  自动失效，不落盘、不修改索引。
- **角色出场口径**：`/appearances` 按请求的完整 `speaker` 精确匹配（折叠后），不做别名/
  子串/标签清洗；系统/占位/旁白说话人过滤与 `/characters` 同一函数，命中时返回空（200
  total=0）而不泄漏；只统计 kind3/8、已索引行（空/占位文本已排除），`lines` 不去重；
  `beat` 为该任务首次合格台词的零基下标；排序按 `MIN(b.bid)`（目录/剧情顺序），不是
  questId/章节/名字；`chapter` 只做精确限定，仍不代表防剧透进度。无独立缓存/索引变更；
  `speaker=阿尔菲诺` 约 9–13 ms（533 任务）、全 5,215 IDs POST 约 20–25 ms；空集 ~0.5 ms。
- **限定“只看已完成”模式**：后端只按请求体 `release+questIds` 做无状态过滤，不保存
  用户进度（进度由前端 `progress.ts` 本机保存）；`release` 必须与当前索引一致，过期请
  重载目录后重发 POST，不提供跨 release 自动映射/迁移；`questIds` 必须属于当前索引
  （未知 ID 拒绝，重复允许去重）；`questIds:[]`/任何错误绝不回退全库；全量 5,215 IDs
  与 GET 结果一致，但这仍是一次真实过滤而非“跳过过滤”。每次 POST 在连接内建临时表
  （5,215 IDs 首次约 0.12–0.18 s 聚合；characters 过滤结果在 `IndexState` 内最多缓存
  8 组以便同集合翻页/重复请求 ~0.3–2 ms，release 切换即失效）；搜索 POST 每次走
  FTS/索引查询（约 2–30 ms，取决于 q/chapter）。`questIds` 无固定条数上限，但 body
  上限 1 MiB（约可容纳数万数字；唯一合法 ID 最多当前索引 5,215）。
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
