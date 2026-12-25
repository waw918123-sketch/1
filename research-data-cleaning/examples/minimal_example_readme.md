# 最小调用示例（仅为接口演示，非正式测试案例）

> 本目录全部输入与示意输出均用于说明 Skill 的调用方式与输出结构，不代表正式评测案例或答案。
> 若需查看完整一致的 5 文件高分交付物示意（含 `case.json`、`raw.csv`、`cleaned.csv`、`row_audit.csv`、`result.json` 与 `UNKNOWN_NEEDS_CONFIRMATION`），请直接参阅 `examples/minimal_demo/`（**合成示例，非正式测试案例**）。

## 1. 调用命令

在 `submission/` 根目录执行：

```bash
python3 scripts/inspect_inputs.py --input-dir examples --out /tmp/rdc_demo/inspection_report.json
python3 scripts/clean_pipeline.py --rules examples/minimal_example_rules.json --out-dir /tmp/rdc_demo/output
python3 scripts/verify_consistency.py --out-dir /tmp/rdc_demo/output
```

## 2. 示意输出摘要（示例）

- `cleaned_table.csv`：保留 `S-01`（与 `s-01` 近似重复合并 1 行）、`S-02`（真值 `0` 保留）、`S-03`（`ND` 转空并标注 `not_detected:ND`）、`S-04`（`-999` 转空并标注 `sentinel_numeric:-999`，同时 `ph=15.5` 保留并标注 `qc_out_of_range`）、`S-05`（`<0.5` 原样保留并标注 `censored_bound:<`）。
- `quarantine_rows.csv`：记录被合并的 `s-01` 原始行号与原因 `exact_duplicate_of_line_2`。
- `quality_report.json` / `quality_report.md`：记录 `total_input_data_rows=6 = kept_cleaned_rows(5) + quarantined_and_dedup_rows(1) + fully_blank_rows_dropped(0)`。
- `verification_report.json`：`overall_passed=true`（所有哈希、守恒、报告空值计数与主键唯一性核验通过）。
