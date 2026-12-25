#!/usr/bin/env python3
"""统计分析结果独立核验器（纯标准库，ERROR 阻断 exit 1 / WARNING 放行 exit 0）。"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from case_adapter import extract_contract_spec  # noqa: E402

FORBIDDEN_SQL_RE = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|VACUUM)\b", re.I)
PROSE_OR_LOG = {"report.md", "analysis_report.md", "run.log"}
LEGACY_ALIASES = ("analysis_results.json", "analysis_report.md")
REQ_FILES = (
    "raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "analysis_evidence.json",
    "report.md", "cleaning_audit.json", "sql_query_log.json", "run_manifest.json",
    "plan_applied.json", "change_log.jsonl", "run.log",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _fmt(x: Any, d: int = 4) -> str:
    if x is None:
        return "NA"
    if isinstance(x, (int, float)):
        if math.isnan(x):
            return "NaN"
        if math.isinf(x):
            return "inf" if x > 0 else "-inf"
        return f"{x:.3e}" if (x != 0.0 and abs(x) < 1e-3) else f"{x:.{d}f}"
    return str(x)


def _fin(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _chk_p(val: Any, lbl: str, errs: List[str]) -> None:
    if val is not None and (not _fin(val) or not (-1e-12 <= val <= 1.0 + 1e-12)):
        errs.append(f"p 越界: {lbl}={val}")


def _chk_df(val: Any, lbl: str, errs: List[str]) -> None:
    if val is not None and (not _fin(val) or val < -1e-12):
        errs.append(f"df 非法: {lbl}={val}")


def _chk_n(val: Any, n_ready: Any, lbl: str, errs: List[str]) -> None:
    if isinstance(val, int) and isinstance(n_ready, int) and not (0 <= val <= n_ready):
        errs.append(f"n 不符: {lbl}={val}>{n_ready}")


def _chk_ci(ci: Any, lbl: str, errs: List[str]) -> None:
    if ci is None:
        return
    if not isinstance(ci, list) or len(ci) != 2:
        errs.append(f"CI 格式非法: {lbl}={ci}")
        return
    lo, hi = ci
    if lo is not None and hi is not None and not (_fin(lo) and _fin(hi) and lo <= hi + 1e-12):
        errs.append(f"CI 越界: {lbl}={ci}")


def _is_zero(val: Any) -> bool:
    if val is None or isinstance(val, bool):
        return False
    s = str(val).strip().replace("−", "-").replace("\u00a0", "").replace(" ", "")
    try:
        f = float(s) if s else math.nan
    except ValueError:
        return False
    return math.isfinite(f) and f == 0.0


def _finalize(checks: List[Dict[str, Any]]) -> Dict[str, Any]:
    errs = [c["check"] for c in checks if c["severity"] == "error" and not c["passed"]]
    warns = [c["check"] for c in checks if c["severity"] == "warning" and not c["passed"]]
    return {"overall_passed": not errs, "error_count": len(errs), "warning_count": len(warns), "errors": errs, "warnings": warns, "checks": checks}


def _check_report(report_text: str, rc: Dict[str, Any], analyses: List[Dict[str, Any]]) -> tuple[List[str], List[str]]:
    errs, warns = [], []
    for lbl, key in (("原始记录数", "n_raw"), ("精确去重移除", "n_exact_duplicates_removed"), ("主键冲突整组隔离", "n_pk_conflict_quarantined"), ("最终进入分析记录数", "n_analysis_ready")):
        exp = rc.get(key)
        if not isinstance(exp, int) or f"{lbl}：**{exp}**" in report_text:
            continue
        m = re.search(rf"{re.escape(lbl)}[：:\s*`_]*(-?\d+)", report_text)
        if not m:
            errs.append(f"报告缺少 {lbl}({exp})")
        elif int(m.group(1)) == exp:
            warns.append(f"{lbl} 格式非标准")
        else:
            errs.append(f"报告 {lbl} 不符: {m.group(1)}!={exp}")
    for item in analyses:
        aid = item.get("id", "")
        idx = report_text.find(f"### [{aid}]")
        exact = idx >= 0
        if not exact:
            idx = report_text.find(f"[{aid}]")
        if idx < 0:
            errs.append(f"缺章节 [{aid}]")
            continue
        if not exact:
            warns.append(f"[{aid}] 标题非标准")
        m_end = re.search(r"\n#{2,3}\s+", report_text[idx + 1 :])
        sec = report_text[idx : idx + 1 + m_end.start()] if m_end else report_text[idx:]
        spec = None
        if item.get("type") == "group_comparison":
            val = ((item.get("result") or {}).get("primary_test") or {}).get("p_value")
            spec = ("p", val, f"p=`{_fmt(val)}`", r"\bp\s*[=≈]\s*`?\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", max(1e-3, 0.02 * abs(val)) if _fin(val) else 0.0, True)
        elif item.get("type") == "correlation":
            val = (item.get("pearson") or {}).get("r")
            spec = ("Pearson r", val, f"Pearson r = `{_fmt(val)}`", r"Pearson\s+r\s*[=≈]\s*`?\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", 0.005, False)
        if not spec or spec[2] in sec:
            continue
        nm, exp, _, pat, tol, allow_lt = spec
        if exp is None:
            (warns if re.search(r"\b(NA|N/A|None)\b", sec) else errs).append(f"[{aid}] {nm} NA 格式" if re.search(r"\b(NA|N/A|None)\b", sec) else f"[{aid}] {nm} 缺 NA")
        elif any(_fin(float(x)) and abs(float(x) - exp) <= tol for x in re.findall(pat, sec, re.I)):
            warns.append(f"[{aid}] {nm} 轻微格式/舍入差异")
        elif allow_lt and any(float(b) <= 0.01 and exp < float(b) for b in re.findall(r"\bp\s*<\s*`?\s*([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)", sec, re.I)):
            warns.append(f"[{aid}] {nm} 阈值写法")
        else:
            errs.append(f"[{aid}] {nm} 与 JSON 不符(期望 `{_fmt(exp)}`)")
    return errs, warns


def _check_stats(doc: Dict[str, Any], n_ready: Any) -> List[str]:
    errs: List[str] = []
    g_alpha = float(((doc.get("metadata") or {}).get("settings") or {}).get("alpha", 0.05))
    for item in doc.get("analyses") or []:
        aid, atype = item.get("id", "?"), item.get("type")
        if atype == "descriptive":
            for col, blk in (item.get("results") or {}).items():
                ds = blk.get("stats") or {}
                _chk_n(ds.get("n"), n_ready, f"{aid}.{col}.n", errs)
                _chk_ci(ds.get("mean_ci"), f"{aid}.{col}.mean_ci", errs)
                _chk_ci(ds.get("median_ci_bootstrap"), f"{aid}.{col}.median_ci", errs)
                _chk_p((blk.get("normality") or {}).get("p_value"), f"{aid}.{col}.norm.p", errs)
        elif atype == "group_comparison":
            res = item.get("result") or {}
            pt, es, k_g = res.get("primary_test") or {}, (res.get("primary_test") or {}).get("effect_size") or {}, res.get("k_groups") or 0
            eff_a = float(res.get("alpha", g_alpha))
            _chk_n(pt.get("n_total"), n_ready, f"{aid}.n", errs)
            _chk_p(pt.get("p_value"), f"{aid}.p", errs)
            for dk in ("df", "df1", "df2"):
                _chk_df(pt.get(dk), f"{aid}.{dk}", errs)
            _chk_ci(pt.get("diff_ci"), f"{aid}.diff_ci", errs)
            for ek, lo in (("eta_squared", -1e-9), ("eta_squared_H", -1e-9), ("omega_squared", -1.0)):
                if _fin(es.get(ek)) and not (lo <= es[ek] <= 1.0 + 1e-9):
                    errs.append(f"效应量越界: {aid}.{ek}={es[ek]}")
            for pw in res.get("pairwise_posthoc") or []:
                pr, pa, lbl = pw.get("p_raw"), pw.get("p_adjusted"), f"{aid}.{pw.get('pair')}"
                _chk_p(pr, f"{lbl}.p_raw", errs); _chk_p(pa, f"{lbl}.p_adj", errs); _chk_df(pw.get("df"), f"{lbl}.df", errs)
                if pr is not None and pa is not None and pa + 1e-12 < pr:
                    errs.append(f"校正 p < 原始 p: {lbl} ({pa}<{pr})")
                if k_g >= 3 and pw.get("significant_after_adjustment") is True:
                    mc = str(pw.get("mc_method") or res.get("mc_method") or "").strip().lower()
                    if mc in ("", "none", "uncorrected", "raw"):
                        errs.append(f"未校正多重比较声称显著: {lbl}")
                    if not _fin(pa) or pa >= eff_a + 1e-12:
                        errs.append(f"校正 p 未显著却声称显著: {lbl} (p_adj={pa}, alpha={eff_a})")
        elif atype == "correlation":
            pe, sp = item.get("pearson") or {}, item.get("spearman") or {}
            _chk_n(pe.get("n"), n_ready, f"{aid}.n", errs)
            _chk_p(pe.get("p_value"), f"{aid}.pearson.p", errs); _chk_p(sp.get("p_value"), f"{aid}.spearman.p", errs)
            _chk_ci(pe.get("r_ci_fisher_z"), f"{aid}.ci", errs)
            if pe.get("r") is not None and abs(pe["r"]) > 1.0 + 1e-12:
                errs.append(f"Pearson r 越界: {pe['r']}")
            if sp.get("rho") is not None and abs(sp["rho"]) > 1.0 + 1e-12:
                errs.append(f"Spearman rho 越界: {sp['rho']}")
        elif atype == "regression":
            res = item.get("result") or {}
            if res.get("status") == "ok":
                _chk_n(res.get("n"), n_ready, f"{aid}.n", errs)
                r2 = res.get("r_squared")
                if not _fin(r2) or not (-1e-9 <= r2 <= 1.0 + 1e-9):
                    errs.append(f"R² 越界: {aid}={r2}")
                _chk_p(res.get("f_p_value"), f"{aid}.f_p", errs)
                for c in res.get("coefficients") or []:
                    _chk_p(c.get("p_value"), f"{aid}.{c.get('term')}.p", errs)
                    _chk_ci([c.get("ci_lower"), c.get("ci_upper")], f"{aid}.{c.get('term')}.ci", errs)
        elif atype == "contingency":
            res = item.get("result") or {}
            _chk_n(res.get("n_total"), n_ready, f"{aid}.n", errs); _chk_df(res.get("df"), f"{aid}.df", errs); _chk_p(res.get("p_value"), f"{aid}.p", errs)
            cv = (res.get("effect_size") or {}).get("value")
            if _fin(cv) and not (-1e-9 <= cv <= 1.0 + 1e-9):
                errs.append(f"Cramér's V 越界: {aid}={cv}")
            if res.get("fisher_exact"):
                _chk_p(res["fisher_exact"].get("p_value"), f"{aid}.fisher.p", errs)
        elif atype == "paired_comparison":
            _chk_p((item.get("primary_test") or {}).get("p_value"), f"{aid}.p", errs)
        elif atype == "one_sample":
            _chk_p((item.get("result") or {}).get("p_value"), f"{aid}.p", errs)
    return errs


def verify_directory(out_dir: Path, case_json: Path | None = None, result_json: Path | None = None) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, details: str = "", sev: str = "error") -> None:
        checks.append({"check": name, "passed": bool(ok), "severity": sev, "details": details})

    miss = [fn for fn in REQ_FILES if not (out_dir / fn).exists()]
    add("required_artifacts_present", not miss, f"缺失: {miss}" if miss else "核心产物齐全")
    if miss:
        return _finalize(checks)
    miss_alias = [fn for fn in LEGACY_ALIASES if not (out_dir / fn).exists()]
    if miss_alias:
        add("legacy_alias_artifacts", False, f"缺兼容别名: {miss_alias}", "warning")

    try:
        doc = json.loads((out_dir / "analysis_evidence.json").read_text(encoding="utf-8"))
        audit = json.loads((out_dir / "cleaning_audit.json").read_text(encoding="utf-8"))
        sql_log = json.loads((out_dir / "sql_query_log.json").read_text(encoding="utf-8"))
        manifest = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))
        plan_doc = json.loads((out_dir / "plan_applied.json").read_text(encoding="utf-8"))
        report_text = (out_dir / "report.md").read_text(encoding="utf-8")
        for ln in (out_dir / "change_log.jsonl").read_text(encoding="utf-8").splitlines():
            if ln.strip():
                json.loads(ln)
        add("artifacts_valid_utf8_json", True, "JSON/JSONL 解析正常")
    except Exception as exc:
        add("artifacts_valid_utf8_json", False, f"{type(exc).__name__}: {exc}")
        return _finalize(checks)

    src_p, exp_sha = Path(manifest.get("source_path", "")), manifest.get("source_sha256")
    add("input_immutability_sha256", src_p.exists() and bool(exp_sha) and sha256_file(src_p) == exp_sha,
        "输入 SHA256 一致" if (src_p.exists() and exp_sha and sha256_file(src_p) == exp_sha) else f"输入篡改或不可访问: {src_p}")

    bad_h, prose_h = [], []
    for fn, eh in (manifest.get("output_hashes") or {}).items():
        fp = out_dir / fn
        if not fp.exists():
            bad_h.append(f"{fn}(missing)")
        elif sha256_file(fp) != eh:
            (prose_h if fn in PROSE_OR_LOG else bad_h).append(fn)
    add("output_hashes_match_manifest", not bad_h, f"核心哈希不符: {bad_h}" if bad_h else "核心哈希一致")
    if prose_h:
        add("prose_manifest_hash_drift", False, f"报告/日志哈希漂移: {prose_h}", "warning")

    rc = audit.get("row_conservation", {})
    n_raw, n_dup, n_quar, n_ready = rc.get("n_raw"), rc.get("n_exact_duplicates_removed"), rc.get("n_pk_conflict_quarantined"), rc.get("n_analysis_ready")
    with (out_dir / "raw_snapshot.csv").open("r", encoding="utf-8", newline="") as rf:
        raw_n = max(0, sum(1 for _ in csv.reader(rf)) - 1)
    with (out_dir / "cleaned.csv").open("r", encoding="utf-8", newline="") as cf:
        clean_rows = list(csv.DictReader(cf))
    with (out_dir / "row_quality.csv").open("r", encoding="utf-8", newline="") as qf:
        rq = list(csv.DictReader(qf))
    ok_rc = (
        all(isinstance(v, int) for v in (n_raw, n_dup, n_quar, n_ready)) and n_ready >= 0
        and n_raw == n_ready + n_dup + n_quar and raw_n == n_raw and len(clean_rows) == n_ready
        and sum(1 for r in rq if r.get("disposition") == "kept") == n_ready
        and sum(1 for r in rq if r.get("disposition") == "dedup_removed") == n_dup
        and sum(1 for r in rq if r.get("disposition") == "pk_conflict_quarantined") == n_quar
    )
    add("row_conservation", ok_rc, f"raw={n_raw}({raw_n}), ready={n_ready}({len(clean_rows)}), dup={n_dup}, quar={n_quar}")

    z_errs, fdict = [], plan_doc.get("field_dictionary") or {}
    for col, ci in (audit.get("columns") or {}).items():
        if ci.get("role") not in ("numeric_outcome", "numeric_predictor") or 0.0 in {float(v) for v in (fdict.get(col) or {}).get("sentinel_numeric", [])}:
            continue
        cz = sum(1 for r in clean_rows if _is_zero(r.get(col)))
        if cz > 0 and int(ci.get("n_true_zero_preserved", 0)) < cz:
            z_errs.append(f"{col}: csv={cz} > audit={ci.get('n_true_zero_preserved', 0)}")
    add("true_zero_not_swallowed", not z_errs, f"真值 0 被吞: {z_errs}" if z_errs else "真值 0 均保留")

    st_errs = _check_stats(doc, n_ready)
    add("statistical_sanity_bounds", not st_errs, "; ".join(st_errs) if st_errs else "统计边界合法")

    rep_errs, rep_warns = _check_report(report_text, rc, doc.get("analyses") or [])
    add("report_matches_json_results", not rep_errs, "; ".join(rep_errs) if rep_errs else "报告核心数字一致")
    if rep_warns:
        add("report_formatting_minor", False, "; ".join(rep_warns), "warning")

    ch_miss, cb_back = [], (doc.get("chart_backend") or {}).get("backend")
    cr_p = out_dir / "chart_recommendations.json"
    if cr_p.exists():
        try:
            crec = json.loads(cr_p.read_text(encoding="utf-8"))
            cb_back = (crec.get("chart_backend") or {}).get("backend") or cb_back if isinstance(crec, dict) else cb_back
            items = crec.get("charts", []) if isinstance(crec, dict) else (crec if isinstance(crec, list) else [])
            for ch in items:
                rels = list((ch.get("files") or {}).values()) or ([ch["svg_path"]] if ch.get("svg_path") else [])
                ch_miss.extend(r for r in rels if not (out_dir / r).exists())
        except Exception as exc:
            ch_miss.append(f"parse_error:{exc}")
    add("chart_files_exist", not ch_miss, f"缺失图表: {ch_miss}" if ch_miss else "图表文件齐全")
    if cb_back == "stdlib_svg_fallback":
        add("chart_backend_degraded", False, "缺 matplotlib，已降级为 SVG（非致命）", "warning")

    bad_sql = [str(e.get("sql", ""))[:120] for e in sql_log if e.get("mode") != "read_only" or FORBIDDEN_SQL_RE.search(str(e.get("sql", "")))]
    add("sql_queries_read_only", not bad_sql, f"危险 SQL: {bad_sql}" if bad_sql else "无写操作 SQL")

    if case_json and result_json:
        if not case_json.exists() or not result_json.exists():
            add("output_contract_completeness", False, "case.json 或 result.json 不存在")
        else:
            cdata = json.loads(case_json.read_text(encoding="utf-8"))
            rdata = json.loads(result_json.read_text(encoding="utf-8"))
            exp_cid, req_k, opt_k, _ = extract_contract_spec(cdata)
            c_errs, c_warns = [], []
            has_cid = bool(cdata.get("case_id") or cdata.get("id"))
            if has_cid and rdata.get("case_id") != exp_cid:
                c_errs.append(f"case_id 不匹配: {rdata.get('case_id')}!={exp_cid}")
            if miss_req := [k for k in req_k if k not in rdata]:
                c_errs.append(f"缺必交契约键: {miss_req}")
            if miss_opt := [k for k in opt_k if k not in rdata]:
                c_warns.append(f"缺可选契约键: {miss_opt}")
            cv_p = out_dir / "contract_values.json"
            if cv_p.exists():
                cv_doc = json.loads(cv_p.read_text(encoding="utf-8"))
                if has_cid and cv_doc.get("case_id") != exp_cid:
                    c_errs.append(f"contract_values case_id 不匹配: {cv_doc.get('case_id')}!={exp_cid}")
                cv_f = cv_doc.get("fields") or {}
                if cv_miss := [k for k in req_k if k not in cv_f]:
                    c_errs.append(f"contract_values 缺必交键: {cv_miss}")
                if unres := [k for k, v in cv_f.items() if isinstance(v, dict) and v.get("provenance") == "unresolved"]:
                    c_warns.append(f"unresolved 待确认: {unres}")
            add("output_contract_completeness", not c_errs, "; ".join(c_errs) if c_errs else "case_id 与必交契约键齐全")
            if c_warns:
                add("output_contract_optional_or_unresolved", False, "; ".join(c_warns), "warning")
    return _finalize(checks)


def main() -> int:
    ap = argparse.ArgumentParser(description="独立核验统计分析输出产物与契约完整性")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--case-json", default=None)
    ap.add_argument("--result-json", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    rep = verify_directory(Path(args.out_dir), Path(args.case_json) if args.case_json else None, Path(args.result_json) if args.result_json else None)
    txt = json.dumps(rep, ensure_ascii=False, indent=2)
    if args.out:
        op = Path(args.out); op.parent.mkdir(parents=True, exist_ok=True); op.write_text(txt, encoding="utf-8")
    print(txt)
    return 0 if rep["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
