# 最小调用示例（仅为接口演示，非正式测试案例）

> 本目录全部输入与示意输出仅用于演示接口与端到端流程，不代表正式评测案例或答案。

## 1. 一键 `--auto` 调用（推荐）

在 `submission/` 根目录执行（Windows PowerShell 请使用 `python -B`）：

```bash
python3 -B scripts/step_pipeline.py --auto --input-dir examples --out-dir /tmp/mda_auto_demo
```

## 2. 声明式 `--spec` 调用

```bash
python3 -B scripts/step_ingest.py --input-dir examples --out /tmp/mda_demo/inspection_report.json --ledger /tmp/mda_demo/step_ledger.jsonl
python3 -B scripts/step_pipeline.py --spec examples/minimal_example_spec.json --out-dir /tmp/mda_demo/output
python3 -B scripts/verify_pipeline.py --out-dir /tmp/mda_demo/output
```

## 3. 示意输出摘要（示例）

- `cleaned_data.csv`：保留全部 9 行数据（行守恒，`rows_dropped_silently=0`），`__qc_flags` 标记 `E03` 未检出、`E07` `-999`、`E08` 重复；`E01` 真值 `0` 保留为数值。
- `stats_summary.json`：输出连续列描述统计、Pearson/Spearman 相关矩阵、`ctrl` vs `treat` 参数+非参数分组检验（含前提诊断与 BH-FDR）及 OLS 回归结果。
- `figures/*.{png,pdf,svg}`：按可用后端自动导出真实 PNG + PDF + SVG 图表（若无任何光栅渲染器则仅导出 SVG 并如实记录）。
- `analysis_report.md` / `report_claims_index.json` / `verification_report.json`：数字同源一致，独立复算 `overall_passed=true`。
