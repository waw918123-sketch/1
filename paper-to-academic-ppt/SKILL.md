---
name: paper-to-academic-ppt
description: "论文转学术 PPT（v2）：递归扫描输入目录动态识别 PDF/MD/TXT/TeX/JSON/模板 .pptx/图片，提取章节骨架、图表公式编号、真实表格与定量数字锚点；自动探测 CJK/Latin 字体并严格按 OOXML 顺序写入 a:solidFill→a:latin→a:ea→a:cs 杜绝方块乱码；双通道（python-pptx 优先 / 纯标准库 OpenXML 兜底）生成含强调条、徽标、KPI 卡片、三线对比表、方法流程卡片、图文双栏、脚注页码与分离式演讲备注的学术 .pptx，同步输出 evidence_map、LibreOffice PDF/PNG + PIL 异常审计与 slides_overview.png 总览图及独立核验报告。"
---

# 论文转学术 PPT（`paper-to-academic-ppt` v2）

将连续论文重构为**一页一主张、每页可回溯原句/图表/页码、备注与页内文字分离、跨平台中英混排零乱码、可在目标模板中编辑放映**的学术汇报 `.pptx`。

## 绝对红线与预算

- **预算**：`64` 次请求 / `900` 秒 / `16384` tokens；先跑 `--auto` 尽早拿到完整闭环，再按视觉回读结果定向精修。
- **动态输入与只读**：**绝不写死固定输入文件名**，递归扫描 `/input` 识别 PDF/MD/TXT/TeX/JSON、模板 `.pptx`、图片及 `case.json`/`task.md`；绝不修改 `/input/`。
- **学术诚实**：严禁编造不存在的图号、数值、单位、表格或分数；严禁将示意图（schematic）当实验数据展示；PDF 加密、扫描页或工具缺失必须如实标记 `partial` 与缺口，严禁伪造渲染状态。
- **排版硬规**：标题为结论式 Action Title；正文字号下限 `>= 11pt`（绝不压小硬塞或切字）；所有 Run 显式写入 `a:latin`+`a:ea`+`a:cs` 且 `a:solidFill` 在前；演讲备注含 `[过渡]`/`[讲解重点]`/`[预判 Q&A]` 且与页内文字去重；初始化即落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `result.json`。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 优先入口：`--auto` 一键闭环

先读 `/input/case.json` 与 `/input/task.md` 确认 `case_id`、`output_contract`、受众、时长、页数上限与模板要求，然后直接运行：

```bash
python3 -B "$SKILL_DIR/scripts/build_deck.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```

可选覆盖参数：`--max-slides N`、`--audience "..."`、`--duration-min M`、`--lang zh|en`、`--template /path/to/template.pptx`。`--auto` 自动执行 5 步流水线：

1. **`extract_paper.py`**：递归探查 `/input` 与 SHA-256 指纹，按 `pdftotext`→`fitz`→`pypdf`/`PyPDF2`→`pdfplumber` 提取带页码 PDF（逐页容错、规范连字与空字节、识别 `ENCRYPTED_PDF`/`EMPTY_PDF_PAGES`/`OCR_REQUIRED`），提取真实 Markdown 管道表格、图表/公式清单（隔离 `schematic` 与 `experimental`）与数值锚点，立即写入诚实 `partial` `result.json`。
2. **`outline_planner.py`**：按 `max_slides`/受众/时长规划一页一主张 `deck_spec.json`（封面/问题/方法流程卡片/实验/结果 KPI 或三线对比表/局限/结论/可选 Q&A），生成去重三段式演讲备注并绑定 `{source_file, page, section, fig_or_table_id, quote_anchor, numbers}`。
3. **`build_deck.py`**：调用 `detect_cjk_and_latin_fonts()` 自动选择本机可用中英字体（东亚：`Noto Sans CJK SC`→`Source Han Sans SC`→`WenQuanYi Zen Hei`→`Microsoft YaHei`→`PingFang SC`→`SimHei`；拉丁：`Calibri`→`Liberation Sans`→`DejaVu Sans`→`Arial`）；模板字体缺失时自动替换防方块并记入 `uncertainty`。优先 `python-pptx`、缺失时纯标准库 OpenXML 保留母版/主题/版式与 `sldSz`，双通道统一渲染强调条、徽标、Action Title、KPI 卡片、三线表、方法流程卡片、图文双栏、脚注与页码，导出 `evidence_map.{json,csv,md}` 与 `build_manifest.json`。
4. **`render_and_preview.py`**：以独立临时 `UserInstallation` 调用 `libreoffice`/`soffice` + `pdftoppm`/`fitz` 导出真实 PDF/PNG 并审计字体缺失；若含 `PIL`，自动检测空白/纯色/低对比异常页并合成 `/app/output/preview/slides_overview.png`（仅运行期目录）；无 LibreOffice 时诚实降级为 `unavailable_fallback_svg`。
5. **`verify_deck.py`**：核验输入 SHA-256、ZIP/XML/rels/`Content_Types` 闭环、`<a:tbl>` 与正文数值/图号对账、备注去重、字号下限、`a:ea` 与 `<a:rPr>` 顺序、`result.json` 契约键及渲染诚实性。

## 真实产出 + 视觉回读铁律（最多 2 轮精修）

渲染完成后，**必须实际查看 `/app/output/preview/slides_overview.png`（及告警页或图文密集页的逐页 PNG）**，逐项核查：
- 有无元素重叠、文字溢出、切字或正文字号被压至 `< 11pt`；
- 有无中文字体方块乱码、异常字体替换或 `a:solidFill` 顺序异常；
- 有无空白页、纯色异常页、低对比页或图片拉伸变形；
- 图号/表号/单位/数值是否与 `paper_digest.json` 及 `evidence_map.csv` 严格一致，示意图是否误标为实验数据。

发现问题立即定向修改 `/app/work/deck_spec.json` 并重跑（最多 **2** 轮）：

```bash
python3 -B "$SKILL_DIR/scripts/build_deck.py" --spec /app/work/deck_spec.json --digest /app/work/paper_digest.json --out-dir /app/output --case-json /input/case.json
python3 -B "$SKILL_DIR/scripts/render_and_preview.py" --pptx /app/output/presentation.pptx --out-dir /app/output/preview --out-report /app/output/render_report.json
python3 -B "$SKILL_DIR/scripts/verify_deck.py" --out-dir /app/output --digest /app/work/paper_digest.json --case-json /input/case.json --input-dir /input --out /app/output/verification_report.json
```

> 精修后同步更新 `/app/output/result.json` 的 `change_log`、`uncertainty` 与 `status`；未完成真实 PDF/PNG 渲染或存在未解 `ENCRYPTED_PDF`/`OCR_REQUIRED` 时保持诚实 `partial`。

## 异常处理速查

- **`ENCRYPTED_PDF` / `OCR_REQUIRED` / `EMPTY_PDF_PAGES`**：绝不猜测正文；有 `tesseract` 时记录 OCR 来源与数字复核提示，否则列明受影响页码并保持 `partial`。
- **模板占位符不足 / 字体缺失**：保留母版与主题色，安全回退为自定义学术卡片（保护页脚/页码/页眉/日期占位符）；缺失 CJK 字体时自动替换并写入 `render_report.json` 与 `result.json.uncertainty`。
- **正文拥挤 / 页数超限**：精炼短语或拆分次要实验页（严禁将正文字号压至 `< 11pt` 或删去局限/结论页）。

## 资源索引

- `scripts/{ppt_common,extract_paper,outline_planner,build_deck,render_and_preview,verify_deck,self_test}.py`
- `references/{narrative_and_slide_rules,evidence_grounding_protocol,pptx_editing_and_render,output_contract_checklist}.md`
- `templates/{deck_spec.template.json,evidence_map.template.csv}`、`examples/`（合成最小示例，非正式测试案例）
