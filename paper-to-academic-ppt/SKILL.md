---
name: paper-to-academic-ppt
description: "论文转学术 PPT（v4）：动态扫描 PDF/MD/TXT/TeX/JSON 与模板 .pptx，提取章节、图表编号、真实表格与定量数字锚点；双通道（python-pptx 优先 / 纯标准库 OpenXML 兜底）并自动探测 CJK/Latin 字体防方块乱码，生成含 KPI 卡片、三线表、方法流程与分离式演讲备注的可编辑 .pptx，同步产出 evidence_map、slides_overview.png 渲染预览及分级核验报告（仅致命硬伤阻断）。"
---

# 论文转学术 PPT（`paper-to-academic-ppt` v4）

将连续论文重构为**一页一主张、证据可回溯原句/图表/页码、备注与页内文字分离、跨平台中英混排零乱码、可编辑可放映**的学术汇报 `.pptx`。

## 路径探测与预算（64 请求 / 900s / 16384 tokens）

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准四步闭环

### 1. 读 `/input/case.json` 与 `task.md`，确认硬约束
先读取实际输入，核实 `case_id`、全部 `output_contract` 键、受众、时长、页数上限（`max_slides`）、语言及模板 `.pptx` 要求。**绝不写死固定输入文件名，绝不修改 `/input/`。**

### 2. 运行 `build_deck.py --auto`，尽早拿到完整初稿
```bash
python3 -B "$SKILL_DIR/scripts/build_deck.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```
可选参数：`--max-slides N`、`--audience "..."`、`--duration-min M`、`--lang zh|en`、`--template /path/to/template.pptx`。
一键完成：`extract_paper.py`（SHA-256 + 真实表格/图表/数字锚点 + 早落盘诚实 `partial` `result.json`）→ `outline_planner.py`（一页一主张 + 三段式分离备注）→ `build_deck.py`（双通道 + 自动 CJK/Latin 字体防乱码 + `a:solidFill→a:latin→a:ea→a:cs`）→ `render_and_preview.py`（LibreOffice PDF/PNG + `PIL` `slides_overview.png`；无渲染器时诚实降级 `unavailable_fallback_svg`）→ `verify_deck.py`。

### 3. 审阅真实论文贡献与 `slides_overview.png`（最多 2 轮精修）
对照真实论文正文、图表与 `/app/work/paper_digest.json`，并实际查看 `/app/output/preview/slides_overview.png`（及告警页逐页 PNG）：
- 叙事主线是否忠实体现论文问题、方法、核心实验、局限与结论（而非按段落机械搬运）；
- Action Title、图表编号（严格隔离 `schematic` 示意图与实验数据图）、数值/单位及误差范围是否与原文完全一致；
- 演讲备注是否提供 `[过渡]/[讲解重点]/[预判 Q&A]` 增量信息而非照抄页文字；
- 版面有无明显重叠、切字、方块乱码、异常空白/低对比页，正文保持 `>= 11pt`。

按需定向修改 `/app/work/deck_spec.json` 并重跑（最多 **2** 轮）：
```bash
python3 -B "$SKILL_DIR/scripts/build_deck.py" --spec /app/work/deck_spec.json --digest /app/work/paper_digest.json --out-dir /app/output --case-json /input/case.json
python3 -B "$SKILL_DIR/scripts/render_and_preview.py" --pptx /app/output/presentation.pptx --out-dir /app/output/preview --out-report /app/output/render_report.json
python3 -B "$SKILL_DIR/scripts/verify_deck.py" --out-dir /app/output --digest /app/work/paper_digest.json --case-json /input/case.json --input-dir /input --out /app/output/verification_report.json
```

### 4. 确认 `verify_deck.py` 退出码 `0` 与 `result.json` 键齐备
- **致命 `ERROR`（必须清零）**：输入 SHA-256 篡改、ZIP/XML/rels 损坏、捏造图号、定量数字篡改、备注缺失或几乎照抄页文字、缺少 `evidence_map`、`result.json` 缺 `case_id`/契约键、超 `max_slides`、伪造渲染状态。
- **非致命 `WARNING`（不阻断退出码 `0`）**：启发式宽高溢出估算、轻微字号/字体替代提示、非严格样式差异、缺失非必需 `overview_png_path`、轻度术语重合等；勿为清零启发式告警耗尽轮次。
- 更新 `/app/output/result.json` 的 `change_log`、`uncertainty` 与 `status`；未完成真实 PDF/PNG 渲染或存在 `ENCRYPTED_PDF` / `OCR_REQUIRED` / `PDF_TOOL_MISSING` 时诚实保持 `partial`，严禁猜测内容或伪造分数。

## 资源索引

- `scripts/{ppt_common,extract_paper,outline_planner,build_deck,render_and_preview,verify_deck,self_test}.py`
- `references/{narrative_and_slide_rules,evidence_grounding_protocol,pptx_editing_and_render,output_contract_checklist}.md`
- `templates/{deck_spec.template.json,evidence_map.template.csv}`、`examples/minimal_demo/{result,evidence_map}.example.json`（合成示例，非正式测试案例）
