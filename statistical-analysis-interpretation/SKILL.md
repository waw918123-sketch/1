---
name: statistical-analysis-interpretation
description: "统计分析与结果解读：面向科研表格（CSV/TSV/JSON）与只读 SQLite 数据库，按数据字典与设计结构执行零破坏审计（缺失/哨兵/删失/真值0/重复/主键冲突/异常值与单位核查）、描述统计、正态性与方差齐性假设检验、参数/非参数自动选型与敏感性对照、效应量、置信区间（含确定性 Bootstrap）、多重比较校正、相关/OLS 回归/列联表检验、SVG 图表选型预览、程序化一致性报告及独立核验复跑。"
---

# 统计分析与结果解读（`statistical-analysis-interpretation`）

本 Skill 用于在**零破坏、可复跑、假设透明、数字可核验**的前提下，对科研实验记录、汇总表或只读 SQLite 数据库完成完整统计分析与谨慎的科研结果解读，避免只吐出 `p` 值却丢失数据清洗依据、假设检验、效应量、置信区间与字段口径。

## 适用边界与红线

**适用**：CSV/TSV/JSON 表格与 SQLite 数据库（`.db`/`.sqlite`/`.sqlite3`）的只读探查、清洗审计、描述统计、单样本/两独立组/配对/多组推断检验、多重比较校正、相关与简单/多元 OLS 回归、列联表 χ² 与 Fisher 精确检验、效应量与置信区间、图表选型与 SVG 预览、结果解读与独立核验。  
**不适用**：实验方案设计、样本量/效能事前估算、复杂混合效应/贝叶斯/生存分析建模、以及论文成稿写作。

**绝对红线（违反即严重失分）**：
1. **绝不修改 `/input/` 内任何文件**：SQLite 一律以 `file:<path>?mode=ro` + `PRAGMA query_only = ON` 打开，工作在 `/app/work/`，最终产物写入 `/app/output/`。
2. **绝不静默填补缺失值或混淆真值 `0`**：严格分离 `missing`（空白/`NA`/`null`/`ND`）、`sentinel_numeric`（如 `-999`）、`censored_expression`（如 `<0.5`）与合规真值 `0`；严禁把缺失当 `0` 或按均值静默填补。
3. **绝不跳过假设检验或滥用方法**：禁止把 ≥3 组拆成未校正的两样本 t 检验；先检验正态性（Shapiro-Wilk / D'Agostino-Pearson）与方差齐性（Brown-Forsythe），保留敏感性对照；事后两两比较强制 Holm / BH / Bonferroni 校正。
4. **绝不只报 `p` 值，绝不夸大解读**：必须配套与设计匹配的效应量、置信区间与方向；禁止将 `p < 0.05` 写成“证明有效”，禁止将 `p >= 0.05` 写成“证明相等”，禁止将置信区间误读为个体取值范围。
5. **绝不猜测未知单位，绝不手写篡改报告数字**：未在数据字典声明的单位统一标注 `UNKNOWN_NEEDS_CONFIRMATION`；所有报告行数、统计量与 `p` 值必须由 `scripts/analyze_pipeline.py` 从 `analysis_results.json` 程序化渲染，并通过 `scripts/verify_analysis.py` 独立对账。

## 预算与路径约定

- 评测预算：**64 次模型请求 / 900 秒 / 16384 tokens（含推理）**。建议节奏：探查与早存盘 1–2 次 → 制定分析计划 1–2 次 → 执行分析与核验 1–2 次 → 组装最终 `result.json` 与终检 1–2 次。
- 所有脚本均为**纯 Python 3 标准库实现（零第三方依赖）**，不依赖 numpy/scipy/pandas/matplotlib 即可稳定完成全部数值计算与 SVG 绘图。执行前动态探测 `SKILL_DIR`：
  ```bash
  SKILL_DIR="/skills/weekly-skill"
  for d in /skills/weekly-skill /app/submission .; do
    if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
  done
  ```

## 标准四阶段工作流

### 阶段 1：只读探查与早存 `partial` 骨架

1. 完整阅读 `/input/case.json` 与 `/input/task.md`，确认：
   - 原始 `case_id` 与 `output_contract` 要求的全部字段；
   - 实际输入文件（CSV/TSV/JSON/SQLite）、表结构、数据字典、单位说明与分析问题；
   - 若存在任务变更说明或数据限制，以实际文件为准，不依据标签臆测数据。
2. 立即运行只读探查脚本，记录 SHA256、编码、字段缺陷画像、SQLite DDL 与查询日志，并尽早生成保留原始 `case_id` 和全部 `output_contract` 键的诚实 `partial` `result.json` 骨架：
   ```bash
   python3 -B "$SKILL_DIR/scripts/inspect_inputs.py" \
     --input-dir /input \
     --out /app/work/inspection_report.json \
     --init-result /app/output/result.json
   ```

### 阶段 2：编写声明式分析计划（`analysis_plan.json`）

参照 `templates/analysis_plan_template.json`、`references/method_selection_guide.md` 与 `references/sqlite_and_fields_guide.md`，结合阶段 1 的真实画像在 `/app/work/analysis_plan.json` 编写可复跑计划：
- 固化 `input.expected_sha256`（取自 `inspection_report.json`）；若为 SQLite，明确 `source_type: "sqlite"` 与 `sqlite_table`（或只读 `sql_query`）。
- 明确 `field_dictionary`（变量角色、经核实的单位或留空待标 `UNKNOWN_NEEDS_CONFIRMATION`、缺失词、哨兵数值）。
- 明确 `settings`（`alpha`、`ci_level`、`multiple_comparison_method`、`outlier_method` 默认 `iqr`、`outlier_action` 默认 `flag`、`duplicate_policy`、`primary_key_columns`、`random_seed`、`bootstrap_iterations`）。
- 配置 `analyses` 数组（支持 `descriptive`、`group_comparison`、`paired_comparison`、`one_sample`、`correlation`、`regression`、`contingency`）。多表案例可为每张表分别建计划并输出至 `/app/output/<table>/` 后统一汇总。

### 阶段 3：执行确定性统计流水线与独立核验

1. 运行分析流水线：
   ```bash
   python3 -B "$SKILL_DIR/scripts/analyze_pipeline.py" \
     --plan /app/work/analysis_plan.json \
     --out-dir /app/output
   ```
   自动生成：`analysis_results.json`、`analysis_report.md`、`cleaning_audit.json`、`sql_query_log.json`、`chart_recommendations.json`、`charts/*.svg`、`plan_applied.json`、`change_log.jsonl`、`run_manifest.json`。
2. 依据真实运行产物更新 `/app/output/result.json`（保留原始 `case_id` 与全部 `output_contract` 字段），填入诚实的 `status`（`complete`/`partial`/`failed`）、`sources`（含输入 SHA256）、`uncertainty`（缺失/异常/未知单位/假设违背/待人工复核项）与 `change_records`。
3. 运行独立核验脚本（必须看到 `overall_passed: true`）：
   ```bash
   python3 -B "$SKILL_DIR/scripts/verify_analysis.py" \
     --out-dir /app/output \
     --case-json /input/case.json \
     --result-json /app/output/result.json \
     --out /app/output/verification_report.json
   ```
   若任意检查失败（输入改动、报告数字篡改、统计边界越界、写操作 SQL、`output_contract` 缺字段），必须回到阶段 2 修复后重跑，严禁绕过核验。

### 阶段 4：终检与科研可读汇报

逐项对照 `references/output_contract_checklist.md` 与 `references/statistical_standards.md`，最终答复须清楚交代：
- 行守恒与七类情形（缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段）的实际处置结果；
- 主检验选择依据、统计量、自由度、`p` 值、匹配效应量、置信区间、多重比较校正与敏感性对照；
- 区分统计显著性与实际科研意义，显式列出不适用条件、单位不明项与待人工确认项；
- 复跑命令（`run_manifest.json` 的 `replay_command`）与独立核验结果。

## 本地资源清单

- `scripts/stats_core.py`：纯 Python 3 标准库统计引擎（正态/t/χ²/F、Shapiro-Wilk AS R94、D'Agostino-Pearson、Brown-Forsythe、参数/非参数检验、效应量、Bootstrap CI、Holm/BH/Bonferroni、相关、多元 OLS、Fisher 精确检验）
- `scripts/inspect_inputs.py`：只读 CSV/TSV/JSON/SQLite 探查器与 `partial` `result.json` 初始化工具
- `scripts/analyze_pipeline.py`：配置驱动统计分析、敏感性对照、SVG 图表与程序化报告生成引擎
- `scripts/verify_analysis.py`：输入不可变性、哈希、行守恒、统计边界、报告一致性、只读 SQL 与契约核验器
- `scripts/self_test.py`：离线回归自测（合成数据与 SQLite 样例，含负向篡改拦截）
- `references/`：`method_selection_guide.md`、`statistical_standards.md`、`sqlite_and_fields_guide.md`、`output_contract_checklist.md`
- `templates/`：`analysis_plan_template.json`、`report_template.md`
- `examples/`：最小合成示例（已明确标注为示例，非正式测试案例）
