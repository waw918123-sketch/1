---
name: research-data-cleaning
description: "科研数据清洗与处理：面向已发表汇总表转录与注入存储/编码故障的表格，按真实 case.json/task.md 与数据字典完成解码审计、缺失/ND/<LOD/哨兵与真值0护栏、Decimal 仿射单位换算、顺序无关去重与冲突隔离、--auto 闭环及分级对账核验。"
---

# 科研数据清洗与处理（`research-data-cleaning`）

## 核心原则
1. **先读真实输入**：先读 `/input/case.json` 与 `/input/task.md`（若含 PDF/Excel，用环境工具读原件），绝不凭标签盲猜清洗规则或修改 `/input/`。
2. **严守汇总表 `revision2` 边界**：绝不推断总体统计量，绝不用均值/中位数/0 填补缺失、未检出或非法源值。
3. **语义与零值护栏**：区分 `missing`、`ND`、`<LOD`（不剥离 `<`）、`-999` 哨兵（含 `-999 mg/L`）与**真值 `0`（含 `0 mg/L`、`0%`）**；零值绝不吞成空串/`NA`。
4. **单位与表达式护栏**：全程 `Decimal`；`±`、`[lo, hi]`、`lo-hi`、`mean (SD)` 仅做精确仿射换算（偏移不作用于误差/SD）；未知单位标 `UNKNOWN_NEEDS_CONFIRMATION`，非线性尺度（pH/dB）或歧义日期拒绝盲转并显式隔离/标记。
5. **全行留痕与诚实报告**：顺序无关去重；主键冲突整组入 `quarantine_rows.csv` 并输出 `column_diffs`；报告数字均由脚本派生，禁止手写编造。

## 定位（纯 Python 3 标准库，64 次请求 / 900s）
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 执行卡（4 步闭环）

### 1. 读真实工单与契约
通读 `/input/case.json`（确认 `case_id`、`dictionary`、单位规则与嵌套 `output_contract`）和 `/input/task.md`，锁定输入边界。

### 2. `--auto` 一键生成诚实草案与台账
```bash
python3 "$SKILL_DIR/scripts/clean_pipeline.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```
单命令产出：`cleaned_table.{csv,json}`、`quarantine_rows.csv`、`change_log.jsonl`、`rules_applied.json`、`quality_report.{json,md}`、`run_manifest.json`、保留原 `case_id` 与全部 `output_contract` 键的 `result.json`，以及分级核验报告 `verification_report.json`。

### 3. 逐项复核并按需微调规则重跑
对照真实工单逐项检查 `/app/work/rules.json` 与清洗结果：
- 哨兵词 / `<LOD` / `ND` 是否按工单保留或置空留痕；
- 主键维度是否完整、冲突组差异是否已隔离说明；
- 单位换算系数与仿射偏移是否正确（未知单位标 `UNKNOWN_NEEDS_CONFIRMATION`）；
- 真值 `0`（含带单位零值）是否完整保留；
- `result.json` 是否满足全部必交 `output_contract` 键（支持嵌套 `result_schema` 与点路径，自动忽略元说明键）。

若修改了 `/app/work/rules.json`（或多表各自配置 `rules_<table>.json`），执行：
```bash
python3 "$SKILL_DIR/scripts/clean_pipeline.py" --rules /app/work/rules.json --out-dir /app/output
python3 "$SKILL_DIR/scripts/verify_consistency.py" \
  --out-dir /app/output --case-json /input/case.json \
  --result-json /app/output/result.json --out /app/output/verification_report.json
```

### 4. 终检退出码 `0` 并交付
`verify_consistency.py` 仅将致命硬伤判为 `ERROR`（输入 SHA256 改动、静默删行、真值 `0` 丢失、单位乱乘/错目标、哈希篡改、`result.json` 缺 `case_id`/必交契约键）；哨兵保留、主键重复与日志计数偏移降为 `WARNING`，不阻断退出码 `0`。交付前核对 `overall_passed=True` 与 [output_contract_checklist.md](references/output_contract_checklist.md)。

## 示意产物与参考
- 完整一致示意产物（**合成示例，非正式测试案例**）：`examples/minimal_demo/`（含 `case.json`、`raw.csv`、`cleaned.csv`、`row_audit.csv`、`result.json`）
- 细节：[rules_schema.md](references/rules_schema.md)、[edge_cases.md](references/edge_cases.md) | 模板：`templates/` | 自测：`python3 -B "$SKILL_DIR/scripts/self_test.py"`
