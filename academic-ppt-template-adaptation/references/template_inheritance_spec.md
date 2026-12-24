# 模板继承与 OpenXML 不可变性规范

本规范定义「真实套模」的判定标准，确保输出 `.pptx` 在 PowerPoint、WPS、LibreOffice 与 `python-pptx` 下均具备可复核的母版—版式—占位符继承链路。

## 1. 不可变部件（原字节保留）

以下部件来自目标模板，适配过程中**严禁覆写、删除或重序列化**：

- `ppt/slideMasters/*.xml`（母版背景、固定 Logo/装饰条、`p:clrMap`、`p:txStyles`）
- `ppt/slideLayouts/*.xml`（各版式槽位与继承几何）
- `ppt/theme/*.xml`（`a:clrScheme` 主色板、`a:fontScheme` 拉丁/东亚字体方案）

`inspect_template.py` 记录上述全部部件的原始 SHA-256；`audit_consistency.py` 与 `verify_adaptation.py` 在输出 `.pptx` 中逐个复算对账，任意字节变化即触发 `TEMPLATE_PART_TAMPERED`（`error`）。

## 2. 幻灯片—版式—母版继承链路

每页 `ppt/slides/slideN.xml` 必须满足：

1. `ppt/slides/_rels/slideN.xml.rels` 中存在唯一 `slideLayout` 关系，指向目标模板原有的 `../slideLayouts/slideLayoutM.xml`；
2. 幻灯片根节点保持 `showMasterSp="1"`（或不写，默认继承母版装饰元素），不重复粘贴母版已有 Logo/顶栏；
3. `<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>` 继承母版颜色槽位映射；
4. 占位符形状携带与目标版式一致的 `<p:ph type="..." idx="..."/>`（优先按 `idx` 精确匹配，缺省按 `type`），并同步版式/母版解析出的 `<a:xfrm>` 几何框，避免不同渲染器（PowerPoint vs LibreOffice）产生位置偏差。

## 3. 版式与占位符缺失降级策略

| 期望角色 | 首选版式类型 | 显式降级顺序 | 记录代码 |
| --- | --- | --- | --- |
| `cover` | `title` / `ctrTitle` | `section → content → blank` | `layout_fallback` |
| `section` | `secHead` | `cover → content → blank` | `layout_fallback` |
| `two_content` | `twoObj` / 双内容槽 | `content → blank`（自动左 50% 正文 / 右 46% 图表） | `layout_fallback` |
| `content` / `conclusion` | `obj` / `title + body` | `two_content → blank` | `layout_fallback` |

当版式与母版均缺失 `ftr` 或 `sldNum` 占位符时，按画布统一安全边距合成固定坐标页脚与页码框，全册保持一致坐标与字号。

## 4. 双通道写入说明

- **`python-pptx` 通道**（容器已安装时优先）：通过 `Presentation(template)` 直接在原模板上增删页，并直接向 XML `rPr` 补写 `<a:ea>` 与 `<a:schemeClr>`；
- **纯标准库 OpenXML 通道**（零第三方依赖回退）：精确拼接 `presentation.xml` / `presentation.xml.rels` / `[Content_Types].xml`，完整保留原始命名空间前缀与 `mc:Ignorable`，其余模板部件按原字节写入输出 ZIP。
