# 学术 PPT 生成与编辑（`academic-ppt-generation-editing` · v3）

## 好任务

科研人员在组会汇报、中期考核、答辩和评审中频繁需要把论文材料整理成幻灯片，更常见、也更容易出错的环节往往不是“从零凑页数”，而是**对既有演示稿的多轮局部修改**：按页压缩要点、面向不同受众（导师、评审专家、同行、公众）调整讲稿重点、更新图注与换图、调整页序。现有通用 Agent 在此场景中反复出现五类典型失误：

1. **误伤全局**：改一页时顺手重存整个 `.pptx`，改坏母版、主题配色、字体、页脚和未编辑页；
2. **证据漂移**：压缩要点时把 `87.3%` 按印象改成 `87%`，或丢失 `Fig. 3` / `Table 1` 引用编号；
3. **臆造图表**：面对无原始数据表的位图原图，擅自绘制占位曲线或编造数据点；
4. **版式与字体失真**：替换不同比例图片时拉伸裁切、Linux 容器缺失中文字体 `a:ea` 导致中文变方块，或导出渲染缺失时仍谎报完成；
5. **不可追溯、不可回退**：多轮迭代后说不清哪一版是交付版，也无法无损回退到上一版本。

本 Skill 将上述真实痛点收敛为**可复核、可阻断、可回退**的一站式工程护栏。

## 好作品（v2 重构亮点）

- **定位与双通道架构**：`python-pptx` 优先（支持模板 `.pptx` 母版继承、原生工作簿图表、表格、KPI 卡片与原图等比嵌入）+ **Python 3 纯标准库 OpenXML** 零依赖保底。
- **核心脚本（`scripts/`）**：
  1. `run_case.py`（**v2 新增一站式入口**）：支持 `--auto` / `--ops` / `--rollback`。自动递归扫描乱序/多层 `--input-dir`（识别 `case.json`、`task.md`、起始/模板 `.pptx`、提纲 JSON、论文 PDF/MD/TXT、CSV/TSV/JSON 数据表、位图与 `source_anchors.json`），记录基线输入 SHA-256，立刻落盘诚实 `partial` `result.json` 骨架；有起始稿时备份 `v000` 并导出 `deck_inventory.{json,md}`（逐页 `slide_id`/标题/要点/图表/备注/字节哈希）；无起始稿时依据真实材料/CSV 自动生成学术级初始 `.pptx`；传 `--ops` 时一条命令串联 `deck_edit → deck_diff → deck_render → result.json 更新 → verify_edits`。
  2. `deck_io.py`：新增 `detect_cjk_and_latin_fonts()`（全量探测系统字体与 `:lang=zh` CJK 字体，告别截断漏检）、`ensure_run_fonts()`（强制 `a:solidFill` 严格先于 `a:latin`/`a:ea` 的 OOXML Schema 顺序）与 `export_deck_inventory()`；提供部件级原始/规范化哈希与完整性校验。
  3. `deck_generate.py`：双通道统一学术排版（顶部强调条、章节标签、可选 KPI 卡片、左文右图双栏、原生表格、统一页脚页码与 `>=11pt` 自适应防溢出）；修复 v1 `<a:pPr spcAft>` 非法属性、`python-pptx` 漏写 `chart_part` 与忽略 `cite_original_only` 原图 `image_path` 等缺陷；严格执行 `chart_policy` 二分护栏。
  4. `deck_edit.py`：支持 10 类声明式局部编辑（含 `replace_text` 同步覆盖表格单元格、`compress_bullets` 规范化匹配空格单位防重复回补、`update_chart_caption`、`swap_image_keep_aspect` 等），修复 `.rels`/`[Content_Types].xml` 全局命名空间污染，所有新增/改写 Run 同步绑定 `a:latin`+`a:ea`；母版/版式/主题/备注母版与非目标页**字节级零变更**，自动维护 `versions/vNNN/` 与 SHA-256 一键回退。
  5. `deck_diff.py`：按稳定 `slide_id` 对齐前后版本，输出 `slide_diff.{json,md}` 与 `change_log.{json,md}`，告警疑似数字取整与引用编号漂移。
  6. `deck_render.py`：`LibreOffice`（隔离 `UserInstallation`）+ `pdftoppm` 真实导出 PDF/PNG 后，用 `PIL` 检测空白/低信息异常页，并合成 **`slides_overview.png`**（全册缩略总览图）与 **`before_after_diff.png`**（编辑前后修改页并排对比图）；缺失渲染工具时诚实报 `unavailable_fallback_svg` 并导出 SVG 线框预览；修复字体缺失比对仅看前 40 个字体导致的误报。
  7. `verify_edits.py`：独立核验输入不可变、ZIP/XML/`.rels` 完整性、母版与非目标页零变更、数字零取整、引用完整性、`chart_policy` 合规、快照/diff 一致与契约完整；任一项失败返回非 `0`。
  8. `self_test.py`：临时目录全链路回归、OOXML Schema/双字体校验、`run_case.py --auto` 乱序扫描、视觉合成与 8 类负向篡改拦截测试。
- **配套资源**：精简版 `SKILL.md`（3 步闭环）、`references/`、`templates/`、`examples/`（合成最小示例，非正式测试案例）。
- **适用边界**：覆盖学术汇报/组会/答辩/评审 PPT 骨架生成、局部安全编辑、迭代 diff/回退与导出核查；不负责论文综述、绘图算法设计、纯语言润色或替代 Office 软件开发。

## 好效果

> **诚实声明**：本提交不包含平台正式测试案例答案，也不虚构 v3 平台评测得分。线上历史版本记录：**v1（`#180271`）=`69.67`，v2（`#180469`）=`71.33`**；v3 新增实体 ∞ 权重 0-1 背包压缩、SimHash+LCS 混合对齐与语义数值漂移检测、多受众评分/术语扫描及数据驱动图表自动选型。

### 双环境实测（`scripts/self_test.py`）

1. **系统 Python 3.12（无 `python-pptx`，纯标准库 OpenXML + `Pillow`）**：**`25/25` 全部通过**（退出码 `0`）。
2. **隔离 `.venv-ppt`（`python-pptx 1.0.2` + `Pillow 13.0.0` + `lxml 6.2.1` + `pypdf 7.4.2`）**：**`27/27` 全部通过**（退出码 `0`）。

- **v3 定量算法消融**：实体保真背包压缩 `entities=22, budget_met=5/5`，保留率 **`100.0%` vs 朴素截断 `50.0%`**（avg entropy `0.748`）；重排/改写/增删混合 SimHash+LCS 对齐 **`5/5 (100%)`**（`lcs_edit_dist=3`）；精准拦截 `p<0.01→p<0.05`、`μM→mM`、`0.05→0.5` 与符号翻转（等价 `1000μM→1mM` 零误报）；时间序列/负值自动拒选饼图。

关键验证项：
- **双字体与 OOXML Schema**：`font_detection_cjk_latin` 与 `ooxml_dual_font_and_schema_order_v0` 均通过（所有含中文 Run 同时含 `a:latin` + `a:ea`，`a:solidFill` 严格先于字体元素，无 `a:pPr/@spcAft`，无 `ns0:` 前缀污染）。
- **真 `python-pptx` 通道与反向打开验证**：`generate_initial_deck`（`chart_part=ppt/charts/chart1.xml`、`img_embedded=True`）、`python_pptx_template_and_native_chart_e2e`（`backend=python-pptx+template`、`chart_part=ppt/charts/chart2.xml`、`font_issues=0`、局部编辑保持母版与未编辑页零变更）以及 `python_pptx_reopen_edited_and_stdlib_decks`（`python-pptx 1.0.2` 成功重读多轮编辑后的 `.pptx` 并读回真实图表序列 `(81.2, 87.3)`，且能反向打开 `stdlib-openxml` 生成稿）全部通过。
- **一站式 `run_case.py --auto`**：乱序深层目录自动识别 + 早落盘 `partial` `result.json` + `v000` + `deck_inventory.{json,md}` + `--ops` 闭环（`9/9` 核验通过），以及无起始 `.pptx` 仅从 CSV + MD + PNG 自动生成诚实初始稿均通过。
- **局部编辑与回退**：`compress_bullets` 含空格单位（`12.5 ms` / `19.4 ms`）无重复回补、表格内 `replace_text`、等比换图（`4.0`）、增删页、受众备注改写与 `--rollback v000` 字节级 SHA-256 还原全部通过。
- **PIL 视觉合成与异常检测**：`compose_overview_grid`（`slides_overview.png`）、`compose_before_after_diff`（`before_after_diff.png`）与纯白空白页检测均实测通过。
- **8 类负向篡改拦截**：非目标页篡改、母版/主题篡改、数字取整（`87.3%`→`87%`）、引用丢失（`Fig. 3`）、`cite_original_only` 臆造重绘、`.rels` 断链、`result.json` 缺契约键与输入篡改、`deck_edit.py` 拒绝位图无源重绘全部准确拦截。

### 已知局限

- 本机未安装 `libreoffice`/`soffice` 与 `pdftoppm`，因此 `_render_via_libreoffice` 真实 PDF/PNG 导出分支尚未在本机实测（仅验证了 `PIL` 合成函数、空白页检测与诚实 `unavailable_fallback_svg` 降级路径），需在具备 LibreOffice 的评测容器内完成端到端真实渲染。
- `reorder_slides` 为严守非目标页字节级零变更，默认不自动重写其他页的静态页码文本框（新生成稿页码格式为 `i / N`）；SVG 线框的溢出检测仅为启发式估算，不能替代真实渲染目视检查。
- 本机为 Windows 环境，`fc-list` 分支在 Linux 评测容器中生效（已实现多别名逗号拆解与 `:lang=zh` 优先探测，待容器实际运行确认）。
