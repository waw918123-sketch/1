# SUBMISSION — 科研数据清洗与处理（`challenge-a0e888fa`，v3）

## 好任务
科研数据（尤其是已发表汇总表的转录件，如本题 `revision2` 所述）在进入下游分析前普遍存在多源脏故障：UTF-16（含无 BOM）/GB18030/双重乱码、控制字符与零宽/NBSP/全角符号、高缺失率 `≥50% <LOD` 数值列被误判为文本（或备注文本里的“低于检出限”被误抹空）、`0 mg/L` 与 `-999 mg/L` 混淆、`±`/区间/`mean (SD)` 单位换算错误、多表 `mg/L` + `μg/mL` + `ng/mL` 单位不一与冲突静默覆盖、顺序相关的近似重复去重，以及报告数字与结果表脱节或泄露本机绝对路径。

## 好作品
- **v3 靶向升级亮点**（相对 `#174002` `73.0%` 与 `#178609` `73.33%`）：
  1. **高缺失 `<LOD` 数值列与备注文本语义隔离**：结合字典/单位/物理范围/删失不等式线索，即使 `≥50%` `<LOD` 仍升为 `decimal`；普通备注文本列出现“低于检出限”原样保留不抹空。
  2. **单元格级双重乱码有界修复**：`cp1252/latin-1 -> utf-8/gb18030` 最多 2 轮，受中文/科研符号证据约束，保护 `José`/`café`/`naïve`/`Ångström`/`Müller` 等合法拉丁文零误修，原值留存于 `__raw` 并写入 `change_log.jsonl`。
  3. **单位别名归一化 + 跨表主键对齐（`scripts/align_tables.py`）**：归一 `mg l-1`/`mg·L⁻¹`/`ug/mL`/`µg/mL`/`℃`/`uM`（不猜 `ppm`/`ppb`）；多表对齐输出 `match`/`mismatch`/`partial_missing`，冲突绝不自动裁决。
  4. **`case.json` 键名容错 + 零本机绝对路径**：兼容 `case_id/caseId/id/name`、`output_contract/required_outputs/output_fields` 及内嵌字典/工单；逐项报告 `contract_coverage`（`present`/`auto_filled`/`unresolved`）；`verify_consistency.py` 强制校验输出报告零本机绝对路径。
  5. **消融对照与审阅指南**：新增 `REVIEWER_GUIDE.md`、`benchmarks/run_ablation.py` 与 `BENCHMARK.md`（明确标注为本地合成实验，非官方成绩）；`--auto` 产出 `rules.json` 草案附 `_review_notice` 提醒 Agent 逐条复核 `workorder`。
- **目录**：纯 UTF-8 文本、纯 Python 3 标准库、零第三方依赖、零二进制文件与凭证。

## 好效果
- **官方历史记录**：`#174002` `73.0%`、`#178609` `73.33%`；本 v3 包暂仅本地 `--dry-run` 打包，未上传评测。
- **本地验证**：`python3 -B scripts/self_test.py` 与 `python3 -B benchmarks/run_ablation.py` 全部通过（覆盖高缺失 `<LOD`、双重乱码、拉丁文保护、三表 `mg/L`+`μg/mL`+`ng/mL` 冲突隔离、单位别名、内嵌字典/键名回退、零绝对路径与负向篡改拦截）。
