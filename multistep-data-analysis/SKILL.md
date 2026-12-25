---
name: multistep-data-analysis
description: "科研多步骤数据分析 Skill：纯 Python 3 标准库实现，覆盖表格（CSV/TSV/TXT，含 UTF-8/UTF-16/GB18030）与只读 SQLite 盘点、零静默删行清洗、前提驱动统计检验、矢量 SVG 出图、同源报告回填与独立复算核验。"
---

# 科研多步骤数据分析（`multistep-data-analysis`）

零第三方依赖、纯 Python 3 标准库、全链路 `step_ledger.jsonl` 留痕的工作流：**读题与输入 → 只读探查与 `partial` 落盘 → 显式配置分析与 SQL → 执行流水线 → 报告对账与核验退出码 `0`**。

## 绝对红线
1. **不盲猜列名与分析目标**：必须先读 `/input/case.json` 与 `/input/task.md`，再依据真实表头与 SQLite schema 填写目标列、分组列、主键与特征列。
2. **只读保护**：绝不修改 `/input/`；SQLite 强制 `mode=ro` + `PRAGMA query_only=ON` + 只读 authorizer + 白名单拦截写/DDL/多语句/`load_extension`。
3. **零静默丢行与零填补**：严格区分 `missing`、`not_detected`、`below_detection`、`sentinel_numeric`、`censored` 与真值 `0`（`true_zero`）；异常值默认 `flag_and_keep`。
4. **统计前提与同源报告**：分组比较并行保留正态性、方差齐性、参数/非参数结果、效应量与多重比较校正；关键数字由 `step_pipeline.py` 回填，绝不手写凑数。
5. **诚实汇报**：不伪造数据、基准分数或软件状态；缺 `matplotlib` 时仅输出矢量 SVG 并在结果中说明（`verify_pipeline.py` 记为非阻断 `WARNING`）。

## 动态路径与预算
预算上限 `64` 次请求 / `900` 秒 / `16384` tokens；先落盘诚实 `partial` `result.json` 再增量完善：
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 四步核心流程

### 1. 读题 + 只读探查 + 落盘 `partial` `result.json`
完整阅读 `/input/case.json` 与 `/input/task.md`，确认真实 `case_id`、`output_contract` 与业务分析要求，再运行：
```bash
python3 "$SKILL_DIR/scripts/step_ingest.py" \
  --input-dir /input \
  --out /app/work/inspection_report.json \
  --init-result /app/output/result.json \
  --ledger /app/work/step_ledger.jsonl
```

### 2. 按真实题面编写 `/app/work/pipeline_spec.json`
参考 `templates/pipeline_spec_template.json`、`references/pipeline_spec_schema.md` 与 `examples/minimal_demo/`，显式填入：
- `input`：`path`、`kind`、`sqlite_table`、`expected_sha256`（取自 `inspection_report.json`）、`header_mapping`；
- `cleaning`：`primary_key`、`keep_zero_as_numeric: true`、`never_impute_missing: true`；
- `sql_queries`：SQLite 题面要求的只读 `SELECT` / `WITH` 核查查询；
- `analysis`：`group_column`、`target_column`、`feature_columns`、`categorical_pairs`、`p_adjust_method`（`bh` / `holm`）。

### 3. 执行确定性流水线
```bash
python3 "$SKILL_DIR/scripts/step_pipeline.py" --spec /app/work/pipeline_spec.json --out-dir /app/output
```
自动产出：`cleaned_data.csv`、`cleaning_report.json`、`sql_audit.json`、`stats_summary.json`、`chart_recommendations.json`、`figures/*.svg`、`report_claims_index.json`、`analysis_report.md`、`pipeline_spec_applied.json`、`step_ledger.jsonl` 与 `run_manifest.json`。

### 4. 回填 `result.json` 并核验退出码 `0`
基于阶段 1 骨架补齐全部 `output_contract` 键、`case_id`、诚实 `status`、`sources`（含 SHA256）、`uncertainty` 与 `change_records`，然后运行独立复算对账：
```bash
python3 "$SKILL_DIR/scripts/verify_pipeline.py" \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json \
  --out /app/output/verification_report.json
```
硬性检查必须全过（退出码 `0`）；仅非致命启发式提示（如缺 `matplotlib` 仅出 SVG、轻微报告格式提示）写入 `warnings` 且不阻断退出码。若硬性检查失败，回到对应步骤修复并重跑，严禁绕过。

## 资源索引
`scripts/`（`step_ingest.py`、`step_pipeline.py`、`stat_math.py`、`svg_charts.py`、`verify_pipeline.py`、`self_test.py`）· `references/`（规范/统计规则/图表选型/异常恢复/交付清单）· `templates/`（配置与数据字典模板）· `examples/minimal_demo/`（合成契约示范，非正式案例）。
