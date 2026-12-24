# SUBMISSION

## 好任务

本 Skill（`bilingual-figure-text-correction`）面向 G04「科研绘图·文字修正与中英双语排版」中的高风险保真场景：在保留原始科学图形结构、颜色、坐标与指示关系的前提下，完成拼写与科学符号修正（如 `uM` → `µM`、`+/-` → `±`、`-2.5` → `−2.5`、`CO2` → `CO₂`、`oC` → `°C`）、短标签改长标签智能换行，以及严格按要求语言版本（纯英文 `en` / 纯中文 `zh` / 中英双语 `bilingual`）重排。

- **适用对象与输入**：已有科研矢量图（SVG）或位图（PNG/JPEG/WEBP/GIF/BMP），配合 `case.json`、`task.md`、目标标签表、已确认中英对照表（JSON/CSV/TSV，自动兼容 UTF-8/UTF-16/GB18030）与字体/区域要求。
- **期望产出**：仅对应目标语言版本的实际更新后图稿（SVG 确定性修改图或按逐字保真提示词包调用生图/编辑模型产出的位图）、逐条核对表（`label_audit.{json,md,csv}`）、`verification_report.json` 与覆盖 `case_id` 及全部 `output_contract` 键的诚实 `result.json`。
- **明确不处理的情况**：不自行翻译未在输入或对照表中给出的专业术语（标为 `UNMAPPED_GLOSSARY` 并写入 `uncertainty`）；不为了节省空间擅自删减科学限定语（如 `approximate`、`significant`、`in vitro`、`n = 5`、`p < 0.05`、`mean ± SD`、`(a.u.)`）；不因任务提示词使用中文就擅自将要求保持英文的图稿改为中文；不额外生成未要求的语言版本。
- **为什么值得做**：科研图稿中的单个微符号词头错误（`µM` vs `mM`）、负号丢失、下标缺失或生图模型擅自意译/删词，都会直接造成科学语义失真；同时短标签变长标签或双语堆叠极易引发拥挤、重叠与遮挡关键数据区。将确定性校验与生图提示约束固化为可复用 Skill，可显著降低这类隐蔽失误。

## 好作品

包结构精炼为纯 UTF-8 文本文件，核心脚本零强制第三方依赖（纯 Python 3 标准库，可选 `PIL` 叠字辅助），兼容 `/skills/weekly-skill`、`/app/submission` 与当前目录动态探测：

1. **入口与文档**：`SKILL.md`（预算 `64` 次请求 / `900s` / `16384` tokens，6 步闭环流程与红线）、`references/`（语言与术语规则、科学符号与 SI 单位、混排排版与碰撞避让指南、Harbor 输出契约清单）、`templates/`（标签表与核对表模板）、`examples/`（合成最小示例，非正式测试案例）。
2. **`scripts/text_common.py`**：多编码安全读写（UTF-8/UTF-8-SIG/UTF-16/GB18030）、只读输入 SHA-256 指纹快照与校验、纯标准库图像尺寸读取（PNG/JPEG/GIF/BMP/SVG）、隐形与混淆字符检测、科学 token（数字与负号、严格大小写/词头敏感单位、希腊字母、运算符、上下标、统计短语、科学限定语）提取与多重集合比对、SVG 非目标图形规范化结构哈希与 `<text>/<tspan>` 读取、诚实 `result.json` 初始化器。
3. **`scripts/inspect_labels.py`**：实施目标语言硬护栏（优先读取显式字段或明确指令句式，绝不按提问语言推断），整合对照表并标记 `UNMAPPED_GLOSSARY` 与计划级限定语流失预警，立即落盘保留原始 `case_id` 与全部 `output_contract` 字段的 `partial` `result.json`、`input_manifest.json` 和 `label_plan.json`。
4. **`scripts/layout_engine.py`**：确定性 CJK/Latin/符号/上下标混排宽度估算器与原子不可断行分词器（保护数字+单位、`p < 0.05`、`mean ± SD`、`kg·m⁻³`、`CO₂`、`in vitro`、`(a.u.)` 不被拆行，含中文避头避尾规则），支持双语主次堆叠与字号缩放硬下限（绝不截断为省略号）、AABB 标签碰撞/保护区遮挡/画布越界检测以及 8 方向最小位移避让与指引线标记。
5. **`scripts/apply_text_edits.py`**：双模式执行器。对 SVG 执行精确 XML `<text>/<tspan>` 替换（保留非目标图形节点并在保存前断言规范化结构哈希 100% 零变化，按需渲染 `sup`/`sub` 与追加 CJK 回退字体）；对位图生成锁定逐字文本、关键符号 Unicode 码位、推荐换行、字号层级与禁改区域的 `edit_prompts.{json,md}`，并提供可选 `PIL` 精确叠字修补及目标框外零像素变更统计。
6. **`scripts/audit_labels.py`**：汇总源文本、目标文本与实测文本（支持 SVG 直接解析与位图视觉/OCR 回读 JSON），生成 `label_audit.{json,md,csv}`；缺失位图实测回读时诚实标为 `NEEDS_VISUAL_CHECK`。
7. **`scripts/verify_labels.py`**：独立核验脚本（不轻信汇总报告），重算输入 SHA-256、`result.json` 契约与诚实性、术语完整性、目标语言严格性、逐字与科学 token 100% 保留、SVG 非目标图形哈希零变化、碰撞/越界/溢出门禁与产物非空存在性；失败返回非 `0` 退出码。
8. **`scripts/self_test.py`**：在系统临时目录中合成多场景案例与负向篡改案例，执行端到端离线回归校验。

## 好效果

以下仅记录在本机离线环境中实际完成的验证，不包含未运行的评测或任何平台分数：

- **验证环境**：Windows PowerShell 5.1 + Python 3.12（`python -B`，不写入 `__pycache__`/`.pyc`）；使用 `tempfile` 合成测试数据，不接触正式隐藏测试集。
- **离线全链路与负向拦截结果（`scripts/self_test.py`）**：共 **23 项测试，23 项 PASS，0 项 FAIL**（退出码 `0`）：
  - 正向 6 项：英文图稿+中文提示词严格保持 `en`；`bilingual` 长标签（`CO₂`、`10 µM`、`3.2 kg·m⁻³`、`mean ± SD`、`n = 5`、`p < 0.05`、`(a.u.)`）不拆词智能换行与双语字号层级；纯中文 `zh` 错字与符号修正；密集标签碰撞检测与 8 方向避让/保护区检查；位图纯标准库 PNG 尺寸读取 + `edit_prompts.{json,md}` 逐字保真提示词包（及可选 `PIL` 叠字目标框外零像素变化校验）；UTF-16/GB18030 自动探测读取与 `partial` `result.json` 契约初始化。
  - 负向篡改拦截 17 项（全部被 `verify_labels.py` 准确拦截并返回非 `0` 退出码）：英文目标混入中文、漏掉 `±`、漏掉 `p < 0.05`、删掉限定语 `approximate`、删掉限定语 `in vitro`、单位词头 `µM`→`mM`、单位大小写 `mL`→`ML`、负号翻转 `−2.5`→`2.5`、小数点漂移 `0.05`→`0.5`、下标丢失 `CO₂`→`CO2`、篡改非目标 SVG 颜色、篡改非目标 SVG 路径坐标、篡改输入文件 SHA-256、破坏 `result.json` 契约及声明额外语言版本、缺失术语对照映射（`UNMAPPED_GLOSSARY`）、排版重叠与画布越界、位图缺失视觉回读（`--strict-visual`）。
- **包合规审计**：全部 18 个 UTF-8 纯文本文件，单文件均远小于 500 KB，总计远小于 2 MB，无二进制文件、无符号链接、无 `__pycache__`/`.pyc`、无敏感凭证或个人绝对路径；5 个核心脚本 `--help` 入口与 Python `ast.parse` 语法检查均通过，`GITHUB_URL.txt` 与 `SKILL.md` frontmatter 校验通过。
- **已知局限**：
  1. 本机离线环境未连接生图模型及 OCR 引擎，位图分支仅验证了纯标准库 PNG 尺寸探测、逐字保真提示词包生成与可选 `PIL` 叠字零污染辅助；真实位图文字重绘质量与生图模型回读准确率依赖评测运行时（DeepSeek Harness）实际调用的生图/视觉工具，若缺失视觉回读会诚实标记 `NEEDS_VISUAL_CHECK` 而不伪造 `PASS`。
  2. `layout_engine.py` 的字符宽度基于跨平台通用字体类别经验系数（含 `1.06` 安全余量），与具体渲染字体（如特定商用字体或极端窄/宽字重）之间仍可能存在少量像素偏差，复杂曲线/斜向旋转标签的精细避让仍需视觉终检。
  3. 科学限定语检查基于中英文常见词表与规则正则，若遇极生僻领域的特定缩写或跨句指代限定语，仍需结合核对表人工/多模态复核。
  4. 本 Skill 未连接外部术语库，也未实现自动翻译；当输入缺少准确目标文本或已确认对照表时，会主动中断该条并标为 `UNMAPPED_GLOSSARY`。
