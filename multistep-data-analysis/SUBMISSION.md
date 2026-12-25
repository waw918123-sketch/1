# SUBMISSION — 科研多步骤数据分析 Skill（`agent-6aefb2fd`）

## 好任务

真实科研数据分析很少是一步到位的单文件编程题，而是跨多环节的编排链条：**导入与字段对齐（含表格与 SQLite 数据库） → 清洗与异常审计 → 统计分析与前提校验 → 图表选型与可视化 → 数字回填报告与复算核验**。任意一步口径走偏（例如把“未检测”或 `-999` 当真值、静默删掉异常值、不校验正态性与方差齐性就硬套 t 检验/ANOVA、未做多重比较校正、SQLite 误执行写操作、或报告数字与结果表对不上），都会让整份分析失真，迫使科研人员返工重算。

本项目针对上述高频痛点，交付一套 **纯 Python 3 标准库实现（零第三方依赖）、全链路 `step_ledger.jsonl` 留痕、SQLite 强制只读安全隔离、假设前提驱动、报告同源回填并经独立复算核验** 的可复用 Skill。

## 好作品

- **目录结构**（全部为 UTF-8 纯文本，无二进制文件与符号链接）：
  - `SKILL.md`：Agent 入口与五阶段标准工作流，含动态 `SKILL_DIR` 探测、64/900s/16384 预算控制与绝对红线。
  - `scripts/step_ingest.py`：只读探查 CSV/TSV/TXT 与 SQLite 数据库（SHA256、编码/BOM、字段画像、schema/外键），尽早生成保留原始 `case_id` 和全部 `output_contract` 键的诚实 `partial` `result.json` 骨架。
  - `scripts/stat_math.py`：纯标准库统计数学库（不完全 Beta/Gamma 特殊函数、描述统计、Jarque-Bera 正态性、Brown-Forsythe Levene 方差齐性、Welch/Student t、Mann-Whitney U、ANOVA/Welch ANOVA、Kruskal-Wallis H、Pearson/Spearman、BH-FDR/Holm 多重校正、OLS 回归与 VIF、列联表卡方/Cramér's V/2x2 Fisher 精确检验）。
  - `scripts/svg_charts.py`：纯标准库矢量 SVG 图表渲染器（直方图、分组箱线图、散点+OLS 回归线、相关性热力图），显式标注 `n` 与误差/分位数定义。
  - `scripts/step_pipeline.py`：声明式配置驱动执行引擎，输出 `cleaned_data.csv`、`cleaning_report.json`、`sql_audit.json`、`stats_summary.json`、`chart_recommendations.json`、`figures/*.svg`、`report_claims_index.json`、`analysis_report.md`、`run_manifest.json` 与 `step_ledger.jsonl`。
  - `scripts/verify_pipeline.py`：独立复算对账核验（输入不可变性、输出 SHA256、行守恒、从原始输入独立重算 `n`/`mean`/`median`/`sd`、报告数字一致性、无 NaN/Inf、SVG 合法性、步骤台账完整性与 `output_contract` 全键检查）。
  - `scripts/self_test.py`：离线回归自测（合成脏 CSV + 合成 SQLite + 边界用例 + 幂等复跑 + 4 类负向篡改拦截）。
  - `references/`、`templates/`、`examples/`：配置规范、统计决策规则、图表选型指南、异常处理手册、交付核对清单、可复用模板与明确标注的最小示例。
- **适用条件与限制**：
  - 适用于任何 Python 3.9+ 环境（无需安装 pandas/numpy/scipy/matplotlib），直接支持 CSV/TSV/TXT 与 SQLite 数据库。
  - 遵循严格零填补与异常保留策略（不静默丢行、不对缺失/哨兵插补）；对于需要 PNG/PDF 预览的场景，若容器已装有可选渲染工具可额外导出。
  - 不负责复杂因果推断建模、深度学习训练、数据库运维权限治理或出版级排版。
- **快速复跑方式**：
  ```bash
  python3 -B scripts/self_test.py
  python3 -B scripts/step_ingest.py --input-dir <input_dir> --out work/inspection_report.json --init-result out/result.json
  python3 -B scripts/step_pipeline.py --spec work/pipeline_spec.json --out-dir out
  python3 -B scripts/verify_pipeline.py --out-dir out --case-json <input_dir>/case.json --result-json out/result.json
  ```

## 好效果

- **相比基础 Agent 的新增价值（机制层面）**：
  1. **全链路步骤台账与零依赖稳定性**：`step_ledger.jsonl` 逐步记录输入/输出 SHA256、行数与耗时；零第三方依赖避免评测容器缺库崩盘。
  2. **SQLite 强制只读安全审计**：连接层 `mode=ro` + `PRAGMA query_only = ON` + 语句层只读白名单三重防护，自动记录查询结果哈希并拦截写/DDL/多语句拼接。
  3. **前提校验驱动统计分析**：同步产出参数与非参数检验、效应量、多重比较校正（BH-FDR/Holm）与 OLS 共线性 VIF 诊断，消除“拍脑袋选检验”与假阳性风险。
  4. **同源报告与独立反向复算**：报告数字由结构化 JSON 回填至 `report_claims_index.json`，再由 `verify_pipeline.py` 从原始输入独立重算 `n`/`mean`/`median`/`sd` 对账。
- **离线自测验证结果（合成样例，非正式评测基准分数）**：
  - 本地运行 `python -B scripts/self_test.py` 全部断言通过：覆盖 `stat_math` 精确性、脏 CSV 端到端全链路、SQLite 只读审计与写操作拦截、OLS 共线性 VIF 警告、空表/单行/零方差边界、幂等复跑，以及 4 类负向篡改拦截（篡改报告哈希、篡改统计值、删减 `output_contract` 键、篡改原始输入）。
  - 正式 3 个科研案例的对照得分与增益以平台官方 DeepSeek Harness 评测结果为准，本文档不虚构任何基准分数。
