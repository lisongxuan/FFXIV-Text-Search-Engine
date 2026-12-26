# 任务前置数据包说明（可选静态包）

`scripts/story_prerequisites.py` 从上游 `quest/prereq.json` 与已发布剧情目录生成
可选静态任务前置包，供“查看已完成进度/批量标记”等功能按任务 ID 给出保守的必经前置
建议。不修改剧情包、正文或 beat 下标；不联网。

## 1. 静态包契约

### 1.1 路径与精确 schema

部署到剧情静态包：

```text
${import.meta.env.BASE_URL}story/prerequisites/<release>.json
```

文件必须且只能包含 `release` 与 `quests`：

```json
{
  "release": "2026-10-06-0000-0000-e110787316f16da030b7",
  "quests": {
    "65637": {"all": [], "any": [], "unknown": false},
    "65638": {"all": [65637], "any": [], "unknown": false},
    "65564": {"all": [], "any": [65621, 65659, 65660], "unknown": false},
    "66216": {"all": [66047], "any": [], "unknown": true},
    "67001": {"all": [], "any": [], "unknown": true}
  }
}
```

- `release`：当前故事包 `manifest.release`；与剧情/译文/选项包同一 release。
- `quests`：完整包包含当前目录**全部任务**（当前 5,215 个），键为规范十进制任务 ID；
  不输出目录外任务；无 `version`、`source` 等额外字段。
- 每个任务值必须且只能含 `all`、`any`、`unknown`：
  - `all: number[]`：**AND 全部必经**前置任务 ID；
  - `any: number[]`：**OR 任选其一**前置任务 ID；
  - `all` 与 `any` **互斥，最多一项非空**（不会同时非空；单元素 OR 仍放 `any`）；
  - 数组元素为当前 release 目录内正整数任务 ID，**升序去重**；
  - `unknown: boolean`：该任务自身前置含未知/非完整语义，消费端遇到应停止展开，
    **不得把未完整列表当作完整前置**。
- 没有前置且无未知语义的任务输出 `{"all":[],"any":[],"unknown":false}`；
  完整包不会缺条目（小型切片夹具除外，见 §2.2）。

### 1.2 生成口径（从 `prereq.json` 到 all/any/unknown）

上游原始字段：`prev`（`PreviousQuest[0..3]`）、`join`（`PreviousQuestJoin`）、
`lock`（`QuestLock[0..1]`）、`lockJoin`；`join=1` 为 AND，`join=2` 为 OR。

| 原始情况 | 输出 |
| --- | --- |
| 无源条目 / 无 `prev` 且无 `lock` | `all:[], any:[], unknown:false` |
| `prev` 非空、`join=1`、无未知且无 `lock` | `all=sorted(合法 prev ID)`，`any:[]`，`unknown:false` |
| `prev` 非空、`join=2`、无未知且无 `lock` | `any=sorted(合法 prev ID)`，`all:[]`，`unknown:false` |
| `prev` 含非当前目录 ID（含 `1..7/255` 等非任务值） | 仅保留合法 ID 到对应 `all`/`any`，**`unknown:true`** |
| `lock` 非空（含 `prev` 或仅 `lock`） | 保留合法 `prev` 到对应 `all`/`any`，**`unknown:true`**（`lock` 互斥/不明语义不在合同内；lock-only 则两数组为空） |
| `prev` 非空但 `join` 非 1/2、`prev`/`lock` 结构非法、条目非对象等 | 不猜语义：`unknown:true`，不可靠的列表置空 |
| 非 `lock` 字段非法（`lockJoin` 非 2 等） | 保守 `unknown:true`（含合法部分仍保留） |

说明：

- **未知前置**：`prev` 目标不在当前目录即 `unknown:true`；真实数据中 164 个（如
  `68779` 的 `255`、`66557` 的 `66552`）。
- **`lock` 语义**：真实 `lock` 表现为互斥/替身分支（如 GC 三选一、`67001/67002/67003`
  和 `65781/66211`），但合同不表达互斥关系且本地无正式语义定义，因此**凡 `lock`
  非空均标 `unknown:true`**（59 个：30 个有 `prev`、29 个仅 `lock`）。
- **无环**：真实目录内前置图 0 环；包不额外为环标 unknown，消费端仍需做环保护。
- **同名分支**：指 OR 分支中**不同 qid 但显示名相同**的任务（例如 `65564` 的
  `any=[65621,65659,65660]` 三个都是“冒险者入门”；`65998` 的 `any=[65644,65645]`
  也是同名；另有 `65781/66211` 等替身版本）。这不是选项/回答别名；消费端必须按 ID
  处理，不能按名字合并或推断分支。
- `unknown:true` 时，`all`/`any` 可能仍包含已确认的合法目录 ID（真实 194 个）；
  消费端必须整体停止/不使用该部分列表；`unknown_empty`（29 个仅 `lock`）两数组为空。

### 1.3 消费建议（只给保守必经建议）

- `all`：该任务全部前置的闭包都必经；`any`：对每个分支分别求闭包，再取交集
  （只保留所有分支都必经的节点；交集为空则不展开），不得按排序或名字猜分支。
- 遇 `unknown:true`、非法结构、缺条目（切片夹具）、环或异常即停止展开并标注，
  **不得把未知/隐藏前置当作已完成，也不得自动勾选**；实际勾选由用户显式确认。
- 仅按 quest ID 查询，不按任务名；同一批标记/撤销/预览仍受现有完成范围隔离约束，
  限制模式下只展示已完成任务，不能借前置建议暴露未完成任务的名称/正文/统计。

## 2. CLI（导出 / 只读校验）

### 2.1 导出

```bash
python3 scripts/story_prerequisites.py \
  --story /tmp/ffxiv-v2-story \
  --out /tmp/ffxiv-v2-prerequisites \
  --reader-out ../ffxiv-story-reader/atlas/out
```

- `--story`：已发布剧情包（默认 `/tmp/ffxiv-v2-story`），读取 `manifest.json` 与
  `<release>/catalog.json`；校验 manifest schema/release/version、目录章节/任务结构与唯一 ID。
- `--out`：前置包根目录（默认 `<story>/prerequisites`）；输出 `<out>/<release>.json`。
  不能指向 story 根、`<story>/<release>`（或其子目录）、`<story>/translations`、
  `<story>/choices`（或其子目录），防止覆盖主包或其它叠加包；默认 `<story>/prerequisites` 允许。
- `--reader-out`：上游 `ffxiv-story-reader/atlas/out`（默认仓库同级路径），读取
  `quest/prereq.json`；缺少/根不是对象/非法 JSON 直接失败。
- 输出确定性：单文件紧凑 UTF-8 + 换行；qid 键按数值升序、`all`/`any` 按数值升序去重；
  相同输入字节稳定。写入使用输出目录锁 `.story-prerequisites.lock` + 同目录临时文件
  fsync + `os.replace` 原子替换；失败保留旧文件并清理临时文件。
- 成功时 stdout 输出 JSON 摘要，含：`ok`、`action="prerequisites"`、`story`、`release`、
  `version`、`source`、`out`、`file`、`digest`、`bytes`、`quests`（条目数）、
  `catalog_quests`、`counts`（`all/any/none/unknown`）、`unknown`、
  `unknown_with_known`、`unknown_empty`、`unknown_reasons`、`anomalies`（最多 30 条样例）。
  `digest = sha256("ffxiv-story-prerequisites-v1\n" + 文件字节)`，与发布编排共用。
- 失败：stderr 中文错误、退出码 1。

### 2.2 只读校验

```bash
python3 scripts/story_prerequisites.py verify \
  --story /tmp/ffxiv-v2-story \
  --prerequisites /tmp/ffxiv-v2-prerequisites
# 小型切片夹具（缺条目）需显式允许：
python3 scripts/story_prerequisites.py verify \
  --story /tmp/ffxiv-v2-story \
  --prerequisites /tmp/ffxiv-v2-prerequisites-small --allow-subset
```

- 默认要求 `<prerequisites>/<release>.json` 存在、严格 JSON（拒绝重复键/NaN）、
  顶层与 entry 字段精确、`release` 与 manifest 一致、**全部目录任务都有条目**、
  任务键/数组 ID 均为当前目录合法正整数、数组升序去重、`all`/`any` 互斥；
  不修改任何文件。
- `--allow-subset` 仅用于小型切片夹具（允许目录任务缺条目），正式发布/校验不使用。
- 摘要：`ok`、`action="verify-prerequisites"`、`story`、`release`、`prerequisites`、
  `file`、`digest`、`bytes`、`quests`（条目数）、`catalog_quests`、`subset`、
  `counts`、`unknown`、`unknown_with_known`、`unknown_empty`；失败 stderr + 退出 1。

## 3. 真实数据结果（release `2026-10-06-0000-0000-e110787316f16da030b7`）

真实源 `ffxiv-story-reader/atlas/out/quest/prereq.json` 与 5,215 个目录任务生成：

| 指标 | 数值 |
| --- | ---: |
| 目录任务 / 前置包条目 | 5,215 / 5,215 |
| known AND（`all` 非空、unknown=false） | 4,046（长度 1: 3,571；2: 397；3: 78） |
| known OR（`any` 非空、unknown=false） | 93（长度 1: 3；2: 41；3: 49） |
| 无前置（两空、unknown=false） | 853 |
| `unknown=true` | 223 |
| 其中含已确认部分（`unknown_with_known`） | 194 |
| 其中两数组为空（`unknown_empty`，仅 lock） | 29 |
| 未知原因 | `invalid_prev` 164、`lock` 59（无 `unsupported_join`/结构异常） |
| 文件字节 / 摘要 | 255,265 / `e929ecd035332812cbc0eb6944f7924ef65c66e98eb2d8e7f9222e5ebdca02c8` |

样例（均可在真实包中查找）：

- `65637`：`all:[], any:[], unknown:false`（无源条目）
- `65638`：`all:[65637]`；`65640`：`all:[65638]`；`65646`：`all:[65640]`（连续链）
- `65635`：`all:[65633,65634]`；`65571`：`all:[65559,65583]`；`66083`：`all:[66051,66059,66063]`
- `65564`：`any:[65621,65659,65660]`（三个同名“冒险者入门”）；`66049`：`any:[66219,66220,66221]`；
  `67004`：`any:[67001,67002,67003]`；`65998`：`any:[65644,65645]`
- `68779`：`all:[68837], unknown:true`（invalid 255）；`66557`：`any:[67089], unknown:true`（invalid 66552）
- `66216`：`all:[66047], unknown:true`（lock）；`67001`：`all:[], any:[], unknown:true`（lock-only）

真实独立发布根实测（全新干净根，先构建 base，再构建三包版本）：

- base：`2026-10-06-0000-0000-e110787316f16da030b7`
- current（译文 7.58 + 选项 + 前置）：`2026-10-06-0000-0000-e110787316f16da030b7--tr-7.58-936bf65a--ch-b9174587--pr-e929ecd0`
- previous：base；`verify`（current）与 `verify --build <base>` 均 `ok=true`、`views_ok=true`；
  `/story/prerequisites/<release>.json`、`/story/translations/`、`/story/choices/` 同时可读；
  base 版本 `prerequisites.enabled=false` 兼容。

## 4. 接入 `story_release.py`（可选 `--with-prerequisites`）

```bash
# 仅剧情前置 / 与译文+选项组合
apis/.venv/bin/python scripts/story_release.py build \
  --root "$ROOT" --version <来源版本> --with-prerequisites
apis/.venv/bin/python scripts/story_release.py build \
  --root "$ROOT" --version <来源版本> \
  --with-translations --translations-version 7.58 --with-choices --with-prerequisites
```

- 新增可选开关 `--with-prerequisites`，可单独或与 `--with-translations`/`--with-choices`
  组合；`--reader-out` 透传给 `story_translations.py` / `story_choices.py` /
  `story_prerequisites.py`（仅前置包时也允许）；`--mix` 仅对带译文/选项包时有效。
- staging 中调用 `story_prerequisites.py --story <staging>/story
  --out <staging>/story/prerequisites`，再用只读 `verify` 校验（缺条目/非法结构/摘要不一致
  均失败，且不改 current/previous/versions/staging 清理）；生成文件位于
  `versions/<build>/story/prerequisites/<release>.json`。
- build 名后缀（旧的无后缀/仅译文名不变）：
  - 仅前置：`<release>--pr-<digest前8位>`
  - 译文+前置：`<release>--tr-<safe tv>-<tr8>--pr-<pr8>`
  - 选项+前置：`<release>--ch-<ch8>--pr-<pr8>`
  - 三者：`<release>--tr-<safe tv>-<tr8>--ch-<ch8>--pr-<pr8>`
- `release.json` 新增 `prerequisites`：
  `{"enabled":true,"digest":"<64hex>","quests":5215,"unknown":223,"bytes":255265}`；
  无前置包的版本写 `{"enabled":false,"digest":null,"quests":null,"unknown":null,"bytes":null}`；
  **旧版本 `release.json` 无 `prerequisites` 字段、无 `story/prerequisites` 目录时按 disabled
  兼容**（若 disabled 却存在目录/统计字段则拒绝）。
- 稳定视图：`view/prerequisites/<release>.json`（符号链接到对应 build 的
  `story/prerequisites/<release>.json`）。暴露策略与译文/选项一致：
  - 当前 release：仅当前 build 有前置包时暴露；当前 build 无前置包则 404（即使同 release
    其它保留 build 有）；
  - 非当前 release：选最近一次带前置包的保留 build；无则 404；
  - 旧视图没有 `prerequisites` 目录且各 build 都无前置包时仍兼容；出现任何带前置包的
    build 后 `repair`/激活/构建会补齐视图目录与链接；`verify`/`status`/`repair`/
    `activate`/`rollback` 均纳入前置链接检查与修复。
- `verify`（默认 current build）与 `verify --build <历史build>` 都会复用
  `story_prerequisites.py verify` 校验该 build 的前置包；默认只完整校验当前 build，
  历史保留 build 仍需逐个 `--build`。
- 真实独立发布根可用一个全新目录构建（示例）：
  ```bash
  apis/.venv/bin/python scripts/story_release.py build --root <新的独立根> \
    --version 2026.10.06.0000.0000
  apis/.venv/bin/python scripts/story_release.py build --root <新的独立根> \
    --version 2026.10.06.0000.0000 \
    --with-translations --translations-version 7.58 --with-choices --with-prerequisites
  ```
  完成后 `story/prerequisites/<release>.json` 与 `story/translations/`、
  `story/choices/` 同时可读；真实构建结果以 `story_release.py status/verify` 输出为准。

## 5. 测试与维护

```bash
cd FFXIV-Text-Search-Engine
PYTHONPATH=scripts apis/.venv/bin/python -m unittest scripts/test_story_prerequisites.py -v
PYTHONPATH=scripts apis/.venv/bin/python -m unittest scripts/test_story_release.py -v
```

- `test_story_prerequisites.py`（5 项）：契约/`all`/`any`/unknown 语义与真实源映射、
  digest/bytes、只读 verify、篡改拒绝（release/缺任务/额外字段/重复或未排序/目录外 ID/
  双非空/非法 JSON/重复键）、`--allow-subset`、malformed/lock/join 边界、out 保护、
  原子写/重复导出/锁失败、CLI 成功与失败。
- `test_story_release.py`（22 项，含 3 项前置集成）：`--with-prerequisites` 命名与元数据、
  旧版本/旧视图兼容、同 release 多 build 切换/历史 release 视图策略、三包组合、
  重复构建复用、源缺失/前置包损坏/元数据不一致/视图链接损坏的失败隔离与 `repair`。
- 维护：上游 `prereq.json`/目录变化后重新运行（或重新 `story_release.py build`）；
  不要手工修改 `versions/<build>/story/prerequisites/<release>.json` 或视图链接；
  旧版本无前置元数据时按 disabled 保留兼容；新增未知前置/锁定时会保守增大 `unknown`，
  消费端必须继续 fail-closed。

## 6. 限制

- 只表达任务前置关系，不含解锁等级/声望/时间/职业等其它门槛；无前置记录不等于“无其它
  解锁条件”，但它只作为**前置建议**数据使用，不应被当作完整解锁判定。
- `lock` 不进入 `all`/`any`（合同无字段），统一以 `unknown:true` 保守处理；消费端不能
  从本包推断“未选择的替身分支”或完成状态。
- 数组只含任务 ID，不含名称/章节；同名分支必须按 ID 区分；不按目录顺序/排序推断进度。
- 真实目录内图无环；包不存储环标记，消费端必须自行做环/深度保护。
- 仅输出当前 release 的静态文件；切版本/回滚后按新 release 重新加载，旧 release 文件
  保留在各版本目录与历史视图中。
