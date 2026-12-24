# 统计分析与结果解读报告 — `EXAMPLE-SYNTHETIC-DEMO-001`

## 1. 基本信息与可复现环境
- 数据来源：`examples\minimal_demo\input\sample_lab.csv`
- 输入 SHA256：`efffb92d877585cfa4d8ad6f7a5a3492242447834503ffd186e0d124225cb951`
- Python 版本：`3.12.10 (tags/v3.12.10:0cc8128, Apr  8 2025, 12:21:36) [MSC v.1943 64 bit (AMD64)]` | 图表后端：`stdlib_svg_fallback`（格式：`svg`）
- 随机种子：`42` | α=`0.05` | 置信水平=`0.95` | 多重比较校正=`holm`

## 2. 数据质量与清洗审计
- 原始记录数：**15**
- 精确去重移除：**1**
- 主键冲突整组隔离：**0**
- 最终进入分析记录数：**14**（行守恒：`True`）

| 字段 | 单位/口径 | 缺失数 | 哨兵剔除 | 删失保留 | 真值0保留 | 解析失败 |
|---|---|---:|---:|---:|---:|---:|
| `id` | `UNKNOWN_NEEDS_CONFIRMATION` | 0 | 0 | 0 | 0 | 0 |
| `group` | `UNKNOWN_NEEDS_CONFIRMATION` | 0 | 0 | 0 | 0 | 0 |
| `conc_mg_L` | `mg/L` | 1 | 1 | 1 | 1 | 0 |
| `dose` | `UNKNOWN_NEEDS_CONFIRMATION` | 0 | 0 | 0 | 0 | 0 |

## 3. 统计分析结果

### [desc_main] `descriptive`
| 字段 | 单位 | n | 缺失 | 均值 | SD | 中位数 | IQR | 均值CI | 偏度 | 峰度 | Shapiro-Wilk p |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|
| `conc_mg_L` | `mg/L` | 11 | 1 | 17.0909 | 10.3127 | 15.4000 | 7.6500 | [10.1628, 24.0190] | 1.0968 | 3.5456 | 0.0781 |
| `dose` | `UNKNOWN_NEEDS_CONFIRMATION` | 14 | 0 | 2.7500 | 1.4790 | 2.9500 | 3.0500 | [1.8961, 3.6039] | -0.0180 | -1.5734 | 0.0274 |

### [cmp_conc_group] `group_comparison`
- 指标：`conc_mg_L`（单位：`mg/L`）按 `group` 分组（k=3）
- 选择依据：3 组存在非正态分布或小样本风险，主检验选用 Kruskal-Wallis H + Dunn's test（HOLM），避免误套两样本 t 检验或经典 ANOVA。
- 主检验：**Kruskal-Wallis H (tie-corrected)**，统计量=`6.7273`，p=`0.0346`
- 效应量：**epsilon_squared (and eta_squared_H)** = `0.6727`（大（large, >=0.14））
- 统计显著 vs 实际意义：统计显著（p=0.0346 < α=0.05），但不可表述为“证明有效”；实际/科研意义须结合效应量（大（large, >=0.14））与置信区间宽度综合判断。

#### 敏感性对照（参数 vs 非参数 / 去异常前 vs 去异常后）
| 对照方案 | 检验方法 | p 值 |
|---|---|---:|
| `one_way_anova` | One-way ANOVA (Fisher's F) | 0.1081 |
| `welch_anova` | Welch's one-way ANOVA | 0.0702 |
| `kruskal_wallis` | Kruskal-Wallis H (tie-corrected) | 0.0346 |
| 去异常值后（剔除 1 点） | One-way ANOVA (Fisher's F) | 0.0023 |

#### 事后两两比较（事后两两比较采用与 Kruskal-Wallis 匹配的 Dunn's test（含结校正合并秩方差 + HOLM 校正，3 对）。）
| 配对比较 | 方法 | 统计量 | 差值 | 95% CI | 原始 p | 校正后 p | 显著 |
|---|---|---:|---:|---|---:|---:|---|
| Control vs TreatA | Dunn's test (HOLM) | z=-1.7765 | -5.4500 | NA | 0.0757 | 0.1513 | False |
| Control vs TreatB | Dunn's test (HOLM) | z=-2.5660 | -10.3500 | NA | 0.0103 | 0.0309 | True |
| TreatA vs TreatB | Dunn's test (HOLM) | z=-0.8528 | -4.9000 | NA | 0.3938 | 0.3938 | False |

### [corr_mat] `correlation_matrix`
- 变量矩阵（2 列）：`conc_mg_L, dose`（已生成相关系数热图，并在 JSON 保留成对 Fisher-z 95% CI 与 BH-FDR 校正 p 值）

| 变量对（按 |r| 降序 Top 8） | Pearson r | 95% CI (Fisher-z) | BH-FDR p |
|---|---:|---|---:|
| `conc_mg_L` vs `dose` | 0.5693 | [-0.0464, 0.8715] | 0.0676 |

### [corr_dose_conc] `correlation`
- 变量：`dose` vs `conc_mg_L`（n=11）
- Pearson r = `0.5693`，p = `0.0676`，Fisher-z CI = `['-0.0464', '0.8715']`（强相关（0.5<=|r|<0.7））
- Spearman ρ = `0.8702`，p = `4.954e-04`（很强相关（|r|>=0.7））
- 统计显著 vs 实际意义：未达统计显著（p=0.0676 >= α=0.05），仅表明当前样本证据不足以拒绝零假设，不能表述为“证明两组相等/无效”。

### [ols_dose_conc] `regression`
- 目标：`conc_mg_L` ~ `dose`（n=11）
- R² = `0.3241` | 调整 R² = `0.2490` | RMSE = `8.0838` | F = `4.3155` (p=`0.0676`)

| 项 | 系数 | SE | t | p | 95% CI | VIF |
|---|---:|---:|---:|---:|---|---:|
| `(Intercept)` | 5.0384 | 6.3970 | 0.7876 | 0.4512 | [-9.4326, 19.5094] | — |
| `dose` | 3.9575 | 1.9051 | 2.0774 | 0.0676 | [-0.3520, 8.2671] | — |
- 残差正态性：Shapiro-Wilk (AS R94) p=`5.717e-05`

## 4. 图表选择建议与产出
- `desc_main`：推荐 **分布直方图（conc_mg_L）**（直观检查偏态、多峰与均值/中位数分离。）→ svg: `charts/desc_main_conc_mg_L_hist.svg`
- `desc_main`：推荐 **正态 Q-Q 图（conc_mg_L）**（配合 Shapiro-Wilk/D'Agostino 判断正态性假设偏离位置。）→ svg: `charts/desc_main_conc_mg_L_qq.svg`
- `desc_main`：推荐 **分布直方图（dose）**（直观检查偏态、多峰与均值/中位数分离。）→ svg: `charts/desc_main_dose_hist.svg`
- `desc_main`：推荐 **正态 Q-Q 图（dose）**（配合 Shapiro-Wilk/D'Agostino 判断正态性假设偏离位置。）→ svg: `charts/desc_main_dose_qq.svg`
- `cmp_conc_group`：推荐 **分组箱线图（叠抖动散点/离群点）**（同步呈现中位数、IQR、个体分布、样本量与异常点，避免柱状图掩盖分布。）→ svg: `charts/cmp_conc_group_boxplot.svg`
- `corr_mat`：推荐 **相关系数热图**（全局检视多变量间线性相关强度与潜在共线性风险。）→ svg: `charts/corr_mat_heatmap.svg`
- `corr_dose_conc`：推荐 **散点回归（95%置信带）+ 残差双联图**（同时检查线性关系、离群杠杆点与残差异方差/非线性。）→ svg: `charts/corr_dose_conc_scatter_resid.svg`
- 图表后端限制：当前运行环境未安装 matplotlib，已自动降级为纯标准库 SVG 矢量图；未生成 300dpi PNG/PDF 预览。

## 5. 结果解读与限制警示
- **统计显著 vs 实际意义**：`p < α` 不等同于“证明有效”或因果结论；`p >= α` 不等同于“证明无差异/相等”，必须结合效应量与置信区间综合判定。
- **置信区间正确语义**：置信区间描述的是总体参数估计的不确定性，**不是**单个观测值的取值范围（个体范围应使用预测区间）。
- 本次分析识别的不确定性与人工确认项：
  - 当前运行环境未安装 matplotlib，已自动降级为纯标准库 SVG 矢量图；未生成 300dpi PNG/PDF 预览。
  - 字段 `id` 未在数据字典中确认单位，标注为 UNKNOWN_NEEDS_CONFIRMATION，请人工核实。
  - 字段 `group` 未在数据字典中确认单位，标注为 UNKNOWN_NEEDS_CONFIRMATION，请人工核实。
  - 字段 `conc_mg_L` 存在 1 个缺失值，未做静默均值/0 填补。
  - 字段 `conc_mg_L` 识别并隔离 1 个疑似哨兵值。
  - 字段 `conc_mg_L` 存在 1 个删失表达式（如 <LOD），已保留未剥离不等号。
  - 字段 `dose` 未在数据字典中确认单位，标注为 UNKNOWN_NEEDS_CONFIRMATION，请人工核实。
