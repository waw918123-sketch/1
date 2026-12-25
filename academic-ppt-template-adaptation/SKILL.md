---
name: academic-ppt-template-adaptation
description: "学术 PPT 模板与格式适配（v3）：run_adapt.py --auto 零硬编码识别任意命名模板与内容源，原字节保留 slideMaster/slideLayout/theme1.xml（python-pptx + 纯标准库 OpenXML 双通道）。内置 MaxRects-BSSF 障碍避让版心、多图零畸变最优网格枚举、HSL/CIELAB WCAG 二分对比度优化、全册字号阶梯统一化与匈牙利角色-版式匹配，严格区分致命 ERROR 与非阻断 WARNING。"
---

# 学术 PPT 模板与格式适配（`academic-ppt-template-adaptation`）

将论文、提纲或草稿 `.pptx` **真实套入**指定模板，保障占位符继承可查、母版零篡改、图表零畸变与全册字号/版式一致。核心支持 **`python-pptx` 优先 + 纯标准库 OpenXML 双通道**。

## 绝对红线与预算

- **预算**：`64` 次模型请求 / `900s` / `16384` tokens；先跑 `--auto` 落盘诚实 `partial` `result.json`（保留原 `case_id` 与全部 `output_contract` 键），再定向精修（最多 2 轮）。
- **只读与零硬编码**：严禁写死输入文件名（如 `template.pptx`/`draft.pptx`），一律由 `run_adapt.py --auto` 递归扫描识别；严禁改 `/input/` 或覆写 `slideMaster`/`slideLayouts`/`theme1.xml`（SHA-256 严格一致）。
- **排版与诚实**：正文禁压 `<10pt` 硬塞溢出（锁页数自动启用 `--no-split`）；图片锁比例 `contain`（目标畸变 `<1%`）；强制同时绑定 `<a:latin>` 与 `<a:ea>`；严禁虚构数值、分数或未执行的 PDF/PNG 渲染状态。

## 核心几何与配色算法（`scripts/layout_solver.py`）

1. **MaxRects-BSSF 安全版心**：将母版/版式固定顶栏、左竖条、角落 Logo 与底栏解析为障碍矩形，按自由空间切分求解零重叠极大可用版心。
2. **多图最优网格枚举**：对 `1..6` 张混比图穷举行列划分（等分/比例切分/双维转置），在零畸变 `contain` 下最大化总渲染面积。
3. **HSL/CIELAB WCAG 二分亮度优化**：对比度不足时沿亮度轴二分搜索最小 `ΔE76` 且严格满足 `4.5:1`/`3.0:1` 的合规色（保持原色相，不粗暴替黑白）。
4. **全局字号统一与匈牙利匹配**：全册正文/标题统一至 P25 与下界（`>=11pt`，方差趋 `0`）；按 8 类角色（`cover/section/text/single_fig/two_col/table/multi_fig/conclusion`）加权二分匹配并避开竖排版式。

## 标准工作流

### 1. 一键全闭环（第一优先）
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  [ -d "$d/scripts" ] && SKILL_DIR="$d" && break
done
python3 -B "$SKILL_DIR/scripts/run_adapt.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```
自动完成：递归扫描与 SHA-256 入清单 `input_manifest.json` → 启发式区分模板/草稿 `.pptx` 与 PDF/MD/TXT/图表 → 落盘诚实 `partial` `result.json` → `inspect → adapt → audit → render → verify` 全闭环。

### 2. 视觉回读与内容精修（最多 2 轮）
必看 `/app/output/previews/slides_overview.png`（无 LibreOffice 时查看 `previews/deck_overview.svg` 并诚实标注未真实渲染）、`/app/output/deviation_report.md` 与 `render_report.json`：
- 结合 `/input/` 原论文补齐 `/app/work/content_mapping_auto.json` 的主线、讲稿备注、`source_ref` 与 `evidence_ids`，消除悬空图号或残余提示词；
- 仅在有真实视觉/内容缺陷时改写 `content_mapping.json` 后重跑定向覆盖：
```bash
python3 -B "$SKILL_DIR/scripts/run_adapt.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output \
  --content /app/work/content_mapping.json
```

### 3. 独立终检与异常分级
手动修改产物后重跑 `verify_adaptation.py` 并确认退出码为 `0`：
```bash
python3 -B "$SKILL_DIR/scripts/verify_adaptation.py" \
  --pptx /app/output/adapted_deck.pptx \
  --template "$(python3 -c 'import json;print(json.load(open("/app/work/input_manifest.json"))["detected_template_pptx"])' 2>/dev/null || true)" \
  --manifest /app/output/adaptation_manifest.json --deviation /app/output/deviation_report.json \
  --render-report /app/output/render_report.json --input-manifest /app/work/input_manifest.json \
  --case-json /input/case.json --result-json /app/output/result.json --out /app/output/verification_report.json
```
- **致命 `ERROR`（阻断退出码 0）**：母版/主题篡改、断开 `slideLayout` 继承、图片拉伸 `>2%`、残余 `"Click to add title"`、正文 `<10pt`、悬空图号、ZIP/XML 损坏、契约缺键。
- **非致命 `WARNING`/`INFO`（绝不阻断，按需精修）**：轻微标题漂移、页脚/页码缺失、低对比预警（防渐变/底图误报）、字体替代与溢出估算。

## 降级与资源索引
- 角色识别低置信度时核查 `input_manifest.json` 的 `pptx_role_scores` 并显式传 `--template`/`--source-pptx`；缺 `libreoffice`/`pdftoppm` 时诚实输出 `unavailable_fallback_svg`。
- `scripts/{run_adapt,layout_solver,template_common,inspect_template,adapt_deck,audit_consistency,render_verify,verify_adaptation,self_test}.py`
- `references/*.md`、`templates/*`、`examples/*`
