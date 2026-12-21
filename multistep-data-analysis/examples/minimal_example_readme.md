# 最小调用示例（仅为接口演示，非正式测试案例）

> 本目录全部输入与示意输出仅用于演示接口与端到端流程，不代表正式评测案例或答案。

## 1. 调用命令

在 `submission/` 根目录执行（Windows PowerShell 请使用 `python -B`）：

```bash
python3 -B scripts/step_ingest.py --input-dir examples --out /tmp/mda_demo/inspection_report.json --ledger /tmp/mda_demo/step_ledger.jsonl
python3 -B scripts/step_pipeline.py --spec examples/minimal_example_spec.json --out-dir /tmp/mda_demo/output
python3 -B scripts/verify_pipeline.py --out-dir /tmp/mda_demo/output
```

## 2. 示意输出摘要（示例）

- `cleaned_data.csv`：保留全部 9 行数据（行守恒，`rows_dropped_silently=0`），在 `__qc_flags` 标记 `E03` 的 `conc:not_detected`、`E07` 的 `conc:sentinel_numeric` 与 `E08` 的 `exact_duplicate` / `pk_duplicate`；`E01` 的真值 `0` 保留为数值。
- `stats_summary.json`：输出 `x_temp`、`conc`、`response` 描述统计、Pearson/Spearman 相关矩阵、`ctrl` vs `treat` 分组检验（同步含正态性、Levene 方差齐性、Welch/Student t、Mann-Whitney U 与 BH-FDR 校正）及 `response ~ x_temp + conc` OLS 回归结果。
- `figures/*.svg`：生成直方图、分组箱线图、散点+OLS回归线及相关性热力图，标题副标明示 `n` 与统计口径。
- `analysis_report.md` 与 `report_claims_index.json`：关键数字程序化回填同源一致。
- `verification_report.json`：`overall_passed=true`（输入不可变性、输出哈希、行守恒、独立统计复算、报告数字核对、SVG 有效性及步骤台账全部通过）。
