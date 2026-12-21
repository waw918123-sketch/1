# `viz_spec.json` 声明式规格说明书

`viz_spec.json` 将**图表规划**与**渲染执行**彻底解耦，确保同一份科研数据可以一键复跑并逐字段审计。

## 顶层字段

| 字段 | 必填 | 说明 |
| :--- | :---: | :--- |
| `schema_version` | 是 | 固定 `"1.0"` |
| `figure_id` | 是 | 图件唯一 ID，输出文件名取 `<figure_id>.{svg,png,pdf}` |
| `title` | 是 | 科研图标题 |
| `source` | 是 | 数据源配置：`path`（文件路径）、`format`（`auto`/`csv`/`tsv`/`json`/`sqlite`）、`table`（SQLite 表名）、`sql`（可选只读 `SELECT` 查询）、`expected_sha256`、`missing_tokens`、`units` |
| `journal` | 是 | `references/journal_specs.json` 中的期刊预设键名（如 `nature`、`science`、`cell`、`pnas`、`acs`、`ieee`、`cn_core`、`report`） |
| `column_layout` | 是 | `"single"` / `"medium"` / `"double"` |
| `palette` | 是 | 分类色板（`okabe_ito`、`tol_bright`、`tol_muted`），严禁 `jet`/`rainbow`/`hsv` |
| `diverging_palette` | 否 | 发散色板（默认 `rdbu_cvd`） |
| `sequential_palette` | 否 | 顺序色板（默认 `viridis`） |
| `formats` | 是 | 目标导出格式列表，如 `["svg", "png", "pdf"]` |
| `dpi` | 是 | 位图目标分辨率，默认 `300`（不得低于期刊要求） |
| `panel_labels` | 否 | 是否绘制 A/B/C/D 面板编号（多面板自动建议开启） |
| `statistical_notes` | 是 | `error_bar`（`ci95`/`sd`/`se`/`iqr`/`none`）、`multiple_testing`（如 `bh_fdr`）、`alpha_level`（默认 `0.05`） |
| `panels` | 是 | 面板数组（1–6 个面板推荐），见下表 |

## 支持的面板图型（`panels[].chart_type`）

1. `scatter_regression`：连续 × 连续散点 + OLS 线性拟合线 + 95% 置信带 + Pearson `r` / Spearman `ρ` / `R²` / `p` 值（支持 `hue` 分组颜色+形状双编码）
2. `box_jitter`：分组连续分布箱线图 + 个体抖动散点（`n < 10` 时自动突出全部个体点）+ Welch t-test / ANOVA 统计摘要
3. `histogram`：单连续变量分布直方图（Freedman-Diaconis / Sturges 自适应分箱）+ 核密度曲线 + 均值/中位数参考线 + `IQR` 异常提示
4. `summary_bar`：分组柱状图（**基线强制为 0**）+ 显式误差棒（`ci95`/`sd`/`se`/`iqr`）+ 精确 `n` 标注
5. `line_trend`：有序/时间序列折线 + 节点标记 + 分组或误差带
6. `corr_heatmap`：多变量相关系数矩阵（`columns`: 数值列名数组），采用 `rdbu_cvd` 发散色标，单元格标注精确 `r` 与色标范围 `[-1, +1]`

## 面板字段

- `panel_id`：如 `"A"`、`"B"`、`"C"`、`"D"`
- `chart_type`：上述 6 种图型之一
- `title`：面板标题（简洁表述科学发现或变量关系）
- `x`, `y`, `hue`：源数据/SQL 查询中的真实列名
- `columns`：仅 `corr_heatmap` 使用，指定参与相关矩阵的数值列名列表
- `x_label`, `y_label`, `x_unit`, `y_unit`：坐标轴标目与物理单位
- `x_scale`, `y_scale`：`"linear"` 或 `"log"`（`log` 遇 `≤ 0` 值会被拒绝或报错）
- `y_baseline`：`summary_bar` 默认且必须为 `0`
- `error_bar`：可覆盖顶层 `statistical_notes.error_bar`
- `rationale`：选择该图型的依据
- `rejected_alternatives`：不推荐图型及理由列表 `[{"chart_type": "...", "reason": "..."}]`
