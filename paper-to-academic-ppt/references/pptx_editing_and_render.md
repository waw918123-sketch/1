# PPTX 模板继承、OpenXML 安全与导出渲染规范

## 1. 双通道生成策略

| 场景 | 首选通道 | 兜底通道 |
|---|---|---|
| 有 `.pptx` 模板 + 已装 `python-pptx` | `python-pptx` `Presentation(template_path)` 保留母版/主题/占位符，清除旧示例页后按版式填槽 | 纯标准库 OpenXML 模板继承（保留 `slideMasters`/`slideLayouts`/`theme`/`docProps`/既有媒体） |
| 无模板 + 已装 `python-pptx` | `python-pptx` 创建 16:9 宽屏 `.pptx` | 纯标准库 OpenXML 从零构建完整合法 16:9 `.pptx` |

**模板继承核心准则**：
- 不覆盖模板 `slideMasters`、`slideLayouts`、`theme1.xml` 和母版页脚/单位 Logo。
- 在模板继承模式下不绘制不透明全屏纯色矩形，避免遮挡母版背景与页脚装饰。
- 自适应缩放：若模板为 4:3 或其他画幅，按 `presentation.xml` 的 `sldSz`（`cx`, `cy`）等比换算所有元素坐标。
- 图像插入：等比缩放（`noChangeAspect="1"`），不拉伸变形；无 `PIL` 时使用纯标准库解析 PNG `IHDR` / JPEG `SOF` 像素头获取尺寸。

## 2. OpenXML 包完整性硬校验清单

每次输出 `presentation.pptx` 后，`verify_deck.py` 强制核查：
1. `zipfile.ZipFile.testzip()` 无 CRC 错误；
2. `[Content_Types].xml`、`_rels/.rels`、`ppt/presentation.xml`、`ppt/_rels/presentation.xml.rels` 齐备；
3. 包内**全部 `.xml` 与 `.rels`** 可经 `xml.etree.ElementTree.fromstring` 零错误解析；
4. 全部非外部 `.rels` `Target` 经 `posixpath.normpath` 解析后真实存在于 ZIP 包内（零断链）；
5. `[Content_Types].xml` 每个 `Override` 指向真实存在的文件，且 `sldIdLst` 中每张 `slide` 均有对应声明；
6. 每张 `slide` 关联双向可解析的 `notesSlide`，且正文备注非空。

## 3. 导出渲染与字体替换风险检查

- **真实渲染优先级**：
  1. `libreoffice` / `soffice --headless --convert-to pdf` 导出 PDF；
  2. `pdftoppm -png -r 150`（或 `fitz` `get_pixmap(dpi=150)`）导出逐页 PNG；
  3. 成功时设置 `render_status: "rendered_pdf_and_png"`；仅 PDF 成功时设置 `"rendered_pdf_only"`。
- **字体风险审计**：调用 `fc-list : family` 提取已安装字体族，对比 `.pptx` 主题与幻灯片 XML 引用的 `latin`/`ea`/`cs` 字体，缺失字体记录于 `render_report.json.missing_fonts` 与 `result.json.uncertainty`；无 `fc-list` 时诚实标记 `unavailable_fc_list_missing`。
- **无渲染器诚实降级**：缺失 `libreoffice`/`soffice` 时**严禁伪造 PDF/PNG**！设置 `render_status: "unavailable_fallback_svg"`，直接从最终 `.pptx` XML 反解析坐标与文字生成带 `WIREFRAME FALLBACK PREVIEW — NOT LIBREOFFICE RENDER` 水印的 SVG 线框预览。
