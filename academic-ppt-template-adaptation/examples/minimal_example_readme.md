# 最小调用示例说明（合成示例，非正式测试案例）

> 本目录仅演示输入结构与命令行接口，不包含任何正式评测案例、白板或预制答案。

## 1. 输入准备

- 目标模板：任意真实包含 `slideMaster`、`slideLayout` 与 `theme1.xml` 的 `.pptx` 模板；
- 内容源（三选一）：
  1. 结构化 JSON：参考同目录 [minimal_template_spec_example.json](minimal_template_spec_example.json)（需把 `path/to/synthetic_fig1.png` 替换为实际图像路径）；
  2. Markdown 提纲（以 `---` 或 `## ` 分页，`![图注](图路径)`，`> notes: 备注`）；
  3. 旧版草稿 `.pptx`（通过 `--source-pptx` 自动提取文本、图片与演讲者备注）。

## 2. 一键端到端调用流程

```bash
SKILL_DIR="."
python3 -B "$SKILL_DIR/scripts/inspect_template.py" \
  --template template.pptx \
  --case-json case.json \
  --init-result output/result.json \
  --out work/template_profile.json

python3 -B "$SKILL_DIR/scripts/adapt_deck.py" \
  --template template.pptx \
  --content "$SKILL_DIR/examples/minimal_template_spec_example.json" \
  --profile work/template_profile.json \
  --case-json case.json \
  --out-pptx output/adapted_deck.pptx \
  --manifest output/adaptation_manifest.json

python3 -B "$SKILL_DIR/scripts/audit_consistency.py" \
  --pptx output/adapted_deck.pptx \
  --template template.pptx \
  --manifest output/adaptation_manifest.json \
  --out-dir output

python3 -B "$SKILL_DIR/scripts/render_verify.py" \
  --pptx output/adapted_deck.pptx \
  --out-dir output \
  --report output/render_report.json

python3 -B "$SKILL_DIR/scripts/verify_adaptation.py" \
  --pptx output/adapted_deck.pptx \
  --template template.pptx \
  --manifest output/adaptation_manifest.json \
  --deviation output/deviation_report.json \
  --render-report output/render_report.json \
  --case-json case.json \
  --result-json output/result.json \
  --out output/verification_report.json
```

## 3. 预期示意输出

- `output/adapted_deck.pptx`：3 页可编辑文稿，每一页均继承目标模板 `slideLayout`，母版与主题 SHA-256 不变；
- `output/deviation_report.{json,md}`：逐页表列出 `layout_inherited`、字号阶梯、页脚/页码、图片畸变百分比及偏差明细；
- `output/render_report.json`：含 LibreOffice 时为 `rendered_ok` 并附 PDF/PNG，缺失时诚实输出 `unavailable_fallback_svg` 与 `previews/*.svg` 版心覆盖图；
- `output/verification_report.json`：`overall_status == "pass"` 且返回退出码 `0`。
- 契约字段形态示意：见 [minimal_demo/result.example.json](minimal_demo/result.example.json)（合成示例，非正式测试案例，示意 `output_contract` 与 `deviation_summary` 字段）。

## 4. 离线全链路自测

如需在无任何外部依赖与输入文件的情况下验证全流程及 8 类负向篡改拦截能力：

```bash
python3 -B scripts/self_test.py
```

自测仅在系统临时目录合成模板、PNG 与测试内容，不会向 Skill 目录写入任何二进制或临时文件。
