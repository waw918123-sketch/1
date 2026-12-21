# 边缘情况与异常处理规范

| 场景 | 识别方式 | 标准处置策略 |
| :--- | :--- | :--- |
| **缺失值 / ND / `<LOD` / 哨兵值（`-999`、`-9999`）** | `viz_common.classify_value()` 按缺失词表与数值哨兵检测 | **严禁**填补为均值或 0；绘图时仅剔除对应面板不可用的缺失点，并在图注、`plot_data_trace.json` 与 `uncertainty` 中精确写明 `n_valid` / `n_missing` / `n_sentinel` / `n_censored` |
| **真值 `0`** | 字符串 `"0"`、`"0.0"`、数值 `0` | 明确归类为有效真值，绝不与缺失混淆 |
| **异常值（Tukey 1.5×IQR）** | 对每组/每列计算 `Q1`/`Q3`/`IQR` | **默认保留绘制并标记计数**，绝不静默删点；如需剔除必须另行记录依据并对比前后统计量 |
| **完全重复记录** | 按整行规范化 tuple 检测 | 探查与报告中披露重复行数；不静默去重，留待明确口径指示 |
| **极小样本（`n < 10/组` 或 `n < 3`）** | 统计前检查各组样本数 | `n < 10` 时 `box_jitter` 自动突出全部个体散点并告警四分位数不稳定；`n < 3` 跳过 `t`/`ANOVA` 检验并在报告写明“样本量不足，不执行推断检验” |
| **高基数分类（`> 8` 类）** | 检查分组唯一值数量 | 触发 `WARN`；推荐聚合为 Top-7 + `Other` 或拆分为分面，防止色板超过色觉障碍安全容量 |
| **常数列（方差为 0）** | `std == 0` | 相关矩阵与回归跳过除以 0，标记为 `NaN / constant` 并在图注中注明 |
| **对数轴包含 `≤ 0` 值** | `x_scale == "log"` 或 `y_scale == "log"` 且最小值 `≤ 0` | `plan_viz.py` / `render_viz.py` 拒绝直接取对数，提示改用线性轴并记录原因 |
| **柱状图基线截断** | `summary_bar` 显式配置非 0 `y_baseline` | 硬拦截报错，强制回零或改用点图/箱线图 |
| **彩虹/jet 色标** | 配色名命中 `banned` 列表 | 硬拦截报错，替换为 `okabe_ito`/`viridis`/`rdbu_cvd` |
| **SQLite 只读安全** | 任何 `.db`/`.sqlite`/`.sqlite3` | 以 `?mode=ro` URI 打开；自定义 `sql` 只允许单条 `SELECT`/`WITH`，拒绝 `INSERT`/`UPDATE`/`DELETE`/`DROP`/`ALTER`/`ATTACH`/`CREATE`/`REPLACE` 等写操作 |
| **中文列名与字体缺失** | 检测文本中是否含 CJK 字符及系统可用字体 | SVG 写入完整跨平台字体回退栈（`Noto Sans CJK SC`, `Microsoft YaHei`, `SimHei`, `PingFang SC`, `WenQuanYi Zen Hei`, `DejaVu Sans`）；`matplotlib` 模式动态选择已安装中文字体并关闭负号乱码 `axes.unicode_minus = False` |
| **运行环境缺失 `matplotlib`** | `importlib.util.find_spec("matplotlib")` | **不崩溃退出**：自动无缝启用内置纯 Python 标准库矢量 SVG 渲染引擎生成完整图件，保留标准 `reproduce_plot.py`，并在 `run_manifest.json` 与 `result.json.uncertainty` 中诚实标注“当前环境未安装 matplotlib，已交付矢量 SVG，PNG/PDF 位图未生成” |
| **输入为空表或无数值列** | `len(rows) == 0` 或无数值字段 | 如实写入 `status: "partial"` 或 `"failed"` 并说明原因，绝不编造示例数值冒充结果 |
