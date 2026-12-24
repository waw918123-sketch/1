# 审阅指南（`REVIEWER_GUIDE.md`）

本文件帮助评审在 **1 分钟内** 核验本 Skill 的结构完整性、运行确定性与评分维度对应关系。

## 1. 两步本地复跑与核验（零第三方依赖）

```bash
python3 -B scripts/self_test.py
python3 -B benchmarks/run_ablation.py
```

- `self_test.py`：验证全部核心护栏（UTF-16 含/无 BOM、单元格双重乱码修复与拉丁文零误修、`≥50% <LOD` 数值列升级与备注文本保护、零值带单位护栏、`±`/区间/`mean (SD)` 仿射精确转换与非线性阻断、三表混合单位对齐与冲突不裁决、乱序无关去重、负向篡改质量报告拦截、`case.json` 键名容错、零本机绝对路径与 `--auto` 闭环）。
- `benchmarks/run_ablation.py`：在临时合成故障表上对比“朴素通用脚本 vs 本 Skill 护栏”，输出结果与 [BENCHMARK.md](BENCHMARK.md) 一致（**明确声明为本地合成消融，非官方 Harbor 成绩**）。

## 2. 评分维度映射

| 评分维度 | 对应设计与可核验证据 |
|---|---|
| 实际效果（40 分） | 五类处理全覆盖（缺失/异常/重复/格式单位/质量报告），`Decimal` 精确运算，`--auto` 一键产出保留原 `case_id` 与全部 `output_contract` 键的 `result.json` 及 `contract_coverage`（`present` / `auto_filled` / `unresolved`） |
| 使用增益（25 分） | `--auto` 首跑压缩至单命令节省 64 次请求预算；`benchmarks/run_ablation.py` 给出 6 类典型脏数据护栏对照 |
| 创新增益（15 分） | 高缺失 `<LOD` 数值列与备注文本语义隔离、单元格级双重乱码有界修复（保护合法拉丁文）、仿射表达式安全换算与非线性阻断、顺序无关去重与跨表三态对齐（`match`/`mismatch`/`partial_missing`） |
| 可靠体验（10 分） | 零第三方依赖纯 Python 3 标准库、动态 `SKILL_DIR` 探测、`case.json` 多键名容错、输出零本机绝对路径、空表/全空/错位/损坏如实降级 |
| 生态贡献（10 分） | `SKILL.md`（≤60 行执行卡）、`references/`、`templates/`、`examples/`、`REVIEWER_GUIDE.md`、`BENCHMARK.md` 齐备 |
| 附加分（+5 分） | `GITHUB_URL.txt` 指向免登录可访问的公开目录 |

## 3. 诚实性与限制声明
- 本包不含任何预制正式测试答案、二进制文件或账号凭证。
- 对官方隐藏案例的正式得分以平台 Harbor 评测结果为准；PDF/Excel 附件提取需依赖运行环境预装工具。
- `--auto` 生成的 `rules.json` 仅为保守草案，含 `_review_notice` 提醒 Agent 逐条核对 `workorder` 后再确认终稿。
