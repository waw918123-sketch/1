---
name: research-data-cleaning
description: "科研数据清洗与处理：面向科研表格与已发表汇总表转录数据，按数据字典、指标级单位/QC规则与清洗工单，完成编码/格式探测、缺失/未检出/哨兵/真值0语义分离、异常值标记、真实主键去重与冲突隔离、Decimal精确单位换算、逐单元格审计日志、与结果表程序化一致的数据质量报告及独立核验复跑。"
---

# 科研数据清洗与处理（`research-data-cleaning`）

本 Skill 用于在**零破坏、可复核、可复跑**的前提下，执行科研数据（含文献汇总表转录及注入存储/编码故障的表格）的标准化清洗、质控与质量报告生成，严格遵守数据字典、指标级单位/QC 规则与显式清洗工单。

## 适用边界与红线

**适用**：CSV/TSV/TXT/JSON 表格（含多编码/BOM/乱码探测）、已发表汇总表转录缺陷修复、缺失与哨兵语义分类、单位/格式/日期规范化、精确与近似主键去重、数据质量报告生成、结果一致性核验。  
**不适用**：统计建模与假设检验、出版级图表排版、数据库运维治理、实验设计、论文写作。

**绝对红线（违反即严重失分）**：
1. **绝不修改或覆盖 `/input/` 原文件**：所有工作在 `/app/work/` 执行，最终产物写入 `/app/output/`。
2. **绝不凭空推断总体统计量，绝不静默填补缺失/非法源值**：严禁均值/中位数/0 值填补；严格区分 `missing`、`not_detected`（ND）、`below_detection`（`<LOD`）、`sentinel_numeric`（`-999`）与真值 `0`（`true_zero`）。
3. **绝不静默丢弃异常值、冲突行或删失符号**：物理越界默认 `flag` 保留原值并注明依据；主键冲突默认整组隔离（`quarantine_conflicts`）；`<0.5` 等删失表达式绝不剥离 `<`；单位不明或日期日/月歧义拒绝猜测。
4. **绝不手写质量报告数字**：所有行数、空值数、变更数、重复组必须由 `scripts/clean_pipeline.py` 从实际执行结果程序化派生，并由 `scripts/verify_consistency.py` 独立对账通过。
5. **绝不伪造数据、基准分数或软件状态**：先读真实文件再判断；若输入损坏/缺失/受限，如实输出 `partial` 或 `failed` 状态及原因。

## 预算与路径约定

- 评测预算：`64` 次模型请求、`900` 秒。建议：探查 1–2 次 → 规则构建 1–2 次 → 执行清洗与核验 1–2 次 → 组装 `result.json` 与审阅交付 1–2 次，**尽早保存一版完整且诚实的阶段性产物**。
- 所有脚本均为**纯 Python 3 标准库实现（零第三方依赖）**，全程使用 `Decimal` 精确运算。运行时先自动定位 Skill 目录：
  ```bash
  SKILL_DIR="/skills/weekly-skill"
  for d in /skills/weekly-skill /app/submission .; do
    if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
  done
  ```

## 标准四阶段工作流

### 阶段 1：只读前置探查与规则提取

1. 先完整阅读 `/input/case.json` 与 `/input/task.md`，确认：
   - `case_id` 与 `output_contract` 要求的**全部返回字段**；
   - 数据字典（字段语义、类型、允许值、物理上下限、主键、缺失编码）；
   - 指标级单位/QC 规则与显式清洗工单（`workorder`）；
   - 是否属于已发表汇总表转录场景（严禁插补与总体推断）。
2. 运行只读探查脚本生成快照、问题画像并初始化诚实的 `partial` `result.json` 骨架：
   ```bash
   python3 "$SKILL_DIR/scripts/inspect_inputs.py" \
     --input-dir /input \
     --out /app/work/inspection_report.json \
     --init-result /app/output/result.json
   ```
3. 若存在 `.pdf` / `.xlsx` / `.xls` 附件，`inspect_inputs.py` 会记录其 SHA256 与当前可用解析库。必须使用实际可用工具（`pdftotext`、`pdfplumber`、`openpyxl` 等）读取真实原文与页码/坐标，禁止凭文件名猜内容。

### 阶段 2：编写声明式清洗规则（`rules.json`）

复制并参照 `templates/rules_template.json` 与 `references/rules_schema.md`，结合阶段 1 的真实探查结果与数据字典，在 `/app/work/rules.json` 写出可读、可复跑的字段级规则：
- 固化 `input.expected_sha256`（取自 `inspection_report.json`），锁定输入版本。
- 明确 `header_mapping`（原始缩写列名 → 标准列名）。
- 为每个指标列声明 `type`（`decimal`/`integer`/`date`/`boolean`/`string`）、`unit_column` 与 `target_unit`、`unit_conversions`（字符串精确系数）、`decimal_format`（区分 `us` 千分位与 `european` 小数逗号）、`physical_min`/`physical_max`、`outlier_action`（默认 `flag`）及 `outlier_rationale`。
- 为 `deduplication.primary_key` 选用**完整真实主键**（务必包含批次/条件/时间/地点等区分维度，避免把不同批次误合并为重复行）；存在数值冲突时保持默认 `quarantine_conflicts`，除非工单明确规定取舍优先级。
- 若一个案例包含多张表，为每张表单独建立 `rules_<table_name>.json` 与独立输出子目录，再在跨表对齐时记录主键映射与未匹配条目。
- 如遇空表、全列缺失、编码乱码、单位不明、列数错位、主键冲突、文件损坏等边界情况，按 `references/edge_cases.md` 处理。

### 阶段 3：执行确定性清洗与独立对账核验

1. 运行清洗流水线：
   ```bash
   python3 "$SKILL_DIR/scripts/clean_pipeline.py" \
     --rules /app/work/rules.json \
     --out-dir /app/output
   ```
   自动生成：`cleaned_table.csv`、`cleaned_table.json`、`quarantine_rows.csv`、`change_log.jsonl`、`rules_applied.json`、`quality_report.json`、`quality_report.md`、`run_manifest.json`。
2. 编写 `/app/output/result.json`（严格满足 `/input/case.json` 的 `case_id` 与全部 `output_contract` 字段），包含诚实的 `status`、`sources`（含 SHA256）、`uncertainty`（所有未解歧义/隔离原因/删失值/人工复核项）、`change_records` 汇总与产物路径。若任务还要求额外文件、统计表或可视化，按工单真实生成（可编辑文档/图表须附渲染 PDF/PNG 预览）。
3. 运行独立核验脚本（必须看到 `overall_passed=True`）：
   ```bash
   python3 "$SKILL_DIR/scripts/verify_consistency.py" \
     --out-dir /app/output \
     --case-json /input/case.json \
     --result-json /app/output/result.json \
     --out /app/output/verification_report.json
   ```
   若任意检查项失败（如报告数字不匹配、输入被改动、哨兵泄漏、主键重复、`output_contract` 缺字段），必须回到阶段 2 修复规则或补充产物后重跑，禁止绕过核验。

### 阶段 4：交付前终检

逐项对照 `references/output_contract_checklist.md` 检查 `/app/output/`。确保最终回答清晰汇报：
- 已完成的五类处理（缺失/异常/重复/格式单位/质量报告）与核心结果；
- 被保留、修改、标记、隔离的具体记录数量与规则依据；
- 未解决问题、不确定性与需人工确认项（诚实披露，不掩盖异常）；
- 复跑命令（`run_manifest.json` 中的 `replay_command`）与独立核验状态。

## 本地资源清单

- `scripts/inspect_inputs.py`：只读前置探查（哈希、编码/BOM/乱码、分隔符、字段缺陷画像）
- `scripts/clean_pipeline.py`：配置驱动、`Decimal` 精确、零填补清洗与报告生成引擎
- `scripts/verify_consistency.py`：输入不可变性、行守恒、哈希、报告一致性与契约独立核验
- `scripts/self_test.py`：离线回归自测脚本（仅用临时合成脏表验证核心能力）
- `references/rules_schema.md`：`rules.json` 字段规范与配置示例
- `references/edge_cases.md`：空表/全空/乱码/单位不明/主键冲突/删失值等边界处置表
- `references/output_contract_checklist.md`：`/app/output/` 交付清单
- `templates/rules_template.json`、`templates/data_dictionary_template.json`：可复用配置与字典模板
- `examples/`：最小合成示例（明确标注为示例，非正式测试案例）
