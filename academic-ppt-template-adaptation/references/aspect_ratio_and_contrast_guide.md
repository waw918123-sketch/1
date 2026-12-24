# 图表等比缩放、WCAG 对比度与图号对账指南

## 1. 图表 `contain` 等比缩放与畸变指标

- 读取原始像素尺寸（PNG/JPEG/GIF/BMP）或矢量 `viewBox`（SVG）：优先 `PIL`，无库时走纯标准库头解析；
- 计算缩放因子：`scale = min(box_w / src_w, box_h / src_h)`，居中放置并加 `<a:picLocks noChangeAspect="1"/>`；
- 畸变率计算（支持解析 OOXML `<a:srcRect l/t/r/b/>` 裁切框）：
  - `eff_ratio = (src_w * (1 - l - r)) / (src_h * (1 - t - b))`
  - `distortion_pct = abs((dst_cx / dst_cy) / eff_ratio - 1.0) * 100`
- **判定阈值**：
  - 适配目标：`< 1.0%`（整数 EMU 舍入通常 `< 0.05%`）；
  - `1.0%–2.0%`：输出 `IMAGE_ASPECT_DRIFT` 警告；
  - `> 2.0%`：输出 `IMAGE_STRETCHED` 错误，`verify_adaptation.py` 拦截返回非 0。
- 注意：宽/高均 `< 0.55 in` 的小图标或母版内置 Logo 不纳入正文图表畸变报警。

## 2. WCAG 2.1 文字与背景对比度

依据相对亮度公式（sRGB 线性化后 `L = 0.2126R + 0.7152G + 0.0722B`）：

- **常规正文**（`<18pt` 常规或 `<14pt` 粗体）：对比度须 `>= 4.5:1`；
- **大字/标题**（`>=18pt` 常规或 `>=14pt` 粗体）：对比度须 `>= 3.0:1`；
- 背景解析优先级：当前 `slide` `bgPr/bgRef` → `slideLayout` 背景 → `slideMaster` 背景 → `theme` `clrMap[bg1]`；支持 `a:tint`/`a:shade`/`a:lumMod`/`a:lumOff` 基础亮度修饰；
- 深色背景（如深蓝学术封面 `#0B2545`）自动选取高对比主题槽位（如 `lt1` `#FFFFFF`）；若所有主题槽位均不达标，显式覆写为 `#FFFFFF`/`#111827` 并记录 `contrast_override` 偏差。

## 3. 图表编号与正文引用交叉校验

- 自动识别英文（`Fig. 1`, `Figure 2`, `Figs. 1–3`, `Table 1`）与中文（`图 1`, `如图2所示`, `表1`）；
- 图注中出现的编号登记为 `declared`（已声明）；标题与正文中出现的编号登记为 `referenced`（已引用）；
- 若正文引用了全册未声明的编号（如 `Fig. 9`），立即触发 `DANGLING_FIGURE_REF`（`error`），防止“文字说看图 9 但 PPT 里根本没放图”。

## 4. 渲染一致性诚实性要求

- 有 `libreoffice`/`soffice` + `pdftoppm` 时：实际导出 PDF 与逐页 PNG，并核对 `pdf_page_count == png_count == pptx_slide_count`（若存在 `pdffonts` 则记录 PDF 内实际字体清单）；
- 工具缺失时：**严禁**伪造 `rendered_ok`，必须记录 `render_status: "unavailable_fallback_svg"` 与缺失工具清单，仅生成纯标准库 SVG 版心/占位符覆盖图供布局初查。
