# 图表选型指南与防误导检查（v2 双/多后端）

| 分析意图 | 推荐图型 | 默认输出 | 必须披露的元信息 |
|---|---|---|---|
| 单变量分布、偏度与离群点 | 直方图 | `figures/hist_<col>.{png,pdf,svg}` | `n`、`mean`、`median`、`SD`、箱数 |
| 分组连续变量分布对比 | 分组箱线图 | `figures/box_<val>_by_<grp>.{png,pdf,svg}` | 各组 `n`、箱体=`Q1–Q3`、中线=`median`、须线=`1.5*IQR`、离群点 |
| 双连续变量线性/非线性关系 | 散点图 + OLS 趋势线 | `figures/scatter_<y>_vs_<x>.{png,pdf,svg}` | `n`、Pearson `r`、Spearman `rho`、`R^2` |
| 多变量共变与共线性排查 | 相关性热力图 | `figures/correlation_heatmap.{png,pdf,svg}` | 变量数 `k`、色标方向（蓝 `+1`/白 `0`/红 `-1`） |

## 渲染后端降级策略
1. **`matplotlib`（优先）**：`Agg` 无头模式原生输出 300dpi PNG + 矢量 PDF + SVG，自动按安装字体回退 CJK 中文字体并关闭 `unicode_minus`。
2. **`cairosvg` / `rsvg-convert`**：先由纯标准库渲染矢量 SVG，再转换输出 PNG + PDF。
3. **`PIL`（Pillow）**：原生绘制高清 2x PNG + PDF 并并行保留矢量 SVG。
4. **`svg_only`（零依赖保底）**：输出高质量矢量 SVG，并在 `chart_recommendations.json` 与 `result.json` 的 `uncertainty` 诚实记录 `png_pdf_renderer_unavailable_svg_only_generated`。

## 防误导自查
- 严禁用仅展示均值柱状图掩盖偏态或双峰分布（优先用箱线图）。
- 散点图若发生抽稀（`>1500` 点），相关系数与趋势线仍基于全部有效样本计算。
- 所有 PNG/PDF/SVG 均由 `verify_pipeline.py` 核验文件存在、非空与魔数（`\x89PNG\r\n\x1a\n`、`%PDF-`、`<svg`...`</svg>`）。
