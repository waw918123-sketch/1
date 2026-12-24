# 语言版本与术语对照表硬规则

## 1. 目标语言判定优先级

1. **显式字段优先**：依次检查 `/input/case.json` 中的 `target_language`、`output_language`、`language_version`、`target_lang`、`output_lang`、`language`（及 `requirements`/`constraints`/`specs`/`metadata` 子对象）。
2. **显式指令句式其次**：仅当 `case.json` 未声明时，从 `task.md` 匹配明确语言要求（如「保持英文」「英文版」「不要翻译成中文」「keep English」→ `en`；「中英双语」「bilingual」→ `bilingual`；「仅中文」「中文版」「Chinese only」→ `zh`）。
3. **禁止由提问语言推断**：**绝不能**因为 `task.md` 使用中文描述任务，就擅自把要求保持英文的图稿翻译成中文；发现字段冲突或未指明时，必须写入 `result.json.uncertainty` 并在核对前核实。

## 2. 按目标语言的硬性约束

- **`en`（纯英文）**：所有目标标签与输出标签不得混入任何 CJK 中文字符；不得额外产出中文版或双语版。
- **`zh`（纯中文）**：正文术语使用给定准确中文写法；允许保留国际通用单位、符号、化学式、统计缩写与规范缩写（如 `µM`、`°C`、`CO₂`、`pH`、`SD`、`SEM`、`CI`、`a.u.`、`DNA`、`p < 0.05`、`n = 5`），不得残留未翻译的普通英文短语。
- **`bilingual`（中英双语）**：每条需双语展示的标签必须同时包含准确中文与准确英文两部分（纯数字/化学式/符号等语言中性标签除外）；默认主语言在上、次语言在下，顺序遵循 `primary_language` / `bilingual_order`。
- **只产出要求版本**：严禁额外生成案例未要求的语言版本文件，也不得在 `result.json.generated_languages` 中列出非目标语言。

## 3. 术语表与未知术语处置

- 只采用输入给定的**准确替换文本**或**已确认的中英对照表**（JSON/CSV/TSV 均支持 UTF-8/UTF-16/GB18030 自动探测）。
- 若待翻译/双语标签在对照表中缺失对应项，**严禁自行臆造翻译**：必须保留为 `UNMAPPED_GLOSSARY`，写入 `result.json.uncertainty`，并在汇报中诚实披露。
- 科学限定语（如 `significant`、`approximate`、`in vitro`、`in vivo`、`mean ± SD`、`n = 5`、`p < 0.05`、`(a.u.)`、`显著`、`约`、`体外`、`体内`）不得在任何语言版本中被删减、弱化或改写。
