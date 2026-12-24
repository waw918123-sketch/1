# 本地离线基准对照验证报告（`multistep-data-analysis` v3）

> **重要声明**：以下全部结果均在本地使用等价规模的**合成/高仿真数据**运行 `python -B tests/run_benchmarks.py` 实测获得，仅用于工程回归验证与“无护栏基线 vs 本 Skill 护栏”机制对比，**不冒充官方 DeepSeek Harness 评测成绩或官方测试数据集**。

## 1. 四大高仿真场景实测结果

| 场景 | 行数 | 核验状态 | 关键指标实测 | 图表格式 | 无护栏基线护栏通过数 | 本 Skill 护栏通过数 |
|---|---:|---|---|---|---|---|
| Concrete-1030 形态回归+诊断+敏感性 | 1030 | `12/12` 通过 | `R²=0.8258`，BP `p=0.4022`，残差正态性 `shapiro_wilk`，已执行 OLS 敏感性对照 | `pdf, png, svg` | `0 / 8` | `8 / 8` |
| Iris-bezdek-150 形态多组比较（无误猜 OLS） | 150 | `12/12` 通过 | `group_comparisons=4`，`ols_skipped_when_unspecified=true`（未盲猜目标列） | `pdf, png, svg` | `0 / 8` | `8 / 8` |
| Wine-178 SQLite 多表（整数类别防误算） | 178 | `12/12` 通过 | `sqlite_tables=2`，`wine_class` 已从连续数值列排除，未误猜 OLS | `pdf, png, svg` | `0 / 8` | `8 / 8` |
| 配对前后测 + 2×2 列联表（Fisher/Cramér's V） | 24 | `12/12` 通过 | `paired_tests=1`，`contingency_tests=1` | `pdf, png, svg` | `0 / 8` | `8 / 8` |

## 2. 8 项规则护栏对照维度
1. 语义分离 `missing`/`ND`/`<LOD`/`-999` 与真值 `0`（零静默填补、零静默删行）
2. 严防低基数整数类别编码与 ID 列混入连续变量统计
3. `task.md` 短语约束防误触发（裸词 `"group"`/`"categorical"` 不触发；未指明不盲猜 OLS 目标列）
4. 并行输出正态性（Shapiro / 大样本偏峰）+ Brown-Forsythe Levene + 参数/非参数检验 + BH-FDR/Holm
5. OLS 附 95% CI、Breusch-Pagan 异方差检验、VIF 共线性检查、残差 CSV 与双子图诊断图
6. 含 IQR 异常值时自动重算剔除前/后敏感性对照
7. 报告内嵌数字溯源表（JSON Path → 报告数值）
8. `verify_pipeline.py` 独立复算与头条数字硬对账

## 3. 复跑命令
```bash
python3 -B scripts/self_test.py
python3 -B tests/run_benchmarks.py
```

## 4. 平台历史记录参考
- v1（`#174045`）：`74.33%`
- v2（`#178607`）：`73.33%`（复盘发现盲目 `--auto` 误猜目标列存在反作用，已在 v3 通过约束短语解析与禁猜规则针对性修复）
- v3：待关闭 VPN 后正式提交平台评测（本文档不虚构任何未来得分）。
