#!/usr/bin/env python3
"""配置驱动、可复跑的科研统计分析与结果解读流水线（纯 Python 3 标准库）。

支持 CSV/TSV/JSON 与 SQLite 只读输入：
1. 校验输入 SHA256 锁定版本，绝不修改原文件；
2. 语义安全数据审计：缺失值/哨兵值分离、真值 0 保护、重复记录去重/主键冲突隔离、
   异常值标记（默认保留并做敏感性对照）；
3. 描述统计 + 正态性/方差齐性假设检验 + 自动方法选择 + 效应量 + 置信区间 + 多重比较校正；
4. 自动产出图表选择依据、纯文本 SVG 预览图与可复现 matplotlib 绘图脚本；
5. 程序化生成 analysis_results.json、analysis_report.md、cleaning_audit.json、
   sql_query_log.json、change_log.jsonl 与 run_manifest.json。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import math
import platform
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import stats_core as sc  # noqa: E402

DEFAULT_MISSING_TOKENS = {
    "", "na", "n/a", "null", "none", "nan", "nd", "n.d.", "missing",
    ".", "-", "--", "—", "?", "unknown", "unk", "#n/a", "#na", "缺失", "无",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_encoding_text(path: Path, pref: str = "auto") -> Tuple[str, str]:
    raw = path.read_bytes()
    if pref and pref != "auto":
        return pref, raw.decode(pref, errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", raw.decode("utf-8-sig", errors="replace")
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return enc, raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return "utf-8-replace", raw.decode("utf-8", errors="replace")


def _detect_delimiter(lines: List[str], suffix: str, pref: str = "auto") -> str:
    if pref and pref != "auto":
        return pref
    if suffix.lower() == ".tsv":
        return "\t"
    try:
        return csv.Sniffer().sniff("\n".join(lines[:20]), delimiters=",\t;|").delimiter
    except csv.Error:
        counts = {d: sum(line.count(d) for line in lines[:10]) for d in (",", "\t", ";", "|")}
        best = max(counts.items(), key=lambda kv: kv[1])
        return best[0] if best[1] > 0 else ","


def load_input_table(inp_cfg: Dict[str, Any]) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    """加载 CSV/TSV/JSON 或 SQLite 数据表，并返回元数据与 SQL 日志。"""
    src_path = Path(inp_cfg["path"])
    if not src_path.exists():
        raise FileNotFoundError(f"输入文件不存在: {src_path}")
    actual_sha = sha256_file(src_path)
    expected_sha = inp_cfg.get("expected_sha256")
    if expected_sha and expected_sha != actual_sha and not str(expected_sha).startswith("REPLACE_"):
        raise ValueError(f"输入文件 SHA256 不匹配！期望 {expected_sha}，实际 {actual_sha}")

    sql_log: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {
        "source_path": str(src_path),
        "source_sha256": actual_sha,
        "source_type": inp_cfg.get("source_type") or src_path.suffix.lower().lstrip("."),
    }

    ext = src_path.suffix.lower()
    if inp_cfg.get("source_type") == "sqlite" or ext in (".db", ".sqlite", ".sqlite3"):
        uri = f"file:{src_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.execute("PRAGMA query_only = ON")
        try:
            sql_q = inp_cfg.get("sql_query")
            table = inp_cfg.get("sqlite_table")
            if not sql_q:
                if not table:
                    row = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name LIMIT 1"
                    ).fetchone()
                    if not row:
                        raise ValueError("SQLite 数据库中未找到可用数据表")
                    table = row[0]
                safe_tbl = table.replace('"', '""')
                sql_q = f'SELECT * FROM "{safe_tbl}"'
            ts = datetime.now(timezone.utc).isoformat()
            try:
                cur = conn.execute(sql_q)
                headers = [d[0] for d in cur.description] if cur.description else []
                raw_rows = cur.fetchall()
                sql_log.append({
                    "timestamp_utc": ts,
                    "sql": sql_q,
                    "mode": "read_only",
                    "status": "ok",
                    "rows_returned": len(raw_rows),
                    "columns": headers,
                })
                rows = [dict(zip(headers, r)) for r in raw_rows]
                meta["sqlite_table"] = table
                meta["sql_query"] = sql_q
                return headers, rows, meta, sql_log
            except Exception as exc:
                sql_log.append({
                    "timestamp_utc": ts,
                    "sql": sql_q,
                    "mode": "read_only",
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                })
                raise
        finally:
            conn.close()

    if ext == ".json":
        enc, text = _detect_encoding_text(src_path, inp_cfg.get("encoding", "auto"))
        obj = json.loads(text)
        if not isinstance(obj, list):
            raise ValueError("JSON 输入必须为记录对象数组")
        headers = list(dict.fromkeys(k for r in obj if isinstance(r, dict) for k in r.keys()))
        rows = [{h: r.get(h) for h in headers} for r in obj if isinstance(r, dict)]
        meta["encoding"] = enc
        return headers, rows, meta, sql_log

    enc, text = _detect_encoding_text(src_path, inp_cfg.get("encoding", "auto"))
    lines = text.splitlines()
    if not lines:
        return [], [], meta, sql_log
    delim = _detect_delimiter(lines, ext, inp_cfg.get("delimiter", "auto"))
    reader = csv.DictReader(lines, delimiter=delim)
    headers = [h.strip() for h in (reader.fieldnames or [])]
    rows = []
    for raw_r in reader:
        rows.append({(k.strip() if k else k): v for k, v in raw_r.items() if k is not None})
    meta["encoding"] = enc
    meta["delimiter"] = delim
    return headers, rows, meta, sql_log


def _parse_numeric_cell(
    val: Any,
    missing_tokens: set,
    sentinel_vals: set,
) -> Tuple[Optional[float], str]:
    """返回 (parsed_float_or_None, status_tag)。"""
    if val is None:
        return None, "missing_null"
    if isinstance(val, bool):
        return None, "parse_error_bool"
    if isinstance(val, (int, float)):
        f = float(val)
        if not math.isfinite(f):
            return None, "non_finite"
        if f in sentinel_vals:
            return None, "sentinel_numeric"
        return f, "true_zero" if f == 0.0 else "ok"
    s = str(val).strip()
    if s.lower() in missing_tokens:
        return None, "missing_token"
    if re.match(r"^[<>≤≥]\s*-?\d", s):
        return None, "censored_expression"
    norm = s.replace("−", "-").replace("，", ",").replace("\u00a0", "").replace(" ", "")
    if re.match(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$", norm):
        norm = norm.replace(",", "")
    try:
        f = float(norm)
    except ValueError:
        return None, "parse_error_text"
    if not math.isfinite(f):
        return None, "non_finite"
    if f in sentinel_vals:
        return None, "sentinel_numeric"
    return f, "true_zero" if f == 0.0 else "ok"


def clean_and_audit(
    headers: List[str],
    raw_rows: List[Dict[str, Any]],
    settings: Dict[str, Any],
    field_dict: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    """执行零静默填补清洗、去重/冲突隔离与字段级审计。"""
    dup_policy = settings.get("duplicate_policy", "exact_dedup")
    pk_cols = settings.get("primary_key_columns") or []
    change_log: List[Dict[str, Any]] = []
    n_raw = len(raw_rows)
    seen_exact: set = set()
    kept_after_exact: List[Dict[str, Any]] = []
    n_exact_removed = 0
    n_conflict_quarantined = 0

    for idx, r in enumerate(raw_rows, start=1):
        sig = tuple("" if r.get(h) is None else str(r.get(h)).strip() for h in headers)
        if dup_policy in ("exact_dedup", "primary_key_dedup") and sig in seen_exact:
            n_exact_removed += 1
            change_log.append({
                "row_index": idx,
                "action": "dedup_exact_removed",
                "reason": "与先前记录完全一致（去除首尾空白后）",
            })
            continue
        seen_exact.add(sig)
        kept_after_exact.append(r)

    final_rows = kept_after_exact
    if dup_policy == "primary_key_dedup" and pk_cols:
        groups: Dict[Tuple[str, ...], List[Dict[str, Any]]] = defaultdict(list)
        for r in kept_after_exact:
            key = tuple(str(r.get(c, "")).strip() for c in pk_cols)
            groups[key].append(r)
        deduped: List[Dict[str, Any]] = []
        for key, grp in groups.items():
            if len(grp) == 1:
                deduped.append(grp[0])
            else:
                n_conflict_quarantined += len(grp)
                change_log.append({
                    "action": "quarantine_pk_conflict",
                    "primary_key": dict(zip(pk_cols, key)),
                    "count": len(grp),
                    "reason": "主键相同但非主键字段存在数值或文本冲突，整组隔离避免误删真实差异",
                })
        final_rows = deduped

    # 字段级缺失 / 哨兵 / 真值 0 / 单位审计
    col_audits: Dict[str, Any] = {}
    for h in headers:
        fcfg = field_dict.get(h, {})
        mtokens = {t.lower() for t in fcfg.get("missing_tokens", DEFAULT_MISSING_TOKENS)}
        svals = {float(v) for v in fcfg.get("sentinel_numeric", [])}
        counts = Counter()
        role = fcfg.get("role", "auto")
        if role == "numeric_outcome" or role == "numeric_predictor" or role == "auto":
            for r in final_rows:
                _, tag = _parse_numeric_cell(r.get(h), mtokens, svals)
                counts[tag] += 1
        col_audits[h] = {
            "role": role,
            "unit": fcfg.get("unit") or "UNKNOWN_NEEDS_CONFIRMATION",
            "status_counts": dict(counts),
            "n_missing_total": counts["missing_null"] + counts["missing_token"],
            "n_sentinel_excluded": counts["sentinel_numeric"],
            "n_censored_preserved": counts["censored_expression"],
            "n_true_zero_preserved": counts["true_zero"],
            "n_parse_error": counts["parse_error_text"] + counts["parse_error_bool"] + counts["non_finite"],
        }

    audit = {
        "row_conservation": {
            "n_raw": n_raw,
            "n_exact_duplicates_removed": n_exact_removed,
            "n_pk_conflict_quarantined": n_conflict_quarantined,
            "n_analysis_ready": len(final_rows),
            "conserved": (n_raw == len(final_rows) + n_exact_removed + n_conflict_quarantined),
        },
        "duplicate_policy": dup_policy,
        "primary_key_columns": pk_cols,
        "outlier_policy": {
            "method": settings.get("outlier_method", "iqr"),
            "action": settings.get("outlier_action", "flag"),
            "note": "默认仅标记不删除异常值，并在组间比较/描述统计中附带剔除异常值后的敏感性对照。",
        },
        "columns": col_audits,
    }
    return final_rows, audit, change_log


def _extract_numeric_series(
    rows: List[Dict[str, Any]],
    col: str,
    field_dict: Dict[str, Any],
) -> Tuple[List[Optional[float]], Dict[str, int]]:
    fcfg = field_dict.get(col, {})
    mtokens = {t.lower() for t in fcfg.get("missing_tokens", DEFAULT_MISSING_TOKENS)}
    svals = {float(v) for v in fcfg.get("sentinel_numeric", [])}
    out: List[Optional[float]] = []
    counts = Counter()
    for r in rows:
        val, tag = _parse_numeric_cell(r.get(col), mtokens, svals)
        out.append(val)
        counts[tag] += 1
    return out, dict(counts)


def _fmt_num(x: Any, digits: int = 4) -> str:
    if x is None:
        return "NA"
    if isinstance(x, (int, float)):
        if math.isnan(x):
            return "NaN"
        if math.isinf(x):
            return "inf" if x > 0 else "-inf"
        if x != 0.0 and abs(x) < 1e-3:
            return f"{x:.3e}"
        return f"{x:.{digits}f}"
    return str(x)


def _write_svg_boxplot(
    out_svg: Path,
    title: str,
    y_label: str,
    groups: Dict[str, List[float]],
) -> None:
    """生成零依赖、可直接在浏览器/评审工具预览的分组箱线图 SVG。"""
    names = list(groups.keys())
    all_vals = [v for vals in groups.values() for v in vals]
    if not names or not all_vals:
        return
    vmin, vmax = min(all_vals), max(all_vals)
    pad = (vmax - vmin) * 0.1 if vmax > vmin else 1.0
    ylo, yhi = vmin - pad, vmax + pad
    w, h = 760, 400
    ml, mr, mt, mb = 78, 30, 50, 72
    pw, ph = w - ml - mr, h - mt - mb

    def sy(v: float) -> float:
        return mt + ph - (v - ylo) / (yhi - ylo) * ph

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="28" text-anchor="middle" font-family="sans-serif" font-size="16" font-weight="bold" fill="#1e293b">{html.escape(title)}</text>',
        f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#475569" stroke-width="1.5"/>',
        f'<line x1="{ml}" y1="{mt+ph}" x2="{ml+pw}" y2="{mt+ph}" stroke="#475569" stroke-width="1.5"/>',
    ]
    for i in range(6):
        tv = ylo + (yhi - ylo) * i / 5.0
        yy = sy(tv)
        parts.append(f'<line x1="{ml-5}" y1="{yy:.1f}" x2="{ml+pw}" y2="{yy:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        parts.append(f'<text x="{ml-10}" y="{yy+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="11" fill="#475569">{_fmt_num(tv, 2)}</text>')

    parts.append(
        f'<text x="20" y="{mt + ph/2:.1f}" transform="rotate(-90 20 {mt + ph/2:.1f})" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#334155">{html.escape(y_label)}</text>'
    )
    colors = ["#2563eb", "#059669", "#d97706", "#dc2626", "#7c3aed", "#0891b2"]
    step = pw / max(1, len(names))
    bw = min(64.0, step * 0.48)
    for idx, nm in enumerate(names):
        vals = sorted(groups[nm])
        if not vals:
            continue
        cx = ml + step * (idx + 0.5)
        q1 = sc.quantile(vals, 0.25)
        med = sc.quantile(vals, 0.5)
        q3 = sc.quantile(vals, 0.75)
        iqr = q3 - q1
        wlo = min([v for v in vals if v >= q1 - 1.5 * iqr] or [vals[0]])
        whi = max([v for v in vals if v <= q3 + 1.5 * iqr] or [vals[-1]])
        col = colors[idx % len(colors)]
        parts.append(f'<line x1="{cx:.1f}" y1="{sy(wlo):.1f}" x2="{cx:.1f}" y2="{sy(whi):.1f}" stroke="{col}" stroke-width="1.6"/>')
        parts.append(f'<line x1="{cx-bw*0.28:.1f}" y1="{sy(wlo):.1f}" x2="{cx+bw*0.28:.1f}" y2="{sy(wlo):.1f}" stroke="{col}" stroke-width="1.6"/>')
        parts.append(f'<line x1="{cx-bw*0.28:.1f}" y1="{sy(whi):.1f}" x2="{cx+bw*0.28:.1f}" y2="{sy(whi):.1f}" stroke="{col}" stroke-width="1.6"/>')
        by = sy(q3)
        bh = max(1.5, sy(q1) - sy(q3))
        parts.append(f'<rect x="{cx-bw/2:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{col}" fill-opacity="0.22" stroke="{col}" stroke-width="1.8"/>')
        parts.append(f'<line x1="{cx-bw/2:.1f}" y1="{sy(med):.1f}" x2="{cx+bw/2:.1f}" y2="{sy(med):.1f}" stroke="#0f172a" stroke-width="2.2"/>')
        for v in vals:
            if v < q1 - 1.5 * iqr or v > q3 + 1.5 * iqr:
                parts.append(f'<circle cx="{cx:.1f}" cy="{sy(v):.1f}" r="3" fill="#dc2626" fill-opacity="0.75"/>')
        parts.append(f'<text x="{cx:.1f}" y="{mt+ph+22}" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#1e293b">{html.escape(str(nm)[:18])}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{mt+ph+38}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#64748b">n={len(vals)}</text>')

    parts.append("</svg>")
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    out_svg.write_text("\n".join(parts), encoding="utf-8")


def _write_svg_scatter(
    out_svg: Path,
    title: str,
    x_label: str,
    y_label: str,
    xs: List[float],
    ys: List[float],
    slope: Optional[float] = None,
    intercept: Optional[float] = None,
) -> None:
    if len(xs) < 2 or len(xs) != len(ys):
        return
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    px = (xmax - xmin) * 0.08 if xmax > xmin else 1.0
    py = (ymax - ymin) * 0.08 if ymax > ymin else 1.0
    xlo, xhi = xmin - px, xmax + px
    ylo, yhi = ymin - py, ymax + py
    w, h = 720, 420
    ml, mr, mt, mb = 78, 30, 50, 62
    pw, ph = w - ml - mr, h - mt - mb

    def sx(v: float) -> float:
        return ml + (v - xlo) / (xhi - xlo) * pw

    def sy(v: float) -> float:
        return mt + ph - (v - ylo) / (yhi - ylo) * ph

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="28" text-anchor="middle" font-family="sans-serif" font-size="16" font-weight="bold" fill="#1e293b">{html.escape(title)}</text>',
        f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#475569" stroke-width="1.5"/>',
        f'<line x1="{ml}" y1="{mt+ph}" x2="{ml+pw}" y2="{mt+ph}" stroke="#475569" stroke-width="1.5"/>',
    ]
    for i in range(6):
        tv = ylo + (yhi - ylo) * i / 5.0
        parts.append(f'<line x1="{ml}" y1="{sy(tv):.1f}" x2="{ml+pw}" y2="{sy(tv):.1f}" stroke="#f1f5f9" stroke-width="1"/>')
        parts.append(f'<text x="{ml-8}" y="{sy(tv)+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#475569">{_fmt_num(tv, 2)}</text>')
        tx = xlo + (xhi - xlo) * i / 5.0
        parts.append(f'<text x="{sx(tx):.1f}" y="{mt+ph+18}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#475569">{_fmt_num(tx, 2)}</text>')

    parts.append(f'<text x="{ml+pw/2:.1f}" y="{h-16}" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#334155">{html.escape(x_label)}</text>')
    parts.append(f'<text x="20" y="{mt+ph/2:.1f}" transform="rotate(-90 20 {mt+ph/2:.1f})" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#334155">{html.escape(y_label)}</text>')
    # 下采样避免超大散点 SVG 过于臃肿
    step = max(1, len(xs) // 800)
    for x, y in zip(xs[::step], ys[::step]):
        parts.append(f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="3" fill="#2563eb" fill-opacity="0.55"/>')
    if slope is not None and intercept is not None:
        lx1, lx2 = xmin, xmax
        ly1, ly2 = intercept + slope * lx1, intercept + slope * lx2
        parts.append(f'<line x1="{sx(lx1):.1f}" y1="{sy(ly1):.1f}" x2="{sx(lx2):.1f}" y2="{sy(ly2):.1f}" stroke="#dc2626" stroke-width="2"/>')
    parts.append("</svg>")
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    out_svg.write_text("\n".join(parts), encoding="utf-8")


def render_report_md(results_doc: Dict[str, Any]) -> str:
    """严格从 analysis_results.json 程序化渲染报告，确保 100% 数字一致。"""
    meta = results_doc["metadata"]
    audit = results_doc["cleaning_audit"]
    rc = audit["row_conservation"]
    lines = [
        f"# 统计分析与结果解读报告 — `{meta['case_id']}`",
        "",
        "## 1. 基本信息与可复现环境",
        f"- 数据来源：`{meta['source_path']}`",
        f"- 输入 SHA256：`{meta['source_sha256']}`",
        f"- Python 版本：`{meta['python_version'].splitlines()[0]}`",
        f"- 随机种子：`{meta['settings']['random_seed']}` | 显著性水平 α=`{meta['settings']['alpha']}` | 置信水平=`{meta['settings']['ci_level']}` | 多重比较校正=`{meta['settings']['multiple_comparison_method']}`",
        "",
        "## 2. 数据质量与清洗审计",
        f"- 原始记录数：**{rc['n_raw']}**",
        f"- 精确去重移除：**{rc['n_exact_duplicates_removed']}**",
        f"- 主键冲突整组隔离：**{rc['n_pk_conflict_quarantined']}**",
        f"- 最终进入分析记录数：**{rc['n_analysis_ready']}**（行守恒：`{rc['conserved']}`）",
        "",
        "| 字段 | 单位/口径 | 缺失数 | 哨兵剔除 | 删失保留 | 真值0保留 | 解析失败 |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for col, info in audit["columns"].items():
        lines.append(
            f"| `{col}` | `{info['unit']}` | {info['n_missing_total']} | {info['n_sentinel_excluded']} | {info['n_censored_preserved']} | {info['n_true_zero_preserved']} | {info['n_parse_error']} |"
        )

    sql_log = results_doc.get("sql_query_log") or []
    if sql_log:
        lines.extend(["", "### SQLite 只读查询日志"])
        for entry in sql_log:
            lines.append(f"- 状态：`{entry['status']}`，返回行数：`{entry.get('rows_returned', 'NA')}`，SQL：`{entry['sql']}`")

    lines.extend(["", "## 3. 统计分析结果"])
    for item in results_doc["analyses"]:
        aid = item["id"]
        atype = item["type"]
        lines.extend(["", f"### [{aid}] `{atype}`"])
        if atype == "descriptive":
            lines.append("| 字段 | 单位 | n | 缺失 | 均值 | SD | 中位数 | IQR | 均值CI | 偏度 | 峰度 |")
            lines.append("|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|")
            for col, blk in item["results"].items():
                ds = blk["stats"]
                ci = ds.get("mean_ci")
                ci_s = f"[{_fmt_num(ci[0])}, {_fmt_num(ci[1])}]" if ci else "NA"
                lines.append(
                    f"| `{col}` | `{blk['unit']}` | {ds.get('n',0)} | {blk['missing_count']} | {_fmt_num(ds.get('mean'))} | {_fmt_num(ds.get('sd_sample'))} | {_fmt_num(ds.get('median'))} | {_fmt_num(ds.get('iqr'))} | {ci_s} | {_fmt_num(ds.get('skewness_g1'))} | {_fmt_num(ds.get('excess_kurtosis_g2'))} |"
                )
        elif atype == "group_comparison":
            res = item["result"]
            pt = res.get("primary_test", {})
            es = pt.get("effect_size", {})
            lines.append(f"- 指标：`{item['outcome']}`（单位：`{item['unit']}`）按 `{item['group']}` 分组（k={res.get('k_groups')}）")
            lines.append(f"- 选择依据：{res.get('selection_rationale', '')}")
            lines.append(f"- 主检验：**{pt.get('test', 'NA')}**，统计量=`{_fmt_num(pt.get('statistic', pt.get('z_statistic')))}`，p=`{_fmt_num(pt.get('p_value'))}`")
            if es:
                es_v = es.get("value", es.get("omega_squared", es.get("eta_squared")))
                lines.append(f"- 效应量：**{es.get('name', 'NA')}** = `{_fmt_num(es_v)}`（{es.get('magnitude', '')}）")
            if pt.get("diff_ci"):
                lines.append(f"- 差值 {int(pt.get('ci_level',0.95)*100)}% CI：`[{_fmt_num(pt['diff_ci'][0])}, {_fmt_num(pt['diff_ci'][1])}]`（估计总体差异精度，非个体取值范围）")
            if item.get("outlier_sensitivity"):
                sens = item["outlier_sensitivity"]
                spt = sens.get("primary_test", {})
                lines.append(f"- 异常值敏感性对照（剔除 {sens.get('n_outliers_excluded', 0)} 个异常点）：`{spt.get('test', 'NA')}` p=`{_fmt_num(spt.get('p_value'))}`")
            pw = res.get("pairwise_posthoc") or []
            if pw:
                lines.extend(["", "| 配对比较 | 方法 | 原始 p | 校正后 p | 校正后显著 |", "|---|---|---:|---:|---|"])
                for pwi in pw:
                    lines.append(f"| {pwi['pair']} | {pwi['method']} | {_fmt_num(pwi['p_raw'])} | {_fmt_num(pwi['p_adjusted'])} | {pwi['significant_after_adjustment']} |")
        elif atype == "correlation":
            pe = item["pearson"]
            sp = item["spearman"]
            lines.append(f"- 变量：`{item['x']}` vs `{item['y']}`（n={pe.get('n', 'NA')}）")
            lines.append(f"- Pearson r = `{_fmt_num(pe.get('r'))}`，p = `{_fmt_num(pe.get('p_value'))}`，Fisher-z CI = `{[_fmt_num(v) for v in pe['r_ci_fisher_z']] if pe.get('r_ci_fisher_z') else 'NA'}`（{pe.get('magnitude','')}）")
            lines.append(f"- Spearman ρ = `{_fmt_num(sp.get('rho'))}`，p = `{_fmt_num(sp.get('p_value'))}`（{sp.get('magnitude','')}）")
        elif atype == "regression":
            res = item["result"]
            lines.append(f"- 目标：`{item['target']}` ~ `{' + '.join(item['features'])}`（n={res.get('n', 'NA')}）")
            if res.get("status") == "ok":
                lines.append(f"- R² = `{_fmt_num(res['r_squared'])}` | 调整 R² = `{_fmt_num(res['adj_r_squared'])}` | RMSE = `{_fmt_num(res['rmse'])}` | F = `{_fmt_num(res['f_statistic'])}` (p=`{_fmt_num(res['f_p_value'])}`)")
                lines.extend(["", "| 项 | 系数 | SE | t | p | 95% CI |", "|---|---:|---:|---:|---:|---|"])
                for c in res["coefficients"]:
                    lines.append(f"| `{c['term']}` | {_fmt_num(c['estimate'])} | {_fmt_num(c['std_error'])} | {_fmt_num(c['t_statistic'])} | {_fmt_num(c['p_value'])} | [{_fmt_num(c['ci_lower'])}, {_fmt_num(c['ci_upper'])}] |")
            else:
                lines.append(f"- 状态：`{res.get('status')}`（{res.get('note', '')}）")
        elif atype == "contingency":
            res = item["result"]
            if res.get("status") == "ok":
                lines.append(f"- 列联表：`{item['row']}` × `{item['col']}`（N={res['n_total']}），χ²=`{_fmt_num(res['statistic'])}`，df={res['df']}，p=`{_fmt_num(res['p_value'])}`，Cramér's V=`{_fmt_num(res['effect_size']['value'])}`")
                if res.get("fisher_exact"):
                    lines.append(f"- Fisher 精确检验（2×2）：p=`{_fmt_num(res['fisher_exact']['p_value'])}`；推荐主检验：**{res.get('recommended_primary')}**")
                if res.get("assumption_warning"):
                    lines.append(f"- 警告：{res['assumption_warning']}")
        elif atype == "paired_comparison":
            res = item["primary_test"]
            lines.append(f"- 配对比较：`{item['col_a']}` - `{item['col_b']}`，主检验：**{res.get('test')}**，p=`{_fmt_num(res.get('p_value'))}`")
        elif atype == "one_sample":
            res = item["result"]
            lines.append(f"- 单样本检验：`{item['column']}` vs μ₀={item['mu0']}，t=`{_fmt_num(res.get('statistic'))}`，p=`{_fmt_num(res.get('p_value'))}`")

    lines.extend([
        "",
        "## 4. 图表选择建议与产出",
    ])
    for ch in results_doc.get("chart_recommendations", []):
        lines.append(f"- `{ch['analysis_id']}`：推荐 **{ch['chart_type']}**（{ch['rationale']}），SVG：`{ch.get('svg_path', 'N/A')}`")

    lines.extend([
        "",
        "## 5. 结果解读与限制警示",
        "- 统计显著（`p < α`）不等同于“证明有效”或“具有实际/临床意义”，请结合效应量大小与置信区间宽度综合判断。",
        "- 未达显著（`p >= α`）仅表示当前样本证据不足以拒绝零假设，不能表述为“证明两组相等/无效”。",
        "- 置信区间衡量总体参数估计的不确定性，不代表单个观测值的取值范围（个体区间需使用预测区间）。",
    ])
    if results_doc.get("uncertainty_notes"):
        lines.append("- 本次分析识别的额外不确定性：")
        for note in results_doc["uncertainty_notes"]:
            lines.append(f"  - {note}")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="运行配置驱动的科研统计分析流水线")
    parser.add_argument("--plan", required=True, help="analysis_plan.json 路径")
    parser.add_argument("--out-dir", required=True, help="输出目录（通常为 /app/output）")
    args = parser.parse_args()

    plan_path = Path(args.plan)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    charts_dir = out_dir / "charts"

    settings = {
        "alpha": 0.05,
        "ci_level": 0.95,
        "multiple_comparison_method": "holm",
        "outlier_method": "iqr",
        "outlier_action": "flag",
        "duplicate_policy": "exact_dedup",
        "primary_key_columns": [],
        "random_seed": 42,
        "bootstrap_iterations": 2000,
    }
    settings.update(plan.get("settings") or {})
    field_dict = plan.get("field_dictionary") or {}

    headers, raw_rows, src_meta, sql_log = load_input_table(plan["input"])
    clean_rows, audit, change_log = clean_and_audit(headers, raw_rows, settings, field_dict)

    analyses_out: List[Dict[str, Any]] = []
    chart_recs: List[Dict[str, Any]] = []
    uncertainty_notes: List[str] = []

    for col, info in audit["columns"].items():
        if info["unit"] == "UNKNOWN_NEEDS_CONFIRMATION":
            uncertainty_notes.append(f"字段 `{col}` 未在数据字典中声明明确单位，报告暂标为 UNKNOWN_NEEDS_CONFIRMATION，请人工核实。")
        if info["n_missing_total"] > 0:
            uncertainty_notes.append(f"字段 `{col}` 存在 {info['n_missing_total']} 个缺失值，未做静默均值/0 填补。")
        if info["n_sentinel_excluded"] > 0:
            uncertainty_notes.append(f"字段 `{col}` 识别并隔离 {info['n_sentinel_excluded']} 个疑似哨兵值。")
        if info["n_censored_preserved"] > 0:
            uncertainty_notes.append(f"字段 `{col}` 存在 {info['n_censored_preserved']} 个删失表达式（如 <LOD），已保留未强行剥离符号。")

    alpha = float(settings["alpha"])
    ci_level = float(settings["ci_level"])
    mc_method = str(settings["multiple_comparison_method"])
    seed = int(settings["random_seed"])
    n_boot = int(settings["bootstrap_iterations"])
    out_method = str(settings["outlier_method"])

    for task in plan.get("analyses") or []:
        tid = task["id"]
        ttype = task["type"]

        if ttype == "descriptive":
            res_map: Dict[str, Any] = {}
            for ci_idx, col in enumerate(task.get("columns", [])):
                vals, tags = _extract_numeric_series(clean_rows, col, field_dict)
                valid_vals = [v for v in vals if v is not None]
                ds = sc.descriptive_stats(valid_vals, ci_level=ci_level, seed=seed + ci_idx, n_boot=n_boot)
                out_chk = sc.detect_outliers(valid_vals, method=out_method)
                sw = sc.shapiro_wilk(valid_vals) if len(valid_vals) <= 5000 else sc.dagostino_pearson_test(valid_vals)
                res_map[col] = {
                    "unit": audit["columns"].get(col, {}).get("unit", "UNKNOWN_NEEDS_CONFIRMATION"),
                    "missing_count": tags.get("missing_null", 0) + tags.get("missing_token", 0),
                    "sentinel_count": tags.get("sentinel_numeric", 0),
                    "stats": ds,
                    "outliers": out_chk,
                    "normality": sw,
                }
            analyses_out.append({"id": tid, "type": ttype, "results": res_map})

        elif ttype == "group_comparison":
            outcome = task["outcome"]
            group_col = task["group"]
            vals, _ = _extract_numeric_series(clean_rows, outcome, field_dict)
            grp_map: Dict[str, List[float]] = defaultdict(list)
            for r, v in zip(clean_rows, vals):
                if v is None:
                    continue
                gv = str(r.get(group_col, "")).strip()
                if gv.lower() in DEFAULT_MISSING_TOKENS:
                    continue
                grp_map[gv].append(v)
            grp_sorted = {k: grp_map[k] for k in sorted(grp_map.keys())}
            cmp_res = sc.auto_compare_groups(grp_sorted, alpha=alpha, ci_level=ci_level, mc_method=mc_method, seed=seed, n_boot=n_boot)

            # 敏感性对照：剔除每组 IQR/修正Z 异常值后重跑
            grp_no_out: Dict[str, List[float]] = {}
            n_excl_out = 0
            for k, gv_list in grp_sorted.items():
                ochk = sc.detect_outliers(gv_list, method=out_method)
                bad = set(ochk.get("outlier_indices", []))
                n_excl_out += len(bad)
                grp_no_out[k] = [x for i, x in enumerate(gv_list) if i not in bad]
            sens_cmp = None
            if n_excl_out > 0 and all(len(v) >= 2 for v in grp_no_out.values()):
                sres = sc.auto_compare_groups(grp_no_out, alpha=alpha, ci_level=ci_level, mc_method=mc_method, seed=seed, n_boot=n_boot)
                sens_cmp = {
                    "n_outliers_excluded": n_excl_out,
                    "method": out_method,
                    "primary_test": sres.get("primary_test"),
                }

            unit = audit["columns"].get(outcome, {}).get("unit", "UNKNOWN_NEEDS_CONFIRMATION")
            svg_file = charts_dir / f"{tid}_boxplot.svg"
            _write_svg_boxplot(svg_file, f"{outcome} by {group_col}", f"{outcome} ({unit})", grp_sorted)
            chart_recs.append({
                "analysis_id": tid,
                "chart_type": "分组箱线图（叠散点/异常点）",
                "rationale": "同时展示各组中位数、四分位距、样本量、偏态与离群点，避免柱状图掩盖分布形态。",
                "svg_path": str(svg_file.relative_to(out_dir)).replace("\\", "/"),
            })
            analyses_out.append({
                "id": tid,
                "type": ttype,
                "outcome": outcome,
                "group": group_col,
                "unit": unit,
                "result": cmp_res,
                "outlier_sensitivity": sens_cmp,
            })

        elif ttype == "paired_comparison":
            ca, cb = task["col_a"], task["col_b"]
            va, _ = _extract_numeric_series(clean_rows, ca, field_dict)
            vb, _ = _extract_numeric_series(clean_rows, cb, field_dict)
            pt = sc.paired_t_test(va, vb, ci_level=ci_level, labels=(ca, cb))
            wt = sc.wilcoxon_signed_rank(va, vb, ci_level=ci_level, labels=(ca, cb))
            norm_ok = (pt.get("normality_of_diffs", {}).get("p_value") or 0.0) >= alpha
            primary = pt if norm_ok else wt
            analyses_out.append({
                "id": tid,
                "type": ttype,
                "col_a": ca,
                "col_b": cb,
                "primary_test": primary,
                "sensitivity_tests": {"paired_t": pt, "wilcoxon_signed_rank": wt},
                "selection_rationale": "配对差值正态性通过选用 Paired t-test；否则选用非参数 Wilcoxon 符号秩检验。",
            })

        elif ttype == "one_sample":
            col = task["column"]
            mu0 = float(task.get("mu0", 0.0))
            vals, _ = _extract_numeric_series(clean_rows, col, field_dict)
            valid_vals = [v for v in vals if v is not None]
            res = sc.one_sample_t_test(valid_vals, mu0=mu0, ci_level=ci_level)
            wt = sc.wilcoxon_signed_rank(valid_vals, mu0=mu0, ci_level=ci_level)
            analyses_out.append({"id": tid, "type": ttype, "column": col, "mu0": mu0, "result": res, "nonparametric_sensitivity": wt})

        elif ttype == "correlation":
            xc, yc = task["x"], task["y"]
            vx, _ = _extract_numeric_series(clean_rows, xc, field_dict)
            vy, _ = _extract_numeric_series(clean_rows, yc, field_dict)
            pe = sc.correlation_pearson(vx, vy, ci_level=ci_level)
            sp = sc.correlation_spearman(vx, vy, ci_level=ci_level)
            pairs = [(a, b) for a, b in zip(vx, vy) if a is not None and b is not None]
            svg_file = charts_dir / f"{tid}_scatter.svg"
            if len(pairs) >= 2:
                ols1 = sc.ols_regression([[a] for a, _ in pairs], [b for _, b in pairs], [xc], ci_level=ci_level)
                sl = ols1["coefficients"][1]["estimate"] if ols1.get("status") == "ok" else None
                ic = ols1["coefficients"][0]["estimate"] if ols1.get("status") == "ok" else None
                _write_svg_scatter(svg_file, f"{yc} vs {xc}", xc, yc, [a for a, _ in pairs], [b for _, b in pairs], sl, ic)
            chart_recs.append({
                "analysis_id": tid,
                "chart_type": "散点图 + 拟合趋势线",
                "rationale": "检验线性关系、离群杠杆点与潜在非线性模式，防止单靠 r 值掩盖曲率。",
                "svg_path": str(svg_file.relative_to(out_dir)).replace("\\", "/"),
            })
            analyses_out.append({"id": tid, "type": ttype, "x": xc, "y": yc, "pearson": pe, "spearman": sp})

        elif ttype == "regression":
            feats = list(task["features"])
            target = task["target"]
            f_series = [_extract_numeric_series(clean_rows, f, field_dict)[0] for f in feats]
            t_series, _ = _extract_numeric_series(clean_rows, target, field_dict)
            x_rows = [[f_series[j][i] for j in range(len(feats))] for i in range(len(clean_rows))]
            res = sc.ols_regression(x_rows, t_series, feats, ci_level=ci_level)
            analyses_out.append({"id": tid, "type": ttype, "features": feats, "target": target, "result": res})

        elif ttype == "contingency":
            rc_name, cc_name = task["row"], task["col"]
            counts_2d: Counter = Counter()
            rset, cset = set(), set()
            for r in clean_rows:
                rv = str(r.get(rc_name, "")).strip()
                cv = str(r.get(cc_name, "")).strip()
                if rv.lower() in DEFAULT_MISSING_TOKENS or cv.lower() in DEFAULT_MISSING_TOKENS:
                    continue
                rset.add(rv)
                cset.add(cv)
                counts_2d[(rv, cv)] += 1
            rlabels = sorted(rset)
            clabels = sorted(cset)
            mat = [[counts_2d[(rv, cv)] for cv in clabels] for rv in rlabels]
            res = sc.contingency_chi2(mat, rlabels, clabels, ci_level=ci_level)
            analyses_out.append({"id": tid, "type": ttype, "row": rc_name, "col": cc_name, "result": res})

    results_doc: Dict[str, Any] = {
        "schema_version": "1.0",
        "metadata": {
            "case_id": plan.get("case_id", "unknown_case"),
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "source_path": src_meta["source_path"],
            "source_sha256": src_meta["source_sha256"],
            "source_type": src_meta["source_type"],
            "engine_version": sc.__version__,
            "python_version": sys.version,
            "platform": platform.platform(),
            "settings": settings,
        },
        "cleaning_audit": audit,
        "sql_query_log": sql_log,
        "analyses": analyses_out,
        "chart_recommendations": chart_recs,
        "uncertainty_notes": uncertainty_notes,
    }

    (out_dir / "analysis_results.json").write_text(json.dumps(results_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "cleaning_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "sql_query_log.json").write_text(json.dumps(sql_log, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "chart_recommendations.json").write_text(json.dumps(chart_recs, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "plan_applied.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "change_log.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in change_log) + ("\n" if change_log else ""),
        encoding="utf-8",
    )
    report_md = render_report_md(results_doc)
    (out_dir / "analysis_report.md").write_text(report_md, encoding="utf-8")

    # 输出产物哈希清单与复跑命令
    artifact_files = [
        "analysis_results.json",
        "analysis_report.md",
        "cleaning_audit.json",
        "sql_query_log.json",
        "chart_recommendations.json",
        "plan_applied.json",
        "change_log.jsonl",
    ]
    hashes = {fn: sha256_file(out_dir / fn) for fn in artifact_files if (out_dir / fn).exists()}
    manifest = {
        "case_id": plan.get("case_id", "unknown_case"),
        "source_path": src_meta["source_path"],
        "source_sha256": src_meta["source_sha256"],
        "python_version": sys.version,
        "engine_version": sc.__version__,
        "random_seed": seed,
        "output_hashes": hashes,
        "replay_command": f"python3 scripts/analyze_pipeline.py --plan {plan_path} --out-dir {out_dir}",
    }
    (out_dir / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({"status": "ok", "out_dir": str(out_dir), "n_analyses": len(analyses_out), "n_charts": len(chart_recs)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
