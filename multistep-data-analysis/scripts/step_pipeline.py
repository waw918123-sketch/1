"""阶段 2–6：多步骤确定性科研数据分析流水线 v3（纯 Python 3 标准库核心）。

v3 核心升级：
- --auto 定位为快速启动与草稿生成：结合 task.md 语义短语提取（严禁裸词误触发或盲猜目标列）
- OLS 完整诊断：95% CI、残差正态性（Shapiro；n>5000 切偏峰）、Breusch-Pagan 异方差、
  VIF 共线性、分类自变量 one-hot 编码、ols_residuals.csv 与双子图残差诊断图
- 敏感性分析：对含异常值的主组间比较与 OLS 自动重算剔除异常值前/后对照
- 配对检验（Paired t / Wilcoxon signed-rank，含 Cohen's dz 与 rank-biserial 相关）
- 报告内嵌“数字溯源表”（JSON Path -> 数值 -> 报告正文），由 verify_pipeline.py 硬对账
- 断点续跑：支持 --from-stage <load|clean|sql|analyze|visualize|report>，每步记录 resume_command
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

STAGES = ("load", "clean", "sql", "analyze", "visualize", "report")
FORBIDDEN_SQL_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|truncate|attach|detach|vacuum|reindex|pragma\s+\w+\s*=)\b",
    re.IGNORECASE,
)
DEFAULT_SENTINELS = {
    "", "na", "n/a", "null", "none", "nan", "nd", "n.d.", "nr",
    "not detected", "未检出", "缺失", "-", "--", "?",
    "<lod", "<loq", "bdl", "blq", "-999", "-9999", "99999",
}


def sha256_file(path: Path) -> str:
    return step_ingest.sha256_file(path)


def is_readonly_sql(sql: str) -> tuple[bool, str]:
    stripped = re.sub(r"--.*?$", "", sql, flags=re.MULTILINE)
    stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.DOTALL).strip()
    if not stripped:
        return False, "empty_sql"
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
                ["" if v is None else str(v) for v in r]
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
    meta["bom_detected"] = dec.get("bom_detected")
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
        if s in {"-999", "-9999", "99999"}:
            return None, f"sentinel_numeric:{s}"
        return None, "missing"
    if s.startswith(("<", ">", "≤", "≥")) and any(c.isdigit() for c in s):
        return None, f"censored:{s}"
    try:
        cand = s.replace(",", "") if ("," in s and s.count(".") <= 1 and len(s.split(",")[-1]) == 3) else s
        val = float(cand)
        if not math.isfinite(val):
            return None, "non_finite"
        if val == 0.0:
            return (0.0, "true_zero") if keep_zero else (None, "zero_flagged")
        return val, "ok"
    except ValueError:
        return None, "non_numeric"


def build_auto_spec(inspection: dict[str, Any], out_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """生成待核对的 pipeline_spec 草稿：严格结合 task.md 短语约束，不靠裸词误触发，不盲猜目标列。"""
    files = inspection.get("files") or []
    tabular_files = [f for f in files if f.get("kind") == "tabular"]
    sqlite_files = [f for f in files if f.get("kind") == "sqlite"]

    multi_table_entries: list[dict[str, Any]] = []
    for tf in tabular_files:
        multi_table_entries.append({
            "source_kind": "tabular",
            "name": tf.get("rel_path") or tf.get("name"),
            "path": tf.get("path"),
            "sha256": tf.get("sha256"),
            "encoding": tf.get("encoding"),
            "row_count": tf.get("row_count", 0),
            "column_count": len(tf.get("headers") or []),
            "inferred_roles": tf.get("inferred_roles") or {},
            "warnings": tf.get("warnings") or [],
        })
    for sf in sqlite_files:
        for tbl in sf.get("tables") or []:
            multi_table_entries.append({
                "source_kind": "sqlite",
                "database": sf.get("rel_path") or sf.get("name"),
                "path": sf.get("path"),
                "sha256": sf.get("sha256"),
                "table": tbl.get("name"),
                "row_count": tbl.get("row_count", 0),
                "column_count": len(tbl.get("headers") or []),
                "foreign_keys": tbl.get("foreign_keys") or [],
                "inferred_roles": tbl.get("inferred_roles") or {},
            })

    best_choice: dict[str, Any] | None = None
    best_score = (-1, -1, -1)
    for tf in tabular_files:
        roles = tf.get("inferred_roles") or {}
        n_num = len(roles.get("numeric_columns") or [])
        score = (1 if n_num > 0 else 0, int(tf.get("row_count", 0)), n_num)
        if score > best_score:
            best_score = score
            best_choice = {
                "kind": "tabular", "path": tf["path"], "sha256": tf.get("sha256"),
                "sqlite_table": None, "headers": tf.get("headers") or [],
                "roles": roles, "name": tf.get("name"),
            }
    for sf in sqlite_files:
        rec_t = sf.get("recommended_primary_table")
        for tbl in sf.get("tables") or []:
            if rec_t and tbl["name"] != rec_t and best_choice is not None:
                continue
            roles = tbl.get("inferred_roles") or {}
            n_num = len(roles.get("numeric_columns") or [])
            is_rec = 1 if tbl["name"] == rec_t else 0
            # 当 CSV 与 SQLite 同规模并存时，优先 SQLite 以覆盖只读 SQL 审计
            score = (1 if n_num > 0 else 0, int(tbl.get("row_count", 0)), n_num + is_rec)
            if score > best_score:
                best_score = score
                best_choice = {
                    "kind": "sqlite", "path": sf["path"], "sha256": sf.get("sha256"),
                    "sqlite_table": tbl["name"], "headers": tbl.get("headers") or [],
                    "roles": roles, "name": f"{sf.get('name')}::{tbl['name']}",
                }

    if best_choice is None:
        raise ValueError("no_supported_tabular_or_sqlite_input_found")

    headers = best_choice["headers"]
    roles = best_choice["roles"] or {}
    task_text = ""
    task_path_str = (inspection.get("task_md") or {}).get("path")
    if task_path_str and Path(task_path_str).exists():
        task_text = Path(task_path_str).read_text(encoding="utf-8", errors="replace")
    task_hints = step_ingest.parse_task_constraints(task_text, headers)

    pk_cols = roles.get("identifiers") or []
    num_cols = roles.get("numeric_columns") or []
    cat_pairs = roles.get("categorical_pairs") or []

    # 严格优先级：task.md 明确短语 > 明确列名语义（绝不盲猜最后一列）
    draft_warnings: list[str] = []
    if task_hints.get("group_column"):
        group_col = task_hints["group_column"]
    elif roles.get("group_column"):
        group_col = roles["group_column"]
    else:
        group_col = None

    if task_hints.get("target_column"):
        target_col = task_hints["target_column"]
        target_src = "task_md_explicit"
    elif roles.get("target_column"):
        target_col = roles["target_column"]
        target_src = "column_name_hint_needs_review"
        draft_warnings.append(f"ols_target_from_column_name_hint:{target_col}")
    else:
        target_col = None
        target_src = "unspecified_skipped"
        draft_warnings.append("target_column_unspecified_in_task_skipped_auto_ols")

    feat_cols = [c for c in num_cols if c != target_col][:12] if target_col else []
    paired_cols = task_hints.get("paired_columns") or []

    sql_queries: list[dict[str, str]] = list(task_hints.get("explicit_sql_queries") or [])
    if best_choice["kind"] == "sqlite":
        sf = next((x for x in sqlite_files if x["path"] == best_choice["path"]), None)
        if sf:
            for tbl in sf.get("tables") or []:
                tname = tbl["name"]
                safe_t = tname.replace('"', '""')
                sql_queries.append({"name": f"count_{tname}", "sql": f'SELECT COUNT(*) AS row_count FROM "{safe_t}"'})
                sql_queries.append({"name": f"sample_{tname}", "sql": f'SELECT * FROM "{safe_t}" LIMIT 5'})
                t_roles = tbl.get("inferred_roles") or {}
                t_grp = t_roles.get("group_column")
                t_nums = t_roles.get("numeric_columns") or []
                if t_grp and t_nums:
                    safe_g, safe_n = t_grp.replace('"', '""'), t_nums[0].replace('"', '""')
                    sql_queries.append({
                        "name": f"group_stats_{tname}",
                        "sql": (
                            f'SELECT "{safe_g}" AS grp, COUNT(*) AS n, '
                            f'ROUND(AVG("{safe_n}"), 4) AS mean_val, '
                            f'MIN("{safe_n}") AS min_val, MAX("{safe_n}") AS max_val '
                            f'FROM "{safe_t}" GROUP BY "{safe_g}" ORDER BY "{safe_g}"'
                        ),
                    })

    case_id = (inspection.get("case") or {}).get("case_id") or "auto_case"
    spec = {
        "schema_version": "multistep-data-analysis/spec/v3",
        "case_id": case_id,
        "seed": 0,
        "mode": "auto_draft_review_required",
        "draft_warnings": draft_warnings,
        "task_constraints_detected": task_hints,
        "input": {
            "path": best_choice["path"],
            "kind": best_choice["kind"],
            "sqlite_table": best_choice["sqlite_table"],
            "encoding": "auto",
            "delimiter": "auto",
            "expected_sha256": best_choice["sha256"],
            "header_mapping": {},
        },
        "cleaning": {
            "strip_whitespace": True,
            "keep_zero_as_numeric": True,
            "primary_key": pk_cols[:1],
            "outlier_methods": ["iqr", "mad"],
            "outlier_policy": "flag_and_keep",
            "never_impute_missing": True,
        },
        "sql_queries": sql_queries,
        "analysis": {
            "numeric_columns": num_cols if num_cols else "auto",
            "group_column": group_col,
            "target_column": target_col,
            "target_source": target_src,
            "feature_columns": feat_cols,
            "categorical_features": [],
            "paired_columns": paired_cols,
            "categorical_pairs": cat_pairs,
            "alpha": 0.05,
            "p_adjust_method": "bh",
            "max_corr_columns": 15,
        },
        "visualization": {
            "enabled": True,
            "backend": "auto",
            "max_histograms": 4,
            "max_boxplots": 4,
            "scatter_pairs": [],
            "heatmap": True,
            "ols_diagnostics": True,
            "error_bar": "sd",
        },
        "output": {
            "dir": str(out_dir),
            "report_title": f"科研多步骤数据分析报告（{best_choice['name']}）",
        },
        "inferred_roles": roles,
    }
    multi_summary = {
        "schema_version": "multistep-data-analysis/multi-table/v3",
        "selected_primary": {
            "kind": best_choice["kind"],
            "path": best_choice["path"],
            "sqlite_table": best_choice["sqlite_table"],
        },
        "total_sources": len(multi_table_entries),
        "sources": multi_table_entries,
        "sqlite_views": [
            {"database": sf.get("name"), "views": [v["name"] for v in sf.get("views") or []]}
            for sf in sqlite_files if sf.get("views")
        ],
    }
    return spec, multi_summary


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

    num_req = (spec.get("analysis") or {}).get("numeric_columns", "auto")
    if isinstance(num_req, list) and num_req:
        numeric_cols = [c for c in num_req if c in mapped_headers]
    else:
        roles = step_ingest.infer_column_roles(mapped_headers, [[rec[c] for c in mapped_headers] for rec in norm_rows], sentinel_set)
        numeric_cols = list(roles.get("numeric_columns") or [])
        spec.setdefault("inferred_roles", roles)
        if not (spec.get("analysis") or {}).get("group_column") and roles.get("group_column"):
            spec.setdefault("analysis", {})["group_column"] = roles["group_column"]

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

    cleaned_csv = out_dir / "cleaned_data.csv"
    out_dir.mkdir(parents=True, exist_ok=True)
    with cleaned_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["__row_index_1based"] + mapped_headers + ["__qc_flags"])
        for i, rec in enumerate(norm_rows):
            writer.writerow([str(i + 1)] + [rec[c] for c in mapped_headers] + [";".join(row_flags[i])])

    report = {
        "schema_version": "multistep-data-analysis/cleaning/v3",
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
        "inferred_roles": spec.get("inferred_roles") or {},
        "outlier_policy": "flag_and_keep",
        "never_impute_missing": True,
        "column_quality": col_quality,
        "cleaned_csv_path": str(cleaned_csv),
        "cleaned_csv_sha256": sha256_file(cleaned_csv),
        "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    (out_dir / "cleaning_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return mapped_headers, norm_rows, parsed_numeric, report


def _reload_cleaned_state(spec: dict[str, Any], out_dir: Path) -> tuple[list[str], list[dict[str, str]], dict[str, list[float | None]], dict[str, Any]]:
    """供 --from-stage 断点续跑复用已落盘的 cleaned_data.csv 与 cleaning_report.json。"""
    cleaning = json.loads((out_dir / "cleaning_report.json").read_text(encoding="utf-8"))
    cleaned_csv = out_dir / "cleaned_data.csv"
    with cleaned_csv.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    if not rows:
        return [], [], {}, cleaning
    full_headers = rows[0]
    mapped_headers = [h for h in full_headers if h not in ("__row_index_1based", "__qc_flags")]
    idx_map = {h: i for i, h in enumerate(full_headers)}
    norm_rows = [{h: (r[idx_map[h]] if idx_map[h] < len(r) else "") for h in mapped_headers} for r in rows[1:]]
    raw_sentinels = (spec.get("cleaning") or {}).get("sentinel_tokens")
    sent_set = {str(x).strip().lower() for x in raw_sentinels} if raw_sentinels is not None else set(DEFAULT_SENTINELS)
    keep_zero = bool((spec.get("cleaning") or {}).get("keep_zero_as_numeric", True))
    parsed_numeric: dict[str, list[float | None]] = {}
    for col in cleaning.get("numeric_columns_detected") or []:
        if col in mapped_headers:
            parsed_numeric[col] = [parse_clean_float(rec[col], sent_set, keep_zero)[0] for rec in norm_rows]
    return mapped_headers, norm_rows, parsed_numeric, cleaning


def step_sql_audit(spec: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    inp_cfg = spec.get("input") or {}
    queries = list(spec.get("sql_queries") or [])
    db_path = Path(inp_cfg["path"])
    is_sqlite = (inp_cfg.get("kind") == "sqlite") or (db_path.suffix.lower() in step_ingest.SQLITE_EXTS)

    audit: dict[str, Any] = {
        "schema_version": "multistep-data-analysis/sql-audit/v3",
        "enabled": bool(is_sqlite and db_path.exists()),
        "database_path": str(db_path) if is_sqlite else None,
        "readonly_enforced": True,
        "tables_summary": [],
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
        for t in tables:
            safe_t = t.replace('"', '""')
            col_rows = conn.execute(f'PRAGMA table_info("{safe_t}")').fetchall()
            cnt = int(conn.execute(f'SELECT COUNT(*) FROM "{safe_t}"').fetchone()[0])
            audit["tables_summary"].append({
                "table": t,
                "row_count": cnt,
                "columns": [{"name": c["name"], "type": c["type"], "pk": int(c["pk"])} for c in col_rows],
            })
        if not queries and tables:
            for t in tables:
                safe_t = t.replace('"', '""')
                queries.append({"name": f"count_{t}", "sql": f'SELECT COUNT(*) AS row_count FROM "{safe_t}"'})
                queries.append({"name": f"sample_{t}", "sql": f'SELECT * FROM "{safe_t}" LIMIT 5'})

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
                rows = [[None if v is None else v for v in r] for r in fetched]
                digest = hashlib.sha256(
                    json.dumps({"columns": cols, "rows": rows}, ensure_ascii=False, sort_keys=True).encode("utf-8")
                ).hexdigest()
                audit["query_results"].append({
                    "name": qname, "sql": sql, "status": "ok", "columns": cols,
                    "row_count_returned": len(rows), "truncated_at_500": len(rows) == 500,
                    "result_sha256": digest, "preview_rows": rows[:10],
                })
            except Exception as exc:
                audit["failed_queries"].append({"name": qname, "sql": sql, "error": f"{type(exc).__name__}:{exc}"})
    finally:
        conn.close()

    audit["duration_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    (out_dir / "sql_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    return audit


def _encode_onehot_features(
    headers: list[str],
    norm_rows: list[dict[str, str]],
    cat_cols: list[str],
) -> tuple[list[tuple[str, list[float]]], list[dict[str, Any]]]:
    """分类自变量 one-hot 编码（drop_first=True 防完全共线），返回特征列与参考水平映射。"""
    encoded: list[tuple[str, list[float]]] = []
    meta: list[dict[str, Any]] = []
    for c in cat_cols:
        if c not in headers:
            continue
        levels = sorted({r[c].strip() for r in norm_rows if r[c].strip() != ""})
        if len(levels) < 2 or len(levels) > 15:
            continue
        ref = levels[0]
        dummies = levels[1:]
        for lv in dummies:
            col_vec = [
                (1.0 if r[c].strip() == lv else (0.0 if r[c].strip() != "" else float("nan")))
                for r in norm_rows
            ]
            encoded.append((f"{c}={lv}", col_vec))
        meta.append({"column": c, "reference_level": ref, "dummy_levels": dummies})
    return encoded, meta


def _iqr_bounds(vals: list[float]) -> tuple[float | None, float | None]:
    sv = sorted(vals)
    if len(sv) < 4:
        return None, None
    q1 = stat_math.quantile_linear(sv, 0.25)
    q3 = stat_math.quantile_linear(sv, 0.75)
    if q1 is None or q3 is None:
        return None, None
    iqr = q3 - q1
    return q1 - 1.5 * iqr, q3 + 1.5 * iqr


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
    max_corr = int(cfg.get("max_corr_columns", 15))
    num_cols = list(parsed_numeric.keys())

    # 1. 描述统计与正态性（n<=5000 Shapiro；n>5000 偏度/峰度判据）
    descriptive: dict[str, Any] = {}
    normality: dict[str, Any] = {}
    for col in num_cols:
        vals = [x for x in parsed_numeric[col] if x is not None]
        d = stat_math.describe(vals)
        d["n_missing"] = len(norm_rows) - len(vals)
        descriptive[col] = d
        normality[col] = stat_math.normality_diagnostic(vals, alpha=alpha)

    # 2. 相关矩阵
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

    # 3. 分组比较（同步参数+非参数+前提检验+效应量+BH/Holm）
    group_col = cfg.get("group_column")
    group_comparisons: list[dict[str, Any]] = []
    g_indices: dict[str, list[int]] = {}
    g_names: list[str] = []
    if group_col and group_col in headers and norm_rows:
        for idx, rec in enumerate(norm_rows):
            gv = rec[group_col].strip()
            if gv != "":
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

    # 4. 配对样本检验（Paired t + Wilcoxon signed-rank，仅在配置或 task.md 显式指定时执行）
    paired_results: list[dict[str, Any]] = []
    for pair in (cfg.get("paired_columns") or []):
        if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] in parsed_numeric and pair[1] in parsed_numeric:
            c1, c2 = pair[0], pair[1]
            xs = [x if x is not None else float("nan") for x in parsed_numeric[c1]]
            ys = [x if x is not None else float("nan") for x in parsed_numeric[c2]]
            pt = stat_math.paired_tests(xs, ys, alpha=alpha)
            pt.update({"col_a": c1, "col_b": c2})
            paired_results.append(pt)

    # 5. OLS 回归（支持分类自变量 one-hot、95% CI、Shapiro/偏峰残差正态性、BP 异方差、VIF、残差 CSV）
    target_col = cfg.get("target_column")
    num_feat_cols = [c for c in (cfg.get("feature_columns") or []) if c in parsed_numeric and c != target_col]
    cat_feat_cols = [c for c in (cfg.get("categorical_features") or []) if c in headers and c != target_col]
    ols_result: dict[str, Any] | None = None
    residuals_csv_path = out_dir / "ols_residuals.csv"
    if target_col and target_col in parsed_numeric:
        if not num_feat_cols and not cat_feat_cols:
            num_feat_cols = [c for c in num_cols if c != target_col][:12]
        y_vec = [x if x is not None else float("nan") for x in parsed_numeric[target_col]]
        x_specs: list[tuple[str, list[float]]] = [
            (c, [x if x is not None else float("nan") for x in parsed_numeric[c]])
            for c in num_feat_cols
        ]
        onehot_cols, onehot_meta = _encode_onehot_features(headers, norm_rows, cat_feat_cols)
        x_specs.extend(onehot_cols)
        ols_raw = stat_math.ols_regression(y_vec, x_specs, alpha=alpha, return_residuals=True)
        resid_rows = ols_raw.pop("_residuals", [])
        if resid_rows:
            with residuals_csv_path.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["row_index_1based", "observed", "fitted", "residual", "std_residual"])
                for rr in resid_rows:
                    w.writerow([
                        rr["row_index_1based"],
                        f"{rr['observed']:.6f}", f"{rr['fitted']:.6f}",
                        f"{rr['residual']:.6f}", f"{rr['std_residual']:.6f}",
                    ])
            ols_raw["residuals_csv_path"] = str(residuals_csv_path)
            ols_raw["residuals_csv_sha256"] = sha256_file(residuals_csv_path)
        ols_raw["target"] = target_col
        ols_raw["numeric_features"] = num_feat_cols
        ols_raw["onehot_categorical_features"] = onehot_meta
        ols_result = ols_raw

    # 6. 列联表检验（Chi2 + Cramér's V + 2x2 Fisher）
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

    # 7. 敏感性分析：异常值剔除前 vs 剔除后对照（优先选首个存在 IQR 异常值的组间比较指标）
    sensitivity: dict[str, Any] = {"group_comparison": None, "ols_regression": None}
    for cand_gc in group_comparisons:
        p_col = cand_gc["metric"]
        all_v = [x for x in parsed_numeric[p_col] if x is not None]
        lo, hi = _iqr_bounds(all_v)
        if lo is None or hi is None:
            continue
        n_out = sum(1 for x in all_v if x < lo or x > hi)
        if n_out <= 0:
            continue
        trimmed_groups = [
            [parsed_numeric[p_col][idx] for idx in g_indices[gn]
             if parsed_numeric[p_col][idx] is not None and lo <= parsed_numeric[p_col][idx] <= hi]
            for gn in g_names
        ]
        if len(g_names) == 2:
            t_res = stat_math.two_sample_tests(trimmed_groups[0], trimmed_groups[1])
            trim_p = (t_res.get("welch_t") or {}).get("p_value") if "error" not in t_res else None
            raw_eff = (cand_gc["tests"].get("effect_sizes") or {}).get("cohens_d")
            trim_eff = (t_res.get("effect_sizes") or {}).get("cohens_d") if "error" not in t_res else None
        else:
            t_res = stat_math.multi_group_tests(trimmed_groups)
            trim_p = (t_res.get("kruskal_wallis") or {}).get("p_value") if "error" not in t_res else None
            raw_eff = (cand_gc["tests"].get("effect_sizes") or {}).get("eta_squared")
            trim_eff = (t_res.get("effect_sizes") or {}).get("eta_squared") if "error" not in t_res else None
        raw_p = cand_gc.get("recommended_p_value")
        changed = (raw_p is not None and trim_p is not None and ((raw_p < alpha) != (trim_p < alpha)))
        sensitivity["group_comparison"] = {
            "metric": p_col,
            "group_column": group_col,
            "iqr_bounds": [stat_math.safe_float(lo), stat_math.safe_float(hi)],
            "outliers_removed": n_out,
            "raw_p_value": raw_p,
            "trimmed_p_value": trim_p,
            "raw_effect": raw_eff,
            "trimmed_effect": trim_eff,
            "alpha": alpha,
            "conclusion_changed": changed,
        }
        break

    if ols_result and not ols_result.get("error") and target_col:
        outlier_rows: set[int] = set()
        for col in [target_col] + num_feat_cols:
            vals = [x for x in parsed_numeric[col] if x is not None]
            lo, hi = _iqr_bounds(vals)
            if lo is not None and hi is not None:
                for i, x in enumerate(parsed_numeric[col]):
                    if x is not None and (x < lo or x > hi):
                        outlier_rows.add(i)
        if outlier_rows and (len(norm_rows) - len(outlier_rows)) > (len(num_feat_cols) + 5):
            keep_idx = [i for i in range(len(norm_rows)) if i not in outlier_rows]
            y_trim = [parsed_numeric[target_col][i] if parsed_numeric[target_col][i] is not None else float("nan") for i in keep_idx]
            x_trim = [(c, [parsed_numeric[c][i] if parsed_numeric[c][i] is not None else float("nan") for i in keep_idx]) for c in num_feat_cols]
            onehot_all, _ = _encode_onehot_features(headers, norm_rows, cat_feat_cols)
            x_trim.extend([(nm, [vec[i] for i in keep_idx]) for nm, vec in onehot_all])
            ols_trim = stat_math.ols_regression(y_trim, x_trim, alpha=alpha, return_residuals=False)
            if not ols_trim.get("error"):
                raw_r2 = ols_result.get("r_squared")
                trim_r2 = ols_trim.get("r_squared")
                sensitivity["ols_regression"] = {
                    "target": target_col,
                    "outliers_removed": len(outlier_rows),
                    "raw_n": ols_result.get("n"),
                    "trimmed_n": ols_trim.get("n"),
                    "raw_r_squared": raw_r2,
                    "trimmed_r_squared": trim_r2,
                    "delta_r_squared": stat_math.safe_float(trim_r2 - raw_r2) if (raw_r2 is not None and trim_r2 is not None) else None,
                    "raw_rmse": ols_result.get("rmse"),
                    "trimmed_rmse": ols_trim.get("rmse"),
                }

    summary = {
        "schema_version": "multistep-data-analysis/stats/v3",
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
            "top_pairs": top_pairs[:25],
        },
        "group_comparisons": group_comparisons,
        "paired_tests": paired_results,
        "ols_regression": ols_result,
        "contingency_tests": cat_tests,
        "sensitivity_analysis": sensitivity,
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
    backend_pref = str(viz_cfg.get("backend") or "auto")
    backend_info = svg_charts.detect_chart_backend()
    effective_backend = backend_info["selected"] if backend_pref == "auto" else backend_pref
    fig_dir = out_dir / "figures"
    generated: list[dict[str, Any]] = []
    recs: list[dict[str, Any]] = []
    limitations: list[str] = []

    if not enabled:
        res = {
            "schema_version": "multistep-data-analysis/charts/v3",
            "enabled": False, "backend_info": backend_info, "charts": [],
            "recommendations": [], "limitations": [], "duration_ms": 0.0,
        }
        (out_dir / "chart_recommendations.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return res

    if effective_backend == "svg_only":
        limitations.append("png_pdf_renderer_unavailable_svg_only_generated")

    def safe_slug(s: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("_") or "col"

    num_cols = list(parsed_numeric.keys())
    max_hist = int(viz_cfg.get("max_histograms", 4))
    for col in num_cols[:max_hist]:
        vals = [x for x in parsed_numeric[col] if x is not None]
        recs.append({"chart_type": "histogram", "variables": [col], "rationale": "展示单变量分布形态、偏度与离群点"})
        meta = svg_charts.render_histogram(vals, col, fig_dir / f"hist_{safe_slug(col)}.svg", backend=effective_backend)
        meta["title"] = f"Distribution: {col}"
        generated.append(meta)

    group_col = (spec.get("analysis") or {}).get("group_column")
    if group_col and group_col in headers:
        max_box = int(viz_cfg.get("max_boxplots", 4))
        g_indices: dict[str, list[int]] = {}
        for i, rec in enumerate(norm_rows):
            if rec[group_col].strip():
                g_indices.setdefault(rec[group_col].strip(), []).append(i)
        g_names = sorted(g_indices.keys())
        if 2 <= len(g_names) <= 12:
            for col in [c for c in num_cols if c != group_col][:max_box]:
                groups = [(gn, [parsed_numeric[col][i] for i in g_indices[gn] if parsed_numeric[col][i] is not None]) for gn in g_names]
                recs.append({"chart_type": "grouped_boxplot", "variables": [group_col, col], "rationale": "保留中位数、IQR 与 1.5*IQR 须线及离群点"})
                meta = svg_charts.render_grouped_boxplot(groups, col, group_col, fig_dir / f"box_{safe_slug(col)}_by_{safe_slug(group_col)}.svg", backend=effective_backend)
                meta["title"] = f"{col} by {group_col}"
                generated.append(meta)

    scatter_pairs = list(viz_cfg.get("scatter_pairs") or [])
    if not scatter_pairs:
        target = (spec.get("analysis") or {}).get("target_column")
        top_pairs = (stats.get("correlations") or {}).get("top_pairs") or []
        if target and target in parsed_numeric:
            for p in [p for p in top_pairs if target in (p["x"], p["y"])][:2]:
                scatter_pairs.append([p["y"] if p["x"] == target else p["x"], target])
        else:
            for p in top_pairs[:2]:
                scatter_pairs.append([p["x"], p["y"]])

    for pair in scatter_pairs:
        if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] in parsed_numeric and pair[1] in parsed_numeric:
            xc, yc = pair[0], pair[1]
            xs = [x if x is not None else float("nan") for x in parsed_numeric[xc]]
            ys = [x if x is not None else float("nan") for x in parsed_numeric[yc]]
            recs.append({"chart_type": "scatter_ols", "variables": [xc, yc], "rationale": "检查线性/非线性关系与杠杆点"})
            meta = svg_charts.render_scatter_regression(xs, ys, xc, yc, fig_dir / f"scatter_{safe_slug(yc)}_vs_{safe_slug(xc)}.svg", backend=effective_backend)
            meta["title"] = f"{yc} vs {xc}"
            generated.append(meta)

    corr = stats.get("correlations") or {}
    if viz_cfg.get("heatmap", True) and len(corr.get("columns") or []) >= 2:
        recs.append({"chart_type": "correlation_heatmap", "variables": corr["columns"], "rationale": "全局查看数值变量线性共变与多重共线性风险"})
        meta = svg_charts.render_corr_heatmap(corr["columns"], corr["pearson_matrix"], fig_dir / "correlation_heatmap.svg", method_label="Pearson r", backend=effective_backend)
        meta["title"] = "Correlation Heatmap"
        generated.append(meta)

    # OLS 残差诊断双子图
    ols = stats.get("ols_regression") or {}
    resid_csv = ols.get("residuals_csv_path")
    if viz_cfg.get("ols_diagnostics", True) and resid_csv and Path(resid_csv).exists():
        fitted_v: list[float] = []
        resid_v: list[float] = []
        with Path(resid_csv).open("r", encoding="utf-8", newline="") as f:
            rdr = csv.DictReader(f)
            for row in rdr:
                fitted_v.append(float(row["fitted"]))
                resid_v.append(float(row["residual"]))
        recs.append({"chart_type": "ols_diagnostics", "variables": [ols.get("target")], "rationale": "Residuals vs Fitted 诊断异方差与非线性，Normal Q-Q 诊断残差正态性"})
        meta = svg_charts.render_ols_diagnostics(fitted_v, resid_v, str(ols.get("target")), fig_dir / "ols_diagnostics.svg", backend=effective_backend)
        meta["title"] = f"OLS Diagnostics: {ols.get('target')}"
        generated.append(meta)

    formats_exported = sorted({ext for ch in generated if not ch.get("skipped") for ext in (ch.get("files") or {}).keys()})
    result = {
        "schema_version": "multistep-data-analysis/charts/v3",
        "enabled": True,
        "backend_used": effective_backend,
        "backend_info": backend_info,
        "formats_exported": formats_exported,
        "charts_generated": sum(1 for c in generated if not c.get("skipped")),
        "charts_skipped": sum(1 for c in generated if c.get("skipped")),
        "charts": generated,
        "recommendations": recs,
        "limitations": limitations,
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
    multi_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    title = (spec.get("output") or {}).get("report_title") or "科研多步骤数据分析报告"
    case_id = spec.get("case_id") or "unspecified"
    claims: list[dict[str, Any]] = []

    def add_claim(claim_id: str, value: Any, source: str, critical: bool = False) -> str:
        formatted = _fmt(value)
        claims.append({"claim_id": claim_id, "value": value, "formatted": formatted, "source": source, "critical": critical})
        return formatted

    lines: list[str] = [
        f"# {title}",
        "",
        f"- **case_id**: `{case_id}`",
        f"- **运行模式**: `{spec.get('mode', 'spec')}`",
        f"- **输入文件**: `{input_meta.get('path')}` (`kind={input_meta.get('kind')}`, `sha256={input_meta.get('sha256')}`)",
    ]
    if input_meta.get("encoding"):
        lines.append(f"- **检测编码**: `{input_meta.get('encoding')}`（`bom={input_meta.get('bom_detected')}`）")
    if input_meta.get("sqlite_table"):
        lines.append(f"- **SQLite 主表**: `{input_meta.get('sqlite_table')}`")
    lines.extend([
        f"- **输入行数**: {add_claim('input_row_count', cleaning['input_row_count'], 'cleaning_report.json:input_row_count', True)}",
        f"- **清洗输出行数**: {add_claim('output_row_count', cleaning['output_row_count'], 'cleaning_report.json:output_row_count', True)}（静默丢弃：`{cleaning['rows_dropped_silently']}`，行守恒：`{cleaning['row_conservation_ok']}`）",
        f"- **整行完全重复**: {add_claim('exact_duplicate_row_count', cleaning['exact_duplicate_row_count'], 'cleaning_report.json:exact_duplicate_row_count')}",
        f"- **列数错位（ragged）**: {add_claim('ragged_row_count', cleaning['ragged_row_count'], 'cleaning_report.json:ragged_row_count')}",
        "",
    ])

    if spec.get("draft_warnings"):
        lines.extend(["## 提示：自动草稿需核对 `task.md`", ""])
        for dw in spec["draft_warnings"]:
            lines.append(f"- `{dw}`")
        lines.append("")

    roles = cleaning.get("inferred_roles") or {}
    if roles:
        lines.extend([
            "## 0. 自动字段角色识别（防 ID / 类别编码误算）",
            "",
            f"- 标识符列：`{roles.get('identifiers') or []}`",
            f"- 主分组列：`{roles.get('group_column')}`；全部类别列：`{roles.get('categorical_columns') or []}`",
            f"- 连续数值列：`{roles.get('numeric_columns') or []}`",
            f"- 回归目标列：`{(spec.get('analysis') or {}).get('target_column')}`（来源：`{(spec.get('analysis') or {}).get('target_source', 'spec')}`）",
            "",
        ])

    if multi_summary and multi_summary.get("total_sources", 0) > 1:
        lines.extend(["## 0.1 多表与多数据源盘点", "", "| 来源类型 | 名称/表名 | 行数 | 列数 |", "|---|---|---:|---:|"])
        for s in multi_summary.get("sources", []):
            nm = f"{s.get('database')}::{s.get('table')}" if s.get("table") else s.get("name")
            lines.append(f"| `{s.get('source_kind')}` | `{nm}` | {s.get('row_count')} | {s.get('column_count')} |")
        lines.append("")

    lines.extend([
        "## 1. 数据清洗与异常审计摘要",
        "",
        "| 列名 | 有效 n | 缺失/非数值 | IQR 下界 | IQR 上界 | IQR 异常 | MAD 异常 |",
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
        "> 策略：严格零填补（`never_impute_missing=true`），异常值默认仅标记不删行（`outlier_policy=flag_and_keep`）。",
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
            f"## 3. 分组比较与假设前提校验（校正：`{stats.get('p_adjust_method')}`）",
            "",
            "| 指标 | 分组列 | 全组正态 | 方差齐性(Levene) | 推荐方法 | 原始 p | 校正后 p_bh | 效应量 |",
            "|---|---|---|---|---|---:|---:|---:|",
        ])
        for idx_g, g in enumerate(stats["group_comparisons"]):
            ass = g["assumptions"]
            is_prim = (idx_g == 0)
            es = (g.get("tests") or {}).get("effect_sizes") or {}
            eff_val = es.get("cohens_d") if "cohens_d" in es else es.get("eta_squared")
            gm = g["metric"]
            lines.append(
                f"| `{gm}` | `{g['group_column']}` | {ass['all_groups_normal_plausible']} "
                f"| {ass['equal_variance_plausible']} | `{g['recommended_test']}` "
                f"| {add_claim(f'group_p_{gm}', g['recommended_p_value'], f'stats_summary.json:group_comparisons[{idx_g}].recommended_p_value', is_prim)} "
                f"| {add_claim(f'group_pbh_{gm}', g['recommended_p_adjusted'], f'stats_summary.json:group_comparisons[{idx_g}].recommended_p_adjusted', is_prim)} "
                f"| {_fmt(eff_val)} |"
            )

    if stats.get("paired_tests"):
        lines.extend([
            "",
            "## 3.1 配对样本检验（Paired t & Wilcoxon signed-rank）",
            "",
            "| 变量对 | n_pairs | 差值均值 [95% CI] | 配对 t p | Cohen's dz | Wilcoxon p | rank-biserial | 推荐 |",
            "|---|---:|---|---:|---:|---:|---:|---|",
        ])
        for idx_p, pt in enumerate(stats["paired_tests"]):
            if pt.get("error"):
                lines.append(f"| `{pt['col_a']}` vs `{pt['col_b']}` | {pt.get('n')} | 错误: `{pt['error']}` | NA | NA | NA | NA | NA |")
                continue
            pt_t = pt["paired_t"]
            pt_w = pt["wilcoxon_signed_rank"]
            lines.append(
                f"| `{pt['col_a']}` vs `{pt['col_b']}` | {pt['n_pairs']} "
                f"| {_fmt(pt['mean_diff'])} [{_fmt(pt['ci95_low'])}, {_fmt(pt['ci95_high'])}] "
                f"| {add_claim(f'paired_t_p_{idx_p}', pt_t['p_value'], f'stats_summary.json:paired_tests[{idx_p}].paired_t.p_value', True)} "
                f"| {_fmt(pt_t['cohens_dz'])} "
                f"| {add_claim(f'wilcoxon_p_{idx_p}', pt_w['p_value'], f'stats_summary.json:paired_tests[{idx_p}].wilcoxon_signed_rank.p_value', True)} "
                f"| {_fmt(pt_w['rank_biserial'])} | `{pt['recommended_test']}` |"
            )

    if stats.get("contingency_tests"):
        lines.extend([
            "",
            "## 3.2 列联表独立性检验（Chi-square / Fisher & Cramér's V）",
            "",
            "| 变量对 | n | 形状 | Chi2 | p (Chi2) | Fisher p | Cramér's V | 推荐 |",
            "|---|---:|---|---:|---:|---:|---:|---|",
        ])
        for idx_c, ct in enumerate(stats["contingency_tests"]):
            if ct.get("error"):
                continue
            lines.append(
                f"| `{ct['var1']}` × `{ct['var2']}` | {ct['n']} | `{ct['shape']}` | {_fmt(ct['chi2'])} "
                f"| {add_claim(f'chi2_p_{idx_c}', ct['p_value'], f'stats_summary.json:contingency_tests[{idx_c}].p_value', True)} "
                f"| {_fmt(ct['fisher_exact_p'])} | {_fmt(ct['cramers_v'])} | `{ct['recommended_test']}` |"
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
        lines.extend(["", "## 5. 线性回归（OLS）与完整诊断"])
        if ols.get("error"):
            lines.append(f"\n- OLS 未执行或受阻：`{ols['error']}`（`n={ols.get('n')}`, `predictors={ols.get('predictors')}`）。")
        else:
            rn = ols.get("residual_normality") or {}
            bp = ols.get("breusch_pagan") or {}
            lines.extend([
                "",
                f"- 目标变量：`{ols['target']}`；预测变量数：`{ols['predictors']}`；完整样本 `n={ols['n']}`",
                f"- 拟合优度：`R²={add_claim('ols_r2', ols['r_squared'], 'stats_summary.json:ols_regression.r_squared', True)}`，"
                f"`adj_R²={_fmt(ols['adj_r_squared'])}`、`RMSE={_fmt(ols['rmse'])}`、`MAE={_fmt(ols['mae'])}`",
                f"- 残差正态性（`{rn.get('method')}`）：`stat={_fmt(rn.get('statistic'))}`, `p={add_claim('ols_resid_norm_p', rn.get('p_value'), 'stats_summary.json:ols_regression.residual_normality.p_value', rn.get('p_value') is not None)}`, `normal_plausible={rn.get('normal_plausible')}`",
                f"- 异方差检验（Breusch-Pagan）：`LM={_fmt(bp.get('lm_stat'))}`, `df={bp.get('df')}`, `p={add_claim('ols_bp_p', bp.get('p_value'), 'stats_summary.json:ols_regression.breusch_pagan.p_value', bp.get('p_value') is not None)}`, `homoscedastic_plausible={bp.get('homoscedastic_plausible')}`",
                f"- 残差表：`{Path(ols.get('residuals_csv_path', 'ols_residuals.csv')).name}`；警告：`{ols.get('warnings') or []}`",
                "",
                "| 项 | Coef | SE | 95% CI | t | p | VIF |",
                "|---|---:|---:|---|---:|---:|---:|",
            ])
            vifs = ols.get("vif") or {}
            for c in ols.get("coefficients", []):
                lines.append(
                    f"| `{c['term']}` | {_fmt(c['coef'])} | {_fmt(c['se'])} "
                    f"| [{_fmt(c.get('ci95_low'))}, {_fmt(c.get('ci95_high'))}] "
                    f"| {_fmt(c['t_stat'])} | {_fmt(c['p_value'])} | {_fmt(vifs.get(c['term']))} |"
                )

    sens = stats.get("sensitivity_analysis") or {}
    if sens.get("group_comparison") or sens.get("ols_regression"):
        lines.extend(["", "## 5.1 敏感性分析（剔除 IQR 异常值前 vs 后）", ""])
        sg = sens.get("group_comparison")
        if sg:
            lines.append(
                f"- **分组检验（`{sg['metric']}` by `{sg['group_column']}`）**：剔除 `{sg['outliers_removed']}` 个异常值 "
                f"（IQR 界 `{sg['iqr_bounds']}`）前 `p={_fmt(sg['raw_p_value'])}`, 效应 `{_fmt(sg['raw_effect'])}` → "
                f"后 `p={_fmt(sg['trimmed_p_value'])}`, 效应 `{_fmt(sg['trimmed_effect'])}`；**结论是否反转**：`{sg['conclusion_changed']}`。"
            )
        so = sens.get("ols_regression")
        if so:
            lines.append(
                f"- **OLS 回归（`{so['target']}`）**：剔除 `{so['outliers_removed']}` 个含异常值行前 "
                f"`R²={_fmt(so['raw_r_squared'])}`, `RMSE={_fmt(so['raw_rmse'])}` → "
                f"后 `R²={_fmt(so['trimmed_r_squared'])}`, `RMSE={_fmt(so['trimmed_rmse'])}`（`ΔR²={_fmt(so['delta_r_squared'])}`）。"
            )

    if sql_audit.get("enabled"):
        lines.extend([
            "",
            "## 6. SQLite 只读查询审计",
            "",
            f"- 盘点表数：`{len(sql_audit.get('tables_summary', []))}`；成功查询：`{len(sql_audit.get('query_results', []))}`；拦截非只读：`{len(sql_audit.get('blocked_queries', []))}`；失败：`{len(sql_audit.get('failed_queries', []))}`",
        ])
        for ts in sql_audit.get("tables_summary", []):
            lines.append(f"- 表 `{ts['table']}`: {ts['row_count']} 行，{len(ts['columns'])} 列")
        for qr in sql_audit.get("query_results", []):
            lines.append(f"- 查询 `{qr['name']}`: 返回 {qr['row_count_returned']} 行（`sha256={qr['result_sha256'][:16]}...`）")
        for bq in sql_audit.get("blocked_queries", []):
            lines.append(f"- [已拦截] `{bq['name']}`: `{bq['reason']}`")

    lines.extend([
        "",
        "## 7. 图表清单与渲染后端",
        "",
        f"- 渲染后端：`{charts.get('backend_used', 'none')}`；导出格式：`{charts.get('formats_exported') or []}`；生成 `{charts.get('charts_generated', 0)}` 组，跳过 `{charts.get('charts_skipped', 0)}` 组。",
    ])
    if charts.get("limitations"):
        lines.append(f"- 渲染限制：`{charts['limitations']}`")
    for ch in charts.get("charts", []):
        if not ch.get("skipped"):
            fnames = ", ".join(Path(fp).name for fp in (ch.get("files") or {}).values())
            lines.append(f"- `{fnames}`（`{ch['chart_type']}`, `n={ch.get('n', ch.get('k'))}`, `backend={ch.get('backend')}`）")

    # 8. 数字溯源表（ZNN 84 分级证据闭环）
    lines.extend([
        "",
        "## 8. 数字溯源表（Numeric Provenance Table）",
        "",
        "| claim_id | 报告值 | 关键对账项 | JSON 溯源路径 |",
        "|---|---:|---|---|",
    ])
    for cl in claims:
        if cl["critical"] or cl["claim_id"].startswith(("mean_", "median_", "ols_", "input_row", "output_row")):
            lines.append(f"| `{cl['claim_id']}` | `{cl['formatted']}` | {'是' if cl['critical'] else '否'} | `{cl['source']}` |")

    lines.extend([
        "",
        "## 9. 失败定位、断点续跑与限制说明",
        "",
        "- 每一步输入/输出 SHA256 与状态已写入 `step_ledger.jsonl`；若某一步（如定制 SQL 或出图）失败，修复 `pipeline_spec.json` 后可从对应阶段续跑：",
        f"  `python3 step_pipeline.py --spec pipeline_spec_applied.json --out-dir \"{out_dir}\" --from-stage <clean|sql|analyze|visualize|report>`",
        "- 相关系数与回归结果均不得直接解读为因果关系；敏感性分析展示剔除 IQR 异常值前后的稳健性变化，原始表未删除任何记录。",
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


def _populate_result_json(
    inspection: dict[str, Any],
    manifest: dict[str, Any],
    cleaning: dict[str, Any],
    sql_audit: dict[str, Any],
    stats: dict[str, Any],
    charts: dict[str, Any],
    verification: dict[str, Any],
    out_dir: Path,
) -> Path:
    case_meta = inspection.get("case") or {}
    req_keys = list(case_meta.get("output_contract_keys") or [])
    uncertainty: list[str] = []
    if charts.get("limitations"):
        uncertainty.extend(charts["limitations"])
    if cleaning.get("pk_conflict_groups", 0) > 0:
        uncertainty.append(f"primary_key_conflict_groups:{cleaning['pk_conflict_groups']}")
    if cleaning.get("ragged_row_count", 0) > 0:
        uncertainty.append(f"ragged_rows_flagged:{cleaning['ragged_row_count']}")
    ols = stats.get("ols_regression") or {}
    for w in ols.get("warnings") or []:
        uncertainty.append(f"ols:{w}")
    if sql_audit.get("blocked_queries"):
        uncertainty.append(f"sql_blocked_queries:{len(sql_audit['blocked_queries'])}")
    if sql_audit.get("failed_queries"):
        uncertainty.append(f"sql_failed_queries:{len(sql_audit['failed_queries'])}")

    status = "completed" if verification.get("overall_passed") and not sql_audit.get("failed_queries") else "partial"
    fig_files = [
        str(Path(fp)) for ch in charts.get("charts", []) if not ch.get("skipped") for fp in (ch.get("files") or {}).values()
    ]
    summary_text = (
        f"已完成多步骤分析（input={cleaning['input_row_count']}行, 输出={cleaning['output_row_count']}行, "
        f"零静默删行, 数值列={len(stats['numeric_columns'])}, 分组检验={len(stats['group_comparisons'])}, "
        f"配对检验={len(stats.get('paired_tests') or [])}, "
        f"图表={charts.get('charts_generated', 0)}组[{','.join(charts.get('formats_exported') or [])}], "
        f"核验={verification.get('passed_count')}/{verification.get('total_count')}）。"
    )
    payload: dict[str, Any] = {
        "case_id": case_meta.get("case_id") or manifest.get("case_id"),
        "status": status,
        "summary": summary_text,
        "sources": [
            {"path": f.get("rel_path") or f.get("name"), "kind": f.get("kind"), "sha256": f.get("sha256")}
            for f in inspection.get("files", [])
        ],
        "uncertainty": uncertainty,
        "change_records": [{"ledger": str(out_dir / "step_ledger.jsonl"), "manifest": str(out_dir / "run_manifest.json")}],
        "artifacts": {
            "report_md": str(out_dir / "analysis_report.md"),
            "cleaned_data_csv": str(out_dir / "cleaned_data.csv"),
            "cleaning_report_json": str(out_dir / "cleaning_report.json"),
            "stats_summary_json": str(out_dir / "stats_summary.json"),
            "sql_audit_json": str(out_dir / "sql_audit.json"),
            "chart_recommendations_json": str(out_dir / "chart_recommendations.json"),
            "verification_report_json": str(out_dir / "verification_report.json"),
            "figures": fig_files,
        },
        "verification_passed": bool(verification.get("overall_passed")),
    }
    for k in req_keys:
        if k in payload:
            continue
        kl = k.lower()
        if "report" in kl:
            payload[k] = str(out_dir / "analysis_report.md")
        elif "chart" in kl or "fig" in kl or "plot" in kl or "visual" in kl:
            payload[k] = fig_files
        elif "clean" in kl or "table" in kl or "csv" in kl:
            payload[k] = str(out_dir / "cleaned_data.csv")
        elif "sql" in kl:
            payload[k] = str(out_dir / "sql_audit.json")
        elif "stat" in kl or "metric" in kl or "analysis" in kl:
            payload[k] = str(out_dir / "stats_summary.json")
        elif "manifest" in kl or "log" in kl or "ledger" in kl or "code" in kl:
            payload[k] = str(out_dir / "step_ledger.jsonl")
        elif "verif" in kl or "audit" in kl or "check" in kl:
            payload[k] = str(out_dir / "verification_report.json")
        else:
            payload[k] = summary_text

    res_path = out_dir / "result.json"
    res_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return res_path


def run_pipeline(
    spec_path: Path | None = None,
    out_dir_override: Path | None = None,
    input_override: Path | None = None,
    spec_dict: dict[str, Any] | None = None,
    multi_summary: dict[str, Any] | None = None,
    from_stage: str = "load",
) -> dict[str, Any]:
    t_all = time.perf_counter()
    if from_stage not in STAGES:
        raise ValueError(f"invalid_from_stage:{from_stage}:expected={STAGES}")
    start_idx = STAGES.index(from_stage)

    if spec_dict is not None:
        spec = json.loads(json.dumps(spec_dict))
    elif spec_path is not None:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    else:
        raise ValueError("either spec_path or spec_dict is required")

    if input_override is not None:
        spec.setdefault("input", {})["path"] = str(input_override)
    out_dir = out_dir_override if out_dir_override is not None else Path((spec.get("output") or {}).get("dir") or "./out")
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = out_dir / "step_ledger.jsonl"
    if start_idx == 0 and ledger_path.exists():
        ledger_path.unlink()

    if multi_summary is not None:
        (out_dir / "multi_table_summary.json").write_text(json.dumps(multi_summary, ensure_ascii=False, indent=2), encoding="utf-8")
    elif (out_dir / "multi_table_summary.json").exists():
        multi_summary = json.loads((out_dir / "multi_table_summary.json").read_text(encoding="utf-8"))

    # Stage 0: load
    t0 = time.perf_counter()
    if start_idx <= 0:
        headers, raw_rows, input_meta = load_input_table(spec["input"])
        step_ingest.append_step_ledger(ledger_path, {
            "step_id": "step_01_load_input", "status": "completed",
            "inputs": [{"path": input_meta["path"], "sha256": input_meta["sha256"]}],
            "outputs": [], "row_count": len(raw_rows), "column_count": len(headers),
            "encoding": input_meta.get("encoding"),
            "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
        })
    else:
        prev_m = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8")) if (out_dir / "run_manifest.json").exists() else {}
        input_meta = prev_m.get("input") or {"path": spec["input"]["path"], "kind": spec["input"].get("kind", "auto"), "sha256": sha256_file(Path(spec["input"]["path"]))}
        headers, raw_rows = [], []

    # Stage 1: clean
    if start_idx <= 1:
        if not headers and Path(spec["input"]["path"]).exists():
            headers, raw_rows, input_meta = load_input_table(spec["input"])
        mapped_headers, norm_rows, parsed_numeric, cleaning = step_clean(headers, raw_rows, spec, out_dir)
        step_ingest.append_step_ledger(ledger_path, {
            "step_id": "step_02_clean_and_audit", "status": "completed",
            "inputs": [{"path": input_meta["path"], "sha256": input_meta["sha256"]}],
            "outputs": [
                {"path": cleaning["cleaned_csv_path"], "sha256": cleaning["cleaned_csv_sha256"]},
                {"path": str(out_dir / "cleaning_report.json"), "sha256": sha256_file(out_dir / "cleaning_report.json")},
            ],
            "row_count_in": cleaning["input_row_count"], "row_count_out": cleaning["output_row_count"],
            "duration_ms": cleaning["duration_ms"],
        })
    else:
        mapped_headers, norm_rows, parsed_numeric, cleaning = _reload_cleaned_state(spec, out_dir)
        step_ingest.append_step_ledger(ledger_path, {"step_id": "step_02_clean_and_audit", "status": "resumed_reused"})

    # Stage 2: sql
    if start_idx <= 2:
        sql_audit = step_sql_audit(spec, out_dir)
        step_ingest.append_step_ledger(ledger_path, {
            "step_id": "step_03_sql_readonly_audit",
            "status": "completed" if not sql_audit["failed_queries"] else "partial",
            "enabled": sql_audit["enabled"],
            "outputs": [{"path": str(out_dir / "sql_audit.json"), "sha256": sha256_file(out_dir / "sql_audit.json")}],
            "blocked_count": len(sql_audit["blocked_queries"]), "failed_count": len(sql_audit["failed_queries"]),
            "duration_ms": sql_audit["duration_ms"],
        })
    else:
        sql_audit = json.loads((out_dir / "sql_audit.json").read_text(encoding="utf-8"))
        step_ingest.append_step_ledger(ledger_path, {"step_id": "step_03_sql_readonly_audit", "status": "resumed_reused"})

    # Stage 3: analyze
    if start_idx <= 3:
        stats = step_analyze(mapped_headers, norm_rows, parsed_numeric, spec, out_dir)
        step_ingest.append_step_ledger(ledger_path, {
            "step_id": "step_04_statistical_analysis", "status": "completed",
            "outputs": [{"path": str(out_dir / "stats_summary.json"), "sha256": sha256_file(out_dir / "stats_summary.json")}],
            "numeric_columns": len(stats["numeric_columns"]),
            "group_comparisons": len(stats["group_comparisons"]),
            "paired_tests": len(stats.get("paired_tests") or []),
            "duration_ms": stats["duration_ms"],
        })
    else:
        stats = json.loads((out_dir / "stats_summary.json").read_text(encoding="utf-8"))
        step_ingest.append_step_ledger(ledger_path, {"step_id": "step_04_statistical_analysis", "status": "resumed_reused"})

    # Stage 4: visualize
    if start_idx <= 4:
        charts = step_visualize(mapped_headers, norm_rows, parsed_numeric, stats, spec, out_dir)
        step_ingest.append_step_ledger(ledger_path, {
            "step_id": "step_05_visualize", "status": "completed",
            "backend": charts.get("backend_used"), "formats": charts.get("formats_exported") or [],
            "outputs": [{"path": str(out_dir / "chart_recommendations.json"), "sha256": sha256_file(out_dir / "chart_recommendations.json")}],
            "charts_generated": charts.get("charts_generated", 0),
            "duration_ms": charts["duration_ms"],
        })
    else:
        charts = json.loads((out_dir / "chart_recommendations.json").read_text(encoding="utf-8"))
        step_ingest.append_step_ledger(ledger_path, {"step_id": "step_05_visualize", "status": "resumed_reused"})

    # Stage 5: report
    rep = step_report(input_meta, cleaning, sql_audit, stats, charts, spec, out_dir, multi_summary=multi_summary)
    step_ingest.append_step_ledger(ledger_path, {
        "step_id": "step_06_generate_report", "status": "completed",
        "outputs": [
            {"path": rep["report_md_path"], "sha256": rep["report_md_sha256"]},
            {"path": rep["claims_index_path"], "sha256": sha256_file(Path(rep["claims_index_path"]))},
        ],
        "claims_count": rep["claims_count"], "duration_ms": rep["duration_ms"],
    })

    spec_applied_path = out_dir / "pipeline_spec_applied.json"
    spec_applied_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    output_hashes: dict[str, str] = {}
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name not in ("run_manifest.json", "verification_report.json", "result.json"):
            output_hashes[p.relative_to(out_dir).as_posix()] = sha256_file(p)

    manifest = {
        "schema_version": "multistep-data-analysis/manifest/v3",
        "case_id": spec.get("case_id"),
        "seed": spec.get("seed", 0),
        "from_stage": from_stage,
        "python_version": platform.python_version(),
        "input": input_meta,
        "output_hashes": output_hashes,
        "replay_command": f'python3 "{Path(__file__).name}" --spec "{spec_applied_path}" --out-dir "{out_dir}"',
        "resume_command_template": f'python3 "{Path(__file__).name}" --spec "{spec_applied_path}" --out-dir "{out_dir}" --from-stage <clean|sql|analyze|visualize|report>',
        "total_duration_ms": round((time.perf_counter() - t_all) * 1000, 2),
    }
    (out_dir / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def run_auto(input_dir: Path, out_dir: Path) -> dict[str, Any]:
    """快速启动草稿模式：自动探查(含 task.md 短语约束) -> 骨架 -> 执行 -> result.json -> 独立复算。"""
    import verify_pipeline

    out_dir.mkdir(parents=True, exist_ok=True)
    inspection = step_ingest.inspect_directory(input_dir)
    (out_dir / "inspection_report.json").write_text(json.dumps(inspection, ensure_ascii=False, indent=2), encoding="utf-8")
    step_ingest.init_result_skeleton(inspection, out_dir / "result.json")

    spec, multi_summary = build_auto_spec(inspection, out_dir)
    manifest = run_pipeline(spec_dict=spec, out_dir_override=out_dir, multi_summary=multi_summary)

    cleaning = json.loads((out_dir / "cleaning_report.json").read_text(encoding="utf-8"))
    sql_audit = json.loads((out_dir / "sql_audit.json").read_text(encoding="utf-8"))
    stats = json.loads((out_dir / "stats_summary.json").read_text(encoding="utf-8"))
    charts = json.loads((out_dir / "chart_recommendations.json").read_text(encoding="utf-8"))

    case_json_str = (inspection.get("case") or {}).get("case_json_path")
    case_json = Path(case_json_str) if case_json_str else None
    res_path = out_dir / "result.json"

    _populate_result_json(inspection, manifest, cleaning, sql_audit, stats, charts, {"overall_passed": False, "passed_count": 0, "total_count": 0}, out_dir)
    vr = verify_pipeline.verify_output(out_dir, case_json=case_json, result_json=res_path)
    (out_dir / "verification_report.json").write_text(json.dumps(vr, ensure_ascii=False, indent=2), encoding="utf-8")
    _populate_result_json(inspection, manifest, cleaning, sql_audit, stats, charts, vr, out_dir)

    return {"manifest": manifest, "verification": vr, "charts_backend": charts.get("backend_used"), "formats": charts.get("formats_exported"), "spec": spec}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="科研多步骤数据分析执行引擎 v3")
    parser.add_argument("--auto", action="store_true", help="快速启动与草稿生成模式（配合 --input-dir 与 --out-dir）")
    parser.add_argument("--input-dir", default=None, help="--auto 模式下输入目录（如 /input）")
    parser.add_argument("--spec", default=None, help="声明式 pipeline_spec.json 路径")
    parser.add_argument("--out-dir", required=True, help="输出目录（如 /app/output）")
    parser.add_argument("--input", default=None, help="可选：覆盖输入文件路径")
    parser.add_argument("--from-stage", default="load", choices=STAGES, help="断点续跑起始阶段")
    args = parser.parse_args(argv)

    if args.auto:
        if not args.input_dir:
            parser.error("--auto 模式必须提供 --input-dir")
        res = run_auto(Path(args.input_dir), Path(args.out_dir))
        vr = res["verification"]
        print(json.dumps({
            "status": "ok" if vr["overall_passed"] else "partial",
            "mode": "auto_draft",
            "case_id": res["manifest"].get("case_id"),
            "backend": res["charts_backend"],
            "formats": res["formats"],
            "verify_passed": vr["overall_passed"],
            "verify_score": f"{vr['passed_count']}/{vr['total_count']}",
            "draft_warnings": res["spec"].get("draft_warnings") or [],
            "duration_ms": res["manifest"].get("total_duration_ms"),
        }, ensure_ascii=False))
        return 0 if vr["overall_passed"] else 1

    if not args.spec:
        parser.error("未启用 --auto 时必须提供 --spec")
    manifest = run_pipeline(
        spec_path=Path(args.spec),
        out_dir_override=Path(args.out_dir),
        input_override=Path(args.input) if args.input else None,
        from_stage=args.from_stage,
    )
    print(json.dumps({
        "status": "ok",
        "mode": "spec",
        "from_stage": args.from_stage,
        "case_id": manifest.get("case_id"),
        "artifacts": len(manifest.get("output_hashes", {})),
        "duration_ms": manifest.get("total_duration_ms"),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
