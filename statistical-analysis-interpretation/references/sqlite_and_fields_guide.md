# SQLite 数据库与字段语义审计规范

## 1. 只读安全原则
- 所有 SQLite 文件（`.db`/`.sqlite`/`.sqlite3`）必须使用 URI 只读模式打开：
  `file:<path>?mode=ro` 并执行 `PRAGMA query_only = ON`。
- 绝不允许执行 `INSERT`/`UPDATE`/`DELETE`/`DROP`/`ALTER`/`CREATE`/`VACUUM`/`ATTACH` 等修改性 SQL；`verify_analysis.py` 会自动扫描 `sql_query_log.json` 并拦截违规语句。

## 2. 必须记录的数据库证据
1. 文件路径、文件大小与读取前后不变的 `SHA256`。
2. `sqlite_master` 中的表名、视图名与原始 DDL（保留声明类型如 `REAL`/`INTEGER`/`TEXT`）。
3. 实际执行的完整 SQL 语句、时间戳（UTC）、状态（`ok`/`failed`）与返回行数。
4. 数值字符串混杂检查（例如声明为 `TEXT` 的列实际存数值或含单位后缀，须如实报告并先做解析审计）。

## 3. 单位与口径不明处置
- 数据库字段名本身经常不含单位（例如 `cement`, `strength`, `alcohol`）。
- 若 `case.json`、数据字典或随附说明中均未明确单位，**严禁猜测 `mg` 还是 `μg`、`MPa` 还是 `psi`**，统一标记为 `UNKNOWN_NEEDS_CONFIRMATION`，并在 `uncertainty` 中显式列出待人工确认项。

## 4. 异常与失败处置
- **查询失败 / 表不存在 / 字段拼写错**：如实写入 `sql_query_log.json`（`status: "failed"` 与具体错误），不得静默吞掉异常或伪造结果。
- **样本量不足 / 组内方差为 0 / 矩阵奇异**：保留 `status` 标记（如 `insufficient_n`、`zero_variance`、`singular_design_matrix`），不得用 `0` 或假数字填充。
