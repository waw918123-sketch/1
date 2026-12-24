---
name: research-data-cleaning
description: "科研数据清洗与处理：面向已发表汇总表转录与注入存储/编码故障的表格，支持UTF-16/GB18030与单元格双重乱码有界修复、≥50%<LOD数值列升级与备注文本保护、零值带单位护栏、±/区间仿射精确换算与非线性阻断、跨表mg/L+μg/mL+ng/mL主键对齐与冲突不裁决、顺序无关去重、case.json键名容错及零绝对路径报告。"
---

# 科研数据清洗与处理（`research-data-cleaning`）

## 绝对红线（违反即严重失分）
1. **零破坏与零绝对路径**：绝不修改 `/input/`；报告/清单/`result.json` 严禁写入本机绝对路径。
2. **严守汇总表 `revision2` 边界**：绝不推断总体统计量，绝不均值/中位数/0 值填补缺失或非法源值。
3. **语义与高缺失 `<LOD` 护栏**：字典/单位/删失不等式（`<0.5`）线索可将 `≥50% <LOD` 列升为 `decimal`；文本备注列中的“低于检出限”绝不抹空；`0 mg/L`/`0 %` 永保真值 `0` 与单位，`-999 mg/L` 按哨兵转空，`<LOD` 绝不剥离 `<`。
4. **编码与乱码护栏**：支持 UTF-16LE/BE（含/无 BOM）、UTF-8-SIG、GB18030；单元格级双重乱码有界修复（≤2 轮，保护合法拉丁文，`__raw` 保留原值）。
5. **单位、仿射与跨表护栏**：`norm_unit_str` 归一 `mg l-1`/`mg·L⁻¹`/`℃`/`uM`（不猜 `ppm`/`ppb`）；`±`/区间/`mean (SD)` 仅做 `Decimal` 仿射换算（非线性 pH/dB 与未知单位拒转隔离）；冲突与跨表 `mismatch` 绝不自动裁决。
6. **诚实契约与报告对账**：兼容 `case_id`/`caseId`/`id`/`name`、`output_contract`/`required_outputs`/`output_fields`；逐项输出 `contract_coverage`（`present`/`auto_filled`/`unresolved`）；报告数字必须通过 `verify_consistency.py` 对账。

## 定位（纯 Python 3 标准库 / 64 次请求 / 900s）
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 执行卡（3 步闭环）

### 1. 一键 `--auto` 首跑（节省请求预算）
先通读 `/input/case.json` 与 `/input/task.md`（PDF/Excel 用预装工具读真实内容），再跑：
```bash
python3 "$SKILL_DIR/scripts/clean_pipeline.py" --auto \
  --input-dir /input --work-dir /app/work --out-dir /app/output
```
自动完成解码审计、乱码修复、生成 `/app/work/rules.json` **草案**（含 `_review_notice`）、零填补精确清洗、质量报告、保留原 `case_id` 与全部契约键的 `result.json`（含 `contract_coverage`）及 `verify_consistency.py` 独立核验。

### 2. 复核 `workorder`、微调规则并对齐多表（如需要）
**务必对照 `workorder` 逐条复核 `rules.json` 草案及 `unresolved` 契约字段**后再复跑：
```bash
python3 "$SKILL_DIR/scripts/clean_pipeline.py" --rules /app/work/rules.json --input /input/<table.csv> --out-dir /app/output
python3 "$SKILL_DIR/scripts/verify_consistency.py" --out-dir /app/output --case-json /input/case.json --result-json /app/output/result.json --input-file /input/<table.csv>
```
若案例含多张共享主键的表格，逐表清洗后运行跨表对齐：
```bash
python3 "$SKILL_DIR/scripts/align_tables.py" --table t1=/app/work/t1/cleaned_table.csv --table t2=/app/work/t2/cleaned_table.csv \
  --key sample_id --value-cols conc --unit-col unit --target-unit mg/L --out-dir /app/output/alignment
```

### 3. 终检与汇报
对照 [output_contract_checklist.md](references/output_contract_checklist.md) 与 [REVIEWER_GUIDE.md](REVIEWER_GUIDE.md) 汇报：五类处理、隔离/冲突/跨表差异/不确定项、`contract_coverage`、`replay_command` 与核验状态。

## 细节文档与证据
- 规则与仿射换算：[rules_schema.md](references/rules_schema.md) | 边界表：[edge_cases.md](references/edge_cases.md)
- 审阅指南：[REVIEWER_GUIDE.md](REVIEWER_GUIDE.md) | 合成消融：[BENCHMARK.md](BENCHMARK.md)
- 自测与消融：`python3 -B "$SKILL_DIR/scripts/self_test.py"` / `python3 -B "$SKILL_DIR/benchmarks/run_ablation.py"`
