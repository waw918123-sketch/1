---
name: bilingual-figure-text-correction
description: "科研绘图文字修正与中英双语排版（G04）：严格锁定案例目标语言（防止中文提示词误改英文图稿），逐字保护数字、正负号、上下标、希腊字母、SI 单位与科学限定语，基于确定性中英混排换行与 AABB 碰撞避让计算排版，支持 SVG 精确替换（非目标图形结构哈希零改动）、生图模型逐字保真重绘提示词包及可选 PIL 叠字修补，配套逐条核对表（JSON/MD/CSV）与独立核验脚本。"
---

# 科研绘图：文字修正与中英双语排版（`bilingual-figure-text-correction`）

面向错字/符号/单位修正、短标签改长标签与中英双语重排，将「核对文本与符号 → 确定性换行/字号/避让 → 精确改图或逐字保真提示词 → 逐条回读核验」固化为可复用闭环。脚本以 **Python 3 标准库** 为核心（可选 `PIL` 叠字辅助）。

## 绝对红线与预算

- **预算**：`64` 次请求 / `900s` / 单次响应含推理 `16384` tokens；先用脚本一次性完成探查、排版与校验，把生图/视觉回读次数集中在必要图稿上。
- **目标语言硬护栏**：严格只输出案例要求的语言版本（`en` / `zh` / `bilingual`），**严禁因 `task.md` 使用中文提问就擅自将要求保持英文的图稿改成中文**，也禁止额外生成未要求的语言版本。
- **科学文本零篡改、零截断**：逐字保留数字、正负号（`−` vs `+`）、小数点、上下标（`²/³/⁻/⁺/₀-₉`、`<sub>/<sup>`、LaTeX）、希腊字母（`α/β/γ/μ/Δ/±/°/×/→`）与单位大小写/词头（`µM` ≠ `mM`、`mL` ≠ `ML`、`°C`、`kg·m⁻³`）；**严禁为缩短长度删掉科学限定语**（`significant`、`approximate`、`in vitro`、`n = 5`、`p < 0.05`、`mean ± SD`、`(a.u.)`）。
- **术语不臆造**：只用输入给定的准确替换文本或已确认对照表；缺失映射时标记 `UNMAPPED_GLOSSARY` 并写入 `result.json.uncertainty`，严禁自行猜译。
- **非目标图形零改动**：除目标文字标签外，原有图形结构、颜色、坐标轴、曲线、箭头与指示关系必须保持原样；`/input/` 严格只读。

## 动态路径探测

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 标准工作流（5 步闭环）

### 1. 探查输入与早落盘 `partial` `result.json`
阅读 `/input/case.json` 与 `/input/task.md` 确认 `case_id`、`output_contract`、原图、标签表、对照表、字体与**目标语言**后运行：
```bash
python3 -B "$SKILL_DIR/scripts/inspect_labels.py" \
  --input-dir /input --work-dir /app/work --out /app/work/label_plan.json \
  --manifest /app/work/input_manifest.json --init-result /app/output/result.json
```
记录只读 SHA-256，校验语言策略与混淆/隐形字符，标记 `UNMAPPED_GLOSSARY` 与科学 token 差异，立即落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`。

### 2. 确定性换行、字号层级与碰撞避让
```bash
python3 -B "$SKILL_DIR/scripts/layout_engine.py" \
  --plan /app/work/label_plan.json --out /app/work/layout_report.json --apply-avoidance
```
按 CJK（~1.0 em）与 Latin（~0.55 em）估算宽度，禁止拆断「数字+单位」「比较符+数值」「化学式/上下标」「`mean ± SD`」；双语按主语言在上略大、次语言在下略小堆叠；检查 AABB 碰撞、受保护图形遮挡与画布越界并求解最小位移。

### 3. 执行改图（SVG 精确替换 / 位图提示词包 / 可选 `PIL`）
```bash
python3 -B "$SKILL_DIR/scripts/apply_text_edits.py" \
  --plan /app/work/label_plan.json --layout /app/work/layout_report.json \
  --out-dir /app/output --mode auto
```
- **SVG**：精确 XML `<text>/<tspan>` 替换与换行重排，保存前断言非目标图形节点规范化结构哈希 **100% 零变化**。
- **位图**：产出逐字保真生图提示词包 `edit_prompts.{json,md}`（锁定字符、关键符号 Unicode 码位、换行、字号与禁改区）；若环境有生图/编辑工具，**必须实际调用产出修改后图片**，严禁只交提示词！可选 `--mode raster_overlay`（需 `PIL`）辅助精确叠字并校验目标框外零像素变化。

### 4. 回读实测文本与核对表生成
位图生图后必须**实际查看/OCR 逐字回读**每个目标标签，写入 `/app/work/observed_labels.json`（`{"labels": [{"id": "...", "observed_text": "..."}]}`）；发现错字、漏符号、串语言或遮挡立即定向重绘（最多 2–3 轮）。然后生成核对表：
```bash
python3 -B "$SKILL_DIR/scripts/audit_labels.py" \
  --plan /app/work/label_plan.json --layout /app/work/layout_report.json \
  --edit-report /app/output/edit_report.json --edited-svg /app/output/edited_figure.svg \
  --observed-json /app/work/observed_labels.json --out-dir /app/output
```
输出 `label_audit.{json,md,csv}`；缺少位图实测回读时诚实标为 `NEEDS_VISUAL_CHECK`，绝不伪造 `PASS`。

### 5. 更新 `result.json` 并独立核验
按实际已生成产物更新 `/app/output/result.json`（保留原始 `case_id` 与全部 `output_contract` 字段，如实记录 `status`、`uncertainty` 与限制），再运行独立核验：
```bash
python3 -B "$SKILL_DIR/scripts/verify_labels.py" \
  --input-dir /input --manifest /app/work/input_manifest.json --case-json /input/case.json \
  --plan /app/work/label_plan.json --layout /app/work/layout_report.json \
  --audit /app/output/label_audit.json --result-json /app/output/result.json \
  --source-svg /input/figure.svg --edited-svg /app/output/edited_figure.svg \
  --out /app/output/verification_report.json
# 位图场景改传：--source-image <原图> --edited-image <修改图> --observed-json /app/work/observed_labels.json [--strict-visual]
```
通过返回退出码 `0`；输入篡改、语言串味、科学 token 缺失/改写、非目标图形变化、碰撞/越界或契约缺失均返回非 `0`。

## 资源索引

- `scripts/{text_common,inspect_labels,layout_engine,apply_text_edits,audit_labels,verify_labels,self_test}.py`
- `references/{language_and_glossary_rules,scientific_symbols_and_units,typography_and_collision_guide,output_contract_checklist}.md`
- `templates/{label_table.template.json,label_audit.template.md}`、`examples/`（合成最小示例，非正式测试案例）
