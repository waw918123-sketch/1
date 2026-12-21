# `/app/output/` 交付前核对清单

每次运行完成后、正式交付前逐项核对：

## 1. 必需产物清单

- [ ] `result.json`
  - [ ] 精确保留 `/input/case.json` 中的原始 `case_id`
  - [ ] 覆盖 `/input/case.json` 中 `output_contract` 要求的**全部字段**
  - [ ] 诚实的 `status`（`completed` / `completed_with_warnings` / `partial` / `failed`）
  - [ ] `sources`（真实输入文件路径、表名/SQL、SHA256）
  - [ ] `uncertainty`（未解局限、缺失/异常/哨兵说明、缺失单位、环境缺 `matplotlib` 时注明仅导出 SVG 等）
  - [ ] `change_records`（数据处理与绘图参数摘要）
- [ ] `figures/<figure_id>.svg`（真实可解析、无空白的矢量图；含坐标轴标目、刻度、单位、图例/色标、面板编号 A/B/C/D、误差棒定义）
- [ ] `figures/<figure_id>.png`（≥300 dpi）与 `figures/<figure_id>.pdf`（Type 42 字体嵌入）——环境安装 `matplotlib` 时必须产出；未安装时已在 `uncertainty` 诚实披露
- [ ] `reproduce_plot.py`（独立可复跑脚本，含字体回退与期刊规格）
- [ ] `plot_data_trace.json`（每个面板绘图统计量、源数据 SHA256、样本量、异常值计数、检验结果）
- [ ] `captions.md` 与 `captions.json`（可独立于正文阅读的中英文图注）
- [ ] `viz_report.json` 与 `viz_report.md`（图表选型与拒选理由、色盲/灰度定量审计、导出规格检查、数据异常汇总；二者数字完全一致）
- [ ] `run_manifest.json`（输入/输出 SHA256、后端名称、Python 与库版本、复跑命令）
- [ ] `verification_report.json`（`verify_viz.py` 独立核验报告，`overall_passed == true`）

## 2. 红线自查

- [ ] `/input/` 下所有文件未做任何修改（SHA256 校验通过）。
- [ ] 未对缺失/哨兵值静默填补，未静默删除异常值。
- [ ] 柱状图基线为 `0`；未采用 `jet`/`rainbow` 等禁用色标。
- [ ] 误差线明确标注为 `SD`、`SE`、`95% CI` 或 `IQR`。
- [ ] `plot_data_trace.json` 中的关键统计量经独立重算对账一致。
- [ ] 无伪造数据、无虚构基准分数、无个人路径/凭证泄漏。
