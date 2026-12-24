# 学术 PPT 生成与编辑（`academic-ppt-generation-editing`）

## 好任务

科研人员在组会汇报、中期考核、答辩和评审中频繁需要把论文材料整理成幻灯片，更常见、也更容易出错的环节往往不是“从零凑页数”，而是**对既有演示稿的多轮局部修改**：按页压缩要点、面向不同受众（导师、评审专家、同行、公众）调整讲稿重点、更新图注与换图、调整页序。现有通用 Agent 在此场景中反复出现五类典型失误：

1. **误伤全局**：改一页时顺手重存整个 `.pptx`，改坏母版、主题配色、字体、页脚和未编辑页；
2. **证据漂移**：压缩要点时把 `87.3%` 按印象改成 `87%`，或丢失 `Fig. 3` / `Table 1` 引用编号；
3. **臆造图表**：面对无原始数据表的位图原图，擅自绘制占位曲线或编造数据点；
4. **版式失真**：替换不同长宽比图片时直接拉伸或裁切，导出渲染缺失时仍谎报完成；
5. **不可追溯、不可回退**：多轮迭代后说不清哪一版是交付版，也无法无损回退到上一版本。

本 Skill 将上述真实痛点收敛为**可复核、可阻断、可回退**的工程护栏：让 Agent 在受限预算内对既有 `.pptx` 做外科手术式局部编辑，并以独立核验脚本确认结果。

## 好作品

- **定位与双通道架构**：采用 `python-pptx` 优先 + **Python 3 纯标准库 OpenXML**（`zipfile` + `xml.etree.ElementTree`）保底的双通道设计；在无第三方库的本地环境中即可零依赖完成 `.pptx` 解析、生成、局部编辑、版本快照、逐页 diff 与独立核验，在评测容器配备 `python-pptx` / `libreoffice` / `pdftoppm` / `PIL` 时自动启用增强通道。
- **核心流程与脚本（`scripts/`）**：
  1. `deck_io.py`：探测可用工具、只读扫描 `/input` 计算 SHA-256 指纹、完整解析 `.pptx`（母版/版式/主题/形状文本/图片像素与比例/图表序列/演讲备注）与部件级规范化/原始哈希，尽早落盘保留原始 `case_id` 和全部 `output_contract` 键的诚实 `partial` `result.json` 骨架。
  2. `deck_generate.py`：按提纲与真实数据表生成可编辑 16:9 `.pptx`，强制二分 `chart_policy`——`redraw_from_data` 必须绑定真实 CSV/JSON 数据，`cite_original_only` 严禁无源臆造曲线。
  3. `deck_edit.py`：执行声明式 `edit_ops.json`（覆盖 `replace_text`、`compress_bullets`、`update_notes`、`expand_notes`、`retarget_audience`、`reorder_slides`、`add_slide`、`delete_slide`、`update_chart_caption`、`swap_image_keep_aspect` 十类操作）。**编辑前自动备份 `versions/vNNN/` 快照**，写回 ZIP 时仅改写触及部件，对其余页面与 `slideMasters/`/`slideLayouts/`/`theme/`/`notesMasters/` 原始字节原样拷贝；支持 `--rollback <version_id>` 一键按 SHA-256 精确还原历史版本；直接拒绝对 `cite_original_only` 图表执行无源重绘。
  4. `deck_diff.py`：按稳定 `slide_id`（`p:sldId/@id`）对齐前后版本（兼容重排/增删），输出 `slide_diff.{json,md}` 与 `change_log.{json,md}`，显式报告 `untouched_verified`、`master_theme_untouched`、数字疑似取整告警与引用编号漂移。
  5. `deck_render.py`：有 `libreoffice`/`soffice` + `pdftoppm` 时导出真实 PDF 与逐页 PNG（含字体可用性与空白页检测）；缺失工具时诚实标记 `unavailable_fallback_svg` 并导出纯标准库 SVG 线框预览与越界/溢出/纵横比告警。
  6. `verify_edits.py`：独立核验输入 SHA-256 不可变性、ZIP/XML/`.rels`/`[Content_Types].xml` 完整性、母版与非目标页哈希零变更、源数值锚点一致性与疑似取整拦截、引用编号完整性、`chart_policy` 合规性、版本快照与 diff 一致性以及 `result.json` 契约完整性；任一项失败返回非 0 退出码。
  7. `self_test.py`：在系统临时目录中运行离线全链路回归与负向篡改拦截测试。
- **配套资源**：`references/`（编辑操作规范、受众与压缩规则、版本与图表策略、输出契约清单）、`templates/`（编辑指令与提纲模板）、`examples/`（合成最小示例，非正式测试案例）。
- **输入输出与适用边界**：接收任务说明、输入科研材料/数据表及可选起始 `.pptx`，输出可编辑 `.pptx`、`chart_manifest.json`、`versions/`、`slide_diff.{json,md}`、`change_log.{json,md}`、`render_report.json`（PDF/PNG 或 SVG 线框）、`verification_report.json` 与诚实 `result.json`。不负责论文精读综述、科研绘图算法设计、纯语言润色或替代 Office 软件开发。

## 好效果

> **诚实声明**：本提交不包含平台正式测试案例答案，也不报告或虚构任何平台评测得分与基础 Agent/Skill Agent 正式对照分。正式三案例对照增益由组织方平台运行产生。

以下为本机（Python 3.12 标准库 + `PIL`，无 `python-pptx` / `libreoffice` / `pdftoppm`）实际执行的 `python -B scripts/self_test.py` 离线合成回归与负向拦截结果（全部 15/15 项通过）：

- **正向全链路（6 项通过）**：
  - `generate_initial_deck`：纯标准库生成含母版、主题、页脚、1 个 `redraw_from_data` 柱图与 1 个 `cite_original_only` 原图位图的 5 页 16:9 `.pptx`（通过 ZIP/XML/`.rels`/`[Content_Types].xml` 校验）；
  - `round1_compress_retarget_reorder`：第 2 页要点由 5 条压缩为 4 条并完整保留全部精确数字与引用、第 3 页备注切换为“评审专家”、第 4/5 页互换顺序，同时第 1 页与重排页 XML 原始字节 100% 未变；
  - `round2_caption_swap_aspect_add`：更新图注、将位图替换为 `800x200`（比例 `4.0`）并确认图片框比例保持 `4.0` 无拉伸、新增临时附录页；
  - `round3_delete_expand_replace_update_notes`：覆盖 `delete_slide`、`expand_notes`、`replace_text`、`update_notes`；
  - `positive_full_pipeline_verify`：`verify_edits.py` 11/11 项核验全部通过，`render_report.json` 诚实记录 `unavailable_fallback_svg`；
  - `rollback_to_v000_exact_sha256`：一键回退 `v000` 后 `.pptx` SHA-256 与初始基准完全一致，并通过核验。
- **负向篡改拦截（8 项通过）**：准确拦截越权修改非目标页、破坏母版/主题 XML、悄悄取整科学数字（`87.3%`→`87%`）、丢失图表引用（`Fig. 3`）、将 `cite_original_only` 改为无源臆造重绘、破坏 `.rels` 断链、`result.json` 缺契约键及输入文件篡改、`deck_edit.py` 直接拒绝位图无源重绘。
- **命令行端到端（1 项通过）**：`python -B scripts/verify_edits.py` 子进程实跑返回退出码 `0`。

### 已知局限

- 本机缺少 `python-pptx` 与 `libreoffice`/`pdftoppm`，因此原生工作簿图表分支（`_generate_python_pptx`）与真实 PDF/PNG 渲染分支（`_render_via_libreoffice`）尚未在本机实测，仅完成语法解析与离线降级通道验证；在评测容器安装对应依赖后可自动切换启用。
- `reorder_slides` 为严守非目标页字节级零变更，默认不自动重写既有静态页码文本框；纯标准库 SVG 线框的文本溢出检测为启发式估算，不能替代真实渲染目视检查。
- 疑似数字取整启发式主要覆盖小数位缩短的近似值替换（如 `87.3%`→`87%`），其余精确统计量（如 `p < 0.01`）需结合 `source_anchors.json` 必需锚点列表共同核查。
