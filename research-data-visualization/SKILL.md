---
name: research-data-visualization
description: "科研数据可视化：面向 CSV/TSV/JSON 与 SQLite 科研数据集，按数据口径与任务目标完成只读探查与异常披露、规则驱动图表选型与反模式拦截、定量色盲/灰度配色审计、期刊栏宽与导出规格适配、双后端出图（matplotlib 发表级 PNG/PDF/SVG 与纯标准库 SVG 兜底）、自解释中英文图注生成、独立复跑代码及源数据到图件的闭环对账核验。"
---

# 科研数据可视化（`research-data-visualization`）

本 Skill 用于将真实科研数据（表格文件或 SQLite 数据库）转化为**可投稿、可复跑、可逐元素回查源数据**的图表、图注、统计溯源账本与独立绘图代码，覆盖**图表选择、视觉编码、标注与图注、可读性审计、发表级导出**五大环节。

## 适用边界与红线

**适用**：CSV/TSV/JSON 表格（含中文列名、宽/长表、缺失/混合类型、日期时间）与 SQLite 数据库（`.db`/`.sqlite`/`.sqlite3`）的科研探索与发表级统计图表制作（散点回归、箱线/小提琴/抖动分布、直方图与核密度、分组柱/点图与误差棒、折线/时间序列、相关系数热图、多面板组合图 A/B/C/D）。  
**不适用**：实验设计、新统计方法研发、论文正文撰写、非科学性图像艺术美化。

**绝对红线（违反即严重失分）**：
1. **绝不修改或覆盖 `/input/` 原文件**：所有 SQLite 连接必须使用只读模式（拒绝一切写/DDL 语句）；中间文件放 `/app/work/`，最终产物写入 `/app/output/`。
2. **绝不依据标签或猜测编造数据/基准分数/软件状态**：必须先读取真实文件/数据库表结构与真实记录；缺失值、哨兵值（`-999`）、`ND`/`<LOD`、重复行、异常值必须如实披露，严禁静默删点或均值插补。
3. **绝不交付“只有文字建议没有实际图件”的结果**：每个案例必须产出真实可打开的图文件（SVG，及环境允许时的 300+ dpi PNG / Type 42 PDF）、独立绘图代码 `reproduce_plot.py`、自解释图注与 `plot_data_trace.json`。
4. **绝不出现视觉误导与无依据标注**：柱状图基线必须从 0 开始；误差线必须写清是 `SD`、`SE`、`CI95` 还是 `IQR`；显著性标记必须附检验方法、校正方式、精确 `p` 值与样本量 `n`；禁止默认使用 `jet`/彩虹色标；极小样本（`n < 10`）须叠加/改用个体数据点。
5. **绝不手写图表统计数字**：`plot_data_trace.json`、`captions.{md,json}` 与 `viz_report.{md,json}` 中的所有数值必须由脚本从源数据程序化派生，并经 `scripts/verify_viz.py` 独立重算对账通过。

## 预算与动态路径约定

- 评测预算：`64` 次模型请求、`900` 秒、单次响应 `16384` tokens（含思考）。建议节奏：探查与初始化 1–2 次 → 规划与审查 1–2 次 → 渲染与溯源 1–2 次 → 核验与终检 1–2 次，**第一阶段即刻保存诚实的 `partial` `result.json` 骨架**，随后逐步完善。
- 本 Skill 全部核心脚本均为**纯 Python 3 标准库实现（零强制第三方依赖）**；运行前先动态探测 Skill 目录：
  ```bash
  SKILL_DIR="/skills/weekly-skill"
  for d in /skills/weekly-skill /app/submission .; do
    if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
  done
  ```
  Windows PowerShell 等价探测：
  ```powershell
  $SKILL_DIR = @("/skills/weekly-skill", "/app/submission", ".") | Where-Object { Test-Path "$_/scripts" } | Select-Object -First 1
  ```

## 标准四阶段工作流

### 阶段 1：只读数据探查与 `partial` 骨架初始化

1. 完整阅读 `/input/case.json` 与 `/input/task.md`，确认：
   - 原始 `case_id` 与 `output_contract` 的**全部返回字段**；
   - 任务要求表达的科学问题、目标受众/期刊栏宽、图型/导出格式要求；
   - 实际输入文件（CSV/TSV/JSON、SQLite `.db`/`.sqlite`/`.sqlite3`、PDF/数据字典等）。
2. 运行只读探查脚本生成数据画像、SHA256 基线、候选图型推荐，并尽早写入诚实的 `partial` `result.json` 骨架：
   ```bash
   python3 -B "$SKILL_DIR/scripts/inspect_data.py" \
     --input-dir /input \
     --out /app/work/inspection_report.json \
     --init-result /app/output/result.json
   ```
   若存在 PDF/Excel 等非纯文本附件，`inspect_data.py` 会记录其 SHA256 并提示当前环境可用解析工具；必须实际读取原文后补充口径说明。

### 阶段 2：声明式可视化规划与规范审计（`viz_spec.json`）

参照 `references/chart_selection_matrix.md`、`references/viz_spec_schema.md`、`references/journal_specs.json`、`references/palettes.json` 与 `templates/viz_spec_template.json`，生成并校验声明式规格文件 `/app/work/viz_spec.json`：

```bash
python3 -B "$SKILL_DIR/scripts/plan_viz.py" \
  --inspection /app/work/inspection_report.json \
  --out /app/work/viz_spec.json \
  --journal nature \
  --palette okabe_ito \
  --error-bar ci95
```

- 按任务要求编辑/补充 `/app/work/viz_spec.json`（指定要读取的数据文件或 SQLite 表与只读 SQL 查询、面板列表 `panels`、精确轴标签与单位 `x_unit`/`y_unit`、误差棒定义、统计检验、期刊栏宽规格、目标格式 `formats`、以及明确不推荐的图型及理由 `rejected_alternatives`）。
- 遇到缺失值、哨兵值、极小样本、高基数类别、对数轴含 0/负值、中文字体缺失或无 `matplotlib` 环境等情况，按 `references/edge_cases.md` 处置。
- 用 `--validate /app/work/viz_spec.json` 复核反模式告警与配色色盲/灰度 ΔE 审计结果。

### 阶段 3：双后端渲染、图注与溯源生成

运行渲染引擎：
```bash
python3 -B "$SKILL_DIR/scripts/render_viz.py" \
  --spec /app/work/viz_spec.json \
  --out-dir /app/output
```

自动产出：
- 真实矢量/位图图件：`figures/<fig_id>.svg`（始终生成）；若环境已安装 `matplotlib`，同时导出 `figures/<fig_id>.png`（≥300 dpi，精确匹配期刊栏宽）与 `figures/<fig_id>.pdf`（`pdf.fonttype=42`）；
- `reproduce_plot.py`：独立可复跑绘图脚本（含环境探测与字体回退）；
- `plot_data_trace.json`：每个面板每个视觉元素与源数据行/SQL 查询及重算统计量（`n`、缺失数、均值、SD、SE、CI95、中位数、IQR、异常值索引、回归方程/R²、相关系数 `r`/`ρ`、检验统计量与 `p` 值）的一一对应账本；
- `captions.md` 与 `captions.json`：可独立于正文读懂的中英文发表级图注；
- `viz_report.json` 与 `viz_report.md`：数据口径、图表选型理由与拒选理由、配色色盲/灰度审计、导出规格检查、异常与不确定性清单；
- `run_manifest.json`：输入/输出 SHA256、Python/库版本、后端类型、复跑命令。

随后更新 `/app/output/result.json`，严格保留原始 `case_id` 与全部 `output_contract` 字段，填入诚实 `status`（`completed` / `completed_with_warnings` / `partial` / `failed`）、`sources`（含 SHA256）、`uncertainty`（含未解决局限，例如环境缺少 `matplotlib` 仅导出 SVG 或原始数据单位缺失）、`change_records` 与产物清单。

### 阶段 4：独立复算对账与终检交付

运行独立核验脚本（必须确认 `overall_passed: true`）：
```bash
python3 -B "$SKILL_DIR/scripts/verify_viz.py" \
  --out-dir /app/output \
  --case-json /input/case.json \
  --result-json /app/output/result.json \
  --out /app/output/verification_report.json
```

核验内容涵盖：输入文件 SHA256 不可变性、输出产物哈希、**独立重读源数据/SQLite 复算关键统计量并与 `plot_data_trace.json` 比对**、SVG 文本/字号/结构校验、PNG DPI 与 PDF 字体嵌入检查、调色板色盲模拟与灰度亮度差复核、图注要素完整性、`viz_report.md` 与 `viz_report.json` 数字一致性、以及 `result.json` 对 `output_contract` 的覆盖度。若任意项失败，必须修正规格或代码并重跑，禁止绕过核验。最后逐项对照 `references/output_contract_checklist.md` 完成汇报。

## 本地资源清单

- `scripts/viz_common.py`：共享纯标准库引擎（安全读取 CSV/TSV/JSON/SQLite、精确统计检验、色盲模拟与 ΔE 审计）
- `scripts/inspect_data.py`：只读前置探查与 `partial` `result.json` 初始化
- `scripts/plan_viz.py`：声明式 `viz_spec.json` 生成、反模式审查、期刊规格与配色审计
- `scripts/render_viz.py`：双后端渲染引擎（`matplotlib` + 纯标准库矢量 SVG 兜底）及图注/溯源/复跑脚本生成
- `scripts/verify_viz.py`：独立复算对账、格式/DPI/字体与契约核验
- `scripts/self_test.py`：离线合成回归自测（含负向篡改拦截）
- `references/`：`chart_selection_matrix.md`、`palettes.json`、`journal_specs.json`、`viz_spec_schema.md`、`edge_cases.md`、`output_contract_checklist.md`
- `templates/`：`viz_spec_template.json`、`caption_template.md`
- `examples/`：最小调用示例（明确标注为示例，非正式测试案例）
