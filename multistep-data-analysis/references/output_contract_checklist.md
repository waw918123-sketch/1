# `/app/output/` 交付前核对清单

- [ ] `result.json` 包含 `/input/case.json` 的精确 `case_id` 及全部 `output_contract` 键
- [ ] `result.json` 包含诚实 `status`、`sources`（含 SHA256）、`uncertainty` 与 `change_records`
- [ ] `cleaned_data.csv` 与 `cleaning_report.json` 满足行守恒（`rows_dropped_silently == 0`）
- [ ] `sql_audit.json` 记录 SQLite 只读执行状态、结果 SHA256 及被拦截/失败查询
- [ ] `stats_summary.json` 同时包含描述统计、前提检验、参数/非参数结果、效应量与多重比较校正
- [ ] `chart_recommendations.json` 与 `figures/*.svg` 有效、非空且无 `NaN`
- [ ] `analysis_report.md` 与 `report_claims_index.json` 数字 100% 同源一致
- [ ] `step_ledger.jsonl` 与 `run_manifest.json` 完整记录每步输入/输出 SHA256、版本、种子与复跑命令
- [ ] `verification_report.json` 显示 `overall_passed=True`
- [ ] 若任务要求可编辑 Office/图表 PDF/PNG 预览且环境具备对应工具，已真实渲染并核验
- [ ] 全过程未修改 `/input/`，未虚构数据、基准分数或未执行的操作
