---
name: multistep-data-analysis
description: "科研多步骤数据分析 Skill v3：支持 CSV/TSV/TXT（含 UTF-16/GBK/BOM）与多表 SQLite，提供 --auto 草稿启动（严格按 task.md 短语约束、防裸词误触发与盲猜目标列）、零静默删行清洗、SQLite 只读审计、OLS 完整诊断（95% CI/Shapiro/Breusch-Pagan/VIF/one-hot/残差表与图）、异常值敏感性对照、配对/列联表检验、PNG+PDF+SVG 导出、数字溯源表、断点续跑与独立硬对账核验。"
---

# 科研多步骤数据分析（`multistep-data-analysis` v3）

用可核验的多步流水线完成从原始表格/SQLite 到带真实 PNG/PDF/SVG 图表、数字溯源表与独立复算证明的分析报告。**核心原则：`--auto` 只作快速启动与草稿生成；终稿前必须核对 `pipeline_spec.json` 与 `task.md` 的真实要求完全一致。**

## 动态 `SKILL_DIR` 与预算
评测预算：`64` 次请求 / `900s` / `16384` tokens。先定位目录（纯 Python 3 标准库核心；检测到 `matplotlib`/`cairosvg`/`rsvg-convert`/`PIL` 自动导出 PNG+PDF）：
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 绝对红线
1. **绝不修改 `/input/` 或写 SQLite**（`mode=ro` + `PRAGMA query_only=ON` + 语句白名单拦截写/DDL/多语句）。
2. **绝不静默删行或填补缺失**：严格分离 `missing`/`ND`/`<LOD`/`-999`/删失值与真值 `0`；异常值默认 `flag_and_keep`。
3. **绝不把未经确认的自动推断当终稿**：禁止靠裸词 `"group"`/`"categorical"` 误触发无关检验，禁止在 `task.md` 未指明时盲猜回归目标列；低基数整数类别编码与 ID 列不得混入连续变量。
4. **绝不跳过诊断或手写报告数字**：OLS 须附 95% CI、残差正态性（Shapiro；`n>5000` 切偏峰）、Breusch-Pagan 异方差、VIF、残差 CSV 与诊断图；组间比较须并行输出参数+非参数、效应量与 BH-FDR/Holm；报告关键数字须经溯源表与独立硬对账核验。

## 四步高可靠工作流

### 1. 先读 `case.json` 与 `task.md`，再启动 `--auto` 草稿
```bash
python3 "$SKILL_DIR/scripts/step_pipeline.py" --auto --input-dir /input --out-dir /app/output
```
自动完成：UTF-16/BOM/多编码与多表 SQLite 盘点（无 CSV 时自动选主表入链并保留全表盘点）、按 `task.md` 语义短语提取明确约束（未指明目标列则跳过 OLS 并写 `draft_warnings`）、零静默删行清洗、统计与敏感性对照、PNG+PDF+SVG 出图、带**数字溯源表**的报告、`result.json` 与首轮核验。

### 2. 核对并修订 `pipeline_spec.json`（终稿必做）
打开 `/app/output/pipeline_spec_applied.json` 对照 `task.md` 逐项确认：
- `input.sqlite_table`、`cleaning.primary_key`、`header_mapping` 是否正确；
- `analysis.group_column`、`target_column`、`feature_columns`、`categorical_features`（one-hot）、`paired_columns`、`categorical_pairs` 是否精准匹配任务；
- `sql_queries` 是否覆盖任务书全部只读查询/多表 `JOIN`。
如需修订，保存至 `/app/work/custom_spec.json` 后重跑（支持 **`--from-stage`** 断点续跑）：
```bash
python3 "$SKILL_DIR/scripts/step_pipeline.py" --spec /app/work/custom_spec.json --out-dir /app/output --from-stage analyze
```

### 3. 失败定位与断点续跑
每步状态、SHA256 与错误记录在 `step_ledger.jsonl`。哪一步失败（如定制 SQL 报错或某图失败），仅修规则后从该步续跑，无需推倒重来：
`--from-stage <load|clean|sql|analyze|visualize|report>`（详见 `references/edge_cases_and_recovery.md`）。

### 4. 独立硬对账核验（交付前必过）
```bash
python3 "$SKILL_DIR/scripts/verify_pipeline.py" \
  --out-dir /app/output --case-json /input/case.json --result-json /app/output/result.json
```
核验项：输入 SHA256、输出哈希、行守恒、独立复算 `n/mean/median/sd`、**主结论 `p`/`p_bh`/`R²`/`BP p`/残差正态性 `p`/配对 `p`/卡方 `p` 硬对账**、`ols_residuals.csv` 行数、无 NaN/Inf、SVG/PNG/PDF 魔数、`step_ledger.jsonl`、`case_id` 与 `output_contract` 全键齐全。

## 降级与资源索引
- 缺 `matplotlib` 时按 `cairosvg` → `rsvg-convert` → `PIL`（PNG+PDF+SVG）→ `svg_only` 降级并在 `result.json` 的 `uncertainty` 如实披露。
- 脚本：`scripts/{stat_math,step_ingest,step_pipeline,svg_charts,verify_pipeline,self_test}.py`
- 参考与验证：`references/`、`templates/`、`examples/`、`tests/`（全部为离线合成/仿真验证，非官方成绩）
