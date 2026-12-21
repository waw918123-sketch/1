# 边界异常与失败恢复手册

| 异常场景 | 检测信号 | 处置策略 | 严禁动作 |
|---|---|---|---|
| 空表 / 仅表头 | `row_count == 0` | 输出空清洗表、合法行守恒报告与跳过图表提示 | 崩溃退出或编造行 |
| 单样本 / 零方差 | `n == 1` / `sd == 0` | `sd`/`se`/`cv`/`pearson_r` 如实输出 `null` 并记录警告 | 除零崩溃或填 `0` |
| 编码异常 / BOM | `bom_detected` / `strict_decode_failed` | 按 `utf-8-sig → utf-8 → gb18030 → gbk → latin-1` 探测；失败时标记警告 | 静默丢字节 |
| 缺失/未检出/哨兵/真值 `0` | `status_counts` | 分别计为 `missing`/`not_detected`/`below_detection`/`sentinel_numeric`/`censored`/`true_zero` | 均值填补或把 `0` 当缺失 |
| 重复行 / 主键冲突 | `exact_duplicate` / `pk_conflict` | 全部保留并写入 `__qc_flags`，在 `cleaning_report.json` 汇总 | 静默 `drop_duplicates()` |
| SQLite 写语句/多语句 | `blocked_queries` | `mode=ro` + `PRAGMA query_only=ON` + 白名单三重拦截并记录原因 | 在原库执行写操作 |
| SQLite 损坏/表缺失/语法错 | `failed_queries` / `sqlite_open_failed` | 记录确切异常类型与消息，标记步骤 `partial` 或 `failed` | 伪造查询结果 |
| OLS 矩阵奇异/共线性 | `singular_design_matrix_collinearity` / `high_multicollinearity_vif_ge_10` | 如实输出错误码或 `VIF >= 10` 警告 | 忽略警告强行解释系数 |
| 输入 SHA256 不一致 | `input_sha256_mismatch` | 立即终止流水线并排查原文件是否变化 | 强行用过期基线继续 |
