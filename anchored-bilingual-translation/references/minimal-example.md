# 最小调用示例（合成文本，非正式案例结果）

## 输入任务

将下列合成科研摘要片段译成中文，提供逐段原文—译文对照、稳定 ID、来源页码、术语表与机械审计。不得改变数字、引用和限定关系。

合成输入 `/input/case.json`：

```json
{
  "case_id": "synthetic-translation-demo",
  "output_contract": {
    "required_fields": ["case_id", "status", "bilingual_path", "sources", "uncertainties", "change_records"],
    "files": ["bilingual.md"]
  }
}
```

合成 `/app/work/source.txt`：

```text
Synthetic Abstract

Although treatment A was associated with improved recovery, the effect may not generalize to all 12 patients [3].

Figure 1. Recovery after 5 mg treatment A.
```

## 调用顺序

```bash
pdftotext -enc UTF-8 /input/<实际论文.pdf> /app/work/source.txt
python <skill_dir>/scripts/prepare_segments.py --source /app/work/source.txt --manifest /app/work/source-units.jsonl --report /app/work/source-report.json
# Agent 读取真实源单元和用户术语，创建 glossary.json 并逐步追加 alignment.jsonl
python <skill_dir>/scripts/audit_translation.py --manifest /app/work/source-units.jsonl --alignment /app/work/alignment.jsonl --glossary /app/work/glossary.json --bilingual /app/output/bilingual.md --report /app/work/translation-audit.json
python <skill_dir>/scripts/validate_result.py --case /input/case.json --result /app/output/result.json --output-root /app/output --report /app/work/result-validation.json
```

## 单个合成译单元的示意

```json
{
  "source_id": "U000002",
  "source_text": "Although treatment A was associated with improved recovery, the effect may not generalize to all 12 patients [3].",
  "source_sha256": "<由 prepare_segments.py 实际计算的值>",
  "target": "尽管治疗 A 与康复改善相关，但该效应可能无法推广至所有 12 例患者 [3]。",
  "status": "translated",
  "locator": {"pdf_page_start": 1, "pdf_page_end": 1, "printed_page": null, "page_block": 2, "section": "Synthetic Abstract"},
  "sentence_map": [
    {"source": "Although treatment A was associated with improved recovery, the effect may not generalize to all 12 patients [3].", "target": "尽管治疗 A 与康复改善相关，但该效应可能无法推广至所有 12 例患者 [3]。", "note": "Although 译为“尽管”；associated with 保留“相关”；may not 保留“可能无法”；12 与 [3] 原样保留。"}
  ],
  "translation_note": "treatment A 统一译为“治疗 A”；recovery 在本合成语境译为“康复”，让步和不确定性不弱化。",
  "uncertainties": []
}
```

对应的合成术语条目：

```json
{"source": "treatment A", "target": "治疗 A", "required": true, "forbidden_target": ["疗法甲"], "scope": "global", "source_locator": {"source_id": "U000002", "pdf_page": 1, "quote": "treatment A"}, "note": "合成演示"}
```

## 完成前自检

- 源清单中的摘要、引文、数字、否定/让步、图题和 5 mg 均有对应单元；
- 没有把“相关”写成“导致”，没有把“可能无法推广至所有”写成“均无效”；
- `bilingual.md` 由台账生成，`bilingual_path` 指向真实文件；
- `sources` 指向合成输入，`uncertainties` 和 `change_records` 使用实际值；
- 审计通过只代表本例机械检查未发现差异，不代表隐藏案例或真实翻译已经运行。

## 近邻非触发请求

“只用中文概括这段文献的主要结论，不需要原文对照或逐段翻译。”
