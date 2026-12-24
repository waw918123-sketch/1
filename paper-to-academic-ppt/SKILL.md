---
name: paper-to-academic-ppt
description: "论文转学术 PPT：从论文 PDF/Markdown/LaTeX/TXT 提取研究主线、章节骨架、图表/公式编号与定量数字锚点，按受众、时长与页数上限规划一页一主张的离散叙事与分离式演讲备注（含过渡语/强调点/预判 Q&A），支持双通道生成可编辑 .pptx（优先 python-pptx 模板母版继承，缺失时用纯 Python 标准库 OpenXML 保留母版/主题/版式或创建 16:9 宽屏），同步导出页级 evidence_map.{json,csv,md}、真实 PDF/PNG 渲染（或诚实 SVG 线框降级）与独立核验报告。"
---

# 论文转学术 PPT（`paper-to-academic-ppt`）

把论文的连续叙述重构为**一页一主张、每页证据可回溯到图表/章节/页码/原句、备注与页内文字分离、可在目标模板中编辑放映**的学术汇报 `.pptx`。

## 绝对红线与预算

- **预算**：`64` 次请求 / `900` 秒 / `16384` tokens；先跑 `--auto` 尽早拿到完整闭环产物，再按题目约束精修 `deck_spec.json` 与重出稿。
- **只读与诚实**：绝不修改 `/input/`；严禁编造论文不存在的图表编号、实验数值、单位或基准分数；严禁把示意图（schematic）当实验数据展示；工具缺失（无 `libreoffice`/`pdftoppm`/`pypdf`/`tesseract`）或 PDF 加密/扫描图必须如实上报，绝不伪造已渲染 PDF/PNG 状态。
- **早落盘契约**：初始化阶段立即写入保留原始 `case_id` 和全部 `output_contract` 键的诚实 `partial` `result.json`；结束前核对并更新真实状态、`sources`、`uncertainty` 与 `change_log`。
- **内容硬规**：标题为结论式 Action Title；每页要点 `<= 5` 条且控长；演讲备注须含 `[过渡]`、`[讲解重点]`、`[预判 Q&A]`，严禁直接照抄页内文字；所有数值、单位、图号须经 `verify_deck.py` 与 `paper_digest.json` 对账。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 优先流程：`--auto` 一键闭环直跑（推荐）

先读 `/input/case.json` 与 `/input/task.md` 确认 `case_id`、`output_contract`、受众、时长、页数上限与模板约束，再执行：

```bash
python3 -B "$SKILL_DIR/scripts/build_deck.py" --auto \
  --input-dir /input \
  --work-dir /app/work \
  --out-dir /app/output
```

`--auto` 自动执行 5 步并写入 `/app/output/`：
1. 调用 `extract_paper.py` 探查 `/input`（记录输入 SHA-256、识别模板 `.pptx` 与论文图片、优先用 `pdftotext`/`fitz`/`pypdf` 提取带页码 PDF，识别 `ENCRYPTED_PDF` / `OCR_REQUIRED` 并按可用性调用 OCR），立即初始化诚实 `partial` `/app/output/result.json`；
2. 调用 `outline_planner.py` 生成一页一主张 `deck_spec.json`（覆盖封面/问题/方法/实验/结果/局限/结论，自动控页、标注 `schematic` 与 `experimental`、绑定 `{source_file, page, section, fig_or_table_id, quote_anchor, numbers}` 并生成去重演讲备注）；
3. 双通道生成 `presentation.pptx`（有 `python-pptx` 优先基于模板母版/占位符继承填槽；缺失时使用纯标准库 OpenXML 保留模板母版/主题/版式注入新页，无模板时生成 16:9 宽屏可编辑 `.pptx`），同步导出 `evidence_map.{json,csv,md}` 与 `build_manifest.json`；
4. 调用 `render_and_preview.py` 优先通过 `libreoffice`/`soffice` + `pdftoppm`/`fitz` 导出真实 PDF 与逐页 PNG，并借助 `fc-list` 审计字体替换风险；若缺失渲染工具，诚实标记 `render_status: "unavailable_fallback_svg"` 并导出纯标准库 SVG 线框预览；
5. 调用 `verify_deck.py` 执行输入 SHA-256、ZIP/XML/rels/`Content_Types` 完整性、页数上限、备注去重、图表/数值证据锚点对账、文本框溢出估算、渲染状态诚实性与契约键完整性核验，生成 `verification_report.json`。

可选覆盖参数：`--max-slides N`、`--audience "..."`、`--duration-min M`、`--lang zh|en|auto`、`--template /path/to/template.pptx`。

## 分步精修流程（推荐用于高分润色与定制模板）

```bash
python3 -B "$SKILL_DIR/scripts/extract_paper.py" --input-dir /input --out /app/work/paper_digest.json --init-result /app/output/result.json
python3 -B "$SKILL_DIR/scripts/outline_planner.py" --digest /app/work/paper_digest.json --out /app/work/deck_spec.json --case-json /input/case.json
# 按论文核心贡献审阅并精修 /app/work/deck_spec.json（保持证据引用真实）
python3 -B "$SKILL_DIR/scripts/build_deck.py" --spec /app/work/deck_spec.json --digest /app/work/paper_digest.json --out-dir /app/output --case-json /input/case.json
python3 -B "$SKILL_DIR/scripts/render_and_preview.py" --pptx /app/output/presentation.pptx --out-dir /app/output/preview --out-report /app/output/render_report.json
python3 -B "$SKILL_DIR/scripts/verify_deck.py" --out-dir /app/output --digest /app/work/paper_digest.json --case-json /input/case.json --out /app/output/verification_report.json
```

> 关键提醒：精修 `deck_spec.json` 后务必重新运行 `build_deck.py`、`render_and_preview.py` 与 `verify_deck.py`。若真实渲染 PNG 生成成功，应检查各页视觉是否遮挡/溢出/乱码，并在 `result.json.change_log` 如实记录改动。

## 异常处理速查

- **PDF 加密 (`ENCRYPTED_PDF`) / 扫描图 (`OCR_REQUIRED`)**：不可猜测正文；有 `tesseract` 时记录 OCR 来源与不确定性，否则以诚实 `partial` 报告缺口并列出受影响页码。
- **模板占位符不足 / 字体缺失**：保留母版与主题色，降级为安全新建文本框，绝不删改页脚/母版；字体缺失写入 `render_report.json` 与 `result.json.uncertainty`。
- **页数超限**：精简支撑页或合并次要实验页，严禁丢弃核心证据、局限性与结论页。

## 资源索引

- `scripts/{ppt_common,extract_paper,outline_planner,build_deck,render_and_preview,verify_deck,self_test}.py`
- `references/{narrative_and_slide_rules,evidence_grounding_protocol,pptx_editing_and_render,output_contract_checklist}.md`
- `templates/{deck_spec.template.json,evidence_map.template.csv}`
- `examples/{minimal_paper_example.md,minimal_example_readme.md}`（合成最小示例，非正式测试案例）
