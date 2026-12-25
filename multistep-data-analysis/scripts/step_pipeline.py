"""阶段 2–5：多步骤确定性科研数据分析流水线（纯 Python 3 标准库）。

支持 CSV/TSV/TXT 与只读 SQLite 输入，依次执行：
1. clean      — 零静默删行清洗、缺失/哨兵/真值0分类、重复与主键冲突审计、IQR/MAD异常标记
2. sql        — 只读 SQLite 查询执行与写语句安全拦截
3. analyze    — 描述统计、相关矩阵、分组比较+前提检验、多重比较校正、OLS+VIF、列联表检验
4. visualize  — 数据驱动图表选型与矢量 SVG 渲染（同源标注 n 与误差定义）
5. report     — 程序化回填 Markdown 报告、数字溯源台账与 run_manifest.json

每一步均写入 step_ledger.jsonl，记录输入/规则/输出哈希、行数与失败状态。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import platform
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import stat_math
import step_ingest
import svg_charts

FORBIDDEN_SQL_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|truncate|attach|detach|vacuum|reindex|pragma\s+\w+\s*=)\b",
    re.IGNORECASE,
)
DEFAULT_SENTINELS = {
    "", "na", "n/a", "null", "none", "nan", "nd", "n.d.", "nr",
    "not detected", "未检出", "缺失", "-", "--", "?",
    "<lod", "<loq", "bdl", "blq", "-999", "-999.0", "-9999", "-9999.0", "99999", "99999.0",
}
_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_MISSING_GROUP_TOKENS = {"", "na", "n/a", "null", "none", "nan"}


def sha256_file(path: Path) -> str:
    return step_ingest.sha256_file(path)


def is_readonly_sql(sql: str) -> tuple[bool, str]:
    stripped = re.sub(r"--.*?$", "", sql, flags=re.MULTILINE)
    stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.DOTALL).strip()
    if not stripped:
        return False, "empty_sql"
    # 允许单条末尾分号，但拦截多语句拼接
    parts = [p.strip() for p in stripped.split(";") if p.strip()]
    if len(parts) != 1:
        return False, "multiple_statements_blocked"
    stmt = parts[0]
    first_word = stmt.split()[0].lower()
    if first_word not in {"select", "with", "explain"}:
        return False, f"non_readonly_keyword:{first_word}"
    if FORBIDDEN_SQL_RE.search(stmt):
        return False, "forbidden_write_or_ddl_keyword"
    return True, "ok"


def _fmt(val: Any, digits: int = 4) -> str:
    if val is None:
        return "NA"
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return "NA"
        if val == 0.0:
            return "0"
        if abs(val) >= 10000 or (0 < abs(val) < 0.001):
            return f"{val:.{digits}g}"
        return f"{val:.{digits}f}".rstrip("0").rstrip(".")
    return str(val)


def load_input_table(spec_input: dict[str, Any]) -> tuple[list[str], list[list[str]], dict[str, Any]]:
    path = Path(spec_input["path"])
    if not path.exists():
        raise FileNotFoundError(f"input_not_found:{path}")
    file_hash = sha256_file(path)
    expected = spec_input.get("expected_sha256")
    if expected and expected.lower() != file_hash.lower():
        raise ValueError(f"input_sha256_mismatch:expected={expected}:actual={file_hash}")

    kind = (spec_input.get("kind") or "auto").lower()
    ext = path.suffix.lower()
    if kind == "auto":
        kind = "sqlite" if ext in step_ingest.SQLITE_EXTS else "tabular"

    meta: dict[str, Any] = {"path": str(path), "kind": kind, "sha256": file_hash, "size_bytes": path.stat().st_size}
    if kind == "sqlite":
        table = spec_input.get("sqlite_table")
        conn = step_ingest.open_sqlite_readonly(path)
        try:
            tables = [
                r["name"] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            if not table:
                if not tables:
                    raise ValueError("sqlite_has_no_user_tables")
                table = tables[0]
            if table not in tables:
                raise ValueError(f"sqlite_table_not_found:{table}:available={tables}")
            safe = table.replace('"', '""')
            cols = [r["name"] for r in conn.execute(f'PRAGMA table_info("{safe}")').fetchall()]
            rows = [
                ["" if v is None else (f"<BLOB:{len(v)}B>" if isinstance(v, (bytes, bytearray)) else str(v)) for v in r]
                for r in conn.execute(f'SELECT * FROM "{safe}"').fetchall()
            ]
            meta["sqlite_table"] = table
            meta["available_tables"] = tables
            return cols, rows, meta
        finally:
            conn.close()

    raw = path.read_bytes()
    dec = step_ingest.decode_bytes(raw)
    enc_pref = spec_input.get("encoding") or "auto"
    if enc_pref != "auto":
        text = raw.decode(enc_pref)
        meta["encoding"] = enc_pref
    else:
        text = dec["text"]
        meta["encoding"] = dec["encoding"]
    delim_pref = spec_input.get("delimiter") or "auto"
    delim = step_ingest.sniff_delimiter(text, ext) if delim_pref == "auto" else delim_pref
    meta["delimiter"] = delim
    all_rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if not all_rows:
        return [], [], meta
    headers = [h.strip() for h in all_rows[0]]
    return headers, all_rows[1:], meta


def parse_clean_float(raw: str, sentinel_set: set[str], keep_zero: bool = True) -> tuple[float | None, str]:
    s = raw.strip()
    low = s.lower()
    if low in sentinel_set:
        if low in {"<lod", "<loq", "bdl", "blq"}:
            return None, f"below_detection:{s}"
        if low in {"nd", "n.d.", "not detected", "未检出"}:
            return None, f"not_detected:{s}"
        if s in {"-999", "-999.0", "-9999", "-9999.0", "99999", "99999.0"}:
            return None, f"sentinel_numeric:{s}"
        return None, "missing"
    if s.startswith(("<", ">", "≤", "≥")) and any(c.isdigit() for c in s):
        return None, f"censored:{s}"
    try:
        cand = s.replace(",", "") if _THOUSANDS_RE.match(s) else s
        val = float(cand)
        if not math.isfinite(val):
            return None, "non_finite"
        if val == 0.0:
            return (0.0, "true_zero") if keep_zero else (None, "zero_flagged")
        return val, "ok"
    except ValueError:
        return None, "non_numeric"


def step_clean(
    headers: list[str],
    raw_rows: list[list[str]],
    spec: dict[str, Any],
    out_dir: Path,
) -> tuple[list[str], list[dict[str, str]], dict[str, list[float | None]], dict[str, Any]]:
    t0 = time.perf_counter()
    inp_cfg = spec.get("input") or {}
    clean_cfg = spec.get("cleaning") or {}
    header_map = inp_cfg.get("header_mapping") or {}
    mapped_headers = [header_map.get(h, h) for h in headers]

    strip_ws = bool(clean_cfg.get("strip_whitespace", True))
    keep_zero = bool(clean_cfg.get("keep_zero_as_numeric", True))
    raw_sentinels = clean_cfg.get("sentinel_tokens")
    sentinel_set = {str(x).strip().lower() for x in raw_sentinels} if raw_sentinels is not None else set(DEFAULT_SENTINELS)

    # 识别数值列
    num_req = (spec.get("analysis") or {}).get("numeric_columns", "auto")
    ragged_count = 0
    norm_rows: list[dict[str, str]] = []
    seen_exact: dict[tuple[str, ...], int] = {}
    exact_dup_flags: list[bool] = []
    exact_dup_count = 0

    for idx, r in enumerate(raw_rows, start=1):
        if len(r) != len(mapped_headers):
            ragged_count += 1
        rec: dict[str, str] = {}
        vals_tuple: list[str] = []
        for ci, col in enumerate(mapped_headers):
            v = r[ci] if ci < len(r) else ""
            if strip_ws:
                v = v.strip()
            rec[col] = v
            vals_tuple.append(v)
        key = tuple(vals_tuple)
        if key in seen_exact:
            exact_dup_flags.append(True)
            exact_dup_count += 1
        else:
            seen_exact[key] = idx
            exact_dup_flags.append(False)
        norm_rows.append(rec)

    # 主键重复与冲突检查（默认仅标记不删行）
    pk_cols = [c for c in (clean_cfg.get("primary_key") or []) if c in mapped_headers]
    pk_groups: dict[tuple[str, ...], list[int]] = {}
    pk_dup_count = 0
    pk_conflict_groups = 0
    row_pk_flag: list[str] = [""] * len(norm_rows)
    if pk_cols:
        for i, rec in enumerate(norm_rows):
            k = tuple(rec[c].lower() for c in pk_cols)
            pk_groups.setdefault(k, []).append(i)
        for k, indices in pk_groups.items():
            if len(indices) > 1:
                pk_dup_count += len(indices) - 1
                payloads = {tuple(norm_rows[i][c] for c in mapped_headers if c not in pk_cols) for i in indices}
                is_conflict = len(payloads) > 1
                if is_conflict:
                    pk_conflict_groups += 1
                tag = "pk_conflict" if is_conflict else "pk_duplicate"
                for i in indices:
                    row_pk_flag[i] = tag

    # 判定数值列并解析
    numeric_cols: list[str] = []
    if isinstance(num_req, list) and num_req:
        numeric_cols = [c for c in num_req if c in mapped_headers]
    else:
        for col in mapped_headers:
            if not norm_rows:
                continue
            ok_cnt = 0
            text_cnt = 0
            for rec in norm_rows:
                v, status = parse_clean_float(rec[col], sentinel_set, keep_zero)
                if v is not None:
                    ok_cnt += 1
                elif status == "non_numeric":
                    text_cnt += 1
            if ok_cnt > 0 and text_cnt == 0:
                numeric_cols.append(col)

    parsed_numeric: dict[str, list[float | None]] = {}
    col_quality: dict[str, Any] = {}
    row_flags: list[list[str]] = [[] for _ in norm_rows]

    for i in range(len(norm_rows)):
        if exact_dup_flags[i]:
            row_flags[i].append("exact_duplicate")
        if row_pk_flag[i]:
            row_flags[i].append(row_pk_flag[i])

    for col in numeric_cols:
        series: list[float | None] = []
        status_counts: dict[str, int] = {}
        for i, rec in enumerate(norm_rows):
            v, st = parse_clean_float(rec[col], sentinel_set, keep_zero)
            series.append(v)
            cat = st.split(":", 1)[0]
            status_counts[cat] = status_counts.get(cat, 0) + 1
            if cat not in {"ok", "true_zero"}:
                row_flags[i].append(f"{col}:{cat}")
        parsed_numeric[col] = series
        valid_vals = sorted(x for x in series if x is not None)
        iqr_out = 0
        mad_out = 0
        iqr_lo = iqr_hi = None
        if valid_vals:
            q1 = stat_math.quantile_linear(valid_vals, 0.25)
            med = stat_math.quantile_linear(valid_vals, 0.5)
            q3 = stat_math.quantile_linear(valid_vals, 0.75)
            if q1 is not None and q3 is not None:
                iqr = q3 - q1
                iqr_lo, iqr_hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
                for i, x in enumerate(series):
                    if x is not None and (x < iqr_lo or x > iqr_hi):
                        iqr_out += 1
                        row_flags[i].append(f"{col}:iqr_outlier")
            if med is not None:
                mad = stat_math.quantile_linear(sorted(abs(x - med) for x in valid_vals), 0.5)
                if mad is not None and mad > 0.0:
                    for i, x in enumerate(series):
                        if x is not None and abs(0.6745 * (x - med) / mad) > 3.5:
                            mad_out += 1
                            row_flags[i].append(f"{col}:mad_outlier")
        col_quality[col] = {
            "status_counts": status_counts,
            "n_valid": len(valid_vals),
            "n_missing_or_non_numeric": len(series) - len(valid_vals),
            "iqr_lower": stat_math.safe_float(iqr_lo),
            "iqr_upper": stat_math.safe_float(iqr_hi),
            "iqr_outlier_count": iqr_out,
            "mad_outlier_count": mad_out,
        }

    # 写出 cleaned_data.csv（严格行守恒，保留所有行并附加 __qc_flags，不静默丢弃或填补）
    cleaned_csv = out_dir / "cleaned_data.csv"
    out_dir.mkdir(parents=True, exist_ok=True)
    with cleaned_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["__row_index_1based"] + mapped_headers + ["__qc_flags"])
        for i, rec in enumerate(norm_rows):
            row_vals = [str(i + 1)] + [rec[c] for c in mapped_headers] + [";".join(row_flags[i])]
            writer.writerow(row_vals)

    report = {
        "schema_version": "multistep-data-analysis/cleaning/v1",
        "header_mapping_applied": header_map,
        "input_row_count": len(raw_rows),
        "output_row_count": len(norm_rows),
        "rows_dropped_silently": 0,
        "row_conservation_ok": (len(raw_rows) == len(norm_rows)),
        "ragged_row_count": ragged_count,
        "exact_duplicate_row_count": exact_dup_count,
        "primary_key": pk_cols,
        "pk_duplicate_extra_rows": pk_dup_count,
        "pk_conflict_groups": pk_conflict_groups,
        "numeric_columns_detected": numeric_cols,
        "outlier_policy": "flag_and_keep",
        "never_impute_missing": True,
        "column_quality": col_quality,
        "cleaned_csv_path": str(cleaned_csv),
        "cleaned_csv_sha256": sha256_file(cleaned_csv),
        "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    (out_dir / "cleaning_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return mapped_headers, norm_rows, parsed_numeric, report


def step_sql_audit(spec: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    inp_cfg = spec.get("input") or {}
    queries = spec.get("sql_queries") or []
    db_path = Path(inp_cfg["path"])
    is_sqlite = (inp_cfg.get("kind") == "sqlite") or (db_path.suffix.lower() in step_ingest.SQLITE_EXTS)

    audit: dict[str, Any] = {
        "schema_version": "multistep-data-analysis/sql-audit/v1",
        "enabled": bool(is_sqlite and db_path.exists()),
        "database_path": str(db_path) if is_sqlite else None,
        "readonly_enforced": True,
        "query_results": [],
        "blocked_queries": [],
        "failed_queries": [],
    }
    if not audit["enabled"]:
        audit["duration_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        (out_dir / "sql_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        return audit

    conn = step_ingest.open_sqlite_readonly(db_path)
    try:
        tables = [
            r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        if not queries and tables:
            safe_t = tables[0].replace('"', '""')
            queries = [
                {"name": "default_row_count", "sql": f'SELECT COUNT(*) AS row_count FROM "{safe_t}"'},
                {"name": "default_head_preview", "sql": f'SELECT * FROM "{safe_t}" LIMIT 5'},
            ]
        for q in queries:
            qname = q.get("name") or "unnamed_query"
            sql = str(q.get("sql") or "")
            ok, reason = is_readonly_sql(sql)
            if not ok:
                audit["blocked_queries"].append({"name": qname, "sql": sql, "reason": reason})
                continue
            try:
                cur = conn.execute(sql)
                cols = [d[0] for d in (cur.description or [])]
                fetched = cur.fetchmany(500)
                rows = [[None if v is None else (f"<BLOB:{len(v)}B>" if isinstance(v, (bytes, bytearray)) else v) for v in r] for r in fetched]
                digest = hashlib.sha256(json.dumps({"columns": cols, "rows": rows}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
                audit["query_results"].append({
                    "name": qname,
                    "sql": sql,
                    "status": "ok",
                    "columns": cols,
                    "row_count_returned": len(rows),
                    "truncated_at_500": len(rows) == 500,
                    "result_sha256": digest,
                    "preview_rows": rows[:10],
                })
            except Exception as exc:
                audit["failed_queries"].append({
                    "name": qname, "sql": sql,
                    "error": f"{type(exc).__name__}:{exc}",
                })
    finally:
        conn.close()

    audit["duration_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    (out_dir / "sql_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    return audit


def step_analyze(
    headers: list[str],
    norm_rows: list[dict[str, str]],
    parsed_numeric: dict[str, list[float | None]],
    spec: dict[str, Any],
    out_dir: Path,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    cfg = spec.get("analysis") or {}
    alpha = float(cfg.get("alpha", 0.05))
    p_adj_method = str(cfg.get("p_adjust_method", "bh")).lower()
    max_corr = int(cfg.get("max_corr_columns", 12))
    num_cols = list(parsed_numeric.keys())

    # 1. 描述统计与正态性诊断
    descriptive: dict[str, Any] = {}
    normality: dict[str, Any] = {}
    for col in num_cols:
        vals = [x for x in parsed_numeric[col] if x is not None]
        d = stat_math.describe(vals)
        d["n_missing"] = len(norm_rows) - len(vals)
        descriptive[col] = d
        normality[col] = stat_math.normality_diagnostic(vals, alpha=alpha)

    # 2. 相关矩阵（仅选方差>0且不超过 max_corr 的列）
    corr_cols = [c for c in num_cols if (descriptive[c].get("n", 0) >= 3)][:max_corr]
    pearson_mat: list[list[float | None]] = []
    spearman_mat: list[list[float | None]] = []
    top_pairs: list[dict[str, Any]] = []
    for i, c1 in enumerate(corr_cols):
        prow: list[float | None] = []
        srow: list[float | None] = []
        for j, c2 in enumerate(corr_cols):
            if i == j:
                prow.append(1.0)
                srow.append(1.0)
            else:
                xs = [parsed_numeric[c1][r] if parsed_numeric[c1][r] is not None else float("nan") for r in range(len(norm_rows))]
                ys = [parsed_numeric[c2][r] if parsed_numeric[c2][r] is not None else float("nan") for r in range(len(norm_rows))]
                cp = stat_math.correlation_pair(xs, ys)
                prow.append(cp["pearson_r"])
                srow.append(cp["spearman_rho"])
                if j > i and cp["pearson_r"] is not None:
                    top_pairs.append({
                        "x": c1, "y": c2, "n": cp["n"],
                        "pearson_r": cp["pearson_r"], "pearson_p": cp["pearson_p"],
                        "spearman_rho": cp["spearman_rho"], "spearman_p": cp["spearman_p"],
                    })
        pearson_mat.append(prow)
        spearman_mat.append(srow)

    if top_pairs:
        adj_p = stat_math.adjust_pvalues([p["pearson_p"] for p in top_pairs], method=p_adj_method)
        for p, q in zip(top_pairs, adj_p):
            p["p_adjusted"] = q
            p["adjust_method"] = p_adj_method
        top_pairs.sort(key=lambda x: abs(x["pearson_r"] or 0.0), reverse=True)

    # 3. 分组比较 + 假设前提校验 + 多重比较校正
    group_col = cfg.get("group_column")
    group_comparisons: list[dict[str, Any]] = []
    if group_col and group_col in headers and norm_rows:
        g_indices: dict[str, list[int]] = {}
        for idx, rec in enumerate(norm_rows):
            gv = rec[group_col].strip()
            if gv.lower() in _MISSING_GROUP_TOKENS:
                continue
            g_indices.setdefault(gv, []).append(idx)
        g_names = sorted(g_indices.keys())
        if len(g_names) >= 2:
            raw_rec_ps: list[float | None] = []
            for col in num_cols:
                if col == group_col:
                    continue
                groups_vals = [
                    [parsed_numeric[col][idx] for idx in g_indices[gn] if parsed_numeric[col][idx] is not None]
                    for gn in g_names
                ]
                group_desc = {gn: stat_math.describe(gv) for gn, gv in zip(g_names, groups_vals)}
                group_norm = {gn: stat_math.normality_diagnostic(gv, alpha=alpha) for gn, gv in zip(g_names, groups_vals)}
                levene = stat_math.levene_brown_forsythe(groups_vals, alpha=alpha)
                all_normal = all(nr.get("normal_plausible") is True for nr in group_norm.values())
                eq_var = levene.get("equal_variance_plausible") is True

                if len(g_names) == 2:
                    tests = stat_math.two_sample_tests(groups_vals[0], groups_vals[1])
                    if "error" in tests:
                        rec_test, rec_p = "insufficient_data", None
                    elif all_normal and eq_var:
                        rec_test, rec_p = "student_t", tests["student_t"]["p_value"]
                    elif all_normal:
                        rec_test, rec_p = "welch_t", tests["welch_t"]["p_value"]
                    else:
                        rec_test, rec_p = "mann_whitney_u", tests["mann_whitney_u"]["p_value"]
                else:
                    tests = stat_math.multi_group_tests(groups_vals)
                    if "error" in tests:
                        rec_test, rec_p = "insufficient_data", None
                    elif all_normal and eq_var:
                        rec_test, rec_p = "anova", tests["anova"]["p_value"]
                    elif all_normal:
                        rec_test, rec_p = "welch_anova", tests["welch_anova"]["p_value"]
                    else:
                        rec_test, rec_p = "kruskal_wallis", tests["kruskal_wallis"]["p_value"]

                raw_rec_ps.append(rec_p)
                group_comparisons.append({
                    "metric": col,
                    "group_column": group_col,
                    "groups": g_names,
                    "group_descriptive": group_desc,
                    "assumptions": {
                        "normality_by_group": group_norm,
                        "all_groups_normal_plausible": all_normal,
                        "levene_brown_forsythe": levene,
                        "equal_variance_plausible": eq_var,
                    },
                    "tests": tests,
                    "recommended_test": rec_test,
                    "recommended_p_value": rec_p,
                })
            adj_gp = stat_math.adjust_pvalues(raw_rec_ps, method=p_adj_method)
            for item, q in zip(group_comparisons, adj_gp):
                item["recommended_p_adjusted"] = q
                item["adjust_method"] = p_adj_method

    # 4. 可选 OLS 回归（含 VIF）
    target_col = cfg.get("target_column")
    feature_cols = [c for c in (cfg.get("feature_columns") or []) if c in parsed_numeric and c != target_col]
    ols_result: dict[str, Any] | None = None
    if target_col and target_col in parsed_numeric:
        if not feature_cols:
            feature_cols = [c for c in num_cols if c != target_col][:8]
        y_vec = [x if x is not None else float("nan") for x in parsed_numeric[target_col]]
        x_specs = [(c, [x if x is not None else float("nan") for x in parsed_numeric[c]]) for c in feature_cols]
        ols_result = stat_math.ols_regression(y_vec, x_specs)
        ols_result["target"] = target_col
        ols_result["features"] = feature_cols

    # 5. 可选列联表检验
    cat_tests: list[dict[str, Any]] = []
    for pair in (cfg.get("categorical_pairs") or []):
        if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] in headers and pair[1] in headers:
            c1, c2 = pair[0], pair[1]
            r_levels = sorted({rec[c1] for rec in norm_rows if rec[c1] != ""})
            c_levels = sorted({rec[c2] for rec in norm_rows if rec[c2] != ""})
            if len(r_levels) >= 2 and len(c_levels) >= 2:
                r_idx = {k: i for i, k in enumerate(r_levels)}
                c_idx = {k: j for j, k in enumerate(c_levels)}
                mat = [[0] * len(c_levels) for _ in r_levels]
                for rec in norm_rows:
                    if rec[c1] in r_idx and rec[c2] in c_idx:
                        mat[r_idx[rec[c1]]][c_idx[rec[c2]]] += 1
                res = stat_math.contingency_test(mat)
                res.update({"var1": c1, "var2": c2, "row_levels": r_levels, "col_levels": c_levels})
                cat_tests.append(res)

    summary = {
        "schema_version": "multistep-data-analysis/stats/v1",
        "row_count": len(norm_rows),
        "alpha": alpha,
        "p_adjust_method": p_adj_method,
        "numeric_columns": num_cols,
        "descriptive": descriptive,
        "normality": normality,
        "correlations": {
            "columns": corr_cols,
            "pearson_matrix": pearson_mat,
            "spearman_matrix": spearman_mat,
            "top_pairs": top_pairs[:20],
        },
        "group_comparisons": group_comparisons,
        "ols_regression": ols_result,
        "contingency_tests": cat_tests,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    (out_dir / "stats_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def step_visualize(
    headers: list[str],
    norm_rows: list[dict[str, str]],
    parsed_numeric: dict[str, list[float | None]],
    stats: dict[str, Any],
    spec: dict[str, Any],
    out_dir: Path,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    viz_cfg = spec.get("visualization") or {}
    enabled = bool(viz_cfg.get("enabled", True))
    fig_dir = out_dir / "figures"
    generated: list[dict[str, Any]] = []
    recs: list[dict[str, Any]] = []

    if not enabled:
        res = {"enabled": False, "charts": [], "recommendations": [], "duration_ms": 0.0}
        (out_dir / "chart_recommendations.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return res

    def safe_slug(s: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("_")
        if not base or any(ord(ch) > 127 for ch in s):
            h = hashlib.sha1(s.encode("utf-8")).hexdigest()[:6]
            return f"{base or 'col'}_{h}"
        return base

    num_cols = list(parsed_numeric.keys())
    max_hist = int(viz_cfg.get("max_histograms", 4))
    for col in num_cols[:max_hist]:
        vals = [x for x in parsed_numeric[col] if x is not None]
        recs.append({"chart_type": "histogram", "variables": [col], "rationale": "展示单变量分布形态、偏度与离群点"})
        out_svg = fig_dir / f"hist_{safe_slug(col)}.svg"
        meta = svg_charts.render_histogram(vals, col, out_svg)
        meta["title"] = f"Distribution: {col}"
        generated.append(meta)

    group_col = (spec.get("analysis") or {}).get("group_column")
    if group_col and group_col in headers:
        max_box = int(viz_cfg.get("max_boxplots", 4))
        g_indices: dict[str, list[int]] = {}
        for i, rec in enumerate(norm_rows):
            gv = rec[group_col].strip()
            if gv.lower() not in _MISSING_GROUP_TOKENS:
                g_indices.setdefault(gv, []).append(i)
        g_names = sorted(g_indices.keys())
        if 2 <= len(g_names) <= 12:
            for col in [c for c in num_cols if c != group_col][:max_box]:
                groups = [(gn, [parsed_numeric[col][i] for i in g_indices[gn] if parsed_numeric[col][i] is not None]) for gn in g_names]
                recs.append({
                    "chart_type": "grouped_boxplot", "variables": [group_col, col],
                    "rationale": "保留中位数、IQR 与 1.5*IQR 须线及离群点，避免仅画均值柱状图掩盖分布",
                })
                out_svg = fig_dir / f"box_{safe_slug(col)}_by_{safe_slug(group_col)}.svg"
                meta = svg_charts.render_grouped_boxplot(groups, col, group_col, out_svg)
                meta["title"] = f"{col} by {group_col}"
                generated.append(meta)

    # 散点图（优先使用配置对，否则取相关性最强的前 2 对）
    scatter_pairs = list(viz_cfg.get("scatter_pairs") or [])
    if not scatter_pairs:
        target = (spec.get("analysis") or {}).get("target_column")
        top_pairs = (stats.get("correlations") or {}).get("top_pairs") or []
        if target and target in parsed_numeric:
            chosen = [p for p in top_pairs if target in (p["x"], p["y"])][:2]
            for p in chosen:
                x_c = p["y"] if p["x"] == target else p["x"]
                scatter_pairs.append([x_c, target])
        else:
            for p in top_pairs[:2]:
                scatter_pairs.append([p["x"], p["y"]])

    for pair in scatter_pairs:
        if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] in parsed_numeric and pair[1] in parsed_numeric:
            xc, yc = pair[0], pair[1]
            xs = [x if x is not None else float("nan") for x in parsed_numeric[xc]]
            ys = [x if x is not None else float("nan") for x in parsed_numeric[yc]]
            recs.append({"chart_type": "scatter_ols", "variables": [xc, yc], "rationale": "检查线性/非线性关系与杠杆点，附 Pearson r、Spearman rho 与 OLS 拟合线"})
            out_svg = fig_dir / f"scatter_{safe_slug(yc)}_vs_{safe_slug(xc)}.svg"
            meta = svg_charts.render_scatter_regression(xs, ys, xc, yc, out_svg)
            meta["title"] = f"{yc} vs {xc}"
            generated.append(meta)

    # 相关性热力图
    corr = stats.get("correlations") or {}
    if viz_cfg.get("heatmap", True) and len(corr.get("columns") or []) >= 2:
        recs.append({"chart_type": "correlation_heatmap", "variables": corr["columns"], "rationale": "全局查看数值变量线性共变与多重共线性风险"})
        out_svg = fig_dir / "correlation_heatmap.svg"
        meta = svg_charts.render_corr_heatmap(corr["columns"], corr["pearson_matrix"], out_svg, method_label="Pearson r")
        meta["title"] = "Correlation Heatmap"
        generated.append(meta)

    result = {
        "schema_version": "multistep-data-analysis/charts/v1",
        "enabled": True,
        "charts_generated": sum(1 for c in generated if not c.get("skipped")),
        "charts_skipped": sum(1 for c in generated if c.get("skipped")),
        "charts": generated,
        "recommendations": recs,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    (out_dir / "chart_recommendations.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def step_report(
    input_meta: dict[str, Any],
    cleaning: dict[str, Any],
    sql_audit: dict[str, Any],
    stats: dict[str, Any],
    charts: dict[str, Any],
    spec: dict[str, Any],
    out_dir: Path,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    title = (spec.get("output") or {}).get("report_title") or "科研多步骤数据分析报告"
    case_id = spec.get("case_id") or "unspecified"
    claims: list[dict[str, Any]] = []

    def add_claim(claim_id: str, value: Any, source: str) -> str:
        claims.append({"claim_id": claim_id, "value": value, "source": source})
        return _fmt(value)

    lines: list[str] = [
        f"# {title}",
        "",
        f"- **case_id**: `{case_id}`",
        f"- **输入文件**: `{input_meta.get('path')}` (`kind={input_meta.get('kind')}`, `sha256={input_meta.get('sha256')}`)",
    ]
    if input_meta.get("sqlite_table"):
        lines.append(f"- **SQLite 目标表**: `{input_meta.get('sqlite_table')}`")
    lines.extend([
        f"- **输入行数**: {add_claim('input_row_count', cleaning['input_row_count'], 'cleaning_report.json:input_row_count')}",
        f"- **清洗输出行数**: {add_claim('output_row_count', cleaning['output_row_count'], 'cleaning_report.json:output_row_count')}（静默丢弃行数：`{cleaning['rows_dropped_silently']}`，行守恒：`{cleaning['row_conservation_ok']}`）",
        f"- **整行完全重复行数**: {add_claim('exact_duplicate_row_count', cleaning['exact_duplicate_row_count'], 'cleaning_report.json:exact_duplicate_row_count')}",
        f"- **列数错位行数（ragged）**: {add_claim('ragged_row_count', cleaning['ragged_row_count'], 'cleaning_report.json:ragged_row_count')}",
        "",
        "## 1. 数据清洗与异常审计摘要",
        "",
        "| 列名 | 有效样本 n | 缺失/非数值 | IQR 下界 | IQR 上界 | IQR 异常数 | MAD 异常数 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    for col, cq in cleaning.get("column_quality", {}).items():
        lines.append(
            f"| `{col}` | {add_claim(f'clean_n_{col}', cq['n_valid'], f'cleaning_report.json:column_quality.{col}.n_valid')} "
            f"| {cq['n_missing_or_non_numeric']} | {_fmt(cq['iqr_lower'])} | {_fmt(cq['iqr_upper'])} "
            f"| {cq['iqr_outlier_count']} | {cq['mad_outlier_count']} |"
        )
    lines.extend([
        "",
        "> 策略说明：严格零填补（`never_impute_missing=true`），异常值默认仅标记不删行（`outlier_policy=flag_and_keep`），保留全部原始值供复核。",
        "",
        "## 2. 描述统计",
        "",
        "| 变量 | n | 缺失 | Mean | SD | Median | Q1 | Q3 | Min | Max | Skewness |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for col, d in stats.get("descriptive", {}).items():
        lines.append(
            f"| `{col}` | {d['n']} | {d['n_missing']} "
            f"| {add_claim(f'mean_{col}', d['mean'], f'stats_summary.json:descriptive.{col}.mean')} "
            f"| {add_claim(f'sd_{col}', d['sd'], f'stats_summary.json:descriptive.{col}.sd')} "
            f"| {add_claim(f'median_{col}', d['median'], f'stats_summary.json:descriptive.{col}.median')} "
            f"| {_fmt(d['q1'])} | {_fmt(d['q3'])} | {_fmt(d['min'])} | {_fmt(d['max'])} | {_fmt(d['skewness'])} |"
        )

    if stats.get("group_comparisons"):
        lines.extend([
            "",
            f"## 3. 分组比较与假设前提校验（多重比较校正：`{stats.get('p_adjust_method')}`）",
            "",
            "| 指标 | 分组列 | 全组正态 | 方差齐性(Levene) | 推荐方法 | 原始 p 值 | 校正后 p 值 |",
            "|---|---|---|---|---|---:|---:|",
        ])
        for g in stats["group_comparisons"]:
            ass = g["assumptions"]
            lines.append(
                f"| `{g['metric']}` | `{g['group_column']}` | {ass['all_groups_normal_plausible']} "
                f"| {ass['equal_variance_plausible']} | `{g['recommended_test']}` "
                f"| {_fmt(g['recommended_p_value'])} | {_fmt(g['recommended_p_adjusted'])} |"
            )

    if stats.get("correlations", {}).get("top_pairs"):
        lines.extend([
            "",
            "## 4. 强相关变量对（Top 10）",
            "",
            "| X | Y | n | Pearson r | Spearman rho | p (校正) |",
            "|---|---|---:|---:|---:|---:|",
        ])
        for p in stats["correlations"]["top_pairs"][:10]:
            lines.append(
                f"| `{p['x']}` | `{p['y']}` | {p['n']} | {_fmt(p['pearson_r'])} | {_fmt(p['spearman_rho'])} | {_fmt(p['p_adjusted'])} |"
            )

    ols = stats.get("ols_regression")
    if ols:
        lines.extend(["", "## 5. 线性回归（OLS）"])
        if ols.get("error"):
            lines.append(f"\n- OLS 未执行或受阻：`{ols['error']}`（`n={ols.get('n')}`, `predictors={ols.get('predictors')}`）。")
        else:
            lines.extend([
                "",
                f"- 目标变量：`{ols['target']}`；自变量数：`{ols['predictors']}`；完整样本 `n={ols['n']}`",
                f"- `R^2={add_claim('ols_r2', ols['r_squared'], 'stats_summary.json:ols_regression.r_squared')}`，"
                f"`adj_R^2={_fmt(ols['adj_r_squared'])}`、`RMSE={_fmt(ols['rmse'])}`、`MAE={_fmt(ols['mae'])}`",
                f"- 警告：`{ols.get('warnings') or []}`",
                "",
                "| 项 | Coef | SE | t | p | VIF |",
                "|---|---:|---:|---:|---:|---:|",
            ])
            vifs = ols.get("vif") or {}
            for c in ols.get("coefficients", []):
                lines.append(
                    f"| `{c['term']}` | {_fmt(c['coef'])} | {_fmt(c['se'])} | {_fmt(c['t_stat'])} | {_fmt(c['p_value'])} | {_fmt(vifs.get(c['term']))} |"
                )

    if sql_audit.get("enabled"):
        lines.extend([
            "",
            "## 6. SQLite 只读查询审计",
            "",
            f"- 成功执行查询数：`{len(sql_audit.get('query_results', []))}`；拦截非只读查询数：`{len(sql_audit.get('blocked_queries', []))}`；失败查询数：`{len(sql_audit.get('failed_queries', []))}`",
        ])
        for qr in sql_audit.get("query_results", []):
            lines.append(f"- `{qr['name']}`: 返回 {qr['row_count_returned']} 行（`sha256={qr['result_sha256'][:16]}...`）")
        for bq in sql_audit.get("blocked_queries", []):
            lines.append(f"- [已拦截] `{bq['name']}`: `{bq['reason']}`")

    lines.extend([
        "",
        "## 7. 图表清单与选型说明",
        "",
        f"- 已生成矢量 SVG 图表：`{charts.get('charts_generated', 0)}` 张；跳过：`{charts.get('charts_skipped', 0)}` 张。",
    ])
    for ch in charts.get("charts", []):
        if not ch.get("skipped"):
            lines.append(f"- `{Path(ch['path']).name}`（`{ch['chart_type']}`, `n={ch.get('n', ch.get('k'))}`）")

    lines.extend([
        "",
        "## 8. 复现与限制说明",
        "",
        "- 本文档全部关键数字均直接由 `cleaning_report.json`、`stats_summary.json`、`sql_audit.json` 程序化回填，溯源台账见 `report_claims_index.json`。",
        "- 统计推断均同时保留参数/非参数结果与检验前提诊断，请结合具体实验设计与独立性假设解读，勿将相关性误读为因果关系。",
    ])

    report_md_path = out_dir / "analysis_report.md"
    report_md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    claims_path = out_dir / "report_claims_index.json"
    claims_path.write_text(json.dumps({"claims": claims}, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "report_md_path": str(report_md_path),
        "report_md_sha256": sha256_file(report_md_path),
        "claims_index_path": str(claims_path),
        "claims_count": len(claims),
        "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


def run_pipeline(spec_path: Path, out_dir_override: Path | None = None, input_override: Path | None = None) -> dict[str, Any]:
    t_all = time.perf_counter()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    if input_override is not None:
        spec.setdefault("input", {})["path"] = str(input_override)
    out_dir = out_dir_override if out_dir_override is not None else Path((spec.get("output") or {}).get("dir") or "./out")
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = out_dir / "step_ledger.jsonl"

    # 重跑前重置同目录 ledger（若需断点追加可由上层控制）
    if ledger_path.exists():
        ledger_path.unlink()

    # Step 1: Load
    t0 = time.perf_counter()
    headers, raw_rows, input_meta = load_input_table(spec["input"])
    step_ingest.append_step_ledger(ledger_path, {
        "step_id": "step_01_load_input",
        "status": "completed",
        "inputs": [{"path": input_meta["path"], "sha256": input_meta["sha256"]}],
        "outputs": [],
        "row_count": len(raw_rows),
        "column_count": len(headers),
        "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
    })

    # Step 2: Clean
    mapped_headers, norm_rows, parsed_numeric, cleaning = step_clean(headers, raw_rows, spec, out_dir)
    step_ingest.append_step_ledger(ledger_path, {
        "step_id": "step_02_clean_and_audit",
        "status": "completed",
        "inputs": [{"path": input_meta["path"], "sha256": input_meta["sha256"]}],
        "outputs": [
            {"path": cleaning["cleaned_csv_path"], "sha256": cleaning["cleaned_csv_sha256"]},
            {"path": str(out_dir / "cleaning_report.json"), "sha256": sha256_file(out_dir / "cleaning_report.json")},
        ],
        "row_count_in": cleaning["input_row_count"],
        "row_count_out": cleaning["output_row_count"],
        "duration_ms": cleaning["duration_ms"],
    })

    # Step 3: SQL Audit
    sql_audit = step_sql_audit(spec, out_dir)
    step_ingest.append_step_ledger(ledger_path, {
        "step_id": "step_03_sql_readonly_audit",
        "status": "completed" if not sql_audit["failed_queries"] else "partial",
        "enabled": sql_audit["enabled"],
        "outputs": [{"path": str(out_dir / "sql_audit.json"), "sha256": sha256_file(out_dir / "sql_audit.json")}],
        "blocked_count": len(sql_audit["blocked_queries"]),
        "failed_count": len(sql_audit["failed_queries"]),
        "duration_ms": sql_audit["duration_ms"],
    })

    # Step 4: Statistical Analysis
    stats = step_analyze(mapped_headers, norm_rows, parsed_numeric, spec, out_dir)
    step_ingest.append_step_ledger(ledger_path, {
        "step_id": "step_04_statistical_analysis",
        "status": "completed",
        "outputs": [{"path": str(out_dir / "stats_summary.json"), "sha256": sha256_file(out_dir / "stats_summary.json")}],
        "numeric_columns": len(stats["numeric_columns"]),
        "group_comparisons": len(stats["group_comparisons"]),
        "duration_ms": stats["duration_ms"],
    })

    # Step 5: Visualization
    charts = step_visualize(mapped_headers, norm_rows, parsed_numeric, stats, spec, out_dir)
    step_ingest.append_step_ledger(ledger_path, {
        "step_id": "step_05_visualize",
        "status": "completed",
        "outputs": [{"path": str(out_dir / "chart_recommendations.json"), "sha256": sha256_file(out_dir / "chart_recommendations.json")}],
        "charts_generated": charts.get("charts_generated", 0),
        "duration_ms": charts["duration_ms"],
    })

    # Step 6: Report
    rep = step_report(input_meta, cleaning, sql_audit, stats, charts, spec, out_dir)
    step_ingest.append_step_ledger(ledger_path, {
        "step_id": "step_06_generate_report",
        "status": "completed",
        "outputs": [
            {"path": rep["report_md_path"], "sha256": rep["report_md_sha256"]},
            {"path": rep["claims_index_path"], "sha256": sha256_file(Path(rep["claims_index_path"]))},
        ],
        "claims_count": rep["claims_count"],
        "duration_ms": rep["duration_ms"],
    })

    # 保存生效配置与运行清单
    spec_applied_path = out_dir / "pipeline_spec_applied.json"
    spec_applied_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    output_hashes: dict[str, str] = {}
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name != "run_manifest.json" and p.name != "verification_report.json" and p.name != "result.json":
            output_hashes[p.relative_to(out_dir).as_posix()] = sha256_file(p)

    manifest = {
        "schema_version": "multistep-data-analysis/manifest/v1",
        "case_id": spec.get("case_id"),
        "seed": spec.get("seed", 0),
        "python_version": platform.python_version(),
        "input": input_meta,
        "output_hashes": output_hashes,
        "replay_command": f'python3 "{Path(__file__).name}" --spec "{spec_applied_path}" --out-dir "{out_dir}"',
        "total_duration_ms": round((time.perf_counter() - t_all) * 1000, 2),
    }
    (out_dir / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="科研多步骤数据分析执行引擎")
    parser.add_argument("--spec", required=True, help="声明式 pipeline_spec.json 路径")
    parser.add_argument("--out-dir", default=None, help="覆盖输出目录")
    parser.add_argument("--input", default=None, help="可选：覆盖输入文件路径")
    args = parser.parse_args(argv)

    manifest = run_pipeline(
        Path(args.spec),
        out_dir_override=Path(args.out_dir) if args.out_dir else None,
        input_override=Path(args.input) if args.input else None,
    )
    print(json.dumps({
        "status": "ok",
        "case_id": manifest.get("case_id"),
        "artifacts": len(manifest.get("output_hashes", {})),
        "duration_ms": manifest.get("total_duration_ms"),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
