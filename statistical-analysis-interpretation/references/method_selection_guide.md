# 统计方法选择决策树（覆盖七类高频情形）

本指南帮助 Agent 在运行 `analyze_pipeline.py` 前，根据**研究设计、变量类型、样本量、分布正态性与方差齐性**选定正确方法，并同步保留备选敏感性对照。

## 1. 组间连续指标比较

| 设计结构 | 组数 | 正态性 & 样本量 | 方差齐性（Brown-Forsythe） | 主检验 | 必配效应量 | 必配区间 / 校正 |
|---|---:|---|---|---|---|---|
| 单样本 vs 常数 `μ₀` | 1 | 满足 | — | One-sample t-test | Hedges' g | 均差 t-CI + g 近似 CI |
| 单样本 vs 常数 `μ₀` | 1 | 偏离/小样本 | — | Wilcoxon signed-rank | 配对秩二列相关 | 中位数差（注明剔除 0 差对数） |
| 两独立组 | 2 | 满足 | 齐性 | Welch's t-test（默认稳健） | Hedges' g + Cohen's d | Welch 差值 CI + g CI |
| 两独立组 | 2 | 满足 | 不齐 | Welch's t-test | Hedges' g + Glass's Δ | Welch 差值 CI + g CI |
| 两独立组 | 2 | 偏离/小样本 | 任意 | Mann-Whitney U（含结校正） | 秩二列相关（Cliff's δ） | 中位数差 Bootstrap CI + HL 位移 |
| 配对/前后测 | 2 | 差值正态 | — | Paired t-test | Hedges' g_z | 差值 t-CI |
| 配对/前后测 | 2 | 差值非正态 | — | Wilcoxon signed-rank | 配对秩二列相关 | 中位数差（注明 0 差剔除） |
| 多独立组 | ≥3 | 满足 | 齐性 | One-way ANOVA（Fisher's F） | η² 与 ω² | **Tukey-Kramer HSD**（Studentized Range q 精确分流 + 95% CI） |
| 多独立组 | ≥3 | 满足 | 不齐 | Welch's ANOVA | η² 与 ω² | **Games-Howell**（Welch-Satterthwaite 自由度 + 95% CI） |
| 多独立组 | ≥3 | 偏离/小样本 | 任意 | Kruskal-Wallis H（含结校正） | ε² 与 η²_H | **Dunn's test**（合并秩方差含结校正 + **Holm** 校正） |

> 严禁将 ≥3 组直接拆成多次未校正的两样本 t 检验；即使整体检验显著，两两事后比较亦必须经过 Holm / BH / Bonferroni 校正。

## 2. 分类变量、相关与回归

| 任务 | 适用方法 | 假设检查 / 注意事项 | 效应量 & 区间 |
|---|---|---|---|
| 2×2 列联表 | Pearson χ²（期望频数 ≥5）；否则 Fisher 精确检验 | 报告最小期望频数与 `<5` 单元格占比 | Cramér's V + OR（Woolf CI，含 0 单元格 Haldane-Anscombe +0.5 修正） |
| R×C 列联表 | Pearson χ² | 若 `>20%` 单元格期望频数 `<5`，标注近似失效风险 | Cramér's V |
| 两连续变量相关 | Pearson r 与 Spearman ρ 并列 | 大离群点或非线性关系会扭曲 r，须结合散点图核查 | r²、Fisher-z 95% CI |
| 线性预测/建模 | 简单或多元 OLS 回归 | 残差正态性检验、预测值-残差²异方差代理检验、多重共线性奇异检查 | R²、调整 R²、RMSE、系数 t-CI |

## 3. 图表选择原则

- **组间分布比较**：优先**分组箱线图 / 叠加散点**（展示中位数、IQR、样本量与异常点）；避免仅画柱状图（dynamo plot）掩盖偏态与离群值。
- **相关与回归**：优先**散点图 + 趋势线**，便于一眼识别杠杆点与非线性。
- **大样本正态性诊断**：`n >= 300` 时 Shapiro-Wilk 对微小偏离极为敏感，必须同时查看偏度 `G1`、超额峰度 `G2` 与分布图形。
