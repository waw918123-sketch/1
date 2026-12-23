#!/usr/bin/env python3
"""只读前置探查与初始化工具（支持 CSV/TSV/JSON 与 SQLite 数据库）。

纯 Python 3 标准库实现，零第三方依赖。
绝不修改 --input-dir 内任何文件；SQLite 一律以只读模式打开。
可在第一阶段尽早生成保留原始 case_id 与全部 output_contract 键的诚实 partial result.json 骨架。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import os
import platform
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from stats_core import descriptive_stats, detect_outliers  # noqa: E402

MISSING_TOKENS = {
    "", "na", "n/a", "null", "none", "nan", "nd", "n.d.", "missing",
    ".", "-", "--", "—", "?", "unknown", "unk", "#n/a", "#na", "缺失", "无",
}
SENTINEL_NUMBERS = {-999.0, -9999.0, 9999.0, 99999.0, -99.0}
UNIT_PATTERN = re.compile(
    r"[\(\[（【\s_/](mg/L|ug/mL|μg/mL|µg/mL|g/L|ng/mL|mg|ug|μg|µg|g|kg|mm|cm|m|MPa|kPa|Pa|kg/m3|kg/m³|%|°C|degC|K|s|min|h|day|L|mL|μL|mmol/L|mol/L)[\)\]）】]?\s*$",
    re.IGNORECASE,
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_encoding(path: Path) -> Tuple[str, bool, str]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", True, raw.decode("utf-8-sig", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16", True, raw.decode("utf-16", errors="replace")
    # 无 BOM 的 UTF-16 启发式检测（隔字节出现大量 0x00）
    sample = raw[:400]
    if len(sample) >= 4 and sample.count(b"\x00") > len(sample) * 0.2:
        even_nulls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        enc_guess = "utf-16-be" if even_nulls > odd_nulls else "utf-16-le"
        try:
            return enc_guess, False, raw.decode(enc_guess)
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            return enc, False, text
        except UnicodeDecodeError:
            continue
    return "utf-8-replace", False, raw.decode("utf-8", errors="replace")


def detect_delimiter(sample_lines: List[str], suffix: str) -> str:
    if suffix.lower() == ".tsv":
        return "\t"
    joined = "\n".join(sample_lines[:20])
    try:
        dialect = csv.Sniffer().sniff(joined, delimiters=",\t;|")
        return dialect.delimiter
    except csv.Error:
        counts = {d: sum(line.count(d) for line in sample_lines[:10]) for d in (",", "\t", ";", "|")}
        best = max(counts.items(), key=lambda kv: kv[1])
        return best[0] if best[1] > 0 else ","


def _try_float(val: Any) -> Tuple[bool, Optional[float], str]:
    if val is None:
        return False, None, "null"
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        f = float(val)
        return (True, f, "numeric") if (f == f and abs(f) != float("inf")) else (False, None, "non_finite")
    s = str(val).strip()
    if s.lower() in MISSING_TOKENS:
        return False, None, "missing_token"
    if re.match(r"^[<>≤≥]\s*-?\d", s):
        return False, None, "censored_expression"
    norm = s.replace("−", "-").replace("，", ",").replace("\u00a0", "").replace(" ", "")
    if re.match(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$", norm):
        norm = norm.replace(",", "")
    try:
        f = float(norm)
        if f == f and abs(f) != float("inf"):
            return True, f, "numeric_string"
        return False, None, "non_finite"
    except ValueError:
        return False, None, "text"


def _infer_unit_from_name(name: str) -> Optional[str]:
    m = UNIT_PATTERN.search(name.strip())
    return m.group(1) if m else None


def profile_columns(headers: List[str], rows: List[List[Any]]) -> Dict[str, Any]:
    n_rows = len(rows)
    col_profiles: List[Dict[str, Any]] = []
    for ci, col_name in enumerate(headers):
        vals = [r[ci] if ci < len(r) else None for r in rows]
        n_missing = 0
        n_zero = 0
        n_censored = 0
        n_sentinel = 0
        n_text = 0
        nums: List[float] = []
        sentinel_hits: Counter = Counter()
        non_num_samples: List[str] = []
        str_counter: Counter = Counter()

        for v in vals:
            ok, fval, kind = _try_float(v)
            if kind in ("null", "missing_token"):
                n_missing += 1
            elif kind == "censored_expression":
                n_censored += 1
                if len(non_num_samples) < 5:
                    non_num_samples.append(str(v))
            elif ok and fval is not None:
                if fval == 0.0:
                    n_zero += 1
                if fval in SENTINEL_NUMBERS:
                    n_sentinel += 1
                    sentinel_hits[str(fval)] += 1
                nums.append(fval)
            else:
                n_text += 1
                sv = str(v).strip()
                str_counter[sv] += 1
                if len(non_num_samples) < 5:
                    non_num_samples.append(sv)

        n_non_null = n_rows - n_missing
        inferred_type = "empty"
        if n_non_null > 0:
            if len(nums) / n_non_null >= 0.85:
                inferred_type = "numeric"
            elif len(nums) > 0 and n_text > 0:
                inferred_type = "mixed"
            else:
                n_uniq = len(str_counter)
                inferred_type = "categorical" if n_uniq <= max(20, int(0.3 * n_non_null)) else "text"

        unit_hint = _infer_unit_from_name(col_name)
        profile: Dict[str, Any] = {
            "name": col_name,
            "inferred_type": inferred_type,
            "unit_hint_from_name": unit_hint,
            "unit_status": "hint_in_header_verify_dictionary" if unit_hint else "unknown_needs_dictionary",
            "n_rows": n_rows,
            "n_missing": n_missing,
            "missing_pct": round((n_missing / n_rows * 100.0) if n_rows > 0 else 0.0, 2),
            "n_true_zero_candidates": n_zero,
            "n_censored": n_censored,
            "n_sentinel_candidates": n_sentinel,
            "sentinel_hits": dict(sentinel_hits),
            "n_numeric_parsed": len(nums),
            "n_text_values": n_text,
            "non_numeric_samples": non_num_samples,
        }
        if inferred_type in ("numeric", "mixed") and len(nums) >= 2:
            ds = descriptive_stats(nums, n_boot=500, seed=42)
            out = detect_outliers(nums, method="iqr")
            profile["numeric_preview"] = {
                "min": ds.get("min"),
                "q1": ds.get("q1"),
                "median": ds.get("median"),
                "mean": ds.get("mean"),
                "q3": ds.get("q3"),
                "max": ds.get("max"),
                "sd": ds.get("sd_sample"),
                "n_iqr_outliers": out.get("n_outliers", 0),
                "n_iqr_extreme": out.get("n_extreme", 0),
            }
        elif inferred_type in ("categorical", "text"):
            profile["n_unique"] = len(str_counter)
            profile["top_values"] = str_counter.most_common(8)
        col_profiles.append(profile)

    row_tuples = [tuple("" if v is None else str(v).strip() for v in r) for r in rows]
    n_exact_dups = len(row_tuples) - len(set(row_tuples))
    return {
        "n_rows": n_rows,
        "n_columns": len(headers),
        "n_exact_duplicate_rows": n_exact_dups,
        "columns": col_profiles,
    }


def inspect_tabular_file(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "file": str(path),
        "name": path.name,
        "kind": path.suffix.lower().lstrip("."),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }
    if path.suffix.lower() == ".json":
        try:
            enc, has_bom, text = detect_encoding(path)
            info["encoding"] = enc
            info["has_bom"] = has_bom
            obj = json.loads(text)
            if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                headers = list(dict.fromkeys(k for row in obj if isinstance(row, dict) for k in row.keys()))
                rows = [[row.get(h) for h in headers] for row in obj if isinstance(row, dict)]
                info["table_profile"] = profile_columns(headers, rows)
            elif isinstance(obj, dict):
                info["top_level_keys"] = list(obj.keys())[:40]
            else:
                info["json_type"] = type(obj).__name__
            info["status"] = "ok"
        except Exception as exc:
            info["status"] = "error"
            info["error"] = f"{type(exc).__name__}: {exc}"
        return info

    # CSV / TSV / TXT
    enc, has_bom, text = detect_encoding(path)
    info["encoding"] = enc
    info["has_bom"] = has_bom
    lines = text.splitlines()
    if not lines:
        info["status"] = "empty_file"
        return info
    delim = detect_delimiter(lines, path.suffix)
    info["delimiter"] = delim
    reader = list(csv.reader(lines, delimiter=delim))
    if not reader:
        info["status"] = "empty_file"
        return info
    headers = [h.strip() for h in reader[0]]
    body = reader[1:]
    ragged = sum(1 for r in body if len(r) != len(headers))
    info["ragged_rows"] = ragged
    info["table_profile"] = profile_columns(headers, body)
    info["status"] = "ok"
    return info


def inspect_sqlite_file(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "file": str(path),
        "name": path.name,
        "kind": "sqlite",
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "tables": [],
        "queries_executed": [],
    }
    uri = f"file:{path.as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        conn.execute("PRAGMA query_only = ON")
        q_tables = "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        info["queries_executed"].append(q_tables)
        table_rows = conn.execute(q_tables).fetchall()
        for tbl_name, tbl_type, ddl in table_rows:
            safe_tbl = tbl_name.replace('"', '""')
            q_pragma = f'PRAGMA table_info("{safe_tbl}")'
            info["queries_executed"].append(q_pragma)
            cols_meta = conn.execute(q_pragma).fetchall()
            col_names = [c[1] for c in cols_meta]
            col_declared = {c[1]: c[2] for c in cols_meta}
            q_count = f'SELECT COUNT(*) FROM "{safe_tbl}"'
            info["queries_executed"].append(q_count)
            total_rows = int(conn.execute(q_count).fetchone()[0])
            # 读取最多 20000 行做画像；超过则标注采样
            limit = 20000
            q_data = f'SELECT * FROM "{safe_tbl}" LIMIT {limit}'
            info["queries_executed"].append(q_data)
            rows = conn.execute(q_data).fetchall()
            prof = profile_columns(col_names, [list(r) for r in rows])
            for cp in prof["columns"]:
                cp["sqlite_declared_type"] = col_declared.get(cp["name"], "")
            info["tables"].append({
                "name": tbl_name,
                "type": tbl_type,
                "ddl": ddl,
                "total_rows": total_rows,
                "profiled_rows": len(rows),
                "is_truncated_preview": total_rows > limit,
                "profile": prof,
            })
        conn.close()
        info["status"] = "ok"
    except Exception as exc:
        info["status"] = "error"
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


def check_optional_packages() -> Dict[str, Optional[str]]:
    pkgs = ("numpy", "scipy", "pandas", "statsmodels", "matplotlib", "openpyxl", "sqlite3")
    out: Dict[str, Optional[str]] = {}
    for name in pkgs:
        if name == "sqlite3":
            out[name] = sqlite3.sqlite_version
            continue
        spec = importlib.util.find_spec(name)
        if spec is None:
            out[name] = None
        else:
            try:
                mod = __import__(name)
                out[name] = getattr(mod, "__version__", "installed")
            except Exception:
                out[name] = "import_error"
    return out


def init_partial_result(case_json_path: Path, init_result_path: Path, inspection: Dict[str, Any]) -> Dict[str, Any]:
    """根据 case.json 的 output_contract 初始化诚实的 partial result.json 骨架。"""
    case_data: Dict[str, Any] = {}
    if case_json_path.exists():
        try:
            case_data = json.loads(case_json_path.read_text(encoding="utf-8"))
        except Exception:
            case_data = {}
    case_id = case_data.get("case_id") or case_data.get("id") or "unknown_case"
    contract = case_data.get("output_contract")
    result: Dict[str, Any] = {}

    if isinstance(contract, dict):
        # 保留所有原始 output_contract 顶层键
        required = contract.get("required_fields")
        if isinstance(required, list):
            for k in required:
                if isinstance(k, str):
                    result[k] = None
        fields_map = contract.get("fields")
        if isinstance(fields_map, dict):
            for k in fields_map.keys():
                result[k] = None
        for k in contract.keys():
            if k not in ("required_fields", "fields", "schema", "description", "notes", "format"):
                result.setdefault(k, None)
    elif isinstance(contract, list):
        for k in contract:
            if isinstance(k, str):
                result[k] = None

    result["case_id"] = case_id
    result["status"] = "partial"
    result.setdefault("summary", "前置只读探查已完成，尚未执行正式统计分析流水线。")
    result.setdefault(
        "sources",
        [
            {"path": f["file"], "sha256": f["sha256"], "kind": f["kind"]}
            for f in inspection.get("files", [])
            if f.get("sha256")
        ],
    )
    result.setdefault(
        "uncertainty",
        [
            "当前为阶段 1 初始化的 partial 骨架，推断统计、效应量与置信区间尚未计算。",
            "请结合数据字典核实所有标记为 unknown_needs_dictionary 的字段单位与语义。",
        ],
    )
    result.setdefault("change_records", [])
    init_result_path.parent.mkdir(parents=True, exist_ok=True)
    init_result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="只读探查科研数据文件与 SQLite 数据库")
    parser.add_argument("--input-dir", required=True, help="输入目录路径（通常为 /input）")
    parser.add_argument("--out", required=True, help="输出探查报告 JSON 路径")
    parser.add_argument("--init-result", default=None, help="可选：初始化 partial result.json 的路径")
    args = parser.parse_args()

    in_dir = Path(args.input_dir)
    if not in_dir.exists():
        print(json.dumps({"status": "error", "error": f"input dir not found: {in_dir}"}, ensure_ascii=False))
        return 2

    files_report: List[Dict[str, Any]] = []
    tabular_exts = {".csv", ".tsv", ".txt", ".json"}
    sqlite_exts = {".db", ".sqlite", ".sqlite3"}

    for p in sorted(in_dir.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in sqlite_exts:
            files_report.append(inspect_sqlite_file(p))
        elif ext in tabular_exts:
            files_report.append(inspect_tabular_file(p))
        else:
            files_report.append({
                "file": str(p),
                "name": p.name,
                "kind": ext.lstrip(".") or "binary_or_other",
                "size_bytes": p.stat().st_size,
                "sha256": sha256_file(p),
                "status": "hash_only_non_tabular",
            })

    report: Dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_dir": str(in_dir),
        "environment": {
            "python_version": sys.version,
            "platform": platform.platform(),
            "optional_packages": check_optional_packages(),
        },
        "total_files": len(files_report),
        "files": files_report,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.init_result:
        init_partial_result(in_dir / "case.json", Path(args.init_result), report)

    summary = {
        "status": "ok",
        "out": str(out_path),
        "total_files": len(files_report),
        "sqlite_files": sum(1 for f in files_report if f.get("kind") == "sqlite"),
        "tabular_files": sum(1 for f in files_report if f.get("kind") in ("csv", "tsv", "txt", "json")),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
