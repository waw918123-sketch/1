# 异常与边界场景处置规范

针对科研数据（特别是已发表汇总表转录并注入存储/编码故障的场景），按以下确定性策略处理：

| 场景 | 识别信号 | 必须执行的动作 | 严禁行为 |
|---|---|---|---|
| 空表 / 仅表头 | `row_count == 0` 或 `non_blank_row_count == 0` | 输出带表头的空清洗表、行守恒报告与 `empty_table` 警告 | 报错崩溃或编造示例行 |
| 全列缺失 | `all_missing: true` | 保留该列结构并输出空值，报告注明缺失率 100% 及各语义类别计数 | 擅自删列或用 0 填充 |
| 编码异常 / UTF-16 无 BOM / 控制字符 | `utf16_no_bom_detected`、`control_chars_detected`、`suspected_mojibake_hits > 0` | `inspect_inputs.py` 按偶/奇字节 NUL 比例识别 UTF-16LE/BE（含/无 BOM）、UTF-8-SIG、GB18030，并输出 `post_decode_audit`；`clean_pipeline.py` 逐单元格清理控制/零宽/NBSP/全角并计入 `post_decode_cell_repairs` | 直接 `errors="ignore"` 静默丢字节 |
| 零值带单位 vs 哨兵带单位 | `0 mg/L`、`0.0 µg/mL`、`0 %` vs `-999 mg/L` | 零值带单位始终视为真值 `0`（`true_zero` / `unit_converted_zero`）并保留/同步单位；`-999 mg/L` 仍按数值哨兵转空并留痕 | 把 `0` 带单位误判缺失或丢弃单位 |
| 表前说明行 / 标题行 | `preamble_row_count > 0` | 将说明行完整保存至 `quality_report.json` 的 `preamble_preview`，再对齐真实表头 | 把说明行当数据行或无痕丢弃 |
|  ragged row（列数错位） | `ragged_row_count > 0` | 默认 `quarantine`，记录原始行号与 JSON 原文 | 静默截断或补空列掩盖 |
| 单位不明 / 缺少换算规则 | `unit_error:unknown_conversion` / `missing_source_unit` | 保留原始值与单位，默认隔离该行并在 `uncertainty` 列出 | 按经验猜 `ppm = mg/L` 或默算 |
| 检出限 / 不等式 `<0.5`、`<=0.1` | `censored_bound:<` | 保留原不等式表达式并标 `censored_bound`，若工单要求拆列则另建 `op` 与 `bound` 列 | 剥离 `<` 号冒充确切数值或用 LOD/2 填补 |
| `±` / `[lo, hi]` / `lo-hi` / `mean (SD)` 与非线性尺度 | `uncertainty_expression`、`interval_expr`、`range_expr`、`mean_sd_expr`、`non_affine_blocked` | 仅对明确线性/仿射规则做 `Decimal` 精确转换（偏移量不作用于 SD/误差，负比例反转端点）；`lo > hi` 标 `invalid_interval_bounds`；非线性尺度或未知单位拒绝盲转并隔离告警 | 直接截断 `±` 后半段、把 `C->K` 偏移加到 SD 上，或对 pH/dB 做线性换算 |
| 欧式小数逗号 vs 千分位 | `european_decimal_comma` / `thousands_comma` | 依据全列模式和字典确定 `decimal_format`（`us`/`european`/`auto`） | 无差别 `replace(",", "")` 把 `12,5` 变成 `125` |
| 主键近似重复（无冲突） | 规范化主键相同且非主键一致 | 按规则保留一条（`keep_first`/`keep_last`），被移除行入 `quarantine_rows.csv` 与 `change_log.jsonl` | 仅靠 `drop_duplicates()` 漏掉大小写/空白/单位变体 |
| 主键冲突（非主键不一致） | `conflict: true` | 默认 `quarantine_conflicts` 整组隔离待人工复核；仅在工单明确指定时选 `keep_most_complete` 并记录差异 | 静默覆盖或丢弃冲突值 |
| 相似行但属不同批次/条件 | 不同 `batch`/`time`/`site`/`group` | **必须将区分维度纳入 `primary_key`** | 仅凭数值相近误删真实记录 |
| PDF / Excel 附件 | `.pdf` / `.xlsx` | 先检测真实可用工具（`pdftotext`/`pdfplumber`/`openpyxl`）提取原文及页码/单元格坐标 | 不读文件凭文件名或常识臆造内容 |
| 文件损坏 / 权限不足 | `parse_error` / `PermissionError` | 如实记录 `status: "partial"` 或 `"failed"` 与具体异常信息，保存已完成的诚实部分产物 | 隐藏异常或伪造“成功完成” |
| 文献汇总表（revision2） | 含 `dictionary`、指标 QC 规则与清洗工单 | 严格按工单修正存储/编码故障，保留不可修复源缺失/非法值并说明 | 推断总体统计量或对缺失/非法源值做插补 |
