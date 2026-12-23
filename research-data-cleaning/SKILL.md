---
name: research-data-cleaning
description: "科研数据清洗与处理：面向已发表汇总表转录与注入存储/编码故障的表格，按数据字典、单位/QC规则与清洗工单，完成UTF-16/GB18030/BOM解码审计、缺失/ND/<LOD/哨兵/零值带单位护栏、±/区间/均值(SD)仿射精确换算与非线性阻断、顺序无关去重与逐列差异冲突隔离、--auto一键清洗、程序化质量报告及独立对账核验。"
---

# 科研数据清洗与处理（`research-data-cleaning`）

## 绝对红线（违反即严重失分）

1. **绝不修改 `/input/`**：工作文件入 `/app/work/`，最终产物入 `/app/output/`；必须锁定并核验输入 SHA256。
2. **严守汇总表 `revision2` 边界**：绝不推断总体统计量，绝不均值/中位数/0 值填补缺失或非法源值。
3. **语义与零值护栏**：严格区分 `missing`、`ND`、`<LOD`（绝不剥离 `<`）、`-999` 等数值哨兵（含 `-999 mg/L`）与**真值 `0`（含 `0 mg/L` / `0 %`，绝不误判为缺失或丢单位）**。
4. **单位与表达式护栏**：全程 `Decimal` 运算；`a ± b`、`[lo, hi]`、`lo-hi`、`mean (SD)` 仅做精确仿射转换（偏移量仅作用于均值/端点，不作用于 SD/误差）；未知单位、非线性尺度（如 pH/dB）或歧义日期（`03/04/2024`）拒绝盲转并显式隔离/标记。
5. **顺序无关去重与冲突保护**：近似重复（大小写/空白/标点/单位归一化）判定与输入行序无关；主键冲突整组进 `quarantine_rows.csv` 并输出逐列差异 `column_diffs`。
6. **报告与事实诚实**：禁止手写报告数字，所有计数必须由脚本生成并通过 `verify_consistency.py` 独立对账；缺失/受限/失败如实报 `partial` 或 `failed`。

## 定位与预算（64 次请求 / 900s / 纯 Python 3 标准库）

```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 执行卡（3 步闭环，节省请求预算）

### 1. 一键 `--auto` 首跑（先产出完整可核验结果）
先通读 `/input/case.json` 与 `/input/task.md`（若含 PDF/Excel，用环境预装工具读取真实内容），再执行：
```bash
python3 "$SKILL_DIR/scripts/clean_pipeline.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```
单命令自动完成：UTF-16（含无 BOM）/UTF-8-SIG/GB18030 解码与控制字符审计 → 生成 `/app/work/rules.json` 草案 → 执行零填补精确清洗 → 生成 `cleaned_table.{csv,json}`、`quarantine_rows.csv`、`change_log.jsonl`、`rules_applied.json`、`quality_report.{json,md}`、`run_manifest.json` → 写入保留原 `case_id` 与全部 `output_contract` 字段的 `/app/output/result.json` → 运行独立对账输出 `verification_report.json`。

### 2. 按复杂工单微调规则并复跑（若需要）
仅当工单涉及特殊列名映射、多表对齐、非默认主键维度、显式舍入/盖帽、特定仿射换算或自定义日期序时，修改 `/app/work/rules.json` 后重跑并复验：
```bash
python3 "$SKILL_DIR/scripts/clean_pipeline.py" --rules /app/work/rules.json --out-dir /app/output
python3 "$SKILL_DIR/scripts/verify_consistency.py" \
  --out-dir /app/output --case-json /input/case.json \
  --result-json /app/output/result.json --out /app/output/verification_report.json
```
确保 `overall_passed=True`；多表案例请为每张表单独配置 `rules_<table>.json` 并记录跨表对齐差异。

### 3. 终检与交付汇报
对照 [output_contract_checklist.md](references/output_contract_checklist.md) 汇报：五类处理结果、受影响行数与依据、隔离/冲突/非线性阻断/不确定项、`replay_command` 与核验状态。

## 细节文档与资源
- 规则语法与仿射换算配置：[rules_schema.md](references/rules_schema.md)
- 编码故障/边界场景处置表：[edge_cases.md](references/edge_cases.md)
- 模板与示例：[rules_template.json](templates/rules_template.json)、[data_dictionary_template.json](templates/data_dictionary_template.json)、`examples/`
- 回归自测：`python3 "$SKILL_DIR/scripts/self_test.py"`
