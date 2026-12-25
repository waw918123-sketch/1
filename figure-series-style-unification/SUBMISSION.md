# 科研绘图｜系列图的素材与风格统一（`figure-series-style-unification` v4）

## 好任务

本 Skill 面向“G01｜系列图的素材与风格统一”任务，解决论文、研究汇报或技术报告中多张配套科研插图容易出现的常见问题：同类对象画法各异、色板与字体不统一、新增或替换单张图时破坏既有视觉规则、本地素材未真实嵌入而退化为空占位框，以及生图重绘过程中误删节点、改动物理单位（如 `μM` vs `mM`）或翻转画布方向。

- **适用对象与场景**：包含多张结构化科研流程图、机制示意图、既有散乱 SVG 归一化重写、纯位图+说明文字系列图统一，或需要持续增补（`--extend`）/替换（`--replace`）图稿的任务；支持中英文混排标签与常见物理单位（`μM`、`mM`、`kDa`、`mL/min`、`°C`、`n = 8`、`n = 12`）。
- **典型输入**：只读输入目录（`/input`，支持非标准子目录递归发现）下的案例 JSON（如 `case.json`）、说明文档（如 `task.md`）、参考风格图、已有 SVG/PNG 系列图、可用 SVG/位图素材与可选样式规则。
- **期望产出**：锁定规则哈希的可复用样式配置 `style_config.json`（含跨图 `source_color_remap` 与 `palette_source`）、素材映射表 `asset_mapping.json`、结构化生图/图编辑提示词包 `prompts_pack.{json,md}`、统一后的系列图稿（PNG 和/或 SVG）、色板色卡 `palette_swatch.png` 与系列并排联系表 `series_contact_sheet.png`（含 `PIL` 时）、量化审计 `style_audit.{json,md}`、位图审计 `raster_audit.json`、独立核验报告 `verification_report.json` 及满足 `output_contract` 的 `result.json`。
- **明确不处理的情况**：不创造或篡改科学数据；不修改 `/input`；无结构化 `nodes/edges` 的纯位图案例不伪造空占位 SVG；缺素材/原生栅格化器/`PIL` 时诚实记录 `uncertainty` 与 `degradations`。

## 好作品

v4 严格从历史最高分基线 **v2（Attempt `#180467`，线上得分 `74.50`）** 出发做极简精准外科手术（彻底舍弃 v3 中导致包体膨胀与轨迹偏离的重色彩/匈牙利/Wasserstein 算法），保持“**纯 Python 3 标准库核心 + 可选 `PIL`/`matplotlib`/`cairosvg`/`rsvg-convert`/`inkscape` 增强**”分层设计：

- **入口 `SKILL.md`（精简为 62 行高信噪比执行卡）**：聚焦 4 步核心闭环——① 读 `/input/case.json` 与 `task.md` 确认真实 `output_contract`、对象数量、可用素材与风格目标；② 跑 `series_forge.py --auto` 快速获取色板/映射/提示词/审计/联系表；③ **若有生图/图编辑工具，必须实际调用逐张产出统一风格 PNG（第 1 张作视觉锚点 + 指定素材与参考图作输入 + 逐字锁定标签/单位/方向），回读检查后仅对明显偏差图定向重绘（最多 2 轮）**；④ 核对 `result.json` 键齐备与 `verify_series.py` 退出码 `0`。
- **`scripts/verify_series.py`（消除假阳性阻断，严守真硬伤）**：区分受管 SVG（含 `data-rules-sha256`、`data-rewrite-mode`、`data-node-id` 或 `data-edge-id`）与外部自由 SVG（生图工具/Agent 自绘 SVG）。
  - 保留 `FAIL` 硬拦截：输入 SHA-256 篡改、`result.json` 缺 `case_id`/契约键或 `png_count` 造假、必填文件缺失/损坏、明确指定的本地素材空占位框或受管 SVG 未绑定/撒谎 `fallback`、受管重写 SVG 丢图元、画布方向翻转、**科学文字或单位（如 `μM`→`mM`）篡改**（含自由 SVG）、增量 `--extend`/`--replace` 漂移 `rules_sha256` 或篡改非目标图稿。
  - 降级为 `WARNING`（不阻断退出码 `0`）：外部无属性自由 SVG 的样式/字体/线宽/圆角/缺失 `data-*` 标记差异、轻微像素/亮度波动、无 `cairosvg` 导致的降级说明同步提醒，以及无结构化 `figures` 时的提示词骨架提醒。
- **`scripts/series_forge.py` & `scripts/prompt_builder.py`（纯位图案例优雅输出）**：当输入仅含位图与文字说明（无结构化 `nodes/edges` 且源图非 SVG）时，跳过空壳占位 SVG 生成，自动基于输入位图构建提示词骨架，将源位图纳入 `raster_audit.json` 与 `series_contact_sheet.png`，输出诚实 `status="partial"` 的 `result.json` 且 `verify_series.py` 退出码 `0`。
- **`scripts/series_visuals.py` & `scripts/render_series_svg.py`（死代码瘦身）**：删除零引用函数 `render_figure_png_matplotlib`（179 行）与 `_tint_hex`（7 行），保留全部 CLI 与核心渲染/提色/审计能力。
- **`examples/` 契约示范**：新增由 `series_forge.py --auto` 在最小合成输入上真实生成并标注 `"合成示例，非正式测试案例"` 的 `style_config.example.json`、`asset_mapping.example.json`、`result.example.json`，供执行框架快速对齐契约结构。

**复用方式**：在新案例中运行 `python3 -B "$SKILL_DIR/scripts/series_forge.py" --auto --input-dir /input --work-dir /app/work --out-dir /app/output`；新增或替换图稿时追加 `--extend` 或 `--replace --target <fig_id>` 并传入 `--base-style` / `--base-mapping`（可选 `--base-figures-dir`）。

## 好效果

以下均为真实历史评测记录与本机离线实际执行结果（v4 尚未提交平台评测，不虚构 v4 分数）：

- **真实线上分数曲线**：
  - v1（Attempt `#180268`）：**`68.75`**
  - **v2（Attempt `#180467`）：`74.50`（历史最高分，本版 v4 基线）**
  - v3（12-25）：**`66.75`**（较 v2 下跌 `−7.75`，因引入过多重色彩/匈牙利/Wasserstein 算法导致包体膨胀并偏离 v2 轨迹）
  - v4：基于 v2 精简重构，尚未提交平台正式评测。
- **双环境全链路压测（`scripts/self_test.py`，均退出码 `0`，`11` 项正向链路 + `15` 项负向篡改拦截全部通过）**：
  1. **系统 Python（`Python 3.12.10`，`PIL=True`，`matplotlib=False`）**：`11` 正向 + `15` 负向全过；`series_forge.py --auto` 自动提色并合成色卡与联系表，诚实记录无原生 SVG 栅格化器降级。
  2. **隔离 `matplotlib` + `PIL` 环境（`.venv-mpl`，`Python 3.12.10`，`PIL=True`，`matplotlib=True`）**：`11` 正向 + `15` 负向全过；额外验证 `matplotlib_svg_preview` PNG 预览输出与 Pillow 位图审计（`lum_spread=2.89`）。
- **v4 新增测试验证项**：
  - **正向 `10`**：完全无 `data-node-id`/`data-edge-id`/`data-rules-sha256`、含自定义配色/字体/圆角的外部自由 SVG 零误杀放行（`overall_passed=true`, `warnings=8`）；
  - **负向 `tamper_free_svg_unit`**：同一外部自由 SVG 仅把 `50 μM` 篡改为 `50 mM`，仍准确触发退出码 `1` 并拦截 `scientific_content_and_layout`；
  - **正向 `11`**：纯位图+文字说明的两种变体（`case.json` 无 `figures` 字段；`figures` 仅含位图无 `nodes`）均优雅退出码 `0`，零空壳占位 SVG，产出 `style_config.json`、`asset_mapping.json`、2 条位图提示词、`series_contact_sheet.png` 及诚实 `status="partial"` 的 `result.json`。

**已知局限**：
- 本机离线验证未接入在线生图/图编辑模型，尚未实测 v4 线上真实得分；
- 本机未安装 `cairosvg`/`rsvg-convert`/`inkscape`，SVG→PNG 预览依赖 `matplotlib` 兜底，复杂滤镜/渐变/弧线仅做基础支持；
- 外部无属性自由 SVG 的图元语义数量与配色一致性已降级为 `WARNING`，最终视觉质量仍需结合生图工具与人工/视觉回读确认；
- 大位图 `data URI` 内联受 5 MB 单文件上限保护，超限将诚实回退符号并记录降级说明。
