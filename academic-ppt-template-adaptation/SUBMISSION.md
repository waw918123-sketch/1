# 提交说明：`academic-ppt-template-adaptation`（学术 PPT 模板与格式适配）

## 好任务

科研人员在将论文、实验图表或旧版汇报草稿迁入指定学术 `.pptx` 模板时，常见失效模式不是“不会写大纲”，而是**虚假套模与跨页失控**：直接覆盖母版/主题或堆砌空白文本框、只修好封面和前三页、中英文混排溢出后靠压到 `<10pt` 硬塞、图表按容器强制拉伸导致坐标轴畸变、图号与正文引用错位、导出 PDF 时字体替换且缺少逐页偏差记录。

本题直击真实科研工作流中的三个可复核核心：指定模板的母版/版式/占位符继承关系是否真实存在、页内文字与图表引用是否一致无畸变、整册版式与导出结果能否被他人按记录独立复跑并逐页核对。

## 好作品

本作品构建了 **`python-pptx` 优先 + 纯 Python 3 标准库 OpenXML 双通道**的学术 PPT 模板适配与量化审计 Skill（`academic-ppt-template-adaptation`），覆盖 5 步标准闭环与 1 个独立离线回归测试套件：

1. **`inspect_template.py`（模板深度探测）**：解析目标 `.pptx` 画布尺寸、`slideMasters`、`slideLayouts`、占位符继承链（`idx`/`type`/bbox/字号/颜色）、`theme1.xml` 主色板与拉丁/东亚双字体方案、母版固定保留区，探测本机/容器已安装字体（优先 `fc-list`，回退系统字体目录）标注缺失与回退风险，并尽早落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`。
2. **`adapt_deck.py`（真实套模与批量格式化）**：支持结构化 JSON、Markdown 提纲与旧版草稿 `.pptx`（`--source-pptx`）三类输入；严格原字节保留 `slideMasters/*.xml`、`slideLayouts/*.xml`、`theme/*.xml` 不变；克隆并真实绑定 `slideLayout` 与占位符 `idx`/`type`；执行单调字号阶梯（标题 > 正文 > 图注 >= 页脚，正文下限锁定 `11pt` 绝不压到 `<10pt`）、溢出保护（支持 `--no-split` 或自动续页）、图表 `contain` 等比缩放（目标畸变 `<1%`）、全册统一页脚/页码/主题色（WCAG AA 自动高对比槽位选择）及 `python-pptx` / 纯标准库 OpenXML 双通道切换。
3. **`audit_consistency.py`（全册逐页一致性量化审计）**：逐页检查 `layout_inherited`、母版/主题 SHA-256 完整性、跨页标题 bbox 漂移、页脚/页码缺失与错序、中英双字体绑定、WCAG 对比度、图片拉伸畸变率（含 `<a:srcRect>` 裁切修正，`>2%` 报错）、图号与正文引用交叉对账（兼容英文 `Fig./Table` 与中文 `图/表` 含“如图1”）及残余占位符（如 `"Click to add title"`）泄漏，生成 `deviation_report.{json,md}`。
4. **`render_verify.py`（渲染核验与诚实回退）**：优先调用 `libreoffice`/`soffice` + `pdftoppm` 真实导出 PDF/PNG 并核对页数与 `pdffonts` 字体清单；工具缺失时绝不伪造成功状态，诚实写为 `unavailable_fallback_svg` 并生成纯标准库 SVG 逐页版心覆盖检查图与总览图。
5. **`verify_adaptation.py`（独立终检）**：不盲信上游摘要文件，独立校验输入/模板 SHA-256 不可变性、ZIP CRC/XML/rels 合法性、重新运行全册一致性与母版哈希审计、核验 `deviation_report`、`render_report` 与 `result.json` 合同键齐备；任一红线失败返回非 0 退出码。

**配套资源**：`template_common.py`（公共工具库）、`self_test.py`（离线合成测试与负向篡改拦截）、`references/`（继承规范、版心与字号矩阵、宽高比与对比度指南、输出合同清单）、`templates/`（内容映射与偏差报告模板）、`examples/`（标注为合成最小示例的接口说明）。

**适用条件与边界**：零强制第三方依赖即可在 Python 3.10+ 运行完整解析/套模/审计/SVG 回退/终检链路；安装 `python-pptx`、`PIL`、`libreoffice`、`pdftoppm`、`fc-list` 时自动启用增强通道与真实 PDF/PNG 渲染。

## 好效果

> 说明：以下仅为本机离线合成回归自测结果，**不是**平台 3 个固定正式案例的评测得分，也不包含与基础 Agent 的虚构对照分。

本机环境（Python 3.12.10、`PIL` 已装，`python-pptx`/`libreoffice`/`pdftoppm`/`fc-list` 均缺失）下通过 `python -B scripts/self_test.py` 实测验证（全部临时文件置于系统 temp 目录）：

- **Test A（正向 6 页全链路）**：合成带 `Cover`/`Content`/`TwoContent` 三版式、深蓝主题与 `Calibri`/`Microsoft YaHei` 的 `16:9` 学术模板及宽/竖两张 PNG 图表（`1600×900`、`900×1200`），跑通 `inspect → adapt → audit → render → verify` 全流程：`pass`，母版/主题 SHA-256 零改动，6 页全部真实继承 `slideLayout`，图片畸变 `<1%`，`render_report` 诚实记录 `unavailable_fallback_svg` 并生成 6 页 SVG 覆盖图，`result.json` 完整保留 `case_id` 与 `output_contract` 键。
- **Test B（旧版 `.pptx` 迁移与 Markdown 解析）**：从 `.pptx` 提取文本、图片与备注后迁入新模板，通过继承与母版哈希终检；Markdown 提纲与相对图路径解析通过。
- **Test C（溢出防硬压与自动续页）**：超长 20 条中英混排要点在 `--no-split` 下正文锁定 `11pt` 并输出 `text_overflow` 偏差建议；在自动续页模式下拆分为 `>=3` 页并重排连续页码，终检 `pass`。
- **Test D（8 项负向篡改拦截）**：分别篡改 `theme1.xml` 主色（拦截 `TEMPLATE_PART_TAMPERED`）、漂移第 5 页标题 `+0.5 in` 并删除页码（拦截 `TITLE_BBOX_DRIFT` 与 `MISSING_PAGE_NUMBER`）、第 4 页图片横向拉伸 `+25%`（拦截 `IMAGE_STRETCHED`）、注入 `"Click to add title"`（拦截 `BOILERPLATE_LEAK`）、强压第 3 页正文至 `7pt`（拦截 `FONT_TOO_SMALL`）、断开第 4 页 `slideLayout` 关系（拦截 `LAYOUT_NOT_INHERITED`）、正文悬空引用 `Fig. 9`（拦截 `DANGLING_FIGURE_REF`）、正文改 `#D9D9D9` 低对比灰字（拦截 `LOW_CONTRAST`），**8/8 全部准确拦截并返回非 0**。

**已知局限**：本机未安装 `python-pptx` 与 `libreoffice`/`pdftoppm`，因此增强通道（`python-pptx`）与真实 PDF/PNG 导出尚未在本机端到端实跑，需在评测容器内结合 `pdffonts` 与导出截图完成实证核对；中英文本宽度采用启发式字宽估算而非字形引擎精确排版，极端异形字体仍应依赖容器渲染复核。
