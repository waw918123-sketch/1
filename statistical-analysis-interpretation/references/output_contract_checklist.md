# `/app/output/` 交付清单与运行契约检查表

## 1. 必备核心文件
- `/app/output/result.json`：包含原始 `case_id` 与 `/input/case.json` 中 `output_contract` 要求的**全部字段**，含诚实 `status`（`complete`/`partial`/`failed`）、`sources`（含输入 SHA256）、`uncertainty`、`change_records`。
- `/app/output/analysis_results.json`：全部清洗审计、假设检验、效应量、置信区间与图表元数据。
- `/app/output/analysis_report.md`：由脚本从 `analysis_results.json` 程序化渲染的中文解读报告。
- `/app/output/cleaning_audit.json`：行守恒与字段级缺失/哨兵/删失/真值 `0`/单位审计表。
- `/app/output/sql_query_log.json`：全部 SQLite 只读查询日志（非 SQLite 案例为空数组 `[]`）。
- `/app/output/plan_applied.json`：实际执行的声明式分析计划快照。
- `/app/output/change_log.jsonl`：精确去重、主键冲突隔离等变更逐行记录。
- `/app/output/chart_recommendations.json` 与 `/app/output/charts/*.svg`：图表选型依据与可直接预览的纯矢量图。
- `/app/output/run_manifest.json`：环境版本、随机种子、输入输出 SHA256 与一键复跑命令。
- `/app/output/verification_report.json`：`verify_analysis.py` 独立核验输出（须 `overall_passed: true`）。

## 2. 预算节奏建议（64 次请求 / 900s / 16384 tokens）
1. **探查与早存盘（第 1–2 次请求）**：读取 `case.json` / `task.md`，运行 `inspect_inputs.py --init-result /app/output/result.json` 立即产出诚实 `partial` 骨架。
2. **编写分析计划（第 3–4 次请求）**：基于真实探查画像与数据字典，编写 `/app/work/analysis_plan.json`。
3. **执行分析与核验（第 5–6 次请求）**：运行 `analyze_pipeline.py` 与 `verify_analysis.py`。
4. **组装最终 `result.json` 与终检（第 7–8 次请求）**：回填完整结论与不确定性，再次运行 `verify_analysis.py --case-json /input/case.json --result-json /app/output/result.json` 确认全绿。
5. 如遇多表/复杂 SQLite 联合分析，可将子表分别建立 `plan_<table>.json` 输出到子目录后汇总，始终保持预算充裕。

## 3. 终检红线
- `/input/` 目录下没有任何文件被修改或新增。
- 所有 `p` 值在 `[0, 1]`、置信区间 `lo <= hi`、校正 `p >= 原始 p`。
- 报告正文未人工篡改任何统计数字。
- 未虚构任何缺失数据、单位、外部软件状态或基准分数。
