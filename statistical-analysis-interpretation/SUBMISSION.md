# SUBMISSION — 统计分析与结果解读（`challenge-c0e1e220`）

## 好任务

科研数据分析的痛点不止于算出统计数字，更在于清洗审计、假设检验、效应量、置信区间、单位口径与结果解释是否可复核。若 Agent 跳过探查盲跑黑盒猜测，易误判数值编码分组列（如 `class=1/2/3`）、漏计无 ID 重复记录、把元说明键误填进 `result.json`，或在报告中夸大 `p` 值含义。

本题聚焦**描述统计、推断统计、效应量、置信区间与结果解释**，覆盖缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段七类情形。

## 好作品（v4：基于 v3 最优基线的精准外科手术）

v4 100% 沿用 v3 赢家架构（显式契约适配器 + 显式 `plan.json` 优先 + 确定性零依赖核心引擎），不往 `--auto` 塞黑盒猜测，仅做三项克制改进：

1. **`verify_analysis.py` ERROR/WARNING 分级 + 致命硬伤补强**：
   - 将非致命项降级为 `WARNING`（不阻断 `exit 0`）：缺 `matplotlib` 仅出 SVG、旧兼容别名缺失、轻微报告格式/小数位表述差异、仅报告/日志哈希漂移、可选契约键或 `unresolved` 说明键；
   - 保留并补强致命 `ERROR` 阻断：输入 SHA256 篡改、核心数据/证据哈希篡改、行守恒破坏、真值 `0` 被吞成 `NA`、p/效应量/自由度/样本量非法、未校正多重比较声称显著、报告核心数字与 `analysis_evidence.json` 不符、已登记图表缺失、非只读 SQL、缺 `case_id` 或必交契约键。
2. **`case_adapter.py` 契约容错增强 + 规则复用**：
   - 扩充 `META_CONTRACT_KEYS`（过滤 `required_files`、`required`、`optional_fields`、`optional_files`、`additionalProperties`、`description`、`notes` 等元说明键），兼容 JSON Schema `required`/`properties` 与 `fields` 列表写法；
   - `verify_analysis.py` 直接复用 `case_adapter.extract_contract_spec`，消除双份解析漂移。
3. **`SKILL.md` 极简聚焦与克制瘦身**：
   - 精简 `SKILL.md` 至清晰四阶段显式工作流；移除未被引用的重复模板 `templates/analysis_plan_template.json` 与冗余折行/未使用导入；完整保留 `examples/minimal_demo/expected_illustrative/` 合成示意产物。

### 快速复跑
```bash
python3 -B scripts/self_test.py
python3 -B scripts/inspect_inputs.py --input-dir examples/minimal_demo/input --out /tmp/insp.json --init-result /tmp/out/result.json
python3 -B scripts/analyze_pipeline.py --plan examples/minimal_demo/plan.json --case-json examples/minimal_demo/input/case.json --out-dir /tmp/out
python3 -B scripts/verify_analysis.py --out-dir /tmp/out --case-json examples/minimal_demo/input/case.json --result-json /tmp/out/result.json
```

## 好效果

- **历史真实平台得分记录**：
  - v1 (`#174038`)：`72.3333`
  - v2 (`#178608`)：`71.3333`（强化黑盒 `--auto` 反降 `1.00`）
  - v3 (`#179991`)：`72.6667`（当前最高基线：显式 `case_adapter` 契约 + `minimal_demo` 示意产物）
  - v4：待平台正式评测（本文档不虚构 v4 分数）。
- **离线验证**：`scripts/self_test.py` 在纯标准库（SVG 降级）与 `matplotlib` + `scipy`/`numpy` 双环境下均全量通过，覆盖三路事后检验（误差 `< 1e-4`）、Iris/Wine/Concrete 形态仿真、UTF-16 探测、非致命 `WARNING` 不阻断 `exit 0`、定制 `output_contract` 元说明键过滤及致命篡改 `ERROR` 拦截。
