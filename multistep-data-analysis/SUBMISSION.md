# SUBMISSION — 科研多步骤数据分析 Skill v2（`agent-6aefb2fd`）

## 好任务

真实科研数据分析很少是一步到位的单文件编程题，而是跨多环节的编排链条：**导入与字段对齐（含 UTF-16/GBK 表格与多表 SQLite 数据库） → 清洗与异常审计 → 统计分析与前提校验 → 图表选型与多格式导出 → 数字回填报告与复算核验**。任意一步口径走偏（例如把“未检测”或 `-999` 当真值、把整数类别编码当连续变量乱算、静默删掉异常值、不校验正态性与方差齐性就硬套 t 检验/ANOVA、未做多重比较校正、SQLite 误执行写操作、只有无位图预览的图、或报告数字与结果表对不上），都会导致分析失真或返工。

本项目交付一套 **纯 Python 3 标准库核心（零强制第三方依赖）、一键 `--auto` 全链路编排、双/多后端 PNG+PDF+SVG 图表导出、SQLite 多表强制只读审计、假设前提驱动、报告同源回填并经独立复算核验** 的可复用 Skill。

## 好作品

- **v2 核心升级**（基于 v1 迭代，全部文件为 UTF-8 纯文本，无二进制文件与符号链接）：
  1. **真实 PNG + PDF + SVG 双/多后端渲染（`scripts/svg_charts.py`）**：自动按 `matplotlib`（300dpi PNG + 矢量 PDF + SVG，含 CJK 中文字体回退）→ `cairosvg` → `rsvg-convert` → `PIL/Pillow`（原生渲染高清 PNG + PDF + 矢量 SVG）→ `svg_only` 优雅降级，均不可用时在 `result.json` 诚实披露限制。
  2. **`--auto` 一键多步骤编排模式（`scripts/step_pipeline.py`）**：单条命令串联「schema/UTF-16/BOM 盘点 → 智能角色识别 → 零静默删行清洗 → 多表 SQLite 只读审计 → 全套统计检验与前提校验 → 多格式出图 → 同源报告回填 → `result.json`（保留原 `case_id` 与全部 `output_contract` 字段）→ `verify_pipeline.py` 独立复算」，大幅节省评测 64 次请求预算。
  3. **智能角色推断（`scripts/step_ingest.py`）**：自动识别并隔离 `identifier`/序号 ID 与低基数整数类别编码（如 `class`/`label`/`species`/`wine_class`），防止把类别编号误作连续变量送进均值/相关/OLS 回归。
  4. **多表 SQLite 只读盘点**：强制 `mode=ro` URI + `PRAGMA query_only=ON` + SQL 白名单，自动列出全部用户表、视图、行数、外键、字段统计与分组汇总样例，并输出 `multi_table_summary.json`。
  5. **瘦身 `SKILL.md`**：精简为三步高效率工作流（优先 `--auto`，再按 `task.md` 补充定制 SQL 与解释）。
- **目录结构**：
  - `SKILL.md`、`SUBMISSION.md`、`GITHUB_URL.txt`
  - `scripts/`：`stat_math.py`、`step_ingest.py`、`svg_charts.py`、`step_pipeline.py`、`verify_pipeline.py`、`self_test.py`
  - `references/`、`templates/`、`examples/`（明确标注为合成示例，非正式测试案例）
- **适用条件与限制**：
  - 适用于任何 Python 3.9+ 环境；无任何绘图库时仍可输出高质量矢量 SVG 并诚实标注限制。
  - 严格零填补、零静默删行；不负责复杂因果推断建模、深度学习训练或出版级版式精修。
- **快速复跑方式**：
  ```bash
  python3 -B scripts/self_test.py
  python3 -B scripts/step_pipeline.py --auto --input-dir <input_dir> --out-dir <out_dir>
  ```

## 好效果

- **相比基础 Agent 的新增价值（机制层面）**：
  1. **一键 `--auto` + 独立复算闭环**：减少多轮手写胶水脚本造成的口径漂移、路径错误与预算耗尽。
  2. **多格式可预览图表（PNG + PDF + SVG）**：同时满足机器可读矢量核验与人工/视觉复核预览需求，并校验 PNG/PDF/SVG 文件魔数。
  3. **防类别编码误算 + 假设前提并列留证**：参数与非参数检验、效应量、BH-FDR/Holm 与 VIF 共线性诊断全部同源产出。
  4. **SQLite 多表只读安全保障 + 报告数字溯源**：自动盘点全部表结构、拦截写/DDL/多语句拼接，并通过 `report_claims_index.json` 与 `verify_pipeline.py` 反向复算对账。
- **离线高压回归验证（仅使用临时合成数据，非正式评测基准分数）**：
  - 本地运行 `python3 -B scripts/self_test.py` 全部通过，覆盖：`stat_math` 精确性、脏 CSV 端到端、`UTF-16-LE` BOM 编码探测、PNG+PDF+SVG 真实导出与魔数校验、1030×9 模拟 Concrete 回归共线性高压测试、150×4 模拟 Iris 字符串类别测试、178×13 模拟 Wine 整数类别编码防误算测试、SQLite 多表只读盘点与写操作拦截、空表/单行/零方差边界、幂等复跑及 4 类负向篡改拦截。
  - 正式 3 个科研案例的对照得分与增益结论以平台官方 DeepSeek Harness 评测结果为准，本文档不虚构任何未来分数。
