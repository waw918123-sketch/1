# 最小调用示例说明（合成示例，非正式测试案例）

> **声明**：本目录内容仅为接口演示用的**合成最小示例**，不代表组织方正式测试案例，也不包含任何正式答案或预制评分结果。契约示例文件见 `minimal_demo/edit_ops.example.json` 与 `minimal_demo/result.example.json`。

## 1. 示例输入

- `starting_deck.pptx`：待局部编辑的 5 页 16:9 学术汇报稿（含母版、主题、页脚、第 2 页 `redraw_from_data` 柱图、第 4 页 `cite_original_only` 原图位图）。
- `minimal_edit_ops_example.json`：声明压缩第 2 页要点、将第 3 页受众备注切换为“评审专家”、互换第 4/5 页顺序，同时保留第 1 页与母版/主题不动。
- `source_anchors.json`（示例）：`{"required_tokens": ["87.3%", "81.2%", "12.5 ms", "Fig. 2", "Fig. 3"], "forbidden_values": ["87.0%"]}`。

## 2. 示例调用命令

```bash
python3 -B scripts/deck_edit.py \
  --input ./work/starting_deck.pptx \
  --ops ./examples/minimal_edit_ops_example.json \
  --out ./output/deck.pptx \
  --versions-dir ./output/versions

python3 -B scripts/deck_diff.py --after ./output/deck.pptx --versions-dir ./output/versions --out-dir ./output
python3 -B scripts/deck_render.py --input ./output/deck.pptx --before ./output/versions/v000/deck.pptx --out-dir ./output
python3 -B scripts/verify_edits.py --deck ./output/deck.pptx --versions-dir ./output/versions --out ./output/verification_report.json
```

一键回退示例：

```bash
python3 -B scripts/deck_edit.py --rollback v000 --out ./output/deck.pptx --versions-dir ./output/versions
```

## 3. 示意输出摘要（示例，非正式评测结果）

```json
{
  "passed": true,
  "untouched_verified": true,
  "master_theme_untouched": true,
  "render_status": "unavailable_fallback_svg",
  "checks_note": "有 LibreOffice/pdftoppm 时 render_status 为 rendered_pdf_png"
}
```
