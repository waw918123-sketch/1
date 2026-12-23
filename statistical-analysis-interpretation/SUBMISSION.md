# SUBMISSION — 统计分析与结果解读（`challenge-c0e1e220`）

## 好任务

科研数据分析的难点往往不在“算出一个数字”，而在数字之外是否可信、可复核。基础 AI Agent 常把缺失值当成 `0` 或静默删除、混淆哨兵值与真值 `0`、漏做去重、把 ≥3 组拆成未校正的两样本 t 检验、跳过正态性与方差齐性假设检验、只报 `p` 值而缺失效应量与置信区间、把 `p < 0.05` 误读为“证明有效”，或在面对 SQLite 字段时忽略单位与类型。

本题聚焦**描述统计、推断统计、效应量、置信区间与结果解释**，并要求同时覆盖缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段七类情形，形成可复核、可直接接入科研流程的新增价值。

## 好作品

v2 重构围绕**一键端到端、数值可交叉对账、真实多图预览与高密度执行卡**设计（全部为 UTF-8 纯文本，无二进制与符号链接）：

- **`SKILL.md`（精简高密度执行卡）**：第一优先指引评测 Harness 运行 `--auto` 一键端到端流水线，内置动态 `SKILL_DIR` 探测与 64 请求 / 900s / 16384 tokens 预算控制。
- **`scripts/analyze_pipeline.py`（支持 `--auto` 与 `--plan`）**：`--auto` 直接读取 `/input` 下的 `case.json`、`task.md` 及 CSV/TSV/TXT/JSON（含 UTF-16LE/BE/BOM 探测）与只读 SQLite（`mode=ro` + `PRAGMA query_only=ON`），自动初始化并最终回填保留原始 `case_id` 与全部 `output_contract` 键的 `result.json`，生成程序化报告 `analysis_report.md`（显式包含**统计显著 vs 实际意义**、**置信区间正确语义**、**去异常前/后与参数/非参数敏感性对照**、**≥3 组强制多重比较校正**及 `UNKNOWN_NEEDS_CONFIRMATION`），并自动调用 `verify_analysis.py` 对账。
- **`scripts/stats_core.py`（纯 Python 3 标准库统计引擎）**：高精度分布函数、Shapiro-Wilk（AS R94）、D'Agostino-Pearson K²、Brown-Forsythe/Levene、Welch/Student/配对/单样本 t、小样本无结精确 DP 检验（Mann-Whitney U 与 Wilcoxon 符号秩）与含结渐近校正、Fisher/Welch ANOVA、Kruskal-Wallis H、Holm/BH/Bonferroni 校正、Pearson/Spearman 相关矩阵、简单/多元 OLS（含 VIF 多重共线性与残差诊断）、2×2 Fisher 精确检验、效应量（Hedges' g / Cliff's δ / η² / ω² / ε² / Cramér's V）与确定性 Bootstrap CI。
- **`scripts/render_charts.py`（多格式图表引擎）**：优先检测 `matplotlib` 导出 **300dpi PNG + PDF（Type 42 TrueType 字体）+ SVG**（直方图、分组箱线叠抖动散点、Q-Q 图、散点回归+95%置信带与残差双联图、相关系数热图）；无 `matplotlib` 时自动降级为纯标准库高质量 SVG 并诚实记录限制。
- **`scripts/verify_analysis.py` & `scripts/self_test.py`**：独立核验输入不可变性、输出哈希、行守恒、统计边界、报告数字一致性、图表存在性、只读 SQL 与契约完整性；自测含 SciPy/NumPy 交叉对账、三类 UCI 风格合成/SQLite 仿真与四类负向篡改拦截。
- **`references/`、`templates/`、`examples/`**：方法决策树、统计规范与解读红线、SQLite 审计规范、输出契约检查表、分析计划/报告模板及最小合成示例。

### 快速复跑
```bash
python3 -B scripts/self_test.py
python3 -B scripts/analyze_pipeline.py --auto --input-dir /input --out-dir /app/output --work-dir /app/work
```

## 好效果

- **机制层面新增价值**：
  1. `--auto` 将探查、早存 `partial` 骨架、清洗审计、自动选型推断、强制多重比较校正、多图渲染、报告生成与独立核验收敛为单条确定性命令，大幅减少步骤遗漏与手写错误。
  2. 统计内核在纯标准库零依赖前提下，通过 `self_test.py` 与 `scipy 1.18.1` / `numpy 2.5.5` 逐项交叉对账（误差均 `< 1e-4`），并补齐小样本精确 DP p 值与 OLS/VIF 共线性诊断。
  3. 报告强制区分统计显著性与实际意义，显式披露置信区间正确语义、参数/非参数及去异常前/后敏感性对照、未确认单位与图表后端限制。
- **离线验证与边界**：
  - `python3 -B scripts/self_test.py` 全部通过（含 SciPy/NumPy 交叉对账、UTF-16、脏 CSV、Concrete/Iris/Wine 风格合成与 SQLite 只读仿真、四类负向篡改拦截）。
  - 正式 3 个固定案例得分以平台官方 DeepSeek Harness 评测结果为准，本文档不虚构任何基准分数。
