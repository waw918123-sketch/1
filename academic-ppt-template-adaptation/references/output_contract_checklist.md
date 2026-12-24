# 运行输出合同与复核检查清单

在提交 `/app/output/` 最终产物前，逐项核对以下内容（结合 `verify_adaptation.py` 自动检查）：

## 1. 必备输出文件

- [ ] `/app/output/adapted_deck.pptx`：可打开、可编辑的最终演示文稿（真实套用指定模板）
- [ ] `/app/output/adaptation_manifest.json`：输入与模板 SHA-256、使用引擎、逐页版式映射、图片 `contain` 参数与降级记录
- [ ] `/app/output/deviation_report.json` 与 `deviation_report.md`：全册逐页一致性与偏差报告
- [ ] `/app/output/render_report.json`：真实 PDF/PNG 导出记录（或诚实 `unavailable_fallback_svg` 说明）及页数核对
- [ ] `/app/output/verification_report.json`：独立终检报告（`overall_status == "pass"`）
- [ ] `/app/output/result.json`：保留原始 `case_id` 与 `case.json.output_contract` **全部键**，含诚实 `status`、`sources`、`uncertainty`、`change_records`

## 2. 六类核心要素核对

1. **论文主线**：研究问题、方法、核心结果、限制/不确定性逻辑贯通，无编造数字或单位。
2. **页结构**：覆盖封面 → 背景 → 方法 → 结果 → 结论主要页型，每一页均继承模板真实 `slideLayout`。
3. **图表引用**：每张图等比缩放（畸变 `<1%`），图注清晰，正文引用的 `Fig. X`/`图 X`/`Table X`/`表 X` 全部对账无悬空。
4. **讲解逻辑**：每页保留讲稿备注（`notes`）与源材料定位（`source_ref` / `evidence_ids`）。
5. **模板约束**：母版与 `theme1.xml` SHA-256 零改动；全册页脚/页码连续一致；标题 bbox 零大幅漂移；零 `<10pt` 正文；零残余 `"Click to add title"`；对比度达 WCAG AA。
6. **导出渲染**：若环境具备 LibreOffice，导出 PDF/PNG 与 `.pptx` 页数严格一致并核查 `pdffonts` 字体替换；若缺失则诚实记录未真实渲染与 SVG 回退局限。

## 3. 安全与合规

- [ ] `/input/` 原文件 SHA-256 未改变；
- [ ] 未在任何报告或 `result.json` 中虚构平台分数、模型能力或未执行过的渲染/校验步骤；
- [ ] 若存在无法解决的偏差（如固定页数下文字溢出、高风险字体缺失），已在 `deviation_report` 与 `result.json.uncertainty` 中明确披露。
