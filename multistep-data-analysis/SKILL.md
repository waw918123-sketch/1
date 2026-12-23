---
name: multistep-data-analysis
description: "科研多步骤数据分析 Skill v2：面向 CSV/TSV/TXT（含 UTF-16/GBK/BOM）与多表 SQLite 数据库，提供 --auto 一键编排、字段角色智能识别（防类别编码/ID 误算）、零静默删行清洗、SQLite 只读审计、参数/非参数统计与前提检验、双后端 PNG+PDF+SVG 图表导出、同源报告回填与独立复算核验。"
---

# 科研多步骤数据分析（`multistep-data-analysis` v2）

用最少模型请求数把科研表格或 SQLite 数据库推进到**可复跑、可复算、带真实 PNG/PDF/SVG 图表预览**的完整报告。核心原则：**先跑 `--auto` 一次性拿到经核验的完整基线产物，再按具体 `task.md` 补充定制 SQL 查询、多表联查和深度解读。**

## 预算与动态 `SKILL_DIR`

评测预算：`64` 次请求 / `900s` / `16384` tokens。执行前先定位 Skill 目录（核心全纯 Python 3 标准库；检测到 `matplotlib` / `cairosvg` / `rsvg-convert` / `PIL` 自动导出 PNG+PDF）：
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 绝对红线
1. **绝不修改 `/input/` 原文件或对 SQLite 执行写操作**（强制 `mode=ro` + `PRAGMA query_only=ON` + 语句白名单拦截写/DDL/多语句）。
2. **绝不静默删行或填补缺失**：严格区分 `missing` / `ND` / `<LOD` / `-999` / 删失值与真值 `0`；异常值默认 `flag_and_keep`。
3. **绝不把 ID 或低基数整数类别编码当连续变量乱算**：角色推断自动排除序号/ID/整数标签列；若自动推断有误，立即改 `pipeline_spec.json` 重跑。
4. **绝不跳过检验前提或手写报告数字**：并行输出正态性（JB）、方差齐性（Levene）、参数+非参数检验、效应量及 BH-FDR/Holm；报告关键数字 100% 由 JSON 同源回填并经独立复算。
5. **绝不伪造数据、图表预览或基准分数**：缺少 PNG/PDF 渲染器时仅输出 SVG，并在 `result.json` 的 `uncertainty` 如实标注限制。

## 推荐三步工作流（省预算优先）

### 1. 一键 `--auto` 全链路基线（建议首轮执行）
先快速阅读 `/input/case.json` 与 `/input/task.md` 确认目标与特殊约束，然后一条命令完成探查（含 UTF-16/BOM/多表 SQLite）、骨架初始化、清洗、只读 SQL 盘点、统计+前提校验、PNG+PDF+SVG 出图、报告回填、`result.json` 组装与独立复算核验：
```bash
python3 "$SKILL_DIR/scripts/step_pipeline.py" --auto --input-dir /input --out-dir /app/output
```
执行后产出：`cleaned_data.csv`、`cleaning_report.json`、`multi_table_summary.json`、`sql_audit.json`、`stats_summary.json`、`chart_recommendations.json`、`figures/*.{png,pdf,svg}`、`report_claims_index.json`、`analysis_report.md`、`pipeline_spec_applied.json`、`step_ledger.jsonl`、`run_manifest.json`、`verification_report.json` 与保留原始 `case_id` 及全部 `output_contract` 字段的 `result.json`。

### 2. 按 `task.md` 定制补充（仅在需要时）
检查 `/app/output/pipeline_spec_applied.json` 与 `verification_report.json`：
- 若任务要求**特定 SQL 查询、跨表 `JOIN`、指定分组/目标列或字段映射**，复制编辑 `/app/work/custom_spec.json` 后重跑：
  ```bash
  python3 "$SKILL_DIR/scripts/step_pipeline.py" --spec /app/work/custom_spec.json --out-dir /app/output
  ```
- 若 `case.json` 含额外任务字段或 `task.md` 要求文字深度解读/方法论证，基于真实 JSON 证据补充到 `/app/output/result.json`（不覆盖或篡改原始 `case_id` 与结构化指标）。
- 若存在其他未选为主表的 CSV 或 SQLite 子表，可分别为其建子目录并补充独立汇总至最终报告。

### 3. 终检独立核验
每次改动 `pipeline_spec.json` 或 `result.json` 后，务必重新执行独立核验并确认 `overall_passed=True`：
```bash
python3 "$SKILL_DIR/scripts/verify_pipeline.py" \
  --out-dir /app/output --case-json /input/case.json --result-json /app/output/result.json
```
核验项含：输入 SHA256 不可变、输出哈希、行守恒、从原始数据独立重算 `n/mean/median/sd`、报告数字一致性、无 NaN/Inf、SVG/PNG/PDF 魔数、`step_ledger` 完整性、`case_id` 与 `output_contract` 全键齐全。

## 异常处置速查
- **空表 / 单样本 / 零方差**：自动输出合法报告与 `null` 指标并记录警告，不除零崩溃。
- **编码乱码 / UTF-16 / GBK**：`step_ingest.py` 自动探测 BOM 与无 BOM UTF-16 字节模式，严禁静默丢字节。
- **SQLite 损坏 / 缺表 / 非只读语句**：只读拦截并记录至 `sql_audit.json` 的 `blocked_queries`/`failed_queries`，`status` 诚实标 `partial`。
- **缺 matplotlib**：自动按 `cairosvg` → `rsvg-convert` → `PIL`（导出 PNG+PDF+SVG）→ `svg_only` 降级并披露。

## 资源索引
- 脚本：`scripts/{step_ingest.py,step_pipeline.py,stat_math.py,svg_charts.py,verify_pipeline.py,self_test.py}`
- 文档：`references/{pipeline_spec_schema.md,statistical_decision_rules.md,chart_selection_guide.md,edge_cases_and_recovery.md,output_contract_checklist.md}`
- 模板与示例：`templates/`、`examples/`（明确为合成示例，非正式测试案例）
