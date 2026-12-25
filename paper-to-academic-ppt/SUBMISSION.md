# 提交说明（`paper-to-academic-ppt` v3）

## 好任务

学术汇报场景中，论文是面向读者可回翻的连续论证，而学术 PPT 是面向听众的离散表达：**一页一个主张、主张挂接图表/表格/数据/章节来源、排进目标模板能直接编辑与放映、讲解备注提供页内未写的过渡与 Q&A 补充**。

现有通用流程或基础 Agent 常见以下真实失效：
- 按摘要和正文顺序把长段落切块贴进页面，研究主线丢失，或仅堆砌呆板白底文本框；
- 图表编号错位甚至引用不存在的图，或把方法示意图误当实验数据展示；
- 数值、单位与实验条件在搬运过程中被悄悄改写或脱离原句语境；
- 演讲备注缺失，或仅把页内文字复制粘贴一遍；
- 破坏模板母版、配色与页脚，或长句溢出/被压到不可读字号，换机导出 Linux LibreOffice PDF 后中文字体渲染成方块乱码。

本题针对的不是“能不能生成一张幻灯片”，而是“能不能把论文转成可讲、可核验、可编辑、可按模板跨平台复跑的真实科研汇报产物”。

## 好作品（v2 深度重构）

`paper-to-academic-ppt` v2 在 v1（线上 Attempt `#180270` 得分 **`72.67`**）基础上，围绕**真 `python-pptx`/`pypdf` 全路径打通、中英双字体防乱码、学术视觉排版升级与视觉闭环审计**完成系统重构，保持**原生工具优先 + 纯 Python 3 标准库 OpenXML 兜底**双通道架构：

1. **`scripts/ppt_common.py`（跨平台字体探测与公共底座）**：新增 `detect_cjk_and_latin_fonts()`（优先 `fc-list` 与系统字体目录扫描，东亚字体按 `Noto Sans CJK SC` → `Source Han Sans SC` → `WenQuanYi Zen Hei` → `Microsoft YaHei` → `PingFang SC` → `SimHei` 优先级选择，拉丁字体按 `Calibri` → `Liberation Sans` → `DejaVu Sans` → `Arial` 选择），新增 PDF 文本规范化 `normalize_pdf_text()`（清理空字节、连字与断行）与真实 Markdown 管道表解析 `parse_markdown_tables()`。
2. **`scripts/extract_paper.py`（稳健 PDF 与结构提取）**：支持 `.pdf`（`pdftotext` → `fitz` → `pypdf`/`PyPDF2` → `pdfplumber`）、`.md`/`.txt`/`.tex`/`.json` 递归扫描（不写死文件名）；强化 `pypdf` 逐页容错、加密异常拦截与 `EMPTY_PDF_PAGES` / `OCR_REQUIRED` 告警，新增真实表格提取与 `template_hint` 模板优先排序；记录 `/input` SHA-256 并初始化诚实 `partial` `result.json`。
3. **`scripts/outline_planner.py`（叙事规划与结构化组件提炼）**：维持 `max_slides`/受众/时长约束、一页一主张 Action Title 与去重三段式演讲备注；从原文核验锚点中提炼 `kpi_cards`（仅在数值与指标名明确对应时生成）、方法页 `pipeline_steps`（2–4 阶段流程卡片）与原文真实三线表 `table_data`（严禁编造数据或标签）。
4. **`scripts/build_deck.py`（双通道学术级排版与 XML 顺序硬护栏）**：
   - 修复 v1 中 `python-pptx` 分支简陋无样式、缺少 `a:ea`/`a:latin`、可能删除 `DATE` 占位符、`drop_rel` 异常、`notes_text_frame` 为空崩溃及模板布局评分不足等问题；
   - 实现 `_apply_run_rpr_fonts()` 与 `_pptx_set_cell_borders()`，在 `python-pptx` 与纯标准库 OpenXML **双通道**中强制遵守 OOXML schema 元素顺序（`a:solidFill` 先于 `a:latin` → `a:ea` → `a:cs`；表格 `a:tcPr` 边框先于填充），并在模板字体缺失时自动替换为本机可用 CJK/Latin 字体且写入 `uncertainty`；
   - 双通道统一实现顶部主题强调条、页眉章节徽标、结论式 Action Title、KPI 数值卡片、结构化学术三线对比表、方法阶段流程卡片、左文右图双栏、底部来源脚注条与页码，正文硬下限 `>= 11pt`；支持可选显式 `chart_data` 原生图表嵌入。
5. **`scripts/render_and_preview.py`（渲染隔离与 `PIL` 视觉审计）**：为 LibreOffice `--headless` 分配独立临时 `UserInstallation` 防止并发锁冲突；导出真实 PDF/PNG 后使用 `PIL` 自动检测空白/纯色/低对比异常页，并合成运行期 `/app/output/preview/slides_overview.png` 网格缩略总览图（不混入提交包）；缺失渲染工具时诚实降级为 `unavailable_fallback_svg`。
6. **`scripts/verify_deck.py`（扩展核验闭环）**：新增原生表格 `<p:graphicFrame>//a:tbl` 文本提取用于数值与图号对账、正文 `>= 11pt` 字号检查、中文 Run `a:ea` 字体与 `<a:rPr>` 顺序检查以及 `overview_png_path` 文件存在性校验；同步精简 `SKILL.md` 固化“渲染后必须视觉回读 `slides_overview.png` / 逐页 PNG，最多定向精修 2 轮”铁律。

所有提交文件均为 UTF-8 纯文本，零二进制文件、零凭证。

## 好效果

- **线上基线记录**：v1（`#180270`）=`72.67`，v2（`#180468`）=`73.00`；v3 尚未提交线上评测，**本文档不虚构任何 v3 基准分数**。
- **v3 核心算法消融与双环境实测**（系统标准库 `17 PASS / 2 SKIP`，真 `.venv-ppt` **`19/19 PASS, 0 SKIP`**）：
  - **BM25 + TextRank + MMR vs 顺序截断**：量化数值覆盖 **`6 vs 0`**，句间 Jaccard 冗余度 **`0.141 vs 0.333`**；
  - **精确匈牙利跨模态图文匹配**：100% 隔离 `schematic` 与 `experimental` 并精确对齐 `{1: 'fig:1', 2: 'fig:2', 3: 'table:1'}`；
  - **DP 均衡断行 / 二分字号 / DP 分页**：行宽方差 **`73.9 vs 贪心 314.9`**（降 76.5%），科研原子零拆断，二分字号 `15.25pt`，均匀分页 `[(0, 2), (2, 5)]`；
  - **TF-IDF 备注差异化互补**：`jaccard=0.012`、`tfidf_cos=0.029`（对比照抄 `1.000`），吸收真实 Q&A 证据。
- **离线双环境验证**：通过 `scripts/self_test.py` 在系统临时目录中执行端到端与负向篡改拦截验证（合成论文、最小模板 `.pptx` 与合成多页 PDF，**不代表平台正式测试案例分数**）：
  - 原有 **8 项**全通过：无模板 `--auto`、模板继承 + PNG 嵌入、6 类负向篡改拦截（捏造 `Fig. 9`、篡改 `92.4%`→`95.0%`、备注复制粘贴、缺失 `evidence_map` 页、超 `max_slides`、损坏 `.pptx` XML）；
  - 新增 **4 项边界验证**：中文论文含 KPI/流程卡片/三线对比表与双字体 XML 顺序校验、极紧 `max_slides=4` 预算、空/缺失 PDF 诚实告警与 `detect_cjk_and_latin_fonts()` 优先级校验；
  - 若运行环境装有 `python-pptx` / `pypdf` / `PIL`，自动额外执行真 `python-pptx`（模板继承 + 备注 + 三线表 + 图表 + 双字体 `a:ea`/`a:latin` XML 顺序校验 + 二次打开）、真 `pypdf`（合成 3 页 PDF 页码/图号/数字提取与加密 PDF 拦截）以及 `PIL` 空白/低对比异常检测与 `slides_overview.png` 合成实测。
- **已知局限**：`LibreOffice` / `pdftoppm` / `tesseract` / `fc-list` 仍取决于运行容器是否预装；无渲染工具时脚本诚实降级为 SVG 线框预览并保持 `partial` 状态。正式 3 案例实际表现与线上得分以平台评测为准。
