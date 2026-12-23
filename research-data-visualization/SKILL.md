---
name: research-data-visualization
description: "科研数据可视化：支持 CSV/TSV/JSON（UTF-8/UTF-16/GB18030）与只读 SQLite 数据库。提供 --auto 一键直跑与分步声明式流程，自动完成数据口径探查、统计驱动图表选型与反模式拦截、色盲/灰度 ΔE 审计、期刊栏宽与最小印刷字号检查、双后端出图（matplotlib 300dpi PNG/Type42 PDF/SVG 或纯标准库 SVG 兜底）、中英文图注、独立复跑脚本及源数据零误差闭环对账。"
---

# 科研数据可视化（`research-data-visualization` v2）

将真实科研表格或 SQLite 数据库转化为**可投稿、可复跑、逐元素可回查源数据**的多面板图件（A/B/C/D）、图注、统计溯源与独立核验报告。核心脚本为**纯 Python 3 标准库（零强制第三方依赖）**。

## 绝对红线与预算

- **预算**：`64` 次请求 / `900` 秒 / `16384` tokens；优先执行 `--auto` 在 1–2 次工具调用内拿到完整闭环产物，再视题目要求微调 `viz_spec.json`。
- **只读与诚实**：绝不修改 `/input/`；SQLite 强制 `?mode=ro` 且仅放行单条 `SELECT`/`WITH`；缺失/`ND`/`<LOD`/哨兵值（`-999`）/异常值如实披露，严禁静默插补或删点；严禁编造数据、单位、基准分数或软件状态。
- **可视化硬规**：柱状图基线必须为 `0`；禁用 `jet`/`rainbow`/`hsv`；误差棒须明示 `SD`/`SE`/`CI95`/`IQR`；显著性须含检验方法、多重校正（BH-FDR）、精确 `p`/`q` 与样本量 `n`；极小样本（`n < 10`）须叠加个体散点；对数轴含 `<= 0` 值须拒绘或改线性；所有报告数字由脚本从源数据派生并通过 `verify_viz.py` 对账。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 优先流程：`--auto` 一键闭环直跑（推荐）

先阅读 `/input/case.json` 与 `/input/task.md` 确认科学问题、`case_id`、`output_contract` 与期刊/单位要求，然后直接执行：

```bash
python3 -B "$SKILL_DIR/scripts/render_viz.py" --auto \
  --input-dir /input \
  --work-dir /app/work \
  --out-dir /app/output
```

`--auto` 自动完成全部 5 步并写入 `/app/output/`：
1. 只读探查 `/input`（自动探测 **UTF-8/UTF-8-SIG/UTF-16 LE/BE/GB18030** 与损坏字符，枚举 SQLite 表），**立即落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`**；
2. 结合题面提示与统计特征自动选型（按 `|Pearson r|` 筛选最强回归对、按 **ANOVA F 值**筛选最具区分度分组指标、精选相关矩阵列、自动补充 `rejected_alternatives` 反模式拒选理由与列名显式单位）；
3. 双后端渲染：有 `matplotlib` 时按期刊物理栏宽导出 `PNG`（≥300 dpi）、`PDF`（Type 42 嵌入字体）与 `SVG`；无 `matplotlib` 时无缝启用纯标准库矢量 `SVG`（自动按期刊物理栏宽保障最小印刷字号 `pt`）；
4. 输出 `viz_spec.json`、`viz_spec_applied.json`、`plot_data_trace.json`（含两两 Welch t + BH-FDR）、`captions.{md,json}`、`viz_report.{md,json}`、`reproduce_plot.py`、`run_manifest.json` 并填充完整 `result.json`；
5. 自动调用 `verify_viz.py` 执行独立复算对账并生成 `verification_report.json`（检查输入 SHA256、输出哈希、SVG 完整性与最小印刷字号、PNG DPI/PDF 字体、源数据统计量与 `q_fdr` 重算、反模式守卫、编码告警披露、图注与报告一致性、`output_contract` 合规）。

可选覆盖参数：`--journal nature|science|cell|pnas|acs|ieee|cn_core|report`、`--layout single|medium|double`、`--palette okabe_ito|tol_bright|tol_muted`、`--error-bar ci95|sd|se|iqr`。

## 定制精修流程（当题目指定特定 SQL 查询、字段、对数轴或双表出图时）

```bash
# 1. 只读探查并初始化 partial 骨架
python3 -B "$SKILL_DIR/scripts/inspect_data.py" --input-dir /input --out /app/work/inspection_report.json --init-result /app/output/result.json
# 2. 生成声明式规格并按任务编辑 /app/work/viz_spec.json（units/sql/panels/title），然后校验
python3 -B "$SKILL_DIR/scripts/plan_viz.py" --inspection /app/work/inspection_report.json --out /app/work/viz_spec.json --journal nature
python3 -B "$SKILL_DIR/scripts/plan_viz.py" --validate /app/work/viz_spec.json
# 3. 渲染与独立复算核验（必须看到 overall_passed=True）
python3 -B "$SKILL_DIR/scripts/render_viz.py" --spec /app/work/viz_spec.json --out-dir /app/output
python3 -B "$SKILL_DIR/scripts/verify_viz.py" --out-dir /app/output --case-json /input/case.json --result-json /app/output/result.json --out /app/output/verification_report.json
```

> 若环境缺失 `matplotlib`，必须在 `result.json.uncertainty` 与最终汇报中诚实注明仅导出矢量 SVG，并保留可复跑 `reproduce_plot.py`。若题目包含多表/PDF 附件，须用实际工具读取原文并在 `result.json` 补充口径与局限。

## 资源索引

- 脚本：`scripts/viz_common.py`（编码/SQLite/统计/CVD色差/字体与字号审计）、`scripts/inspect_data.py`、`scripts/plan_viz.py`、`scripts/render_viz.py`（含 `--auto`）、`scripts/verify_viz.py`、`scripts/self_test.py`
- 规范：`references/{chart_selection_matrix,viz_spec_schema,edge_cases,output_contract_checklist}.md`、`references/{palettes,journal_specs}.json`
- 模板与示例：`templates/{viz_spec_template.json,caption_template.md}`、`examples/`（合成最小示例，非正式测试案例）
