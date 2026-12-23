# `pipeline_spec.json` 声明式规范（v2）

所有多步骤分析逻辑外置为可读 JSON 配置，既可由 `step_pipeline.py --auto` 自动生成，也可手动编辑后以 `--spec` 复跑。

| 顶层键 | 说明 |
|---|---|
| `schema_version` | 固定为 `"multistep-data-analysis/spec/v2"` |
| `case_id` | 来自 `/input/case.json` 的原始 `case_id` |
| `seed` | 随机种子（默认 `0`；核心算法完全确定性） |
| `mode` | `"auto"` 或 `"spec"` |
| `input` | `path`、`kind`（`auto`/`tabular`/`sqlite`）、`sqlite_table`、`encoding`（含 `utf-16`/`gb18030`）、`delimiter`、`expected_sha256`、`header_mapping` |
| `cleaning` | `strip_whitespace`、`sentinel_tokens`、`keep_zero_as_numeric`、`primary_key`、`outlier_methods`（`iqr`/`mad`）、`outlier_policy`（默认 `flag_and_keep`）、`never_impute_missing` |
| `sql_queries` | 只读查询列表：`[{"name": "...", "sql": "SELECT ..."}]`；自动拦截非只读/DDL/多语句拼接 |
| `analysis` | `numeric_columns`（`auto` 自动排除 ID 与整数类别编码）、`group_column`、`target_column`、`feature_columns`、`categorical_pairs`、`alpha`、`p_adjust_method`（`bh`/`holm`）、`max_corr_columns`（默认 `15`） |
| `visualization` | `enabled`、`backend`（`auto`/`matplotlib`/`cairosvg`/`rsvg-convert`/`pillow`/`svg_only`）、`max_histograms`、`max_boxplots`、`scatter_pairs`、`heatmap`、`error_bar` |
| `output` | `dir`、`report_title` |
