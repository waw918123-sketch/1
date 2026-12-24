# 科研绘图｜系列图的素材与风格统一（`figure-series-style-unification`）

## 好任务

本 Skill 面向“G01｜系列图的素材与风格统一”任务，解决论文、研究汇报或技术报告中多张配套科研插图容易出现的常见问题：同一对象在不同图中画法各异、色板与字体不统一、新增或替换单张图时破坏既有视觉规则，以及生图模型在重绘过程中误删节点、更改物理单位或替换指定素材。

- **适用对象与场景**：包含多张结构化科研流程图、机制示意图、实验质控图或需要持续增补（`--extend`）/替换（`--replace`）图稿的科研系列图任务；支持中英文混排标签与常见物理单位（如 `μM`、`kDa`、`mL/min`、`°C`、`n = 12`）。
- **典型输入**：只读输入目录（`/input`）下的 `case.json`、`task.md`、已有 SVG/PNG 图稿、可用素材清单与可选参考样式规则。
- **期望产出**：锁定规则哈希的可复用样式配置 `style_config.json`、对象与素材映射表 `asset_mapping.json`、结构化生图/图编辑提示词包 `prompts_pack.{json,md}`、风格统一的矢量 SVG 系列图（具备栅格化工具时可选导出 PNG 预览，或对生图位图输出 `raster_audit.json`）、独立核验报告 `verification_report.json` 及满足 `output_contract` 的 `result.json`。
- **明确不处理的情况**：不自行捏造科学实验内容或数据；不修改 `/input` 原始输入；不把无结构依据的纯手绘照片强行伪造为精确矢量节点图（若 `case.json` 缺乏结构化节点或素材文件缺失，会显式记入 `uncertainty` 并提示人工/模型核对）。

该任务值得做，是因为“风格统一”不是一次性的美化动作，而是需要**规则可锁定、素材可复用、增量变更不漂移、篡改可自动拦截**的工程闭环。

## 好作品

Skill 采用“纯 Python 3 标准库核心 + 可选生图/渲染工具增强”的分层设计，避免因第三方渲染依赖缺失导致整条链路崩溃：

- **入口 `SKILL.md`**：定义动态 `SKILL_DIR` 探测（兼容 `/skills/weekly-skill`、`/app/submission`、`.`）、预算护栏（64 次请求 / 900 秒 / 16384 tokens）、尽早落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`、生图模型协同步骤与 `--extend` / `--replace` 增量流程。
- **`scripts/series_common.py`**：封装多编码安全读取（UTF-8/UTF-8-SIG/UTF-16/GB18030）、只读 `/input` SHA-256 指纹清单（仅记录相对 POSIX 路径）、配色/对比度/字体/描边/禁用彩虹色校验、纯标准库 PNG 头部解析、SVG 视觉指标解析、渲染器探测与 `result.json` 契约初始化器。
- **`scripts/inspect_series.py`**：只读探查 `/input`，立即输出 `series_inventory.json` 与诚实 `partial` `result.json`，记录跨图风格差异、可用渲染器以及缺失素材/未结构化图稿等 `uncertainty`。
- **`scripts/style_registry.py`**：生成并校验 `style_config.json`（含规范化 `rules_sha256`）与 `asset_mapping.json`（对象/素材 ID、图标形状、色板角色绑定、跨图复用矩阵与禁用替换清单）；`--extend` 与 `--replace --target <fig_id>` 强制传入基准配置并锁死既有规则哈希与非目标图稿映射，拒绝任何隐式漂移。
- **`scripts/prompt_builder.py`**：基于锁定样式与映射配置，确定性输出 `prompts_pack.json` 与 `prompts_pack.md`，包含锚点图引用、全局锁定样式块、逐字标签/单位清单、节点与连线数量要求及负面约束，供 Agent 直接调用生图/图编辑模型。
- **`scripts/render_series_svg.py`**：纯标准库合成统一配色、统一中英文回退字体、统一描边/圆角/箭头与底部图例条的可编辑矢量 `.svg` 系列图（支持横版 `LR` 与纵版 `TB`）；在存在 `cairosvg`、`rsvg-convert` 或 `inkscape` 时可选导出 PNG 预览，缺失时诚实记录 `degraded_no_svg_rasterizer`；同时提供 `--audit-images` 位图一致性审计（纯标准库 PNG 头解析 + 可选 Pillow 主色/背景/亮度漂移采样）。
- **`scripts/verify_series.py`**：独立核验脚本，检查输入 SHA-256 不可变性、配置自洽、规则哈希稳定性、非目标图稿锁定、指定素材与数量保真、节点/连线数/方向/标签/单位零篡改、跨图色板/字体/字号/描边/圆角/箭头一致性、提示词包与位图审计完整性及 `result.json` 契约完整性；失败返回非 0 退出码。
- **`references/`、`templates/`、`examples/`**：配套风格规则、素材复用清单、提示词工程指南、Harbor 契约检查清单、配置模板以及明确标注为“合成最小示例，非正式测试案例”的最小样例。

**复用方式**：接入新案例时只需将输入放入只读 `/input` 并按 `SKILL.md` 顺序执行 5 个脚本；后续新增或替换单张图稿时，通过 `--extend` / `--replace` 传入既有 `style_config.json` 与 `asset_mapping.json` 即可复用全套已确认规则。

## 好效果

以下全部为本机离线环境（Windows + Python 3.12.10，已安装 Pillow，未安装 `matplotlib`、`cairosvg`、`rsvg-convert` 与 `inkscape`）中实际执行并通过的验证，**不包含任何未执行的平台正式评测或虚构分数**：

1. **全链路正向离线自测（`python -B scripts/self_test.py`，退出码 `0`）**：使用 `tempfile` 合成含 3 张基础图（横版/纵版混合、中文与 `μM`/`kDa`/`mL/min`/`°C`/`n = 12` 单位、故意缺失的可选素材）的案例，全部通过 7 项正向检查：
   - `inspect_series.py` 保留 `case_id` 与全部 `output_contract` 字段并诚实将缺失素材写入 `uncertainty`；
   - `style_registry.py` 初始化与交叉校验通过（`rules_sha256` 稳定生成）；
   - `prompt_builder.py` 产出含逐字单位、节点数与负面约束的提示词包；
   - `render_series_svg.py` 产出 3 张统一 SVG，并对 Pillow 合成的 3 张 300 DPI 示例 PNG 完成位图审计（`sampling_backend=pillow`，`lum_spread=2.89`）；
   - `verify_series.py` 基础 3 图全部核验项通过；
   - `--extend` 新增第 4 张图（`fig_04`）后 `rules_sha256` 与 `fig_01..03` 映射完全未漂移，核验通过；
   - `--replace --target fig_02` 替换第 2 张图后 `rules_sha256` 与 `fig_01/03/04` 映射完全未漂移，核验通过。
2. **8 项负向篡改拦截测试（均断言 `verify_series.py` 返回退出码 `1` 与 `overall_passed: false`）**：
   - 篡改节点数量（`scientific_content_and_layout` 拦截）；
   - 篡改科学单位 `μM` → `mM`（`scientific_content_and_layout` 拦截）；
   - 删除指定素材绑定 `asset_sensor`（`asset_and_object_fidelity` 拦截）；
   - 注入未登记颜色 `#ff00ff` 与非统一字体 `Comic Sans MS`（`cross_figure_visual_consistency` 拦截）；
   - 漂移全局样式 `palette.primary`（`style_hash_stability` 拦截）；
   - 改动输入目录 `task.md`（`input_immutability` 拦截）；
   - 删除 `result.json` 中 `output_contract` 必填字段（`result_contract_integrity` 拦截）；
   - 替换模式下篡改非目标图稿 `fig_01` 映射哈希（`non_target_mapping_lock` 拦截）。
3. **边界与降级实测**：
   - `examples/minimal_example_case.json` 端到端在临时目录通过 `inspect → style → prompt → render(--try-png) → verify`；
   - 禁用彩虹色板名（`jet`）与 `--extend` 期间试图篡改 `palette.primary` 均被 `style_registry.py` 以退出码 `2` 拒绝；
   - 缺失 SVG 栅格化后端时，`render_manifest.json` 诚实记录 `degraded_no_svg_rasterizer`；
   - 纯标准库 `inspect_png_header` 实测正确解析 PNG 宽高、位深、颜色类型、150 DPI 与宽高比。

**已知局限**：
- 当前离线开发机未接入在线生图/图编辑模型，因此未实测真实大模型端到端出图质量与平台正式评分；
- 本机无 `cairosvg`/`rsvg-convert`/`inkscape`，离线自测未将合成 SVG 栅格化为 PNG 预览，且未在无 Pillow 的纯标准库环境中验证像素采样分支（仅验证了纯标准库 PNG 头部解析）；
- 若外部自由格式 SVG 未包含 `data-node-id`/`data-asset-id` 属性或案例仅提供位图与文字描述，自动结构化节点计数核验需先结合 `task.md` 与人工/Agent 整理的图稿规范补充后方可达到全量自动核验精度；
- `--inline-svg-assets` 复用任意外部 SVG 片段时，外部片段自带颜色/描边可能与锁定色板不一致，默认关闭，开启前需人工确认素材配色合规。
