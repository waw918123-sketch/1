# 学术 PPT 生成与编辑（`academic-ppt-generation-editing` · v4）

## 好任务

科研汇报高频且易错的环节是对既有演示稿的多轮局部修改（压缩要点、改受众备注、更新图注与换图、调页序）。通用 Agent 常见五类失误：重存整稿误伤母版与未编辑页、压缩要点时数字取整（`87.3%→87%`）或丢引用（`Fig. 3`）、无源位图臆造占位曲线、图片拉伸/缺 `a:ea` 中文字体变方块或虚报渲染成功、多轮迭代无法比对回退。本 Skill 将其收敛为可复核、可阻断、可回退的工程护栏。

## 好作品（v4 精准外科手术）

### 版本演化

- **v1（`#180271`）**：线上 `69.67`。
- **v2（`#180469`）**：线上 **`71.33`（历史最高）**，确立 `run_case.py` 双通道与字节级保护。
- **v3（线上评测）**：`69.33`（−2.00）；教训是盲目堆砌启发式代码（+1500 行 / `378 KB`）拉低稳定性。
- **v4（基于 v2 起步，零 v3 膨胀代码）**：仅做三刀外科手术：
  1. **`verify_edits.py` 双级核验消除假阳性阻断**：致命硬伤保持 `ERROR`（退出码 `1`：输入 SHA-256 被改、母版/非目标页变更、ZIP/XML/`.rels` 损坏、关键数字取整 `87.3%→87%`、引用丢失、`cite_original_only` 臆造重绘、快照/diff 不一致、缺 `case_id`/必交契约键）；非致命启发式检查降级为 `WARNING`（退出码 `0` 不阻断：`render_report` 缺失或 SVG 降级、轻微字号/行宽估算差异、未指定 `source_anchors`、`chart_manifest` 缺失/可选字段、定制 `output_contract` 元说明键缺失）。抽取共享 `deck_io.extract_contract_keys()` 兼容 `required`/`required_fields`/`required_keys`/`fields`/`properties` 并排除结构与元说明键误报；`citation_integrity` 归一化空白/大小写/`Figure→Fig.`；`compress_bullets` 兼容模板 `obj`/最长正文框兜底。
  2. **`SKILL.md` 聚焦（60 行）+ `examples/minimal_demo/`**：聚焦 4 步闭环（读 `case.json`/`task.md` → `run_case.py --auto` → `edit_ops.json` + `--ops` → 目视核对对比图并确认 `verify_edits.py` 退出码 `0`）；补充合成示例 `edit_ops.example.json` 与 `result.example.json`（明确标注非正式测试案例）。
  3. **克制瘦身**：全包统一 LF 行尾（保留 `GITHUB_URL.txt` 两行不变）、清理重复契约解析代码，总包严格 `< 325 KB`（低于 v2 的 `327.09 KB`）。

### 脚本与资源

- `run_case.py`：一站式入口（`--auto`/`--ops`/`--rollback`），递归扫乱序输入、备份 `v000`、早落盘 `partial` `result.json` 与 `deck_inventory.{json,md}`，串联编辑/diff/渲染/核验。
- `deck_io.py`：双字体探测绑定（`a:latin`+`a:ea`）、`extract_contract_keys()`、OpenXML 解析、哈希与完整性校验。
- `deck_generate.py`：`python-pptx` 优先（模板继承/原生图表/表格/KPI/原图等比嵌入）+ 纯标准库保底，`chart_policy` 二分护栏。
- `deck_edit.py`：10 类局部编辑（含表格 `replace_text`、`compress_bullets`、`retarget_audience`、`reorder_slides`、增删页、图注更新、等比换图），保护母版/未编辑页零变更，支持 SHA-256 一键回退。
- `deck_diff.py`：按稳定 `slide_id` 输出 `slide_diff.{json,md}` 与 `change_log.{json,md}`。
- `deck_render.py`：`LibreOffice`+`pdftoppm` 导出 PDF/PNG、空白页检测及 `slides_overview.png`/`before_after_diff.png` 合成；缺工具时诚实报 `unavailable_fallback_svg`。
- `verify_edits.py` / `self_test.py`：分级独立核验（`ERROR` 阻断 / `WARNING` 放行）与离线回归。
- 适用边界：覆盖学术汇报骨架生成、局部安全编辑、diff/回退与图表绑定核查；不负责论文综述、绘图算法、纯润色或 Office 替代。

## 好效果

> **诚实声明**：不含正式测试案例答案，不虚构 v4 平台得分。线上历史：**v1（`#180271`）=`69.67`**，**v2（`#180469`）=`71.33`**，**v3（线上评测）=`69.33`**；v4 尚未提交评测，以下仅为本机离线实测。

- **系统 Python 3.12（无 `python-pptx`，标准库 + `Pillow`）**：`scripts/self_test.py` **`21/21` 通过**（退出码 `0`）。
- **隔离 `.venv-ppt`（`python-pptx 1.0.2` + `Pillow`）**：`scripts/self_test.py` **`23/23` 通过**（退出码 `0`）。
- 新增 `verifier_warnings_do_not_block_exit_zero` 实测通过：缺失/SVG 降级 `render_report` + `layout_warnings`、未提供 `source_anchors`、`chart_manifest` 缺失/可选字段、定制 `output_contract` 元说明键及 `Fig. 3`→`Fig.3` 归一化均返回退出码 `0`；缺必交键与 8 类负向篡改仍硬拦截退出码 `1`。

### 已知局限

- 本机未安装 `libreoffice`/`pdftoppm`，仅实测 `PIL` 合成、空白页检测与诚实 SVG 降级路径；Linux `fc-list` 分支待容器环境验证。
- `reorder_slides` 为严守非目标页字节级零变更，默认不自动重写静态页码文本框；SVG 线框溢出仅为启发式估算。

