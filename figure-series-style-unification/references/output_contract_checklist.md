# Harbor 交付契约检查清单（`output_contract_checklist.md`）

## 1. 运行时目录约定

- `/input`：**严格只读**，存放 `case.json`、`task.md`、已有图稿与可用素材。绝不可写入或改动；通过 `series_inventory.json` 的 `input_manifest` 与 `verify_series.py` 校验 SHA-256 不可变性。
- `/app/work`：中间探查文件（如 `series_inventory.json`）。
- `/app/output`：最终交付目录，包含 `result.json`、统一样式与映射配置、提示词包、渲染图稿及 `verification_report.json`。

## 2. `result.json` 契约与诚实性红线

1. **尽早落盘 `partial` 骨架**：运行 `series_forge.py --auto`（或 `inspect_series.py --init-result /app/output/result.json`）后立即生成包含原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`，防止预算耗尽导致空交付。
2. **字段对齐**：逐项核对 `case.json.output_contract` 中的必填字段（`required_fields`/`fields`/`properties`）与必填文件（`required_files`）。`series_forge.py` 会通过 `infer_contract_paths` 自动适配自定义路径。
3. **如实标注状态与降级**：
   - 仅当 `verify_series.py` 返回退出码 `0`（`overall_passed: true`）且必填文件齐全非空时，才可将 `status` 设为 `"completed"`。
   - 若运行环境缺失 `cairosvg`/`rsvg-convert`/`inkscape`（采用 `matplotlib` 兜底预览或无 PNG 导出）、无 `PIL`（跳过联系表与色卡合成）或输入素材文件缺失，须保留诚实的 `render_status`、`degradations` 与 `uncertainty` 说明，严禁虚构已完成位图渲染或编造检测分数。
   - 位图审计须明确写出 `sampling_backend`（`pillow` 或 `stdlib_header_only`）；`palette_swatch.png` 与 `series_contact_sheet.png` 仅允许写入运行时输出目录，绝不可放入提交包。

## 3. 提交包合规底线（仅针对提交的 Skill 包）

- 全部文件为 UTF-8 纯文本（严禁 `.pdf/.docx/.pptx/.png/.jpg/.pyc/.zip` 等二进制文件），无符号链接，无 `__pycache__`。
- 文件总数 `<= 50`，单文件 `<= 500 KB`，总计 `<= 2 MB`。
- 根目录包含 `SKILL.md`、`SUBMISSION.md`（含 `## 好任务`、`## 好作品`、`## 好效果`）与两行格式的 `GITHUB_URL.txt`。
- 严禁写入任何账号、密码、令牌、API Key 或个人宿主机绝对路径。
