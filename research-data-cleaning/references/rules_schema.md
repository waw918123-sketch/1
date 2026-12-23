# 声明式规则配置参考（`rules.json` Schema）

所有清洗逻辑外置为可读 JSON 配置，与执行脚本 `scripts/clean_pipeline.py` 解耦，保证他人可逐字段审计与复跑。

## 顶层字段

| 字段 | 说明 |
|---|---|
| `schema_version` | 固定为 `"research-data-cleaning/rules/v1"` |
| `case_id` | 来自 `/input/case.json` 的真实案例编号 |
| `seed` | 随机种子（默认 `0`；本流水线核心操作为完全确定性） |
| `input` | 输入文件路径、编码（`auto` 或显式指定）、分隔符（`auto`）、表头行（`auto` 或 1-based）、`expected_sha256`、`ragged_row_policy`（默认 `quarantine`） |
| `output` | 输出目录、文件名、`preserve_raw_columns`（建议始终 `true`）、原值与质控状态列后缀 |
| `header_mapping` | 原始列名到字典标准列名的显式映射 `{raw: canonical}` |
| `global_cleaning` | 全局空白/不可见字符/NFKC 规范化、`never_impute_missing`（默认 `true`）、分语义类别的 `sentinel_values` |
| `columns` | 按标准列名定义的字段级类型、小数格式、单位换算、有效位/舍入、物理上下限与异常动作、日期格式、允许枚举与值映射 |
| `unit_conversions` | 显式 `"src->dst": "decimal_factor"` 字符串因子表（使用 `Decimal`，避免浮点漂移） |
| `deduplication` | `primary_key`、`key_normalization`、`exact_row_policy`、`key_conflict_policy`（默认 `quarantine_conflicts`） |
| `quality_checks` | 哨兵残留检查、行守恒校验、逐单元格变更日志开关 |

## 常用字段规则示例

- **缺失与未检出分离**（严禁填补）：
  - `""`、`NA`、`N/A`、`NULL`、`NR` → `missing`（输出空值，状态保留原词）
  - `ND`、`N.D.`、`not detected`、`未检出` → `not_detected`
  - `<LOD`、`<LOQ`、`BDL`、`BLQ` → `below_detection`
  - `-999`、`-9999` → `sentinel_numeric`
  - `0`、`0.0` → **`true_zero`（保留数值 `0`，绝不转为缺失）**
- **异常值处置 `outlier_action`**：
  - `flag`（默认最安全）：保留原值，状态标为 `qc_out_of_range`，写入理由 `outlier_rationale`
  - `nullify`：仅在工单明确要求将物理不可能值置空时使用（保留 `__raw` 原值）
  - `quarantine_row`：移入 `quarantine_rows.csv` 待复核
  - `cap`：按上下限盖帽并记录原值与依据（仅在工单明确允许时启用）
- **单位换算原则（线性 / 仿射 / 非线性阻断）**：
  - 线性系数：`"g/L->mg/L": "1000"`，`"μg/mL->mg/L": "1"`，`"ng/mL->mg/L": "0.001"`。
  - 仿射规则（偏移量仅作用于均值/区间端点，不作用于 SD/误差；负比例自动反转端点）：`"C->K": {"scale": "1", "offset": "273.15"}`。
  - 非线性阻断：`"pH->H+": {"nonlinear": true, "note": "对数尺度禁止仿射转换"}`（拒绝盲转并标记 `non_affine_blocked`）。
  - 单位不明或缺失（如 `ppm` 未注明基准）且 `unit_conversion_strict: true` 时，自动隔离并报错，禁止猜测。
- **`--auto` 一键模式**：`python3 scripts/clean_pipeline.py --auto --input-dir /input --work-dir /app/work --out-dir /app/output`，自动探测、生成 `rules.json` 草案、清洗、生成 `result.json`（保留原 `case_id` 与全部 `output_contract` 字段）并执行 `verify_consistency.py`。
- **顺序无关去重**：`deduplication.order_invariant` 默认 `true`，按主键字典序和规范化行签名确定代表行，冲突组写入确定性 `group_id` 与逐列 `column_diffs`。
- **日期格式**：
  - `ambiguous_slash_order` 默认 `"error"`：遇到 `03/04/2024` 且字典/工单未声明 DMY/MDY 顺序时，拒绝猜测并标为 `date_ambiguous`。
