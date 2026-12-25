"""阶段 1：只读输入探查、SQLite 只读 schema 盘点与 result.json 骨架初始化。

纯 Python 3 标准库实现（零第三方依赖），绝不修改输入目录任何文件。
支持 CSV / TSV / TXT / JSON 以及 SQLite（.db/.sqlite/.sqlite3）。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import re
import sqlite3
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

MISSING_TOKENS = {
    "", "na", "n/a", "null", "none", "nan", "nd", "n.d.", "nr",
    "not detected", "未检出", "缺失", "-", "--", "?",
}
CENSORED_TOKENS = {"<lod", "<loq", "bdl", "blq", "below detection"}
SENTINEL_NUM_STRS = {"-999", "-9999", "99999", "-999.0", "-9999.0"}
ENCODINGS_TO_TRY = ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1")
TABULAR_EXTS = {".csv", ".tsv", ".txt"}
SQLITE_EXTS = {".db", ".sqlite", ".sqlite3"}
OPTIONAL_LIBS = ("pandas", "numpy", "scipy", "matplotlib", "openpyxl", "pdfplumber", "statsmodels")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def open_sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """以严格只读 URI 打开 SQLite 数据库，开启 query_only 与只读 authorizer 保护。"""
    resolved = db_path.resolve().as_posix()
    encoded = urllib.parse.quote(resolved, safe="/:")
    uri = f"file:{encoded}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    blocked_actions = {
        sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
        sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_VIEW,
        sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_CREATE_VTABLE,
        sqlite3.SQLITE_CREATE_TEMP_TABLE, sqlite3.SQLITE_CREATE_TEMP_INDEX,
        sqlite3.SQLITE_CREATE_TEMP_VIEW, sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
        sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_DROP_VIEW,
        sqlite3.SQLITE_DROP_TRIGGER, sqlite3.SQLITE_DROP_VTABLE,
        sqlite3.SQLITE_DROP_TEMP_TABLE, sqlite3.SQLITE_DROP_TEMP_INDEX,
        sqlite3.SQLITE_DROP_TEMP_VIEW, sqlite3.SQLITE_DROP_TEMP_TRIGGER,
        sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH,
        sqlite3.SQLITE_REINDEX, sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT,
    }

    readonly_pragmas = {
        "table_info", "table_xinfo", "foreign_key_list",
        "index_list", "index_info", "database_list", "query_only",
    }

    def _readonly_authorizer(action: int, arg1: str | None, arg2: str | None, _db: str | None, _src: str | None) -> int:
        if action in blocked_actions:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA and arg2 is not None and (arg1 or "").lower() not in readonly_pragmas:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() == "load_extension":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(_readonly_authorizer)
    return conn


def decode_bytes(raw: bytes) -> dict[str, Any]:
    bom = None
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        bom = "utf-32"
    elif raw.startswith(b"\xef\xbb\xbf"):
        bom = "utf-8-sig"
    elif raw.startswith(b"\xff\xfe"):
        bom = "utf-16-le"
    elif raw.startswith(b"\xfe\xff"):
        bom = "utf-16-be"

    # 带 UTF-16 BOM 时用 "utf-16" 自动剥离 BOM，避免首列名残留 \ufeff
    bom_codec = "utf-16" if bom in ("utf-16-le", "utf-16-be") else bom
    candidates = ([bom_codec] if bom_codec else []) + list(ENCODINGS_TO_TRY)
    seen: set[str] = set()
    for enc in candidates:
        if enc in seen:
            continue
        seen.add(enc)
        try:
            text = raw.decode(enc).lstrip("\ufeff")
            return {
                "encoding": enc,
                "bom_detected": bom,
                "strict_ok": True,
                "text": text,
                "warning": None,
            }
        except UnicodeDecodeError:
            continue
    return {
        "encoding": "utf-8-replace-fallback",
        "bom_detected": bom,
        "strict_ok": False,
        "text": raw.decode("utf-8", errors="replace").lstrip("\ufeff"),
        "warning": "strict_decode_failed_fallback_used",
    }


def sniff_delimiter(text: str, ext: str) -> str:
    if ext == ".tsv":
        return "\t"
    sample = "\n".join(text.splitlines()[:30])
    counts = {d: sample.count(d) for d in (",", "\t", ";", "|")}
    best = max(counts, key=lambda k: counts[k])
    if counts[best] > 0:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            return dialect.delimiter
        except csv.Error:
            return best
    return ","


_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


def parse_number_token(s: str) -> float:
    cand = s.replace(",", "") if _THOUSANDS_RE.match(s) else s
    return float(cand)


def classify_value_token(raw: str) -> str:
    s = raw.strip()
    low = s.lower()
    if low in MISSING_TOKENS:
        return "missing"
    if low in CENSORED_TOKENS or (s.startswith(("<", ">", "≤", "≥")) and any(c.isdigit() for c in s)):
        return "censored"
    if s in SENTINEL_NUM_STRS:
        return "sentinel_numeric"
    try:
        val = parse_number_token(s)
        if val == 0.0:
            return "true_zero"
        if val != val or val in (float("inf"), float("-inf")):
            return "non_finite"
        return "numeric"
    except ValueError:
        return "text"


def profile_columns(headers: list[str], rows: list[list[str]]) -> list[dict[str, Any]]:
    col_profiles: list[dict[str, Any]] = []
    n_rows = len(rows)
    for idx, col_name in enumerate(headers):
        cats = {"numeric": 0, "true_zero": 0, "text": 0, "missing": 0, "censored": 0, "sentinel_numeric": 0, "non_finite": 0}
        uniq: set[str] = set()
        samples: list[str] = []
        for r in rows:
            val = r[idx] if idx < len(r) else ""
            c = classify_value_token(val)
            cats[c] = cats.get(c, 0) + 1
            sv = val.strip()
            if sv and c not in {"missing", "sentinel_numeric"}:
                if len(uniq) < 500:
                    uniq.add(sv)
                if len(samples) < 5 and sv not in samples:
                    samples.append(sv)
        non_miss_num = cats["numeric"] + cats["true_zero"]
        non_miss_total = n_rows - cats["missing"] - cats["sentinel_numeric"]
        if n_rows == 0:
            inferred = "empty"
        elif non_miss_total == 0:
            inferred = "all_missing"
        elif non_miss_num == non_miss_total:
            inferred = "numeric"
        elif non_miss_num > 0 and cats["text"] == 0:
            inferred = "numeric_with_flags"
        elif len(uniq) <= min(20, max(2, int(n_rows * 0.25))):
            inferred = "categorical"
        else:
            inferred = "text_or_id"
        col_profiles.append({
            "name": col_name,
            "inferred_type": inferred,
            "total_rows": n_rows,
            "unique_preview_count": len(uniq),
            "counts": cats,
            "missing_rate": round((cats["missing"] + cats["sentinel_numeric"]) / n_rows, 6) if n_rows else None,
            "sample_values": samples,
        })
    return col_profiles


def inspect_tabular(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    dec = decode_bytes(raw)
    delim = sniff_delimiter(dec["text"], path.suffix.lower())
    reader = csv.reader(io.StringIO(dec["text"]), delimiter=delim)
    all_rows = list(reader)
    if not all_rows:
        return {
            "kind": "tabular",
            "path": str(path),
            "name": path.name,
            "size_bytes": len(raw),
            "sha256": sha256_file(path),
            "encoding": dec["encoding"],
            "bom_detected": dec["bom_detected"],
            "delimiter": delim,
            "row_count": 0,
            "headers": [],
            "columns": [],
            "ragged_row_count": 0,
            "exact_duplicate_rows": 0,
            "warnings": ["empty_file"] + ([dec["warning"]] if dec["warning"] else []),
        }
    headers = [h.strip() for h in all_rows[0]]
    data_rows = all_rows[1:]
    ragged = sum(1 for r in data_rows if len(r) != len(headers))
    seen_rows: set[tuple[str, ...]] = set()
    dup_rows = 0
    for r in data_rows:
        key = tuple(c.strip() for c in r)
        if key in seen_rows:
            dup_rows += 1
        else:
            seen_rows.add(key)
    warnings: list[str] = []
    if dec["warning"]:
        warnings.append(dec["warning"])
    if not data_rows:
        warnings.append("header_only_empty_table")
    if ragged:
        warnings.append(f"ragged_rows:{ragged}")
    if dup_rows:
        warnings.append(f"exact_duplicate_rows:{dup_rows}")
    return {
        "kind": "tabular",
        "path": str(path),
        "name": path.name,
        "size_bytes": len(raw),
        "sha256": sha256_file(path),
        "encoding": dec["encoding"],
        "bom_detected": dec["bom_detected"],
        "delimiter": delim,
        "row_count": len(data_rows),
        "headers": headers,
        "columns": profile_columns(headers, data_rows),
        "ragged_row_count": ragged,
        "exact_duplicate_rows": dup_rows,
        "warnings": warnings,
    }


def inspect_sqlite(path: Path, sample_limit: int = 2000) -> dict[str, Any]:
    info: dict[str, Any] = {
        "kind": "sqlite",
        "path": str(path),
        "name": path.name,
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "tables": [],
        "views": [],
        "warnings": [],
    }
    try:
        conn = open_sqlite_readonly(path)
    except Exception as exc:
        info["warnings"].append(f"sqlite_open_failed:{type(exc).__name__}:{exc}")
        return info
    try:
        cur = conn.execute("SELECT name, type, sql FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name")
        objects = cur.fetchall()
        for obj in objects:
            name, obj_type, ddl = obj["name"], obj["type"], obj["sql"]
            if obj_type == "view":
                info["views"].append({"name": name, "sql": ddl})
                continue
            safe_name = name.replace('"', '""')
            col_rows = conn.execute(f'PRAGMA table_info("{safe_name}")').fetchall()
            fk_rows = conn.execute(f'PRAGMA foreign_key_list("{safe_name}")').fetchall()
            cnt = conn.execute(f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()[0]
            headers = [c["name"] for c in col_rows]
            sample_rows = [
                ["" if v is None else (f"<BLOB:{len(v)}B>" if isinstance(v, (bytes, bytearray)) else str(v)) for v in r]
                for r in conn.execute(f'SELECT * FROM "{safe_name}" LIMIT ?', (sample_limit,)).fetchall()
            ]
            info["tables"].append({
                "name": name,
                "row_count": int(cnt),
                "headers": headers,
                "declared_schema": [
                    {"cid": c["cid"], "name": c["name"], "type": c["type"], "notnull": bool(c["notnull"]), "pk": int(c["pk"])}
                    for c in col_rows
                ],
                "foreign_keys": [dict(fk) for fk in fk_rows],
                "columns_profiled_from_rows": len(sample_rows),
                "columns": profile_columns(headers, sample_rows),
            })
            if cnt > sample_limit:
                info["warnings"].append(f"table_{name}_profiled_first_{sample_limit}_of_{cnt}")
    except Exception as exc:
        info["warnings"].append(f"sqlite_inspect_failed:{type(exc).__name__}:{exc}")
    finally:
        conn.close()
    return info


_CONTRACT_META_KEYS = {
    "$schema", "$id", "$comment", "additionalproperties", "schema_version",
    "version", "format", "description", "title", "type", "note", "notes",
    "comment", "comments", "example", "examples", "instructions", "required_files",
}


def extract_contract_keys(oc: Any) -> list[str]:
    if isinstance(oc, list):
        return [str(x) for x in oc if isinstance(x, (str, int, float))]
    if isinstance(oc, dict):
        for list_key in ("required", "required_fields", "required_keys"):
            if isinstance(oc.get(list_key), list):
                return [str(x) for x in oc[list_key] if isinstance(x, (str, int, float))]
        if isinstance(oc.get("properties"), dict):
            return [str(k) for k in oc["properties"].keys()]
        if isinstance(oc.get("fields"), dict):
            return [str(k) for k in oc["fields"].keys()]
        if isinstance(oc.get("fields"), list):
            return [str(x) for x in oc["fields"] if isinstance(x, (str, int, float))]
        # 裸映射 dict：过滤文档/Schema 元说明键，避免误报缺键
        return [str(k) for k in oc.keys() if str(k).lower() not in _CONTRACT_META_KEYS]
    return []


def inspect_directory(input_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    files_info: list[dict[str, Any]] = []
    case_meta: dict[str, Any] = {}
    warnings: list[str] = []

    if not input_dir.exists():
        return {"error": f"input_dir_not_found:{input_dir}", "files": [], "warnings": ["missing_input_dir"]}

    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(input_dir).as_posix()
        ext = p.suffix.lower()
        try:
            if p.name == "case.json" and ext == ".json":
                data = json.loads(decode_bytes(p.read_bytes())["text"])
                case_meta = {
                    "case_json_path": str(p),
                    "case_json_sha256": sha256_file(p),
                    "case_id": data.get("case_id") if data.get("case_id") is not None else data.get("id"),
                    "output_contract_keys": extract_contract_keys(data.get("output_contract")),
                    "top_keys": sorted(data.keys()),
                }
                files_info.append({"kind": "case_json", "rel_path": rel, "path": str(p), "sha256": case_meta["case_json_sha256"], "size_bytes": p.stat().st_size})
            elif ext in TABULAR_EXTS:
                rec = inspect_tabular(p)
                rec["rel_path"] = rel
                files_info.append(rec)
            elif ext in SQLITE_EXTS:
                rec = inspect_sqlite(p)
                rec["rel_path"] = rel
                files_info.append(rec)
            elif ext == ".json":
                text = p.read_text(encoding="utf-8", errors="replace")
                files_info.append({
                    "kind": "json", "rel_path": rel, "path": str(p),
                    "size_bytes": p.stat().st_size, "sha256": sha256_file(p),
                    "valid_json": _is_valid_json(text),
                })
            else:
                files_info.append({
                    "kind": "other", "rel_path": rel, "path": str(p),
                    "size_bytes": p.stat().st_size, "sha256": sha256_file(p),
                })
        except Exception as exc:
            warnings.append(f"inspect_error:{rel}:{type(exc).__name__}:{exc}")

    available_libs = {lib: (importlib.util.find_spec(lib) is not None) for lib in OPTIONAL_LIBS}
    return {
        "schema_version": "multistep-data-analysis/inspection/v1",
        "input_dir": str(input_dir),
        "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
        "case": case_meta,
        "available_optional_libs": available_libs,
        "file_count": len(files_info),
        "files": files_info,
        "warnings": warnings,
    }


def _is_valid_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except json.JSONDecodeError:
        return False


def init_result_skeleton(report: dict[str, Any], out_path: Path) -> None:
    """尽早生成诚实的 partial result.json 骨架，完整保留原始 case_id 与 output_contract 键。"""
    case_meta = report.get("case") or {}
    payload: dict[str, Any] = {
        "case_id": case_meta.get("case_id"),
        "status": "partial",
        "summary": "已完成阶段 1 只读输入探查；清洗、统计、可视化、报告与独立核验待执行。",
        "sources": [
            {"path": f.get("rel_path") or f.get("name"), "kind": f.get("kind"), "sha256": f.get("sha256")}
            for f in report.get("files", [])
        ],
        "uncertainty": ["analysis_pipeline_not_yet_executed"],
        "change_records": [],
    }
    for k in case_meta.get("output_contract_keys", []):
        if k not in payload:
            payload[k] = None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def append_step_ledger(ledger_path: Path, entry: dict[str, Any]) -> None:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读前置探查与 SQLite/表格字段画像")
    parser.add_argument("--input-dir", required=True, help="输入目录（如 /input）")
    parser.add_argument("--out", required=True, help="探查报告 JSON 输出路径")
    parser.add_argument("--init-result", default=None, help="可选：初始化诚实的 partial result.json 骨架")
    parser.add_argument("--ledger", default=None, help="可选：步骤台账 JSONL 路径")
    args = parser.parse_args(argv)

    t0 = time.perf_counter()
    report = inspect_directory(Path(args.input_dir))
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.init_result:
        init_result_skeleton(report, Path(args.init_result))

    if args.ledger:
        append_step_ledger(Path(args.ledger), {
            "step_id": "step_01_ingest_and_profile",
            "status": "failed" if report.get("error") else "completed",
            "inputs": [{"path": args.input_dir}],
            "outputs": [{"path": str(out_path), "sha256": sha256_file(out_path)}],
            "file_count": report.get("file_count", 0),
            "warnings": report.get("warnings", []),
            "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
        })

    print(json.dumps({
        "status": "error" if report.get("error") else "ok",
        "file_count": report.get("file_count", 0),
        "case_id": (report.get("case") or {}).get("case_id"),
        "out": str(out_path),
    }, ensure_ascii=False))
    return 1 if report.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
