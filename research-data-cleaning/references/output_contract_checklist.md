# 运行时输出契约核对清单

每次在评测运行时完成案例后，交付 `/app/output/` 前逐项核对：

## 1. 必需产物清单（`/app/output/`）

- [ ] `result.json`
  - [ ] 包含 `/input/case.json` 中原始 `case_id`（精确一致）
  - [ ] 包含 `/input/case.json` 的 `output_contract` 要求的**全部字段**（不漏字段、不随意改名）
  - [ ] 包含诚实的 `status`（如 `completed` / `completed_with_quarantines` / `partial` / `failed`）
  - [ ] 包含 `sources`（真实输入文件路径与 SHA256）
  - [ ] 包含 `uncertainty`（未解歧义、未知单位、主键冲突、不可解释异常、删失值等）
  - [ ] 包含 `change_records` 或指向 `change_log.jsonl` 的可核验统计摘要
- [ ] `cleaned_table.csv` 与 `cleaned_table.json`（保留 `<col>__raw` 原值列与 `<col>__qc_status` 状态列）
- [ ] `quarantine_rows.csv`（含被隔离的错位行、未知单位行、主键冲突行及去重移除行，带 `source_line_1based` 与原因）
- [ ] `change_log.jsonl`（逐单元格/逐行变更账本）
- [ ] `rules_applied.json`（本次实际生效的声明式规则配置）
- [ ] `quality_report.json` 与 `quality_report.md`（所有数字由脚本从结果表程序化派生，严禁手写编造）
- [ ] `run_manifest.json`（输入/输出 SHA256、Python 版本、种子、复跑命令）
- [ ] `verification_report.json`（`verify_consistency.py` 独立对账通过证明）
- [ ] 若任务要求生成可编辑 Office/幻灯片/图表，必须同时输出真实渲染的 PDF/PNG 预览以便复核。

## 2. 禁止事项自查

- [ ] 未覆盖或修改 `/input/` 下任何文件（`input_immutability_sha256` 通过）。
- [ ] 未对缺失/未检出/低于检出限/哨兵/非法源值执行均值、中位数或 0 值填补。
- [ ] 未推断题目未要求的总体统计量。
- [ ] `quality_report.md` 与 `quality_report.json`、`cleaned_table.csv` 数字 100% 一致。
- [ ] 未在任何报告或结果中虚构基准分数、软件状态或不存在的实验数据。
- [ ] 在第 ~40 轮模型请求前已保存一版完整且诚实的阶段性产物，避免超时或预算耗尽。
