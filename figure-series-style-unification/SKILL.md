---
name: figure-series-style-unification
description: "科研系列图素材复用与风格统一：纯 Python 3 标准库为主（可选 Pillow/cairosvg/rsvg-convert 增强）构建锁定哈希的 style_config.json 与 asset_mapping.json，支持新增（--extend）与替换（--replace）图稿零漂移复用；生成含负面约束的结构化生图/图编辑提示词包（prompts_pack.{json,md}），提供可编辑矢量 SVG 系列图合成器、位图一致性审计与独立核验（verify_series.py）。"
---

# 科研绘图｜系列图的素材与风格统一（`figure-series-style-unification`）

将多张科研系列图（含新增或替换图稿）统一到同一套**配色角色、中英文回退字体、字号阶梯、描边/箭头/圆角规范与固定素材映射**下，严格保留原始科学内容、节点/连线数量、物理单位与布局方向。核心脚本为**纯 Python 3 标准库（零强制第三方依赖）**。

## 预算与诚实红线

- **预算**：`64` 次模型请求 / `900` 秒 / 单次响应含推理 `<= 16384` tokens；生图模型单图最多重试 `2` 次，优先保障必填图稿、配置与诚实 `result.json` 落盘。
- **只读与契约**：绝不修改 `/input/`（由 SHA-256 指纹核验）；探查阶段立即落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`。
- **真实性**：仅当 `verify_series.py` 退出码为 `0`（`overall_passed: true`）且必填文件非空时方可标记 `"completed"`；缺失素材、缺少 SVG 栅格化器（无法导出 PNG）或仅完成头部元信息审计时，须如实写入 `uncertainty` 与 `degradations`。
- **科学保留**：严禁增删节点/连线、篡改中英文标签或单位（如 `μM`/`mM`）、反转画布方向、混用彩虹色（`jet`/`rainbow`/`hsv`）或使用禁用替换对象。

## 动态 `SKILL_DIR` 探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准工作流（初始全系列统一）

先读 `/input/case.json` 与 `/input/task.md` 确认 `case_id`、`output_contract`、指定对象/素材与必留科学内容，再依次执行：

1. **只读探查并尽早落盘 `partial` `result.json`**：
   ```bash
   python3 -B "$SKILL_DIR/scripts/inspect_series.py" --input-dir /input --out /app/work/series_inventory.json --init-result /app/output/result.json
   ```
2. **构建并校验锁定哈希的样式与素材映射**（增量模式见下节）：
   ```bash
   python3 -B "$SKILL_DIR/scripts/style_registry.py" --inventory /app/work/series_inventory.json --out-style /app/output/style_config.json --out-mapping /app/output/asset_mapping.json
   ```
3. **生成生图/图编辑结构化提示词包**（含锚点引用与逐字负面约束）：
   ```bash
   python3 -B "$SKILL_DIR/scripts/prompt_builder.py" --inventory /app/work/series_inventory.json --style /app/output/style_config.json --mapping /app/output/asset_mapping.json --out-json /app/output/prompts_pack.json --out-md /app/output/prompts_pack.md
   ```
4. **出图执行（按运行环境能力协同）**：
   - **具备生图/图编辑工具时**：先以 `prompts[0]` 生成或统一视觉锚点图，再将其与指定素材作参考输入逐图调用，原样附带 `global_style_block` 与 `negative_constraints`；生成后用 `--audit-images` 审计尺寸、DPI、主色与亮度漂移。
   - **同步生成精确可编辑矢量 SVG 系列图**（用于矢量交付、精确科学文字或兜底位图文字畸变）：
   ```bash
   python3 -B "$SKILL_DIR/scripts/render_series_svg.py" --inventory /app/work/series_inventory.json --style /app/output/style_config.json --mapping /app/output/asset_mapping.json --out-dir /app/output/figures --manifest /app/output/render_manifest.json --try-png
   ```
5. **独立核验并更新 `result.json`**：
   ```bash
   python3 -B "$SKILL_DIR/scripts/verify_series.py" --input-dir /input --case-json /input/case.json --inventory /app/work/series_inventory.json --style /app/output/style_config.json --mapping /app/output/asset_mapping.json --figures-dir /app/output/figures --prompts-json /app/output/prompts_pack.json --result-json /app/output/result.json --out /app/output/verification_report.json
   ```
   若已产生 PNG，可先执行 `render_series_svg.py --audit-images ... --out-audit /app/output/raster_audit.json` 并加 `--raster-audit /app/output/raster_audit.json`。

## 增量新增（`--extend`）与替换（`--replace`）

沿用既有 `style_config.json` 与 `asset_mapping.json` 时，**严禁漂移 `rules_sha256` 或改动非目标图稿**：

- **新增图稿**：`style_registry.py --extend --base-style <旧> --base-mapping <旧> ...`
- **替换图稿**：`style_registry.py --replace --target <fig_id> --base-style <旧> --base-mapping <旧> ...`
- **局部提示词**：`prompt_builder.py --target <fig_id> ...`
- **强制核验**：`verify_series.py` **必须**传入 `--base-style` 与 `--base-mapping` 以触发哈希锁定与非目标映射审计。

## 资源索引

- `scripts/{series_common,inspect_series,style_registry,prompt_builder,render_series_svg,verify_series,self_test}.py`
- `references/{style_unification_rules,asset_reuse_checklist,prompt_engineering_guide,output_contract_checklist}.md`
- `templates/{style_config,asset_mapping,figure_spec}.template.json`、`examples/`（合成最小示例，非正式测试案例）
