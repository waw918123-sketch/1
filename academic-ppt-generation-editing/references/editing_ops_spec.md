# 声明式局部编辑指令规范（`edit_ops.json`）

## 顶层结构

```json
{
  "reason": "本轮修改动机（写入 versions/manifest.json 与 change_log）",
  "operations": [ ... ]
}
```

每个操作支持以 `slide_index`（1-based，按当前页序）或稳定 `slide_id`（`p:sldId/@id`，推荐在多轮重排时使用）定位目标页。

## 10 类标准操作

| `op` | 必填字段 | 可选字段 | 触及部件 | 保护与边界 |
|---|---|---|---|---|
| `replace_text` | `slide_index`/`slide_id`, `find`, `replace` | `shape_name`, `all` (默认 `true`) | 仅目标 `slideN.xml` | 跨 run 段落替换并同步覆盖表格单元格，保留首 run 样式并补齐 `a:latin`+`a:ea`；未匹配时报错 |
| `compress_bullets` | `slide_index`/`slide_id` | `max_bullets` (4), `max_chars_per_bullet` (48) | 仅目标 `slideN.xml` | 先去冗余修饰词，再按锚点筛选并硬性回补全部数字/单位/引用编号（规范化比对空格单位，保留原文格式） |
| `update_notes` | `slide_index`/`slide_id`, `text` | - | 仅目标 `notesSlideN.xml`（缺失时新建） | 不修改正文页 XML |
| `expand_notes` | `slide_index`/`slide_id`, `points` 或 `text` | `append` (默认 `true`) | 仅目标 `notesSlideN.xml` | 保留原有演讲备注并追加 |
| `retarget_audience` | `slide_index`/`slide_id`, `audience` | `custom_framing` | 仅目标 `notesSlideN.xml` | 支持 `advisor`/`reviewer`/`peer`/`public`（及中文别名），自动替换旧受众前缀防叠堆 |
| `reorder_slides` | `order`（1..N 的排列） | - | 仅 `ppt/presentation.xml` | 只重排 `p:sldIdLst` 顺序，所有 `slideN.xml` 字节级零变更 |
| `add_slide` | `title` | `insert_at`, `bullets`, `notes`, `source_ref` | 新建 `slideM.xml`/`notesSlideM.xml` + `presentation.xml`/`rels`/`[Content_Types].xml` | 不触及任何既有页 XML |
| `delete_slide` | `slide_index`/`slide_id` | - | 更新 `presentation.xml`/`rels`/`[Content_Types].xml` 并删除孤立部件 | 不触及任何其余页 XML |
| `update_chart_caption` | `slide_index`/`slide_id`, `caption` | `chart_id`, `shape_name` | 仅目标 `slideN.xml` + `chart_manifest.json` | 仅改图注文字（支持按 `shape_name` / `ChartCaption_{chart_id}` 匹配），严禁改动图表数据序列 |
| `swap_image_keep_aspect` | `slide_index`/`slide_id`, `image_path` | `shape_name`, `image_index` (0) | 目标 `slideN.xml`/`rels` + 新 `media/*` + `[Content_Types].xml` | 用真实像素宽高按原框中心等比缩放，严防拉伸或越界裁切 |

## 安全拦截规则

- 任何 `redraw_chart` / `replace_chart_data` 或指定 `target_policy: "redraw_from_data"` 的操作，若目标图表在 `chart_manifest.json` 中为 `cite_original_only` 且未提供真实 `source_data` 文件路径，`deck_edit.py` 直接抛出 `ValueError` 阻断执行。
- 任何试图修改 `ppt/slideMasters/`、`ppt/slideLayouts/`、`ppt/theme/`、`ppt/notesMasters/` 的行为会在写回 ZIP 前被硬保护门禁直接拦截。
