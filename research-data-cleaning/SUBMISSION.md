# SUBMISSION — 科研数据清洗与处理（`challenge-a0e888fa`，v2）

## 好任务

科研数据（尤其是已发表文献汇总表的转录件，如本题 `revision2` 所述）在进入下游分析前普遍被注入存储与编码故障：UTF-16（含无 BOM）/UTF-8-SIG/GB18030 混杂、控制字符与零宽/NBSP/全角符号污染、缩写列名无映射、空白/`ND`/`<LOD`/`-999` 与真值 `0`（含 `0 mg/L` 等带单位零值）混淆、千分位与欧式小数逗号混用、`a ± b` / `[lo, hi]` / `lo-hi` / `mean (SD)` 汇总表达式单位换算出错、顺序相关的近似重复去重与主键冲突静默丢失，以及人工报告数字与清洗结果不一致。

本作品交付一套 **纯 Python 3 标准库、零第三方依赖、配置驱动、`Decimal` 精确计算、逐单元格留痕、程序化对账** 的可复用 Skill，解决“结果准确、零静默篡改、他人可复跑核对”的核心痛点。

## 好作品

- **v2 靶向升级亮点**（相对 `#174002` v1 得分 `73.0%` 的重构）：
  1. **UTF-16 解码后审计**：支持 UTF-16LE/BE（含/不含 BOM）、UTF-8-SIG、GB18030 严格解码，输出偶/奇字节 NUL 比例、控制/零宽/NBSP/全角/替换字符与乱码特征审计，并逐单元格记录修复计数。
  2. **零值带单位与哨兵护栏**：严格防止 `0 mg/L`、`0.0 µg/mL`、`0 %` 被误判为缺失或丢单位，同时识别 `-999 mg/L` 类带单位数值哨兵，绝不剥离 `<LOD` / `<0.5` 等删失符号。
  3. **汇总表达式仿射安全换算**：对 `a ± b`、`[lo, hi]`、`lo-hi`、`mean (SD)` 支持 `Decimal` 精确线性与仿射转换（偏移量仅作用于均值/端点，不作用于 SD/误差，负比例自动反转端点）；遇到 `nonlinear: true`（如 pH/dB）、未知单位或 `lo > hi` 异常区间时拒绝盲转并隔离告警。
  4. **顺序无关去重与逐列差异冲突隔离**：按规范化内容排序消除行序依赖；主键冲突组整组入 `quarantine_rows.csv` 并输出 `group_id` 与逐列 `column_diffs`。
  5. **`--auto` 一键模式与瘦身 `SKILL.md`**：`clean_pipeline.py --auto` 单命令完成探查、草案规则生成、清洗、质量报告、`result.json`（保留原 `case_id` 与全部 `output_contract` 字段）及 `verify_consistency.py` 独立核验，大幅节省 64 次模型请求预算；`SKILL.md` 精简至 60 行以内高密度执行卡。
- **目录结构**（全部为 UTF-8 纯文本，无二进制文件与符号链接）：
  - `SKILL.md`（精简执行卡）、`SUBMISSION.md`、`GITHUB_URL.txt`
  - `scripts/`：`inspect_inputs.py`、`clean_pipeline.py`（含 `--auto`）、`verify_consistency.py`、`self_test.py`
  - `references/`：`rules_schema.md`、`edge_cases.md`、`output_contract_checklist.md`
  - `templates/`、`examples/`（明确标注为示例，非正式测试案例）
- **适用边界**：适用于 CSV/TSV/TXT/JSON 表格与文献汇总表转录件；不负责统计建模、假设检验、出版级排版或数据库运维。严守 `revision2` 约束，不推断总体统计量，不对缺失/非法源值插补。

## 好效果

- **基准进展与诚实说明**：v1 提交 `#174002` 在平台获得 **73.0%**；v2 尚未上传评测，以下均为本地离线合成自测验证（不虚构正式评测分数）。
- **离线回归自测（`python3 -B scripts/self_test.py`）覆盖**：
  - GBK / UTF-8-SIG BOM / **UTF-16LE（含/无 BOM）** / **UTF-16BE（含/无 BOM）** 与控制字符、零宽、NBSP、全角修复审计；
  - 零值带单位（`0 mg/L`、`0.0 µg/mL`、`0 %`）保护与 `-999 mg/L` 哨兵拦截；
  - `±`、`[lo, hi]`、`lo-hi`、`mean (SD)` 精确仿射换算（含 `C->K` 偏移不作用于误差、负比例反转端点、非法区间与非线性 `pH->H+` 阻断）；
  - 多组随机乱序输入下的**顺序无关去重**与冲突组 `column_diffs` 校验；
  - 负向篡改质量报告拦截、`--auto` 一键端到端闭环、空表与幂等复跑校验。
