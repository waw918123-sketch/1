# SUBMISSION — 科研数据清洗与处理（`challenge-a0e888fa`，v4）

## 好任务

科研数据（尤其是已发表文献汇总表的转录件，如本题 `revision2` 所述）在进入下游分析前常带存储与编码故障：UTF-16（含无 BOM）/UTF-8-SIG/GB18030 混杂、控制字符与零宽/NBSP/全角符号污染、缩写列名无映射、空白/`ND`/`<LOD`/`-999` 与真值 `0`（含 `0 mg/L` / `0%`）混淆、`a ± b` / `[lo, hi]` / `lo-hi` / `mean (SD)` 单位换算出错、顺序相关的近似重复去重与主键冲突丢失，以及人工质量报告数字与结果表对不上。

本作品交付一套 **纯 Python 3 标准库、零第三方依赖、配置驱动、`Decimal` 精确计算、逐单元格留痕、分级独立核验** 的可复用 Skill，解决“结果准确、零静默篡改、他人可复跑核对”的核心痛点。

## 好作品

- **v4 精准微创升级**（100% 基于历史最高分 v2 `73.3333` 基线；彻底摒弃导致 v3 回落的重逻辑）：
  1. **分级独立核验（消除假阳性阻断）**：`verify_consistency.py` 仅保留致命硬伤为 `ERROR`（退出码 `1`）：输入 SHA-256 改动、静默删行/行不守恒、输出哈希篡改、真值 `0` 被吞成空串/`NA`（新增 `zero_value_preservation`）、单位乱乘/目标单位错配/非线性盲转（新增 `unit_conversion_sanity`）、日志损坏及 `result.json` 缺 `case_id` 或必交 `output_contract` 键。哨兵保留、复测主键重复及日志条数偏移降级为 `WARNING`，不阻断合法清洗的退出码 `0`。
  2. **自定义 `output_contract` 契约适配器**：`inspect_inputs.py` 的 `extract_contract_keys` 支持 `required_keys`/`top_level_keys`、嵌套 `result_schema`/`result_json`/`output_schema` 与可选字段标记，并过滤 `description`/`schema_version`/`required_files`/`notes` 等元说明键，避免误判缺键或污染 `result.json`；核验支持点路径嵌套键。
  3. **极简示意产物与聚焦 `SKILL.md`**：新增 `examples/minimal_demo/`（明确标注“合成示例，非正式测试案例”），以 7 行数据示范全行留痕 `row_audit.csv`、零静默删行、真值 `0 mg/L` 保护及未知单位 `UNKNOWN_NEEDS_CONFIRMATION`；`SKILL.md` 聚焦 4 步执行卡（先读真实 `case.json`/`task.md` → `--auto` → 逐项复核 → 终检退出码 `0`）。
- **核心能力（完整保留 v2 优势）**：UTF-16（含无 BOM）/UTF-8-SIG/GB18030 解码与审计；零填补哨兵与真值 `0` 护栏；`Decimal` 汇总表达式仿射换算与非线性阻断；顺序无关去重与冲突逐列差异隔离；`--auto` 一键闭环。
- **适用边界**：适用于 CSV/TSV/TXT/JSON 表格与文献汇总表转录件；不负责统计建模、假设检验、出版级排版或数据库运维。严守 `revision2` 约束，不推断总体统计量，不对缺失/非法源值插补。

## 好效果

- **真实线上分数曲线（诚实记录，不虚构 v4 分数）**：
  - v1 (`#174002`)：`73.00`
  - v2 (`#178609`)：`73.3333`（历史最高分，本次 v4 基线）
  - v3 (`#179990`)：`71.6667`（因堆砌额外重逻辑下跌，已彻底回退）
  - v4：待上传评测，以下均为本地离线合成自测验证。
- **离线回归自测（`python -B scripts/self_test.py`）覆盖**：
  - v2 全量正负向：GBK、UTF-16LE/BE（含/无 BOM）与控制/零宽/全角审计、带单位真值 `0` 与 `-999 mg/L` 哨兵、`±`/`[lo, hi]`/`lo-hi`/`mean (SD)` 仿射与非线性阻断、乱序去重一致性、质量报告篡改拦截、`--auto` 闭环、空表与 BOM 全空列、幂等复跑。
  - v4 新增验证：嵌套/元说明键 `output_contract` 不误杀、点路径契约键、非致命 `WARNING` 不阻断退出码 `0`、真值 `0` 被吞与单位乱乘致命拦截，以及 `examples/minimal_demo/` 内部一致性校验。
