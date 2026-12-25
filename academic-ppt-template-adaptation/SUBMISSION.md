# 提交说明：`academic-ppt-template-adaptation`（学术 PPT 模板与格式适配，v3）

## 好任务

科研人员在将论文、实验图表或旧版汇报草稿迁入指定学术 `.pptx` 模板时，常见失效模式不是“不会写大纲”，而是**虚假套模与跨页失控**：直接覆盖母版/主题或堆砌空白文本框、只修好封面和前三页、中英文混排溢出后靠压到 `<10pt` 硬塞、图表按容器强制拉伸导致坐标轴畸变、图号与正文引用错位、导出 PDF 时中文方块乱码或字体被替换且缺少逐页偏差记录。

本题直击真实科研工作流中的三个可复核核心：指定模板的母版/版式/占位符继承关系是否真实存在、页内文字与图表引用是否一致无畸变、整册版式与导出结果能否被他人按记录独立复跑并逐页核对。

## 好作品

v2 在 v1 双通道架构基础上完成深度重构，新增 **`run_adapt.py --auto` 一键零硬编码入口**并全面打通/修复 **`python-pptx` 写入通道、东亚字体探测、母版 Logo 避让与 `PIL` 视觉质检**：

1. **`run_adapt.py`（一站式 `--auto` 入口）**：递归扫描 `--input-dir` 并记录全部文件 SHA-256 至 `input_manifest.json`，**彻底消除写死 `template.pptx`/`draft.pptx` 的假设**；按文件名与结构特征（版式/占位符丰富度、提示词残留、页数、正文字数、备注与图片数）启发式区分目标模板 `.pptx` 与源草稿 `.pptx`，同时自动识别论文 PDF/MD/TXT/JSON 与图表；自动检测 `case.json`/`task.md` 锁页数约束（自动启 `--no-split`）；立刻落盘保留原始 `case_id` 与全部 `output_contract` 键的诚实 `partial` `result.json`，并一键跑通 `inspect → adapt → audit → render → verify` 全闭环。
2. **`inspect_template.py`（模板深度探测）**：解析画布、`slideMasters`、`slideLayouts`、占位符继承链、`theme1.xml` 主色板（含 HSL 准确 `lumMod`/`lumOff` 及 `clrMapOvr`）、字体方案、**母版与版式固定保留区（Logo/页眉页脚装饰带）**，探测本机/容器已安装字体并给出安全双字体推荐。
3. **`adapt_deck.py`（真实套模与批量格式化）**：支持结构化 JSON、Markdown、旧版草稿 `.pptx`（含组合形状 `<p:grpSp>` 与表格提取）及论文 PDF/TXT 自动切片；原字节保留 `slideMasters/*.xml`、`slideLayouts/*.xml`、`theme/*.xml`（`python-pptx` 保存后若发生纯 XML 重序列化漂移则按原字节校验还原并透明记录）；修复 `python-pptx` 分支 DrawingML `<a:solidFill>`/`<a:latin>`/`<a:ea>` 元素顺序、无 `idx` 占位符匹配防重复覆盖、未认领空占位符清理、原生表格渲染与表注、`a:buChar` 真项目符号与行距/边距同步、多页递归溢出拆分（拒绝 `<10pt`）、图表 `contain` 等比缩放（畸变 `<1%`）与母版/版式 Logo 避让；双通道均强制绑定 `<a:latin>` + `<a:ea>`（空槽位或缺失字体自动探测已安装的 `Noto Sans CJK SC`/`WenQuanYi Zen Hei`/`Microsoft YaHei`/`SimHei` 与 `Calibri`/`Liberation Sans`/`DejaVu Sans`，杜绝空 `ea` 回退成纯拉丁字体）。
4. **`audit_consistency.py`（全册逐页一致性量化审计）**：覆盖全册第 1..N 页的 `layout_inherited`、母版/主题 SHA-256、标题 bbox 漂移、页脚/页码缺失重复、文本框与**原生表格单元格**字号下限/提示词残留/中文 `<a:ea>` 绑定、授权字体替代识别、WCAG 对比度（支持 `clrMapOvr`）、图片拉伸畸变率（含 `<a:srcRect>`）、图号/表号交叉引用对账，产出 `deviation_report.{json,md}`。
5. **`render_verify.py`（渲染核验与 `slides_overview.png` 视觉质检）**：优先调用隔离 UserProfile 的 `libreoffice`/`soffice` + `pdftoppm` 真实导出 PDF/PNG 并按自然页序排序；解析 `pdffonts` 检查字体替换/未嵌入/Type 3 告警；用 `PIL` 检测空白页、比例失配与边缘裁剪风险并合成带异常红框角标的 **`previews/slides_overview.png`** 全册网格总览图（仅在运行产出目录生成，不随提交包携带）；工具缺失时诚实写为 `unavailable_fallback_svg` 并生成 SVG 版心覆盖图。
6. **`verify_adaptation.py`（独立终检）**：不盲信上游摘要，校验全部输入文件 SHA-256 不可变性（`--input-manifest`）、ZIP CRC/XML/rels 合法性、独立重跑全册一致性与母版哈希审计、核验 `render_report` 空白/页数异常及 `result.json` 合同键齐备；失败返回非 0。

**配套资源**：`template_common.py`、`self_test.py`（含 `run_adapt.py --auto`、`PIL` 质检、`python-pptx` 真通道与 8 项负向篡改拦截）、`references/`、`templates/`、`examples/`。

## 好效果

> 说明：以下如实区分线上 v1 历史得分与本机离线合成回归自测结果，**绝不虚构 v2 线上评测得分**。

- **v1/v2 线上历史记录**：v1（`#180272`）=`68.67`，v2（`#180470`）=`68.00`；v3 新增纯标准库 `scripts/layout_solver.py`（MaxRects-BSSF 障碍避让版心、多图最优网格零畸变面积最大化、WCAG 2.1 二分亮度保色相求解、全局字号阶梯统一与模板版式加权匹配），并将轻微漂移/缺页码/低对比降级为非阻断 `WARNING` 以释放 Agent 推理预算。v3 尚未提交平台评测，不虚构线上分。
- **v3 离线定量算法基准（`self_test.py`，系统标准库与真 `.venv-ppt` 双环境全 PASS）**：
  - `MaxRects-BSSF`：复杂障碍模板 **0 重叠**，版心有效利用率 **`83.7%`**；
  - 多图最优网格：`col_prop_1x2` 较等分网格面积增益 **`+41.1%`**（`fill=73.0%`），畸变 **`0.0000%`**；
  - WCAG 二分亮度：`3/3` 精确收敛 `>=4.5:1`，ΔE76 严格优于纯黑白替换且 `|ΔH| <= 5°`；
  - 全局字号阶梯：正文标准差 **`1.247 → 0.000`**（统一 `12.0pt`）；
  - 真 `python-pptx` 11 版式 Office 模板压测与 8 项致命篡改拦截全部通过。
- **v2 本机离线回归自测**（通过 `scripts/self_test.py`，全部临时文件置于系统 temp 目录，非正式测试案例）：
  - **Test A（正向 6 页全链路）**：合成 `16:9` 深蓝学术模板与宽/竖图，`inspect → adapt → audit → render → verify` 全通过，母版/主题 SHA-256 零改动，畸变 `<1%`。
  - **Test B（旧 `.pptx` 迁移与 Markdown）**：含表格/图片/备注提取迁移与 Markdown 相对图解析通过。
  - **Test C（溢出防硬压与自动续页）**：`--no-split` 锁定 `>=11pt` 并输出 `text_overflow` 偏差；自动续页拆分并重排页码。
  - **Test D（8 项负向篡改拦截）**：主题篡改、标题漂移+删页码、图片拉伸 +25%、`"Click to add title"` 残留、7pt 字号、断开 `slideLayout`、悬空 `Fig. 9`、低对比灰字 **8/8 全部准确拦截并返回非 0**。
  - **Test E（`run_adapt.py --auto` 非固定命名与 `Blank` 模板避让）**：在嵌套子目录使用任意文件名区分模板与草稿 `.pptx`，验证自动锁页数、输入全量 SHA-256 不可变、`result.json` 合同键保留以及 `Blank` 模板避让顶部横条/Logo。
  - **Test F（`PIL` 空白/裁剪检测与 `slides_overview.png` 合成）**：检出空白页并成功输出网格总览图。
  - **Test G（真 `python-pptx` 通道校验）**：安装 `python-pptx` 的隔离环境中校验 `slideLayout` 继承、`theme1.xml` 零改动、`a:solidFill` 严格先于 `a:latin`/`a:ea`、原生表格与备注留存、零空占位符泄漏（缺失时显式标注 `SKIP`）。
  - **Test H（递归多页拆分与空 `ea` 自动探测）**：32 条超长要点按 `>=11pt` 拆为多页，空 `<a:ea>` 自动绑定东亚字体（绝不回退 `Calibri`）。

**已知局限**：本机若未安装 `libreoffice`/`pdftoppm`/`pdffonts`，真实 PDF/PNG 导出与 `pdffonts` 替换告警仍需在评测容器内实证复核；若 `pdf` 抽取库（`pypdf`/`pymupdf`/`pdftotext`）均缺失，自动提取 PDF 会诚实退回 `partial` 并提示补建 `content_mapping.json`。
