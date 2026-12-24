#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨表主键对齐与一致性核对工具（零第三方依赖，Decimal 精确单位换算）。

支持 2 张、3 张或更多共享样品/实体主键的科研表格对齐：
- 使用 clean_pipeline 的单位别名与仿射换算规则统一量纲（如 mg/L + μg/mL + ng/mL）。
- 对重叠字段逐键分类：match / mismatch / partial_missing。
- 对 mismatch 冲突绝不自动裁决：全部写入 alignment_conflicts.csv 并列出每张表原值、换算值、单位与行号。
- 所有输出报告仅使用相对文件名，严禁写入本机绝对路径。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from clean_pipeline import (  # noqa: E402
    DEFAULT_STANDARD_UNIT_RULES,
    apply_affine,
    build_unit_table,
    format_decimal_exact,
    lookup_unit_rule,
    make_dedup_key,
    norm_unit_str,
)
from inspect_inputs import decode_bytes_with_report, repair_cell_mojibake, sha256_file, sniff_delimiter  # noqa: E402


def _load_table(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    dec = decode_bytes_with_report(path.read_bytes())
    delim, _ = sniff_delimiter(dec["text"], path.suffix.lower())
    rows = list(csv.reader(io.StringIO(dec["text"]), delimiter=delim))
    if not rows:
        return [], []
    headers = [h.strip().lstrip("\ufeff") for h in rows[0]]
    records: list[dict[str, Any]] = []
    for line_no, r in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in r):
            continue
        padded = r + [""] * max(0, len(headers) - len(r))
        rec = {headers[i]: padded[i] for i in range(len(headers))}
        rec["__source_line"] = line_no
        records.append(rec)
    return headers, records


def _norm_compare_value(val: str, unit: str | None, target_unit: str | None, exact_u: Any, lower_u: Any) -> tuple[str, str, str]:
    """返回 (规范化比对键, 显示值, 状态备注)。"""
    repaired, _ = repair_cell_mojibake(val)
    s = repaired.strip()
    if s == "" or s.lower() in {"na", "n/a", "null", "none", "nan", "nd", "n.d.", "<lod", "<loq", "bdl"}:
        return "", "", "missing_or_censored"
    if not target_unit:
        return s.lower(), s, "text_normalized"
    try:
        d = Decimal(s)
    except InvalidOperation:
        return s.lower(), s, "non_numeric_preserved"
    rule, kind = lookup_unit_rule(unit or "", target_unit, exact_u, lower_u)
    if rule is None or rule.kind == "non_affine_blocked":
        return f"RAW:{s}|{norm_unit_str(unit or '')}", s, f"unit_blocked:{kind}"
    conv = apply_affine(d, rule)
    conv_str = format_decimal_exact(conv)
    return f"DEC:{conv_str}", conv_str, f"converted:{norm_unit_str(unit or '')}->{norm_unit_str(target_unit)}"


def align_tables(
    table_specs: list[tuple[str, Path]],
    key_cols: list[str],
    value_cols: list[str],
    unit_col: str | None = None,
    target_unit: str | None = None,
    extra_unit_rules: dict[str, Any] | None = None,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    unit_map = dict(DEFAULT_STANDARD_UNIT_RULES)
    if extra_unit_rules:
        unit_map.update(extra_unit_rules)
    exact_u, lower_u = build_unit_table(unit_map)

    norm_cfg = {"strip_whitespace": True, "collapse_internal_whitespace": True, "lowercase": True, "unicode_nfkc": True, "strip_punctuation": False}
    table_names = [name for name, _ in table_specs]
    table_hashes = {name: sha256_file(p) for name, p in table_specs}
    table_files = {name: p.name for name, p in table_specs}

    by_key: dict[tuple[str, ...], dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for name, path in table_specs:
        _, recs = _load_table(path)
        for rec in recs:
            k = make_dedup_key(rec, key_cols, norm_cfg)
            if all(p == "" for p in k):
                continue
            by_key[k][name].append(rec)

    aligned_rows: list[dict[str, Any]] = []
    conflict_rows: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()

    for key_tuple in sorted(by_key.keys()):
        per_tbl = by_key[key_tuple]
        present_tables = [t for t in table_names if t in per_tbl]
        row_out: dict[str, Any] = {key_cols[i]: key_tuple[i] for i in range(len(key_cols))}
        row_out["tables_present"] = ",".join(present_tables)
        row_out["missing_tables"] = ",".join(t for t in table_names if t not in per_tbl)
        overall_statuses: set[str] = set()

        for vcol in value_cols:
            obs: list[dict[str, Any]] = []
            cmp_keys: set[str] = set()
            missing_any = len(present_tables) < len(table_names)
            for tname in table_names:
                recs = per_tbl.get(tname) or []
                if not recs:
                    row_out[f"{vcol}__{tname}"] = ""
                    continue
                if len(recs) > 1:
                    # 表内重复主键先如实标记，不静默挑选
                    overall_statuses.add("mismatch")
                r0 = recs[0]
                raw_v = str(r0.get(vcol, ""))
                u_val = str(r0.get(unit_col, "")) if unit_col else ""
                ck, disp, note = _norm_compare_value(raw_v, u_val, target_unit, exact_u, lower_u)
                row_out[f"{vcol}__{tname}"] = disp
                if ck == "":
                    missing_any = True
                else:
                    cmp_keys.add(ck)
                obs.append({
                    "table": tname,
                    "source_line_1based": r0["__source_line"],
                    "raw_value": raw_v,
                    "unit": u_val,
                    "converted_value": disp,
                    "note": note,
                    "intra_table_rows": len(recs),
                })

            if any(o["intra_table_rows"] > 1 for o in obs) or len(cmp_keys) > 1:
                st = "mismatch"
                conflict_rows.append({
                    "primary_key": "|".join(key_tuple),
                    "field": vcol,
                    "status": st,
                    "observations_json": json.dumps(obs, ensure_ascii=False),
                })
            elif len(cmp_keys) == 1 and not missing_any:
                st = "match"
            else:
                st = "partial_missing"
            row_out[f"{vcol}__align_status"] = st
            overall_statuses.add(st)
            status_counts[st] += 1

        row_out["row_align_status"] = "mismatch" if "mismatch" in overall_statuses else ("partial_missing" if "partial_missing" in overall_statuses else "match")
        aligned_rows.append(row_out)

    report = {
        "schema_version": "research-data-cleaning/alignment/v1",
        "tables": [{"name": n, "file": table_files[n], "sha256": table_hashes[n]} for n in table_names],
        "key_columns": key_cols,
        "value_columns": value_cols,
        "unit_column": unit_col,
        "target_unit": target_unit,
        "unique_keys_total": len(aligned_rows),
        "field_status_counts": {
            "match": status_counts["match"],
            "mismatch": status_counts["mismatch"],
            "partial_missing": status_counts["partial_missing"],
        },
        "conflict_count": len(conflict_rows),
        "adjudication_policy": "never_auto_adjudicate_conflicts",
    }

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        aligned_fields = list(key_cols) + ["tables_present", "missing_tables", "row_align_status"]
        for vcol in value_cols:
            for tname in table_names:
                aligned_fields.append(f"{vcol}__{tname}")
            aligned_fields.append(f"{vcol}__align_status")
        with (out_dir / "aligned_table.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=aligned_fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(aligned_rows)
        with (out_dir / "alignment_conflicts.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["primary_key", "field", "status", "observations_json"])
            w.writeheader()
            w.writerows(conflict_rows)
        (out_dir / "alignment_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        md = [
            "# 跨表主键对齐报告",
            "",
            f"- 参与表格：{', '.join(f'`{n}` (`{table_files[n]}`)' for n in table_names)}",
            f"- 对齐主键：`{key_cols}`；目标单位：`{target_unit or '原单位'}`",
            f"- 唯一主键数：`{len(aligned_rows)}`",
            f"- 字段状态：`match={status_counts['match']}` / `mismatch={status_counts['mismatch']}` / `partial_missing={status_counts['partial_missing']}`",
            f"- 冲突条目数：`{len(conflict_rows)}`（策略：绝不自动裁决，详见 `alignment_conflicts.csv`）",
        ]
        (out_dir / "alignment_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="多表主键对齐与跨表单位一致性核对")
    parser.add_argument("--table", action="append", required=True, help="格式 name=path，至少传 2 次")
    parser.add_argument("--key", required=True, help="逗号分隔的主键列名，如 sample_id")
    parser.add_argument("--value-cols", required=True, help="逗号分隔的对齐比对字段，如 conc")
    parser.add_argument("--unit-col", default=None, help="可选：单位列名")
    parser.add_argument("--target-unit", default=None, help="可选：目标统一单位，如 mg/L")
    parser.add_argument("--out-dir", required=True, help="输出目录")
    args = parser.parse_args(argv)

    specs: list[tuple[str, Path]] = []
    for item in args.table:
        if "=" not in item:
            parser.error("--table 参数格式必须为 name=path")
        n, p = item.split("=", 1)
        specs.append((n.strip(), Path(p.strip())))
    if len(specs) < 2:
        parser.error("至少需要 2 张表格")

    rep = align_tables(
        specs,
        key_cols=[c.strip() for c in args.key.split(",") if c.strip()],
        value_cols=[c.strip() for c in args.value_cols.split(",") if c.strip()],
        unit_col=args.unit_col,
        target_unit=args.target_unit,
        out_dir=Path(args.out_dir),
    )
    print(f"[align] keys={rep['unique_keys_total']} status={rep['field_status_counts']} conflicts={rep['conflict_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
