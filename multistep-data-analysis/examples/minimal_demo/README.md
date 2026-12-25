# 最小契约示范（合成示例，非正式测试案例）

> 本目录全部输入与示意输出均为**合成示例，非正式测试案例**，仅用于展示 `case.json`、`result.json`、`cleaning_report.json` 与 `verification_report.json` 的最小一致交付契约。

## 文件清单
- `input.example.csv`：7 行合成数据，含真值 `0`（`D01`/`D04`）、缺失 `NA`（`D03`）、未检出 `ND`（`D05`）与 1 行完全重复（`D06`）。
- `case.example.json`：含 `case_id`、`required_fields` 与元说明键 `description`/`required_files` 的契约示例。
- `cleaning_report.example.json`：与 `input.example.csv` 实际运行一致的清洗与行守恒摘要（7 行进、7 行出、零静默删行）。
- `result.example.json`：保留原始 `case_id` 与全部 `required_fields`、SHA256 来源、不确定性与变更记录的诚实交付示例。
- `verification_report.example.json`：独立复算核验通过（`overall_passed: true`）且将非致命提示放入 `warnings`（`blocking: false`，不阻断退出码 `0`）的示例。
