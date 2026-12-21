# 图注模板（中英文独立可读）

## 中文图注模板

**图 {figure_index} | {title}。** {panel_descriptions} 误差棒表示 **{error_bar_definition}**（若无误差棒请删去此句）。统计方法：{statistical_methods}（显著性阈值 α = {alpha}，多重比较校正：{multiple_testing}；若无假设检验请注明“描述性可视化，未执行显著性检验”）。样本量：总记录数 `N = {total_n}`，有效绘图样本数见各面板标注；缺失/哨兵/异常值处置：{missing_and_outlier_policy}。配色方案：{palette_name}（色觉障碍模拟与灰度打印区分度已通过审计 / 存在告警见报告）。数据来源：`{source_name}`（SHA256 前 12 位：`{sha256_prefix}`）。

## English Caption Template

**Figure {figure_index} | {title_en}.** {panel_descriptions_en} Error bars represent **{error_bar_definition_en}**. Statistical methods: {statistical_methods_en} (α = {alpha}, multiple-testing correction: {multiple_testing_en}). Sample sizes: total records `N = {total_n}`, with per-panel valid `n` annotated directly in the figure. Missing/sentinel/outlier handling: {missing_and_outlier_policy_en}. Palette: {palette_name} (CVD/grayscale audit status: {palette_audit_status}). Data source: `{source_name}` (SHA256 prefix: `{sha256_prefix}`).

## 必查五要素

1. 面板编号（A/B/C/D）与图面顺序一一对应；
2. 每个变量的**含义 + 单位**（无量纲须显式写 `dimensionless` / 无量纲）；
3. **误差棒定义**（SD / SE / 95% CI / IQR，禁止只写“误差线”）；
4. **样本量 `n`** 与剔除/缺失/异常保留规则；
5. **统计检验名称、双尾/单尾、校正方法与精确 `p` 值**（如有）。
