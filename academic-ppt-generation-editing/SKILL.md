---
name: academic-ppt-generation-editing
description: "学术 PPT 生成与精准局部编辑：一键扫描乱序输入并生成/解析 16:9 可编辑 .pptx，支持 10 类外科手术式局部编辑（替换含表格、要点压缩保数值、备注扩写、受众改写、重排、增删页、图注更新、等比换图）。内置 python-pptx（模板继承/原生工作簿图表）+ 纯标准库 OpenXML 双通道、中英双字体 a:ea+a:latin 自动探测绑定、未编辑页与母版字节级零变更保护、chart_policy 数据绑定护栏、版本快照一键回退、视觉总览/前后对比图合成与独立核验。"
---

# 学术 PPT 生成与编辑（`academic-ppt-generation-editing`）

聚焦**既有 `.pptx` 的精准局部编辑、多轮版本管理与证据一致性护栏**，并支持从提纲/论文材料/真实 CSV 生成学术级 16:9 可编辑演示稿。全链路以 `scripts/run_case.py` 一站式驱动；缺失第三方库时自动降级到 **Python 3 纯标准库 OpenXML**，容器具备 `python-pptx` / `libreoffice` / `pdftoppm` / `PIL` 时自动启用增强通道。

## 绝对红线与预算

- **预算**：`64` 次请求 / `900s` / `16384` tokens；优先批处理跑脚本，避免整稿反复重写。
- **只读与早落盘**：绝不修改 `/input/`；首步即落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`。
- **母版与未编辑页硬保护**：`slideMasters/`、`slideLayouts/`、`theme/`、`notesMasters/` 与非目标页 XML **字节级零变更**；重排仅改 `presentation.xml` 的 `sldIdLst`。
- **数值/引用/图表红线**：严禁编造数据、取整（`87.3%`→`87%`）或丢引用（`Fig. 3`）；`redraw_from_data` 必绑真数据，无原始数据的位图一律 `cite_original_only`。
- **双字体与诚实渲染**：新增/改写 Run 同步绑定 `a:latin` + `a:ea`（`a:solidFill` 先于字体）；仅当 `libreoffice`/`soffice` + `pdftoppm` 实测导出成功才报 `rendered_pdf_png`，否则诚实报 `unavailable_fallback_svg`。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准 3 步闭环

### 1. 一键探测、指纹落盘、清单导出或生成初稿（`--auto`）

```bash
python3 -B "$SKILL_DIR/scripts/run_case.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```

自动递归扫描 `/input`（容忍多层/乱序目录），识别 `case.json`、`task.md`、起始/模板 `.pptx`、提纲 JSON、论文 PDF/MD/TXT、CSV/JSON 数据表与位图；探测中英双字体与输入 SHA-256；立刻落盘诚实 `partial` `result.json`；有起始 `.pptx` 时保存 **`v000` 快照**并导出逐页结构清单 **`/app/work/deck_inventory.{json,md}`**（含 `slide_id`/标题/要点/图表/备注/字节哈希）；无起始 `.pptx` 时基于真实材料/CSV 生成初始 `.pptx` 与预览。

### 2. 按 `task.md` + `deck_inventory.md` 写精简 `edit_ops.json` 并一键执行

按 `references/editing_ops_spec.md` 编写 `/app/work/edit_ops.json`（支持 `replace_text` 含表格、`compress_bullets`、`update_notes`、`expand_notes`、`retarget_audience`、`reorder_slides`、`add_slide`、`delete_slide`、`update_chart_caption`、`swap_image_keep_aspect` 10 类操作；推荐用稳定 `slide_id` 定位）：

```bash
python3 -B "$SKILL_DIR/scripts/run_case.py" \
  --ops /app/work/edit_ops.json \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```

自动串联：`deck_edit`（自动写入 `versions/vNNN/`）→ `deck_diff`（`slide_diff.{json,md}` + `change_log.{json,md}`）→ `deck_render`（导出 PDF/PNG、空白页检测、合成 **`slides_overview.png`** 与 **`before_after_diff.png`**；缺工具则降级 SVG 线框）→ 更新 `result.json` → `verify_edits`。

- **目视复核与定向修正**：若存在 `slides_overview.png` / `before_after_diff.png`，实际查看确认无乱码/方块/溢出/裁切/空白页；有问题最多做 **2 轮**定向修正（或 `--rollback v000` 一键按 SHA-256 还原）。

```bash
python3 -B "$SKILL_DIR/scripts/run_case.py" --rollback v000 \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```

### 3. 独立核验必过（退出码 `0`）

`run_case.py --ops` 已内置调用 `verify_edits.py`；单独复核或加 `--source-anchors` / `--expected-untouched` 可跑 `python3 -B "$SKILL_DIR/scripts/verify_edits.py" --deck /app/output/deck.pptx --versions-dir /app/output/versions --input-dir /input --input-hashes /app/work/input_hashes.json --case-json /input/case.json --result-json /app/output/result.json --out /app/output/verification_report.json`。核验涵盖输入不可变、ZIP/XML/`.rels` 完整性、母版与非目标页零变更、数字零取整、引用不丢、`chart_policy` 合规、快照/diff 一致与契约完整（8 类负向篡改均硬拦截），**非 `0` 退出码严禁交付**。

## 适用边界与资源索引

- **适用**：学术汇报/组会/答辩/评审 PPT 骨架生成、既有 `.pptx` 局部安全编辑、多轮迭代 diff/回退、图表数据绑定与导出核查。
- **不适用**：论文全文深度综述、科研绘图算法设计、纯语言润色或替代 Office 排版软件。
- **脚本**：`scripts/{run_case,deck_io,deck_generate,deck_edit,deck_diff,deck_render,verify_edits,self_test}.py`
- **规范/模板/示例**：`references/{editing_ops_spec,audience_and_compression_rules,versioning_and_chart_policy,output_contract_checklist}.md`、`templates/{edit_ops,deck_outline}.template.json`、`examples/`（合成最小示例，非正式案例）
