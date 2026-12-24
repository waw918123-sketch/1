---
name: research-data-visualization
description: "科研数据可视化（v3）：严防空单元格与真实零混淆（CSV/TSV/JSON/SQLite 全链路分离 true_zero 与缺失/ND/哨兵/NULL），拒绝模糊盲猜与隐式 pooled OLS；支持 inspect 探查决策、--auto 一键闭环与声明式 viz_spec 精修，提供 Welch t / ANOVA / tie-corrected Kruskal-Wallis / Dunn+Holm / BH-FDR、色盲灰度 ΔE 审计、期刊栏宽与最小印刷字号保障、双后端出图及零误差源数据复算核验。"
---

# 科研数据可视化（`research-data-visualization` v3）

将真实科研表格或只读 SQLite 数据库转化为**可投稿、可复跑、逐元素可回查源数据**的图表、中英文图注、统计溯源与独立核验报告。全部核心脚本均为**纯 Python 3 标准库（零强制第三方依赖）**。

## 绝对红线

1. **只读与诚实**：绝不修改 `/input/`；SQLite 强制 `?mode=ro` 且仅放行单条 `SELECT`/`WITH`；严禁虚构数据、单位或基准分数。
2. **严防“空 vs 零”混淆**：空串/`NA`/`null`/`NULL`/`ND`/`#N/A` 绝不转成 `0` 或混入分母/回归/假分组 `"None"`；真实 `0`/`0.0` 受硬保护，绝不误判为缺失（即便误传入 `missing_tokens`）。全缺失分组必须显式记录，不得静默消失。
3. **禁止盲猜与误导**：散点默认只画原始点（`regression_mode: "none"`），显式指定才叠加 `pooled`/`per_group`/`both` OLS，自由度不足禁画置信带；柱状图基线必须为 `0`；禁用 `jet`/`rainbow`/`hsv`；误差棒必写 `SD`/`SE`/`CI95`/`IQR`；极小样本（`n < 10`）须叠加个体散点；对数轴含 `<= 0` 拒绘。
4. **先核对口径**：报告/图注所有数字由脚本派生并经 `verify_viz.py` 独立复算通过；`result.json` 必须保留原始 `case_id` 并覆盖全部 `output_contract` 字段。

## 动态路径探测与预算

预算：`64` 次请求 / `900` 秒 / `16384` tokens。先探查再决策，尽早落盘诚实的 `partial` `result.json`。

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 调用决策树

### 第 1 步：先读题面并只读探查（必做）
完整阅读 `/input/task.md` 与 `/input/case.json`，运行只读探查并初始化诚实 `partial` `result.json`：

```bash
python3 -B "$SKILL_DIR/scripts/inspect_data.py" \
  --input-dir /input --out /app/work/inspection_report.json --init-result /app/output/result.json
```

### 第 2 步：按口径是否明确选择执行路径
- **路径 A — 口径清晰（单主表、无 `ambiguities`、无定制 SQL/宽转长要求）**：一键闭环直跑
  ```bash
  python3 -B "$SKILL_DIR/scripts/render_viz.py" --auto \
    --input-dir /input --work-dir /app/work --out-dir /app/output
  ```
- **路径 B — 存在歧义或定制需求（多表/多候选目标/多分组/宽表需 `wide_to_long`/要求特定 `regression_mode` 或检验）**：
  显式编辑 `/app/work/viz_spec.json`（确认 `table`/`sql`、`x`/`y`/`hue`、显式单位、`regression_mode: none|pooled|per_group|both`、期刊/栏宽/误差棒），并把未解歧义写入 `result.json.uncertainty`：
  ```bash
  python3 -B "$SKILL_DIR/scripts/plan_viz.py" --inspection /app/work/inspection_report.json --out /app/work/viz_spec.json
  python3 -B "$SKILL_DIR/scripts/plan_viz.py" --validate /app/work/viz_spec.json
  python3 -B "$SKILL_DIR/scripts/render_viz.py" --spec /app/work/viz_spec.json --out-dir /app/output
  ```

### 第 3 步：独立复算核验（必过 `overall_passed=True`）

```bash
python3 -B "$SKILL_DIR/scripts/verify_viz.py" \
  --out-dir /app/output --case-json /input/case.json \
  --result-json /app/output/result.json --out /app/output/verification_report.json
```

校验项：输入 SHA256 不可变、输出哈希、SVG 完整性与物理最小印刷字号、PNG 300+ dpi / PDF 字体、源数据重算统计量（含 `true_zero_count`、全缺失组、`regression_by_group`、`kruskal_wallis`、`q_fdr`/`p_holm`）、反模式守卫、编码告警披露、图注/报告一致性及 `output_contract` 合规。

> 无 `matplotlib` 时自动回退纯标准库矢量 SVG 导出，并在 `result.json.uncertainty` 诚实标注未生成 PNG/PDF（保留 `reproduce_plot.py` 供复跑）。

## 资源索引

- `scripts/{viz_common,inspect_data,plan_viz,render_viz,verify_viz,self_test}.py`
- `references/{chart_selection_matrix,viz_spec_schema,edge_cases,output_contract_checklist}.md`、`references/{palettes,journal_specs}.json`
- `templates/{viz_spec_template.json,caption_template.md}`、`examples/`（合成最小示例，非正式测试案例）
