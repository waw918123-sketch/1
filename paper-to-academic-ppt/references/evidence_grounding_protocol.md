# 页级证据锚定与事实保真协议

## 1. `evidence_refs` 必填字段

每张幻灯片至少绑定一条真实证据记录（封面页绑定论文首页/标题出处），字段如下：

| 字段 | 含义 | 示例 |
|---|---|---|
| `source_file` | 输入材料相对文件名 | `paper.pdf` 或 `paper.md` |
| `page` | 原文页码（文本文件按逻辑页） | `4` |
| `section` | 原文章节标题 | `4. Results` |
| `fig_or_table_id` | 归一化图表/公式 ID（无则留空） | `fig:2` / `table:1` / `eq:1` |
| `fig_display` | 展示用标签 | `Fig. 2` / `图 2` |
| `visual_type` | 视觉类型分类 | `schematic` / `experimental` / `table` / `equation` / `text_section` |
| `quote_anchor` | 原文关键短句或题注摘录 | `Experimental accuracy comparison curve (±0.4%)...` |
| `numbers` | 本页引用的原文数值锚点数组 | `["92.4%", "14.3 ms", "p < 0.001"]` |

导出时同步生成 `evidence_map.json`、`evidence_map.csv` 和 `evidence_map.md`，覆盖 `1..N` 全部页码。

## 2. 示意图与实验数据图严格隔离

- 题注或语义含 `overview / architecture / pipeline / framework / workflow / schematic / diagram / 示意 / 架构 / 流程 / 框架` 且不含定量实验词的图表，归类为 **`schematic`**。
- `schematic` 允许挂接于 `method` 页并显式标注 `示意图：仅展示方法/结构逻辑，非实验测量数据`（`visual_role: "schematic_not_experimental_data"`），**禁止**被当作 `result` / `comparison` 页的实验测量证据。
- 仅含 `experimental` / `table` 的图表用于支撑定量结果页主张。

## 3. 数值、单位与图表编号防篡改红线

- **禁止捏造图表号**：页面正文、演讲备注与 `evidence_map` 中出现的任何 `Fig. X / Table Y / Eq. Z / 图 X / 表 Y`，必须存在于 `paper_digest.json` 的 `known_ref_ids` 或原文语料中（子图 `fig:1a` 允许对齐基号 `fig:1`）。
- **禁止改写数值与单位**：保留原文小数位、误差范围（如 `±0.4%`）、单位（如 `ms`、`°C`、`MHz`）及统计检验形式（`p < 0.001`、`R² = 0.96`）；严禁四舍五入捏造或把他人基线数值冒充本文结果。
- **独立核验**：`verify_deck.py` 对 `evidence_map` 与 `.pptx` 正文（剔除页码、页脚来源行、汇报时长元信息）执行 `[evidence_ref_ids_exist]` 与 `[numeric_fidelity]` 强制对账，检出未在原文出现的图号或数字即返回非 0。

## 4. 未提供位图与 OCR 场景的诚实规则

- 若输入目录缺少对应图表的独立 `.png`/`.jpg` 文件，幻灯片右侧必须保留**规范证据锚点占位框**并注明原文页码，严禁自行编造“假数据图”。
- 若 PDF 文本来自 `tesseract` OCR（`OCR_USED`），必须在 `result.json.uncertainty` 中标注受影响页码并提示关键数值需人工核对。
