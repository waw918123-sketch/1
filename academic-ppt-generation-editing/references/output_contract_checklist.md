# 输出契约与独立复核清单

## 1. `/app/output/result.json` 必备字段

- `case_id`：与 `/input/case.json` 完全一致（绝不改写或占位）。
- `status`：诚实状态（初版落盘用 `partial`；全部核验及渲染均完成方可升级为 `completed`；缺少 LibreOffice 仅出 SVG 线框时建议保留 `partial` 并注明原因）。
- `output_contract` 全部原始键：初始化脚本 `deck_io.init_result_skeleton()` 自动保留，严禁删除或拼错键名。
- `sources`：实际读取的输入文件、数据表与原图定位列表。
- `uncertainty`：明确披露缺图、位图无法取数、渲染工具缺失（`unavailable_fallback_svg`）、字体替换风险与未验证范围。
- `change_records`：来自 `change_log.json` 的版本迭代摘要（含 `version_id`、`reason`、`deck_sha256`）。

## 2. 推荐产出物清单

- `deck.pptx`：最终可编辑 16:9 演示稿（经 `validate_pptx_integrity` 校验）。
- `chart_manifest.json`：每个图表的 `chart_policy`、真实 `source_data` 或原图引用原因。
- `versions/manifest.json` 及 `versions/vNNN/deck.pptx`：基准与各轮快照。
- `slide_diff.{json,md}` 与 `change_log.{json,md}`：逐页结构化差异与审计日志。
- `deck_inventory.{json,md}`：逐页 `slide_id`/标题/要点/图表/表格/备注/字节哈希清单（位于 `work/` 与最终 `output/`）。
- `render_report.json` + PDF/PNG、`slides_overview.png`、`before_after_diff.png`（`rendered_pdf_png`）或 SVG 线框（`unavailable_fallback_svg`）。
- `verification_report.json`：`verify_edits.py` 独立核验报告（退出码 `0`）。

## 3. 交付前 6 项自检

1. `/input/` 所有文件 SHA-256 未变。
2. `verification_report.json` 中 `passed == true`（母版零变更、非目标页零变更、无疑似数字取整、无引用丢失、无臆造图表）。
3. `render_report.json` 诚实反映真实工具状态，无伪造 PDF/PNG。
4. 若使用 SVG 线框降级预览，检查 `layout_warnings` 中是否存在 `out_of_bounds`、`text_overflow_estimated` 或 `aspect_ratio_distortion`。
5. 若存在多轮修改，抽查 `--rollback v000` 可正常还原基准哈希。
6. 无任何个人绝对路径、凭证、临时缓存或未声明文件混入交付产物。
