---
name: academic-ppt-template-adaptation
description: "学术 PPT 模板与格式适配（v2）：通过 run_adapt.py --auto 一键递归识别任意命名的目标模板 .pptx、源草稿 .pptx 或论文 PDF/MD/TXT 与图表，真实套入母版/版式/占位符并原字节保留 slideMaster/slideLayout/theme1.xml（python-pptx 优先 + 纯标准库 OpenXML 双通道）。支持自动探测中英双字体（消除 LibreOffice 中文乱码）、母版/版式 Logo 避让、单调字号阶梯（禁 <10pt）、图表 contain 等比缩放（畸变 <1%）、全册批量一致性审计、LibreOffice PDF/PNG + pdffonts + PIL slides_overview.png 视觉质检及独立篡改终检。"
---

# 学术 PPT 模板与格式适配（`academic-ppt-template-adaptation`）

将论文材料、Markdown/JSON 提纲或旧版草稿 `.pptx` **真实套入**指定 `.pptx` 模板，确保母版/版式/占位符继承可查、主题与字体保真、图表等比零拉伸、全册每一页（绝不止前三页）一致且可复跑核验。核心脚本支持 **`python-pptx` 优先 + 纯 Python 3 标准库 OpenXML 双通道**。

## 绝对红线与预算

- **预算**：`64` 次模型请求 / `900s` / `16384` tokens；先跑 `--auto` 跑通最小闭环并尽早落盘诚实 `partial` `result.json`（保留原始 `case_id` 与全部 `output_contract` 键），再定向精修。
- **只读与零硬编码**：**严禁假设固定文件名**（如 `template.pptx`/`draft.pptx`），一律由 `run_adapt.py --auto` 递归扫描识别；严禁改动 `/input/` 或覆写 `slideMaster`/`slideLayouts`/`theme1.xml`（SHA-256 严格一致）。
- **排版与诚实红线**：正文禁压 `<10pt` 硬塞溢出（锁页数时启用 `--no-split` 并在偏差报告标待精简）；图片锁比例 `contain`（目标畸变 `<1%`，审计 `>2%` 报错）；双通道强制同时绑定 `<a:latin>` 与 `<a:ea>`；严禁编造论文数值、分数或未实际执行的 PDF/PNG 渲染状态。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准工作流（先一键闭环，再视觉回读精修）

### 1. 一键自动探测并跑通全闭环（第一优先）
```bash
python3 -B "$SKILL_DIR/scripts/run_adapt.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```
一次命令自动完成：① 递归扫描 `/input`、记录全部 SHA-256 至 `/app/work/input_manifest.json`，启发式区分目标模板 `.pptx` 与源草稿 `.pptx`（同时发现 PDF/MD/TXT/JSON/图表）；② 立即落盘保留原 `case_id` 与全部 `output_contract` 键的 `partial` `result.json`（若 `case.json`/`task.md` 锁定页数则自动启用 `--no-split`）；③ 生成 `template_profile.json` 并调用 `adapt_deck → audit_consistency → render_verify → verify_adaptation` 全闭环，输出 `adapted_deck.pptx`、`adaptation_manifest.json`、`deviation_report.{json,md}`、`render_report.json` 与 `verification_report.json`。

### 2. 视觉回读与内容精修（强制铁律，最多 2 轮）
渲染完成后，**必须实际查看** `/app/output/previews/slides_overview.png`（无 LibreOffice 时查看 `previews/deck_overview.svg` 并诚实标注未真实渲染）以及 `/app/output/deviation_report.md` 与 `render_report.json`：
- **内容与证据补齐**：检查 `/app/work/content_mapping_auto.json`，结合 `/input/` 原论文补充研究主线、讲稿备注、`source_ref` 与 `evidence_ids`，消除悬空图号（`Fig./Table/图/表`）或残余提示词；
- **版式与视觉缺陷修复**：若发现溢出、标题/页脚漂移、中文方块乱码、字体替换告警、空白/边缘裁剪页或图表拉伸，按需修改 `content_mapping.json` 后重跑定向覆盖（**最多 2 轮**）：
```bash
python3 -B "$SKILL_DIR/scripts/run_adapt.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output \
  --content /app/work/content_mapping.json
```

### 3. 独立终检与交付确认
若手动调整过产物或更新了 `result.json`，提交前必须重跑独立终检并确认退出码为 `0`：
```bash
python3 -B "$SKILL_DIR/scripts/verify_adaptation.py" \
  --pptx /app/output/adapted_deck.pptx \
  --template "$(python3 -c 'import json;print(json.load(open("/app/work/input_manifest.json"))["detected_template_pptx"])' 2>/dev/null || true)" \
  --manifest /app/output/adaptation_manifest.json \
  --deviation /app/output/deviation_report.json \
  --render-report /app/output/render_report.json \
  --input-manifest /app/work/input_manifest.json \
  --case-json /input/case.json \
  --result-json /app/output/result.json \
  --out /app/output/verification_report.json
```
*(若模板位于 `/input/` 子目录或文件名非默认，可直接以 `input_dir` 拼接 `input_manifest.json` 的 `detected_template_pptx` 或通过 `--template` 显式传入。)*

## 异常与降级策略

- **自动区分 `.pptx` 置信度偏低**：核对 `/app/work/input_manifest.json` 的 `pptx_role_scores`，必要时显式传 `--template` 与 `--source-pptx`。
- **模板仅含 `Blank` / 缺 `TwoContent`**：按 `TwoContent → Content → Blank` 显式降级，避让母版/版式固定 Logo 与页眉/页脚横条，并在 `deviation_report` 记录。
- **字体缺失或渲染工具缺失**：`adapt_deck.py` 自动探测已安装东亚/拉丁字体（`Noto Sans CJK SC`/`WenQuanYi Zen Hei`/`Microsoft YaHei`/`SimHei` + `Calibri`/`Liberation Sans`/`DejaVu Sans`）并透明记录替代映射；缺失 `libreoffice`/`pdftoppm` 时诚实输出 `unavailable_fallback_svg` 与 SVG 覆盖图，写入 `result.json.uncertainty`。

## 资源索引

- `scripts/{run_adapt,template_common,inspect_template,adapt_deck,audit_consistency,render_verify,verify_adaptation,self_test}.py`
- `references/{template_inheritance_spec,layout_and_typography_matrix,aspect_ratio_and_contrast_guide,output_contract_checklist}.md`
- `templates/{content_mapping.template.json,deviation_report.template.md}`、`examples/`（合成最小示例，非正式测试案例）
