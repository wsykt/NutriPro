# 语料 locator 回填后：重锁、评测与 strict 分口径（2026-11-14）

> **更正说明（2026-11-15）**：本文 §7 原先把 1539 张食物卡声明为
> `provenance_type=official_primary` + `public_citation_eligible=true`，依据是
> “来源是官方食物成分表、政策原本判 A 级”。**这个论证不成立**：既有分级与
> 既有用途配置不是原件证据，等同于用“内容权威”代替“原件在手”。
> 经核查本地**没有**《中国食物成分表（第6版）》原件（证据见 §10），该声明已
> 改为 `secondary_transcription` + `public_citation_eligible=false` +
> `verification_status=unverifiable`，1539 条由 `A_official` 降为
> `C_secondary`，并失去 `public_citation` / `numeric_basis` /
> `individual_advice` 三项用途。§7 原文保留，相关处已标注更正；完整核查与
> 影响面见 §10。

## 0. 结论先行

- **84.6% 的 locator 覆盖没有变成 strict 提升。** `strict_all_locator` 与
  `strict_external_locator` 都是 **1/30**，与 v3 旧快照基线的 1/30 完全一致；
  没有实质提升，不拿另一个口径的好看数字替代。
- 唯一通过 strict 的题是 `ho_water_adult_male`，靠的是**回填前就存在**的
  local-pdf 锚点（`#page=19&chars=288-338&sha256=d2caeaad…`），不是本轮新增的
  PMID/DOI/模板/食物表行 locator。
- 两个 strict 口径的差额为 **0**：合成模板与食物表行既没有进入任何题目的 top1，
  也没有进入 top5；因此本轮不存在“用模板/食物表行抬高 strict”的情况。
- `public` 口径仍为 **0/30**，`source_approved=0/4707`，没有误放行。
- 写入路径已补“缺字段不得写入”的守卫，新增 6 个测试；全量单测 **3299 passed**。
- **（2026-11-15 追加）** 无原件语料共 1590 条已统一降级（1539 食物卡 + 22 种子卡 + 29 文献卡）；一餐/每日合计走 MySQL `food` 表实算，**主流程不受影响**（见 §10.4）。
- **（2026-11-15 追加）** 已按批准执行 v5 重锁，`strict_all`/`strict_external`/`public` 与重锁前逐位一致（1/30、1/30、0/30），`metrics_sha256` 相同（见 §10.6）。

## 1. 关于 `strict_external_locator` 口径的说明（按要求先说）

这个口径**可以用，但不能单独当作“引用可回溯到原始来源”的证据**，原因有二：

1. **外部 locator 内部强度不同。** `local-pdf:` 带文档路径、页码、字符区间和文件
   SHA-256，能定位到片段；`pmid:`/`doi:` 只是文章级书目标识，能说明“这条知识
   来自这篇文章”，不能说明“这段文字来自文章的哪个段落”。两者混在一个
   `strict_external` 里，会把文章级标识说成片段级回溯。
2. **strict 的其余四项不校验来源内容。** `span_verifiable` 只保证文字能在冻结
   chunk 内切出且 hash 一致；`numeric_consistent` 只保证数字在片段里出现。
   它们都不回答“来源是否真的支持这句话”。

因此本报告把 `local-pdf`、`PMID`、`DOI` **分开计数**，并把
`strict_external_locator` 明确定义为“外部来源标识存在”的上界口径，而不是
“可回溯到一手原件”的完成度。

## 2. 重锁产物

| 项目 | 路径 / 值 |
|---|---|
| 新冻结文件 | `ai_service/knowledge/eval/rag-trust-freeze-holdout-v4.json` |
| 变更范围产物 | `ai_service/test_results/kb_locator_backfill_20261114/relock_change_summary.json` |
| 新快照注册表 | `ai_service/test_results/kb_locator_backfill_20261114/registry.sqlite3` |
| 重锁原因 | locator 批量回填：PMID/DOI 书目标识、`template:<card_id>@<version>`、食物成分表行 |

SHA 变化：

| 字段 | v3（旧） | v4（新） | 是否允许变化 |
|---|---|---|---|
| `dataset_sha256` | `093276b3…1b3f` | `093276b3…1b3f` | 未变 |
| `case_sha256` | 30 条 | 30 条逐条相同 | 未变 |
| `thresholds_sha256` | `d38bde03…2ca4` | `d38bde03…2ca4` | 未变 |
| `registry_sha256` | `e2231a42…d9d2` | `419787ab…511d` | 允许 |
| `corpus_sha256` | `98bdac58…380a` | `79094d88…e5cca` | 允许 |

变更条数（写进 `relock.change_scope`，不是只写一句“回填过”）：

| 项目 | 数量 |
|---|---:|
| 实际变更记录 | 3976 |
| ├ PMID/DOI | 1044 |
| ├ 合成模板 | 1444 |
| └ 食物表行 | 1488 |
| 变更字段 | `alias.metadata_json`、`source.locator` |
| 解析不出、未写入 | 76 |
| 未变化记录 | 731 |
| 正文 / `source_tier` / `provenance_type` / 审核状态 / `source_id` 列改动 | 0 / 0 / 0 / 0 / 0 |
| 受保护字段摘要前/后 | `f308b3b3…c486a` / 同值，未变 |

重锁脚本的硬约束保持生效：dataset、任一 case、thresholds 任一 SHA 变化即
`EVALUATION_BLOCKED`；本轮 `changed_entries=[]`，guards 全为 true。

## 3. 评测结果（v3 用例集 30 题 + v4 冻结 + 新快照）

### 3.1 两个 strict 口径并列

| 口径 | 结果 | 说明 |
|---|---:|---|
| `strict_all_locator` | **1/30（0.0333）** | 只要 top1 有 locator 即可 |
| `strict_external_locator` | **1/30（0.0333）** | 仅 PMID/DOI/local-pdf 计入，模板与食物表行不算 |
| 差额 `all - external` | **0** | 差额全部来自模板/食物表行；本轮这两类命中为 0 |
| v3 旧快照基线 | 1/30 与 1/30（`source_locator_present=4`） | 与 v4 相同，**无提升** |

这 1 题通过的检查项：`item_id`、`span_verifiable`、`source_locator`、
`source_locator_external`、`population_qualifier`、`numeric_consistent` 全过；
仍卡在 `source_approved=false`（strict 口径本身不含批准状态，public 口径才含）。

### 3.2 按证据类别拆开（题数）

| locator 类别 | top1 命中题 | 金标文档进 top5 时命中题 | top5 内出现过该类别的题 |
|---|---:|---:|---:|
| 真实文献 PMID | 0 | 0 | 7 |
| 真实文献 DOI | 0 | 0 | 0 |
| 一手 local-pdf | 2 | 4 | 4 |
| 合成模板 `template:` | 0 | 0 | 0 |
| 食物表行 `food-table:` | 0 | 0 | 0 |
| 无 locator（`none`） | 28 | 23 | 30 |

读法：`top5_case_counts` 一题可同时出现多类，所以各类相加不等于 30；
`none=30` 表示每题 top5 里都至少有一条无 locator 的命中。
PMID 的 7 题只是**检索结果里出现过**带 PMID 的非金标条目，金标文档本身没有
外部 locator，故没有转化为 strict。

### 3.3 `public` 口径（误放行检查）

| 指标 | 结果 |
|---|---:|
| `source_approved` | 0 / 4707 |
| public 路径有任一命中 | 0 / 30 |
| public 路径有 locator 命中 | 0 / 30 |
| public 路径有外部 locator 命中 | 0 / 30 |
| public 路径总命中数 | 0 |

结果仍为 0/30，没有出现“重跑后非 0”的误放行信号。

### 3.4 阈值（未改动）

通过 2 项：`retrieval_hit_at_5=0.9000`（≥0.85）、`leakage_violations=0`。
未通过 7 项，其中与本次直接相关的是：

- `strict_evidence_completeness_rate=0.0333`（<0.90）；
- `source_locator_coverage_live=0.8455`（<0.95）——这就是 84.6%，只代表
  “有可解析 locator”，不代表 strict；
- `public_path_citation_coverage=0.0000`（<0.90）。

`partial_span_completeness_rate=0.5667`（17/30），与上一轮一致。

## 4. 确定性

同一快照 + 同一用例集 + 同一阈值连续跑两次：

| 项目 | run1 | run2 |
|---|---|---|
| `run_id` | `9caea24929f46f48` | `9caea24929f46f48` |
| `metrics_sha256` | `9f1614307bef7fbc5cdc994e80efba62e4bb0c0c9a7d60efe7c35760f72fb8a1` | 同值 |

产物：`test_results/rag_eval_locator_backfill_run1/`、
`test_results/rag_eval_locator_backfill_run2/`（各含 `rag_trust_eval.json` 与
`rag_trust_report.md`）。

说明：本轮在 `holdout.locator_class_hits` 中新增了 `top5_case_counts` /
`gold_in_top5_case_counts` 诊断字段，而 metrics_view 包含 `holdout`，所以
`metrics_sha256` 与上一版（`c2683a5b…`）不可直接比较；**同一版本内两次运行
完全一致**，`run_id` 只由 dataset/corpus/thresholds 决定，保持
`9caea24929f46f48` 不变。

## 5. 写入路径补“缺字段默认放行”守卫

### 5.1 改动

- `ai_service/kb_forge/ingest.py`
  - 新增 `POLICY_FIELDS` 与 `missing_policy_fields()`；
  - `_meta()` 遇到缺字段直接 `ValueError`（防御性兜底）；
  - `ingest()` 在写入前（含 `dry_run`）拒绝缺字段条目，原因写作
    `missing_policy_fields:<字段名>`；
  - `promote()` 把缺字段的暂存条目放进 `blocked`，即使 `reviewed=True`
    也不放行——提升同样是一次写入。
- `ai_service/kb_forge/migrate.py`
  - `read_legacy()` 只透传旧库中**已经显式存在**的
    `public_citation_eligible` / `provenance_type`；缺失时不造默认值，交给守卫拒绝。

存量**读取**不受影响：`services/knowledge_policy.py` 对缺字段仍按历史行为处理
（已有测试 `test_absent_field_keeps_historical_behaviour` 保持通过）。

### 5.2 测试

新增 6 个测试：

- `test_kb_forge.py::TestPolicyFieldGuard`（5 个）：字段缺失逐项报告、`_meta`
  写入两字段、`_meta` 缺字段报错、`ingest` 拒绝缺字段、`ingest` 接受已声明条目；
- `test_kb_promote_gate.py::test_missing_policy_fields_blocked_even_if_reviewed`
  （1 个）：存量暂存条目缺字段时，即使 `reviewed=True` 也拒绝提升。

结果：

- 相关三个测试文件：**48 passed**；
- 全量 `tests/unit`：**3299 passed**（17 warnings，359–419 秒）。

这两个生成器原先没有声明字段，会在下一次写入时被守卫整批拒绝；该自伤已在
第 7 节修复。

## 7. 生成器写入声明修复（消除守卫自伤）

### 7.1 改了什么

- `scripts/build_food_cards.py`：1539 张食物卡统一声明
  `provenance_type="official_primary"`、`public_citation_eligible=true`。
  依据：来源就是 `《中国食物成分表标准版（第6版）》`，政策本来就把含
  “中国食物成分表”的来源判为 `A_official`，且 `public_citation` 已在 A 级
  允许用途内，显式 true 不扩大任何用途。
  **⚠️ 该声明已被推翻（2026-11-15）**：理由是循环论证，且本地无原件；
  现行声明为 `secondary_transcription` + `public_citation_eligible=false`，
  详见 §10。下面 7.2 / 7.4 中食物卡的“0 变化”结论仅描述当时那次改动，
  **不再代表当前状态**。
- `scripts/build_literature_cards.py`：29 张循证卡按**现有政策解析结果**逐卡
  声明，而不是统一填值：
  - 12 张现有解析为 `A_official` → `official_primary`；
  - 17 张现有解析为 `B_peer_reviewed` → `peer_reviewed`；
  - 两类的 `public_citation_eligible=true`，因为原本就允许 public_citation。
  映射表还覆盖 C/D/U（`secondary_transcription` / `internal_draft` /
  `unknown`），本轮无这类卡片。
- 两个脚本都新增 `--dry-run`：只跑 `ingest(..., dry_run=True)` 的写入前校验，
  不落库，也不改变原 `--report` / `--write` 行为。

### 7.2 逐条守恒校验

对生成器产出的每一条卡片，用同一份 `resolve_record` 比较“声明前 / 声明后”：

| 生成器 | 条数 | `source_tier` 变化 | `allowed_usages` 变化 | 声明分布 |
|---|---:|---:|---:|---|
| `build_food_cards.py` | 1539 | **0**（当时） | **0**（当时） | `official_primary` 1539 → **已更正为 `secondary_transcription`** |
| `build_literature_cards.py` | 29 | **0** | **0** | `official_primary` 12 / `peer_reviewed` 17 |

> 食物卡这一行是**当时**的守恒记录，已作废：2026-11-15 按证据把 1539 条
> 从 `A_official` 降到 `C_secondary`（见 §10）。文献卡 29 条的守恒仍成立。

说明：存量语料里这 1539 / 29 条原本**没有** `provenance_type` 字段（全库 4707
条里只有 1 条 `kb_guide` 记录有），所以“改前 provenance”是缺失，不能假装逐条
相同。真正可比且
必须守恒的是解析后的 `source_tier` 与 `allowed_usages`，两者差异均为 0；
存量注册表本轮没有任何写入，字节级未变。

### 7.3 关于 1444 条模板卡

这 1444 条 `kb_templates` **不是** `build_literature_cards.py` 产出的，也不经过
`kb_forge.ingest` 的写入守卫：它们由 `scripts/fill_hypertension_templates.py`
（以及归档的模板生成器）直接 upsert 到 Chroma。实测其现有分级为
`D_internal` 1444/1444，没有变化。

另外，政策配置里没有 `synthetic_template` 这个 provenance 键，写它等于不声明
等级；若强行套用再配 `unknown` 会把模板卡降到 `U_unclassified`，改变现有
用途。因此本轮没有为模板另造声明，模板路径也不存在被守卫整批拒绝的问题。

### 7.4 验收

| 命令 | validated | rejected | written |
|---|---:|---:|---:|
| `build_food_cards.py --dry-run` | 1539 | **0** | 0 |
| `build_food_cards.py --write` | 1539 | **0** | 0（id 已存在，全部幂等跳过） |
| `build_literature_cards.py --dry-run` | 29 | **0** | 0 |
| `build_literature_cards.py --write` | 29 | **0** | 0（id 已存在，全部幂等跳过） |

`--write` 目标是 `kb_staging`，没有改正式集合；`written=0` 是因为这些 id 已经
在库中，守卫在幂等检查之前执行，`rejected=0` 即证明不再被整批拒绝。

差异统计（逐条比较，非抽样）：

| 维度 | 食物卡 1539 | 文献卡 29 |
|---|---:|---:|
| `source_tier` 变化 | 0（当时）；**2026-11-15 起 A→C ×1539** | 0 |
| `allowed_usages`（可用用途）变化 | 0（当时）；**2026-11-15 起各减 3 项 ×1539** | 0 |
| `public_citation_eligible` 变化 | 缺失 → true ×1539（**已更正为 false**） | 缺失 → true ×29 |
| `provenance_type` 变化 | 缺失 → `official_primary` ×1539（**已更正为 `secondary_transcription`**） | 缺失 → `official_primary` ×12、`peer_reviewed` ×17 |

`public_citation_eligible` / `provenance_type` 从“缺失”变为“显式声明”正是本轮
修复目标；当时的显式值没有改变任何等级或用途集合（0 变化）。食物卡这两个
显式值后来被证据推翻，现行值与降级统计见 §10。

全量 `tests/unit`：**3299 passed**（17 warnings，340 秒）。

## 8. 战略结论（一页）

### 8.1 locator 回填对 strict 的贡献是 0，且这不是执行问题

`strict` 需要同时满足五项：条目 ID、冻结片段可验证、来源 locator、人群限定、
数字一致。回填只补了第三项，而且：

- 30 道题的金标文档里，**26 道完全没有 locator**，4 道只有 local-pdf；
- 回填主要覆盖的模板（1444）和食物表行（1488）在这 30 道题里从未进入 top1/top5；
- 唯一 strict 通过题靠的是回填前就存在的 local-pdf 锚点；
- `source_approved` 仍为 0/4707，public 路径 0/30。

因此 84.6% 是“可解析 locator 覆盖率”，不是“证据完整性”。把这两个数混在
一起，正是本轮要避免的虚高。

### 8.2 严格完整性的真实瓶颈

当前瓶颈只剩两件**必须人工**的事：

1. **651 条人工段落锚点**：金标文档缺 `local-pdf` 页/字符区间，就无法验证
   `span_verifiable`；这是 26/30 道题卡住的第一原因。
2. **4707 条来源批准**：`source_approved` 全为 0，所有 public 口径恒为 0；
   这是审核流程问题，不是检索或 locator 能解决的。

工程侧（除检索排序外）已经没有杠杆：locator 能自动推导的已推导完，剩余
76 条是歧义/一对多，硬猜只会制造假锚点。继续在工程侧加规则，收益接近 0，
风险是把“解析成功”伪装成“可回溯”。

### 8.3 新口径建议（只统计，不改阈值、不改用例）

建议增加一个分母受控的指标：

```
strict_external_locator_among_traceable
  = strict_external_locator 通过题数
  / 金标文档具备外部 locator（PMID/DOI/local-pdf）的题数
```

当前值：

- 分母：**4 / 30**（`ho_macro_ratio`、`ho_fish_weekly`、`ho_water_adult_male`、
  `ho_cdg_china_salt_oil`，四道全是 local-pdf，PMID/DOI 为 0）；
- 分子：1；
- 结果：**1/4 = 25.0%**。

**该比值只能作为诊断指标，不能写进任何对外结论。** 分母只有 4，分子 1，
95% 置信区间跨过 0 与 100%（Wilson 区间约 4.6%~69.9%），任何“25% 可回溯”
的说法都不具统计意义；它唯一的作用是提示“这 4 道题里还有 3 道没走通”，
供内部分析排序用。对外仍只报绝对数 1/30，并注明 local-pdf 是片段级、
PMID/DOI 只是文章级，不能合并宣称“可回溯到原始段落”。本轮只提口径建议，
阈值与用例均未改动。

## 9. 复跑命令

```powershell
python scripts/eval_rag_trust.py run `
  --cases knowledge/eval/rag-trust-holdout-v3.json `
  --dev-cases knowledge/eval/knowledge-governance-v1.json `
  --registry test_results/kb_locator_backfill_20261114/registry.sqlite3 `
  --freeze knowledge/eval/rag-trust-freeze-holdout-v4.json `
  --out-dir test_results/rag_eval_locator_backfill_run1
```

重锁复核：`tests/unit/test_rag_freeze_relock.py`（3 项）通过，确认
dataset/case/threshold 变化会被拒绝。

## 10. 食物卡来源核查与降级（2026-11-15 更正）

### 10.1 原件核查结论：**本地没有原件**

| 检查对象 | 结果 |
|---|---|
| 项目内 PDF / 扫描件 / 出版社电子版 | **无**。全项目 `*.pdf/*.xlsx/*.docx` 扫描仅命中 `知识库工作包/01-原始资料/官方原件/` 与 `02-文献原件/`，内容是膳食指南、食物蛋白质质量评价技术规范等，**不含《中国食物成分表》（任何版次）** |
| 用户桌面 / 下载 / 文档目录 | 只有派生表：`Desktop/食物营养数据全量合并表.xlsx`、`Downloads/食物营养数据全量合并表.xlsx`、`Downloads/食物编码表.xlsx`、`Downloads/CnOpenData中国食物营养成分数据.zip`。这些是**二次整合表**，无页码、无表号、无书号 |
| 语料实际来源 | `scripts/fetch_cfcd.py` 抓的是 `github.com/Sanotsu/china-food-composition-data`；本地 `data/cfcd/merged_*.json`（57 个分类文件）字段只有 `foodCode/食物名/营养素值`，目录版本 `json_data_v3_20260825_..._fixed` 还经过该仓库**自己的“能量矫正”** |
| 可核验锚点 | **无页码、无表号**。原 `source_table_row` 只能定位到“抓取结果里的这一行”，不是书里的某一行 |

结论：现有数值是**第三方 OCR 转述**（两个视觉模型交叉识别 + 项目侧恒等式校验 +
人工定点复核），不是“原件在手”。因此：

- `provenance_type=official_primary` **不成立**，已改为 `secondary_transcription`；
- `public_citation_eligible=true` **不成立**，已改为 `false`；
- 另加 `verification_status=unverifiable`（策略层同层 fail-closed）。

### 10.2 改了什么、改了多少

| 位置 | 改动 |
|---|---|
| `scripts/build_food_cards.py` | `POLICY_DECLARATION` 改为 `secondary_transcription` + `false` + `unverifiable` + 证据说明；任何后续写入都不会再声明 A 级 |
| `data/food_cards.json` | 重新生成，1539 条全部带新声明 |
| `scripts/downgrade_unbacked_provenance.py` | 一次性存量降级脚本：只改 `alias.metadata_json`，不改正文/chunk/locator/审核状态/source 表；默认 dry-run，幂等。（§10.2 原文写的是 `downgrade_food_cards_provenance.py`；2026-11-15 已合并为三类统一脚本） |
| 新注册表快照 | `test_results/kb_food_provenance_downgrade_20261115/registry.sqlite3`（由 `kb_locator_backfill_20261114` 复制后改写，**不覆盖已冻结快照**） |
| 逐条变更留档 | 同目录 `downgrade_report.json`（1539 条逐条 tier 前后值、被关闭用途、新增字段） |

tier 与用途变化（逐条统计，非抽样）：

| 维度 | 数量 |
|---|---:|
| 记录范围 | `kb_food` 中 `kb_food_cfcd_*` 1539 条（另有 22 条种子卡与 29 张文献卡，见 §10.5） |
| `A_official → C_secondary` | **1539** |
| 失去 `public_citation` | **1539** |
| 失去 `numeric_basis` | **1539** |
| 失去 `individual_advice` | **1539** |
| 保留用途 | `assist_explanation`、`internal_reference` |
| 正文 / 数值 / chunk / locator / `review_status` / `source_approved` 改动 | 0 |

即：**1539 条从“可公开引用”变为“不可公开引用”**（占 4707 条的 32.7%）。

### 10.3 对已交付数字的影响

| 已交付指标 | 是否变化 | 原因 |
|---|---|---|
| `strict_all_locator` / `strict_external_locator` = 1/30 | **不变** | `check_citation` 五项不含 tier、也不含这两个 flag；评测代码从不读 `allowed_usages` |
| `public` 0/30、`source_approved` 0/4707 | **不变** | public 路径由 `source.review_status` 决定，本轮未动 source 表 |
| `source_locator_coverage_live` 0.8455 | **不变** | 只统计 locator 是否存在 |
| 检索/回答行为 | **有变化** | `pipeline_v32.filter_hits(usage=...)` 按用途过滤：1590 条降级卡不再出现在 `public_citation` / `numeric_basis` / `individual_advice` 用途的结果里，仍可用于 `assist_explanation` / `internal_reference` |

需要明确的后果：**精确食物数值链路（`food_reference` / `cfcd_reference` 结构化匹配）单独存在，但它同样没有原件页码**；本轮没有改它，只把“可公开引用”的口径关上。若要连数值链路一起关闭，需要单独立项，不在本轮范围。

### 10.4 主流程是否被这刀砍到：没有，实算与知识卡是两条链（代码取证）

**一餐/每日“合计 X kcal”走的是后端 `food` 表 + 营养聚合，不读 `kb_food`。**

| 环节 | 证据（文件:行） | 实际取数路径 |
|---|---|---|
| 问答里的逐餐/合计文案 | `agent/data_tools.py:786-816`（`render_diet_day`），`:44-46`（`diet_recent` 转发） | 连接器 `diet_recent` → `connectors/builtins.py:36-38` → `GET /api/internal/tools/diet-recent` |
| 后端聚合 | `InternalToolsController.java:159-187`（`dietRecent`）、`:233`（`foodRepository.findAllById`）、`:172`（`kcal = totalFor(aggregation, "calorie")`） | `diet_meal` / `diet_item` → 批量取 `food` 表 → `NutritionAggregator` |
| 聊天上下文 | `AiChatContextBuilder.java:128`（取 `food`）、`:196`/`:209`（`NutritionAggregator.aggregate`）、`:194`（`meal_calories_kcal`）、`:211`（`total_calories_kcal`） | 同上：`food` 表实算 |
| 上下文文案 | `context/user_context.py:244` | 读取服务端实算字段，标注“今日合计（服务端实算）” |
| 实体映射 | `entity/Food.java:7` | `@Table(name = "food")`，是 MySQL 表，不是 Chroma 卡 |
| 知识库检索 | `pipeline_v32.py:307`（默认 `usage="public_citation"`）、`:1676`（文章母稿）；`agent/orchestrator.py:251`（`assist_explanation`）；`services/retrieval_service.py:167`（默认 `assist_explanation`） | Chroma 五库 → `services/knowledge_policy.filter_hits` 按用途过滤 |

结论属于“实算只走后端食物表”这一类：

- **主流程不受影响。** 一餐/每日合计、覆盖率、`calc_version` 均由后端 `food` 表与 `NutritionAggregator` 实算，从不读 `kb_food_cfcd_*`。
- **受影响的只是引用与建议的检索侧：**
  - 对外文章（`public_citation`）：1590 条降级卡全部被过滤，不再作为文章证据；
  - 问答/解释（`assist_explanation`）：仍保留，可继续用于解释性回答；
  - `numeric_basis` / `individual_advice`：全仓 grep 无生产调用点（只有测试显式传入），所以没有页面因此报错，但这两类用途对这 1590 条已关闭。
- 评测数字不变的原因：`check_citation` 五项不含 tier / `allowed_usages`；`public` 由 `source.review_status` 决定，本轮未动 source 表。

### 10.5 同源问题处置：22 条种子卡 + 29 张文献卡（逐类）

**先更正一个事实：不是“22 条 GI 表”。** 22 条中只有 8 条来源标注为“食物GI值表”（`health_17`–`health_24`），其余 14 条是膳食指南/成分表要点种子（`health_25`、`health_26`、`kb_exp_*`、`kb_food_*`）。

**文献卡逐张判断结果（29/29）：**

- `source.locator` 全部为 `None`，元数据只有 `category/crowd/source/target_crowd`，没有任何 `pmid`/`doi` 字段；
- 卡片来源里的 “N Engl J Med 2018;378(25):e34” 等只是**题录文字**，不是可解析 DOI/PMID；
- 本地 `知识库工作包/01-原始资料/` 只有 11 份指南/规范 PDF 和 2 个 PMID 登记 JSON（29466592、34459569），**不含这 29 篇期刊论文原文**；
- 因此没有一条满足“有 PMID/DOI 且本地有原文”，29 条全部按第三档处理：`secondary_transcription` + `unverifiable` + `public_citation_eligible=false`。

**GI 表/种子卡来源：** 硬编码在 `vector/retriever.py` 的 `health_knowledge`，来源标注为“食物GI值表 / 中国居民膳食指南2022 / 中国食物成分表2022”，无页码、无表号，本地无原件，按同一标准降级。

逐类前后对照（逐条统计，非抽样）：

| 类别 | 条数 | A→C | B→C | tier 不变 | 失去 `public_citation` | 失去 `numeric_basis`/`individual_advice` |
|---|---:|---:|---:|---:|---:|---:|
| CFCD 食物卡 | 1539 | 1539 | 0 | 0 | 1539 | 1539 |
| 种子卡（8 GI + 14 指南/成分表要点） | 22 | 12 | 0 | 10 | 12 | 12 |
| 文献卡 | 29 | 12 | 17 | 0 | 29 | 29 |
| **合计** | **1590** | **1563** | **17** | **10** | **1580** | **1580** |

注：tier 不变的 10 条（原本已是 `C_secondary`）此前 metadata 未声明 `public_citation_eligible=false`，其 `public_citation` 仍在白名单里；本次一并关掉，所以失去 `public_citation` 的是 1580 条而不是 1563 条。降级后全库 tier 分布：`A_official 3624→2061`、`B_peer_reviewed 1241→1224`、`C_secondary 259→1839`、`D_internal 6457`（不变）。

幂等：三组重跑均为 `changed=0`（1539/22/29 already），见 `downgrade_recheck.json`。变更范围核验：只改 `alias.metadata_json`，`source.locator`、正文、`review_status` 改动均为 0（`relock_change_summary.json`）。

**未动、待裁定：** `kb_literature` 其余 962 条——tier `A 49 / B 913`，locator `pmid 807 / doi 52 / local-pdf 1 / none 102`。按同一把尺子，907 条“有 PMID/DOI 但本地无原文”最多 B 且应禁 `public_citation`；102 条无任何标识、1 条 local-pdf 需逐条看。它们不在本次“22+29”授权范围内，本轮**未擅自处置**，需要单独裁定。

### 10.6 冻结变更：v5 重锁（已批准执行）

产物：`knowledge/eval/rag-trust-freeze-holdout-v5.json`

| 项 | 老（v4） | 新（v5） |
|---|---|---|
| `corpus_sha256` | `79094d88…e5cca` | `8112a5b0…3b79` |
| `registry_sha256` | `419787ab…511d` | `ba76a18b…4578` |
| `dataset_sha256` | `093276b3…1b3f` | **不变** |
| `case_sha256` | 30 条逐条 hash | **不变** |
| `thresholds_sha256` | `d38bde03…2ca4` | **不变** |

- 变更范围：1590 条，仅 `alias.metadata_json`；原因与新旧 SHA 已写入 `relock.change_scope` 与 `changed_entries`。
- 守卫实际拦过一次：首次执行因默认 `--cases` 指向 `holdout-v1` 被拒（`RELOCK_REFUSED: dataset_sha256 changed`）；改用 `--cases knowledge/eval/rag-trust-holdout-v3.json` 后通过——说明“dataset 变化即拒绝”确实生效。
- 重锁后评测：`test_results/rag_eval_provenance_downgrade_v5_run1`，`run_id 543b7746071061a4`，`metrics_sha256 9f161430…fb8a1`（与 v4 **逐位相同**）。

| 指标 | v4 | v5 | 是否一致 |
|---|---|---|---|
| `strict_all_locator` | 1/30 | 1/30 | 是 |
| `strict_external_locator` | 1/30 | 1/30 | 是 |
| `public` | 0/30 | 0/30 | 是 |

没有出现未预见的改变，未触发“立即停下报告”的条件。

### 10.7 flaky 测试修复：`test_execution_timeout_is_distinct_from_model_failure`

- 原问题：用 `timeout=0.4s` 墙钟区分“执行超时”与“模型失败”；机器负载高时子进程启动就超过 0.4s，被误判为超时。
- 改动（不加大超时、不加重试）：
  - `services/generation_tasks.py`：`GenerationTaskService.__init__` 增加 `clock` 注入，`deadline` 与超时比较改用 `self._clock()`；心跳/取消检查仍用真实 `time.time()`，避免注入时钟掩盖真实行为。
  - `tests/unit/test_generation_tasks.py`：假执行器启动即写 `started` 事件；超时用例的时钟在 `started` 出现后跳到 `1000.0`（deadline 必然越过）；模型失败用例时钟恒 `0.0`（deadline 永不越过，只能由退出码判失败）。
- 两次结果：
  - 正常负载：`16 passed in 6.40s`；
  - 高负载（16 核起 32 个 CPU 忙进程）：`16 passed in 38.68s`。
  - 两次都稳定区分了 `EXECUTION_TIMEOUT` 与 `MODEL_FAILED`。


