# 最小调用示例说明（ILLUSTRATIVE EXAMPLE ONLY — 非正式测试案例）

> **声明**：`examples/minimal_demo/` 下全部输入与 `expected_illustrative/` 示意产物均由人工合成的 15 行脏数据表（`sample_lab.csv`）经本 Skill 确定性流水线实际生成，**仅用于演示高分交付物结构、数字溯源与契约映射，绝非正式评测案例或答案**。

## 目录结构
- `minimal_demo/input/`：`case.json`、`task.md`、`sample_lab.csv`（含 3 组、真值 `0`、缺失 `NA`、哨兵 `-999`、删失 `<0.5`、排除 ID 列后的重复行 1 条、离群点 1 个）。
- `minimal_demo/plan.json`：显式声明式分析计划（采用 `dedupe_no_id` 去重，示范 `dose` 未知单位保留 `UNKNOWN_NEEDS_CONFIRMATION`）。
- `minimal_demo/expected_illustrative/`：完全自洽的 8 个核心示意产物：
  - `raw_snapshot.csv`、`cleaned.csv`、`row_quality.csv`
  - `analysis_evidence.json`、`contract_values.json`
  - `report.md`、`result.json`、`run.log`

## 复跑命令（在 `submission/` 目录下）
```bash
python3 -B scripts/inspect_inputs.py --input-dir examples/minimal_demo/input --out /tmp/demo_insp.json --init-result /tmp/demo_out/result.json
python3 -B scripts/analyze_pipeline.py --plan examples/minimal_demo/plan.json --case-json examples/minimal_demo/input/case.json --out-dir /tmp/demo_out
python3 -B scripts/verify_analysis.py --out-dir /tmp/demo_out --case-json examples/minimal_demo/input/case.json --result-json /tmp/demo_out/result.json
```
