# 搜索版本导入（`scripts/import_version.py`）

> 适用于搜索仓库 `2.0` 分支。目标：在不改动旧 `scripts/load.py`、不改动线上 API 的前提下，提供**可复现、默认只读、显式写入**的版本导入工具：固定导入 13 个文本目录，复用现有表结构与索引，支持离线预检、版本/CSV 校验、拒绝重复导入、并发保护、暂存表原子切换与失败恢复。

## 1. 范围与边界

- 新增文件：`scripts/import_version.py`、`scripts/test_import_version.py`、`docs/search-import.md`。
- **不改**：`scripts/load.py`、`scripts/config.txt`、`apis/*`、`frontend/*`。
- 不联网、不访问线上只读接口；**默认只做离线预检**，只有显式传入 `--execute --config <ini>` 才会连接 MySQL 写入。
- 配置必须显式传入。脚本**不会**读取仓库内的 `scripts/config.txt`、`apis/config.txt` 或任何默认/生产配置。
- 数据来源：`ffxiv-datamining-mixed` 的**某个语言解包根目录**（如 `.../ffxiv-datamining-mixed/chs`、`.../ja`、`.../en`），不是仓库根目录，也不是语言父目录。
- 不处理表结构升级；沿用旧 `load.py` 的表名、字段、主键与索引约定。

## 2. 数据与导入目录（固定 13 个）

只导入以下 13 个顶层目录下的 `*.csv`，顺序固定：

`content, custom, cut_scene, dungeon, guild_order, leve, opening, quest, raid, shop, system, transport, warp`

- `story/` 与根目录 CSV（如 `Quest.csv`）**不导入**（与现网库的只读探测结果一致）。
- 13 个目录必须全部存在；缺任意一个会在预检阶段直接失败，避免把仓库根/错误目录当成语言根目录。
- 仅扫描 `.csv`（区分大小写）；其他文件忽略。
- `path` 统一为**相对语言根目录的 POSIX 路径**，例如 `quest/014/BanAll010_01465.csv`；不含语言目录前缀（不含 `chs/`、`ja/`），不含 `\`，不以 `./` 开头。
- `path`、`name` 均校验不超过 255 字符（对应 `VARCHAR(255)`）。

### 2.1 CSV 约定（与旧 `load.py` 一致）

- UTF-8 编码，允许 BOM（按 `utf-8-sig` 读取）。
- 跳过前 3 行表头；不足 3 行报错。
- 数据行取 `row[0]=id`、`row[1]=name`、`row[2]=data`；多余列忽略。
- `id` 必须是 `0..2147483647` 的整数；非法直接报错（旧脚本是打印后跳过，新脚本严格失败，避免静默缺行）。
- `data` 为空字符串的行**跳过**（与旧脚本一致；只含空白的 `data` 视为非空）。
- 同一 CSV 内 `id` 重复直接报错（主键 `(id, path)` 会冲突；旧脚本 `INSERT IGNORE` 会静默丢行）。
- 空 `name` 允许（历史上存在 `name` 从空补值的行）；空行（`csv.reader` 返回 `[]`）忽略。
- 非法 UTF-8、列数不足 3 列、CSV 解析错误、单文件/单行信息均带 `路径:行号` 报错。

## 3. 版本号、表名与拒绝覆盖

- 语言：2–3 个小写字母（输入会去空白并转小写），如 `cn`、`en`、`jp`、`de`、`fr`、`kr`。
- 版本：**纯数字点分**，每段 1–3 位数字，如 `7.58`、`7.05`、`7.58.1`；拒绝 `7.58h`、`v7.58`、`7..58` 等。
- 表名：`{language}_{version.replace('.', '_')}`，如 `cn` + `7.58` → `cn_7_58`；`de` + `7.58.1` → `de_7_58_1`（≤64 字符）。
- `versions` 表：`(id INT AUTO_INCREMENT PK, language VARCHAR(255), version VARCHAR(255), run_date DATETIME)`；已存在则复用，不存在才创建。
- **拒绝覆盖**：执行时在锁内检查，若目标表已存在或 `versions` 已有 `(language, version)` 记录，立即失败，不写任何数据。
- **热修/修订**：必须使用新的纯数字版本号（如 `7.58.1`、`7.58.2`），不允许覆盖 `7.58`。上游 tag `v7.58h` 映射为 `7.58.1` 这类数字版本由发布流程自行决定。若确需替换同版本数据，请按 DBA 流程先清理旧表与 `versions` 行（见 §6），脚本不会自动覆盖。

## 4. 表结构与索引（与旧 `load.py` 最终形态一致）

最终表（如 `cn_7_58`）：

```sql
CREATE TABLE `cn_7_58` (
    id INT,
    name VARCHAR(255),
    data LONGTEXT,
    path VARCHAR(255),
    PRIMARY KEY (id, path),
    KEY idx_name (name),
    KEY idx_path (path)
);
-- 数据装载后追加：
ALTER TABLE `cn_7_58` ADD FULLTEXT(data) WITH PARSER ngram; -- cn/jp；其他语言为 ADD FULLTEXT(data)
ALTER TABLE `cn_7_58` ADD INDEX idx_crc ((CRC32(data)));
```

- 分词器与旧 `load.py` 相同：`cn`/`jp` 用 `WITH PARSER ngram`，其他语言用默认分词器。
- 行写入语义与旧脚本一致：`(id, name, data, path)`，空 `data` 跳过。
- 索引名与 API 依赖保持一致：FULLTEXT 索引名 `data`、`idx_name`、`idx_path`、`idx_crc`。
- 不修改 API 的 `_KNOWN_DATASETS` 缓存策略等；导入完成后请按 §7 刷新缓存。

## 5. 使用方式

### 5.1 离线预检（默认；不读配置、不连数据库、不写任何数据）

```bash
python3 scripts/import_version.py \
  --language cn \
  --version 7.58 \
  --dir ../ffxiv-datamining-mixed/chs
```

输出包括：目标语言/版本/表名、数据目录、13 目录清单、CSV 文件数、有效行数、空 `data` 跳过行数、每目录文件数与有效行数。预检成功末尾打印“预检通过（离线模式…）”。

### 5.2 显式执行（只有加了 `--execute` 才连接 MySQL）

1. 准备一份**仓库外**的数据库配置（INI，格式与旧脚本的 `[database]` 段兼容；示例值均为占位符，请勿提交真实凭据）：

```ini
[database]
host = 127.0.0.1
port = 33060
user = <your_user>
password = <your_password>
database = ffxiv
```

2. 预检通过后显式执行：

```bash
python3 scripts/import_version.py \
  --language cn --version 7.58 \
  --dir ../ffxiv-datamining-mixed/chs \
  --execute --config /path/to/search-db.ini
```

- `--execute` 时脚本会先做一次完整离线预检，再读取显式 `--config`；缺 `--config` 打印错误并以退出码 2 结束，**不会**回退到任何默认配置文件。
- 仅在 `--execute` 路径才导入 `pymysql`；离线预检不需要数据库驱动。请使用已安装 `pymysql` 的 Python 环境（如 `scripts/.venv` 或自行准备虚拟环境）。
- 执行输出“导入完成：表 …, versions 已登记…”即完成；请按 §7 处理缓存。

### 5.3 参数

| 参数 | 说明 |
|---|---|
| `--language` | 必填；2–3 个小写字母（输入自动去空白/转小写） |
| `--version` | 必填；纯数字点分版本；热修使用新的数字版本（如 `7.58.1`） |
| `--dir` / `--directory` | 必填；语言解包根目录（含 13 个目录） |
| `--execute` | 显式执行 MySQL 写入；缺省只做离线预检 |
| `--config` | 仅 `--execute` 使用；显式数据库 INI 路径 |
| `--batch-size` | 每批 `executemany` 行数，1–10000，默认 1000（与旧 `load.py` 相同） |
| `--lock-timeout` | `GET_LOCK` 等待秒数，0–600，默认 10 |

退出码：`0` 成功；`1` 预检失败或导入失败；`2` `--execute` 缺少 `--config`（或 argparse 参数错误）。

## 6. 执行流程、并发保护与失败恢复

### 6.1 执行流程（全程在命名锁内）

1. 离线预检（若失败，任何 DB 操作都不会发生）。
2. 连接 MySQL；`SELECT GET_LOCK('ffxiv_import:<table>', <lock-timeout>)`；获取失败则立即退出，不写任何数据（锁名超过 64 字符时用表名 SHA-1 截断）。
3. `CREATE TABLE IF NOT EXISTS versions (...)`（复用旧结构）。
4. 检查目标表不存在、`versions` 无 `(language, version)` 记录；任一存在即拒绝。
5. 创建暂存表 `{table}__stg_{随机8位hex}`，字段/主键/`idx_name`/`idx_path` 与最终表一致。
6. 重新扫描 CSV（防预检后数据变化），按批 `INSERT` 到暂存表并 `commit`；每批不带 `IGNORE`，任何写入错误都中止。
7. 校验：文件数/有效行数/空行数与预检一致；`SELECT COUNT(*) FROM 暂存表` 等于已写入行数；否则中止。
8. 在暂存表上创建 `FULLTEXT(data)`（cn/jp `WITH PARSER ngram`）与 `idx_crc ((CRC32(data)))`。
9. 锁内再次确认目标表与 `versions` 记录均不存在。
10. `RENAME TABLE 暂存表 TO {table}`（MySQL 原子 DDL）。
11. `INSERT INTO versions (language, version, run_date) VALUES (...)`；`rowcount` 必须为 1；`commit`。
12. `RELEASE_LOCK` 并关闭连接（所有失败路径的 `finally` 都会尝试释放锁/关闭连接）。

说明：

- 目标表只会在完整装载、索引创建和行数校验全部通过后才出现；`versions` 行只会在目标表已切换后才写入，**不会出现“版本已登记但表不存在/不完整”**。
- 锁按目标表隔离：同一 `(language, version)` 的并发导入只有一个能成功；不同版本/语言可并行（仍受 MySQL 资源限制，建议串行执行大版本导入）。

### 6.2 失败恢复表

| 失败阶段 | 数据库状态 | 自动处理 / 人工恢复 |
|---|---|---|
| 预检、配置读取、连接、`GET_LOCK` 失败 | 无任何写入 | 直接重试/修正输入；无需恢复 |
| 目标表或 `versions` 已存在 | 无任何写入 | 改用新的数字版本号（如 `7.58.1`）；或按 DBA 流程清理旧对象 |
| 建暂存表失败、写入失败、行数校验失败、建索引失败、`RENAME` 失败（切换前） | 目标表与 `versions` 未动；暂存表 `{table}__stg_*` | 脚本自动 `ROLLBACK` 并尝试 `DROP TABLE IF EXISTS 暂存表`；若连接已断导致清理失败，人工确认并删除：`SHOW TABLES LIKE 'cn_7_58__stg_%'; DROP TABLE IF EXISTS \`cn_7_58__stg_xxxx\`;` 然后重跑 |
| `RENAME` 成功、`versions` 插入失败（或插入后提交失败） | **目标表已存在且数据完整，但 `versions` 无该版本**（API 不会把它当可用版本） | 脚本错误信息会明确提示。二选一：① 核验后补登记：`SELECT COUNT(*) FROM \`cn_7_58\`;` 确认行数（应为预检有效行数）、确认索引存在，然后 `INSERT INTO versions (language, version, run_date) VALUES ('cn','7.58',NOW());`，再按 §7 刷新缓存；② 放弃本次：`DROP TABLE \`cn_7_58\`;`，确认 `versions` 无该行后重新预检/执行。**不要直接重复执行**（目标表已存在会被拒绝） |
| `versions` 已提交 | 导入成功 | 按 §7 刷新缓存并验证 |

补充：若执行中出现连接中断等导致“不确定 RENAME 是否已发生”的错误，请先只读检查：

```sql
SHOW TABLES LIKE 'cn_7_58%';
SELECT * FROM versions WHERE language = 'cn' AND version = '7.58';
```

- 只有 `cn_7_58__stg_*`：按“切换前失败”清理暂存表后重跑。
- 只有 `cn_7_58` 且 `versions` 无记录：按“RENAME 后注册失败”二选一恢复。
- `cn_7_58` 与 `versions` 都存在：已成功，无需重跑。

### 6.3 替换同版本（非常规）

脚本拒绝覆盖已有版本。确需重建同版本（例如发布前修正数据）时，由有权限者在确认没有并发导入后手工执行：

```sql
DELETE FROM versions WHERE language = 'cn' AND version = '7.58';
DROP TABLE `cn_7_58`;
```

然后重新运行 `--execute`。生产环境建议优先使用新数字版本号，保留旧版本以便回滚；不要保留指向不完整表的 `versions` 记录。

## 7. 导入后刷新与验证

1. **刷新缓存**：API 进程内缓存 `/versions`、`/languages`、`/versions/<lang>` 最长 3600s；`_KNOWN_DATASETS` 300s。导入完成后请重启 API worker（或等待过期）再验证。
2. SQL 核对（只读）：

```sql
SHOW CREATE TABLE `cn_7_58`;
SELECT COUNT(*) FROM `cn_7_58`;
SELECT * FROM versions WHERE language = 'cn' AND version = '7.58';
```

3. API 抽查（重启/缓存过期后）：`/data_by_path?path=quest/014/BanAll010_01465.csv&language=cn&version=7.58`、`/data_by_data?data=…&language=cn&version=7.58`。
4. 行数参考：预检输出的“有效数据行”应与 `SELECT COUNT(*)` 一致；空 `data` 行不会入库。

## 8. 本地真实数据验收（当前快照）

2026-12-20 对同级 `ffxiv-datamining-mixed/chs`（v7.58）离线预检结果：

- 13 目录，**6,713 个 CSV**，**375,813 条有效行**，空 `data` 跳过 **186,427** 行；0 个 CSV 错误、0 个重复 id。
- 各目录文件数 / 有效行数：

| 目录 | 文件数 | 有效行数 |
|---|---:|---:|
| content | 9 | 353 |
| custom | 991 | 30,592 |
| cut_scene | 98 | 26,890 |
| dungeon | 31 | 120 |
| guild_order | 2 | 38 |
| leve | 4 | 89 |
| opening | 3 | 39 |
| quest | 5,532 | 316,762 |
| raid | 12 | 391 |
| shop | 5 | 24 |
| system | 1 | 8 |
| transport | 9 | 252 |
| warp | 16 | 255 |
| **合计** | **6,713** | **375,813** |

> 这些数字是本地当前快照的实测值，`test_preflight_real_chs_v758` 会断言它们；上游 `ffxiv-datamining-mixed` 更新后需同步更新测试期望值。注意旧审计里的 6,621 文件/约 32 万行是只算 `quest+custom+cut_scene` 的 diff 口径；本工具按现网 13 目录口径导入。

## 9. 与旧 `scripts/load.py` 的对照

| 项 | 旧 `load.py`（保持不变） | 新 `import_version.py` |
|---|---|---|
| 交互 | 运行时 `input()` 交互 | 全部命令行参数，非交互 |
| 预检 | 无 | 默认离线预检；`--execute` 前也先预检 |
| 目录来源 | 读 DB 的 `folders` 表（仓库无 DDL） | 固定 13 目录常量；不依赖 `folders` 表 |
| 写入 | `INSERT IGNORE` 直接写正式表 | 先写暂存表，校验后 `RENAME`，最后登记 `versions` |
| 重复导入 | `INSERT IGNORE` 只补新行；`versions` 可能重复 | 锁内拒绝已有表/版本；要求新数字版本 |
| 失败安全 | 无事务/重试/清理；可能留下半成品表 | `ROLLBACK`+清理暂存表；`versions` 仅在完整后登记 |
| 并发 | 无锁 | `GET_LOCK`/`RELEASE_LOCK` 按目标表串行 |
| 配置 | 隐式读 `scripts/config.txt`（含生产配置） | 必须显式 `--config`；不读仓库内任何配置 |
| 路径 | `os.path.relpath`（Windows 可能为 `\`） | 统一 POSIX `/`，校验前缀与长度 |
| 错误处理 | 跳过非法 id/空行 | 非法 id、坏 CSV、重复 id 等直接报错并带文件名/行号 |
| 表结构/索引 | 原有 schema | 完全复用（字段/主键/索引名/ngram 规则一致） |

`scripts/load.py` 仍保留且未改动，可用于对照；2.0 的版本导入请使用本工具。

## 10. 测试

```bash
# 在搜索仓库根目录（FFXIV-Text-Search-Engine）执行
python3 scripts/test_import_version.py
# 或
python3 -m unittest discover -s scripts -p 'test_import_version.py' -v
```

- 测试全程离线：不联网、不连任何实际数据库；数据库路径全部用内存 Fake（可按阶段注入失败：写入第 N 批、建索引、`RENAME`、`versions` 插入、锁被占用、连接失败等）。
- 覆盖：语言/版本/表名校验；13 目录与路径；CSV 错误/重复/空行；预检不读配置/不连库；显式 `--config`；已有表/版本拒绝；并发锁；各阶段失败的清理/未注册表恢复；预检后数据变化；CLI 接线；真实数据预检（`../ffxiv-datamining-mixed/chs` 不存在时自动跳过）。
- 单测不读取 `scripts/config.txt` 或 `apis/config.txt`，测试内临时配置仅位于 `/tmp` 并自动清理。

## 11. 旧搜索接口（`apis/app.py`）实测边界与检索方式

> 实测范围（2026-12-26）：隔离 MySQL **8.4.13**（官方 `repo.mysql.com` APT 包，临时实例、回环随机端口、独立 datadir/配置，非现有/生产库）+ 用 `scripts/import_version.py` 导入 `ffxiv-datamining-mixed/{chs,en,ja}` 的 6 个真实样例 CSV（`quest/014/BanAll010_01465.csv`、`quest/000/ManFst000_00083.csv`、`cut_scene/022/VoiceMan_02200.csv`、`custom/000/CmnBhtEnterLv020St0003_00013.csv`、`dungeon/000/DungeonHalatali_00000.csv`、`content/DeepDungeon2Achievement.csv`；CN 474 / JP 433 / EN 432 行）。旧后端（gunicorn 1 worker × gthread 4）真实 HTTP 回归覆盖：版本/语言元信息、4 种搜索模式（相似自然语言、`include` 关键词包含、`exact` 短语精确、`strict_exact` 严格等值）三语、分页、上下文（`data_by_path` / `data_around_path_and_id` / `multi_language_data_by_path_and_id` / `multi_language_data_around_name`）、常见 400/404 错误映射；共 208 项检查全部通过，0 个 5xx/Traceback。以下数字为**样例实测口径**，不是全量生产库统计。

### 11.1 关键词长度下限：`data` 至少 2 个字符

- 旧后端入口护栏 `MIN_DATA_LEN = 2`（`apis/app.py:74,252`）在校验路由参数前直接短路：`data` 折叠后长度 < 2 时返回 **HTTP 200 空结果**（`{"data":[],...}`），路由内部 `include_*`/`exact_*` 的 `<2` 分支不会被执行。
- 样例实测：`include_multi_data_by_data?data=海&language=cn&version=7.58...` 返回 `200, total=0`；而同一 `cn_7_58` 中 `data LIKE '%海%'` 有 **28** 行。
- 因此旧接口搜索 **1 个汉字/1 个字符必须改用 2.0 的 `GET /api/story/search?q=...`**（独立 SQLite FTS5 索引，1 字符起有效）；旧接口请把 `data` 保持 ≥2 字符或改用 2.0 接口。

### 11.2 “短语精确”边界：MySQL ngram token 短语，不是任意标点子串

- `exact_multi_data_by_data` / `exact_multi_language_data_by_data` 对 `len(data)>=2` 使用 `MATCH(data) AGAINST('"<data>"' IN BOOLEAN MODE)`；MySQL ngram 分词会切分标点/换行，带标点或跨行的整句不会按任意子串命中。
- 样例实测（CN）：`data=母水晶的祝福` 命中 `quest/000/ManFst000_00083.csv` 的 id=48；但整句 `data=海德林，一颗充满活力的行星`（含中文逗号）返回 `total=0`，直连 SQL 同样为 0，而 `data LIKE '%海德林，一颗充满活力的行星%'` 为 1。EN `vibrant planet blessed`、JP `母なるクリスタルの加護` 等无标点子串正常命中。
- `strict_exact_data_by_data` / `strict_exact_multi_language_data_by_data` 是整段 `data` 完全等值（含标点、换行、`<...>` 标记），适合按完整原文行精确查找，不适用于只输入句子片段。
- 建议：用旧“短语精确”时输入**连续无标点子串**（不要带逗号/句号/换行）；要跨标点或整句匹配，请使用下方 `include` 模式或 2.0 `/api/story/search`。

### 11.3 按场景选择检索方式

| 目标 | 推荐接口 | 注意 |
|---|---|---|
| 1 字/1 字符、多标点、整句子串 | **2.0** `GET /api/story/search?q=...&speaker=...&chapter=...` | SQLite FTS5 子串折叠匹配；旧接口 `data<2` 字直接返回空 |
| 多个关键词/宽松包含 | `include_multi_data_by_data` / `include_multi_language_data_by_data` | 自然语言模式；`data` ≥2 字符；三语 `data` 数组按 `(path,id)` 对齐 |
| 连续无标点短语 | `exact_multi_data_by_data` / `exact_multi_language_data_by_data` | 查询无标点子串；避开逗号/换行；标点整句会 0 命中 |
| 整段原文精确命中 | `strict_exact_data_by_data` / `strict_exact_multi_language_data_by_data` | `data` 与库内整段完全相等（含换行/标记）；前者需同时传 `language/version` 与 `languages/versions` |
| 相关度/相似 | `data_by_data` / `multi_data_by_data` / `multi_language_data_by_data` | 自然语言相关度；短词可能因 ngram 命中多条（如 JP `ハイデリン` 也会命中含 `リン` 的行） |
| 按文件/上下文定位 | `data_by_path`、`data_around_path_and_id`、`multi_language_data_by_path_and_id`、`multi_language_data_around_name` | 见 11.4 |

### 11.4 上下文接口的 `near_range` 与顺序

- `data_around_path_and_id`：**未指定 `near_range`** 时沿用旧后端配置 `[api] near_range`；**显式 `near_range=0`** 只返回当前 `(path,id)` 这一行（旧实现把 0 当未指定回退配置，已修复并补单测 `test_data_around_path_and_id_zero_near_range_only_current`）；显式非零值按 `data_by_path` 返回结果中的当前行位置向前/后各取 N 行。
- `multi_language_data_around_name` 的 `near_range` 默认 **10**（不走 `[api] near_range` 配置），显式 0 时仅保留同 `id` 行；其 SQL 以 `path` 且 `id BETWEEN 当前id-N AND 当前id+N` 取邻域，与 `data_around_path_and_id` 的“结果位置 ±N”口径不同。
- `data_by_path` / `data_around_path_and_id` 查询未写 `ORDER BY`，当前 MySQL 返回顺序通常为索引/主键序（本次样例按 id 升序），跨库迁移或依赖邻居顺序前请复核；本样例以三语共有的 `quest/000/ManFst000_00083.csv` 等文件做多语言断言（`BanAll010_01465` 在 CN/EN/JA 行数分别为 53/11/11，属样例数据本身差异）。
