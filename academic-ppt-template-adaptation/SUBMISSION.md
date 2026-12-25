# 提交说明：`academic-ppt-template-adaptation`（学术 PPT 模板与格式适配，v4）

## 好任务

科研人员把论文、实验图表或草稿 `.pptx` 迁入指定学术模板时，常见失效不是“缺大纲”，而是**虚假套模与跨页失控**：覆写母版/主题或堆砌空白框、只修好前三页、中英混排溢出后压至 `<10pt` 硬塞、图表拉伸畸变、图号引用悬空或导出 PDF 乱码无复核记录。本题聚焦三个可复核核心：母版/版式/占位符继承真实存在、图文与数据引用一致无畸变、整册版式与渲染结果可被独立复跑核对。

## 好作品

以线上创新高 `70.00` 的 v3（`python-pptx` + 纯标准库 OpenXML 双通道、`run_adapt.py --auto` 零硬编码全闭环、`layout_solver.py` 四大几何与配色求解器）为严格起点，v4 做极简高收益收敛手术（不新增重型算法、不膨胀代码）：

1. **误杀边界彻底收敛（`audit_consistency.py` / `verify_adaptation.py`）**：
   - 仅保留真正致命硬伤为 `ERROR`（输入/模板/母版 SHA-256 被改、ZIP/XML/rels 损坏、断开 `slideLayout` 继承、内容图拉伸 `>2%`、正文/标题 `<10pt`、`result.json` 缺 `case_id` 或必交键、悬空引用不存在的图号）。
   - 模板自带提示词残留（`BOILERPLATE_LEAK`）、辅助短标签/角标小字、过渡/纯图页缺页脚页码（降 `INFO`）、渐变/底图/透明通道低对比预警、超大背景图拉伸及渲染疑似空白页预警，一律降级为非阻断 `WARNING`/`INFO`。
2. **自定义 `output_contract` 兼容（`template_common.py` `extract_contract_keys`）**：兼容直接键名 dict、list、`required_keys`/`required_fields`/`required` 与 JSON Schema `properties` 形态，避免误把元说明字段（如 `required_files`/`description`）当作 `result.json` 必交键。
3. **`SKILL.md` 极简聚焦（59 行）+ 契约示范**：强化 `slides_overview.png`（或 SVG 回退）亲眼视觉复核与源论文数值 100% 一致性，并在 `examples/minimal_demo/result.example.json` 补充标注“合成示例，非正式测试案例”的字段形态示范。
4. **代码精炼瘦身**：清理未使用导入与重复包装/合成模板样板逻辑，保持全包 21 个纯 UTF-8 文本文件，总体积降至约 `313 KiB`（低于 v3 的 `328.3 KiB`）。

## 好效果

> 如实区分线上历史得分与本机离线合成自测，**绝不虚构 v4 线上评测分**。

- **线上历史分数曲线**：v1（`#180272`）=`68.67` → v2（`#180470`）=`68.00` → **v3 = `70.00`（+2.0）**；v4 尚未提交平台评测，不虚构线上分。
- **v4 离线全链路回归（`scripts/self_test.py`，系统 `python -B` 与 `.venv-ppt\Scripts\python.exe -B` 双环境）**：
  - 覆盖 6 页正向全链路、旧 `.pptx`/MD 迁移、溢出防硬压与递归拆分、`run_adapt.py --auto` 非固定嵌套文件名+锁页数、PIL 质检、`python-pptx` 写入通道与 11 版式 Office 模板压测；
  - 覆盖 4 大算法基准：`MaxRects-BSSF` 0 重叠（利用率 `>=65%`）、多图最优网格 `0%` 畸变面积显著提升、WCAG 二分亮度 `>=4.5:1` 且 `|ΔH|<=5°`、全局字号标准差降至 `0`；
  - 致命篡改拦截（主题哈希、图片拉伸 +25%、7pt 正文、断继承、悬空 `Fig. 9`、XML 损坏、缺 `output_contract` 必交键）7/7 拦截；
  - 非致命告警放行（提示词残留、8.5pt 辅助短标签、漂移/缺页码/低对比、自定义 `output_contract`、渲染预警、过渡页缺页码 `INFO`）全部返回退出码 `0`。

**已知局限**：本机若缺 `libreoffice`/`pdftoppm`/`pdffonts`，真实 PDF/PNG 导出与字体嵌入检测须在评测容器内实证复核；若缺失全部 PDF 抽取库，自动提取会诚实退回 `partial` 并提示补建 `content_mapping.json`。
