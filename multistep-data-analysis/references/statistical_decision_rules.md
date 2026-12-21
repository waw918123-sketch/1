# 统计方法选择与前提诊断规则

本 Skill 坚持“先查前提、并行留证、多重校正、报告效应量”：

| 分析场景 | 检验前提与诊断 | 默认推荐方法 | 同时保留的对照/效应量 |
|---|---|---|---|
| 单变量描述 | 检查 `n`、零方差、偏度、超额峰度 | 偏态/异常多时优先报告 `median` + `IQR`；近似对称时报告 `mean` + `SD` | `SE`、`min/max`、`CV`、IQR/MAD 异常边界 |
| 两组比较 | 各组 `Jarque-Bera` 正态性 + `Brown-Forsythe Levene` 方差齐性 | 全组正态且齐方差 → `student_t`；全组正态但方差不齐 → `welch_t`；违背正态或小样本 → `mann_whitney_u` | 全部三种 p 值 + Cohen's `d`、Hedges' `g`、Cliff's `delta` |
| 多组比较（`k >= 3`） | 各组正态性 + Brown-Forsythe Levene | 全组正态且齐方差 → `anova`；全组正态但方差不齐 → `welch_anova`；非正态 → `kruskal_wallis` | 全部三种 p 值 + `eta^2`、`omega^2`、`epsilon^2` |
| 相关性分析 | 检查线性 vs 单调与异常点影响 | 线性近似无强离群 → Pearson `r`；偏态/有序/离群 → Spearman `rho` | 同时输出两种相关系数及双侧 p 值 |
| 多重检验 | 同家族检验个数 `m >= 2` | 探索性研究默认 `BH-FDR`；强控制族错误率选 `Holm-Bonferroni` | 同时保留原始 `p` 与校正 `q/p_adj` |
| 线性回归（OLS） | 检查 `n > p + 1`、设计矩阵满秩、自变量 `VIF` | 报告系数、`SE`、`t`、`p`、`R^2`、`adj_R^2`、`RMSE`、`MAE` | 若任一 `VIF >= 10` 强制附带共线性警告 |
| 列联表独立性 | 检查期望频数 `<5` 单元格占比 | 2x2 且低期望占比 `>20%` → `fisher_exact`；其余 → `chi2` | Cramér's `V` 与低期望频数占比 |

> 注：所有 p 值均基于标准库 `math.lgamma` 实现的正规化不完全 Beta / Gamma 函数计算；相关系数与回归结果均不得直接解读为因果关系。
