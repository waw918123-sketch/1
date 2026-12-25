---
name: statistical-analysis-interpretation
description: "统计分析与结果解读：面向 CSV/TSV/TXT/JSON（含 UTF-16）与只读 SQLite，以「只读探查 + output_contract 显式映射 → 按题面编写显式 plan.json → 确定性统计与多格式出图 → 分级独立核验」执行。支持 dedupe_no_id、ANOVA+Tukey-Kramer / Welch+Games-Howell / Kruskal-Wallis+Dunn(Holm) 三路分流、BH-FDR 相关矩阵、OLS+VIF、300dpi PNG/PDF(Type42)/SVG 与契约溯源。"
---

# 统计分析与结果解读（`statistical-analysis-interpretation`）

**核心原则**：显式契约与显式 `plan.json` 优先，严禁黑盒盲猜目标列、分组列或未确认单位。

## 路径探测（预算：64 请求 / 900s / 16384 tokens）
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准四阶段工作流（禁止跳过阶段 2 盲跑黑盒）

### 1. 只读探查 + 契约骨架初始化
```bash
python3 -B "$SKILL_DIR/scripts/inspect_inputs.py" \
  --input-dir /input --out /app/work/inspection_report.json --init-result /app/output/result.json
```
同步读 `/input/case.json`、`/input/task.md` 与 `inspection_report.json`，核实：
- `contract_values.json` 的 `present / inferred / unresolved` 状态（`case_adapter.py` 自动过滤 `description`/`required_files`/`notes`/`optional_fields` 等元说明键）；
- 是否含数值编码名义分组列（`role_hint: "categorical_group_numeric_coded"`，如 `class=1/2/3`）或无 ID 重复记录（`duplicate_policy: "dedupe_no_id"`）；
- 未在字典/题面明确的单位一律标为 `UNKNOWN_NEEDS_CONFIRMATION`。

### 2. 编写显式 `/app/work/plan.json`（参考 `templates/plan.example.json`）
按真实题面显式声明：`input`（`source_type`/`path`/`expected_sha256`/只读 `sqlite_table` 或 `sql_query`）、`settings.duplicate_policy`、`field_dictionary`（角色、单位、缺失词、哨兵值）及 `analyses`（`descriptive` / `group_comparison` / `paired_comparison` / `one_sample` / `correlation` / `correlation_matrix` / `regression` / `contingency`）。

### 3. 运行确定性引擎 + 多格式出图 + 契约回填
```bash
python3 -B "$SKILL_DIR/scripts/analyze_pipeline.py" \
  --plan /app/work/plan.json --case-json /input/case.json --out-dir /app/output
```
自动产出 `raw_snapshot.csv`、`cleaned.csv`、`row_quality.csv`、`analysis_evidence.json`、`contract_values.json`、`report.md`、`result.json`、`run.log`、`cleaning_audit.json`、`sql_query_log.json`、`chart_recommendations.json`、`charts/*`（有 `matplotlib` 导出 `300dpi PNG + PDF(Type42) + SVG`，否则降级 SVG）及 `run_manifest.json`。`--auto` 仅作可选草案，存在歧义时必须改用显式 `--plan`。

### 4. 补全 `unresolved` 并分级独立核验
按真实证据将 `/app/output/contract_values.json` 中必交的 `unresolved` 项补全到 `/app/output/result.json`（保留 `case_id` 与全部必交契约键），随后复核：
```bash
python3 -B "$SKILL_DIR/scripts/verify_analysis.py" \
  --out-dir /app/output --case-json /input/case.json --result-json /app/output/result.json --out /app/output/verification_report.json
```
核验器严格阻断致命 `ERROR`（SHA256 篡改、行守恒破坏、真值 `0` 被吞、p/效应量/df/n 非法、未校正多重比较声称显著、报告核心数字不符、缺 `case_id` 或必交契约键），将非致命项（缺 `matplotlib` 降级 SVG、轻微报告格式/小数位差异、`unresolved` 可选说明键）记为 `WARNING`，**确认退出码 `0` 且 `overall_passed: true` 后结束**。

## 统计决策与解读红线
1. **绝不修改 `/input/`**；SQLite 全程只读（`mode=ro` + `PRAGMA query_only=ON`）。
2. **绝不把缺失/哨兵当 `0` 或静默填补**；真值 `0` 原样保留，`<LOD` 删失表达式保留不等号。
3. **≥3 组三路分流**：正态+齐性 → `ANOVA + Tukey-Kramer HSD`；正态+不齐 → `Welch ANOVA + Games-Howell`；非正态/小样本 → `Kruskal-Wallis + Dunn(Holm)`；相关矩阵同步给 Fisher-z 95% CI 与 BH-FDR。
4. **区分统计显著 vs 实际意义**：结合效应量与 CI 宽度解读；禁止将 `p<0.05` 写成“证明有效”，禁止将 CI 误读为个体范围；未知单位保持 `UNKNOWN_NEEDS_CONFIRMATION`。
5. **报告数字必须由脚本派生**，禁止手工篡改 `report.md`。

## 资源索引
- `scripts/`：`inspect_inputs.py`、`case_adapter.py`、`analyze_pipeline.py`、`stats_core.py`、`render_charts.py`、`verify_analysis.py`、`self_test.py`
- `templates/`：`plan.example.json`、`report_template.md` | `references/`：`method_selection_guide.md`、`statistical_standards.md`、`sqlite_and_fields_guide.md`、`output_contract_checklist.md`
- `examples/minimal_demo/`：最小合成输入、显式计划与 `expected_illustrative/` 示意产物
