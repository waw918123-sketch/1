---
name: statistical-analysis-interpretation
description: "统计分析与结果解读：面向 CSV/TSV/TXT/JSON（含 UTF-16）与只读 SQLite 数据库，以「只读探查 + output_contract 显式映射 → Agent 核对显式 plan.json → 确定性统计与多格式出图 → 独立核验」取代盲猜黑盒。支持 dedupe_no_id 去重审计、ANOVA+Tukey-Kramer / Welch ANOVA+Games-Howell / Kruskal-Wallis+Dunn(Holm) 三路精准分流、相关矩阵 BH-FDR 与 Fisher-z 95% CI、OLS+VIF 与残差诊断、300dpi PNG/PDF(Type42)/SVG 图表及契约级溯源。"
---

# 统计分析与结果解读（`statistical-analysis-interpretation`）

**核心原则**：**显式契约与显式计划优先，不盲猜**。先读真实 `/input/case.json`、`task.md` 与数据画像，写出贴合题意的 `plan.json`，再交由纯 Python 3 标准库引擎确定性执行并独立对账。

## 路径探测与预算（64 请求 / 900s / 16384 tokens）
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准四阶段工作流（禁止跳过阶段 2 直接盲跑黑盒）

### 1. 只读探查 + 契约适配器初始化 `partial` 骨架
```bash
python3 -B "$SKILL_DIR/scripts/inspect_inputs.py" \
  --input-dir /input --out /app/work/inspection_report.json --init-result /app/output/result.json
```
同步读取 `/input/task.md`、`/input/case.json` 与 `/app/work/inspection_report.json`，重点核实：
- `contract_values.json` 中每个 `output_contract` 字段的 `present / inferred / unresolved` 状态；
- 是否存在数值编码的名义分组列（如 `role_hint: "categorical_group_numeric_coded"`，典型如 Wine 的 `class` 1/2/3）；
- 是否存在无 ID 重复记录（如 Iris 150 → 149，应显式采用 `duplicate_policy: "dedupe_no_id"` 并披露去重前后样本量）；
- 字段单位是否在字典/题面明确，未明确一律保持 `UNKNOWN_NEEDS_CONFIRMATION`。

### 2. 编写显式声明式 `/app/work/plan.json`（参照 `templates/plan.example.json`）
由你根据真实 `task.md` 明确指定：
- `input.source_type`、`input.path`、`input.expected_sha256`、`sqlite_table` 或只读 `sql_query`；
- `settings.duplicate_policy`（`dedupe_no_id` / `exact_dedup` / `primary_key_dedup` / `keep_all`）；
- `field_dictionary`（角色、单位、缺失词、哨兵数值）；
- `analyses`（`descriptive`、`group_comparison`、`paired_comparison`、`one_sample`、`correlation`、`correlation_matrix`、`regression`、`contingency`）。
> 示范参考：`examples/minimal_demo/expected_illustrative/` 展示了完全自洽的高分合成示范产物结构（非正式答案）。

### 3. 执行确定性统计流水线 + 多格式出图 + 契约回填
```bash
python3 -B "$SKILL_DIR/scripts/analyze_pipeline.py" \
  --plan /app/work/plan.json --case-json /input/case.json --out-dir /app/output
```
自动产出：`raw_snapshot.csv`、`cleaned.csv`、`row_quality.csv`、`analysis_evidence.json`、`contract_values.json`、`report.md`、`result.json`、`run.log`、`cleaning_audit.json`、`sql_query_log.json`、`chart_recommendations.json`、`charts/*`（有 `matplotlib` 时导出 `300dpi PNG + PDF(Type42) + SVG`，否则诚实降级为 SVG）、`run_manifest.json` 与 `verification_report.json`。
（`--auto` 仅作可选快捷草案，**复杂题或存在歧义字段时必须核对并改用显式 `--plan`**。）

### 4. 核验与补全 `unresolved` 字段
检查 `/app/output/contract_values.json` 中的 `unresolved` 字段并按真实证据补全到 `/app/output/result.json`（保留原始 `case_id` 与全部契约键），随后复核：
```bash
python3 -B "$SKILL_DIR/scripts/verify_analysis.py" \
  --out-dir /app/output --case-json /input/case.json --result-json /app/output/result.json --out /app/output/verification_report.json
```
必须确认 `overall_passed: true` 后再结束。

## 统计决策与解读红线
1. **绝不修改 `/input/`**，SQLite 全程只读（`mode=ro` + `PRAGMA query_only=ON`）。
2. **绝不把缺失/哨兵当 `0` 或静默填补**；真值 `0` 保留，`<LOD` 删失表达式保留不等号。
3. **≥3 组精准三路分流**：正态+齐性 → `ANOVA + Tukey-Kramer HSD`；正态+不齐 → `Welch ANOVA + Games-Howell`；非正态/小样本 → `Kruskal-Wallis + Dunn (Holm)`。相关矩阵同步报 Fisher-z 95% CI 与 BH-FDR。
4. **绝不夸大结论**：区分统计显著与实际意义（结合 Hedges' g / η² / ω² / ε² / Cliff's δ）；禁止把 `p<0.05` 写成“证明有效”，禁止把 CI 误读为个体取值范围；未确认单位保持 `UNKNOWN_NEEDS_CONFIRMATION`。
5. **报告数字必须程序化派生**，禁止手写篡改 `report.md`。

## 资源索引
- `scripts/`：`inspect_inputs.py`、`case_adapter.py`、`analyze_pipeline.py`、`stats_core.py`、`render_charts.py`、`verify_analysis.py`、`self_test.py`
- `templates/`：`plan.example.json`、`report_template.md` | `references/`：`method_selection_guide.md`、`statistical_standards.md`、`sqlite_and_fields_guide.md`、`output_contract_checklist.md`
- `examples/minimal_demo/`：最小合成输入、显式计划与 `expected_illustrative/` 完整示意产物
