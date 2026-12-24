# 输出契约与异常处理检查清单

## 1. 运行产物清单（`/app/output/`）

| 文件 | 必需性 | 说明 |
|---|---|---|
| `result.json` | 必需 | 保留原始 `case_id` 与**全部 `output_contract` 键**，含诚实 `status`、`sources`、`uncertainty`、`change_log` |
| `presentation.pptx` | 必需 | 可编辑演示文稿，含分离式 `notesSlide` 演讲备注 |
| `evidence_map.{json,csv,md}` | 必需 | 页码 ↔ 主张 ↔ 源文件 ↔ 章节/页码 ↔ 图表号 ↔ 原文关键数字 ↔ 备注重叠率 |
| `deck_spec_applied.json` | 推荐 | 实际应用到 `.pptx` 的页规格与字号/缩字号/嵌入图片记录 |
| `build_manifest.json` | 推荐 | 后端模式、模板继承状态、输入 SHA-256 基线、工具快照 |
| `render_report.json` + `preview/` | 必需 | 真实 PDF/PNG（或诚实标记的 `unavailable_fallback_svg` 线框 SVG）及字体审计结果 |
| `verification_report.json` | 必需 | `verify_deck.py` 独立核验报告（`overall_passed`, `errors`, `warnings`, `checks`） |

## 2. 早落盘与状态诚实性规则

- 执行 `extract_paper.py --init-result /app/output/result.json` 后立即落盘 `status: "partial"` 的 `result.json` 骨架，防止中途超时丢失 `case_id` 与契约键。
- 仅当真实完成 PDF+PNG 渲染**且**无 `ENCRYPTED_PDF` / `PDF_TOOL_MISSING` / `OCR_REQUIRED` 致命缺口时，才将 `status` 更新为 `"complete"`；否则诚实保留 `"partial"` 并在 `uncertainty` 中逐条说明限制。
- 严禁在 `result.json`、`SUBMISSION.md` 或任何日志中写入伪造的基准分数、未实际执行的检查结论、账号凭证或环境变量密钥。

## 3. 常见异常及处置策略

| 异常代码 / 场景 | 识别方式 | 正确处置 |
|---|---|---|
| `ENCRYPTED_PDF` | `pdftotext` / `fitz` / `pypdf` 报错需密码 | 立即停止猜内容，写入 `uncertainty`，以诚实 `partial` 上报 |
| `OCR_REQUIRED` | 单页有效非空白字符 `< 40` | 有 `tesseract` + 渲染器时自动执行 OCR 并标 `OCR_USED`；否则列出缺口页码 |
| `PDF_TOOL_MISSING` | 无任何 PDF 提取库与命令行 | 诚实标记缺工具，不捏造正文；仅处理其余可读文本文件 |
| 模板占位符不足 / 异常 | `python-pptx` 异常或无正文占位符 | 保留母版/主题，降级为安全新建文本框或 `stdlib_openxml_template_inherit` 并记 `fallback_note` |
| 字体缺失 | `fc-list` 检出 `missing_fonts` | 在 `render_report.json` 与 `result.json.uncertainty` 明确提示可能产生字体替换与行高漂移 |
| 页数超限 | `actual_slide_count > max_slides` | 精简/合并次要支撑页，保住主线必需页（问题/方法/核心结果/局限/结论） |
| 渲染器缺失 | 无 `libreoffice`/`soffice` | 诚实写 `render_status: "unavailable_fallback_svg"` 并生成 XML 反解析 SVG 线框 |

## 4. 提交前合规自检（Skill 包）

- 全包均为 UTF-8 纯文本（无 `.pdf/.docx/.pptx/.png/.jpg/.pyc/.zip` 等二进制文件、无符号链接）；
- 文件数 `<= 50`，单文件 `<= 500KB`，总大小 `<= 2MB`；
- 无 `__pycache__`、无个人绝对路径、无 `PLAYGROUND_TOKEN` 等凭证；
- `GITHUB_URL.txt` 严格两行，`SUBMISSION.md` 含 `## 好任务`、`## 好作品`、`## 好效果` 三节。
