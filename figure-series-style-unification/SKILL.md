---
name: figure-series-style-unification
description: "科研系列图素材复用与风格统一（v4）：轻量纯标准库核心 + 一站式 series_forge.py --auto（可选 PIL/matplotlib/cairosvg 增强），支持参考图提色、真实内联素材、既有 SVG 归一化重写、纯位图优雅审计、rules_sha256 锁定增量变更（--extend/--replace）及零假阳性独立核验（verify_series.py）。"
---

# 科研绘图｜系列图的素材与风格统一（`figure-series-style-unification`）

把多张科研系列图（含新增 `--extend` / 替换 `--replace`）统一到同一套**配色角色、中英文回退字体、字号/描边/圆角阶梯、统一箭头与指定素材**下，严守原始科学内容、节点/连线数、物理单位（如 `μM`/`mM`/`kDa`）与画布方向零篡改。**核心原则：先跑 `--auto` 拿齐骨架与核验，把 64 轮预算留给真正的生图调用与逐图视觉核查。**

## 路径探测与预算红线

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```
- **预算**：`64` 次请求 / `900s` / 单次含推理 `<= 16384` tokens；`/input/` 全程只读（SHA-256 指纹核验）。
- **交付底线**：严禁只交提示词；无生图工具或降级时诚实写入 `uncertainty` 与 `degradations`，不虚构检查。

## 四步核心闭环

### 1. 读输入确认真实契约与素材
先读 `/input/case.json` 与 `/input/task.md`（非标准路径脚本会自动递归发现），核实：
- `case_id`、`output_contract` 必填字段与文件；
- 图稿数量、横纵方向、指定对象与可用素材（SVG/位图/参考图）；
- 目标风格要求与须逐字保留的标签/单位。

### 2. 运行 `series_forge.py --auto` 快速生成基础产物
```bash
python3 -B "$SKILL_DIR/scripts/series_forge.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```
单条命令完成：只读探查与早落盘诚实 `partial` `result.json` → 提取参考图主色板并锁定 `rules_sha256`（显式 `style_rules` 优先，无 `PIL` 回退 Okabe-Ito） → 归一化重写既有 SVG 并真实内联素材（纯位图无结构化 `nodes` 时跳过空占位 SVG，仍输出 `style_config.json`、`asset_mapping.json`、`prompts_pack.{json,md}` 与 `series_contact_sheet.png`） → `style_audit.{json,md}` + `verify_series.py` 独立核验。
> 契约示范：参考 `examples/{style_config,asset_mapping,result}.example.json`（合成示例，非正式测试案例）。

### 3. 调用生图/图编辑工具逐张产出统一风格 PNG（有工具必做）
1. 读取 `/app/output/prompts_pack.json`（及 `palette_swatch.png` / `series_contact_sheet.png`）。
2. **第 1 张作视觉锚点**，后续逐张将**锚点图 + 指定素材 + 参考图**作为参考输入调用生图/图编辑工具；原样保留 `global_style_block` 与 `negative_constraints`，**逐字锁定标签、物理单位、对象数量与横纵方向**。
3. **逐图视觉回读核查**：对比对象/素材、标签/单位（`μM` ≠ `mM`）、色板/亮度与方向；仅对明显偏差图**定向重绘（最多 2 轮）**。
4. 仅在有 SVG 稿且同步落盘同名 PNG 时才更新 `result.json` 的 `render_status.png_count`（纯位图无 SVG 场景保持 `0`，避免与 `verify_series.py` 统计口径冲突）；随后运行 `render_series_svg.py --audit-images ... --out-audit /app/output/raster_audit.json` 与 `series_forge.py --audit-only` 刷新审计与联系表。

### 4. 核对 `result.json` 契约与独立核验通过
确认 `/app/output/result.json` 保留原始 `case_id` 与全部 `output_contract` 键，且运行退出码为 `0`：
```bash
python3 -B "$SKILL_DIR/scripts/verify_series.py" --input-dir /input --out-dir /app/output \
  [--base-style <旧style> --base-mapping <旧mapping>]
```
- **硬性拦截（`FAIL`）**：输入被改、缺 `case_id`/契约键、明确指定的本地素材空占位/未绑定、受管重写 SVG 丢图元、**科学文字或单位（`μM`/`mM`）被篡改**、增量模式漂移 `rules_sha256` 或篡改非目标图稿。
- **宽松放行（`WARNING`）**：无 `data-node-id`/`data-edge-id`/`data-rules-sha256` 的外部自由 SVG、轻微像素/亮度波动、无 `cairosvg` 降级说明，**绝不阻断退出码 `0`**。

## 增量新增 / 替换 / 只读审计

- 新增：`series_forge.py --extend --base-style <旧style> --base-mapping <旧mapping> --input-dir /input --work-dir /app/work --out-dir /app/output`
- 替换：`series_forge.py --replace --target <fig_id> --base-style <旧style> --base-mapping <旧mapping> --input-dir /input --work-dir /app/work --out-dir /app/output`
- 仅刷新审计与联系表：`series_forge.py --audit-only --input-dir /input --work-dir /app/work --out-dir /app/output`

## 资源索引

- `scripts/`：`series_forge.py`、`verify_series.py`、`series_visuals.py`、`series_common.py`、`inspect_series.py`、`style_registry.py`、`prompt_builder.py`、`render_series_svg.py`、`self_test.py`
- `references/`：`{style_unification_rules,asset_reuse_checklist,prompt_engineering_guide,output_contract_checklist}.md`
- `templates/`：`{style_config,asset_mapping,figure_spec}.template.json` | `examples/`：合成最小案例与 `*.example.json` 契约示范
