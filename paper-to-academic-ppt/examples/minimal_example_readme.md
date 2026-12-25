# 合成最小示例使用说明（非正式测试案例）

> 本目录下的 `minimal_paper_example.md` 及 `minimal_demo/{result,evidence_map}.example.json` 均为**合成最小示例**，仅用于说明输入接口、命令调用步骤和预期产物结构，**绝不冒充平台正式测试案例或基准成绩**。

## 1. 准备最小输入目录

在任意临时目录（例如 `/tmp/demo_in`）放入：
- `paper.md`（复制自 `examples/minimal_paper_example.md`）
- `case.json`：
```json
{
  "case_id": "demo-minimal-001",
  "constraints": {
    "max_slides": 7,
    "duration_min": 8,
    "audience": "Research Group Seminar"
  },
  "output_contract": {
    "presentation_pptx": "path",
    "evidence_map": "dict",
    "render_status": "str",
    "verification_report": "path"
  }
}
```
- 可选：`template.pptx`（机构/会议模板）与 `fig2.png`（图表独立位图文件，脚本将按文件名 `fig2` 自动匹配 `Fig. 2` 等比嵌入）。

## 2. 一键运行 `--auto`

```bash
python3 -B scripts/build_deck.py --auto \
  --input-dir /tmp/demo_in \
  --work-dir /tmp/demo_work \
  --out-dir /tmp/demo_out
```

## 3. 预期输出目录（示意）

```text
/tmp/demo_out/
├── presentation.pptx         # 可编辑演示文件（含分离式演讲备注）
├── evidence_map.json         # 页级证据映射（结构化 JSON）
├── evidence_map.csv          # 页级证据映射（表格 CSV）
├── evidence_map.md           # 页级证据映射（审阅 Markdown）
├── deck_spec_applied.json    # 实际应用字号/缩字号/插图记录
├── build_manifest.json       # 构建后端、模板继承状态与输入 SHA-256
├── render_report.json        # 真实渲染状态与字体缺失审计
├── preview/                  # 真实 PDF+PNG，或无 LibreOffice 时的 SVG 线框
├── verification_report.json  # 独立核验报告（overall_passed / checks）
└── result.json               # 含原始 case_id 与全部 output_contract 键
```

## 4. 运行离线自测（含 6 类负向篡改拦截）

```bash
python3 -B scripts/self_test.py
```

该脚本完全在系统临时目录中执行，不会向 `submission/` 写入任何临时或二进制文件。
