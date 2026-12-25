---
name: academic-ppt-generation-editing
description: "学术 PPT 生成与精准局部编辑：一键扫描乱序输入并生成/解析 16:9 可编辑 .pptx，支持 10 类局部编辑（含表格替换、压缩保数值、备注改受众、重排、增删页、图注更新、等比换图），保护母版与未编辑页字节级零变更，内置双字体绑定、chart_policy 护栏、版本回退、视觉对比图合成与分级核验。"
---

# 学术 PPT 生成与编辑（`academic-ppt-generation-editing`）

聚焦既有 `.pptx` 的精准局部编辑、多轮版本管理与证据一致性，并支持从真实材料/CSV 生成 16:9 可编辑演示稿。由 `scripts/run_case.py` 一站式驱动；缺失第三方库时自动降级为 **Python 3 纯标准库 OpenXML**。

## 红线与预算

- **预算**：`64` 次请求 / `900s` / `16384` tokens；批处理跑脚本，避免整稿反复重写。
- **只读与早落盘**：绝不修改 `/input/`；首步即落盘含原始 `case_id` 与全部必交 `output_contract` 键的诚实 `partial` `result.json`。
- **字节级保护**：`slideMasters/`、`slideLayouts/`、`theme/`、`notesMasters/` 与非目标页 XML 零变更；重排仅改 `presentation.xml` 的 `sldIdLst`。
- **证据与图表红线**：严禁编造数据、取整（`87.3%`→`87%`）或丢引用（`Fig. 3`）；`redraw_from_data` 必绑真数据，无数据位图一律 `cite_original_only`。
- **双字体与诚实渲染**：Run 同步绑定 `a:latin`+`a:ea`（`a:solidFill` 先于字体）；仅实测导出成功才报 `rendered_pdf_png`，否则诚实报 `unavailable_fallback_svg`。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准 4 步闭环

1. **读 `/input/case.json` 与 `task.md`**：确认 `case_id`、`output_contract` 必交键、目标页与保留约束。
2. **跑 `run_case.py --auto`**（盘点/备份 `v000` 并早落盘 `partial` `result.json` + `deck_inventory.{json,md}`；无起始稿时从真实材料/CSV 自动生成骨架）：
   ```bash
   python3 -B "$SKILL_DIR/scripts/run_case.py" --auto \
     --input-dir /input --work-dir /app/work --out-dir /app/output
   ```
3. **写精简 `edit_ops.json` 并跑 `run_case.py --ops`**：按 `deck_inventory.md` 中的稳定 `slide_id` 定位（操作字段见 `references/editing_ops_spec.md`），一键串联 `deck_edit → deck_diff → deck_render → result.json → verify_edits`：
   ```bash
   python3 -B "$SKILL_DIR/scripts/run_case.py" \
     --ops /app/work/edit_ops.json \
     --input-dir /input --work-dir /app/work --out-dir /app/output
   ```
   需回退时执行：`python3 -B "$SKILL_DIR/scripts/run_case.py" --rollback v000 --input-dir /input --work-dir /app/work --out-dir /app/output`。
4. **目视核对与交付门禁**：亲眼查看 `before_after_diff.png` / `slides_overview.png`（确认无乱码/方块/溢出/裁切/空白页），核对 `result.json` 键齐全并确认 `verify_edits.py` 退出码 `0`：
   - **`ERROR`（退出码 `1`，必阻断）**：输入 SHA-256 被改、母版/非目标页变更、ZIP/XML/`.rels` 损坏、关键数字取整、`Fig.` 引用丢失、`cite_original_only` 臆造重绘、快照/diff 不一致、缺 `case_id`/必交契约键。
   - **`WARNING`（退出码 `0`，仅记录不阻断）**：`render_report` 缺失或 SVG 降级、轻微字号/行宽估算差异、未指定 `source_anchors`、`chart_manifest` 可选字段或定制 `output_contract` 元说明键缺失。
   - 存在真问题时最多做 **2 轮**定向修正或一键 `--rollback v000`。

## 独立核验（可选复核）

```bash
python3 -B "$SKILL_DIR/scripts/verify_edits.py" \
  --deck /app/output/deck.pptx --versions-dir /app/output/versions \
  --input-dir /input --input-hashes /app/work/input_hashes.json \
  --case-json /input/case.json --result-json /app/output/result.json \
  --out /app/output/verification_report.json
```

## 边界与资源索引

- **适用/不适用**：适用于学术汇报骨架生成、既有 `.pptx` 精准局部编辑、多轮 diff/回退与图表绑定核查；不负责论文综述、绘图算法设计、纯语言润色或 Office 软件替代。
- **核心资源**：`scripts/{run_case,deck_io,deck_generate,deck_edit,deck_diff,deck_render,verify_edits,self_test}.py`、`references/{editing_ops_spec,audience_and_compression_rules,versioning_and_chart_policy,output_contract_checklist}.md`、`templates/*.template.json`、`examples/minimal_demo/`（合成示例，非正式测试案例）。
