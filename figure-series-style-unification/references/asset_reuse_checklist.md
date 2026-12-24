# 素材复用与变更控制清单（`asset_reuse_checklist.md`）

## 1. 素材登记与对象绑定

- 每个输入指定的对象或素材必须在 `asset_mapping.json` 的 `assets` 表中唯一登记 `asset_id`、`semantic_label`、`path`、`icon_shape`、`color_role`、`bound_color` 与 `forbidden_substitutions`。
- 若 `path` 指向的本地素材文件缺失，`inspect_series.py` 必须把该路径写入 `uncertainty`，不得静默假装已读取或私自用无关图标顶替。
- 同类对象跨图复用时，必须保持完全一致的 `icon_shape`、`color_role` 与 `bound_color`；禁用替换清单（`forbidden_substitutions`）中的对象不得出现在提示词正向描述或图稿中。

## 2. 数量与标签精确核对

- 每张图稿在 `figure_mappings[fid]` 中记录 `expected_node_count`、`expected_edge_count`、`asset_counts` 与 `node_bindings`。
- `render_series_svg.py` 与 `series_forge.py --auto` **默认开启真实素材内联/嵌入**：SVG 素材清洗重着色后内联为 `<g data-asset-embedded="svg">`，PNG/JPG/WebP 素材等比 `data URI` 内联为 `<image data-asset-embedded="raster_data_uri">`，严禁退化为空占位框；本地素材缺失时诚实标记 `fallback_missing` 并记入 `uncertainty`/`degradations`。
- 核验阶段必须同时对照原始输入（`case.json`、`series_inventory.json` 与归一化源 SVG）及实际图稿，确保：
  - 无漏画指定节点或素材，且本地存在素材已真实嵌入；
  - 无多造未指定素材；
  - 中文标签、英文缩写、数值与物理单位（如 `μM`、`kDa`、`mL/min`、`°C`、`n = 12`）零篡改。

## 3. 新增（`--extend`）与替换（`--replace`）控制

1. **新增图稿（`--extend`）**：传入 `--base-style` 与 `--base-mapping`，仅登记新增的 `figure_id`；`rules_sha256` 及既有图稿 `entry_sha256` 必须保持不变；新增素材只能追加，不得改动既有素材定义。
2. **替换图稿（`--replace --target <fig_id>`）**：仅允许更新目标 `<fig_id>` 的映射与图稿；非目标图稿映射哈希与全局 `rules_sha256` 必须 100% 锁定。
3. **验证命令**：推荐使用 `series_forge.py --extend/--replace` 自动锁死规则与非目标 SVG；若分步执行，务必向 `verify_series.py` 传入 `--base-style` 与 `--base-mapping`（可配合 `--input-dir /input --out-dir /app/output` 自动发现）以触发非目标映射锁定审计。
