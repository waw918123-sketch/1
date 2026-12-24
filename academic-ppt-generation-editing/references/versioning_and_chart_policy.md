# 版本管理、母版硬保护与图表策略规范

## 1. 多轮快照与一键回退（`versions/`）

每次调用 `deck_edit.py` 自动维护以下结构：

- `versions/v000/deck.pptx`：首次编辑前自动备份的不可变基准稿（及当时的 `chart_manifest.json`）。
- `versions/v001/deck.pptx` … `vNNN/deck.pptx`：每轮编辑成功并通过完整性校验后的完整快照。
- `versions/manifest.json`：按时间顺序记录 `version_id`、`parent_version`、`action`（`baseline` / `edit` / `rollback`）、`reason`、`deck_sha256`、`slide_ids`、`target_slide_ids`、`touched_parts`、`deleted_parts`、`protected_hashes`。

**回退保证**：
执行 `--rollback v000` 时，脚本会先核对目标快照文件自身的 SHA-256，再原子恢复目标 `.pptx` 与对应 `chart_manifest.json`，并追加一条 `action: "rollback"` 审计记录，确保历史链路不断裂。

## 2. 稳定 `slide_id` 追踪与母版零变更

- 所有页面对齐以 `ppt/presentation.xml` 中的 `p:sldId/@id` 为主键，因此即使执行 `reorder_slides`、`add_slide` 或 `delete_slide`，`deck_diff.py` 与 `verify_edits.py` 仍能准确核验非目标页 XML 是否字节级零变更。
- 写回 ZIP 时，未触及的部件直接拷贝原始 `bytes` 与 `ZipInfo` 压缩属性，避免整体 re-save 导致 `slideMaster`、`slideLayout`、`theme`、字体或页脚产生无关抖动。
- 注意：执行 `reorder_slides` 时，为严守“未编辑页字节级零变更”，默认不静默修改其他页内的静态页码文本框；若案例明确要求重编静态页码，应在 diff 说明中显式记录。

## 3. 图表策略二分（`chart_policy`）

| 策略 | 适用场景 | 必需字段 | 禁止行为 |
|---|---|---|---|
| `redraw_from_data` | 论文附件或输入目录提供真实 CSV/JSON/表格数据 | `source_data`（真实文件路径）或经核对的 `data` + `source_ref` | 严禁使用空数据、随机模拟值或占位曲线 |
| `cite_original_only` | 原图为扫描/渲染位图、显微图、热图等，无原始数值表 | `source_ref`、`reason`（可选原图 `image_path`） | 严禁臆造坐标轴/数据点重绘；严禁拉伸变形 |

当 `deck_generate.py` 无 `python-pptx` 时使用纯标准库 OpenXML 写入含真实 `<c:strLit>` / `<c:numLit>` 数据点缓存的 `<c:chartSpace>`，并在 `chart_manifest.json` 中诚实标注 `backend: "stdlib_openxml_inline_cache"`；有 `python-pptx` 时优先生成带内嵌工作簿的原生图表。
