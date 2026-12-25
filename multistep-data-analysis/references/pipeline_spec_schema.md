# `pipeline_spec.json` 声明式规范

所有多步骤分析逻辑外置为可读 JSON 配置，与执行脚本 `scripts/step_pipeline.py` 解耦。

| 顶层键 | 说明 |
|---|---|
| `schema_version` | 固定为 `"multistep-data-analysis/spec/v1"` |
| `case_id` | 来自 `/input/case.json` 的原始 `case_id` |
| `seed` | 随机种子（默认 `0`；本流水线核心算法完全确定性） |
| `input` | `path`、`kind`（`auto`/`tabular`/`sqlite`）、`sqlite_table`、`encoding`、`delimiter`、`expected_sha256`、`header_mapping` |
| `cleaning` | `strip_whitespace`、`sentinel_tokens`、`keep_zero_as_numeric`、`primary_key`、`outlier_methods`（`iqr`/`mad`）、`outlier_policy`（默认 `flag_and_keep`）、`never_impute_missing`（默认 `true`） |
| `sql_queries` | 可选只读查询列表：`[{"name": "...", "sql": "SELECT ..."}]`；自动拦截非只读/DDL/多语句拼接 |
| `analysis` | `numeric_columns`（`auto` 或列表）、`group_column`、`target_column`、`feature_columns`、`categorical_pairs`、`alpha`（默认 `0.05`）、`p_adjust_method`（`bh` 或 `holm`）、`max_corr_columns` |
| `visualization` | `enabled`、`max_histograms`、`max_boxplots`、`scatter_pairs`、`heatmap`、`error_bar` |
| `output` | `dir`、`report_title` |
