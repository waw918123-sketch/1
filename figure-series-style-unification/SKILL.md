---
name: figure-series-style-unification
description: "科研系列图素材复用与风格统一（v3）：纯 Python 3 标准库一站式 series_forge.py --auto 入口（可选 PIL/matplotlib/cairosvg/rsvg-convert 增强），基于 Oklab K-means++ 与 CVD/WCAG 优化提取主色板，CIEDE2000 + Hungarian 最优二分匹配防色塌缩归一化 SVG，执行网格对齐/AABB 碰撞避让/视觉面积归一化，输出 5 维 style_consistency_score 与最离群图稿修复诊断、色板色卡、联系表、提示词包与防误杀独立核验。"
---

# 科研绘图｜系列图的素材与风格统一（`figure-series-style-unification` v3）

将多张科研系列图（含 `--extend` 新增或 `--replace` 替换图稿）统一到同一套**感知均匀色板角色、中英文回退字体、字号/描边/圆角阶梯、统一箭头与等视觉重量真实复用素材**下，严守原始科学内容、节点/连线数、物理单位（如 `μM`/`mM`/`kDa`）与画布方向零篡改。

核心脚本为**纯 Python 3 标准库（零强制第三方依赖）**，自动探测并利用可选 `PIL` / `matplotlib` / `cairosvg` / `rsvg-convert` / `inkscape` 增强。

## 预算、执行与诚实红线

- **预算护栏**：`64` 次模型请求 / `900` 秒 / 单次响应含推理 `<= 16384` tokens；先跑一条 `series_forge.py --auto` 一次性完成探查、感知提色、最优重写、评分与核验，把模型预算留给生图与视觉回读。
- **只读与契约**：绝不修改 `/input/`（SHA-256 指纹核验）；探查阶段立即落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`。
- **生图铁律（严禁只交提示词）**：环境具备生图/图编辑工具时，**必须实际调用产出风格统一的系列图 PNG**：
  - 首图作为视觉锚点，附参考图与给定素材作为参考输入；
  - 逐字锁定科学标签、节点/连线数量、单位与画布方向，原样携带 `negative_constraints`；
  - 逐图视觉回读核对（对象/素材/标签/单位/色板/方向），结合 `outlier_diagnosis` 定向重绘**最多 2 轮**。
- **矢量与诚实兜底**：无生图工具或需精确矢量交付时，交付真实内联素材/归一化 SVG + PNG 预览 + `series_contact_sheet.png` + `palette_swatch.png`；
  - 仅当 `verify_series.py` 退出码 `0`（`overall_passed: true`）方可标记 `"completed"`；
  - 缺素材、无原生 SVG 栅格化器（或 `matplotlib` 兜底）及无 `PIL` 时须如实写入 `uncertainty` 与 `degradations`。

## 动态 `SKILL_DIR` 探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 第一优先：一站式 `--auto` 入口（推荐）

先快速浏览案例 `case.json` 与 `task.md`（非标准子目录由脚本自动递归识别），直接运行：

```bash
python3 -B "$SKILL_DIR/scripts/series_forge.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```

单条命令自动完成 5 步闭环：

1. **只读探查与早落盘**：递归扫描 `/input`（自动识别案例 JSON、说明文档、参考图、已有 SVG/PNG、可用素材）并记录 SHA-256，立即落盘诚实 `partial` `result.json`（自适应 `output_contract` 自定义路径）。
2. **Oklab 感知提色与哈希锁定**：有参考图且含 `PIL` 时在 **Oklab 空间运行确定性 K-means++（k=4..6 轮廓系数/惯量拐点自动选 k）**，执行**二分亮度调整保障 WCAG >= 4.5:1** 及**Viénot 红/绿色盲模拟最小 ΔE2000 优化**（显式 `case.json.style_rules` 优先；无 `PIL` 回退 Okabe-Ito 色板），锁定 `rules_sha256`。
3. **最优色彩映射与排版几何优化**：用 **CIEDE2000 + 语义亮度保留 + Hungarian 最优二分匹配**（防多色塌缩与明暗反转）归一化既有 SVG；执行 **8px/10px 网格吸附对齐**、**AABB 贪心+螺旋空位碰撞避让**与**等视觉重量素材面积归一化**；默认真实内联 SVG/位图素材（缺失文件诚实标 `fallback_missing`）。
4. **5 维量化评分与视觉审计**：产出 `prompts_pack.{json,md}`、可选 PNG 预览、`palette_swatch.png`、`series_contact_sheet.png` 及含 **`style_consistency_score` (0–100)**（色板 Oklab Sliced Wasserstein/Bhattacharyya、描边宽度熵、字号 CV、留白一致度、资产面积归一化偏差）与 **`outlier_diagnosis`** 的 `style_audit.{json,md}`。
5. **防误杀独立核验**：自动调用 `verify_series.py` 输出 `verification_report.json`；本工具合成/归一化图硬校全部不变量，无 `data-node-id`/`data-rules-sha256` 的合法外部自由 SVG 仍硬校科学文本/单位并诚实标 `needs_visual_check`（不误杀）；未通过时自动回退为 `"partial"`。

## 生图模型协同与离群收敛闭环（最多 2 轮）

1. 读取 `/app/output/prompts_pack.json`、`style_audit.json`（重点看 `style_consistency_score` 与 `outlier_diagnosis`）及 `palette_swatch.png` / `series_contact_sheet.png`。
2. 以 `prompts[0]` 生成视觉锚点 PNG，将其与参考图/指定素材作为输入逐图生成其余系列图（严禁改动 `global_style_block` 或丢弃 `negative_constraints`）。
3. 逐图视觉回读核查对象/素材、数量、中英文标签与单位（`μM` vs `mM`）、色板亮度与画布方向；若存在偏移，按 `outlier_diagnosis.outlier_figure` 与数值修复建议定向重绘（最多 2 轮）。
4. 对生图 PNG 运行 `render_series_svg.py --audit-images ... --out-audit /app/output/raster_audit.json`，再执行 `--audit-only` 刷新联系表、评分与核验。

## 增量新增（`--extend`）、替换（`--replace`）与只读审计（`--audit-only`）

沿用既有 `style_config.json` / `asset_mapping.json` 时**严禁漂移 `rules_sha256`**（非目标 SVG 字节级复制锁定）：

- **新增图稿**：`series_forge.py --extend --base-style <旧style> --base-mapping <旧mapping> --input-dir /input --work-dir /app/work --out-dir /app/output`
- **替换图稿**：`series_forge.py --replace --target <fig_id> --base-style <旧style> --base-mapping <旧mapping> --input-dir /input --work-dir /app/work --out-dir /app/output`
- **仅重跑审计与联系表**：`series_forge.py --audit-only --input-dir /input --work-dir /app/work --out-dir /app/output`
- **独立核验**：`python3 -B "$SKILL_DIR/scripts/verify_series.py" --input-dir /input --out-dir /app/output [--base-style <旧style> --base-mapping <旧mapping>]`

## 资源索引

- `scripts/series_forge.py`：一站式入口（`--auto` / `--extend` / `--replace` / `--audit-only`）
- `scripts/series_common.py`：Oklab/CIELAB/CIEDE2000/CVD/Hungarian/K-means++/分布距离与 SVG 指标解析核心
- `scripts/series_visuals.py`：Oklab K-means++ 提色、`style_consistency_score`、色卡/联系表/`matplotlib` 预览
- `scripts/render_series_svg.py`：等视觉重量缩放、网格对齐、AABB 避让、既有 SVG 归一化与真实素材内联
- `scripts/{verify_series,inspect_series,style_registry,prompt_builder,self_test}.py`：防误杀核验/探查/注册/提示词/定量消融与三环境压测
- `references/`、`templates/`、`examples/`：规则清单、配置模板与合成最小示例（非正式测试案例）
