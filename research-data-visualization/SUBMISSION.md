# SUBMISSION — 科研数据可视化（`challenge-9562cc8d`，v3）

## 好任务

科研数据可视化不是“画张好看的图”，而是一条从原始表/SQLite 到可投稿图件的完整证据链：严格分离**空单元格/缺失/`ND`/`NULL` 与真实零 `0`/`0.0`**、核验统计前提与自由度、拒绝盲猜与误导性默认拟合、提供独立可读图注与反模式拒选理由、审计色盲/灰度 ΔE 与期刊印刷字号下限，并支持他人逐元素重算对账。

## 好作品

- **极简高密度入口**（`SKILL.md`）：明确三步决策树（先 `inspect_data.py` 核对 `task.md` 与数据字典 → 口径清晰时 `--auto` 一键闭环，存在歧义时显式编写 `viz_spec.json` 并披露 `uncertainty` → `verify_viz.py` 独立复算必过 `overall_passed=True`）。
- **核心能力（纯 Python 3 标准库，零强制第三方依赖）**：
  - **“空 vs 零”全链路硬保护**：扩展缺失词表（含 `#N/A`/`#DIV/0!`/`BDL`/`LOD`/`空白` 等）；即使自定义 `missing_tokens` 误含 `"0"` 也保护真实 `0`/`0.0` 不被吞没；SQLite `NULL`/JSON `null` 绝不被转成字符串假分组 `"None"`；全缺失分组显式记录在 `empty_groups_with_only_missing`；相关矩阵显式区分 `complete_case_n`、`total_rows` 与 `matrix_n`；所有面板的 `true_zero_count` 与缺失细分同步写入 `plot_data_trace.json`、`captions` 和 `viz_report.md`。
  - **禁止隐式误导拟合**：散点默认仅画原始点（`regression_mode: "none"`），显式指定才叠加 `pooled`/`per_group`/`both` OLS，并分别输出每组 `n / r / slope / intercept / R²`；自由度不足（`n < 3`）或零方差时禁止绘制置信带并标明 `undefined`。
  - **参数 + 非参数统计与多重校正**：Welch t / One-way ANOVA / tie-corrected Kruskal-Wallis H 检验，及 Welch/Dunn 事后两两检验 + Holm-Bonferroni / BH-FDR 校正。
  - **编码、无损宽转长与印刷可读性**：支持 UTF-32/UTF-16(LE/BE)/UTF-8(-SIG)/GB18030 与损坏字符披露、`wide_to_long()` 无损转长表、`probe_fonts()` 中文字体探测、色盲/灰度 ΔE 审计与 SVG 物理最小印刷字号保障。
  - **双后端稳健导出**：具备 `matplotlib` 时按期刊物理栏宽输出 ≥300 dpi PNG、Type 42 PDF 与 SVG；缺失时无缝回退纯标准库矢量 SVG 并诚实披露局限。

## 好效果

- 历史版本演进：#174039（v1）71.0% → #178606（v2）78.33%（+7.33）；v3 针对“空 vs 零”全链路漏洞、默认 pooled OLS 误导风险、SQLite `NULL` 假分组、非参数检验/Holm 校正与歧义披露做精准外科手术修复。本文档不虚构任何未运行的官方基准分数，v3 实际得分以平台 Harbor 评测结果为准。
- 离线回归（`python -B scripts/self_test.py`）：覆盖“空 vs 零”硬保护、`wide_to_long`、KW/Dunn+Holm/OLS 自由度护栏、SQLite 只读含全缺失组与 `NULL` 分组、Concrete(1030) 与 Iris(150 UTF-16) `--auto` 闭环及负向篡改拦截。
