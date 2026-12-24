# 系列图视觉风格统一规则（`style_unification_rules.md`）

本规范定义跨多张科研系列图（包括后续 `--extend` 新增与 `--replace` 替换图稿）必须锁定的视觉语法。

## 1. 配色角色与禁用项

- **语义角色绑定**：全系列共享一套色板角色（`primary`、`secondary`、`accent`、`highlight`、`neutral`、`alert`、`background`、`surface`、`border`、`text_primary`、`text_secondary`、`edge`），同类科学对象在不同图稿中必须绑定同一角色色。
- **默认色盲安全基线**：未指定参考色板时，默认采用 Okabe-Ito 科研色系（`#0072b2` / `#009e73` / `#d55e00` / `#e69f00` / `#cc79a7` + 中性灰阶）。
- **对比度底线**：`text_primary` 与 `background` 的 WCAG 对比度须 ≥ 4.5。
- **禁用彩虹色与干扰特效**：严禁使用 `jet`、`rainbow`、`hsv`、`gist_rainbow`、`nipy_spectral`、`spectral` 色图；严禁混用 3D 倒角、重阴影、霓虹发光、镜头光晕、水印等装饰性效果。

## 2. 字体栈与字号阶梯

- **中英文统一回退栈**：`Arial, Helvetica, Noto Sans CJK SC, Microsoft YaHei, PingFang SC, SimHei, sans-serif`（若案例提供参考字体，经 `style_config.json` 锁定后全系列严禁混用其他字体）。
- **字号阶梯**：`title (20)` > `subtitle (13)` > `node_label (12)` > `node_sublabel / edge_label / legend / annotation (10)`，全图硬底线 `min_font_size >= 9`。

## 3. 描边、圆角、箭头与对齐网格

- **描边阶梯**：`frame=1.5`、`node=1.6`、`edge=1.8`、`accent_edge=2.4`、`divider=1.0`、`icon=1.8`；同一系列严禁随机出现未登记线宽。
- **圆角阶梯**：`panel=12`、`node=8`、`badge=4`。
- **箭头规范**：全系列统一 `<marker>` 编号与尺寸（`arrow-edge` / `arrow-accent`），避免混用空心、实心、圆点等无语义差异箭头。
- **网格与留白**：画布边距 ≥ 48（校验底线 ≥ 16）、基础网格单元 `8px`、最小节点间距 `36px`；图例条统一固定于画布底部，右下角标注 `style=<hash> | mode=<op>` 便于追溯。

## 4. 规则哈希锁定

`style_config.json` 对以下核心键计算规范化 `rules_sha256`：`palette`、`typography`、`strokes`、`corner_radius`、`arrow`、`canvas_rules`、`icon_style`、`forbidden_colormaps`、`forbidden_effects`。新增或替换图稿时严禁改动上述字段导致哈希漂移。
