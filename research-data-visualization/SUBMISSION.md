# SUBMISSION — 科研数据可视化（`challenge-9562cc8d`，v2）

## 好任务

科研数据可视化不是“画一张看起来漂亮的图”，而是一条从原始数据表/数据库到可投稿图件的完整证据链：**先核对数据编码与口径（UTF-8/UTF-16/GB18030、缺失/哨兵/异常值、样本量与单位），再核验统计前提，然后按数据结构选择图表类型与视觉编码，补齐自解释中英文图注与显著性说明，审计色盲/灰度区分度与期刊物理印刷字号，最后导出可复跑、可逐元素对账的发表级图件**。

普通 Agent 的典型失误：图型与数据错配（无序分类饼图、时间序列并列柱、极小样本纯箱线）、坐标轴失真（截断柱基线、彩虹色标 `jet`、未声明对数变换）、标注残缺（缺单位、误差棒不明、缺检验/校正/精确 `p`/`n`）、可读性与导出缺陷（色盲混淆、缩至栏宽后字号低于 5–6 pt、中文方块乱码、PDF 未嵌字体）、以及过程不可复核。

## 好作品

- **v2 核心结构**（纯 Python 3 标准库、零强制第三方依赖、全部 UTF-8 纯文本）：
  - `SKILL.md`：精简高密度执行卡，第一优先支持 `--auto` 一键直跑闭环。
  - `scripts/viz_common.py`：新增 **UTF-16（LE/BE 有/无 BOM）+ UTF-32 + GB18030 严格探测与损坏字符披露**、`infer_unit_from_colname()`、**两两 Welch t + BH-FDR 多重校正**、系统/matplotlib **字体探测**（`probe_fonts()`）、以及 **SVG 缩放至期刊物理栏宽（mm）后的实际最小印刷字号审计**（`audit_svg_font_sizes()`）。
  - `scripts/inspect_data.py`：只读探查 CSV/TSV/JSON 与 SQLite（`?mode=ro`）；升级为**统计驱动智能变量选型**（按 `|Pearson r|` 选最强回归对、按 **ANOVA F 值**选最具区分度分组指标、自动提取列名显式单位），尽早落盘诚实 `partial` `result.json`。
  - `scripts/plan_viz.py`：声明式 `viz_spec.json` 生成与校验、题面提示解析（期刊/栏宽/误差棒）、反模式硬拦截（禁用 `jet`/`rainbow`/`hsv`、截断柱基线、含 `≤0` 对数轴）、色盲/灰度定量审计。
  - `scripts/render_viz.py`：双后端渲染引擎（`matplotlib` ≥300 dpi PNG / Type 42 PDF / SVG + 纯标准库矢量 SVG 兜底），**新增 `--auto` 一键直跑模式**（自动完成探查 → 骨架 → 选型 → 渲染 → 填充完整 `output_contract` 的 `result.json` → 自动调用 `verify_viz.py` 闭环核验），并自动按期刊最小印刷字号下限保护 SVG 字号。
  - `scripts/verify_viz.py`：独立核验输入 SHA256 不可变性、输出哈希、SVG XML 与**物理最小印刷字号检查**、PNG DPI/PDF 字体、**源数据独立复算统计量与 BH-FDR `q_fdr` 对账**、编码告警披露、图注与报告数字一致性及 `output_contract` 合规。
  - `scripts/self_test.py`：全面离线回归（含 UTF-16 LE/BE/无 BOM、损坏字节披露、模拟 UCI Concrete(1030)/Iris(150)/Wine(178) 与 SQLite 只读库 `--auto` 全流程、反模式硬拦截与负向篡改拦截）。
  - `references/`、`templates/`、`examples/`：可复用规范、色板、期刊规格、模板与明确标注的最小合成示例。
- **适用条件与限制**：
  - 核心脚本在任意 Python 3.9+ 无外网精简环境中零依赖运行；高分辨率 PNG/PDF 导出依赖运行环境已安装的 `matplotlib`（缺失时自动回退纯标准库 SVG 并在 `uncertainty` 中诚实披露）。
  - 不负责实验设计、新统计方法研发与论文正文撰写。

## 好效果

- **v2 相对 v1 与基础 Agent 的机制级改进**：
  1. **`--auto` 闭环降低多步失误率**：评测 Agent 单条命令即可完成探查、骨架落盘、多面板 A/B/C/D 智能出图、溯源账本、中英文图注、完整 `result.json` 与独立核验，显著减少漏键、漏核验与报告不一致风险。
  2. **编码与物理可读性硬保障**：补齐 UTF-16 LE/BE 与乱码披露；按 `viewBox → width_mm → pt` 精确换算并保障 SVG 最小印刷字号达到目标期刊下限。
  3. **统计选型与显著性闭环**：不再盲取前两列绘图，而是按 `|r|` 与 ANOVA F 自动筛选关键特征，并输出两两 Welch t + BH-FDR 精确 `q` 值与源数据重算对账。
- **离线自测与验证**：
  - 本地 Python 3.12 环境运行 `python -B scripts/self_test.py` 全部通过（覆盖 UTF-16/GB18030/损坏字符、Concrete/Iris/Wine 仿真数据集与 SQLite 只读库 `--auto` 端到端闭环、SVG 字号下限检查、反模式与篡改负向拦截）。
  - 本文档不虚构任何未运行的官方基准分数；正式对比得分以平台 Harbor 评测结果为准（历史 #174039 得分 71.0%，v2 目标以重交实测结果为准）。
