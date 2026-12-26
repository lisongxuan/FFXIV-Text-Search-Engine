# 剧情选项包（可选）说明

`scripts/story_choices.py` 是一个只读的离线导出器：从已发布剧情包、上游
`lua/conditions.json` 的显式 `YesNo`/`Menu` 调用和 CHS CSV 资源键中，
恢复**可证实**的题干选项，生成可选的静态叠加包。

它不是正文包的一部分，不修改任何旧 beat、不重编号、不推测玩家回答或分支结果；
前端/服务在缺包或数据异常时应完全忽略它，保持原剧情阅读不受影响。

| 文件 | 作用 |
| --- | --- |
| `scripts/story_choices.py` | 选项包离线导出 CLI（仅 Python 标准库） |
| `scripts/test_story_choices.py` | 对应 `unittest` 单元测试（7 项） |

---

## 1. 静态包契约

### 1.1 路径与字段

部署时把选项根目录放在剧情静态包的 `choices/` 下，前端按当前 manifest 的
release 请求：

```text
${import.meta.env.BASE_URL}story/choices/<release>/<questId>.json
```

文件必须且只能包含三个字段：

```json
{"release":"2026-10-06-0000-0000-e110787316f16da030b7","questId":65637,"lines":{"3":["是","否"]}}
```

- `release`：当前故事包 `manifest.release` 的字符串副本，必须与请求 release 一致。
- `questId`：数字，与文件名及当前任务 id 一致。
- `lines`：纯对象；键为**已发布任务 `beats` 的零基下标**的十进制字符串；
  值为选项文本数组（按源 `YesNo`/`Menu` 参数顺序，2 个及以上字符串）。
- 没有 `version`、说明、题干或其它字段；题干仍在原 `quests/<id>.json` 的
  对应 kind2 beat 中，不改写、不重复存储。
- **只输出至少有一个已确认选项组的任务**；没有文件（404）即表示没有可叠加选项。
- 每个键必须指向已发布任务中 `kind === 2` 的题干 beat；同一 beat 至多一个组。
  旧 beat 列表及下标完全不变，选项只是同一 beat 的展示补充。

### 1.2 消费端校验与降级

以下要求供 reader/接入方实现：

1. 仅当当前任务存在 kind2 beat 时才考虑请求该任务的 choices 文件；每个
   `(release, questId)` 最多尝试一次，可缓存失败（404/超时/格式错）。
2. 校验通过条件：HTTP 200、合法 JSON、纯对象且字段恰为 `release/questId/lines`；
   `release === 当前 manifest.release`、`questId === 当前任务 id`；`lines` 为纯对象，
   键为规范十进制非负整数（无前导零、无符号）且存在对应 beat 下标，值为非空字符串
   数组（trim 后均非空，至少 1 项；当前导出器实际保证 ≥2 项且无重复）。
3. 任一校验失败、请求失败、超时或 404：**静默视为无选项包**，不显示全局错误条、
   不重试死循环、不影响正文和其它功能；绝不修改原 beat 编号或内容。
4. 仅在对应 kind2 题干卡片下以纯展示列表显示选项，不可点击/选择；建议附说明：
   > 选项来自原始文本，仅列出明确选项；条件与分支未还原，不影响正文阅读。
5. 选项数组来自源引用顺序；不表示当前可用条件、玩家选择、回答结果或分支跳转。

---

## 2. 导出规则（只确认完整可靠的组）

### 2.1 输入

- 已发布剧情包：`manifest.json`、`<release>/catalog.json`、`<release>/quests/<id>.json`
  （默认 `/tmp/ffxiv-v2-story`）。
- 上游条件：`<reader-out>/lua/conditions.json`（默认仓库同级
  `ffxiv-story-reader/atlas/out`）。`quests` 以 sheet 的小写形式为键，值为条件对象数组；
  读取 `expr` 中的所有 `YesNo(...)` / `Menu(...)` 调用，忽略 scene/neg 的重复出现并去重。
- 文本 CSV：`<mix>/chs/<sheet>.csv`（默认仓库同级 `ffxiv-datamining-mixed`），
  首行须为 `key,0,1`，按第 2 列 text_id 解析第 3 列中文文本。

### 2.2 明确源引用的解析

只接受以下显式调用形式（`TEXT_*` 必须是 CSV 中可解析的非空资源键）：

- `YesNo(TEXT_Q, TEXT_A1, TEXT_A2[, DEFAULT_*])`：恰好 2 个显式答案；尾随
  `DEFAULT_*` 是缺省选择参数，不是选项文本，忽略之。
- `Menu(TEXT_Q, TEXT_A1, TEXT_A2, ...)`：2 个及以上显式答案，顺序即源顺序。

以下调用一律不支持/拒绝（不推测答案）：

- `YesNo(TEXT_Q)` 单参数、`YesNo(TEXT_Q, nil, nil, ...)` 等 `nil` 选项；
- `Menu()` 空调用、参数为 `{}[n]`/`R13`/寄存器/表达式等无法解析为显式 `TEXT_` 键的形式；
- 题干参数非 `TEXT_` 键、选项数不足 2、非 `TEXT_` 选项、未知调用形式。

### 2.3 必过的校验与拒绝原因

只有同时通过以下全部检查的选项组才写入 `lines`：

1. **题干唯一**：CSV 题干文本与当前任务已发布 `kind2` beat 文本精确相等；
   必须恰好命中 1 个 kind2 beat（0 个 → `prompt_not_in_published_kind2`，多个 →
   `ambiguous_prompt_beat`）。
2. **CSV 资源键完整**：题干和全部选项的 `TEXT_` 键都在当前任务 sheet 的 CHS CSV 中；
   缺失 → `csv_key_missing`，同键多行 → `csv_key_ambiguous`，空白 → `empty_text`。
3. **可渲染**：任何题干/选项文本含 `<`（SeString 条件/参数/格式标记）或 NUL →
   `markup_condition`，不做不完整渲染或猜测。
4. **占位符排除**：文本含 `未使用`/`削除`/`删除`/`カット`/`予定削除` 等占位标记 →
   `placeholder_text`。
5. **选项无重复**：数组内文本不可重复，也不能与题干文本相同 → `duplicate_option_text`。
6. **正文不重复**：任一选项文本已与当前任务正文任意 beat 文本完全相等时拒绝：
   - 全部选项都已作为 kind2 beat 平铺 → `option_already_in_kind2`；
   - 否则 → `option_already_in_body`（例如答案已散落在 kind3/X 行或其它正文行）。
   这样不会在已有答案的正文上重复展示，也不删除现有 beat。
7. **同题干引用不歧义**：同一 `(quest, promptKey)` 若出现不同的调用变体（YesNo/Menu
   类型不同、选项键不同、缺省参数不同）→ `ambiguous_same_prompt_key`。
8. **同 beat 不冲突**：不同 promptKey 解析出的题干文本若命中同一 kind2 beat，全部候选
   都拒绝 → `ambiguous_beat_conflict`（不按出现顺序选一个）。
9. 结构错误（manifest/catalog/quest/CSV 文件缺失或损坏、conditions 根结构/数组元素非法）
   直接抛出错误、不写半成品，不针对单个组猜测继续。

### 2.4 计数口径

- `calls`：扫描到的原始 `YesNo/Menu` 调用出现次数（含重复 scene/neg）。
- `call_groups`：按 `(quest, 调用名, 参数列表)` 去重后的调用组数。
- `unsupported_call_groups`：参数不满足显式形式的调用组（`bad_prompt_arg`/`bad_option_args`）。
- `prompt_groups`：通过参数解析后按 `(quest, promptKey)` 归并的题干组数。
- 对每个题干组：`lines`（接受）或 `rejected[reason]`（拒绝），满足
  `prompt_groups == lines + sum(rejected.values())`。
- `options`：接受组内选项文本总数；`quest_files = quests_with_choices`：输出文件数。

---

## 3. CLI 与输出安全

```bash
python3 scripts/story_choices.py \
  --story /tmp/ffxiv-v2-story \
  --out /tmp/ffxiv-v2-choices \
  --reader-out ../ffxiv-story-reader/atlas/out \
  --mix ../ffxiv-datamining-mixed
```

- `--story`：已发布剧情包目录（默认 `/tmp/ffxiv-v2-story`）。
- `--out`：**choices 根目录**（默认 `<story>/choices`）；产物为
  `<out>/<release>/<questId>.json`。要接入静态服务，把这个 `--out` 目录放到静态
  故事根下的 `choices/` 即可（与 `translations/` 同模式）。
- `--reader-out` / `--mix` 默认仓库同级源目录；`--reader-out/lua/conditions.json`
  必须存在。
- 成功时 stdout 输出 JSON 摘要（`ok`、`action="choices"`、`story`、`release`、`out`、
  `release_dir`、`conditions`、`digest`、`bytes`、`quests`、`quest_files`、`quests_with_choices`、
  `lines`、`options`、`by_source`、`by_option_count`、`calls`、`call_groups`、
  `unsupported_call_groups`、`prompt_groups`、`rejected`、`anomalies`）；失败时
  stderr 中文错误、退出码 1。`anomalies` 最多保存 30 条拒绝样例。
- 主剧情包只读：`--out` 不能指向 story 根、`<story>/<release>`（或其子目录）或
  `translations/`（或其子目录）。
- 输出安全：先完成全部解析/校验与内存计算；`out` 下用 `.story-choices.lock`
  `fcntl.flock` 串行化；隐藏暂存目录 `.staging-*` 写完后整体替换
  `<out>/<release>`（旧目录先备份为 `.old-*`，替换失败自动恢复）；成功后清理备份；
  无 `.staging-*`/`.old-*` 残留。失败不产生半成品，主剧情包不被修改。

---

## 4. 真实全量实测（release `2026-10-06-0000-0000-e110787316f16da030b7`）

命令：

```bash
cd FFXIV-Text-Search-Engine
python3 scripts/story_choices.py \
  --story /tmp/ffxiv-v2-story \
  --out /tmp/ffxiv-v2-choices
```

- 输出（独立目录，未改动 `/tmp/ffxiv-v2-story` 或 `/tmp/ffxiv-v2-release`）：
  `/tmp/ffxiv-v2-choices/2026-10-06-0000-0000-e110787316f16da030b7/`
- 872 个 `<questId>.json`，881 个题干组（行），2,054 个选项；JSON 共 **130,876 字节**
  （磁盘约 3.5 MB）；根目录另有内部锁文件 `.story-choices.lock`；无暂存/旧备份残留。
- 构建耗时约 4 秒；落盘目录时间 `2026-12-26T01:06:24+08:00`；确定性树摘要
  `b9174587050cf45e7bdfa23e895c9af4e9ef0bebe6e178d72e096c16c6b8fbf5`
  （`bytes=130876`）；`verify` 返回 `ok=true`、872 文件/881 行/2,054 选项，摘要一致。
- 主剧情包 10,435 个文件哈希前后完全一致；`story_export.py verify --out /tmp/ffxiv-v2-story`
  仍 `ok=true`；全部 872 个输出文件通过结构校验（字段、release/questId、beat 键、
  非空/无重复选项）。

### 4.1 覆盖率

| 指标 | 数值 |
| --- | ---: |
| 目录任务 | 5,215 |
| 写出 choices 文件的任务 | 872（16.7%） |
| 已确认题干组（`lines`） | 881 |
| 选项文本总数 | 2,054 |
| 原始 `YesNo/Menu` 调用（`calls`） | 5,502 |
| 去重调用组（`call_groups`） | 2,753 |
| 参数形式不支持的调用组 | 698（`bad_option_args` 467、`bad_prompt_arg` 231） |
| 通过参数解析的题干组（`prompt_groups`） | 1,997 |
| 接受组 / 题干组 | 881 / 1,997 ≈ 44.1% |
| 接受来源 | `Menu` 835、`YesNo` 46 |
| 接受组选项数分布 | 2 项:627，3 项:231，4 项:15，5 项:5，6 项:1，7 项:1，9 项:1 |

拒绝原因（题干组计数，合计 1,116；1,116 + 881 = 1,997）：

| 原因 | 数量 | 说明 |
| --- | ---: | --- |
| `ambiguous_beat_conflict` | 403 | 多组不同 promptKey 的题干文本相同并命中同一 kind2 beat（如大量通用“如何作答？”“要说什么？”） |
| `prompt_not_in_published_kind2` | 493 | 显式引用的题干没有出现在已发布 kind2 中 |
| `option_already_in_kind2` | 79 | 答案已全部作为 kind2 beat 平铺在正文 |
| `markup_condition` | 54 | 题干/选项含 `<...>` 条件或参数标记，无法可靠静态渲染 |
| `ambiguous_same_prompt_key` | 32 | 同一题干 key 出现不同 YesNo/Menu 或不同选项变体 |
| `ambiguous_prompt_beat` | 31 | 题干文本在已发布 kind2 中重复出现，无法唯一对应 |
| `option_already_in_body` | 24 | 任一选项文本已与正文其它 beat 相同（如被平铺或散落的答案） |
| 其它（`csv_key_missing`/`csv_key_ambiguous`/`empty_text`/`duplicate_option_text`/`placeholder_text`） | 0 | 全量数据未触发；单测已覆盖 |

### 4.2 真实样例

**已确认，含关键修复样例 65637**：

- `65637`（如何加入双剑师行会）：已发布 kind2 题干 `你想要加入双剑师行会吗？`
  位于 **beat 3**（beats[0..1] 为 kind7 CG，beats[2] 为 kind5 任务开始，
  beats[4] 起为正文对话）。源条件为 `YesNo(TEXT_CLSROG001_00101_Q1_000_040,
  TEXT_CLSROG001_00101_A1_000041, TEXT_CLSROG001_00101_A1_000042, DEFAULT_NO)`，
  CSV 文本为 `是`、`否`；答案不在任何已发布 beat 中，因此恢复为：
  ```json
  {"release":"2026-10-06-0000-0000-e110787316f16da030b7","questId":65637,"lines":{"3":["是","否"]}}
  ```
- `65638`（悄然声息的双剑师）：`{"2":["是","否"]}`（YesNo）。
- `65646`（破烂粉碎团）：`{"3":["冰凉的麦酒","高浓度的麦酒","浓度超低的麦酒"]}`（Menu 3 项）。
- `66053`（阴云笼罩）：`{"34":["“祈祷”","“诅咒”","“野玫瑰”","取消"]}`（Menu 4 项，原 choices 结构已损坏，仍由显式源引用+CSV+题干验证恢复）。
- 多组任务（共 9 个：`66095`、`67669`、`67900`、`68051`、`68151`、`69590`、
  `69592`、`70221`、`70904`）：`67669`（金碟游乐场的新节目）输出
  `{"2":["知道了！","确认至今为止收集到的证词及证据","取消"],"126":["是","否"]}`。

**被拒绝 / 无文件样例（不猜、不重复）**：

- `66047`（英雄之卵）：显式 `YesNo` 的题干在 beat 171，`是/否` 已作为 kind2
  beat 172/173 平铺 → 不导出（`option_already_in_kind2`）。
- `66216`（前行之路（双蛇党））：显式 `YesNo`/`Menu` 的题干与选项均已在
  发布正文的 kind2 平铺（并交错排列）→ 不导出。
- `68290`（平价集市）：显式 `Menu` 的 Q1 有 8 个选项，但 `放弃报告` 已出现在正文
  其它 beat → `option_already_in_body`；Q2–Q10 的题干未出现在已发布 kind2 →
  `prompt_not_in_published_kind2`；不导出。
- `66057`（逃离中央堡）、`66219`（森林的意志给我指引）：conditions 中没有显式
  `YesNo/Menu(...)` 调用（正文里有 `是/否` 或选项），没有可取源键 → 无文件。
- `65564`（前往烤饼练兵所）、`65636`（小小的人儿大大的梦想）：无相关显式调用 → 无文件。

---

## 5. 接入方法

1. **生成/验收**：
   ```bash
   python3 scripts/story_choices.py --story /tmp/ffxiv-v2-story --out /tmp/ffxiv-v2-choices
   python3 scripts/test_story_choices.py
   ```
2. **静态部署**：把 `/tmp/ffxiv-v2-choices` 作为 `choices/` 放到真实故事静态根：
   - 独立验收可保留 `/tmp/ffxiv-v2-choices`，由测试/临时静态服务在
     `<story-root>/choices` 处映射该目录；
   - 正式/临时发布时：`cp -a /tmp/ffxiv-v2-choices /path/to/story/choices`（或对
     对应 release 目录做只读叠加/软链）；请求 URL 为
     `${BASE_URL}story/choices/<release>/<questId>.json`。
3. **前端**：按 §1.2 校验并请求；只对含 kind2 的任务请求且每任务每 release 只尝试
   一次；失败静默忽略；在对应 kind2 题干卡片下纯展示选项，并显示
   “条件与分支未还原”的说明；不改变 beat 下标/正文，不把选项当作玩家选择。
4. **版本更新**：选项包与 `manifest.release` 绑定；重新构建剧情包后重新运行本工具
   并替换 `choices/<release>/`，旧 release 的 choices 不改变；不要修改
   `<release>/quests/*.json` 来合入选项。
5. **发布编排**：本工具独立输出，不修改 `story_export.py`/`story_release.py`；
   若需进入统一发布流程，可在 story 导出后、发布指针切换前把
   `--out` 的 choices 目录复制/软链到该版本 story 根的 `choices/`，并在发布校验中
   检查 `<release>/` 目录与 choices 文件集合一致。

### 5.1 只读校验与确定性树摘要

```bash
python3 scripts/story_choices.py verify \
  --story /tmp/ffxiv-v2-story \
  --choices /tmp/ffxiv-v2-choices
```

- `verify` 是只读子命令（不写任何文件）；`--choices` 为 choices 根目录（默认
  `<story>/choices`），期望其下存在 `<release>/` 目录；**空 release 目录是合法空包**
  （`files=lines=options=0`）。
- 校验内容：manifest release 与 `choices/<release>` 匹配；`<release>/` 下只能是规范
  命名 `<qid>.json` 的普通文件且 qid 存在于 catalog（缺失文件允许，代表无选项）；
  不允许子目录或其它文件；每个文件必须恰好含 `release/questId/lines`，`release` 相等、
  `questId` 与文件名相等；`lines` 非空，键为规范十进制非负整数且对应已发布任务中
  `kind===2` 的 beat；选项数组至少 2 项、全为非空字符串、无重复、无占位/条件标记、
  且不与正文任一 beat 文本相同。
- `verify` 的 stdout 摘要含 `ok`、`action="verify-choices"`、`release`、`choices`、
  `release_dir`、`quests`、`files`、`lines`、`options`、`bytes`、`digest`；校验失败
  stderr 中文错误、退出码 1。
- **确定性树摘要**（导出与 verify 使用同一算法，可复用于发布 build 名）：
  ```text
  sha256( b"ffxiv-story-choices-v1\n"
          + 按 qid 数值升序，对每个文件拼接:
            ("<qid>.json" UTF-8) + b"\0" + 原文件字节 + b"\0" )
  ```
  导出器按 qid 升序、beat 数值升序写入紧凑 UTF-8 JSON + 单个换行，无时间戳；
  相同输入重复导出的文件字节、摘要稳定；`choices/.story-choices.lock` 不计入摘要。

统一发布编排（如 `story_release.py --with-choices`）可按以下方式接入：

1. 调用 `python3 scripts/story_choices.py --story <staging>/story --out <staging>/story/choices [--reader-out ...] [--mix ...]`；
   `--out` 传 `<story>/choices` 允许且推荐（默认即此）；摘要中 `release` 必须等于
   `<staging>/story/manifest.release`，`ok=true`。
2. 调用 `python3 scripts/story_choices.py verify --story <staging>/story --choices <staging>/story/choices`
   复用本脚本校验；摘要 `files/lines/options/digest` 可供编排层记录、命名 build 与做
   树摘要校验。
3. 空包（0 文件）合法：导出器仍创建空的 `<staging>/story/choices/<release>/`，
   verify 返回 `ok=true`、`files=0`，摘要为上述哈希的 header 值；编排可把
   “启用 choices 但 0 组”视为合法版本。

---

## 6. 测试

```bash
python3 scripts/test_story_choices.py
```

当前 `7` 项全部通过，覆盖：

- 接受/恢复（YesNo 缺失答案、Menu 多组、同调用跨 scene/neg 去重）；
- 65637 类场景（题干唯一、选项不在正文、beat 下标不变、无多余字段）；
- 正文已平铺答案（kind2 与其它正文）、未发布题干、题干多 beat、同 promptKey 多 variant、
  同 beat 冲突、条件标记、占位符、重复选项、CSV 缺键/空文本；
- 不支持调用参数（`YesNo(Q)`、`nil` 选项、空 `Menu()`、`{}[]`、非 TEXT 参数）；
- 输出边界（story/root/release/translations 拒绝）、结构错误（缺 conditions/CSV、
  非法 conditions 数组元素）、锁失败不吞、替换失败恢复旧目录、重复导出原子替换；
- `verify` 只读校验、空包合法、摘要/字节一致，以及额外字段、错误 release、
  非 kind2 beat、重复/单项选项、占位符、正文重复、未知 qid、非 JSON 文件等
  篡改拒绝；
- CLI 成功 JSON 摘要、`verify` 子命令和失败非零退出。

---

## 7. 限制与维护

- 只读取 CHS CSV；不输出英/日选项，也不做翻译/术语改写。
- 只恢复 `conditions.json` 中显式、可解析的 `YesNo/Menu` 引用；反编译条件中的
  `Menu()` 空参、`{}[n]` 动态参数、`nil` 选项、寄存器表达式一律拒绝（真实全量中
  698 个调用组因此未进入题干组校验）。
- 仅当题干在已发布 kind2 中唯一精确匹配且正文中没有选项文本重复时才导出；因此
  通用题干（如“如何作答？”）出现多组源引用或重复题干时会全部拒绝
  （ `ambiguous_beat_conflict` / `ambiguous_prompt_beat`），不会按顺序猜配。
- 条件选项文本（含 `<Sheet>/<If>/<Switch>/<Highlight>/<UIO...>` 等）无法可靠静态渲染，
  一律拒绝；不解析 Lua 条件判断“某选项当前是否可用”，也不恢复分支应答。
- 选项数组只给出文本和源顺序；不包含选项 ID、条件、回答结果、跳转目标或正确/错误标记。
- 缺失文件/404、损坏内容、release 不匹配在消费端都应视为“无选项包”；不要把它当错误，
  不要因此隐藏/移动正文 beat。
- 上游 conditions/CSV 更新后重新运行本工具；旧的 `choices/<release>/` 与 release 绑定，
  不要手工改 JSON 字段或向 `<release>/quests/` 写回选项。
