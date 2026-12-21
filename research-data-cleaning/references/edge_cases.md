# 异常与边界场景处置规范

针对科研数据（特别是已发表汇总表转录并注入存储/编码故障的场景），按以下确定性策略处理：

| 场景 | 识别信号 | 必须执行的动作 | 严禁行为 |
|---|---|---|---|
| 空表 / 仅表头 | `row_count == 0` 或 `non_blank_row_count == 0` | 输出带表头的空清洗表、行守恒报告与 `empty_table` 警告 | 报错崩溃或编造示例行 |
| 全列缺失 | `all_missing: true` | 保留该列结构并输出空值，报告注明缺失率 100% 及各语义类别计数 | 擅自删列或用 0 填充 |
| 编码异常 / BOM / 乱码 | `bom_detected`、`suspected_mojibake_hits > 0`、`strict_decode_failed` | 先用 `inspect_inputs.py` 报告编码证据；若确属 UTF-8/GBK 混编，在隔离副本解码并记录警告 | 直接 `errors="ignore"` 静默丢字节 |
| 表前说明行 / 标题行 | `preamble_row_count > 0` | 将说明行完整保存至 `quality_report.json` 的 `preamble_preview`，再对齐真实表头 | 把说明行当数据行或无痕丢弃 |
|  ragged row（列数错位） | `ragged_row_count > 0` | 默认 `quarantine`，记录原始行号与 JSON 原文 | 静默截断或补空列掩盖 |
| 单位不明 / 缺少换算规则 | `unit_error:unknown_conversion` / `missing_source_unit` | 保留原始值与单位，默认隔离该行并在 `uncertainty` 列出 | 按经验猜 `ppm = mg/L` 或默算 |
| 检出限 / 不等式 `<0.5`、`<=0.1` | `censored_bound:<` | 保留原不等式表达式并标 `censored_bound`，若工单要求拆列则另建 `op` 与 `bound` 列 | 剥离 `<` 号冒充确切数值或用 LOD/2 填补 |
| `±` 不确定度均值表达式 | `uncertainty_expression` | 默认保留原文并标记；如工单要求拆分，用独立步骤写 `mean`/`sd` 并保留原列 | 直接截取 `±` 前半段并丢弃不确定度 |
| 欧式小数逗号 vs 千分位 | `european_decimal_comma` / `thousands_comma` | 依据全列模式和字典确定 `decimal_format`（`us`/`european`/`auto`） | 无差别 `replace(",", "")` 把 `12,5` 变成 `125` |
| 主键近似重复（无冲突） | 规范化主键相同且非主键一致 | 按规则保留一条（`keep_first`/`keep_last`），被移除行入 `quarantine_rows.csv` 与 `change_log.jsonl` | 仅靠 `drop_duplicates()` 漏掉大小写/空白/单位变体 |
| 主键冲突（非主键不一致） | `conflict: true` | 默认 `quarantine_conflicts` 整组隔离待人工复核；仅在工单明确指定时选 `keep_most_complete` 并记录差异 | 静默覆盖或丢弃冲突值 |
| 相似行但属不同批次/条件 | 不同 `batch`/`time`/`site`/`group` | **必须将区分维度纳入 `primary_key`** | 仅凭数值相近误删真实记录 |
| PDF / Excel 附件 | `.pdf` / `.xlsx` | 先检测真实可用工具（`pdftotext`/`pdfplumber`/`openpyxl`）提取原文及页码/单元格坐标 | 不读文件凭文件名或常识臆造内容 |
| 文件损坏 / 权限不足 | `parse_error` / `PermissionError` | 如实记录 `status: "partial"` 或 `"failed"` 与具体异常信息，保存已完成的诚实部分产物 | 隐藏异常或伪造“成功完成” |
| 文献汇总表（revision2） | 含 `dictionary`、指标 QC 规则与清洗工单 | 严格按工单修正存储/编码故障，保留不可修复源缺失/非法值并说明 | 推断总体统计量或对缺失/非法源值做插补 |
