# 剧情静态包与行级译文包说明

本文说明以下三个交付物的契约、用法、校验与实测结果：

| 文件 | 作用 |
| --- | --- |
| `scripts/story_export.py` | 从 `ffxiv-story-reader` 的 QRD 离线导出/校验/回滚剧情静态包（仅 Python 标准库） |
| `scripts/story_translations.py` | 从已发布剧情包 + 上游生成流程产物构建精确行级 en/ja 译文包（仅标准库） |
| `scripts/test_story_export.py` / `scripts/test_story_translations.py` | 对应 `unittest` 单元测试（各 22 / 13 项） |

运行环境：Python 3.8+（验证环境 Python 3.11.2），无第三方依赖。

---

## 1. 剧情静态包契约

### 1.1 布局与字段

静态包中相对 `import.meta.env.BASE_URL` 的 `story/` 目录即导出命令的 `--out` 目录。部署时把导出目录放到静态根目录的 `story/` 下（如 `frontend/public/story`，构建后为 `dist/story`），前端按以下相对 URL 加载：

```text
${import.meta.env.BASE_URL}story/manifest.json
${import.meta.env.BASE_URL}story/{release}/catalog.json
${import.meta.env.BASE_URL}story/{release}/quests/{id}.json
```

```json
// <story>/manifest.json
{"schema":1,"release":"2026-10-06-0000-0000-e110787316f16da030b7","version":"2026.10.06.0000.0000"}

// <story>/<release>/catalog.json
{"chapters":[{"id":1,"title":"重生之境1","quests":[{"id":65998,"name":"前往盛夏农庄","sheet":"quest/004/SubSea050_00462"}]}]}

// <story>/<release>/quests/<id>.json
{"id":65998,"name":"前往盛夏农庄","beats":[{"kind":5,"speaker":"","text":"前往盛夏农庄"}]}
```

- `manifest.json` 必须且只能包含 `schema`（固定 `1`）、`release`（`^[A-Za-z0-9_-]+$`）、`version`（来源版本，必填）。
- `catalog.json` 必须且只能包含 `chapters`；章节为 `{id, title, quests}`，任务为 `{id, name, sheet}`。
- `quests/{id}.json` 必须且只能包含 `{id, name, beats}`；beat 必须且只能包含 `{kind, speaker, text}`。
- JSON 为 UTF-8 紧凑编码（无多余空格、单个换行结尾）。
- `sheet` 为规范化路径且**无扩展名**（源数据若带扩展名会去掉最后一段扩展名），真实数据中 5,215 个任务的 `sheet` 全部唯一。
- 任务 `name` 允许为空字符串（真实数据仅 `#70320` 为空）；任务 `id` 全局唯一。
- `version` 为**来源客户端版本**（国服 `ffxivgame.ver`），当前数据为 `2026.10.06.0000.0000`（≈7.57）。上游记录见 `ffxiv-story-reader/README.md`（“数据基线/客户端版本”）、`docs/raw-rebuild-verification.md`、`docs/research/A01-platform-format.md`、`atlas/atlas_core.py`、`atlas/sqpack.py`。`viewer/data/manifest.json` 的 `generated = 2026-12-19T22:04:00` 是数据生成时间，不能代替客户端版本。

### 1.2 章节顺序与分类篇

`catalog.chapters` 顺序严格按 `rd/index.json`：先 `chapters`（主线章节），后 `groups`（分类篇），两者内部保持源顺序（真实数据按 id 升序）。

- 主线章节：`id < 10000`（真实数据 203 章，id 1..204，缺 190）。
- 分类篇：`id >= 10000`（真实数据 62 篇，id 10001..10063，缺 10012）；`title` 为分类名（如“军队任务”“季节活动”）。
- 契约没有 `section` 字段，不把分区名拼进 `title`；前端可用 `id >= 10000` 识别分类篇并单独排版。
- 每章 `quests` 保持该章 QRD 文件内的原始任务顺序。

### 1.3 beat 映射

保留全部 kind（0..8）与原始顺序，不裁剪、不去重；只保留契约三字段（`b = [kind, tag, who, text, ...]`）：

| 输出字段 | 来源 |
| --- | --- |
| `kind` | `b[0]`（非负整数） |
| `speaker` | `b[2]`（`who`，中文显示名；空则为 `""`） |
| `text` | `b[3]`（原文；保留换行与游戏私用区图标字符） |

`b[1]`（tag）、`b[4]`（place）、cuts、scenes、prereq、bgm、actors 等不导出。

| kind | 含义 | speaker | text |
| ---: | --- | --- | --- |
| 0 | 日志 | `""` | 日志文本 |
| 1 | 待办 | `""` | 待办文本 |
| 2 | 选项/问答 | `""` | 问题/选项文本 |
| 3 | 对白 | `b[2]`（旁白/系统行为空，不回退技术 tag） | 对白文本 |
| 4 | 过场标记 | `""` | `""`（实际过场台词在后续 kind 8） |
| 5 | 任务开始 | `""` | 任务名 |
| 6 | 任务结束 | `""` | `""` |
| 7 | CG 标记 | CG 标题/标签（共 4 条） | `""` |
| 8 | 过场台词 | 说话人显示名 | 过场台词文本 |

前端渲染建议：kind 3/8 展示“说话人 + 台词”；kind 7 用 `speaker || text` 作事件标题；kind 4/6 渲染为事件标记；kind 0/1/2/5 直接显示 `text`。

---

## 2. 剧情导出 CLI 与数据安全

### 2.1 命令

```bash
# 导出（可省略 export 子命令；--out 即 story/ 目录，默认源为仓库同级 ffxiv-story-reader/.../rd）
python3 scripts/story_export.py export \
  --source ../ffxiv-story-reader/atlas/out/viewer/data/rd \
  --out /tmp/ffxiv-v2-story \
  --version 2026.10.06.0000.0000

# 校验当前 manifest 发布 / 指定历史 release
python3 scripts/story_export.py verify --out /tmp/ffxiv-v2-story
python3 scripts/story_export.py verify --out /tmp/ffxiv-v2-story --release <release>

# 回滚到历史上一版本 / 指定版本（保留全部历史发布目录）
python3 scripts/story_export.py rollback --out /tmp/ffxiv-v2-story
python3 scripts/story_export.py rollback --out /tmp/ffxiv-v2-story --to <release>
```

- `--version`（别名 `--source-version`）必填，1..128 字符非空单行文本，写入 `manifest.version` 并参与内容指纹；推荐始终填客户端版本 `2026.10.06.0000.0000`。
- `--out` / `-o` / `--output` 必填；`--source` / `-s` 可选。
- 成功时 stdout 输出 JSON 摘要；失败时 stderr 中文错误并返回非零码。

### 2.2 离线安全解析与校验

1. QRD 文件按 UTF-8（去可选 BOM）读取；整文件必须匹配 `^\s*QRD\((\d+),\s*(\[.*\])\s*\)\s*;\s*$`。
2. 仅对捕获的 `[...]` 调用 `json.loads`，禁止 `NaN/Infinity` 与重复键；任何 JS 表达式、函数调用、附加脚本或尾随代码都会报错；**不执行任何 JS**。
3. 校验 QRD 编号与 `index.json` 条目 id 一致；源目录不得缺少索引引用文件，也不得出现索引未引用的额外 `c*/x*.js`；`rd/index.js` 不读取、不执行。
4. 校验每章任务数、beat 数、总任务数、`n_chars`（若索引提供）与解析结果一致；任务 id 全局唯一、`sheet` 唯一且路径安全（拒绝 `..`、反斜杠、绝对路径、控制字符）。
5. 导出前对暂存目录与历史目标做完整结构、文件集合、字段与摘要校验。

### 2.3 内容指纹、原子发布、重复导入与回滚

- 摘要：`SHA-256("ffxiv-story-release-v1\n" + "schema=1\nversion=<version>\n" + "catalog=<字节数>\n<catalog.json>\n" + 按任务 id 升序的 "quest=<id>:<字节数>\n<quests/{id}.json>\n")`。
- `release = <版本安全前缀>-<摘要前 20 位十六进制>`；安全前缀只保留 `[A-Za-z0-9_-]`（否则替换为 `-`，截断 32 字符，空则 `v`），因此恒满足 `^[A-Za-z0-9_-]+$`。
- 指纹基于导出的精简内容（catalog + 任务 beats + 版本 + schema）；版本或任一导出内容变化都会产生新 `release`。
- 发布流程：在输出目录内建隐藏暂存目录 `.staging-*` → 写入并校验 → 计算 release → 已有同 release 且校验通过则复用，损坏则隔离替换；否则原子重命名为 `<release>/` → 两个文件都需更新时先原子写状态文件 `.story-export-state.json`，再用“同目录临时文件 + fsync + `os.replace`”原子切换 `manifest.json`。若 manifest 切换失败，会自动把状态文件恢复为操作前的字节（原本不存在则删除），失败操作不留下 state/manifest 不一致；若补偿回退本身也失败，或进程恰在两次写入之间崩溃，下一次导出/回滚会以当前 manifest 为准自动恢复状态（导出会按 manifest 对账；`verify` 在恢复前会明确报 `state.current` 与 manifest 不一致）。
- 目录锁：同一输出目录的导出/回滚用 `.story-export.lock` 的 `fcntl.flock` 串行化；获取锁失败会报错退出且不产生发布；正文成功后释放锁失败也会报 `StoryExportError` 并使 CLI 非零退出（已提交的数据保持一致）；若正文本身已出错，则保留原错误、不被解锁错误掩盖。
- 重复导入相同源与版本：`release` 不变，`reused=true`、`manifest_changed=false`，manifest/catalog/任务/状态文件字节不变。
- 回滚与激活时间线（`history` 是激活顺序，`current` 可停在中间；所有历史 `<release>/` 目录与 `releases` 元数据永久保留，不因回滚或时间线截断而删除）：
  - 默认 `rollback`：切到 `current` 在 `history` 中的前一项；连续默认回滚按时间线逐级向更早回退（如 V1→V2→V3 依次回滚到 V2、V1）。回滚本身不删除 `current` 之后的原有前向项，可用 `--to` 前滚。
  - 回滚后再导出新版本：从当前项截断其后的旧前向项，再追加新版本；被截断的 release 目录和元数据仍保留，可用 `--to` 显式选择。示例：V1→V2→默认回滚到 V1→导出 V3（时间线变为 `[V1, V3]`）→默认回滚应到 **V1**（不再回到被截断的 V2）；V2 仍可通过 `--to V2` 显式切回（切换后时间线为 `[V1, V3, V2]`，再默认回滚回到 V3）。
  - 显式 `--to R`：若 R 在当前时间线中，仅移动 `current`（不改 `history`）；若 R 已不在当前时间线但在 `releases` 中，则视为最新一次激活：从当前项后截断并追加 R，之后默认回滚回到切换前的 `current`。
  - 每次切换前完整校验目标 release 的内容、摘要与目录名指纹；校验失败不改 manifest/state，已保留的其它 release 不受影响。
- 故障恢复与校验：`verify` 严格检查 `state.current == manifest.release`，不一致会明确报错；完成一次成功导出或回滚（或对保留版本显式 `--to`）会按当前 manifest 恢复状态。状态写失败、manifest 写失败（含补偿回退失败）、锁获取/释放失败等故障注入场景不需要手工删除或修改状态文件，按提示重试/重新导出即可恢复一致。
- 输出根目录下的 `.story-export-state.json`、`.story-export.lock`、`.staging-*`、`.corrupt-*` 为工具内部文件，前端无需请求。

### 2.4 真实全量导出结果

当前 `/tmp/ffxiv-v2-story`：

- `manifest.json`：`{"schema":1,"release":"2026-10-06-0000-0000-e110787316f16da030b7","version":"2026.10.06.0000.0000"}`
- 发布目录：`/tmp/ffxiv-v2-story/2026-10-06-0000-0000-e110787316f16da030b7/`（`catalog.json` + 5,215 个 `quests/<id>.json`，共 5,216 文件、41,140,114 字节）
- 完整摘要：`e110787316f16da030b756a71945f6d5e3262d1da3c3eccc2b07161b7aeb7657`
- 历史发布按回滚策略保留（如 `2026-12-19-7c22a42c136653c23848`），`verify --release` 可校验；当前 manifest 只指向上述客户端版本发布。

统计（导出摘要与 `verify` 一致）：

| 指标 | 数值 |
| --- | ---: |
| 源 QRD 文件 | 265（203 `c*.js` + 62 `x*.js`） |
| 章节/分类篇 | 265（主线 203 + 分类 62） |
| 任务 | 5,215（主线 2,558 + 分类 2,657） |
| beat | 294,995 |
| 正文字符数（`sum(len(text))`） | 9,483,742（= 源 `index.json n_chars`） |
| kind 0/1/2/3/4 | 23,466 / 19,272 / 2,067 / 207,688 / 2,338 |
| kind 5/6/7/8 | 5,215 / 5,215 / 4 / 29,730 |
| 空任务名 | 1（`#70320`） |

验收：`verify` 通过；相同源与版本重复导出 `reused=true` 且文件字节不变；单元测试 `Ran 22 tests ... OK`。

### 2.5 源数据已知特征（按契约原样处理）

1. 索引 id 不连续：主线缺 `190`，分类篇缺 `10012`；保留现有 265 项，不伪造空章节。
2. 空任务名：`#70320`（源 `c171.js`）`name=""`，其 kind 5 文本也为空。
3. 私用区图标字符：1,257 个任务、2,898 条 beat 含 2,911 个 PUA 字符（`U+E0BE` 2747、`U+E0BF` 101、`U+E051` 50、`U+E052` 9、`U+E050` 4），原样保留。
4. 空字段：31,527 条 kind 3 的 `speaker=""`（旁白/系统行）；kind 4 共 2,338 条、kind 6 共 5,215 条 `speaker/text` 为空；kind 7 共 4 条标题在 `speaker`；kind 2 有 95 条 `text=""`；kind 5 仅 `#70320` 文本为空。
5. 同名任务 69 组（如“冒险者入门”8 次），但 `id` 与 `sheet` 均唯一。
6. `#65637` 含两条 kind 7（“2.0 片头 CG”“自定义容器 00003.dat（归属 U）”）。
7. 少量 speaker 仍为英文内部名：kind 8 共 5,353 条、kind 3 共 755 条（上游别名解析结果，不翻译改写）。

---

## 3. 行级译文包

### 3.1 契约

静态可选译文包位于 `story/translations/<release>/<questId>.json`（与主剧情包同 release）：

```json
{
  "release": "2026-10-06-0000-0000-e110787316f16da030b7",
  "questId": 65998,
  "version": "7.58",
  "lines": {
    "2": {"en": "Still in Limsa, are ye, <Split(...)/>?", "ja": "よう、…"},
    "3": {"en": "I'd like ye to visit…", "ja": "霊災後に拓かれた入植地でな。…"}
  }
}
```

- 文件必须且只能包含 `release`、`questId`、`version`、`lines` 四字段；`questId` 为数字，与文件名一致。
- `release` 等于当前剧情包 manifest 的 release；`version` 是**译文数据版本**（如 `7.58`），与剧情客户端版本无关。
- `lines` 的键是阅读 beat 的**零基下标**（字符串数字，对应 `quests/<questId>.json` 的 `beats[下标]`）；值为 `{en, ja}`，两个字段均为字符串，至少一个非空。
- `en` / `ja` 为多语言 CSV 原文（可能含 SeString 标记如 `<Highlight>…</Highlight>`、`<Split(...)/>`、换行等），前端按“保留原文可查看 + 常见标签友好处理”展示。
- **单语保留**：结构化定位且内容校验通过后，只要 `en`、`ja` 至少一语非空就写入 `lines`；缺失的一语用空字符串 `""` 表示，保留已验证的另一语。只有 `en`/`ja` **两者都为空**或仅空白字符，或内容无法验证的行不写入；**绝不以中文或文本相似度猜测补齐**。仅空白字符（空格/制表符/换行/全角空格等）的译文按缺译处理并归一为 `""`，计入 `blank_translation_fields`。前端逐语判断空串/缺行并提示缺译。
- 每个任务都输出一个文件；没有任何可译行时 `lines` 为 `{}`（当前真实数据 5,215 个任务均有至少一行）。

### 3.2 CLI 用法

```bash
python3 scripts/story_translations.py \
  --story /tmp/ffxiv-v2-story \
  --out /tmp/ffxiv-v2-story/translations \
  --version 7.58 \
  --reader-out ../ffxiv-story-reader/atlas/out \
  --mix ../ffxiv-datamining-mixed
```

- `--story`：已发布剧情包目录（默认 `/tmp/ffxiv-v2-story`），读取 `manifest.json` 确定 release。
- `--out`：译文根目录，默认 `<story>/translations`；输出 `<out>/<release>/<questId>.json`。
- `--version`（别名 `--translation-version`）：译文数据版本，默认 `7.58`；非空单行文本，写入每个任务文件。
- `--reader-out`：上游 `ffxiv-story-reader/atlas/out`，默认仓库同级路径；读取 `quest_full.jsonl`、`timeline/timeline.jsonl`、`cutscene_text.json`、`cutscene_cuts.json`、`lua/voice_dur.json`、`npc/alias/speaker_alias.json`。
- `--mix`：三语 CSV 根目录（含 `chs/en/ja`），默认仓库同级 `ffxiv-datamining-mixed`。
- 安全约束：`--out` 不能指向 `--story` 根目录或其 `<release>/` 子目录；脚本对主剧情包**只读**，只写 `--out`。
- **目录锁**：同一 `--out` 下的构建/替换由隐藏文件 `<out>/.story-translations.lock` 的 `fcntl.flock(LOCK_EX)` 串行化；有 `fcntl` 的平台获取锁失败会报错退出（不吞掉锁错误），不执行任何写入。
- **失败安全与替换失败恢复**：所有任务先写入 `--out` 下的隐藏暂存目录 `.staging-*`，全部成功并校验文件集合后再替换 `<out>/<release>`。若目标已存在，先改名为隐藏备份 `.old-<release>-<pid>-<ns>`，再将暂存目录改名为 `<out>/<release>`；第二步失败时自动把备份改回 `<out>/<release>`，并抛出带上下文的 `StoryTranslationError`（若恢复也失败，错误中会保留备份路径供人工恢复）；成功后清理备份。任何失败都不改变主剧情包、不留半成品，已有译文目录保持或恢复原状。
- **非原子窗口说明**：目录替换由两次 `rename` 组成（目标→备份、暂存→目标），标准库无法原子交换两个目录，因此两次 `rename` 之间 `<out>/<release>` 会有极短的不可见窗口（此时并发读取该 release 可能短暂 404，重试即可；主剧情包 `story/<release>/` 与 `manifest.json` 不受影响）。目录锁只串行化写入者，不阻塞读取者。若进程恰好崩溃在窗口内，旧内容仍在隐藏 `.old-*` 备份中（目标缺失），可人工改回；成功重跑会建立新目标（旧备份可手动清理）。
- **错误包装**：单 beat/任务错误统一包装为 `StoryTranslationError` 并附带任务 id/quest sheet/beat 下标/kind 上下文；文件读写、JSON、锁、暂存、替换等 `OSError` 也统一包装；CLI 将中文错误写到 stderr 并返回非零码。
- 成功时 stdout 输出 JSON 摘要（`ok`、`action="translations"`、`release`、`version`、`out`、`release_dir`、`quests`、`quest_files`、`quests_with_lines`、`beats`、`text_beats`、`lines`、`bilingual_lines`、`monolingual_lines`、`en_only_lines`、`ja_only_lines`、`omitted_no_translation`、`blank_translation_fields`、`coverage_text_beats`、`bilingual_coverage_text_beats`、`coverage_all_beats`、`unverified`、`by_kind`、`content_checks`、`anomalies`），失败时 stderr 中文错误并返回非零码。

### 3.3 阅读 beat → 源键的结构化推导（不猜）

上游生成流程：`build_reader.py` 按顺序读取 `timeline.jsonl`，做少量过滤/字段变换后写入 `rd/*.js` 的 QRD（即已发布剧情包）；`story_export.py` 再精简为 `beats`。译文构建复现该流程来定位每个阅读 beat 的源键：

1. **对齐已发布 beat 与时间线**：对每个任务，按与 `build_reader.py` 相同规则变换 `timeline.jsonl` 的 beat（`KIND` 映射、跳过 `tag` 以 `DUMMY` 开头或文本以 `（因todo` 开头的行、`Q1/A1` 等 tag 转为 kind 2、CG/过场/任务起止的 speaker 规则、speaker 别名回退），要求变换结果与已发布 `beats` 的 `(kind, speaker, text)` 逐条完全一致；不一致立即失败，不生成半成品。
2. **按 kind 取源键**：

| kind | 源键推导 |
| ---: | --- |
| 0 日志 | `TEXT_<SHEET大写>_SEQ_<seq:02d>` |
| 1 待办 | 同 sheet CSV 中按文件顺序匹配 `_TODO_(\d+)$` 的最后一行为准（复现 B04 `nested_text` 最后写入语义，覆盖 `TODO_nn` 与 `QIB_TODO_000` 等） |
| 2 选项/问答 | 时间线 `choice`：按 CSV Q/A 解析规则（`Q<n>_<grp>_<idx>`，last-wins）取该 `group` 的 `Q1` 行；时间线带 `Q/A` tag 的 `line`：按下方 D 行规则取得 `raw` 后解析 |
| 3 对白 | `form=D`：按 `(speaker_tag, group, idx, text)` 对 `quest_full.dialogue` 中 `seq != None` 的条目做 FIFO 顺序匹配取得 `raw`；`form=X`：直接取时间线 `raw`；`form=G`：按 `cutscene_row` + `g_block`（场景键 `int(key)//10 == g_block`）+ `idx % 1000` 定位 `cutscene_text.scenes` 行；随后以 `TEXT_<SHEET大写>_<raw>` 或 `TEXT_<raw>` 在该 sheet CSV 唯一解析 |
| 4 过场标记 | 无文本；其后紧跟的 kind 8 行展开如下 |
| 5 任务开始 | `Quest.csv` 中以 quest id 为键的 `Name` 列（chs/en/ja） |
| 6 任务结束 | 无文本 |
| 7 CG 标记 | 无文本（标题在 speaker） |
| 8 过场台词 | 用 `cutscene_row` 取 `cutscene_text.lines`，按上游 `pick_window`（`cutscene_cuts.json` + `voice_dur.json`，上限 600 行）选出窗口；每行以 `cutscene_text` 的 `id` 与 `text_sheet` 作为源键，`idx` 与已发布 kind 8 逐条对齐 |

3. **三语同键查找**：按 `(sheet 相对路径, text_id)` 在 `ffxiv-datamining-mixed/{chs,en,ja}/<sheet>.csv` 查找；要求每语种文件存在、text-id 唯一、三语 `row_key` 一致；`Quest.csv` 按 quest id 查找。任一结构性缺失/不一致立即失败；不按文本内容匹配或翻译。
4. **内容验证（CHS 源文 vs 已发布文本）**：支持以下确定性等价并记录计数：
   - `exact`：完全一致；
   - `strip`：去首尾空白后一致（英文/待办等上游 `strip()` 行为）；
   - `newline_escaped`：G 行 CSV 换行对应时间线字面 `\n`；
   - `newline_fullwidth`：kind 8 行 CSV 换行对应已发布文本中的 `\u3000`；
   - `markup_literal`：CSV 含标记，删除不可见参数/格式标记（`<Sheet(...)/>`、`<Highlight>…</Highlight>`、`<UIForeground>/<UIGlow>/<Value>/<ResetTime>/<Unknown*>/<TwoDigitValue>` 及函数表达式）后，保留全部可见普通文本；无 `If/Switch` 条件块时，这些可见文本片段必须按顺序出现在已发布文本中；
   - `markup_conditional`：保留 `If/Switch` 条件块内各分支的**可见文本**作为证据（不再整段删除）。有非条件可见文本时，先要求其按顺序匹配；若没有非条件可见文本（纯 `If/Switch` 行），则必须至少有一个条件分支的可见文本片段按顺序出现在已发布文本中；否则 `markup_unverified`。`Switch` 的 `<Case>` 各分支同理；
   - `markup_unverified` / `mismatch`：可见证据存在但不匹配，或标记未闭合等畸形情况 → **该行不写入 lines**，计入 `unverified` 与 `anomalies`，不猜测；
   - `markup_no_evidence`：原文全是不可见参数/标记（如纯 `<Highlight>ObjectParameter(1)</Highlight>`、纯 `<Sheet(...)/>`，或条件分支中没有任何可见文本）→ **零证据必须拒绝**，计入 `unverified` 与 `anomalies`，不得凭任意已发布文本放行（反例见测试）。
5. **输出判定**：内容验证通过后，`en`、`ja` 至少一语在去除空白后非空即写入 `lines`；仅空白字符的译文视为缺译并写空字符串 `""`（保留另一语，计数 `blank_translation_fields`）。`en`/`ja` 均为空或仅空白（`omitted_no_translation`）、内容未验证（`unverified`）或空文本 beat（无文本的 kind/空任务名）不写入。

### 3.4 真实构建结果与覆盖率

当前真实构建（release `2026-10-06-0000-0000-e110787316f16da030b7`，译文版本 `7.58`）输出：

- `/tmp/ffxiv-v2-story/translations/2026-10-06-0000-0000-e110787316f16da030b7/`：5,215 个 `<questId>.json`，共 82,122,687 字节（约 89 MB 磁盘占用）；译文根目录另有内部锁文件 `.story-translations.lock`。
- 主剧情包文件（manifest、两个 release 目录、状态文件等）哈希前后完全一致；`story_export.py verify` 仍通过。

总览：

| 指标 | 数值 |
| --- | ---: |
| 任务 / 译文文件 | 5,215 / 5,215 |
| 含至少一行译文的任务 | 5,215 |
| 已发布 beat 总数 | 294,995 |
| 非空文本 beat（覆盖分母） | 287,342 |
| 写入译文的行数（`lines`，内容验证通过且至少一语去除空白后非空） | 287,288 |
| 其中双语行（`en`、`ja` 均非空） | 282,585 |
| 其中单语行（缺失语为空串 `""`） | 4,703（全部为仅 JA：`en=""`、`ja` 已验证；`en_only_lines=0`） |
| 双语行 / 非空文本 beat | 98.3445% |
| 全部写入行 / 非空文本 beat | 99.9812% |
| 全部写入行 / 全部 beat | 97.3874% |
| 两语均为空而未写入（`omitted_no_translation`） | 19（kind 3） |
| 空白译文归一为缺译的字段数（`blank_translation_fields`） | 73（kind 3 的 3 个 EN + kind 8 的 70 个 EN） |
| 内容验证通过 | 287,307（exact 235,245；markup_literal 30,802；markup_conditional 2,462；newline_fullwidth 18,133；newline_escaped 655；strip 10） |
| 内容无法验证而剔除（`unverified`） | 35（全部为 kind 1 待办，`markup_unverified`） |
| 零证据拒绝（`markup_no_evidence`） | 0（当前映射行无此情况；反例由单测覆盖） |

分 kind 统计：

| kind | beat | 空文本 | 写入 lines（双语 + 单语） | 两语皆空未写入 | 内容未验证未写入 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0 日志 | 23,466 | 0 | 23,466（23,464 + 2） | 0 | 0 |
| 1 待办 | 19,272 | 0 | 19,237（19,236 + 1） | 0 | 35 |
| 2 选项/问答 | 2,067 | 95 | 1,972（1,954 + 18） | 0 | 0 |
| 3 对白 | 207,688 | 0 | 207,669（203,108 + 4,561） | 19 | 0 |
| 4 过场标记 | 2,338 | 2,338 | 0 | 0 | 0 |
| 5 任务开始 | 5,215 | 1 | 5,214（5,214 + 0） | 0 | 0 |
| 6 任务结束 | 5,215 | 5,215 | 0 | 0 | 0 |
| 7 CG 标记 | 4 | 4 | 0 | 0 | 0 |
| 8 过场台词 | 29,730 | 0 | 29,730（29,609 + 121） | 0 | 0 |

差异与处理说明：

1. **单语保留（4,703 条）**：`en`/`ja` 仅一侧缺译时，保留已验证的另一语，缺失语写空串。当前全部为仅 JA（`en=""`），其中大量为上游 CSV 中未使用/删除标记、空白占位行的 JA 文本（如 quest `65572` beat `36`：`{"en":"","ja":"（★未使用／削除予定★）"}`）以及少量真正的 EN 缺译；未用中文或文本相似度补猜缺失语。
2. **空白译文计缺译（73 字段）**：73 个仅含空白字符（空格/换行/全角空格等）的 EN 字段被归一为缺译 `en=""`（kind 3 的 3 个 + kind 8 的 70 个），对应行转为仅 JA 单语；输出中不存在空白-only 的 `en`/`ja` 值（全量结构校验：空白字段 0、两语皆空 0）。
3. **条件标记校验（最终结果）**：kind 1 待办中有 13 条通过保留的可见条件分支内容证据验证（现为双语）；其余 **35 条**因可见证据与已发布文本不匹配（B04 60 字符截断/不同 SeString 渲染）而 `markup_unverified` 剔除并列入 `anomalies`（如 quest `69429`/`69430`/`69519` 的 `TODO_00` 等）。最终 `lines` = 双语 282,585 + 单语 4,703 = 287,288；`bilingual_lines` 中不含仅空白 EN 字段。
4. **两语皆空（19 条 kind 3）**：`en`/`ja` 在 CSV 中均为空串，内容验证通过但无译文可保留，记入 `omitted_no_translation=19`，不写入（不包含在 `lines` 中）。
5. **空文本/无文本 beat（共 7,653 条）**：kind 4/6/7 无文本（7,557 条）、kind 2 空文本 95 条、kind 5 `#70320` 空任务名 1 条；不产生译文行。
6. **标记保留**：`en`/`ja` 输出 CSV 原文（含 SeString 标记与换行；单语行缺失侧为空串）；`Quest.csv` 名称 5,214/5,215 三语非空（`#70320` 为空），CHS 名称与 `quest_full.name_chs` 一致。
7. **版本差异**：剧情客户端为 `2026.10.06.0000.0000`（≈7.57），多语言 CSV 为 `ffxiv-datamining-mixed` 7.58 快照；结构键关联仍全部成立，文本差异按上述规则校验/剔除。另注意上游有 4 个国服季节活动 sheet（`FesChn*`）在 CSV 中 EN/JA 为空，但它们不在当前 5,215 个已发布任务内。

#### 实际检索索引覆盖（282,560 条）

对当前实际检索索引 `/tmp/ffxiv-v2-index`（release 与主剧情包一致，`n_indexed = 282,560`）只读关联 `beats(qid, bi)` 与译文 `lines["<bi>"]`：

| 指标 | 数值 | 占索引比例 |
| --- | ---: | ---: |
| 索引 beat 总数 | 282,560 | 100% |
| 索引内存在译文行 | 282,507 | 99.9812% |
| 其中双语行 | 281,804 | 99.7324% |
| 其中单语行（全部仅 JA） | 703 | 0.2488% |
| 索引内缺译行 | 53 | 0.0188% |

- 索引内缺译 53 条 = 35 条未验证的 kind 1 待办 + 18 条两语皆空的 kind 3 对白（另一条两语皆空 kind 3 不在索引内）；索引内不存在 `en`/`ja` 两语皆空或仅空白的条目。
- 全量译文行 287,288 = 索引内 282,507 + 索引外 4,781；索引共排除 12,435 条 beat（索引元数据：`n_excluded_empty=7,655`、`n_placeholder_excluded=4,780`），其余 7,654 条排除 beat 无译文行（无文本/空文本/未验证等）。

验收：`Ran 13 tests ... OK`；真实构建返回 `ok=true`，目录锁文件存在且无 `.staging-*`/`.old-*` 残留，5,215 个输出文件均通过结构校验（字段、beat 下标、`en`/`ja` 为字符串且至少一语非空、无空白-only 值），主剧情包 `verify` 通过且 10,435 个文件哈希未变。

---

## 4. 测试与维护

```bash
python3 scripts/test_story_export.py
python3 scripts/test_story_translations.py
# 或
python3 -m unittest discover -s scripts -p 'test_story_*.py' -v
```

- `test_story_export.py`（22 项）：契约布局与全 kind 映射、精简 JSON、重复导入幂等、指纹确定性与敏感性、版本校验、回滚/保留、损坏目标拒绝、篡改检测、损坏当前发布修复、JS 注入与畸形 QRD 拒绝、索引/计数/重复 id/sheet/非法路径校验、CLI 端到端；并覆盖回滚→再导出→回滚正确到 V1、显式选择被越过的保留版本、`--to` 分支/前向项语义、flock 获取失败与释放失败不吞、状态写失败、manifest 写失败恢复状态（首次/再次导出与回滚）、补偿也失败后下次操作恢复、状态领先 manifest 时回滚恢复。
- `test_story_translations.py`（13 项）：覆盖 kind 0..8（含 choice last-wins、QIB 待办 last-wins、D/X/G 行、kind 8 过场窗口、Quest.csv 名称、空任务）、单语保留与双空省略、空白译文计缺译（含 Quest.csv 名称）、纯 `If`/`Switch`/`Highlight`/`Sheet` 反例（零证据拒绝、分支可见内容校验、未闭合标记 fail-closed）、内容不匹配剔除并报告 anomaly、目录锁获取失败不吞错、`os.replace` 注入失败恢复旧译文目录与重试、结构性错配失败且保留既有译文、`--out` 保护、默认输出到 `<story>/translations`、主包只读、重复构建原子替换、`pick_window`/标记验证辅助函数、CLI 参数与 JSON 摘要。

维护提示：

- 更新数据后按顺序执行：`story_export.py` 导出 → `story_export.py verify` → `story_translations.py` 构建译文（可显式传 `--reader-out` / `--mix`）→ `story_export.py verify` 复核主包。
- 主剧情包只读；不要手工改 `<release>/` 或 `<out>/<release>/` 内文件；修改上游后重新运行工具即可。
- 输出根目录的 `.story-export-*`、`.story-translations.lock`、`.staging-*`、`.old-*`、`.corrupt-*` 为内部文件，不由前端请求。
- 子路径部署（`import.meta.env.BASE_URL` 非 `/`）：保持导出目录为静态根的 `story/`，译文包置于其 `translations/` 下即可。
