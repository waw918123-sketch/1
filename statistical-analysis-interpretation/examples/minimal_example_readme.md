# 最小调用示例说明（EXAMPLE ONLY — 非正式测试案例）

> **声明**：本目录下全部数据与输出均为人工构造的最小合成示例，仅用于演示本 Skill 的输入接口、分析计划格式与输出结构，**绝非**正式评测案例或基准答案。

## 示例文件
- `minimal_example_data.csv`：12 行合成脏数据（含 3 组、真值 `0`、缺失 `NA`、哨兵 `-999`、删失 `<0.5`、精确重复 1 行、明显离群值 1 个）。
- `minimal_example_plan.json`：对应声明式分析计划（运行时将 `expected_sha256` 替换为实际探查值或留空）。
- `minimal_example_output.json`：示意性汇总输出结构（标注 `example_only: true`）。

## 运行方式
```bash
# 在 submission/ 目录下执行（建议使用 -B 避免生成 __pycache__）
python3 -B scripts/inspect_inputs.py --input-dir examples --out /tmp/ex_insp.json
python3 -B scripts/analyze_pipeline.py --plan examples/minimal_example_plan.json --out-dir /tmp/ex_out
python3 -B scripts/verify_analysis.py --out-dir /tmp/ex_out
```
