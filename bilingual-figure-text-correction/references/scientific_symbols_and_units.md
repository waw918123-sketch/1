# 科学符号、上下标、希腊字母与 SI 单位规范

## 1. 零篡改清单（逐字符敏感）

| 类别 | 常见错误 | 规范写法 | Unicode / 说明 |
|---|---|---|---|
| 微单位词头 | `uM`、`uL`、`ug`、`um`、`mM` 混写 | `µM`、`µL`、`µg`、`µm` | `U+00B5` MICRO SIGN（`U+03BC` μ 语义等价但全文统一一种，绝不与 `m` 混淆！） |
| 负号 | `-2.5`（ASCII 连字符） | `−2.5` | `U+2212` MINUS SIGN；严禁丢负号或变 `+` |
| 正负号 | `+/-` | `±` | `U+00B1` PLUS-MINUS SIGN |
| 乘号 | `1.5 x 10^-3` | `1.5 × 10⁻³` | `U+00D7` MULTIPLICATION SIGN |
| 温度 | `25 oC`、`25 degC` | `25 °C` | `U+00B0` DEGREE SIGN + 大写 `C`（数字与 `°C` 间通常留空格或按期刊体例统一） |
| 比较符 | `<=`、`>=`、`!=` | `≤`、`≥`、`≠` | 统计检验（如 `p < 0.05`）禁止漏符号或改数值小数位 |
| 化学式/离子 | `CO2`、`H2O`、`Ca2+`、`SO42-` | `CO₂`、`H₂O`、`Ca²⁺`、`SO₄²⁻` | 使用 Unicode 上下标或 `<tspan baseline-shift="sub/super">` |
| 复合单位 | `kg/m3`、`m/s` | `kg·m⁻³`、`m·s⁻¹` | 保持输入给定格式，严禁把负指数 `⁻³` 丢成 `³` |
| 希腊字母 | 拉丁 `a/b/u/D` 代写 | `α`、`β`、`γ`、`μ`、`Δ` | 避免混用形似大写希腊字母（如 `Α` vs `A`、`Μ` vs `M`） |
| 单位大小写 | `ML`、`MG`、`KG`、`ph`、`Au` | `mL`、`mg`、`kg`、`pH`、`a.u.` | 严格区分大小写（`mL` ≠ `ML`，`mM` ≠ `µM`） |
| 科学限定语 | 为省空间删词 | 完整保留 | `significant`、`approximate`、`in vitro`、`n = 5`、`p < 0.05`、`mean ± SD`、`(a.u.)` |

## 2. 隐形字符与全半角核查

- `inspect_labels.py` 会检测 `ZWSP (U+200B)`、`ZWNJ (U+200C)`、`BOM (U+FEFF)`、`SOFT_HYPHEN (U+00AD)`、`NBSP (U+00A0)` 与全角 ASCII 标点/数字。
- 发现风险时**仅报告并核查，不静默删改**；生图提示词 `edit_prompts.md` 会为每个易错符号显式标注 Unicode 码位，提醒生图模型逐字保真。

## 3. 语义等价 vs 严格报错

- 允许：`CO₂` 与 SVG `<tspan baseline-shift="sub">2</tspan>`（工具回读还原为 `CO<sub>2</sub>`）；`U+00B5 (µ)` 与 `U+03BC (μ)`（记风格提示，但建议统一）。
- 必报错：`µM` → `mM`、`mL` → `ML`、`CO₂` → `CO2`、`−2.5` → `2.5`、`0.05` → `0.5`、`mean ± SD` 丢 `±`、`p < 0.05` 缺失、删掉 `approximate` / `in vitro` 等限定语。
