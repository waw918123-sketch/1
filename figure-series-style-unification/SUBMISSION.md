# 科研绘图｜系列图的素材与风格统一（`figure-series-style-unification` v2）

## 好任务

本 Skill 面向“G01｜系列图的素材与风格统一”任务，解决论文、研究汇报或技术报告中多张配套科研插图容易出现的常见问题：同一对象在不同图中画法各异、色板与字体不统一、新增或替换单张图时破坏既有视觉规则、外部素材未真实嵌入而退化为占位框，以及生图重绘过程中误删节点、改动物理单位（如 `μM` vs `mM`）或翻转画布方向。

- **适用对象与场景**：包含多张结构化科研流程图、机制示意图、既有散乱 SVG 图稿归一化重写，或需要持续增补（`--extend`）/替换（`--replace`）图稿的科研系列图任务；支持中英文混排标签与常见物理单位（`μM`、`mM`、`kDa`、`mL/min`、`°C`、`n = 8`、`n = 12`）。
- **典型输入**：只读输入目录（`/input`，支持非标准子目录自动递归发现）下的案例 JSON（如 `case.json`）、说明文档（如 `task.md`）、参考风格图、已有 SVG/PNG 系列图、可用 SVG/位图素材与可选样式规则。
- **期望产出**：锁定规则哈希的可复用样式配置 `style_config.json`（含跨图 `source_color_remap` 与 `palette_source`）、对象与素材映射表 `asset_mapping.json`、结构化生图/图编辑提示词包 `prompts_pack.{json,md}`、真实内联素材或归一化重写后的可编辑 SVG 系列图、可选 PNG 预览、色板色卡 `palette_swatch.png`、系列并排联系表 `series_contact_sheet.png`、量化风格审计 `style_audit.{json,md}`、位图审计 `raster_audit.json`、独立核验报告 `verification_report.json` 及满足 `output_contract` 的 `result.json`。
- **明确不处理的情况**：不自行创造或篡改科学实验数据；不修改 `/input` 原始输入；不把无结构依据的纯手绘照片强行伪造为精确节点图；若缺失本地素材、缺少原生 SVG 栅格化器或缺乏 `PIL`，会诚实写入 `uncertainty` 与 `degradations`。

该任务值得做，是因为“系列图风格统一”需要**一站式低预算编排、真实素材嵌入、既有图稿无损重写、规则哈希锁定、生图视觉回读闭环以及篡改自动拦截**的完整工程体系。

## 好作品

v2 在 v1（线上评测 Attempt `#180268`，得分 **`68.75`**）基础上针对执行预算、真实素材嵌入、既有 SVG 归一化、视觉反馈与契约自适应进行了深度重构，保持“**纯 Python 3 标准库核心（零强制第三方依赖）+ 可选 `PIL`/`matplotlib`/`cairosvg`/`rsvg-convert`/`inkscape` 增强**”分层设计：

- **入口 `SKILL.md`（精炼执行卡）**：第一优先调用一站式 `series_forge.py --auto`，明确生图铁律——**运行环境具备生图/图编辑工具时必须实际调用产出风格统一系列图 PNG（首图作锚点 + 素材作参考 + 逐字锁定科学标签/数量/方向），并逐图视觉回读核对（偏差最多定向重绘 2 轮），严禁只交提示词**；无生图工具或需矢量交付时走真实内联/归一化 SVG + 预览 + 联系表 + 诚实披露闭环。
- **`scripts/series_forge.py`（v2 新增一站式入口）**：一条命令完成 `--auto` 全链路（递归只读探查与早落盘诚实 `partial` `result.json` → 参考图提色与锁哈希 → 既有 SVG 归一化重写与默认真实素材内联 → 提示词包 → PNG 预览/色板色卡/并排联系表/量化审计 → 自动调用 `verify_series.py` 独立核验并在未通过时自动回退为诚实 `"partial"`）；同时支持 `--extend`、`--replace --target <fig_id>`（非目标图稿字节级复制零漂移）与 `--audit-only`。
- **`scripts/series_common.py`**：封装多编码安全读取、只读 SHA-256 指纹、递归目录发现 `discover_input_layout`、契约路径自适应 `infer_contract_paths`、跨图确定性颜色映射 `build_series_color_remap`、SVG 指标与非内容图元（排除 `defs`/`marker`/`data-forge-added`/`data-asset-embedded`）解析、纯标准库 PNG 头部解析、中文字体探测与渲染器探测。
- **`scripts/series_visuals.py`（v2 新增视觉增强模块）**：参考图量化主色板提取（排除纯白/纯黑与透明底合成白底，保障 WCAG AA 对比度，无 `PIL` 回退默认 Okabe-Ito 科研色板）、`matplotlib` 兜底 SVG→PNG 预览（支持图元、内联矢量素材、`data URI` 位图、箭头与 CJK 字体）、`palette_swatch.png` 色卡、`series_contact_sheet.png` 并排联系表与 `style_audit.{json,md}` 量化报告（所有图像仅写入运行时输出目录，绝不进入提交包）。
- **`scripts/inspect_series.py` & `scripts/style_registry.py` & `scripts/prompt_builder.py`**：支持乱序子目录自动识别与已有 SVG 自动建档；显式 `case.json.style_rules` 优先级高于参考图自动提色，`--extend`/`--replace` 严禁漂移 `rules_sha256` 与既有素材/非目标图稿映射；提示词包追加参考图列表、锚点引用、负面约束与视觉回读要求。
- **`scripts/render_series_svg.py`**：**默认开启真实素材内联**（SVG 清洗去命名空间/脚本/重着色/描边归一化后内联为 `<g data-asset-embedded="svg">`，PNG/JPG/WebP 等比 `data URI` 内联为 `<image data-asset-embedded="raster_data_uri">`，本地缺文件诚实标为 `fallback_missing`）；新增 `normalize_existing_svg` 直接归一化重写既有 SVG（配色/字体/字号阶梯/描边/圆角/箭头 `marker`/画布边距），内建重写前后 `<text>` 零丢失断言。
- **`scripts/verify_series.py`**：新增 `--input-dir /input --out-dir /app/output` 自动发现模式（兼容原全部显式参数）；补强核验：本地存在素材必须真实嵌入且禁止空占位框、归一化重写 SVG 对比原图核验 `<text>`/`content_shape_count`/方向零篡改、`style_audit.json` 量化一致性与无 PNG 时诚实 `degradations`、`result.json` 中 `render_status.png_count` 真实性。
- **`references/`、`templates/`、`examples/`**：同步更新执行清单与契约说明，保留配置模板及合成最小示例（非正式测试案例）。

**复用方式**：接入任意新案例时，仅需在只读 `/input` 下放置案例材料并运行 `python3 -B "$SKILL_DIR/scripts/series_forge.py" --auto --input-dir /input --work-dir /app/work --out-dir /app/output`；后续增量新增或替换时追加 `--extend` 或 `--replace --target <fig_id>` 并传入 `--base-style` / `--base-mapping`（可选 `--base-figures-dir`）。

## 好效果

以下全部为本机离线环境中**实际执行并通过**的验证结果（不虚构任何 v2 平台评测分数）：

- **历史基线记录**：v1 版本 Attempt `#180268` 线上得分 **`68.75`**；v2 尚未提交平台正式评测。
- **三环境全链路压测（`scripts/self_test.py`，均返回退出码 `0`，9 项正向链路 + 14 项负向篡改拦截全部通过）**：
  1. **系统 Python（`Python 3.12.10`，`PIL=True`，`matplotlib=False`）**：通过全部 9 项正向链路与 14 项负向拦截；`series_forge.py --auto` 实测从 `style_ref.png` 自动提取主色板、生成 `palette_swatch.png` 与 `series_contact_sheet.png`，诚实记录无原生 SVG 栅格化器降级。
  2. **隔离 `matplotlib` + `PIL` 环境（`.venv-mpl`，`Python 3.12.10`，`PIL=True`，`matplotlib=True`）**：通过全部 9 项正向链路与 14 项负向拦截；`series_forge.py --auto` 实测输出 2 张 `matplotlib_svg_preview` PNG 预览、`palette_swatch.png`、`series_contact_sheet.png` 及 `pillow` 位图审计。
  3. **模拟纯标准库环境（拦截 `PIL`/`matplotlib`/`cairosvg` 导入）**：通过全部 9 项正向链路与 14 项负向拦截；自动回退 `default_okabe_ito_scientific` 色板、跳过像素采样与联系表合成、零报错并诚实记录降级。
- **新增覆盖的正向与负向测试项**：
  - **正向**：乱序目录自动发现（`meta/my_case.json`、`docs/brief.md`、`refs/style_ref.png`、`raw_figs/*.svg`、`assets/{probe.svg,chip.png}`）、参考图提色、既有 SVG 归一化重写保留 `μM`/`mM`/`n = 8`/`37 °C`/`0.25 μM` 与方向、真实 SVG 与 PNG `data URI` 内联、自定义输出目录契约适配、简化版 `verify_series.py --input-dir --out-dir` 自动发现、`series_forge.py --extend` / `--replace` / `--audit-only` 非目标 SVG 字节 SHA-256 零漂移；
  - **负向拦截**（在原 8 项基础上新增 6 项，均准确触发退出码 `1` 与对应检查项失败）：空素材占位框（`asset_and_object_fidelity`）、本地素材未真嵌入而被标为 `fallback_missing`（`asset_and_object_fidelity`）、归一化重写 SVG 单位 `0.25 μM → 0.25 mM`（`scientific_content_and_layout`）、归一化重写 SVG 删除图元（`scientific_content_and_layout`）、`style_audit.json` 色板外计数造假（`style_audit_consistency`）、`result.json` 中 `render_status.png_count` 造假（`result_contract_integrity`）。
- **合成最小示例实测（`examples/minimal_example_case.json` + `.venv-mpl` + `series_forge.py --auto`）**：退出码 `0`（`failed=[]`），生成 `figures/fig_01.png`（`1500x810` 横版）、`figures/fig_02.png`（`1020x1260` 纵版）、`palette_swatch.png`（`1006x538`）、`series_contact_sheet.png`（`932x526`）；`raster_audit.json` 显示 `sampling_backend=pillow`、`lum_spread=0.04`；`style_audit.json` 显示 `off_palette_color_count=0`、`font_unified_all=true`；探测中文字体为 `C:/Windows/Fonts/msyh.ttc`。

**已知局限**：
- 本机离线验证未接入在线生图/图编辑模型，因此尚未实测真实大模型调用效果与 v2 线上正式得分；
- 本机未安装 `cairosvg`、`rsvg-convert` 与 `inkscape`，PNG 预览通过 `matplotlib_svg_preview` 兜底渲染，复杂 SVG 滤镜、渐变、遮罩或 `<path>` 特殊指令（如 `A`/`S`/`T` 弧线与光滑曲线）在 `matplotlib` 兜底中仅做基础支持或简化；
- 对未声明 `data-node-id`/`data-asset-id` 的纯自由格式输入 SVG 或纯位图案例，自动节点语义计数仍需结合 `task.md` 或生图工具视觉回读核对；
- 纯 `data URI` 内联大位图素材受 5 MB 单文件上限保护，超限文件会诚实回退符号并写入降级说明。
