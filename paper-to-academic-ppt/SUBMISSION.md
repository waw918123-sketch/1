# 提交说明（`paper-to-academic-ppt`）

## 好任务

学术汇报场景中，论文是面向读者可回翻的连续论证，而学术 PPT 是面向听众的离散表达：**一页一个主张、主张挂接图表/数据/章节来源、排进目标模板能直接编辑与放映、讲解备注提供页内未写的过渡与 Q&A 补充**。

现有通用流程或基础 Agent 常见以下真实失效：
- 按摘要和正文顺序把长段落切块贴进页面，研究主线丢失；
- 图表编号错位甚至引用不存在的图，或把方法示意图误当实验数据展示；
- 数值、单位与实验条件在搬运过程中被悄悄改写或脱离原句语境；
- 演讲备注缺失，或仅把页内文字复制粘贴一遍；
- 破坏模板母版、配色与页脚，或长句溢出文本框、换机导出 PDF 后字体替换导致版面崩坏。

本题针对的不是“能不能生成一张幻灯片”，而是“能不能把论文转成可讲、可核验、可编辑、可按模板复跑的真实科研汇报产物”。

## 好作品

`paper-to-academic-ppt` 将论文到学术 PPT 的链路拆分为 5 个可独立复核的脚本阶段，并采用**原生工具优先 + 纯 Python 3 标准库 OpenXML 兜底**的双通道架构：

1. **`scripts/extract_paper.py`（论文提取与指纹记录）**：支持 `.pdf`（依次尝试 `pdftotext` → `fitz` → `pypdf`/`PyPDF2`，识别 `ENCRYPTED_PDF` 与 `OCR_REQUIRED` 并在具备 `tesseract` 时自动触发 OCR）、`.md`/`.txt`/`.tex`/`.json`；输出带页码的 `paper_digest.json`（章节骨架、图表/公式编号与 `schematic`/`experimental` 分类、定量数字+单位锚点表、局限段落），并记录 `/input` 文件 SHA-256 与初始化保留原始 `case_id` / `output_contract` 键的诚实 `partial` `result.json`。
2. **`scripts/outline_planner.py`（叙事骨架与备注分离规划）**：严格遵循 `max_slides`、受众与时长约束，生成一页一主张（Action Title）的 `deck_spec.json`（覆盖封面、问题、方法、实验、结果、局限、结论），控制要点数量与长度，为每页绑定 `{source_file, page, section, fig_or_table_id, quote_anchor, numbers}`，并生成含 `[过渡]`/`[讲解重点]`/`[预判 Q&A]` 且经过重叠度去重检查的演讲备注。
3. **`scripts/build_deck.py`（双通道可编辑 `.pptx` 生成与证据表导出）**：提供 `--auto` 一键直跑与分步精修模式。若输入含 `.pptx` 模板，优先使用 `python-pptx` 基于既有母版/layout 填槽；缺失 `python-pptx` 时自动切换纯标准库 OpenXML 引擎，在保留模板 `slideMasters`/`slideLayouts`/`theme`/`docProps` 前提下注入新幻灯片与备注页；无模板时生成合法 16:9 宽屏 `.pptx`（支持论文图片等比嵌入），同步导出 `evidence_map.{json,csv,md}` 与 `build_manifest.json`。
4. **`scripts/render_and_preview.py`（导出渲染与字体审计）**：自动调用 `libreoffice`/`soffice` 与 `pdftoppm`/`fitz` 导出真实 PDF 与逐页 PNG，并调用 `fc-list` 检测字体缺失风险；无渲染工具时诚实标注 `render_status: "unavailable_fallback_svg"` 并从最终 `.pptx` XML 反解析导出 SVG 线框预览，绝不伪造已渲染 PDF/PNG 状态。
5. **`scripts/verify_deck.py`（独立全链路对账核验）**：独立检查输入 SHA-256 不可变性、`.pptx` ZIP CRC 与全部 XML/rels/`Content_Types` 闭环、页数上限、演讲备注与页文字重叠率、图表编号与定量数字对原文的保真对账、`evidence_map` 全页覆盖、文本框字符溢出估算、`result.json` 契约键完整性以及渲染状态诚实性，核验失败返回非 0。

配套资源包括：`references/` 规则手册（4 篇）、`templates/` 声明式模板（2 份）与 `examples/` 合成最小示例（明确标注非正式测试案例）。所有提交文件均为 UTF-8 纯文本，零二进制文件、零凭证。

## 好效果

当前离线开发阶段已完成自研端到端自测与负向篡改拦截验证（`python -B scripts/self_test.py`，基于系统临时目录中的合成论文与最小 `.pptx` 模板，**不代表平台正式测试案例分数**）：

- **正例闭环验证**：完整跑通 `extract_paper → outline_planner → build_deck → render_and_preview → verify_deck`（覆盖无模板新建与 `.pptx` 模板继承两种模式），核验生成 `.pptx` ZIP CRC 合法、全部 XML 与 `.rels` 关系目标闭环无断链、模板主题与母版保留、全部正文页具非空分离式备注与 `evidence_map` 映射、无外部不存在的图号或改写数字。
- **负向篡改拦截验证**：验证以下 6 类错误均可被 `verify_deck.py` 准确检出并返回非 0 退出码：
  1. 捏造论文不存在的图号（如 `Fig. 9`）；
  2. 篡改页面定量数字（如 `92.4%` → `95.0%`）；
  3. 演讲备注直接复制粘贴页内文字（重叠率超阈）；
  4. 删除某页 `evidence_map` 映射；
  5. 超出 `max_slides` 页数上限；
  6. 损坏 `.pptx` 包内 XML 结构。
- **平台评测与局限说明**：本机环境仅含 Python 3.12 标准库与 `PIL`，未安装 `python-pptx`、`pypdf`/`fitz`、`pdftotext`、`libreoffice`、`pdftoppm` 与 `fc-list`，因此离线自测实际走纯标准库 OpenXML 与 SVG 线框降级通道；原生 `python-pptx`、`pdftotext`/`fitz`/`pypdf`、`libreoffice`/`pdftoppm` 与 `fc-list` 通道将在具备相应工具的评测容器中自动启用并需经平台固定 3 案例实测验证。本文档不虚构任何基准分数或对照增益数字。
