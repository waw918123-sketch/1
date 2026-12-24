# 合成最小示例说明（非正式测试案例）

> **声明**：`minimal_example_case.json` 仅为**合成最小示例，非正式测试案例**，只用于演示本 Skill 工具链的离线输入结构与调用方式，不含任何平台评测数据或真实实验结论。

## 离线演示步骤

将 `examples/minimal_example_case.json` 复制到临时目录（例如 `./demo_input/case.json`）后执行（不写入原始 `examples/`）：

```bash
python3 -B scripts/inspect_series.py \
  --input-dir ./demo_input \
  --out ./demo_work/series_inventory.json \
  --init-result ./demo_out/result.json

python3 -B scripts/style_registry.py \
  --inventory ./demo_work/series_inventory.json \
  --out-style ./demo_out/style_config.json \
  --out-mapping ./demo_out/asset_mapping.json

python3 -B scripts/prompt_builder.py \
  --inventory ./demo_work/series_inventory.json \
  --style ./demo_out/style_config.json \
  --mapping ./demo_out/asset_mapping.json \
  --out-json ./demo_out/prompts_pack.json \
  --out-md ./demo_out/prompts_pack.md

python3 -B scripts/render_series_svg.py \
  --inventory ./demo_work/series_inventory.json \
  --style ./demo_out/style_config.json \
  --mapping ./demo_out/asset_mapping.json \
  --out-dir ./demo_out/figures \
  --manifest ./demo_out/render_manifest.json

python3 -B scripts/verify_series.py \
  --input-dir ./demo_input \
  --case-json ./demo_input/case.json \
  --inventory ./demo_work/series_inventory.json \
  --style ./demo_out/style_config.json \
  --mapping ./demo_out/asset_mapping.json \
  --figures-dir ./demo_out/figures \
  --prompts-json ./demo_out/prompts_pack.json \
  --result-json ./demo_out/result.json \
  --out ./demo_out/verification_report.json
```
