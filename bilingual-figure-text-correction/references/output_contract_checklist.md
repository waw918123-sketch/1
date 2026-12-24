# Harbor 输出契约与验收核对清单

## 1. 交付产物检查

- [ ] `/app/output/result.json`：有效 UTF-8 JSON，保留 `/input/case.json` 原始 `case_id`，覆盖 `output_contract` 规定的全部字段；`status`、`verification_status`、`uncertainty` 与 `limitations` 如实反映真实运行状态。
- [ ] **实际修改后的图稿**：严格仅交付案例要求的语言版本（`en` / `zh` / `bilingual`），禁止只交付文字建议而漏生图，禁止额外生成未要求的语言版本。
- [ ] **标签核对结果**：`/app/output/label_audit.json`、`label_audit.md`、`label_audit.csv`（全部非空且UTF-8）。
- [ ] **独立核验报告**：`/app/output/verification_report.json`（退出码 `0` 表示 `PASS`；存在失败返回非 `0`）。
- [ ] （位图输入时）`/app/output/edit_prompts.json` 与 `edit_prompts.md`、逐字回读文件 `/app/work/observed_labels.json`。

## 2. 真实性与红线检查

- [ ] 输入目录 `/input/` 所有文件 SHA-256 与启动快照完全一致（零修改、零删减、零新增）。
- [ ] 缺失的中英术语对照项已标 `UNMAPPED_GLOSSARY` 并记录在 `result.json.uncertainty`，未自行猜译。
- [ ] 位图尚未进行视觉/OCR 逐字回读前，状态如实标为 `NEEDS_VISUAL_CHECK`，绝不伪造 `PASS`。
- [ ] SVG 非目标图形规范化结构哈希修改前后 100% 一致；位图模式若用 `PIL` 修补，记录目标框外变更像素数。
- [ ] 产物、日志与 `SUBMISSION.md` 中不含任何 API Key、令牌、账号或个人隐私绝对路径。
