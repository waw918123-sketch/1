"""阶段 1：只读输入探查、UTF-16/多编码探测、SQLite 多表只读盘点、字段角色推断与骨架初始化。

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
ENCODINGS_TO_TRY = ("utf-8-sig", "utf-8", "utf-16", "utf-16-le", "utf-16-be", "gb18030", "gbk", "latin-1")
TABULAR_EXTS = {".csv", ".tsv", ".txt"}
SQLITE_EXTS = {".db", ".sqlite", ".sqlite3"}
OPTIONAL_LIBS = ("pandas", "numpy", "scipy", "matplotlib", "PIL", "cairosvg", "openpyxl", "pdfplumber", "statsmodels")

ID_NAME_RE = re.compile(r"(^|_)(id|idx|index|row_?id|sample_?id|record_?id|seq|serial|uid|uuid|key|编号|序号)$", re.I)
GROUP_NAME_RE = re.compile(
    r"(^|_)(class|classes|label|labels|group|grp|species|cultivar|variety|category|cat|type|grade|cohort|batch|arm|treatment|treat|strata|status|flag|target_?class|wine_?class|分组|类别|标签|品类|品种)$",
    re.I,
)
TARGET_NAME_RE = re.compile(
    r"(strength|compressive|target|response|yield|score|outcome|price|cost|rate|loss|error|property|conc|concentration|pressure|temp|output|预测|目标|强度|响应|得分)",
    re.I,
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def open_sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """以严格只读 URI 打开 SQLite 数据库，并开启 query_only 保护。"""
    resolved = db_path.resolve().as_posix()
    encoded = urllib.parse.quote(resolved, safe="/:")
    uri = f"file:{encoded}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    return conn


def _looks_utf16_no_bom(raw: bytes) -> str | None:
    """启发式探测无 BOM 的 UTF-16LE / UTF-16BE（常见于 Excel 导出）。"""
    sample = raw[:400]
    if len(sample) < 4 or len(sample) % 2 != 0:
        return None
    even_nul = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
    odd_nul = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
    pairs = len(sample) // 2
    if odd_nul >= pairs * 0.4 and even_nul <= pairs * 0.05:
        return "utf-16-le"
    if even_nul >= pairs * 0.4 and odd_nul <= pairs * 0.05:
        return "utf-16-be"
    return None


def decode_bytes(raw: bytes) -> dict[str, Any]:
    bom = None
    candidates: list[str] = []
    if raw.startswith(b"\xef\xbb\xbf"):
        bom = "utf-8-sig"
        candidates.append("utf-8-sig")
    elif raw.startswith(b"\xff\xfe\x00\x00"):
        bom = "utf-32-le"
        candidates.append("utf-32")
    elif raw.startswith(b"\x00\x00\xfe\xff"):
        bom = "utf-32-be"
        candidates.append("utf-32")
    elif raw.startswith(b"\xff\xfe"):
        bom = "utf-16-le"
        candidates.append("utf-16")
    elif raw.startswith(b"\xfe\xff"):
        bom = "utf-16-be"
        candidates.append("utf-16")
    else:
        guessed_u16 = _looks_utf16_no_bom(raw)
        if guessed_u16:
            candidates.append(guessed_u16)

    candidates.extend(ENCODINGS_TO_TRY)
    seen: set[str] = set()
    for enc in candidates:
        if enc in seen:
            continue
        seen.add(enc)
        try:
            text = raw.decode(enc)
            if "\x00" in text and enc in ("utf-8", "utf-8-sig", "latin-1"):
                continue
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
        "text": raw.decode("utf-8", errors="replace"),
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
        val = float(s.replace(",", "")) if ("," in s and s.count(".") <= 1 and len(s.split(",")[-1]) == 3) else float(s)
        if val == 0.0:
            return "true_zero"
        if val != val or val in (float("inf"), float("-inf")):
            return "non_finite"
        return "numeric"
    except ValueError:
        return "text"


def _is_integer_like_series(values: list[str]) -> bool:
    if not values:
        return False
    for v in values:
        sv = v.strip()
        try:
            fv = float(sv)
            if not fv.is_integer():
                return False
        except ValueError:
            return False
    return True


def infer_column_roles(headers: list[str], rows: list[list[str]], sentinel_set: set[str] | None = None) -> dict[str, Any]:
    """通用、领域无关的字段角色推断（严防把 ID 或整数类别编码当连续变量乱算）。"""
    sents = sentinel_set if sentinel_set is not None else (MISSING_TOKENS | CENSORED_TOKENS | SENTINEL_NUM_STRS)
    n_rows = len(rows)
    identifiers: list[str] = []
    group_candidates: list[tuple[int, str, int]] = []  # (priority, col, n_unique)
    categorical_cols: list[str] = []
    numeric_cols: list[str] = []
    date_or_text: list[str] = []
    col_reasons: dict[str, str] = {}

    for ci, col in enumerate(headers):
        raw_vals = [r[ci].strip() if ci < len(r) else "" for r in rows]
        valid = [
            v for v in raw_vals
            if v.lower() not in sents and not (v.startswith(("<", ">", "≤", "≥")) and any(c.isdigit() for c in v))
        ]
        if not valid:
            date_or_text.append(col)
            col_reasons[col] = "all_missing"
            continue

        uniq_map: dict[str, int] = {}
        num_ok = 0
        text_cnt = 0
        for v in valid:
            uniq_map[v] = uniq_map.get(v, 0) + 1
            try:
                fv = float(v.replace(",", "")) if ("," in v and v.count(".") <= 1 and len(v.split(",")[-1]) == 3) else float(v)
                if fv == fv and fv not in (float("inf"), float("-inf")):
                    num_ok += 1
                else:
                    text_cnt += 1
            except ValueError:
                text_cnt += 1

        n_valid = len(valid)
        n_uniq = len(uniq_map)
        min_grp_cnt = min(uniq_map.values()) if uniq_map else 0
        all_numeric = (num_ok == n_valid and text_cnt == 0)
        all_int = all_numeric and _is_integer_like_series(valid)
        is_id_name = bool(ID_NAME_RE.search(col))
        is_grp_name = bool(GROUP_NAME_RE.search(col))

        # 1. 标识符判断（优先于数值）
        if is_id_name and (n_uniq >= max(2, int(n_valid * 0.9)) or not all_numeric):
            identifiers.append(col)
            col_reasons[col] = "identifier_name_and_high_cardinality"
            continue
        if n_rows >= 10 and all_int and n_uniq == n_valid:
            # 严格等差步长为 1 的完整递增序号列视为 ID
            try:
                iv = [int(round(float(x))) for x in valid]
                if all(iv[k] - iv[k - 1] == 1 for k in range(1, len(iv))):
                    identifiers.append(col)
                    col_reasons[col] = "sequential_integer_id"
                    continue
            except ValueError:
                pass
        if not all_numeric and n_rows >= 10 and n_uniq >= int(n_valid * 0.95):
            identifiers.append(col)
            col_reasons[col] = "high_cardinality_text_id"
            continue

        # 2. 低基数分组 / 类别编码判断（防止把 1/2/3 类标签当连续特征！）
        if 2 <= n_uniq <= 12 and min_grp_cnt >= 2:
            if not all_numeric:
                categorical_cols.append(col)
                prio = 3 if is_grp_name else 2
                group_candidates.append((prio, col, n_uniq))
                col_reasons[col] = "low_cardinality_categorical"
                continue
            if all_int and is_grp_name:
                categorical_cols.append(col)
                group_candidates.append((3, col, n_uniq))
                col_reasons[col] = "integer_encoded_group_by_name"
                continue

        # 3. 连续数值列
        if all_numeric or (num_ok > 0 and text_cnt == 0):
            numeric_cols.append(col)
            col_reasons[col] = "continuous_numeric"
        elif 2 <= n_uniq <= 20:
            categorical_cols.append(col)
            col_reasons[col] = "categorical_fallback"
        else:
            date_or_text.append(col)
            col_reasons[col] = "text_or_mixed"

    # 选主分组列
    group_candidates.sort(key=lambda x: (-x[0], x[2], x[1]))
    group_col = group_candidates[0][1] if group_candidates else None

    # 选回归目标列：v3 严禁盲目猜测最后一个连续列；仅在语义明确命中时标为候选
    target_named = [c for c in numeric_cols if TARGET_NAME_RE.search(c)]
    target_col = target_named[-1] if target_named else None
    feature_cols = [c for c in numeric_cols if c != target_col]

    # 列联表候选（最多取 2 对低基数类别列）
    cat_pairs: list[list[str]] = []
    for i in range(len(categorical_cols)):
        for j in range(i + 1, len(categorical_cols)):
            if len(cat_pairs) < 2:
                cat_pairs.append([categorical_cols[i], categorical_cols[j]])

    return {
        "identifiers": identifiers,
        "group_column": group_col,
        "categorical_columns": categorical_cols,
        "numeric_columns": numeric_cols,
        "target_column": target_col,
        "target_source": "column_name_hint" if target_col else "unspecified",
        "feature_columns": feature_cols,
        "categorical_pairs": cat_pairs,
        "other_columns": date_or_text,
        "role_reasons": col_reasons,
    }


def _match_header_after_phrase(text: str, phrase_pattern: str, headers: list[str]) -> str | None:
    """仅匹配紧跟在特定语义短语之后的真实列名（严禁靠裸词泛匹配误触发）。"""
    if not text or not headers:
        return None
    norm_headers = sorted(headers, key=len, reverse=True)
    header_lookup = {h.lower(): h for h in norm_headers}
    header_lookup_us = {h.lower().replace("_", " "): h for h in norm_headers}
    for m in re.finditer(phrase_pattern, text, flags=re.IGNORECASE):
        tail = m.group(1).strip(" `\"'‘’“”(),.;:：，。；")
        tl = tail.lower()
        # 优先精确匹配开头
        for cand_l, orig in header_lookup.items():
            if tl == cand_l or tl.startswith(cand_l + " ") or tl.startswith(cand_l + ",") or tl.startswith(cand_l + ";"):
                return orig
        for cand_sp, orig in header_lookup_us.items():
            if tl == cand_sp or tl.startswith(cand_sp + " ") or tl.startswith(cand_sp + ","):
                return orig
        # 其次在紧邻的 48 字符窗口内找最近完整单词匹配的列名
        best_pos = 10**9
        best_h = None
        window = tail[:48].lower()
        for cand_l, orig in header_lookup.items():
            pat = r"(?<![A-Za-z0-9_])" + re.escape(cand_l) + r"(?![A-Za-z0-9_])"
            hit = re.search(pat, window)
            if hit and hit.start() < best_pos:
                best_pos = hit.start()
                best_h = orig
        if best_h is not None:
            return best_h
    return None


def parse_task_constraints(task_text: str, headers: list[str]) -> dict[str, Any]:
    """从 task.md 严谨提取显式分析约束（严禁裸词 'group'/'categorical' 误触发或猜测目标列）。"""
    out: dict[str, Any] = {
        "target_column": None,
        "group_column": None,
        "paired_columns": [],
        "explicit_sql_queries": [],
        "evidence": {},
    }
    if not task_text or not headers:
        return out

    # 1. 目标列：关键词后最近列名
    target_phrases = (
        r"(?:predict(?:ing)?|regress(?:ing)?|model(?:ing)?)\s+(?:the\s+)?([^\n.。;；]{1,60})",
        r"(?:target|outcome|response|dependent)\s+(?:column|variable)?\s*(?:is|[:=])\s*([^\n.。;；]{1,60})",
        r"(?:预测|回归目标|因变量|目标列)\s*(?:为|是|[:：=])?\s*([^\n.。;；]{1,60})",
    )
    for pat in target_phrases:
        h = _match_header_after_phrase(task_text, pat, headers)
        if h:
            out["target_column"] = h
            out["evidence"]["target_column"] = f"matched_phrase:{pat[:28]}"
            break

    # 2. 分组列：必须是 explicit grouping 表达（禁止裸词 "group" / "categorical" 触发）
    group_phrases = (
        r"(?:group(?:ed)?\s+by|stratified\s+by|across\s+(?:different\s+)?)\s*([^\n.。;；]{1,60})",
        r"(?:compare\s+[^\n.。;；]{1,40}?\s+(?:between|across|by))\s+([^\n.。;；]{1,50})",
        r"(?:按|依据|根据)\s*([^\n.。;；]{1,30})\s*(?:分组|分类比较|组间比较)",
        r"(?:分组列|组别列)\s*(?:为|是|[:：=])?\s*([^\n.。;；]{1,50})",
    )
    for pat in group_phrases:
        h = _match_header_after_phrase(task_text, pat, headers)
        if h:
            out["group_column"] = h
            out["evidence"]["group_column"] = f"matched_phrase:{pat[:28]}"
            break

    # 3. 配对检验：explicit paired <A> and/vs/with <B>
    pair_pat = r"(?:paired(?:\s+t[\-\s]?test|\s+comparison|\s+wilcoxon)?|配对(?:检验|样本)?)\s*(?:of|between|[:：])?\s*([A-Za-z0-9_\u4e00-\u9fff`\"']+)\s*(?:and|vs\.?|with|和|与)\s*([A-Za-z0-9_\u4e00-\u9fff`\"']+)"
    hl = {h.lower(): h for h in headers}
    m_pair = re.search(pair_pat, task_text, flags=re.IGNORECASE)
    if m_pair:
        a = m_pair.group(1).strip(" `\"'").lower()
        b = m_pair.group(2).strip(" `\"'").lower()
        if a in hl and b in hl and hl[a] != hl[b]:
            out["paired_columns"] = [[hl[a], hl[b]]]
            out["evidence"]["paired_columns"] = f"matched:{hl[a]},{hl[b]}"

    # 4. 提取代码块中的显式只读 SQL 语句
    for idx, m_sql in enumerate(re.finditer(r"```sql\s*(.*?)```", task_text, flags=re.IGNORECASE | re.DOTALL), start=1):
        stmt = m_sql.group(1).strip()
        if stmt:
            out["explicit_sql_queries"].append({"name": f"task_sql_{idx}", "sql": stmt})
    return out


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
            "inferred_roles": {},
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
        "inferred_roles": infer_column_roles(headers, data_rows),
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
        "recommended_primary_table": None,
        "warnings": [],
    }
    try:
        conn = open_sqlite_readonly(path)
    except Exception as exc:
        info["warnings"].append(f"sqlite_open_failed:{type(exc).__name__}:{exc}")
        return info
    try:
        cur = conn.execute(
            "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        )
        objects = cur.fetchall()
        best_score = (-1, -1)
        for obj in objects:
            name, obj_type, ddl = obj["name"], obj["type"], obj["sql"]
            if obj_type == "view":
                info["views"].append({"name": name, "sql": ddl})
                continue
            safe_name = name.replace('"', '""')
            col_rows = conn.execute(f'PRAGMA table_info("{safe_name}")').fetchall()
            fk_rows = conn.execute(f'PRAGMA foreign_key_list("{safe_name}")').fetchall()
            cnt = int(conn.execute(f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()[0])
            headers = [c["name"] for c in col_rows]
            sample_rows = [
                ["" if v is None else str(v) for v in r]
                for r in conn.execute(f'SELECT * FROM "{safe_name}" LIMIT ?', (sample_limit,)).fetchall()
            ]
            roles = infer_column_roles(headers, sample_rows)
            info["tables"].append({
                "name": name,
                "row_count": cnt,
                "headers": headers,
                "declared_schema": [
                    {"cid": c["cid"], "name": c["name"], "type": c["type"], "notnull": bool(c["notnull"]), "pk": int(c["pk"])}
                    for c in col_rows
                ],
                "foreign_keys": [dict(fk) for fk in fk_rows],
                "columns_profiled_from_rows": len(sample_rows),
                "columns": profile_columns(headers, sample_rows),
                "inferred_roles": roles,
            })
            # 优先选含数值列且行数最多、非字典/元数据表作为主分析表
            is_meta = 0 if re.search(r"(meta|dict|schema|lookup|legend|info|readme)", name, re.I) else 1
            score = (is_meta if roles["numeric_columns"] else -1, cnt)
            if score > best_score:
                best_score = score
                info["recommended_primary_table"] = name
            if cnt > sample_limit:
                info["warnings"].append(f"table_{name}_profiled_first_{sample_limit}_of_{cnt}")
    except Exception as exc:
        info["warnings"].append(f"sqlite_inspect_failed:{type(exc).__name__}:{exc}")
    finally:
        conn.close()
    return info


def extract_contract_keys(oc: Any) -> list[str]:
    if isinstance(oc, list):
        return [str(x) for x in oc if isinstance(x, (str, int, float))]
    if isinstance(oc, dict):
        if "required" in oc and isinstance(oc["required"], list):
            return [str(x) for x in oc["required"]]
        if "properties" in oc and isinstance(oc["properties"], dict):
            return [str(k) for k in oc["properties"].keys()]
        return [str(k) for k in oc.keys()]
    return []


def inspect_directory(input_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    files_info: list[dict[str, Any]] = []
    case_meta: dict[str, Any] = {}
    warnings: list[str] = []

    if not input_dir.exists():
        return {"error": f"input_dir_not_found:{input_dir}", "files": [], "warnings": ["missing_input_dir"]}

    task_md_info: dict[str, Any] = {}
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(input_dir).as_posix()
        ext = p.suffix.lower()
        try:
            if p.name.lower() == "task.md":
                task_md_info = {
                    "path": str(p),
                    "rel_path": rel,
                    "sha256": sha256_file(p),
                    "size_bytes": p.stat().st_size,
                }
                files_info.append({"kind": "task_md", "rel_path": rel, "path": str(p), "sha256": task_md_info["sha256"], "size_bytes": p.stat().st_size})
            elif p.name == "case.json" and ext == ".json":
                data = json.loads(p.read_text(encoding="utf-8"))
                case_meta = {
                    "case_json_path": str(p),
                    "case_json_sha256": sha256_file(p),
                    "case_id": data.get("case_id"),
                    "output_contract_keys": extract_contract_keys(data.get("output_contract")),
                    "output_contract_raw": data.get("output_contract"),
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
        "schema_version": "multistep-data-analysis/inspection/v3",
        "input_dir": str(input_dir),
        "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
        "case": case_meta,
        "task_md": task_md_info,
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
