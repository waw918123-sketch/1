# `/app/output/` 交付前核对清单（v2）

- [ ] `result.json` 包含 `/input/case.json` 的精确 `case_id` 及全部 `output_contract` 键
- [ ] `result.json` 包含诚实 `status`、`sources`（含 SHA256）、`uncertainty`（含图表渲染限制若有）与 `change_records`
- [ ] `cleaned_data.csv` 与 `cleaning_report.json` 满足行守恒（`rows_dropped_silently == 0`）
- [ ] ID 列与低基数整数类别编码未混入 `stats_summary.json:numeric_columns`
- [ ] `multi_table_summary.json` 与 `sql_audit.json` 完整覆盖 SQLite 全部用户表、视图及被拦截/失败查询
- [ ] `stats_summary.json` 同时包含描述统计、前提检验、参数/非参数结果、效应量与多重比较校正
- [ ] `chart_recommendations.json` 与 `figures/*.{png,pdf,svg}` 存在、非空且通过魔数校验
- [ ] `analysis_report.md` 与 `report_claims_index.json` 数字 100% 同源一致
- [ ] `pipeline_spec_applied.json`、`step_ledger.jsonl`、`run_manifest.json` 可直接复跑
- [ ] `verification_report.json` 显示 `overall_passed=True`
- [ ] 全过程未修改 `/input/`，未虚构数据、基准分数或未执行的操作
