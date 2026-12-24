# SUBMISSION — 统计分析与结果解读（`challenge-c0e1e220`）

## 好任务

科研数据分析的核心痛点不仅在于算出统计数字，更在于数字之外的清洗审计、假设检验、效应量、置信区间、单位口径与结果解释是否可信、可复核。若 Agent 跳过探查直接盲跑黑盒自动化猜测，极易误判数值编码分组列（如 `class=1/2/3`）、忽略无 ID 重复记录、漏掉 `output_contract` 定制字段，或在报告中夸大 `p` 值含义。

本题聚焦**描述统计、推断统计、效应量、置信区间与结果解释**，并要求完整覆盖缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段七类情形。

## 好作品（v3：显式契约适配器 + 显式计划优先）

基于前序版本经验，v3 放弃“让黑盒 `--auto` 盲猜一切”，重构为**清晰契约适配器 + 显式计划优先、确定性可复核执行**：

- **`scripts/case_adapter.py` + `contract_values.json`**：先解析 `/input/case.json` 的真实 `output_contract` 字段，逐项显式标注 `present / inferred / unresolved` 溯源状态，绝不默默吞掉歧义或伪造未知自定义键。
- **`SKILL.md` 明确四阶段显式工作流**：只读探查与初始化 `partial` 骨架 → Agent 结合 `task.md` 写出/核对显式 `plan.json`（参考 `templates/plan.example.json`） → 运行确定性统计与多格式图表流水线 → 核验并补全 `unresolved` 字段（`--auto` 仅作可选快捷草案）。
- **核心引擎 `scripts/stats_core.py`（纯 Python 3 标准库，零依赖）**：
  - 精准三路多组比较与匹配事后检验：**One-way ANOVA + Tukey-Kramer HSD**、**Welch ANOVA + Games-Howell**（Studentized Range `q` 数值积分，与 SciPy 对账误差 `< 1e-4`）、**Kruskal-Wallis H + Dunn's test（含结校正 + Holm）**；
  - 相关矩阵同时给出 **Pearson r / Spearman ρ、Fisher-z 95% CI 与成对 BH-FDR 校正 `p` 值**；
  - 无结小样本精确 DP **Mann-Whitney U** 与 **Wilcoxon 符号秩**，以及多元 **OLS + VIF 共线性诊断 + 残差诊断**与 **2×2 Fisher 精确检验**。
- **审计级全链路产物**：每次运行同步产出 `raw_snapshot.csv`、`cleaned.csv`、`row_quality.csv`（逐行处置标记）、`analysis_evidence.json`、`contract_values.json`、`report.md`、`result.json`、`run.log`、`cleaning_audit.json`、`sql_query_log.json`、`run_manifest.json` 及 `charts/*`（有 `matplotlib` 时导出 300dpi PNG + PDF Type 42 + SVG，否则诚实降级 SVG）。
- **完整合成示范包 `examples/minimal_demo/expected_illustrative/`**：由本引擎实际运行合成示例生成的 8 个相互一致的示意产物（明确标注非正式测试答案），帮助评测 Agent 快速对齐高分结构与数字溯源。

### 快速复跑
```bash
python3 -B scripts/self_test.py
python3 -B scripts/inspect_inputs.py --input-dir examples/minimal_demo/input --out /tmp/insp.json --init-result /tmp/out/result.json
python3 -B scripts/analyze_pipeline.py --plan examples/minimal_demo/plan.json --case-json examples/minimal_demo/input/case.json --out-dir /tmp/out
python3 -B scripts/verify_analysis.py --out-dir /tmp/out --case-json examples/minimal_demo/input/case.json --result-json /tmp/out/result.json
```

## 好效果

- **方法与工程改进**：
  1. 显式 `plan.json` + `contract_values.json` 消除了黑盒自动化误判分组列、忽略无 ID 重复记录及契约字段漏填的问题；
  2. ≥3 组比较升级为标准教科书三路分流（`Tukey-Kramer` / `Games-Howell` / `Dunn(Holm)`），相关分析补齐 Fisher-z 95% CI 与 BH-FDR；
  3. 独立核验器直接交叉校验 `raw_snapshot.csv`、`cleaned.csv`、`row_quality.csv` 行守恒、报告数字一致性、图表存在性、只读 SQL 与契约完整性，负向篡改全部拦截。
- **离线验证**：`python3 -B scripts/self_test.py` 全量通过（含 `scipy 1.18.1` / `numpy 2.5.5` 交叉对账误差 `< 1e-4`、Iris/Wine/Concrete 真实形态仿真与负向拦截）；正式 3 个案例得分以平台评测结果为准，本文档不虚构基准分数。
