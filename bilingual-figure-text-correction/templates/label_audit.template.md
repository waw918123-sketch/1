# 标签核对表模板

- **Case ID**：`{{case_id}}`
- **目标语言版本**：`{{target_language}}`（仅输出要求版本，无额外语言）
- **实测回读来源**：`{{observed_source}}`（`edited_svg` / `observed_json` / `none`）
- **非目标图形完整性**：`{{non_target_status}}`
- **汇总状态**：`PASS {{pass}} / FAIL {{fail}} / NEEDS_VISUAL_CHECK {{needs_visual_check}}`

| ID | 位置 | 目标语言 | 源文本 | 目标准确文本 | 实测文本 | 逐字 | 数字 | 单位 | 上下标 | 希腊/符号 | 限定语 | 碰撞/溢出/越界 | 状态 | 问题 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| L01 | 示例位置 | bilingual | `CO2 flux` | `二氧化碳通量 / CO₂ flux` | `（待回读）` | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PASS/PASS/PASS | **NEEDS_VISUAL_CHECK** | MISSING_OBSERVED_READBACK |
