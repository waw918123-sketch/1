---
name: paper-to-academic-ppt
description: "论文转学术 PPT（v3）：递归扫描输入动态识别 PDF/MD/TXT/TeX/JSON/模板 .pptx/图片；内置 BM25+TextRank+MMR(λ=0.7) 主线论断抽取、精确匈牙利跨模态图文匹配（隔离 schematic 与 experimental）、DP 均衡断行/均匀分页与二分字号求解（正文>=11pt）、TF-IDF 备注互补去重；统一 Scene IR 驱动双通道（python-pptx / 纯标准库 OpenXML）并按 OOXML 顺序写入双字体防乱码，输出可编辑 .pptx、evidence_map、LibreOffice PDF/PNG + PIL slides_overview.png 与独立核验报告。"
---

# 论文转学术 PPT（`paper-to-academic-ppt` v3）

将连续论文重构为**一页一主张、每页可回溯原句/图表/页码、备注与页内文字互补去重、跨平台中英混排零乱码、可编辑放映**的学术汇报 `.pptx`。

## 红线与预算

- **预算**：`64` 次请求 / `900` 秒 / `16384` tokens；先跑 `--auto` 拿到闭环产物，再按视觉回读定向精修（最多 **2** 轮）。
- **只读与动态输入**：绝不写死固定输入文件名，递归扫描 `/input`；绝不修改 `/input/`。
- **学术诚实**：严禁捏造图号、数值、单位、表格或分数；严禁把 `schematic` 示意图当实验数据；加密 PDF/扫描页/缺工具必须诚实标记 `partial` 与缺口。
- **排版硬规**：结论式 Action Title；正文字号下限 `>= 11pt`；所有 Run 显式写 `a:solidFill → a:latin → a:ea → a:cs`；备注含 `[过渡]`/`[讲解重点]`/`[预判 Q&A]` 且与页内文字差异化互补；初始化即落盘保留原始 `case_id` 与全部 `output_contract` 键的 `result.json`。

## 路径探测与 `--auto` 一键闭环

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
python3 -B "$SKILL_DIR/scripts/build_deck.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```

可选参数：`--max-slides N`、`--audience "..."`、`--duration-min M`、`--lang zh|en`、`--template /path/to/template.pptx`。`--auto` 串联 5 步：

1. **`extract_paper.py`**：递归探查 SHA-256，按 `pdftotext`→`fitz`→`pypdf`/`PyPDF2`→`pdfplumber` 容错提取带页码 PDF，保护小数点/`Fig. 1`/`et al.`/`e.g.` 切句，收集图表上下文并识别 `ENCRYPTED_PDF`/`OCR_REQUIRED`/真实管道表格，初始化 `partial` `result.json`。
2. **`outline_planner.py`**：运行 **BM25 + TextRank + 章节先验 + 定量密度 + MMR(`λ=0.7`)** 抽取带精确页码与章节锚点的论断与 Action Title；**精确匈牙利二分匹配**分配图表（`schematic` 仅配概念页、`experimental`/`table` 仅配数据页）；**DP 均匀分页**消除孤页；**TF-IDF 差异化互补**筛除复述句并补入实验条件、消融细节与预判 Q&A 证据。
3. **`build_deck.py`**：统一 **Scene IR** 驱动 `python-pptx`（优先）与纯标准库 OpenXML 兜底，接入 **Knuth-Plass 简化 DP 断行 + 二分法最优字号求解（`>= 11pt`）** 与自动 CJK/Latin 字体探测替换，渲染强调条、徽标、KPI 卡片、流程卡片、三线表、双栏图文、脚注页码与备注，导出 `evidence_map.{json,csv,md}` 与 `build_manifest.json`。
4. **`render_and_preview.py`**：独立 `UserInstallation` 调用 `libreoffice`/`soffice` + `pdftoppm`/`fitz` 渲染 PDF/PNG 并审计字体；含 `PIL` 时检测空白/纯色/低对比异常页并合成 `/app/output/preview/slides_overview.png`；缺渲染工具诚实降级为 `unavailable_fallback_svg`。
5. **`verify_deck.py`**：严格拦截硬伤（输入篡改、ZIP/XML/rels/`Content_Types` 损坏、超页数、幻觉图号、数字篡改、备注高重合复制、缺 `evidence_map`、`result.json` 缺契约、渲染不诚实）；启发式溢出/字号/字体顺序与示意图隔离记为 `warning`，避免假阳性死循环。

## 视觉回读与定向精修（最多 2 轮）

渲染后**必须回读 `/app/output/preview/slides_overview.png`（及告警页逐页 PNG）**，核查有无重叠、溢出、切字、方块乱码、异常白/低对比页、图号数值错位或示意图误标。有问题只改 `/app/work/deck_spec.json` 并重跑：

```bash
python3 -B "$SKILL_DIR/scripts/build_deck.py" --spec /app/work/deck_spec.json --digest /app/work/paper_digest.json --out-dir /app/output --case-json /input/case.json
python3 -B "$SKILL_DIR/scripts/render_and_preview.py" --pptx /app/output/presentation.pptx --out-dir /app/output/preview --out-report /app/output/render_report.json
python3 -B "$SKILL_DIR/scripts/verify_deck.py" --out-dir /app/output --digest /app/work/paper_digest.json --case-json /input/case.json --input-dir /input --out /app/output/verification_report.json
```

> 精修后同步更新 `/app/output/result.json` 的 `change_log`、`uncertainty` 与 `status`；未完成真实 PDF/PNG 渲染或存在未解 `ENCRYPTED_PDF`/`OCR_REQUIRED` 时保持 `partial`。

## 异常速查

- **`ENCRYPTED_PDF` / `OCR_REQUIRED` / `EMPTY_PDF_PAGES`**：绝不猜测正文；有 `tesseract` 记录 OCR 来源与数值复核提示，否则列明页码保持 `partial`。
- **模板占位符/字体缺失**：保留母版、主题色与页脚/页码/日期占位符；缺失 CJK 字体自动替换并写入 `uncertainty`。
- **页面拥挤**：精炼短语或拆分次要实验页，严禁把正文压至 `< 11pt` 或删去局限/结论页。

## 资源索引

- `scripts/{ppt_common,extract_paper,outline_planner,build_deck,render_and_preview,verify_deck,self_test}.py`
- `references/{narrative_and_slide_rules,evidence_grounding_protocol,pptx_editing_and_render,output_contract_checklist}.md`
- `templates/{deck_spec.template.json,evidence_map.template.csv}`、`examples/`（合成最小示例）
