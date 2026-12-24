# 生图与图编辑提示词工程指南（`prompt_engineering_guide.md`）

本指南说明评测 Agent 如何消费 `prompts_pack.{json,md}` 调用生图或图编辑模型，在保留科学准确性的前提下实现系列图视觉统一。

## 1. 标准调用顺序

1. **先锁定视觉锚点图（anchor）**：首次处理系列图时，先用 `fig_01`（或指定参考图）结合 `prompts_pack.json` 中 `prompts[0]` 的 `positive_prompt` + `negative_prompt` 生成或统一锚点图，并确认配色、图标描边、字体和留白符合 `style_config.json`。
2. **复用锚点作为风格参考**：生成或编辑后续图稿（图 2 至图 N）时，将锚点图（以及已有指定素材图）作为参考图像参数传入生图/图编辑模型，同时原封不动保留 `global_style_block` 与当前图稿的 `negative_constraints`。
3. **增量新增与替换**：执行 `--extend` 或 `--replace` 时，用 `--target <fig_id>` 生成仅含目标图稿的提示词包；严禁改写 `global_style_block` 或已有锚点图规则。

## 2. 科学标签与数量防漂移策略

- 提示词中必须**逐字带引号**列出所有节点标签、连线标签和物理单位（例如 `"底物进样"`、`"50 μM"`、`"0.5 mL/min"`）。
- 负面约束必须包含精确的节点数与连线数上限、画布方向（`landscape`/`portrait`）、流向（`LR`/`TB`）、禁用色图/特效以及每项素材的 `forbidden_substitutions`。
- **位图文字畸变兜底**：生图模型偶发拼写错误、错写 `μM`/`mM` 或多画节点时，不要直接交付——应优先采用“生图模型生成无文字/统一插画视觉 + `render_series_svg.py` 产出精确可编辑矢量 SVG 图稿（或叠字核校）”，并运行 `render_series_svg.py --audit-images` 对生成的位图执行尺寸、DPI、背景色与亮度漂移审计。

## 3. 预算控制

- 每张图稿最多重试 2 次局部重绘；接近 `64` 次请求或 `900s` 预算时，优先保障全部必填图稿、`style_config.json`、`asset_mapping.json`、`prompts_pack.{json,md}` 与诚实 `result.json` 落盘，再做细节微调。
