# 合成最小示例说明

> **声明**：本目录下 `minimal_example_labels.json` 仅为**合成最小示例，非正式测试案例**，用于展示输入字段结构与双语长标签科学符号保护写法。

## 示例覆盖要点

1. 明确声明 `target_language: "bilingual"` 与 `primary_language: "zh"`，避免因提问语言猜测输出语言。
2. 展示 `CO₂` 下标、`µM` 微摩尔、`kg·m⁻³` 负指数复合单位、`mean ± SD`、`n = 5`、`p < 0.05` 以及科学限定语 `approximate` / `in vitro` 的完整保留方式。
3. 展示 `glossary` 对照表字段格式与 `bbox` 目标区域声明方式。

运行离线回归验证请执行（使用 `-B` 避免生成 `__pycache__`）：

```bash
python3 -B scripts/self_test.py
```
