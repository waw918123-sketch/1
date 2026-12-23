#!/usr/bin/env python3
"""配置驱动与 --auto 一键端到端的科研统计分析与结果解读流水线。

纯 Python 3 标准库实现核心计算与报告；优先检测 matplotlib 输出 300dpi PNG + PDF(Type 42) + SVG，
无 matplotlib 时自动降级为纯标准库 SVG 并诚实标注限制。

用法：
  # 一键端到端（推荐给 DeepSeek Harness）
  python3 -B scripts/analyze_pipeline.py --auto --input-dir /input --out-dir /app/output --work-dir /app/work
  # 声明式计划复跑
  python3 -B scripts/analyze_pipeline.py --plan /app/work/analysis_plan.json --out-dir /app/output
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import platform
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import inspect_inputs as ii  # noqa: E402
import render_charts as rc_mod  # noqa: E402
import stats_core as sc  # noqa: E402
from verify_analysis import verify_directory  # noqa: E402

DEFAULT_MISSING_TOKENS = ii.MISSING_TOKENS
ID_NAME_RE = re.compile(r"(^id$|_id$|^sample(_?id)?$|^record(_?id)?$|^subject(_?id)?$|^row(_?id)?$|^index$|^idx$)", re.IGNORECASE)
PAIR_PRE_RE = re.compile(r"^(pre|before|baseline)[_\-](.+)$", re.IGNORECASE)
PAIR_POST_RE = re.compile(r"^(post|after|followup)[_\-](.+)$", re.IGNORECASE)


def sha256_file(path: Path) -> str:
    return ii.sha256_file(path)


def _detect_encoding_text(path: Path, pref: str = "auto") -> Tuple[str, str]:
    if pref and pref != "auto":
        return pref, path.read_bytes().decode(pref, errors="replace")
    enc, _, text = ii.detect_encoding(path)
    return enc, text


def _detect_delimiter(lines: List[str], suffix: str, pref: str = "auto") -> str:
    if pref and pref != "auto":
        return pref
    return ii.detect_delimiter(lines, suffix)


def load_input_table(inp_cfg: Dict[str, Any]) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    """只读加载 CSV/TSV/TXT/JSON 或 SQLite 数据表，并返回元数据与 SQL 日志。"""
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
                        "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name LIMIT 1"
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
    rows = [{(k.strip() if k else k): v for k, v in raw_r.items() if k is not None} for raw_r in reader]
    meta["encoding"] = enc
    meta["delimiter"] = delim
    return headers, rows, meta, sql_log


def _parse_numeric_cell(val: Any, missing_tokens: set, sentinel_vals: set) -> Tuple[Optional[float], str]:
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
            change_log.append({"row_index": idx, "action": "dedup_exact_removed", "reason": "与先前记录完全一致（去首尾空白）"})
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
                    "reason": "主键相同但非主键字段存在冲突，整组隔离避免误删真实差异",
                })
        final_rows = deduped

    col_audits: Dict[str, Any] = {}
    for h in headers:
        fcfg = field_dict.get(h, {})
        mtokens = {t.lower() for t in fcfg.get("missing_tokens", DEFAULT_MISSING_TOKENS)}
        svals = {float(v) for v in fcfg.get("sentinel_numeric", [])}
        counts: Counter = Counter()
        role = fcfg.get("role", "auto")
        if role in ("numeric_outcome", "numeric_predictor", "auto"):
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
            "note": "默认仅标记不删除异常值，并同步披露去异常前/后与参数/非参数敏感性对照。",
        },
        "columns": col_audits,
    }
    return final_rows, audit, change_log


def _extract_numeric_series(rows: List[Dict[str, Any]], col: str, field_dict: Dict[str, Any]) -> Tuple[List[Optional[float]], Dict[str, int]]:
    fcfg = field_dict.get(col, {})
    mtokens = {t.lower() for t in fcfg.get("missing_tokens", DEFAULT_MISSING_TOKENS)}
    svals = {float(v) for v in fcfg.get("sentinel_numeric", [])}
    out: List[Optional[float]] = []
    counts: Counter = Counter()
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


def _significance_vs_practical(p_val: Any, alpha: float, es_mag: str = "") -> str:
    if p_val is None or not isinstance(p_val, (int, float)) or not math.isfinite(p_val):
        return "无法判定统计显著性（缺少有效 p 值），请核查样本量与方差。"
    if p_val < alpha:
        return f"统计显著（p={_fmt_num(p_val)} < α={alpha}），但不可表述为“证明有效”；实际/科研意义须结合效应量（{es_mag or '见上'}）与置信区间宽度综合判断。"
    return f"未达统计显著（p={_fmt_num(p_val)} >= α={alpha}），仅表明当前样本证据不足以拒绝零假设，不能表述为“证明两组相等/无效”。"


def render_report_md(results_doc: Dict[str, Any]) -> str:
    meta = results_doc["metadata"]
    audit = results_doc["cleaning_audit"]
    rc = audit["row_conservation"]
    cb = results_doc.get("chart_backend", {})
    lines = [
        f"# 统计分析与结果解读报告 — `{meta['case_id']}`",
        "",
        "## 1. 基本信息与可复现环境",
        f"- 数据来源：`{meta['source_path']}`",
        f"- 输入 SHA256：`{meta['source_sha256']}`",
        f"- Python 版本：`{meta['python_version'].splitlines()[0]}` | 图表后端：`{cb.get('backend', 'unknown')}`（格式：`{', '.join(cb.get('formats', []))}`）",
        f"- 随机种子：`{meta['settings']['random_seed']}` | α=`{meta['settings']['alpha']}` | 置信水平=`{meta['settings']['ci_level']}` | 多重比较校正=`{meta['settings']['multiple_comparison_method']}`",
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
            lines.append(f"- 状态：`{entry['status']}`，模式：`{entry.get('mode')}`，返回行数：`{entry.get('rows_returned', 'NA')}`，SQL：`{entry['sql']}`")

    lines.extend(["", "## 3. 统计分析结果"])
    alpha = float(meta["settings"]["alpha"])
    for item in results_doc["analyses"]:
        aid = item["id"]
        atype = item["type"]
        lines.extend(["", f"### [{aid}] `{atype}`"])
        if atype == "descriptive":
            lines.append("| 字段 | 单位 | n | 缺失 | 均值 | SD | 中位数 | IQR | 均值CI | 偏度 | 峰度 | Shapiro-Wilk p |")
            lines.append("|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|")
            for col, blk in item["results"].items():
                ds = blk["stats"]
                ci = ds.get("mean_ci")
                ci_s = f"[{_fmt_num(ci[0])}, {_fmt_num(ci[1])}]" if ci else "NA"
                np_val = (blk.get("normality") or {}).get("p_value")
                lines.append(
                    f"| `{col}` | `{blk['unit']}` | {ds.get('n',0)} | {blk['missing_count']} | {_fmt_num(ds.get('mean'))} | {_fmt_num(ds.get('sd_sample'))} | {_fmt_num(ds.get('median'))} | {_fmt_num(ds.get('iqr'))} | {ci_s} | {_fmt_num(ds.get('skewness_g1'))} | {_fmt_num(ds.get('excess_kurtosis_g2'))} | {_fmt_num(np_val)} |"
                )
        elif atype == "group_comparison":
            res = item["result"]
            pt = res.get("primary_test", {})
            es = pt.get("effect_size", {})
            es_v = es.get("value", es.get("omega_squared", es.get("eta_squared")))
            es_mag = es.get("magnitude", "")
            lines.append(f"- 指标：`{item['outcome']}`（单位：`{item['unit']}`）按 `{item['group']}` 分组（k={res.get('k_groups')}）")
            lines.append(f"- 选择依据：{res.get('selection_rationale', '')}")
            lines.append(f"- 主检验：**{pt.get('test', 'NA')}**，统计量=`{_fmt_num(pt.get('statistic', pt.get('z_statistic')))}`，p=`{_fmt_num(pt.get('p_value'))}`")
            if es:
                lines.append(f"- 效应量：**{es.get('name', 'NA')}** = `{_fmt_num(es_v)}`（{es_mag}）")
            if pt.get("diff_ci"):
                lines.append(f"- 差值 {int(pt.get('ci_level',0.95)*100)}% 置信区间：`[{_fmt_num(pt['diff_ci'][0])}, {_fmt_num(pt['diff_ci'][1])}]`（估计总体差异精度，**非个体观测取值范围**）")
            lines.append(f"- 统计显著 vs 实际意义：{_significance_vs_practical(pt.get('p_value'), alpha, es_mag)}")
            # 敏感性对照（去异常前/后 + 参数 vs 非参数）
            sens_tests = res.get("sensitivity_tests") or {}
            lines.extend(["", "#### 敏感性对照（参数 vs 非参数 / 去异常前 vs 去异常后）", "| 对照方案 | 检验方法 | p 值 |", "|---|---|---:|"])
            for sname, sres in sens_tests.items():
                if isinstance(sres, dict):
                    lines.append(f"| `{sname}` | {sres.get('test', 'NA')} | {_fmt_num(sres.get('p_value'))} |")
            if item.get("outlier_sensitivity"):
                osens = item["outlier_sensitivity"]
                spt = osens.get("primary_test") or {}
                lines.append(f"| 去异常值后（剔除 {osens.get('n_outliers_excluded',0)} 点） | {spt.get('test', 'NA')} | {_fmt_num(spt.get('p_value'))} |")
            pw = res.get("pairwise_posthoc") or []
            if pw:
                lines.extend(["", f"#### 事后两两比较（强制多重比较校正：{res.get('mc_method','holm').upper()}）", "| 配对比较 | 方法 | 原始 p | 校正后 p | 校正后显著 |", "|---|---|---:|---:|---|"])
                for pwi in pw:
                    lines.append(f"| {pwi['pair']} | {pwi['method']} | {_fmt_num(pwi['p_raw'])} | {_fmt_num(pwi['p_adjusted'])} | {pwi['significant_after_adjustment']} |")
        elif atype == "correlation":
            pe = item["pearson"]
            sp = item["spearman"]
            lines.append(f"- 变量：`{item['x']}` vs `{item['y']}`（n={pe.get('n', 'NA')}）")
            lines.append(f"- Pearson r = `{_fmt_num(pe.get('r'))}`，p = `{_fmt_num(pe.get('p_value'))}`，Fisher-z CI = `{[_fmt_num(v) for v in pe['r_ci_fisher_z']] if pe.get('r_ci_fisher_z') else 'NA'}`（{pe.get('magnitude','')}）")
            lines.append(f"- Spearman ρ = `{_fmt_num(sp.get('rho'))}`，p = `{_fmt_num(sp.get('p_value'))}`（{sp.get('magnitude','')}）")
            lines.append(f"- 统计显著 vs 实际意义：{_significance_vs_practical(pe.get('p_value'), alpha, pe.get('magnitude',''))}")
        elif atype == "correlation_matrix":
            labels = item.get("matrix", {}).get("labels", [])
            lines.append(f"- 变量矩阵（{len(labels)} 列）：`{', '.join(labels)}`（已生成相关系数热图）")
        elif atype == "regression":
            res = item["result"]
            lines.append(f"- 目标：`{item['target']}` ~ `{' + '.join(item['features'])}`（n={res.get('n', 'NA')}）")
            if res.get("status") == "ok":
                lines.append(f"- R² = `{_fmt_num(res['r_squared'])}` | 调整 R² = `{_fmt_num(res['adj_r_squared'])}` | RMSE = `{_fmt_num(res['rmse'])}` | F = `{_fmt_num(res['f_statistic'])}` (p=`{_fmt_num(res['f_p_value'])}`)")
                lines.extend(["", "| 项 | 系数 | SE | t | p | 95% CI | VIF |", "|---|---:|---:|---:|---:|---|---:|"])
                vif_map = res.get("vif") or {}
                for c in res["coefficients"]:
                    vf = vif_map.get(c["term"], {}).get("vif")
                    vf_s = _fmt_num(vf, 2) if vf is not None else "—"
                    lines.append(f"| `{c['term']}` | {_fmt_num(c['estimate'])} | {_fmt_num(c['std_error'])} | {_fmt_num(c['t_statistic'])} | {_fmt_num(c['p_value'])} | [{_fmt_num(c['ci_lower'])}, {_fmt_num(c['ci_upper'])}] | {vf_s} |")
                rn = (res.get("diagnostics") or {}).get("residual_normality") or {}
                lines.append(f"- 残差正态性：{rn.get('test', 'NA')} p=`{_fmt_num(rn.get('p_value'))}`")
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
            lines.append(f"- 统计显著 vs 实际意义：{_significance_vs_practical(res.get('p_value'), alpha, (res.get('effect_size') or {}).get('magnitude',''))}")
        elif atype == "one_sample":
            res = item["result"]
            lines.append(f"- 单样本检验：`{item['column']}` vs μ₀={item['mu0']}，t=`{_fmt_num(res.get('statistic'))}`，p=`{_fmt_num(res.get('p_value'))}`")

    lines.extend(["", "## 4. 图表选择建议与产出"])
    for ch in results_doc.get("chart_recommendations", []):
        files_str = ", ".join(f"{k}: `{v}`" for k, v in (ch.get("files") or {}).items())
        lines.append(f"- `{ch['analysis_id']}`：推荐 **{ch['chart_type']}**（{ch['rationale']}）→ {files_str}")
    if cb.get("limitation"):
        lines.append(f"- 图表后端限制：{cb['limitation']}")

    lines.extend([
        "",
        "## 5. 结果解读与限制警示",
        "- **统计显著 vs 实际意义**：`p < α` 不等同于“证明有效”或因果结论；`p >= α` 不等同于“证明无差异/相等”，必须结合效应量与置信区间综合判定。",
        "- **置信区间正确语义**：置信区间描述的是总体参数估计的不确定性，**不是**单个观测值的取值范围（个体范围应使用预测区间）。",
    ])
    if results_doc.get("uncertainty_notes"):
        lines.append("- 本次分析识别的不确定性与人工确认项：")
        for note in results_doc["uncertainty_notes"]:
            lines.append(f"  - {note}")
    lines.append("")
    return "\n".join(lines)


def execute_plan(plan: Dict[str, Any], out_dir: Path, plan_path: Path) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    charts_dir = out_dir / "charts"
    backend_info = rc_mod.get_chart_backend_info()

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
    if backend_info.get("limitation"):
        uncertainty_notes.append(backend_info["limitation"])

    for col, info in audit["columns"].items():
        if info["unit"] == "UNKNOWN_NEEDS_CONFIRMATION":
            uncertainty_notes.append(f"字段 `{col}` 未在数据字典中确认单位，标注为 UNKNOWN_NEEDS_CONFIRMATION，请人工核实。")
        if info["n_missing_total"] > 0:
            uncertainty_notes.append(f"字段 `{col}` 存在 {info['n_missing_total']} 个缺失值，未做静默均值/0 填补。")
        if info["n_sentinel_excluded"] > 0:
            uncertainty_notes.append(f"字段 `{col}` 识别并隔离 {info['n_sentinel_excluded']} 个疑似哨兵值。")
        if info["n_censored_preserved"] > 0:
            uncertainty_notes.append(f"字段 `{col}` 存在 {info['n_censored_preserved']} 个删失表达式（如 <LOD），已保留未剥离不等号。")

    alpha = float(settings["alpha"])
    ci_level = float(settings["ci_level"])
    mc_method = str(settings["multiple_comparison_method"])
    seed = int(settings["random_seed"])
    n_boot = int(settings["bootstrap_iterations"])
    out_method = str(settings["outlier_method"])

    def _add_chart(aid: str, ctype: str, rationale: str, files: Dict[str, str]) -> None:
        if not files:
            return
        entry = {"analysis_id": aid, "chart_type": ctype, "rationale": rationale, "files": files}
        if "svg" in files:
            entry["svg_path"] = files["svg"]
        chart_recs.append(entry)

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
                unit = audit["columns"].get(col, {}).get("unit", "UNKNOWN_NEEDS_CONFIRMATION")
                res_map[col] = {
                    "unit": unit,
                    "missing_count": tags.get("missing_null", 0) + tags.get("missing_token", 0),
                    "sentinel_count": tags.get("sentinel_numeric", 0),
                    "stats": ds,
                    "outliers": out_chk,
                    "normality": sw,
                }
                # 为前 3 个核心指标输出直方图 + Q-Q 图避免超大报告膨胀
                if ci_idx < 3 and len(valid_vals) >= 4:
                    safe_c = re.sub(r"[^A-Za-z0-9_\-]", "_", col)[:24]
                    hf = rc_mod.render_histogram(charts_dir / f"{tid}_{safe_c}_hist", out_dir, valid_vals, f"Distribution: {col}", f"{col} ({unit})")
                    _add_chart(tid, f"分布直方图（{col}）", "直观检查偏态、多峰与均值/中位数分离。", hf)
                    qf = rc_mod.render_qq(charts_dir / f"{tid}_{safe_c}_qq", out_dir, valid_vals, f"Normal Q-Q: {col}", sw)
                    _add_chart(tid, f"正态 Q-Q 图（{col}）", "配合 Shapiro-Wilk/D'Agostino 判断正态性假设偏离位置。", qf)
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
                sens_cmp = {"n_outliers_excluded": n_excl_out, "method": out_method, "primary_test": sres.get("primary_test")}

            unit = audit["columns"].get(outcome, {}).get("unit", "UNKNOWN_NEEDS_CONFIRMATION")
            bf = rc_mod.render_boxplot(charts_dir / f"{tid}_boxplot", out_dir, grp_sorted, f"{outcome} by {group_col}", f"{outcome} ({unit})", seed=seed)
            _add_chart(tid, "分组箱线图（叠抖动散点/离群点）", "同步呈现中位数、IQR、个体分布、样本量与异常点，避免柱状图掩盖分布。", bf)
            analyses_out.append({
                "id": tid, "type": ttype, "outcome": outcome, "group": group_col,
                "unit": unit, "result": cmp_res, "outlier_sensitivity": sens_cmp,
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
                "id": tid, "type": ttype, "col_a": ca, "col_b": cb, "primary_test": primary,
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
            if len(pairs) >= 3:
                ols1 = sc.ols_regression([[a] for a, _ in pairs], [b for _, b in pairs], [xc], ci_level=ci_level)
                sl = ols1["coefficients"][1]["estimate"] if ols1.get("status") == "ok" else None
                ic = ols1["coefficients"][0]["estimate"] if ols1.get("status") == "ok" else None
                sf = rc_mod.render_scatter_residual(
                    charts_dir / f"{tid}_scatter_resid", out_dir,
                    [a for a, _ in pairs], [b for _, b in pairs],
                    f"{yc} vs {xc}", xc, yc, slope=sl, intercept=ic, r_val=pe.get("r"),
                )
                _add_chart(tid, "散点回归（95%置信带）+ 残差双联图", "同时检查线性关系、离群杠杆点与残差异方差/非线性。", sf)
            analyses_out.append({"id": tid, "type": ttype, "x": xc, "y": yc, "pearson": pe, "spearman": sp})

        elif ttype == "correlation_matrix":
            cols = [c for c in task.get("columns", []) if c in headers]
            cmap = {c: _extract_numeric_series(clean_rows, c, field_dict)[0] for c in cols}
            cmat = sc.correlation_matrix(cmap, ci_level=ci_level)
            hf = rc_mod.render_corr_heatmap(charts_dir / f"{tid}_heatmap", out_dir, cmat, "Pearson Correlation Matrix")
            _add_chart(tid, "相关系数热图", "全局检视多变量间线性相关强度与潜在共线性风险。", hf)
            analyses_out.append({"id": tid, "type": ttype, "matrix": cmat})

        elif ttype == "regression":
            feats = list(task["features"])
            target = task["target"]
            f_series = [_extract_numeric_series(clean_rows, f, field_dict)[0] for f in feats]
            t_series, _ = _extract_numeric_series(clean_rows, target, field_dict)
            x_rows = [[f_series[j][i] for j in range(len(feats))] for i in range(len(clean_rows))]
            res = sc.ols_regression(x_rows, t_series, feats, ci_level=ci_level)
            # 清理大型数组避免 JSON 膨胀
            res_json = {k: v for k, v in res.items() if k not in ("fitted", "residuals")}
            if res_json.get("vif"):
                for fn, vinfo in res_json["vif"].items():
                    if vinfo.get("status") in ("high_collinearity", "severe_collinearity", "collinear_singular"):
                        uncertainty_notes.append(f"OLS 回归自变量 `{fn}` 存在多重共线性风险（VIF={_fmt_num(vinfo.get('vif'),2)}）。")
            analyses_out.append({"id": tid, "type": ttype, "features": feats, "target": target, "result": res_json})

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
            rlabels, clabels = sorted(rset), sorted(cset)
            mat = [[counts_2d[(rv, cv)] for cv in clabels] for rv in rlabels]
            res = sc.contingency_chi2(mat, rlabels, clabels, ci_level=ci_level)
            analyses_out.append({"id": tid, "type": ttype, "row": rc_name, "col": cc_name, "result": res})

    results_doc: Dict[str, Any] = {
        "schema_version": "2.0",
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
        "chart_backend": backend_info,
        "cleaning_audit": audit,
        "sql_query_log": sql_log,
        "analyses": analyses_out,
        "chart_recommendations": chart_recs,
        "uncertainty_notes": uncertainty_notes,
    }

    (out_dir / "analysis_results.json").write_text(json.dumps(results_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "cleaning_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "sql_query_log.json").write_text(json.dumps(sql_log, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "chart_recommendations.json").write_text(json.dumps({"chart_backend": backend_info, "charts": chart_recs}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "plan_applied.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "change_log.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in change_log) + ("\n" if change_log else ""),
        encoding="utf-8",
    )
    (out_dir / "analysis_report.md").write_text(render_report_md(results_doc), encoding="utf-8")

    artifact_files = [
        "analysis_results.json", "analysis_report.md", "cleaning_audit.json",
        "sql_query_log.json", "chart_recommendations.json", "plan_applied.json", "change_log.jsonl",
    ]
    hashes = {fn: sha256_file(out_dir / fn) for fn in artifact_files if (out_dir / fn).exists()}
    manifest = {
        "case_id": plan.get("case_id", "unknown_case"),
        "source_path": src_meta["source_path"],
        "source_sha256": src_meta["source_sha256"],
        "python_version": sys.version,
        "engine_version": sc.__version__,
        "chart_backend": backend_info["backend"],
        "random_seed": seed,
        "output_hashes": hashes,
        "replay_command": f"python3 -B scripts/analyze_pipeline.py --plan {plan_path} --out-dir {out_dir}",
    }
    (out_dir / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return results_doc


def _auto_build_plan(in_dir: Path, insp: Dict[str, Any], case_data: Dict[str, Any]) -> Dict[str, Any]:
    """根据只读探查画像自动构建声明式 analysis_plan.json（不猜未确认单位）。"""
    case_id = case_data.get("case_id") or case_data.get("id") or "auto_case"
    files = insp.get("files") or []
    # 选择主数据源：优先 sqlite -> csv/tsv -> 非 case.json 的 json 数组
    chosen = None
    sqlite_table = None
    prof = None

    for f in files:
        if f.get("kind") == "sqlite" and f.get("status") == "ok" and f.get("tables"):
            # 选择行数最多的表作为主表
            tbl = max(f["tables"], key=lambda t: t.get("total_rows", 0))
            chosen = f
            sqlite_table = tbl["name"]
            prof = tbl["profile"]
            break

    if chosen is None:
        skip_names = {"case.json", "config.json", "challenge.json", "inspection_report.json", "result.json"}
        candidates = [
            f for f in files
            if f.get("kind") in ("csv", "tsv", "txt", "json")
            and f.get("status") == "ok"
            and f.get("name", "").lower() not in skip_names
            and f.get("table_profile")
        ]
        if candidates:
            chosen = max(candidates, key=lambda f: f["table_profile"].get("n_rows", 0))
            prof = chosen["table_profile"]

    if chosen is None or prof is None:
        raise ValueError("在输入目录中未找到可用于自动统计分析的表格或 SQLite 数据源。")

    cols = prof.get("columns") or []
    field_dict: Dict[str, Any] = {}
    num_cols: List[str] = []
    cat_cols: List[str] = []
    pk_cols: List[str] = []
    n_rows = int(prof.get("n_rows", 0))

    for cp in cols:
        nm = cp["name"]
        itype = cp.get("inferred_type")
        unit_hint = cp.get("unit_hint_from_name")
        n_uniq = cp.get("n_unique")
        if ID_NAME_RE.search(nm):
            field_dict[nm] = {"role": "identifier", "unit": None}
            pk_cols.append(nm)
            continue
        if itype in ("numeric", "mixed") and cp.get("n_numeric_parsed", 0) >= 3:
            # 若唯一值极少且非浮点连续特征（如分类编码 1/2/3 或二值标签），仍保留为数值但可作为潜在分组列检查
            field_dict[nm] = {
                "role": "numeric_outcome",
                "unit": unit_hint if unit_hint else "UNKNOWN_NEEDS_CONFIRMATION",
                "sentinel_numeric": [-999, -9999],
            }
            num_cols.append(nm)
        elif itype == "categorical" and n_uniq is not None and 2 <= n_uniq <= min(12, max(2, n_rows // 3)):
            field_dict[nm] = {"role": "categorical_group", "unit": None}
            cat_cols.append(nm)
        else:
            field_dict[nm] = {"role": "other_text", "unit": None}

    # 若无显式字符串分组列，尝试识别低基数整数/类别编码列（如 class/target/species/label/group/cultivar）
    if not cat_cols:
        group_name_re = re.compile(r"(class|target|label|group|grp|species|cultivar|category|type|arm|treatment)", re.IGNORECASE)
        for nm in list(num_cols):
            if group_name_re.search(nm):
                cat_cols.append(nm)
                num_cols.remove(nm)
                field_dict[nm]["role"] = "categorical_group"
                field_dict[nm]["unit"] = None

    analyses: List[Dict[str, Any]] = []
    if num_cols:
        analyses.append({"id": "desc_all_numeric", "type": "descriptive", "columns": num_cols[:12]})

    # 配对列自动识别（pre_x / post_x）
    pre_map: Dict[str, str] = {}
    post_map: Dict[str, str] = {}
    for nm in num_cols:
        m1 = PAIR_PRE_RE.match(nm)
        m2 = PAIR_POST_RE.match(nm)
        if m1:
            pre_map[m1.group(2).lower()] = nm
        elif m2:
            post_map[m2.group(2).lower()] = nm
    for stem in sorted(set(pre_map) & set(post_map)):
        analyses.append({"id": f"paired_{stem}", "type": "paired_comparison", "col_a": post_map[stem], "col_b": pre_map[stem]})

    # 分组比较（最多前 4 个核心连续指标 × 首个主分组列）
    if cat_cols and num_cols:
        main_grp = cat_cols[0]
        for out_c in num_cols[:4]:
            safe_id = re.sub(r"[^A-Za-z0-9_]", "_", out_c)[:20]
            analyses.append({"id": f"cmp_{safe_id}", "type": "group_comparison", "outcome": out_c, "group": main_grp})

    # 相关矩阵 + 主相关散点回归 + 多元 OLS（含 VIF）
    if len(num_cols) >= 2:
        analyses.append({"id": "corr_matrix", "type": "correlation_matrix", "columns": num_cols[:12]})
        target_col = num_cols[-1]
        feat_cols = [c for c in num_cols if c != target_col][:6]
        analyses.append({"id": "corr_primary", "type": "correlation", "x": feat_cols[0], "y": target_col})
        if len(feat_cols) >= 1:
            analyses.append({"id": "ols_primary", "type": "regression", "features": feat_cols, "target": target_col})

    # 分类列联表
    if len(cat_cols) >= 2:
        analyses.append({"id": "chi2_primary", "type": "contingency", "row": cat_cols[0], "col": cat_cols[1]})

    return {
        "plan_version": "2.0-auto",
        "case_id": case_id,
        "input": {
            "source_type": "sqlite" if chosen.get("kind") == "sqlite" else chosen.get("kind"),
            "path": chosen["file"],
            "expected_sha256": chosen["sha256"],
            "sqlite_table": sqlite_table,
            "sql_query": None,
        },
        "settings": {
            "alpha": 0.05,
            "ci_level": 0.95,
            "multiple_comparison_method": "holm",
            "outlier_method": "iqr",
            "outlier_action": "flag",
            "duplicate_policy": "primary_key_dedup" if pk_cols else "exact_dedup",
            "primary_key_columns": pk_cols[:2] if len(pk_cols) <= 2 else [],
            "random_seed": 42,
            "bootstrap_iterations": 1000,
        },
        "field_dictionary": field_dict,
        "analyses": analyses,
    }


def _populate_result_json(
    case_json_path: Path,
    result_path: Path,
    insp: Dict[str, Any],
    results_doc: Dict[str, Any],
    verification: Dict[str, Any],
) -> Dict[str, Any]:
    """填充最终 result.json，完整保留原始 case_id 与全部 output_contract 键。"""
    base = ii.init_partial_result(case_json_path, result_path, insp)
    all_ok = bool(verification.get("overall_passed"))
    base["status"] = "complete" if all_ok else "partial"
    meta = results_doc["metadata"]
    rc = results_doc["cleaning_audit"]["row_conservation"]
    base["summary"] = (
        f"已完成 {meta['case_id']} 自动只读探查、清洗审计（原始 {rc['n_raw']} 行 → 分析 {rc['n_analysis_ready']} 行，精确去重 {rc['n_exact_duplicates_removed']}，冲突隔离 {rc['n_pk_conflict_quarantined']}）、"
        f"{len(results_doc['analyses'])} 项统计分析、{len(results_doc['chart_recommendations'])} 组图表与程序化报告，独立核验 overall_passed={all_ok}。"
    )
    base["uncertainty"] = results_doc.get("uncertainty_notes", [])
    base["sources"] = [
        {"path": meta["source_path"], "sha256": meta["source_sha256"], "kind": meta["source_type"]}
    ]
    base["change_records"] = [
        {
            "exact_duplicates_removed": rc["n_exact_duplicates_removed"],
            "pk_conflict_quarantined": rc["n_pk_conflict_quarantined"],
            "chart_backend": results_doc.get("chart_backend", {}).get("backend"),
        }
    ]
    # 兼容常见契约键名称，不破坏既有键
    for k in list(base.keys()):
        if base[k] is None:
            if k in ("results", "analysis", "outputs", "analysis_results"):
                base[k] = {
                    "analysis_results_path": "analysis_results.json",
                    "report_path": "analysis_report.md",
                    "cleaning_audit_path": "cleaning_audit.json",
                    "sql_query_log_path": "sql_query_log.json",
                    "chart_recommendations_path": "chart_recommendations.json",
                    "verification_report_path": "verification_report.json",
                    "n_analyses": len(results_doc["analyses"]),
                }
            elif k in ("artifacts", "files"):
                base[k] = [
                    "analysis_results.json", "analysis_report.md", "cleaning_audit.json",
                    "sql_query_log.json", "chart_recommendations.json", "run_manifest.json",
                    "verification_report.json",
                ]
            elif k in ("metrics", "statistics"):
                base[k] = {"row_conservation": rc, "n_analyses": len(results_doc["analyses"])}
            elif k in ("limitations", "issues", "exceptions", "warnings"):
                base[k] = results_doc.get("uncertainty_notes", [])
    result_path.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
    return base


def run_auto_mode(in_dir: Path, out_dir: Path, work_dir: Path) -> int:
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    insp_path = work_dir / "inspection_report.json"
    result_path = out_dir / "result.json"
    case_json_path = in_dir / "case.json"

    # 1. 只读探查 + 早存 partial result.json
    import subprocess
    subprocess.run(
        [sys.executable, "-B", str(SCRIPT_DIR / "inspect_inputs.py"), "--input-dir", str(in_dir), "--out", str(insp_path), "--init-result", str(result_path)],
        check=True,
    )
    insp = json.loads(insp_path.read_text(encoding="utf-8"))
    case_data = json.loads(case_json_path.read_text(encoding="utf-8")) if case_json_path.exists() else {}

    # 2. 自动构建分析计划
    plan = _auto_build_plan(in_dir, insp, case_data)
    plan_path = work_dir / "analysis_plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3. 执行流水线
    results_doc = execute_plan(plan, out_dir, plan_path)

    # 4. 首次核验并写入 result.json，再做带 result.json 的完整契约核验
    ver_tmp = verify_directory(out_dir)
    _populate_result_json(case_json_path, result_path, insp, results_doc, ver_tmp)
    ver_final = verify_directory(out_dir, case_json_path if case_json_path.exists() else None, result_path)
    (out_dir / "verification_report.json").write_text(json.dumps(ver_final, ensure_ascii=False, indent=2), encoding="utf-8")

    # 终态同步
    res_obj = json.loads(result_path.read_text(encoding="utf-8"))
    res_obj["status"] = "complete" if ver_final["overall_passed"] else "partial"
    result_path.write_text(json.dumps(res_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "status": res_obj["status"],
        "mode": "auto",
        "out_dir": str(out_dir),
        "n_analyses": len(results_doc["analyses"]),
        "n_charts": len(results_doc["chart_recommendations"]),
        "chart_backend": results_doc["chart_backend"]["backend"],
        "verification_passed": ver_final["overall_passed"],
    }, ensure_ascii=False, indent=2))
    return 0 if ver_final["overall_passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="科研统计分析流水线（支持 --auto 与 --plan 模式）")
    parser.add_argument("--auto", action="store_true", help="一键端到端自动探查、建计划、分析、出图、写 result.json 并核验")
    parser.add_argument("--input-dir", default="/input", help="--auto 模式输入目录（默认 /input）")
    parser.add_argument("--work-dir", default="/app/work", help="--auto 模式中间目录（默认 /app/work）")
    parser.add_argument("--plan", default=None, help="声明式 analysis_plan.json 路径")
    parser.add_argument("--out-dir", required=True, help="输出目录（通常为 /app/output）")
    args = parser.parse_args()

    if args.auto:
        return run_auto_mode(Path(args.input_dir), Path(args.out_dir), Path(args.work_dir))
    if not args.plan:
        parser.error("必须指定 --auto 或 --plan <path>")
    plan_path = Path(args.plan)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    results_doc = execute_plan(plan, Path(args.out_dir), plan_path)
    print(json.dumps({
        "status": "ok",
        "out_dir": str(args.out_dir),
        "n_analyses": len(results_doc["analyses"]),
        "n_charts": len(results_doc["chart_recommendations"]),
        "chart_backend": results_doc["chart_backend"]["backend"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
