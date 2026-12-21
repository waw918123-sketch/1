# 最小调用示例说明（合成示例，非正式测试案例）

> **声明**：本目录中的输入数据与配置均为**人工合成的最小调用示例**，仅用于演示 `research-data-visualization` 的接口与完整四阶段工作流，不代表或冒充平台正式测试案例。

## 运行步骤

在 Skill 根目录执行（Windows PowerShell 5.1 请逐条运行或用 `;` 分隔）：

```bash
# 1. 运行离线回归自测（使用临时合成数据，不修改本目录）
python3 -B scripts/self_test.py

# 2. 对示例数据执行渲染（可按需传入 --force-stdlib 测试纯标准库 SVG 引擎）
python3 -B scripts/render_viz.py \
  --spec examples/minimal_example_spec.json \
  --out-dir /tmp/viz_demo_out

# 3. 独立核验产物完整性与源数据统计量一致性
python3 -B scripts/verify_viz.py \
  --out-dir /tmp/viz_demo_out \
  --out /tmp/viz_demo_out/verification_report.json
```

## 示意输出结构（示例，实际结果由运行环境生成）

```text
/tmp/viz_demo_out/
├── figures/
│   ├── fig_example_demo.svg        # 矢量图（始终生成，含 A/B 面板、单位、误差棒与图例）
│   ├── fig_example_demo.png        # 300+ dpi 位图（环境含 matplotlib 时自动导出）
│   └── fig_example_demo.pdf        # Type 42 字体嵌入矢量 PDF（环境含 matplotlib 时导出）
├── plot_data_trace.json            # 每个面板统计量与源数据 SHA256 对账账本
├── captions.md / captions.json     # 独立可读中英文图注
├── viz_report.md / viz_report.json # 选型理由、拒选原因、色盲/灰度 ΔE 审计与告警
├── viz_spec_applied.json           # 生效配置快照
├── reproduce_plot.py               # 独立复跑脚本
├── run_manifest.json               # 输入/输出 SHA256 与复跑命令
└── verification_report.json        # 独立核验通过证明（overall_passed: true）
```
