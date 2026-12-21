# SUBMISSION — 统计分析与结果解读（`challenge-c0e1e220`）

## 好任务

科研数据分析的难点往往不在“算出一个数字”，而在数字之外是否可信、可复核。实际工作中，基础 AI Agent 常把缺失值当成 `0` 或静默整行删除、把哨兵值 `-999` 和真值 `0` 混在一起、忽略重复记录导致样本量虚增、把三组数据塞进未校正的两样本 t 检验、跳过正态性与方差齐性假设检验、只报 `p` 值而不给效应量与置信区间、甚至将 `p < 0.05` 误读为“证明有效”。当数据来自 SQLite 数据库时，字段声明类型与单位口径（如 `mg` vs `μg`）更常被忽略，查询过程也缺乏留痕。

本题聚焦**描述统计、推断统计、效应量、置信区间与结果解释**，并要求同时覆盖缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段七类高频情形，形成独立、可复核、可直接接入科研流程的新增价值。

## 好作品

本作品交付一个**纯 Python 3 标准库实现（零第三方依赖）**、配置驱动、支持 CSV/TSV/JSON 与只读 SQLite 数据库的可复用 Skill（`statistical-analysis-interpretation`）：

- **目录结构**（全部 UTF-8 纯文本，无二进制文件与符号链接）：
  - `SKILL.md`：包含合法 YAML frontmatter、动态 `SKILL_DIR` 探测（兼容 `/skills/weekly-skill`、`/app/submission`、`.`）、预算节奏（64 次请求 / 900s / 16384 tokens）与四阶段标准工作流。
  - `scripts/stats_core.py`：高精度纯标准库统计计算核心（正态/t/χ²/F 分布、Shapiro-Wilk AS R94、D'Agostino-Pearson K²、Brown-Forsythe/Levene、Welch/Student/配对/单样本 t、Mann-Whitney U、Wilcoxon 符号秩、Fisher/Welch ANOVA、Kruskal-Wallis H、Holm/BH/Bonferroni 多重校正、Pearson/Spearman、简单/多元 OLS 回归、2×2 Fisher 精确检验与列联表 χ²、确定性种子 Bootstrap CI）。
  - `scripts/inspect_inputs.py`：只读探查表格与 SQLite（`mode=ro` + `PRAGMA query_only=ON`），输出 SHA256 基线、DDL、编码/缺失/哨兵/真值 `0`/删失/异常值/单位画像，并尽早生成保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json` 骨架。
  - `scripts/analyze_pipeline.py`：按声明式 `analysis_plan.json` 完成行守恒清洗、自动假设驱动检验选型、含/剔除异常值敏感性对照、pure-SVG 箱线图与散点趋势图、程序化报告 `analysis_report.md`、`cleaning_audit.json`、`sql_query_log.json`、`change_log.jsonl` 与 `run_manifest.json`（含复跑命令）。
  - `scripts/verify_analysis.py`：独立核验输入不可变性（SHA256）、输出哈希、行守恒、统计量合理性边界（`p ∈ [0,1]`、`CI` 有序、`p_adj >= p_raw`、`R² ∈ [0,1]`）、报告与 JSON 数字一致性、只读 SQL 审计与 `output_contract` 完整性。
  - `scripts/self_test.py`：离线回归自测脚本（仅用临时合成 CSV/SQLite 样例，并含三类负向篡改拦截测试）。
  - `references/`、`templates/`、`examples/`：方法选择决策树、统计口径与解读红线、SQLite 审计规范、输出契约检查表、可复用配置/报告模板与明确标注的最小合成示例。
- **适用边界与限制**：
  - 适用于 Python 3.9+ 环境下的常规单/两/多组连续比较、配对比较、相关性、简单/多元 OLS 回归与列联表分析，零外部包依赖。
  - 不覆盖实验设计、样本量估算、混合效应模型、生存分析或论文成稿；对于未在数据字典中声明的单位，显式标注 `UNKNOWN_NEEDS_CONFIRMATION` 而拒绝猜测。
  - 小样本非参数检验（`min(n) < 10`）采用含结校正与连续性校正的正态近似，并在输出中主动标注精确置换复核建议。
- **调用方式**：
  ```bash
  python3 -B scripts/self_test.py
  python3 -B scripts/inspect_inputs.py --input-dir /input --out /app/work/inspection_report.json --init-result /app/output/result.json
  python3 -B scripts/analyze_pipeline.py --plan /app/work/analysis_plan.json --out-dir /app/output
  python3 -B scripts/verify_analysis.py --out-dir /app/output --case-json /input/case.json --result-json /app/output/result.json --out /app/output/verification_report.json
  ```

## 好效果

- **相比基础 Agent 的新增价值（机制层面）**：
  1. **零依赖确定性复算**：纯 Python 3 标准库实现核心分布与假设检验，杜绝因环境缺少 `scipy`/`statsmodels` 或包版本差异导致的报错或结果漂移，配合固定随机种子与 `run_manifest.json` 保证可复跑。
  2. **七类情形全链路留痕**：缺失值、哨兵值、删失表达与真值 `0` 严格分离；主键冲突整组隔离；异常值默认保留并同步给出剔除敏感性对照；SQLite 全程只读并保存 DDL 与查询日志。
  3. **假设先行与谨慎解读**：按正态性、方差齐性与组数自动匹配参数/非参数主检验并附敏感性对照，强制输出效应量、置信区间与 Holm/BH 校正，杜绝 `p` 值误读。
  4. **报告与结果双向对账**：`analysis_report.md` 由 `analysis_results.json` 程序化渲染，经 `verify_analysis.py` 反向校验；负向测试验证人为篡改报告行数、删除契约字段或注入写 SQL 都会被立即拦截。
- **离线自测结果（合成数据，非正式评测基准分数）**：
  - 使用 `python -B scripts/self_test.py` 在本地 Python 3.12 环境完成分布精度校准（正态/t/χ²/F 临界值、Shapiro-Wilk 正态 vs 偏态、D'Agostino-Pearson、多重校正、OLS、Fisher 精确检验）、脏 CSV 端到端流水线、SQLite 只读查询流水线及负向篡改拦截测试。
  - 正式 3 个固定科研案例（含主办方说明的完整数据集与 SQLite 快照）的对照分数与增益结论以平台官方 DeepSeek Harness 评测结果为准，本文档不虚构任何基准分数。
