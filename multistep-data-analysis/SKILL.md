---
name: multistep-data-analysis
description: "科研多步骤数据分析 Skill：面向 CSV/TSV/TXT/JSON 表格与真实 SQLite 数据库，提供只读导入与 schema 盘点、零静默删行清洗与异常标记、参数/非参数统计检验与前提诊断（正态性/方差齐性/多重比较校正/OLS+VIF/列联表）、数据驱动矢量 SVG 图表渲染、程序化同源报告回填、step_ledger 全链路留痕与独立复算核验。"
---

# 科研多步骤数据分析（`multistep-data-analysis`）

本 Skill 将科研人员从原始表格或 SQLite 数据库到可复核报告的多步骤分析流程（**导入探查 → 声明式配置 → 清洗审计 → SQLite 只读查询 → 统计与假设校验 → 可视化选型与出图 → 同源报告回填 → 独立复算核验**）封装为一套**零第三方依赖、纯 Python 3 标准库实现、全链路留痕**的可复跑工作流。

## 适用边界与绝对红线

**适用**：CSV/TSV/TXT 表格、SQLite 数据库（`.db`/`.sqlite`/`.sqlite3`）的 schema 盘点与只读查询、缺失/哨兵/重复/异常值标记、描述统计、相关性、分组比较与检验前提校验、多元 OLS 回归（含 VIF）、列联表独立性检验、矢量 SVG 图表与同源 Markdown 报告。  
**不适用**：深度学习建模、复杂因果推断工具变量建模、出版级版式精修、数据库运维与权限管理、论文撰写。

**绝对红线（违反即严重失分）**：
1. **绝不修改 `/input/` 原文件或对 SQLite 执行任何写操作**：所有 SQLite 连接强制使用 `mode=ro` URI + `PRAGMA query_only = ON` + 只读白名单，拦截 `INSERT`/`UPDATE`/`DELETE`/`DROP`/`ALTER`/`ATTACH` 与多语句拼接。
2. **绝不静默丢行或擅自填补缺失**：严格区分 `missing`、`not_detected`、`below_detection`、`sentinel_numeric`、`censored` 与真值 `0`（`true_zero`）；异常值默认 `flag_and_keep` 仅标记不删行。
3. **绝不跳过假设检验前提直接套用单一方法**：分组比较必须同时给出正态性（Jarque-Bera）、方差齐性（Brown-Forsythe Levene）、参数与非参数结果、效应量及多重比较校正（BH-FDR / Holm）。
4. **绝不手写报告关键数字**：`analysis_report.md` 关键指标必须由 `step_pipeline.py` 从结构化 JSON 程序化回填，绑定 `report_claims_index.json`，并由 `verify_pipeline.py` 从原始数据独立重算对账。
5. **绝不伪造数据、基准分数或软件状态**：遇到空表、单行、零方差、坏表、查询失败或缺少工具时如实记录并在 `result.json` 诚实标注 `partial` 或 `failed`。

## 预算与动态路径约定

- 评测预算：`64` 次模型请求、`900` 秒、`16384` tokens/次响应（含推理）。建议尽早产出诚实的 `partial` `result.json` 骨架，再按步骤增量完善。
- 运行前自动定位 `SKILL_DIR`（兼容 `/skills/weekly-skill`、`/app/submission`、`.`）：
  ```bash
  SKILL_DIR="/skills/weekly-skill"
  for d in /skills/weekly-skill /app/submission .; do
    if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
  done
  ```
- 所有脚本均为**纯 Python 3 标准库实现（零第三方依赖）**，无需联网安装任何包即可在任何评测容器运行。

## 标准五阶段工作流

### 阶段 1：只读前置探查与 `partial` 骨架初始化

1. 先完整阅读 `/input/case.json` 与 `/input/task.md`，确认：
   - 原始 `case_id` 与 `output_contract` 的**全部必需字段**；
   - 实际输入文件（CSV/TSV/SQLite 数据库表名、字段字典、单位、主键、分析目标）；
   - 任务书要求的具体统计问题、SQL 查询与图表输出。
2. 运行只读探查脚本，盘点文件哈希、编码/BOM、字段画像及 SQLite 表结构/外键，并初始化诚实的 `partial` `result.json` 骨架：
   ```bash
   python3 "$SKILL_DIR/scripts/step_ingest.py" \
     --input-dir /input \
     --out /app/work/inspection_report.json \
     --init-result /app/output/result.json \
     --ledger /app/work/step_ledger.jsonl
   ```

### 阶段 2：编写声明式分析规范（`pipeline_spec.json`）

参照 `templates/pipeline_spec_template.json` 与 `references/pipeline_spec_schema.md`，在 `/app/work/pipeline_spec.json` 固化：
- `input.path`、`input.kind`（`auto`/`tabular`/`sqlite`）、`input.sqlite_table`、`input.expected_sha256`（取自 `inspection_report.json`）、`input.header_mapping`；
- `cleaning.primary_key`（纳入真实区分维度避免误判重复）、`cleaning.sentinel_tokens`、`cleaning.keep_zero_as_numeric: true`、`cleaning.never_impute_missing: true`；
- `sql_queries`（SQLite 案例可按任务书填入只读 `SELECT` / `WITH` 核查查询）；
- `analysis.group_column`、`target_column`、`feature_columns`、`categorical_pairs`、`alpha`、`p_adjust_method`（`bh` 或 `holm`）；
- `visualization`（直方图、分组箱线图、散点+OLS回归线、相关性热力图）。

若一个案例包含多张表或多个独立数据集，为每张表编写独立配置与输出子目录，再在 `result.json` 中汇总各子表证据与跨表关联说明。

### 阶段 3：执行确定性多步骤流水线

```bash
python3 "$SKILL_DIR/scripts/step_pipeline.py" \
  --spec /app/work/pipeline_spec.json \
  --out-dir /app/output
```

自动按序产出并记录至 `step_ledger.jsonl`：
- `cleaned_data.csv`（保留全部原始行并附 `__row_index_1based` 与 `__qc_flags`）
- `cleaning_report.json`（行守恒、缺失/哨兵/真值 0/重复/主键冲突/IQR+MAD 异常边界）
- `sql_audit.json`（只读 SQLite 查询结果、结果 SHA256、拦截与失败清单）
- `stats_summary.json`（描述统计、Pearson/Spearman 相关矩阵、分组比较+前提诊断+效应量、BH-FDR/Holm 校正、OLS+VIF、列联表卡方/Cramér's V/Fisher 精确检验）
- `chart_recommendations.json` 与 `figures/*.svg`（矢量图表，显式标注 `n`、聚合层级与误差定义）
- `report_claims_index.json` 与 `analysis_report.md`（程序化同源报告）
- `pipeline_spec_applied.json`、`run_manifest.json`（含完整输入/输出 SHA256 与复跑命令）

> **关于 PNG/PDF 预览**：本 Skill 默认用纯标准库输出矢量 SVG（确保零依赖环境稳定可用）。若运行环境 `inspection_report.json` 显示 `available_optional_libs.matplotlib` 或系统已装有 `cairosvg`/`rsvg-convert`/`pdftoppm`，可按任务书额外生成 PNG/PDF 预览图；否则如实说明仅输出 SVG 矢量图。

### 阶段 4：组装 `result.json` 并执行独立复算核验

1. 基于阶段 1 的骨架更新 `/app/output/result.json`，严格保留原始 `case_id` 与全部 `output_contract` 键，如实写入 `status`（`completed` / `partial` / `failed`）、`sources`（含 SHA256）、`uncertainty`（假设违背、异常值、共线性、被拦截/失败查询、缺失/删失项）和 `change_records`（引用 `step_ledger.jsonl`）。
2. 执行独立复算与一致性对账核验（必须通过）：
   ```bash
   python3 "$SKILL_DIR/scripts/verify_pipeline.py" \
     --out-dir /app/output \
     --case-json /input/case.json \
     --result-json /app/output/result.json \
     --out /app/output/verification_report.json
   ```
   若任意检查失败（如输入被修改、输出哈希漂移、行不守恒、复算均值/中位数/SD 不符、报告数字缺失、SVG 非法、`output_contract` 缺字段），必须回到对应步骤排查修复并重跑，禁止绕过核验。

### 阶段 5：终检与汇报

对照 `references/output_contract_checklist.md` 核验 `/app/output/`，在最终回复中清晰列出：
- 数据来源、样本规模、缺失/重复/异常分布与处理策略；
- 关键统计结论及其前提检验结果、效应量与多重比较校正状态；
- SQLite 只读查询审计与已拦截/失败语句（若有）；
- 生成图表清单、不确定性与限制说明、独立核验结果（`passed_count/total_count`）与复跑命令。

## 本地资源清单

- `scripts/stat_math.py`：纯标准库统计与检验数学库
- `scripts/step_ingest.py`：只读输入/SQLite schema 探查与 `partial` `result.json` 初始化
- `scripts/step_pipeline.py`：多步骤清洗、SQLite 只读审计、统计、SVG 出图与报告回填引擎
- `scripts/svg_charts.py`：矢量 SVG 图表渲染器（直方图、分组箱线图、散点+OLS、相关性热力图）
- `scripts/verify_pipeline.py`：独立复算与一致性对账核验脚本
- `scripts/self_test.py`：离线合成样例回归自测脚本（含负向篡改拦截）
- `references/`：`pipeline_spec_schema.md`、`statistical_decision_rules.md`、`chart_selection_guide.md`、`edge_cases_and_recovery.md`、`output_contract_checklist.md`
- `templates/`：`pipeline_spec_template.json`、`data_dictionary_template.json`
- `examples/`：最小合成调用示例（明确标注为示例，非正式测试案例）
