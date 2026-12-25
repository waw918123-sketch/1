# 提交说明（`paper-to-academic-ppt` v4）

## 好任务

学术汇报要求把连续论证的论文重构为离散可讲的演示文稿：**一页一主张、主张挂接论文图表/表格/原句/页码、排进给定模板可编辑放映、演讲备注提供页内未写的过渡与 Q&A 补充**。常见失效包括：把段落切块贴页丢失主线、捏造或错配图号、将示意图误作实验数据、搬运时改写数值/单位、备注照抄页文字、破坏模板母版或换机导出 LibreOffice PDF 后中文字体渲染成方块乱码。

## 好作品（v4：基于 v2 稳定基线的外科手术精修）

v4 **100% 从线上最高分基线 v2（`#180468`，`73.00`）出发**，摒弃了 v3 中导致分数回落（`70.33`）的复杂启发式重写，围绕 **“消除核验假阳性阻断 + 极简聚焦工作流 + 契约示范 + 瘦身清理”** 执行克制手术：

1. **`scripts/verify_deck.py` 分级核验（释放 64 轮思考预算）**：
   - **致命 `ERROR`（退出码 `1`）**：输入 SHA-256 篡改、`.pptx` ZIP/XML/rels/`Content_Types` 损坏、缺失幻灯片、演讲备注为空或几乎照抄页文字（`jaccard >= 0.70` / `containment >= 0.90` / `exact_line_ratio >= 0.65`）、缺失 `evidence_map` 或缺页覆盖、捏造不存在的图号（如 `Fig. 9`）、定量数字篡改（剥离 `Section 3.2`/`v1.0` 等节号与版本引用防误杀）、`result.json` 缺 `case_id` 或契约键、超 `max_slides`、伪造核心渲染文件状态。
   - **非致命 `WARNING`（退出码 `0`，不阻断）**：启发式文本框宽高溢出估算、轻微字号提示、非严格 `a:ea`/`rPr` 样式差异、缺失非必需 `overview_png_path`、字体缺失/替代风险（`missing_fonts`）、非空简短备注提示（`<15` 字符）及轻度术语重合（`0.58 <= j < 0.70` 或 `0.72 <= c < 0.90`）。
2. **`SKILL.md` 极简四步闭环 + `examples/minimal_demo/` 契约示范**：精简为 50–65 行高信号流程（读约束 → 跑 `--auto` → 审阅论文与 `slides_overview.png` 精修最多 2 轮 → `verify_deck.py` 返回 `0` 且核对 `result.json`），并补充标注为“合成示例，非正式测试案例”的 `result.example.json` 与 `evidence_map.example.json`。
3. **保留 v2 稳定双通道引擎与瘦身清理**：完整保留 `extract_paper.py`、`outline_planner.py`、`build_deck.py`（`python-pptx` 优先 / 纯标准库 OpenXML 兜底、自动 CJK/Latin 字体防乱码、KPI/三线表/流程卡片与 `a:solidFill→a:latin→a:ea→a:cs` 严格排序）及 `render_and_preview.py`（无 LibreOffice/缺字体时诚实降级 `unavailable_fallback_svg` 不崩溃不卡死）；仅清理未使用的 `sanitize_filename` 与无用 import，全包体积严格低于 v2。

所有提交文件均为 UTF-8 纯文本，零二进制文件、零符号链接、零凭证。

## 好效果

- **线上历史分数（如实记录，不虚构 v4 分数）**：
  - v1（Attempt `#180270`）：**`72.67`**
  - **v2（Attempt `#180468`）：`73.00`（历史最高分，v4 基线）**
  - v3（复杂重写回退版本）：**`70.33`**（相比 v2 下跌 `−2.67`，教训是过度复杂的启发式规划偏离了稳定基线，已彻底弃用）
  - v4：尚未提交线上评测，真实得分以平台运行为准。
- **离线双环境验证（`scripts/self_test.py`，合成测试数据，不代表正式案例分数）**：
  - 保留 v2 全量正负向与依赖实测：无模板 `--auto`、模板继承 + PNG 嵌入、6 类负向篡改拦截（`Fig. 9`、数字篡改 `92.4%→95.0%`、备注整页照抄、缺 `evidence_map` 页、超 `max_slides`、损坏 XML）、中文 KPI/流程/三线表 + `>=11pt` + 双字体顺序、`max_slides=4`、缺失论文诚实告警、字体探测，以及可用环境下的真 `python-pptx` / `pypdf` / `PIL` 实测；
  - 新增 2 项 v4 断言：非致命启发式告警组合（含 `Section 3.2` 引用、溢出、字号、缺失 `a:ea`/`rPr` 顺序、缺失装饰总览图、`missing_fonts`、短备注）**不阻断 `verify_deck.py` CLI 返回退出码 `0`**；无 LibreOffice 且缺字体时诚实降级 `unavailable_fallback_svg` 且导出 SVG 线框不崩溃。
- **已知局限**：`LibreOffice` / `pdftoppm` / `tesseract` / `fc-list` 取决于运行容器是否预装；无渲染工具时诚实保持 `partial` 并输出线框 SVG。
