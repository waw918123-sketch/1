# 科研绘图｜系列图的素材与风格统一（`figure-series-style-unification` v3）

## 好任务

本 Skill 面向“G01｜系列图的素材与风格统一”任务，解决论文、汇报与技术报告中多张配套科研插图的典型痛点：同类对象画法各异、RGB 粗暴提色与近邻映射导致色相塌缩或明暗反转、字号/描边/留白/素材视觉重量漂移、生图重绘误删节点或改写单位（`μM` vs `mM`），以及新增/替换单图时破坏既有规范。

- **适用对象与场景**：包含多张结构化科研流程图、机制示意图、既有散乱 SVG 归一化重写，或持续增补（`--extend`）/替换（`--replace`）图稿的科研系列图任务；支持中英文混排标签与常见物理单位（`μM`、`mM`、`kDa`、`mL/min`、`°C`、`n = 8`、`n = 12`）。
- **典型输入**：只读 `/input`（支持乱序子目录自动递归发现）下的案例 JSON、说明文档、参考风格图、已有 SVG/PNG 系列图、可用 SVG/位图素材及可选 `style_rules`。
- **期望产出**：锁定 `rules_sha256` 的 `style_config.json`（含 `palette_diagnostics` 与 `source_color_remap`）、`asset_mapping.json`、`prompts_pack.{json,md}`、真实内联素材/归一化 SVG、可选 PNG 预览、`palette_swatch.png`、`series_contact_sheet.png`、含 5 维 `style_consistency_score` 与离群修复诊断的 `style_audit.{json,md}`、`raster_audit.json`、`verification_report.json` 及满足 `output_contract` 的 `result.json`。
- **明确不处理的情况**：不创造或篡改实验数据；不修改 `/input`；不把无结构依据的手绘照片伪造为精确节点图；缺素材、缺原生 SVG 栅格化器或无 `PIL` 时诚实记录 `uncertainty` 与 `degradations`。

## 好作品

v3 沿用“**纯 Python 3 标准库核心（零强制第三方依赖）+ 可选 `PIL`/`matplotlib`/`cairosvg`/`rsvg-convert`/`inkscape` 增强**”架构，在 v1（`68.75`）与 v2（`74.50`）基础上完成四大核心算法升级与防误杀收敛：

- **感知色彩科学 + 最优二分匹配（`scripts/series_common.py`）**：
  - 实现纯标准库 `srgb_to_oklab` / `oklab_to_srgb` / `oklab_delta_e`、`srgb_to_cielab`、精确 **Sharma-Wu-Dalal (2005) `delta_e_cie2000`** 及 **Viénot 1999 红/绿色盲模拟 (`deuteranopia`/`protanopia`)**；
  - `ensure_contrast_hex` 在 Oklab 空间固定色相做**二分亮度调整**确保文本/背景 **WCAG >= 4.5:1**；`optimize_palette_cvd` 贪心拉大分类角色色间最小 CVD ΔE2000；
  - `build_series_color_remap` 使用 **CIEDE2000 + 语义亮度层级惩罚 + Kuhn-Munkres (Hungarian) 全局最小代价二分匹配**（杂色数超出角色数时先经确定性 **Oklab K-means++** 聚簇再 1:1 匹配），根治多色塌缩成同一角色色与明暗反转；
  - 扩展 `parse_svg_metrics` 同步采集颜色分布权重、描边计数、正文与标题字号列表、留白占比及内嵌素材渲染面积，并提供 `bhattacharyya_distance`、`sliced_wasserstein_oklab`（12 方向 Fibonacci 球面投影 1D W1）、`shannon_entropy` 与 `coeff_of_variation`。
- **Oklab K-means++ 提色与 5 维一致性评分（`scripts/series_visuals.py`）**：
  - 删除未使用的死代码 `render_figure_png_matplotlib` 并复用公共解析工具；
  - 参考图提色升级为 **确定性 Oklab 加权 K-means++（`k=4..6` 综合加权轮廓系数与惯量拐点自动选 `k`）**，排除近白/近黑/低色度背景噪点，按占比/色度/亮度/CVD 区分度分配语义角色，并自动保障 WCAG >= 4.5:1 与 CVD 最小 ΔE；
  - 新增 **`compute_style_consistency_score` (0–100)**：融合色板分布 Oklab Sliced Wasserstein / Bhattacharyya（0.30）、描边宽度熵与 Jaccard（0.20）、字号变异系数 CV（0.20）、留白占比一致度（0.15）与视觉资产面积归一化偏差（0.15）；精准定位 **`outlier_diagnosis`（最离群图稿 ID + 主偏移维度 + 数值修复建议）**，写入 `style_audit.{json,md}` 指导生图最多 2 轮定向重绘。
- **网格对齐、AABB 避让与等视觉重量归一化（`scripts/render_series_svg.py`）**：
  - 节点布局自动吸附至 `grid_unit`（默认 `8px`，跟随配置支持 `10px`）；
  - `resolve_aabb_collisions` 采用“迭代最小穿透轴贪心分离 + 冲突框最小位移螺旋网格空位搜索 + 网格对齐重校验”，确保边标签胶囊/节点零重叠且不越出画布安全边距；
  - `compute_visual_weight_scale` 实现**等视觉重量面积归一化**（结合 `inspect_png_header` 纯标准库读取 PNG 真实宽高），抑制细长/小图看不清或大图喧宾夺主，并保持原图朝向与 `<text>` 零篡改。
- **消除外部自由 SVG 误杀（`scripts/verify_series.py`）**：
  - 对本工具合成或归一化 SVG（含 `data-rules-sha256` 或 `data-rewrite-mode`）继续硬校全部结构与视觉不变量；
  - 对不含 `data-node-id` / `data-edge-id` / `data-rules-sha256` 的合法外部自由 SVG，仍硬校可见科学文本与物理单位（`μM` vs `mM` 防篡改），但将结构化属性缺失项降为 `info` / `needs_visual_check` 告警，避免误杀；新增 `style_consistency_score` 值域 `[0, 100]` 核验。
- **极简执行卡（`SKILL.md`）与一站式入口（`scripts/series_forge.py`）**：保持 `series_forge.py --auto` 为唯一第一优先入口，明确生图调用 + 结合 `outlier_diagnosis` 最多 2 轮定向重绘闭环，并打印 `score=` 与 `outlier=` 摘要。

## 好效果

以下全部为本机离线环境中**实际执行并通过**的结果（严禁虚构平台评测分数）：

- **历史平台得分记录**：v1 Attempt `#180268` = **`68.75`**；v2 Attempt `#180467` = **`74.50`**（+5.75）；v3 尚未提交平台正式评测。
- **4 项离线定量算法消融 Benchmark（`scripts/self_test.py` 实测）**：
  1. **Oklab/CIEDE2000 + Hungarian 映射 vs 简单 RGB 最近邻（5 个易混淆杂色）**：
     - 参考图提取色板（ENV 1 / ENV 2）：唯一映射角色数 `RGB=3 → Oklab+Hungarian=5`（零塌缩），亮度层级反转数 `RGB=3 → 1`，全色对最小 CVD ΔE2000 `RGB=0.00 → 13.18`；
     - 默认 Okabe-Ito 色板（ENV 3）：唯一映射角色数 `RGB=4 → 5`，亮度反转 `RGB=2 → 2`，全色对最小 CVD ΔE2000 `RGB=0.00 → 12.26`；
     - Sharma-Wu-Dalal (2005) 标准测试对 #1 核验：`delta_e_cie2000_lab = 2.0425`（理论 `2.0425`）；WCAG 二分亮度调整：`#94a3b8 → #6a788a`（对比度 `4.5:1`）。
  2. **AABB 碰撞避让（12 个密集重叠框）**：重叠对数 **`23 → 0`**，全部结果框严格位于画布安全边界内。
  3. **等视觉重量视觉面积归一化（4 种悬殊长宽比 `120×12 / 24×24 / 80×40 / 16×64`）**：跨素材渲染面积变异系数 **CV `0.739 → 0.523`（下降 `29.2%`）**（在 `max_dim` 包围盒保护下防止细长素材越界）。
  4. **5 维 `style_consistency_score` 离群诊断**：一致集 **`99.35`** vs 注入色偏/字号漂移集 **`50.90`**（ENV 1/2）/ **`50.54`**（ENV 3），准确锁定 `outlier_figure = "fig_outlier"` 及偏移维度与数值修复建议。
- **三环境全链路压测（`scripts/self_test.py`，均退出码 `0`：10 项正向/防误杀 + 14 项负向篡改拦截 + 4 项定量消融）**：
  1. **系统 Python（`PIL=True, matplotlib=False`）**：通过；实测从 `style_ref.png` 执行 Oklab K-means++ 提色并合成 `palette_swatch.png` 与 `series_contact_sheet.png`，诚实记录无原生 SVG 栅格化器降级。
  2. **隔离 `.venv-mpl`（`PIL=True, matplotlib=True`）**：通过；实测产出 2 张 `matplotlib_svg_preview` PNG 预览、色板色卡、联系表与 `pillow` 位图审计。
  3. **模拟纯标准库环境（拦截 `PIL`/`matplotlib`/`cairosvg` 导入）**：通过；自动回退 `default_okabe_ito_scientific` 色板、零报错并诚实披露降级。
  - **新增防误杀实测**：无 `data-node-id` / `data-rules-sha256` 的合法外部自由 SVG 通过核验（退出码 `0`，告警标 `needs_visual_check`），同样图稿若将 `20 μM` 篡改为 `20 mM` 仍被准确拦截（退出码 `1`）。
- **合成最小示例端到端实测（`examples/minimal_example_case.json` + `.venv-mpl` + `series_forge.py --auto`）**：退出码 `0`（`failed=[]`），`style_consistency_score=99.89`（`palette_distribution=99.93`, `stroke_consistency=100.0`, `font_size_cv=100.0`, `whitespace_consistency=99.54`, `asset_area_consistency=100.0`），`outlier=None`，`off_palette=0`，`font_unified=True`，`raster_audit` 后端 `pillow`、`lum_spread=0.08`；输出 `fig_01.png`（`45,571 B`）、`fig_02.png`（`50,188 B`）、`palette_swatch.png`（`39,455 B`）、`series_contact_sheet.png`（`47,430 B`）。

**已知局限**：
- 本机离线压测未接入在线生图/图编辑大模型，尚未实测 v3 在线平台得分；
- 本机未安装 `cairosvg`、`rsvg-convert` 与 `inkscape`，PNG 预览通过 `matplotlib_svg_preview` 兜底（复杂滤镜、渐变、遮罩与 `A`/`S`/`T` 弧线仅做基础支持）；
- 对极端长宽比（如 `10:1`）的素材，等视觉重量缩放受最大包围盒 `max_dim` 保护限制，不能完全消除面积差异，防止图标越界；
- 5 维 `style_consistency_score` 当前基于 SVG 解析指标与可选 `raster_audit.json` 汇总；对纯位图系列图无对应 SVG 时，色板与字号明细仍需结合 `PIL` 像素采样和生图视觉回读复核；
- 纯 `data URI` 内联大位图素材受 5 MB 单文件上限保护，超限会诚实回退符号并写入降级说明。
