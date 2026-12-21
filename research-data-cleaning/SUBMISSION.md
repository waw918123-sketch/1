# SUBMISSION — 科研数据清洗与处理（`challenge-a0e888fa`）

## 好任务

科研数据（尤其是已发表文献汇总表的转录件）在进入下游分析前普遍存在多源脏数据缺陷：编码与 BOM 混杂、缩写列名无映射、空白/缺失词/`ND`/`<LOD`/`-999` 与真值 `0` 混淆、Unicode 负号/全角字符/不可见空格、千分位与欧式小数逗号混用、单位不一致（如 `mg/L`、`μg/mL`、`g/L`、`ng/mL`）、大小写或空白差异导致的近似重复与主键冲突、以及人工撰写的质量报告数字与清洗表对不上。

普通 Agent 往往跳过数据字典直接写临时脚本，把未检出和 0 混为一谈、按列均值擅自填补、用 `float` 丢精度、只做整行去重、静默丢弃异常或覆盖原始文件。本项目针对这些高频且必须可核验的痛点，交付一套 **纯 Python 标准库、零第三方依赖、配置驱动、逐单元格留痕、程序化对账** 的可复用 Skill。

## 好作品

- **目录结构**（全部为 UTF-8 纯文本，无二进制文件与符号链接）：
  - `SKILL.md`：Agent 入口与四阶段标准工作流（前置探查 → 声明式规则 → 确定性清洗与独立核验 → 终检交付），内置红线约束与预算控制。
  - `scripts/inspect_inputs.py`：只读探查 `/input/`，生成 SHA256 基线、多编码/BOM/乱码探测报告、表前说明行/列数错位/字段级脏格式与哨兵词画像。
  - `scripts/clean_pipeline.py`：读取声明式 `rules.json`，执行零破坏、零填补、`Decimal` 精确计算清洗，保留 `<col>__raw` 与 `<col>__qc_status`，支持精确去重与规范化主键去重（冲突默认整组隔离），并同步输出 `cleaned_table.{csv,json}`、`quarantine_rows.csv`、`change_log.jsonl`、`rules_applied.json`、`quality_report.{json,md}`、`run_manifest.json`。
  - `scripts/verify_consistency.py`：独立核验输入不可变性（SHA256）、输出哈希、行守恒等式、报告空值计数与实际清洗表 1:1 对账、哨兵残留扫描、主键唯一性、`change_log.jsonl` 合法性以及 `result.json` 对 `case.json` `output_contract` 的完整性。
  - `scripts/self_test.py`：离线回归自测（合成脏数据用例，非正式测试案例）。
  - `references/`：`rules_schema.md`、`edge_cases.md`、`output_contract_checklist.md`。
  - `templates/`：`rules_template.json`、`data_dictionary_template.json`。
  - `examples/`：最小调用示例与明确标注的示意输出。
- **适用条件与限制**：
  - 适用于 CSV/TSV/TXT/JSON 表格与汇总表转录清洗，运行于任何 Python 3.9+ 环境（无需 pandas/openpyxl）。
  - 不承担统计建模、假设检验、出版级排版或数据库运维；对于 PDF/Excel 二进制附件，依赖运行环境已预装的提取工具读取真实内容后进入清洗流程。
  - 严格遵守 `revision2` 约束：不推断总体统计量，不对缺失/非法源值做插补。
- **快速复跑方式**：
  ```bash
  python3 scripts/self_test.py
  python3 scripts/inspect_inputs.py --input-dir <input_dir> --out work/inspection_report.json
  python3 scripts/clean_pipeline.py --rules work/rules.json --out-dir output
  python3 scripts/verify_consistency.py --out-dir output --case-json <input_dir>/case.json --result-json output/result.json
  ```

## 好效果

- **相比基础 Agent 的新增价值（机制层面）**：
  1. **字典/工单先行 + 声明式规则外置**：规则与代码分离，同任务可逐字段审计与一键复跑，避免临时脚本隐式改表。
  2. **语义安全零填补 + `Decimal` 精确换算**：严格区分 `missing` / `ND` / `<LOD` / `-999` 与真值 `0`；杜绝 IEEE-754 浮点漂移；删失不等式（`<0.5`）、不确定度（`10.2 ± 0.4`）、歧义日期（`03/04/2024`）与未知单位（`ppm`）拒绝静默猜测。
  3. **主键冲突保护**：规范化近似去重同时保留区分维度；同主键数值冲突默认整组隔离入 `quarantine_rows.csv` 并写入 `change_log.jsonl`，避免误删真实差异。
  4. **报告与结果强制程序化对账**：`quality_report.md` 直接由 `quality_report.json` 渲染，再由独立脚本 `verify_consistency.py` 反向校验；负向自测已验证人为篡改报告计数时会被立即拦截。
- **离线自测验证结果（合成示例，非正式评测基准分数）**：
  - 在本地 Python 3.12 环境运行 `python3 scripts/self_test.py`，覆盖 GBK 编码、UTF-8-SIG BOM、表前说明行、空表、全空列、列数错位、真值 0/ND/`<LOD`/`-999`、Unicode 负号、Unicode 科学计数法、千分位与欧式小数逗号、内嵌单位、未知单位隔离、删失值与 `±` 不确定度、歧义日期、精确与近似重复、主键冲突隔离、负向报告篡改拦截及幂等复跑，全部断言通过。
  - 正式 3 个科研案例的对照得分与增益结论以平台官方 DeepSeek Harness 评测结果为准，本文档不虚构任何基准分数。
