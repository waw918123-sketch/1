---
name: statistical-analysis-interpretation
description: "统计分析与结果解读：面向 CSV/TSV/TXT/JSON（含 UTF-16）与只读 SQLite 数据库，提供 --auto 一键端到端流水线，自动完成清洗审计（缺失/哨兵/删失/真值0/重复/冲突/异常值/单位核查）、描述统计、正态与方差齐性检验、自动选型推断、强制多重比较校正、效应量与置信区间、OLS/VIF、300dpi PNG+PDF(Type42)+SVG 图表（无 matplotlib 自动 SVG 兜底）、程序化一致性报告及独立核验。"
---

# 统计分析与结果解读（`statistical-analysis-interpretation`）

**定位**：零破坏、可复跑、假设透明的科研统计分析 Skill。核心引擎纯 Python 3 标准库（零第三方依赖），优先调用 `matplotlib` 输出 `300dpi PNG + PDF(Type 42) + SVG`，无 `matplotlib` 时降级为纯标准库 SVG 并诚实披露限制。

## 预算与路径探测（先执行）
- 预算：**64 次请求 / 900s / 16384 tokens（含推理）**。先跑 `--auto` 尽早落盘诚实 `partial`/`complete` 产物，再按题目细节按需补跑。
```bash
SKILL_DIR="/skills/weekly-skill"
for d in /skills/weekly-skill /app/submission .; do
  if [ -d "$d/scripts" ]; then SKILL_DIR="$d"; break; fi
done
```

## 第一优先：`--auto` 一键端到端执行
```bash
python3 -B "$SKILL_DIR/scripts/analyze_pipeline.py" \
  --auto --input-dir /input --out-dir /app/output --work-dir /app/work
```
`--auto` 会一次性完成：
1. 只读探查 `/input`（CSV/TSV/TXT/JSON 含 UTF-16/UTF-8-SIG/GB18030，及 `mode=ro` + `PRAGMA query_only=ON` SQLite），记录 SHA256 与 DDL，**立即初始化保留原始 `case_id` 与全部 `output_contract` 字段的 `partial` `/app/output/result.json`**。
2. 自动生成 `/app/work/analysis_plan.json`（描述统计、2 组/≥3 组比较、配对识别、相关矩阵、OLS+VIF、列联表）。
3. 执行零填补审计（分离缺失/哨兵/删失/真值 `0`，精确去重与主键冲突隔离，IQR 异常值标记+去异常敏感性对照）与自动假设驱动推断（Shapiro-Wilk / D'Agostino-Pearson、Brown-Forsythe、小样本精确 DP Mann-Whitney/Wilcoxon、Welch/Fisher ANOVA、Kruskal-Wallis、强制 Holm 校正、效应量与置信区间）。
4. 渲染直方图、分组箱线（叠抖动散点）、Q-Q 图、散点回归+残差双联图与相关热图；程序化生成 `analysis_report.md`（显式写入**统计显著 vs 实际意义**、**置信区间正确语义**、**参数/非参数与去异常敏感性对照**及 `UNKNOWN_NEEDS_CONFIRMATION`）。
5. 填充 `/app/output/result.json` 并自动调用 `verify_analysis.py` 输出 `/app/output/verification_report.json`。

## 进阶：自定义声明式计划（仅在题面要求特定模型/分组时）
若 `--auto` 的默认变量搭配与题面具体问法不完全一致，直接编辑 `/app/work/analysis_plan.json`（参照 `templates/analysis_plan_template.json`）后重跑：
```bash
python3 -B "$SKILL_DIR/scripts/analyze_pipeline.py" --plan /app/work/analysis_plan.json --out-dir /app/output
python3 -B "$SKILL_DIR/scripts/verify_analysis.py" --out-dir /app/output --case-json /input/case.json --result-json /app/output/result.json --out /app/output/verification_report.json
```

## 绝对红线（违反即严重失分）
1. **绝不修改 `/input/`**；SQLite 全程只读，禁止写操作 SQL。
2. **绝不把缺失/哨兵当 `0` 或静默填补**；真值 `0` 原样保留，`<LOD` 删失表达式保留不等号。
3. **绝不跳过假设检验**；≥3 组强制多重比较校正（Holm/BH/Bonferroni），禁止拆成未校正 t 检验。
4. **绝不夸大解读**：禁止将 `p<0.05` 写成“证明有效”，禁止将 `p>=0.05` 写成“证明相等”，禁止将 CI 当作个体取值范围；未确认单位一律保持 `UNKNOWN_NEEDS_CONFIRMATION`。
5. **绝不篡改报告数字**；所有结果必须经 `verify_analysis.py` 确认 `overall_passed: true`。

## 最终答复必报
- 行守恒与七类情形（缺失/异常/重复/假设/图表/代码/数据库字段）处理摘要；
- 主检验依据、统计量、自由度、`p` 值、效应量、CI、校正与敏感性对照；
- 统计显著 vs 实际意义、未解单位/限制项、`replay_command` 与 `verification_report.json` 状态。

## 资源索引
- `scripts/`：`analyze_pipeline.py`（含 `--auto`）、`inspect_inputs.py`、`stats_core.py`、`render_charts.py`、`verify_analysis.py`、`self_test.py`
- `references/`：`method_selection_guide.md`、`statistical_standards.md`、`sqlite_and_fields_guide.md`、`output_contract_checklist.md`
- `templates/`：`analysis_plan_template.json`、`report_template.md` | `examples/`：最小合成示例
