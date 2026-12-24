---
name: academic-ppt-generation-editing
description: "学术 PPT 生成与精准局部编辑：支持从提纲/源数据生成可编辑 16:9 .pptx，以及对既有演示稿执行局部安全编辑（替换、要点压缩、备注扩写、受众改写、重排、增删页、图注更新、等比换图）。内置 python-pptx 优先 + 纯标准库 OpenXML 双通道、字节级保护未编辑页与母版/主题、chart_policy 数据绑定护栏、版本快照与一键回退、逐页 diff、渲染降级诚实 SVG 线框与独立核验。"
---

# 学术 PPT 生成与编辑（`academic-ppt-generation-editing`）

聚焦**既有 `.pptx` 演示稿的精准局部编辑、多轮版本管理与证据一致性护栏**，同时覆盖从提纲与真实数据表生成可编辑 16:9 演示稿骨架。所有核心脚本在缺失第三方库时可通过 **Python 3 标准库 OpenXML** 独立运行；在评测容器装有 `python-pptx` / `libreoffice` / `pdftoppm` / `PIL` 时自动启用增强通道。

## 绝对红线与预算

- **执行预算**：`64` 次模型请求 / `900` 秒 / `16384` tokens（含推理）。优先运行脚本批处理完成解析、编辑、diff 与核验，避免整稿反复重写消耗配额。
- **只读与早落盘**：绝不修改 `/input/`；读取 `/input/case.json` 与 `task.md` 真实内容，**第一步即落盘保留原始 `case_id` 和全部 `output_contract` 键的诚实 `partial` `result.json` 骨架**，随后增量完善。
- **母版与未编辑页硬保护**：`slideMasters/`、`slideLayouts/`、`theme/`、`notesMasters/` 与非目标页 XML 在局部编辑中必须**字节级零变更**；重排页面仅调整 `presentation.xml` 的 `sldIdLst` 顺序。
- **数值与引用零臆造**：严禁编造数据、按印象取整（如 `87.3%`→`87%`）或丢弃图表/表格引用编号（`Fig. 3`、`Table 1`）。
- **图表策略二分**：`redraw_from_data` 必须绑定真实 CSV/JSON 数据表或明确数据序列；位图/无原始数据的图一律标 `cite_original_only`，严禁凭空臆造曲线。
- **诚实渲染状态**：仅当 `libreoffice`/`soffice` + `pdftoppm` 实际导出 PDF/PNG 成功才报 `rendered_pdf_png`；缺失工具时必须报 `unavailable_fallback_svg` 并附带 SVG 线框预览与不确定性说明。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准工作流（先探测与落盘骨架 → 生成或局部编辑 → 差异报告 → 渲染检查 → 独立核验）

### 1. 环境探测、输入指纹与 `partial` `result.json` 骨架

```bash
python3 -B -c "import sys, json; from pathlib import Path; sys.path.insert(0, '$SKILL_DIR/scripts'); import deck_io; env=deck_io.probe_environment(); scan=deck_io.scan_input_dir(Path('/input')); deck_io.atomic_write_json(Path('/app/work/env.json'), env); deck_io.atomic_write_json(Path('/app/work/input_hashes.json'), scan); deck_io.init_result_skeleton(Path('/input/case.json'), Path('/app/output/result.json'), 'partial'); print(json.dumps(env, ensure_ascii=False))"
```

### 2A. 从提纲与真实数据表生成初始可编辑 `.pptx`（按需）

```bash
python3 -B "$SKILL_DIR/scripts/deck_generate.py" \
  --outline /app/work/deck_outline.json \
  --out /app/output/deck.pptx \
  --manifest-dir /app/output
```

### 2B. 对既有 `.pptx` 执行声明式局部编辑（自动保存 `versions/vNNN/` 快照）

先按 `references/editing_ops_spec.md` 与 `templates/edit_ops.template.json` 编写 `/app/work/edit_ops.json`，支持 `replace_text`、`compress_bullets`、`update_notes`、`expand_notes`、`retarget_audience`、`reorder_slides`、`add_slide`、`delete_slide`、`update_chart_caption`、`swap_image_keep_aspect`：

```bash
python3 -B "$SKILL_DIR/scripts/deck_edit.py" \
  --input /app/work/starting_deck.pptx \
  --ops /app/work/edit_ops.json \
  --out /app/output/deck.pptx \
  --versions-dir /app/output/versions \
  --chart-manifest /app/output/chart_manifest.json
```

**一键回退到任意历史版本（字节级 SHA-256 还原）**：

```bash
python3 -B "$SKILL_DIR/scripts/deck_edit.py" \
  --rollback v000 \
  --out /app/output/deck.pptx \
  --versions-dir /app/output/versions
```

### 3. 生成逐页差异报告、渲染预览与独立核验

```bash
python3 -B "$SKILL_DIR/scripts/deck_diff.py" --after /app/output/deck.pptx --versions-dir /app/output/versions --out-dir /app/output
python3 -B "$SKILL_DIR/scripts/deck_render.py" --input /app/output/deck.pptx --before /app/output/versions/v000/deck.pptx --out-dir /app/output
python3 -B "$SKILL_DIR/scripts/verify_edits.py" \
  --deck /app/output/deck.pptx \
  --versions-dir /app/output/versions \
  --source-anchors /app/work/source_anchors.json \
  --input-dir /input --input-hashes /app/work/input_hashes.json \
  --case-json /input/case.json --result-json /app/output/result.json \
  --out /app/output/verification_report.json
```

> 核验通过（退出码 `0`）后更新 `/app/output/result.json`（保留真实 `sources`、`uncertainty`、`change_records` 与渲染状态）。若 `verify_edits.py` 退出码非 `0`，先修复违规页或回退版本，严禁忽略报错交付。

## 适用边界与资源索引

- **适用**：学术汇报/组会/答辩/评审 PPT 骨架生成、既有 `.pptx` 局部安全编辑、多轮迭代 diff 与回退、图表策略绑定与导出核查。
- **不适用**：论文全文深度综述、科研绘图算法设计、独立语言润色或替代 Office 排版软件。
- **脚本**：`scripts/{deck_io,deck_generate,deck_edit,deck_diff,deck_render,verify_edits,self_test}.py`
- **规范/模板/示例**：`references/{editing_ops_spec,audience_and_compression_rules,versioning_and_chart_policy,output_contract_checklist}.md`、`templates/{edit_ops,deck_outline}.template.json`、`examples/`（合成最小示例，非正式测试案例）
