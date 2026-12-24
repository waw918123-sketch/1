---
name: academic-ppt-template-adaptation
description: "学术 PPT 模板与格式适配：将论文内容/草稿 PPT 真实套入指定 .pptx 模板（保留原始 slideMaster/slideLayout/theme1.xml 与占位符继承关系，python-pptx 优先 + 纯标准库 OpenXML 双通道）。支持模板结构探测与字体缺失预警、版心约束与单调字号阶梯、溢出防硬压（禁用 <10pt）、图表等比缩放零拉伸（畸变 <1%）、全册逐页批量一致性审计（标题漂移/页脚页码/WCAG 对比度/中英字体/图号交叉引用/残余占位符）、LibreOffice PDF/PNG 导出对账或诚实 SVG 回退及独立篡改核验。"
---

# 学术 PPT 模板与格式适配（`academic-ppt-template-adaptation`）

把论文材料或草稿 `.pptx` **真实套进**指定 `.pptx` 模板，确保母版/版式/占位符继承关系可查、主题色与字体原样保留、图表等比缩放零拉伸、全册每一页（绝不止前三页）格式一致，并附带逐页偏差报告与渲染核验记录。核心脚本支持 **`python-pptx` 优先 + 纯 Python 3 标准库 OpenXML 双通道**。

## 绝对红线与预算

- **预算**：`64` 次模型请求 / `900` 秒 / `16384` tokens；优先跑通最小闭环并尽早落盘诚实 `partial` `result.json`（保留原始 `case_id` 与全部 `output_contract` 键），再增量精修内容与讲稿。
- **只读与诚实**：绝不修改 `/input/` 中的源论文、草稿与目标模板（SHA-256 前后复核）；绝不覆盖或清空 `slideMaster`/`slideLayouts`/`theme1.xml`；严禁编造论文数据、基准分数或未实际发生的 PDF/PNG 渲染状态。
- **排版硬红线**：正文禁压到 `<10pt` 硬塞溢出（触发建议精简/分栏/拆页）；图表图片锁比例 `contain` 缩放（目标畸变 `<1%`，审计 `>2%` 报错）；全册逐页核对 `slideLayout` 继承、页脚/页码、标题位置漂移、中英双字体、WCAG 对比度（正文 `>=4.5:1` / 大字 `>=3:1`）、残余占位符（如 `"Click to add title"`）与图号引用一致性。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准工作流（5 步闭环）

先实际读取 `/input/case.json`、`/input/task.md` 以及源材料/模板清单，再按序执行：

```bash
# 1. 深度探测模板（母版/版式/占位符/主题色/中英字体/本机字体缺失）并尽早落盘 partial result.json
python3 -B "$SKILL_DIR/scripts/inspect_template.py" \
  --template /input/template.pptx \
  --case-json /input/case.json \
  --init-result /app/output/result.json \
  --out /app/work/template_profile.json

# 2. 按论文结构生成 content_mapping.json（参考 templates/content_mapping.template.json），或直接迁入旧 .pptx
#    --engine auto 优先 python-pptx，无库自动切纯标准库 OpenXML 克隆版式通道
python3 -B "$SKILL_DIR/scripts/adapt_deck.py" \
  --template /input/template.pptx \
  --content /app/work/content_mapping.json \
  --profile /app/work/template_profile.json \
  --case-json /input/case.json \
  --out-pptx /app/output/adapted_deck.pptx \
  --manifest /app/output/adaptation_manifest.json

# 3. 全册逐页一致性与格式量化审计 -> deviation_report.{json,md}
python3 -B "$SKILL_DIR/scripts/audit_consistency.py" \
  --pptx /app/output/adapted_deck.pptx \
  --template /input/template.pptx \
  --manifest /app/output/adaptation_manifest.json \
  --out-dir /app/output

# 4. 渲染核验：优先 LibreOffice+pdftoppm 导出真实 PDF/PNG；缺失则诚实记录 unavailable_fallback_svg 并生成 SVG 覆盖图
python3 -B "$SKILL_DIR/scripts/render_verify.py" \
  --pptx /app/output/adapted_deck.pptx \
  --out-dir /app/output \
  --report /app/output/render_report.json

# 5. 独立终检（输入/模板/母版哈希、逐页 layout 继承、零拉伸、零残余、合同键齐备；失败返回非 0）
python3 -B "$SKILL_DIR/scripts/verify_adaptation.py" \
  --pptx /app/output/adapted_deck.pptx \
  --template /input/template.pptx \
  --manifest /app/output/adaptation_manifest.json \
  --deviation /app/output/deviation_report.json \
  --render-report /app/output/render_report.json \
  --case-json /input/case.json \
  --result-json /app/output/result.json \
  --out /app/output/verification_report.json
```

> 若输入只有旧版草稿 `.pptx` 而无 JSON，可将 `--content` 直接换为 `--source-pptx /input/draft.pptx` 自动提取正文、图片与备注并套入新模板；若环境缺失 LibreOffice/中文字体，必须在 `result.json.uncertainty` 与最终说明中诚实写明回退风险与受限范围。

## 异常与降级策略

- **模板缺对应版式/占位符**：按 `TwoContent → Content → Blank` 显式降级并写入 `deviation_report`，绝不静默丢内容。
- **固定页数 vs 溢出**：若 `case.json` 锁定页数，加 `--no-split`，保留可读下限字号并在偏差报告标出待精简页；否则自动续页并更新连续页码。
- **字体缺失**：检查 `template_profile.json` 的 `font_audit`，如缺失目标东亚/拉丁字体，提示安装或同度量替代字体，避免盲目拉宽导致 PDF 导出换行错乱。

## 资源索引

- `scripts/{template_common,inspect_template,adapt_deck,audit_consistency,render_verify,verify_adaptation,self_test}.py`
- `references/{template_inheritance_spec,layout_and_typography_matrix,aspect_ratio_and_contrast_guide,output_contract_checklist}.md`
- `templates/{content_mapping.template.json,deviation_report.template.md}`
- `examples/{minimal_template_spec_example.json,minimal_example_readme.md}`（合成最小示例，非正式测试案例）
