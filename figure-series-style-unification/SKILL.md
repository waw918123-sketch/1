---
name: figure-series-style-unification
description: "科研系列图素材复用与风格统一（v2）：提供一站式 series_forge.py --auto 入口（纯 Python 3 标准库核心，可选 PIL/matplotlib/cairosvg/rsvg-convert 增强），自动扫描乱序输入并从参考图提取主色板，默认真实内联 SVG/位图素材并归一化重写既有 SVG（节点/标签/单位零篡改），锁定 rules_sha256 支持 --extend/--replace 零漂移增量变更，输出提示词包、色板色卡、系列并排联系表、style_audit.{json,md} 与独立核验（verify_series.py）。"
---

# 科研绘图｜系列图的素材与风格统一（`figure-series-style-unification`）

将多张科研系列图（含新增 `--extend` 或替换 `--replace` 图稿）统一到同一套**配色角色、中英文回退字体、字号/描边/圆角阶梯、统一箭头与真实复用素材**下，严守原始科学内容、节点/连线数、物理单位（如 `μM`/`mM`/`kDa`）与画布方向零篡改。核心脚本为**纯 Python 3 标准库（零强制第三方依赖）**。

## 预算、执行与诚实红线

- **预算护栏**：`64` 次模型请求 / `900` 秒 / 单次响应含推理 `<= 16384` tokens；先跑一条 `series_forge.py --auto` 一次性完成探查、配置、重写、审计与核验，把模型预算留给真正的生图与视觉核查。
- **只读与契约**：绝不修改 `/input/`（SHA-256 指纹核验）；探查阶段立即落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`。
- **生图铁律（严禁只交提示词）**：**若运行环境具备生图/图编辑工具，必须实际调用产出风格统一的系列图 PNG**（以首图为视觉锚点 + 给定素材与参考图作为参考输入 + 逐字锁定科学标签/数量/方向 + 原样携带 `negative_constraints`）；**生成后逐图视觉回读核对（对象/素材/标签/单位/色板/方向），发现偏差最多定向重绘 2 轮**。
- **矢量与诚实兜底**：无生图工具或需精确矢量交付时，交付真实内联素材/归一化重写 SVG + PNG 预览 + `series_contact_sheet.png` + `palette_swatch.png`；仅当 `verify_series.py` 退出码 `0`（`overall_passed: true`）方可标记 `"completed"`，缺失素材、无原生 SVG 栅格化器（或 `matplotlib` 兜底）及无 `PIL` 时必须如实写入 `uncertainty` 与 `degradations`。

## 动态 `SKILL_DIR` 探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 第一优先：一站式 `--auto` 入口（推荐）

先快速浏览案例 `case.json` 与 `task.md`（若路径非标准，脚本会自动递归识别），直接运行：

```bash
python3 -B "$SKILL_DIR/scripts/series_forge.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```

单条命令自动完成：
1. **只读探查与早落盘**：递归扫描 `/input`（自动识别案例 JSON、`task.md`/说明、参考图、已有 SVG/PNG、可用素材）并记录 SHA-256，立即落盘诚实 `partial` `/app/output/result.json`（自适应 `output_contract` 自定义路径）。
2. **参考图主色板提取与哈希锁定**：有参考图且含 `PIL` 时自动提取主色板（排除纯白/纯黑，保障 WCAG AA 对比度，显式 `case.json.style_rules` 优先级更高；无 `PIL` 安全回退默认 Okabe-Ito 科研色板），锁定 `rules_sha256` 生成 `style_config.json` 与 `asset_mapping.json`（含跨图确定性 `source_color_remap`）。
3. **既有 SVG 归一化重写 + 默认真实素材内联**：若存在已有 SVG，直接归一化配色、字体、字号/描边/圆角阶梯、统一箭头 `marker` 与边距并保留原始 `<text>`/图元数/方向零篡改；**默认开启真实素材嵌入**（SVG 清洗重着色内联 `<g data-asset-embedded="svg">`，PNG/JPG/WebP 等比 `data URI` 内联，绝不退化为空占位框，缺失文件诚实标记 `fallback_missing`）。
4. **提示词包与视觉审计**：产出 `prompts_pack.{json,md}`、尝试 `cairosvg`/`rsvg-convert`/`inkscape`/`matplotlib` 导出 PNG 预览，含 `PIL` 时合成 `palette_swatch.png` 与 `series_contact_sheet.png`，生成量化报告 `style_audit.{json,md}` 与 `raster_audit.json`。
5. **独立核验**：自动调用 `verify_series.py` 核验并写出 `verification_report.json`；未通过时自动将 `result.json` 保持为诚实 `"partial"`。

## 生图模型协同与视觉回读闭环（有生图工具时必做）

1. 读取 `/app/output/prompts_pack.json`（及 `palette_swatch.png` / `series_contact_sheet.png`）。
2. 以 `prompts[0]` 生成或统一视觉锚点图 PNG，再将锚点图与指定素材/参考图作为参考输入逐图生成其余系列图（严禁改动 `global_style_block` 或丢弃 `negative_constraints`）。
3. **逐图视觉回读核查**：对象与指定素材是否正确、数量是否一致、中文/英文标签与单位（`μM` vs `mM`）是否零拼写错误、色板与背景亮度是否一致、横纵方向未翻转；偏差处定向重绘（最多 2 轮）。
4. 对生图 PNG 运行 `render_series_svg.py --audit-images ... --out-audit /app/output/raster_audit.json` 并重新执行 `--audit-only` 刷新联系表与核验。

## 增量新增（`--extend`）、替换（`--replace`）与只读审计（`--audit-only`）

沿用既有 `style_config.json` 与 `asset_mapping.json` 时，**严禁漂移 `rules_sha256` 或改动非目标图稿**（会自动字节级复制锁定非目标 SVG）：

- **新增图稿**：`series_forge.py --extend --base-style <旧style> --base-mapping <旧mapping> --input-dir /input --work-dir /app/work --out-dir /app/output`
- **替换图稿**：`series_forge.py --replace --target <fig_id> --base-style <旧style> --base-mapping <旧mapping> --input-dir /input --work-dir /app/work --out-dir /app/output`
- **仅重跑审计与联系表**：`series_forge.py --audit-only --input-dir /input --work-dir /app/work --out-dir /app/output`
- **独立核验（自动发现模式，兼容原显式参数）**：
  ```bash
  python3 -B "$SKILL_DIR/scripts/verify_series.py" --input-dir /input --out-dir /app/output \
    [--base-style <旧style> --base-mapping <旧mapping>]
  ```

## 资源索引

- `scripts/series_forge.py`（一站式入口）、`scripts/verify_series.py`（自动发现独立核验）、`scripts/series_visuals.py`（参考图采样/联系表/色卡/matplotlib 兜底/审计）
- `scripts/{series_common,inspect_series,style_registry,prompt_builder,render_series_svg,self_test}.py`（纯标准库核心 + 可选分步调用，兼容 v1 全部 CLI）
- `references/{style_unification_rules,asset_reuse_checklist,prompt_engineering_guide,output_contract_checklist}.md`
- `templates/{style_config,asset_mapping,figure_spec}.template.json`、`examples/`（合成最小示例，非正式测试案例）
