---
name: academic-ppt-template-adaptation
description: "学术 PPT 模板与格式适配（v4）：run_adapt.py --auto 零硬编码识别任意命名模板与内容源，原字节保留 slideMaster/slideLayout/theme1.xml（python-pptx + 纯标准库 OpenXML 双通道）。内置 MaxRects-BSSF 障碍避让、多图零畸变网格、WCAG 二分对比度优化、全局字号阶梯与匈牙利版式匹配；仅留致命硬伤阻断，其余降为 WARNING/INFO。"
---

# 学术 PPT 模板与格式适配（`academic-ppt-template-adaptation`）

将论文、提纲或草稿 `.pptx` 真实套入指定模板，确保母版零篡改、`slideLayout` 真实继承、图表零畸变、字号阶梯统一且页内数据忠于源文。

## 红线与预算
- **预算**：`64` 次模型请求 / `900s` / `16384` tokens；先跑 `--auto` 落盘诚实 `partial` `result.json`（保留原 `case_id` 与全部必交 `output_contract` 键），再定向精修（最多 2 轮）。
- **只读与零硬编码**：严禁写死 `template.pptx`/`draft.pptx`，一律由 `--auto` 递归识别；严禁改 `/input/` 或覆写 `slideMaster`/`slideLayouts`/`theme1.xml`（SHA-256 严格一致）。
- **排版与真实性**：正文禁压 `<10pt` 硬塞（锁页数自动 `--no-split`）；图表锁比例 `contain`（目标畸变 `<1%`）；强制绑定 `<a:latin>`+`<a:ea>`；严禁虚构数值、单位、分数或未执行的渲染状态。

## 核心求解器（`scripts/layout_solver.py`）
- **MaxRects-BSSF 安全版心**：将固定顶栏、左竖条、Logo 与底栏视作障碍，求极大无重叠可用版心。
- **多图最优网格**：穷举 `1..6` 张混比图行列划分（等分/比例/转置），零畸变 `contain` 最大化总面积。
- **WCAG 二分亮度优化**：保色相二分最小 `ΔE76` 合规色（正文 `>=4.5:1`，大字 `>=3.0:1`）。
- **全局字号统一与匈牙利匹配**：非封面字号统一（`>=11pt`，方差趋 `0`）；8 类角色加权二分匹配并避开竖排版式。

## 标准工作流

### 1. 一键全闭环（第一优先）
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do [ -d "$d/scripts" ] && SKILL_DIR="$d" && break; done
python3 -B "$SKILL_DIR/scripts/run_adapt.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```
自动完成：递归扫描 SHA-256 入 `input_manifest.json` → 识别模板/草稿/论文/图表 → 落盘 `partial` `result.json` → `inspect → adapt → audit → render → verify`。

### 2. 亲眼视觉复核与内容精修（最多 2 轮）
产出初版 `.pptx`、`deviation_report.md` 与 `previews/slides_overview.png`（缺 LibreOffice 时查看 `previews/deck_overview.svg` 并诚实标注未真实渲染）后，**必须亲眼检查排版视觉**并逐项核对：
1. 母版、页脚、页码与 Logo **未被遮挡**，全册页码连续；
2. 图表**无变形拉伸**、坐标轴与图注清晰且编号对账无悬空；
3. 文字**无溢出、截断或方块乱码**（核查 `render_report.json` 中 `pdffonts` 告警）；
4. **页内数字、单位与结论 100% 一致于源论文**，补全 `notes`、`source_ref` 与 `evidence_ids`。

发现缺陷则修改 `/app/work/content_mapping.json` 后重跑定向覆盖：
```bash
python3 -B "$SKILL_DIR/scripts/run_adapt.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output --content /app/work/content_mapping.json
```

### 3. 独立终检与异常分级
确认 `result.json` 完整覆盖 `/input/case.json` 真实 `output_contract` 后，手动改动产物必重跑终检并确认退出码 `0`：
```bash
python3 -B "$SKILL_DIR/scripts/verify_adaptation.py" \
  --pptx /app/output/adapted_deck.pptx --template "$TPL" \
  --manifest /app/output/adaptation_manifest.json --deviation /app/output/deviation_report.json \
  --render-report /app/output/render_report.json --input-manifest /app/work/input_manifest.json \
  --case-json /input/case.json --result-json /app/output/result.json --out /app/output/verification_report.json
```
- **致命 `ERROR`（阻断退出码 0）**：输入/模板/母版 SHA-256 被改、ZIP/XML/rels 损坏、断开 `slideLayout` 继承、内容图拉伸 `>2%`、正文 `<10pt`、`result.json` 缺 `case_id` 或必交键、悬空引用不存在的图号。
- **非致命 `WARNING`/`INFO`（绝不阻断，按需精修）**：模板自带提示词残留、标题轻微漂移、辅助小字/过渡页缺页码、渐变/底图低对比预警、字体替代、渲染预警与溢出估算。

## 降级与索引
- 角色置信度低时查 `input_manifest.json` 显式传 `--template`/`--source-pptx`；缺 `libreoffice`/`pdftoppm` 时诚实输出 `unavailable_fallback_svg`；若源文含未放入 PPT 的图号引用，须补图或改写表述避免悬空。
- `scripts/{run_adapt,layout_solver,template_common,inspect_template,adapt_deck,audit_consistency,render_verify,verify_adaptation,self_test}.py` · `references/*.md` · `templates/*` · `examples/minimal_demo/result.example.json`
