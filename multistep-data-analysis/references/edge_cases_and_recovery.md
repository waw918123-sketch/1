# 边界异常与断点续跑恢复手册（v3）

| 异常场景 | 检测信号 | 处置策略 | 严禁动作 |
|---|---|---|---|
| 空表 / 仅表头 | `row_count == 0` | 输出空清洗表、行守恒报告与跳过图表提示 | 崩溃或编造行 |
| 单样本 / 零方差 | `n == 1` / `sd == 0` | `sd`/`se`/`cv`/`pearson_r` 如实输出 `null` 并写警告 | 除零或填 `0` |
| 编码异常 / UTF-16 / BOM | `bom_detected` / `strict_decode_failed` | 按 BOM + 无 BOM UTF-16 + GB18030/GBK/Latin-1 探测 | 静默丢字节 |
| 缺失/未检出/哨兵/删失/真值 `0` | `status_counts` | 分语义统计，保留真值 `0` | 均值填补或混同 `0` |
| `task.md` 未指明目标列 | `target_column_unspecified_in_task_skipped_auto_ols` | 跳过自动 OLS 并写入 `draft_warnings`，待 Agent 核对后再配 | 盲猜最后一列 |
| SQLite 写语句/多语句 | `blocked_queries` | `mode=ro` + `PRAGMA query_only=ON` + 白名单拦截 | 修改原库 |
| OLS 共线性/异方差/残差非正态 | `ols.warnings` | 输出 VIF、BP 异方差 `p`、残差正态性 `p` 与残差双子图 | 隐藏警告强行解读 |
| 头条数字漏写或与 JSON 不一致 | `report_claims_and_headlines_match: passed=False` | 回到 `report` 阶段程序化重渲染并重验 | 手改 Markdown 绕过核验 |

## 失败定位与断点续跑（`--from-stage`）

查看 `step_ledger.jsonl` 找到最后一条 `status != "completed"` 的步骤：
- **定制 SQL 语句报错或增删查询** → 编辑 `pipeline_spec.json` 的 `sql_queries`，执行：
  `python3 scripts/step_pipeline.py --spec pipeline_spec_applied.json --out-dir /app/output --from-stage sql`
- **调整分组列/目标列/one-hot/配对列** → 编辑 `analysis`，从 `analyze` 续跑（复用已清洗的 `cleaned_data.csv`）：
  `python3 scripts/step_pipeline.py --spec pipeline_spec_applied.json --out-dir /app/output --from-stage analyze`
- **仅重出图或换后端** → 从 `visualize` 续跑：
  `python3 scripts/step_pipeline.py --spec pipeline_spec_applied.json --out-dir /app/output --from-stage visualize`
- **仅重渲染报告与数字溯源表** → 从 `report` 续跑：
  `python3 scripts/step_pipeline.py --spec pipeline_spec_applied.json --out-dir /app/output --from-stage report`
