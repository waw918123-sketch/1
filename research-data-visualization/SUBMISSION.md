# SUBMISSION — 科研数据可视化（`challenge-9562cc8d`）

## 好任务

科研数据可视化不是“调用绘图函数画一张看起来漂亮的图”，而是一条从原始数据表/数据库到可投稿图件的完整证据链：**先核对数据口径与异常（缺失值、哨兵值、重复记录、异常值、样本量与单位），再核验统计前提与量纲，然后匹配图表类型与视觉编码，补齐自解释标注与图注，验证色觉障碍与灰度可读性，最后按目标期刊规格导出并保留可复跑代码与溯源记录**。

普通 Agent 在科研可视化任务中的典型失败包括：
- 图型与数据结构/分析目的错配（如无序多分类用饼图、时间序列用并列柱、极小样本画箱线图）；
- 坐标轴与编码失真（截断柱状图基线、未说明对数变换、彩虹色标 `jet` 制造伪边界、双轴夸大相关性）；
- 标注与图注残缺（缺少单位、未写清误差线是 SD/SE/95% CI/IQR、缺少样本量 `n` 与统计检验/校正方法、色标无上下限）；
- 可读性与导出不合格（低对比度配色在灰度打印或色盲视角下混淆、缩至期刊单栏后字号过小、PDF 字体未嵌入、中文乱码、位图不足 300 dpi）；
- 过程不可复核（图上的数值与源数据脱节、报告数字手写失真、缺乏独立核验与重跑脚本）。

本项目聚焦**图表选型、编码规范、定量可读性审计、统计标注与图注、发表级导出与源数据对账**，交付一个可被 Agent 稳定调用、零强制第三方依赖、可独立核验的科研数据可视化 Skill。

## 好作品

- **目录结构**（全部为 UTF-8 纯文本，无二进制文件、无符号链接、无凭证与个人路径）：
  - `SKILL.md`：Agent 入口与四阶段标准工作流（只读探查与骨架初始化 → 声明式规格规划与审计 → 双后端渲染与溯源导出 → 独立核验与交付终检），含预算控制与红线约束。
  - `scripts/viz_common.py`：纯 Python 3 标准库核心工具（SHA256、安全只读 CSV/TSV/JSON/SQLite 读取、缺失/哨兵/删失语义识别、纯标准库统计检验与回归、Machado 2009 色觉障碍模拟、WCAG 亮度与 CIE76 ΔE 计算）。
  - `scripts/inspect_data.py`：只读探查 `/input/`（支持 CSV/TSV/JSON 与 SQLite `.db`/`.sqlite`/`.sqlite3` 数据库），输出字段类型、缺失/哨兵/重复/异常值画像、候选图型推荐及反模式提示，并在第一阶段初始化诚实的 `partial` `result.json` 骨架。
  - `scripts/plan_viz.py`：生成/校验声明式 `viz_spec.json`，执行图型与反模式审查、期刊规格绑定（单栏/1.5 栏/双栏尺寸、DPI、最小字号）、配色方案色盲与灰度定量审计、以及自解释中英文图注草案生成。
  - `scripts/render_viz.py`：**双后端渲染引擎**：
    - 自动探测 `matplotlib`：若环境已安装则输出发表级 `PNG`（≥300 dpi，按目标期刊物理栏宽精确排布）、`PDF`（`pdf.fonttype=42` 嵌入 TrueType 字体）和 `SVG`（`svg.fonttype='none'` 保留可编辑文本），并自动适配中文字体回退链；
    - 无 `matplotlib` 时无缝启用**内置纯 Python 标准库矢量 SVG 渲染器**，直接生成带坐标轴、单位、误差棒、回归线与置信带、分面/多面板 A/B/C 编号、色标、图例与嵌入图注的完整发表级 SVG；
    - 同步输出独立可复跑的 `reproduce_plot.py`、逐元素数据溯源账本 `plot_data_trace.json`、`captions.md`/`captions.json`、`viz_report.json`/`viz_report.md`、`run_manifest.json`。
  - `scripts/verify_viz.py`：独立核验器，校验输入 SHA256 不可变性、产物完整性、**从源数据重新计算图中统计量并与 `plot_data_trace.json` 逐项比对**、SVG 结构/字号/文本编码检查、PNG DPI/PDF 字体嵌入字节检查（纯标准库解析）、配色 CVD/灰度安全复检、图注完整度、`viz_report.md` 与 `viz_report.json` 数字一致性以及 `result.json` 对 `case.json` `output_contract` 的键完整性。
  - `scripts/self_test.py`：离线回归自测（覆盖 CSV/TSV/JSON/SQLite、中文列名、缺失/哨兵/真值 0/异常值、极小样本与高基数、多面板出图、负向篡改拦截与幂等复跑）。
  - `references/`：`chart_selection_matrix.md`、`palettes.json`、`journal_specs.json`、`viz_spec_schema.md`、`edge_cases.md`、`output_contract_checklist.md`。
  - `templates/`：`viz_spec_template.json`、`caption_template.md`。
  - `examples/`：最小合成示例数据、声明式配置与明确标注为示例的说明文档（非正式测试案例）。
- **适用条件与限制**：
  - 核心脚本为纯 Python 3.9+ 标准库实现（零第三方依赖），可直接在任意无外网/精简环境中读取 CSV/TSV/JSON/SQLite 并输出矢量 SVG 与完整统计溯源；
  - 高分辨率位图 PNG/PDF 导出在运行环境具备 `matplotlib` 时自动开启（无 `matplotlib` 时会在 `run_manifest.json` 与 `result.json` 的 `uncertainty` 中诚实标注仅导出矢量 SVG，并保留标准 `reproduce_plot.py` 供复跑）；
  - 不承担实验设计、新统计方法研发、论文正文撰写或非科学性图像修图；对于 PDF/Excel 附件，需使用环境可用工具提取真实内容后再进入本流程。
- **快速调用方式**：
  ```bash
  python3 -B scripts/self_test.py
  python3 -B scripts/inspect_data.py --input-dir <input_dir> --out work/inspection_report.json --init-result output/result.json
  python3 -B scripts/plan_viz.py --inspection work/inspection_report.json --out work/viz_spec.json --journal nature
  python3 -B scripts/render_viz.py --spec work/viz_spec.json --out-dir output
  python3 -B scripts/verify_viz.py --out-dir output --case-json <input_dir>/case.json --result-json output/result.json --out output/verification_report.json
  ```

## 好效果

- **相比基础 Agent 的新增能力与方法改进（机制层面）**：
  1. **数据口径与异常先于作图**：直接支持只读 CSV/TSV/JSON 与 SQLite 查询（阻止写操作），显式分离 `missing`/`ND`/`<LOD`/哨兵值与真值 `0`，标记 Tukey IQR 异常值与重复记录，严禁静默删点或插补。
  2. **规则驱动图型选择与反模式拦截**：依据字段类型、基数、样本量与分析目的自动给出推荐图型、替代图型与不推荐原因；自动拦截截断柱基线、无序饼图、彩虹色标、未标定误差线与极小样本箱线图等常见错误。
  3. **定量色盲与灰度可读性审计**：内置 Machado (2009) 红/绿色盲模拟矩阵、WCAG 相对亮度与 CIE76 ΔE 计算，对每个调色板输出最小色差与灰度区分度定量结论，拒绝不可读配色。
  4. **源数据到图件的闭环对账**：所有绘制的均值、SD、SE、95% CI、中位数、IQR、回归斜率、R²、Pearson r/Spearman ρ、p 值与样本量 `n` 均记录于 `plot_data_trace.json`，再由 `verify_viz.py` 直接重读源数据独立复算比对，配合负向篡改测试保证报告与图件一致。
  5. **双后端稳健导出**：具备 `matplotlib` 时按期刊物理栏宽输出 300+ dpi PNG、Type 42 字体嵌入 PDF 与 SVG；缺失时无缝回退内置纯标准库 SVG 引擎并诚实标注限制，大幅降低导出失败率。
- **离线自测结果（合成示例，非正式评测基准分数）**：
  - 在本地 Python 3.12 环境通过 `python -B scripts/self_test.py` 全部回归与负向篡改拦截测试（具体结果见提交时运行日志）。
  - 正式 3 个科研案例的得分与相对基础 Agent 增益以平台官方 DeepSeek Harness 评测结果为准，本文档不虚构任何基准分数。
