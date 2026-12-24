#!/usr/bin/env python3
"""科研数据可视化共享工具库（纯 Python 3 标准库实现，零第三方依赖）。"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import sqlite3
import struct
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

DEFAULT_MISSING_TOKENS = {
    "", "na", "n/a", "#n/a", "#div/0!", "#value!", "#ref!", "nan", "null", "none",
    "nil", "-", "--", "—", ".", "?", "missing", "缺失", "空白",
}
NOT_DETECTED_TOKENS = {"nd", "n.d.", "n/d", "not detected", "未检出", "bdl", "blq", "lod", "<lod"}
SENTINEL_NUMBERS = {-999.0, -9999.0, -99999.0, 99999.0}
_TRUE_ZERO_RE = re.compile(r"^[+-]?0+(?:\.0+)?(?:[eE][+-]?\d+)?$")
CENSORED_RE = re.compile(r"^\s*([<>≤≥]=?)\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*$")
DATE_RE = re.compile(
    r"^\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?\s*$"
)
BANNED_SQL_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|vacuum|reindex|analyze|pragma)\b",
    re.IGNORECASE,
)


def find_skill_dir(anchor_file: Optional[str] = None) -> Path:
    """动态定位 Skill 根目录（兼容 /skills/weekly-skill、/app/submission 与本地目录）。"""
    candidates = []
    if anchor_file:
        candidates.append(Path(anchor_file).resolve().parent.parent)
    candidates.extend([Path("/skills/weekly-skill"), Path("/app/submission"), Path.cwd()])
    for cand in candidates:
        if (cand / "scripts").is_dir() and (cand / "references").is_dir():
            return cand
    for cand in candidates:
        if (cand / "scripts").is_dir():
            return cand
    return Path.cwd()


def sha256_file(path: Path) -> str:
    """计算文件 SHA256 十六进制摘要。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_references(skill_dir: Optional[Path] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    sdir = skill_dir or find_skill_dir(__file__)
    palettes = load_json(sdir / "references" / "palettes.json")
    journals = load_json(sdir / "references" / "journal_specs.json")
    return palettes, journals


def validate_readonly_sql(sql: str) -> str:
    """校验自定义 SQL 必须为单条只读 SELECT/WITH 查询。"""
    cleaned = sql.strip()
    # 移除单行与块注释后做检查
    no_comments = re.sub(r"--[^\n]*", " ", cleaned)
    no_comments = re.sub(r"/\*.*?\*/", " ", no_comments, flags=re.DOTALL).strip()
    no_strings = re.sub(r"'(?:''|[^'])*'", "''", no_comments)
    if no_strings.endswith(";"):
        no_strings = no_strings[:-1].strip()
    if ";" in no_strings:
        raise ValueError("仅允许执行单条只读 SQL 查询，禁止多语句拼接。")
    if not re.match(r"^(select|with)\b", no_strings, re.IGNORECASE):
        raise ValueError("自定义 SQL 必须以 SELECT 或 WITH 开头（只读模式）。")
    hit = BANNED_SQL_RE.search(no_strings)
    if hit:
        raise ValueError(f"只读安全拦截：SQL 包含禁止关键字 '{hit.group(1)}'。")
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    return cleaned


def open_sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """以只读 URI 模式打开 SQLite 数据库，防止意外写入或建库。"""
    resolved = db_path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"SQLite 文件不存在: {resolved}")
    posix_path = resolved.as_posix()
    if not posix_path.startswith("/"):
        posix_path = "/" + posix_path
    uri = "file:" + urllib.parse.quote(posix_path, safe="/:") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON;")
    return conn


def list_sqlite_tables(db_path: Path) -> List[Dict[str, Any]]:
    """读取 SQLite 数据库所有用户表及其列信息与行数。"""
    conn = open_sqlite_readonly(db_path)
    try:
        cur = conn.cursor()
        tables = [
            row[0]
            for row in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        result = []
        for tbl in tables:
            safe_tbl = '"' + tbl.replace('"', '""') + '"'
            cols = [
                {"cid": r[0], "name": r[1], "type": r[2], "notnull": r[3], "pk": r[5]}
                for r in cur.execute(f"PRAGMA table_info({safe_tbl})").fetchall()
            ]
            row_count = int(cur.execute(f"SELECT COUNT(*) FROM {safe_tbl}").fetchone()[0])
            result.append({"name": tbl, "row_count": row_count, "columns": cols})
        return result
    finally:
        conn.close()


def detect_text_encoding(path: Path) -> Tuple[str, bool]:
    """探测文本文件编码（支持 UTF-8-SIG / UTF-8 / UTF-16 LE/BE / UTF-32 / GB18030 / Latin-1）。"""
    enc, has_bom, _ = detect_text_encoding_detail(path)
    return enc, has_bom


def detect_text_encoding_detail(path: Path) -> Tuple[str, bool, List[str]]:
    """探测文本编码并返回 (encoding, has_bom, warnings)，显式披露无 BOM 猜测与乱码/替换字符。"""
    raw = path.read_bytes()
    warnings: List[str] = []
    if not raw:
        return "utf-8", False, warnings

    # 1. 精确 BOM 识别（UTF-32 优先于 UTF-16 LE）
    if raw.startswith(b"\xff\xfe\x00\x00") or raw.startswith(b"\x00\x00\xfe\xff"):
        return "utf-32", True, warnings
    if raw.startswith(b"\xef\xbb\xbf"):
        enc, has_bom = "utf-8-sig", True
        try:
            text = raw.decode(enc)
            if "\ufffd" in text:
                warnings.append(f"文件含 {text.count(chr(0xFFFD))} 个 Unicode 替换字符（U+FFFD），可能存在历史编码损坏。")
            return enc, has_bom, warnings
        except UnicodeDecodeError:
            warnings.append("文件包含 UTF-8 BOM 但正文字节非法，尝试严格回退探测。")
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        bom_label = "utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-16-be"
        try:
            text = raw.decode("utf-16")
            if "\ufffd" in text:
                warnings.append(f"{bom_label} 解码后含 {text.count(chr(0xFFFD))} 个 U+FFFD 替换字符。")
            return "utf-16", True, warnings
        except UnicodeDecodeError:
            warnings.append(f"检测到 {bom_label} BOM 但严格解码失败，尝试替换模式。")
            return "utf-16", True, warnings

    # 2. 无 BOM UTF-16 LE/BE 启发式探测（采样前 4096 字节偶/奇位 NUL 比例）
    sample = raw[:4096]
    if len(sample) >= 4 and b"\x00" in sample:
        evens = sample[0::2]
        odds = sample[1::2]
        even_nul = evens.count(0) / max(1, len(evens))
        odd_nul = odds.count(0) / max(1, len(odds))
        guess = None
        if odd_nul > 0.25 and even_nul < 0.08:
            guess = "utf-16-le"
        elif even_nul > 0.25 and odd_nul < 0.08:
            guess = "utf-16-be"
        if guess:
            try:
                text = raw.decode(guess)
                warnings.append(f"无 BOM 自动识别为 {guess}，建议下游复核中文/符号显示。")
                if "\ufffd" in text:
                    warnings.append(f"{guess} 解码后含 {text.count(chr(0xFFFD))} 个 U+FFFD 替换字符。")
                return guess, False, warnings
            except UnicodeDecodeError:
                pass

    # 3. 常规无 BOM 严格探测链
    for enc in ("utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            if enc == "gb18030":
                warnings.append("检测到非 UTF-8 文本，已按 GB18030 严格解码。")
            if "\ufffd" in text:
                warnings.append(f"{enc} 文本包含 {text.count(chr(0xFFFD))} 个既有 U+FFFD 替换字符，请核查原始源。")
            return enc, False, warnings
        except UnicodeDecodeError:
            continue

    # 4. 兜底：保留原始可读字节并诚实披露潜在乱码
    warnings.append("UTF-8/UTF-16/GB18030 严格解码均失败，已回退 latin-1 读取；可能含损坏字节或乱码。")
    return "latin-1", False, warnings


def decode_text_safe(path: Path) -> Tuple[str, Dict[str, Any]]:
    """安全解码文本文件并返回 (text, meta)。"""
    enc, has_bom, enc_warnings = detect_text_encoding_detail(path)
    raw = path.read_bytes()
    try:
        text = raw.decode(enc)
    except UnicodeDecodeError:
        text = raw.decode(enc, errors="replace")
        enc_warnings.append(f"{enc} 解码时发生字节替换（errors='replace'），存在 {text.count(chr(0xFFFD))} 个 U+FFFD。")
    return text, {"encoding": enc, "has_bom": has_bom, "encoding_warnings": enc_warnings}


def load_table(
    path: Path,
    fmt: str = "auto",
    table: Optional[str] = None,
    sql: Optional[str] = None,
) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any]]:
    """安全只读加载 CSV/TSV/JSON/SQLite 为 (columns, rows, meta)。"""
    ext = path.suffix.lower()
    actual_fmt = fmt.lower() if fmt and fmt.lower() != "auto" else ""
    if not actual_fmt:
        if ext in {".db", ".sqlite", ".sqlite3"}:
            actual_fmt = "sqlite"
        elif ext == ".tsv":
            actual_fmt = "tsv"
        elif ext == ".json":
            actual_fmt = "json"
        else:
            actual_fmt = "csv"

    meta: Dict[str, Any] = {
        "path": str(path),
        "format": actual_fmt,
        "sha256": sha256_file(path),
        "size_bytes": path.stat().st_size,
        "table": table,
        "sql": sql,
    }

    if actual_fmt == "sqlite":
        tables_info = list_sqlite_tables(path)
        meta["available_tables"] = [t["name"] for t in tables_info]
        conn = open_sqlite_readonly(path)
        try:
            cur = conn.cursor()
            if sql:
                safe_sql = validate_readonly_sql(sql)
                meta["sql_executed"] = safe_sql
                cur.execute(safe_sql)
            else:
                target_tbl = table or (tables_info[0]["name"] if tables_info else None)
                if not target_tbl:
                    raise ValueError(f"SQLite 数据库中没有用户表: {path}")
                if target_tbl not in meta["available_tables"]:
                    raise ValueError(f"SQLite 表 '{target_tbl}' 不存在；可用表: {meta['available_tables']}")
                meta["table"] = target_tbl
                safe_tbl = '"' + target_tbl.replace('"', '""') + '"'
                cur.execute(f"SELECT * FROM {safe_tbl}")
            columns = [desc[0] for desc in (cur.description or [])]
            rows = [dict(zip(columns, r)) for r in cur.fetchall()]
        finally:
            conn.close()
        meta["row_count"] = len(rows)
        return columns, rows, meta

    if actual_fmt == "json":
        text, enc_meta = decode_text_safe(path)
        meta.update(enc_meta)
        obj = json.loads(text)
        if isinstance(obj, dict):
            for key in ("data", "rows", "records", "items"):
                if isinstance(obj.get(key), list):
                    obj = obj[key]
                    break
        if isinstance(obj, list) and (not obj or isinstance(obj[0], dict)):
            columns: List[str] = []
            seen = set()
            for row in obj:
                for k in row.keys():
                    if k not in seen:
                        seen.add(k)
                        columns.append(str(k))
            rows = [{c: row.get(c, None) for c in columns} for row in obj]
            meta["row_count"] = len(rows)
            return columns, rows, meta
        if isinstance(obj, dict) and all(isinstance(v, list) for v in obj.values()):
            columns = [str(k) for k in obj.keys()]
            n = max((len(v) for v in obj.values()), default=0)
            rows = [{c: (obj[c][i] if i < len(obj[c]) else None) for c in columns} for i in range(n)]
            meta["row_count"] = len(rows)
            return columns, rows, meta
        raise ValueError(f"JSON 结构无法解析为二维表: {path}")

    # CSV / TSV
    text, enc_meta = decode_text_safe(path)
    meta.update(enc_meta)
    lines = text.splitlines()
    if not lines:
        meta["row_count"] = 0
        return [], [], meta
    delimiter = "\t" if actual_fmt == "tsv" else ","
    if actual_fmt == "csv":
        sample = "\n".join(lines[:20])
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = ","
    meta["delimiter"] = delimiter
    reader = csv.DictReader(lines, delimiter=delimiter)
    columns = [c.strip() if isinstance(c, str) else str(c) for c in (reader.fieldnames or [])]
    rows = []
    for raw_row in reader:
        cleaned_row = {}
        for k, v in raw_row.items():
            if k is None:
                continue
            cleaned_row[k.strip()] = v
        rows.append(cleaned_row)
    meta["row_count"] = len(rows)
    return columns, rows, meta


def is_missing_group_value(raw: Any, missing_tokens: Optional[Iterable[str]] = None) -> bool:
    """判断分组/分类单元格是否缺失；确保 SQLite NULL/JSON null/空串绝不被 str(None) 变成假分组 'None'。"""
    if raw is None:
        return True
    if isinstance(raw, float) and (math.isnan(raw) or math.isinf(raw)):
        return True
    s = str(raw).strip()
    if not s:
        return True
    # 保护真实数字 0 作为有效分类标签
    if _TRUE_ZERO_RE.match(s):
        return False
    tokens = {t.strip().lower() for t in (missing_tokens or DEFAULT_MISSING_TOKENS)}
    low = s.lower()
    return low in tokens or low in NOT_DETECTED_TOKENS


def classify_value(raw: Any, missing_tokens: Optional[Iterable[str]] = None) -> Tuple[str, Optional[float]]:
    """语义分类单个单元格值，严格分离缺失、ND、删失、哨兵、真值 0 与数值。"""
    tokens = {t.strip().lower() for t in (missing_tokens or DEFAULT_MISSING_TOKENS)}
    # 绝对红线：即使外部 missing_tokens 误含 '0'，也不得将真实数值 0 吞为缺失
    if raw is None:
        return "missing", None
    if isinstance(raw, bool):
        return "text", None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if math.isnan(val) or math.isinf(val):
            return "missing", None
        if val in SENTINEL_NUMBERS:
            return "sentinel_numeric", val
        if val == 0.0:
            return "true_zero", 0.0
        return "numeric", val
    s = str(raw).strip()
    # 兼容 Unicode 负号与千分位逗号；空/纯空白单元格永远视为 missing（即使自定义 missing_tokens 漏了 ""）
    s_norm = s.replace("\u2212", "-").replace("\u00a0", " ").strip()
    if not s_norm:
        return "missing", None
    low = s_norm.lower()
    if _TRUE_ZERO_RE.match(s_norm):
        return "true_zero", 0.0
    if low in NOT_DETECTED_TOKENS:
        return "not_detected", None
    if low in tokens:
        return "missing", None
    m_cen = CENSORED_RE.match(s_norm)
    if m_cen:
        return "below_detection", float(m_cen.group(2))
    s_num = s_norm.replace(",", "")
    try:
        val = float(s_num)
    except ValueError:
        return "text", None
    if math.isnan(val) or math.isinf(val):
        return "missing", None
    if val in SENTINEL_NUMBERS:
        return "sentinel_numeric", val
    if val == 0.0:
        return "true_zero", 0.0
    return "numeric", val


def extract_numeric_column(
    rows: Sequence[Dict[str, Any]],
    col: str,
    missing_tokens: Optional[Iterable[str]] = None,
) -> Tuple[List[float], Dict[str, int]]:
    """提取数值列有效值与详细质量计数（排除 missing/ND/sentinel/below_detection，保留 true_zero）。"""
    vals: List[float] = []
    counts = {
        "valid": 0,
        "true_zero": 0,
        "missing": 0,
        "not_detected": 0,
        "below_detection": 0,
        "sentinel_numeric": 0,
        "non_numeric_text": 0,
    }
    for row in rows:
        kind, num = classify_value(row.get(col), missing_tokens)
        if kind in ("numeric", "true_zero"):
            assert num is not None
            vals.append(num)
            counts["valid"] += 1
            if kind == "true_zero":
                counts["true_zero"] += 1
        elif kind == "text":
            counts["non_numeric_text"] += 1
        else:
            counts[kind] += 1
    return vals, counts


def infer_column_kind(
    rows: Sequence[Dict[str, Any]],
    col: str,
    missing_tokens: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """推断单列语义类型（numeric / datetime / categorical / id_like / empty）。"""
    total = len(rows)
    vals, counts = extract_numeric_column(rows, col, missing_tokens)
    non_missing_texts = []
    date_hits = 0
    for row in rows:
        raw = row.get(col)
        kind, _ = classify_value(raw, missing_tokens)
        if kind == "text":
            s = str(raw).strip()
            non_missing_texts.append(s)
            if DATE_RE.match(s):
                date_hits += 1
    non_missing = counts["valid"] + counts["non_numeric_text"]
    if non_missing == 0:
        return {"kind": "empty", "counts": counts, "unique_count": 0, "total": total}
    if date_hits >= max(3, int(0.8 * max(1, non_missing_texts.__len__()))):
        uniq = len(set(non_missing_texts))
        return {"kind": "datetime", "counts": counts, "unique_count": uniq, "total": total}
    if counts["valid"] / non_missing >= 0.85:
        uniq = len(set(vals))
        kind = "numeric_categorical" if (2 <= uniq <= 6 and all(float(v).is_integer() for v in vals[:200])) else "numeric"
        return {
            "kind": kind,
            "counts": counts,
            "unique_count": uniq,
            "total": total,
            "min": min(vals) if vals else None,
            "max": max(vals) if vals else None,
            "has_non_positive": any(v <= 0 for v in vals),
        }
    uniq_vals = [
        str(row.get(col)).strip()
        for row in rows
        if not is_missing_group_value(row.get(col), missing_tokens)
        and classify_value(row.get(col), missing_tokens)[0] != "sentinel_numeric"
    ]
    uniq = len(set(uniq_vals))
    if uniq > max(20, int(0.8 * non_missing)):
        kind = "id_like"
    else:
        kind = "categorical"
    return {"kind": kind, "counts": counts, "unique_count": uniq, "total": total}


# =====================================================================
# 纯标准库统计引擎（精确 p 值、置信区间与检验）
# =====================================================================

def _betacf(a: float, b: float, x: float) -> float:
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betai(a: float, b: float, x: float) -> float:
    """正则化不完全 Beta 函数 I_x(a, b)。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def student_t_sf(t_stat: float, df: float) -> float:
    """双尾 Student's t 检验 p 值。"""
    if df <= 0:
        return float("nan")
    if math.isinf(t_stat):
        return 0.0
    x = df / (df + t_stat * t_stat)
    return max(0.0, min(1.0, betai(0.5 * df, 0.5, x)))


def f_sf(f_stat: float, df1: float, df2: float) -> float:
    """单尾 F 分布上尾 p 值。"""
    if df1 <= 0 or df2 <= 0 or f_stat < 0:
        return float("nan")
    if f_stat == 0:
        return 1.0
    x = df2 / (df2 + df1 * f_stat)
    return max(0.0, min(1.0, betai(0.5 * df2, 0.5 * df1, x)))


def t_critical_95(df: float) -> float:
    """双尾 95% 置信区间精确临界值 t_{0.975, df}（二分法求解）。"""
    if df <= 0:
        return float("nan")
    if df > 1e6:
        return 1.959963984540054
    lo, hi = 1.0, 15.0 if df >= 1.0 else 100.0
    while student_t_sf(hi, df) > 0.05:
        hi *= 2.0
    for _ in range(70):
        mid = 0.5 * (lo + hi)
        if student_t_sf(mid, df) > 0.05:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def quantile(sorted_vals: Sequence[float], q: float) -> float:
    """线性插值分位数（与 NumPy default/R-7 一致）。"""
    n = len(sorted_vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return sorted_vals[0]
    pos = (n - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def descriptive_stats(values: Sequence[float]) -> Dict[str, Any]:
    """计算完整描述性统计量（含 ddof=1 标准差、精确 t-CI95 与 Tukey IQR 异常值标记）。"""
    n = len(values)
    if n == 0:
        return {"n": 0}
    s_vals = sorted(values)
    mean = sum(s_vals) / n
    if n >= 2:
        var = sum((v - mean) ** 2 for v in s_vals) / (n - 1)
        sd = math.sqrt(max(0.0, var))
        se = sd / math.sqrt(n)
        t_crit = t_critical_95(n - 1)
        ci_half = t_crit * se
    else:
        sd = 0.0
        se = 0.0
        ci_half = 0.0
    q1 = quantile(s_vals, 0.25)
    med = quantile(s_vals, 0.5)
    q3 = quantile(s_vals, 0.75)
    iqr = q3 - q1
    lo_fence = q1 - 1.5 * iqr
    hi_fence = q3 + 1.5 * iqr
    outlier_idx = [i for i, v in enumerate(values) if v < lo_fence or v > hi_fence]
    if n >= 3 and sd > 0:
        m3 = sum((v - mean) ** 3 for v in s_vals) / n
        skew = (m3 / (sd ** 3)) * math.sqrt(n * (n - 1)) / (n - 2)
    else:
        skew = 0.0
    return {
        "n": n,
        "mean": round(mean, 6),
        "sd": round(sd, 6),
        "se": round(se, 6),
        "ci95_half": round(ci_half, 6),
        "ci95_low": round(mean - ci_half, 6),
        "ci95_high": round(mean + ci_half, 6),
        "min": round(s_vals[0], 6),
        "q1": round(q1, 6),
        "median": round(med, 6),
        "q3": round(q3, 6),
        "max": round(s_vals[-1], 6),
        "iqr": round(iqr, 6),
        "iqr_lower_fence": round(lo_fence, 6),
        "iqr_upper_fence": round(hi_fence, 6),
        "outlier_count_iqr": len(outlier_idx),
        "outlier_indices_iqr": outlier_idx[:50],
        "skewness": round(skew, 6),
    }


def _average_ranks(vals: Sequence[float]) -> List[float]:
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> Dict[str, Any]:
    n = len(xs)
    if n < 2 or len(ys) != n:
        return {"n": n, "r": None, "p": None, "constant": False}
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return {"n": n, "r": None, "p": None, "constant": True}
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    if n <= 2:
        p = None
    elif abs(r) >= 1.0 - 1e-12:
        p = 0.0
    else:
        t_stat = r * math.sqrt((n - 2) / (1.0 - r * r))
        p = student_t_sf(t_stat, n - 2)
    return {
        "n": n,
        "r": round(r, 6),
        "p": round(p, 12) if p is not None else None,
        "constant": False,
    }


def spearman_corr(xs: Sequence[float], ys: Sequence[float]) -> Dict[str, Any]:
    if len(xs) < 2 or len(xs) != len(ys):
        return {"n": len(xs), "rho": None, "p": None}
    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    res = pearson_corr(rx, ry)
    return {"n": res["n"], "rho": res["r"], "p": res["p"]}


def ols_regression(xs: Sequence[float], ys: Sequence[float]) -> Dict[str, Any]:
    """简单线性回归 OLS（含斜率、截距、R²、双尾 p 值与自由度充足性置信带标记）。"""
    n = len(xs)
    if n < 3 or len(ys) != n:
        return {"n": n, "valid": False, "ci_band_status": f"undefined (insufficient df: n={n} < 3)"}
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0:
        return {"n": n, "valid": False, "reason": "X 方差为 0", "ci_band_status": "undefined (zero X variance)"}
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    sse = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - sse / syy if syy > 0 else 0.0
    s_err = math.sqrt(max(0.0, sse / (n - 2)))
    se_slope = s_err / math.sqrt(sxx)
    if se_slope == 0:
        t_stat = float("inf") if slope != 0 else 0.0
        ci_band_status = "degenerate (zero residual variance)"
    else:
        t_stat = slope / se_slope
        ci_band_status = "ok"
    p_slope = student_t_sf(t_stat, n - 2)
    t_crit = t_critical_95(n - 2)
    return {
        "n": n,
        "df": n - 2,
        "valid": True,
        "ci_band_status": ci_band_status,
        "slope": round(slope, 6),
        "intercept": round(intercept, 6),
        "r2": round(max(0.0, min(1.0, r2)), 6),
        "s_err": round(s_err, 6),
        "se_slope": round(se_slope, 6),
        "slope_ci95_low": round(slope - t_crit * se_slope, 6),
        "slope_ci95_high": round(slope + t_crit * se_slope, 6),
        "p_slope": round(p_slope, 12),
        "x_mean": round(mx, 6),
        "sxx": round(sxx, 6),
        "t_crit_95": round(t_crit, 6),
    }


def welch_t_test(g1: Sequence[float], g2: Sequence[float]) -> Dict[str, Any]:
    """Welch 不等方差双样本 t 检验。"""
    n1, n2 = len(g1), len(g2)
    if n1 < 2 or n2 < 2:
        return {"valid": False, "reason": "样本量不足（每组至少需要 2 个观测）"}
    m1, m2 = sum(g1) / n1, sum(g2) / n2
    v1 = sum((x - m1) ** 2 for x in g1) / (n1 - 1)
    v2 = sum((x - m2) ** 2 for x in g2) / (n2 - 1)
    se2 = v1 / n1 + v2 / n2
    if se2 == 0:
        return {"valid": False, "reason": "两组方差均为 0"}
    t_stat = (m1 - m2) / math.sqrt(se2)
    denom = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
    df = (se2 ** 2) / denom if denom > 0 else float(n1 + n2 - 2)
    p = student_t_sf(t_stat, df)
    return {"valid": True, "test": "Welch's t-test", "t": round(t_stat, 6), "df": round(df, 3), "p": round(p, 12)}


def one_way_anova(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    """单因素方差分析（ANOVA F 检验）。"""
    valid_groups = [g for g in groups if len(g) >= 2]
    k = len(valid_groups)
    if k < 2:
        return {"valid": False, "reason": "有效分组不足 2 组"}
    n_total = sum(len(g) for g in valid_groups)
    if n_total <= k:
        return {"valid": False, "reason": "自由度不足"}
    grand_mean = sum(sum(g) for g in valid_groups) / n_total
    ss_between = sum(len(g) * ((sum(g) / len(g)) - grand_mean) ** 2 for g in valid_groups)
    ss_within = sum(sum((x - sum(g) / len(g)) ** 2 for x in g) for g in valid_groups)
    df1 = k - 1
    df2 = n_total - k
    ms_between = ss_between / df1
    ms_within = ss_within / df2
    if ms_within == 0:
        return {"valid": False, "reason": "组内方差为 0"}
    f_stat = ms_between / ms_within
    p = f_sf(f_stat, df1, df2)
    return {
        "valid": True,
        "test": "One-way ANOVA",
        "f": round(f_stat, 6),
        "df1": df1,
        "df2": df2,
        "p": round(p, 12),
    }


def bh_fdr(p_values: Sequence[float]) -> List[float]:
    """Benjamini-Hochberg FDR 多重比较校正。"""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda pair: pair[1])
    q_vals = [0.0] * m
    running_min = 1.0
    for rank in range(m, 0, -1):
        idx, p = indexed[rank - 1]
        adj = min(1.0, p * m / rank)
        running_min = min(running_min, adj)
        q_vals[idx] = round(running_min, 12)
    return q_vals


def holm_adjust(p_values: Sequence[float]) -> List[float]:
    """Holm-Bonferroni 逐步下降多重比较校正。"""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda pair: pair[1])
    adj = [0.0] * m
    running_max = 0.0
    for i, (idx, p) in enumerate(indexed):
        val = min(1.0, p * (m - i))
        running_max = max(running_max, val)
        adj[idx] = round(running_max, 12)
    return adj


def norm_sf_two_sided(z: float) -> float:
    """标准正态双尾 p 值。"""
    return max(0.0, min(1.0, math.erfc(abs(z) / math.sqrt(2.0))))


def chi2_sf(x: float, df: float) -> float:
    """卡方分布上尾 p 值 Q(df/2, x/2)（纯标准库正则化不完全 Gamma 函数）。"""
    if df <= 0 or x < 0:
        return float("nan")
    if x == 0:
        return 1.0
    a = 0.5 * df
    xx = 0.5 * x
    gln = math.lgamma(a)
    if xx < a + 1.0:
        # 级数展开 P(a, xx) -> Q = 1 - P
        ap = a
        summ = 1.0 / a
        delta = summ
        for _ in range(200):
            ap += 1.0
            delta *= xx / ap
            summ += delta
            if abs(delta) < abs(summ) * 1e-12:
                break
        p_low = summ * math.exp(-xx + a * math.log(xx) - gln)
        return max(0.0, min(1.0, 1.0 - p_low))
    # Lentz 连分数展开 Q(a, xx)
    fpmin = 1e-300
    b = xx + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / max(abs(b), fpmin) * (1.0 if b >= 0 else -1.0)
    h = d
    for i in range(1, 201):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    return max(0.0, min(1.0, math.exp(-xx + a * math.log(xx) - gln) * h))


def _tie_sum(ranks: Sequence[float]) -> float:
    counts: Dict[float, int] = {}
    for r in ranks:
        counts[r] = counts.get(r, 0) + 1
    return sum(t ** 3 - t for t in counts.values() if t > 1)


def kruskal_wallis(groups: Sequence[Sequence[float]]) -> Dict[str, Any]:
    """结校正（tie-corrected）Kruskal-Wallis H 非参数多组检验。"""
    valid_groups = [list(g) for g in groups if len(g) >= 1]
    k = len(valid_groups)
    if k < 2:
        return {"valid": False, "reason": "有效分组不足 2 组"}
    all_vals = [v for g in valid_groups for v in g]
    n = len(all_vals)
    if n <= k:
        return {"valid": False, "reason": "样本量不足"}
    ranks = _average_ranks(all_vals)
    pos = 0
    h_num = 0.0
    for g in valid_groups:
        ng = len(g)
        rg_sum = sum(ranks[pos:pos + ng])
        h_num += (rg_sum * rg_sum) / ng
        pos += ng
    h_raw = (12.0 / (n * (n + 1.0))) * h_num - 3.0 * (n + 1.0)
    t_sum = _tie_sum(ranks)
    denom = 1.0 - t_sum / (n ** 3 - n) if n > 1 else 0.0
    if denom <= 0:
        return {"valid": False, "reason": "所有观测值完全相同（结校正分母为 0）"}
    h_corr = h_raw / denom
    df = k - 1
    p = chi2_sf(h_corr, df)
    return {
        "valid": True,
        "test": "Kruskal-Wallis (tie-corrected)",
        "h": round(h_corr, 6),
        "df": df,
        "p": round(p, 12),
    }


def dunn_pairwise_holm(group_values: Dict[str, List[float]], max_groups: int = 6) -> List[Dict[str, Any]]:
    """结校正 Dunn 事后两两检验 + Holm-Bonferroni 校正。"""
    names = [g for g, vals in group_values.items() if len(vals) >= 1]
    if len(names) < 2 or len(names) > max_groups:
        return []
    all_vals = [v for g in names for v in group_values[g]]
    n = len(all_vals)
    if n <= len(names):
        return []
    ranks = _average_ranks(all_vals)
    t_sum = _tie_sum(ranks)
    c_var = (n * (n + 1.0)) / 12.0 - t_sum / (12.0 * (n - 1.0)) if n > 1 else 0.0
    if c_var <= 0:
        return []
    mean_ranks: Dict[str, float] = {}
    pos = 0
    for g in names:
        ng = len(group_values[g])
        mean_ranks[g] = sum(ranks[pos:pos + ng]) / ng
        pos += ng
    pairs: List[Dict[str, Any]] = []
    raw_ps: List[float] = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            ga, gb = names[i], names[j]
            na, nb = len(group_values[ga]), len(group_values[gb])
            se = math.sqrt(c_var * (1.0 / na + 1.0 / nb))
            z = (mean_ranks[ga] - mean_ranks[gb]) / se if se > 0 else 0.0
            p_raw = norm_sf_two_sided(z)
            raw_ps.append(p_raw)
            pairs.append({
                "test": "Dunn",
                "group_a": ga,
                "group_b": gb,
                "n_a": na,
                "n_b": nb,
                "z": round(z, 6),
                "p_raw": round(p_raw, 12),
            })
    adj_holm = holm_adjust(raw_ps)
    for item, p_adj in zip(pairs, adj_holm):
        item["p_holm"] = p_adj
        item["stars"] = sig_stars(p_adj)
    return pairs


def wide_to_long(
    rows: Sequence[Dict[str, Any]],
    id_vars: Sequence[str],
    value_vars: Sequence[str],
    var_name: str = "variable",
    value_name: str = "value",
) -> List[Dict[str, Any]]:
    """无损宽转长表变换：空值保持原样（None），绝不把空白转成 0。"""
    out: List[Dict[str, Any]] = []
    for r in rows:
        base = {k: r.get(k) for k in id_vars}
        for vv in value_vars:
            item = dict(base)
            item[var_name] = vv
            raw_val = r.get(vv)
            item[value_name] = None if (raw_val is None or (isinstance(raw_val, str) and raw_val.strip() == "")) else raw_val
            out.append(item)
    return out


def format_p_value(p: Optional[float]) -> str:
    if p is None or (isinstance(p, float) and math.isnan(p)):
        return "NA"
    if p < 1e-4:
        return f"p = {p:.2e}"
    return f"p = {p:.4f}"


def sig_stars(p: Optional[float]) -> str:
    if p is None or (isinstance(p, float) and math.isnan(p)):
        return "ns"
    if p < 0.001:
        return "***"
    if p < 0.01:
        return "**"
    if p < 0.05:
        return "*"
    return "ns"


# =====================================================================
# 色觉障碍模拟、灰度对比度与感知色差审计（纯标准库）
# =====================================================================

# Machado et al. (2009) severity = 1.0 RGB simulation matrices
_CVD_MATRICES = {
    "protanopia": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    "deuteranopia": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
}


def hex_to_rgb(hx: str) -> Tuple[int, int, int]:
    h = hx.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) != 6:
        raise ValueError(f"非法颜色值: {hx}")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_to_hex(rgb: Tuple[float, float, float]) -> str:
    r = max(0, min(255, int(round(rgb[0]))))
    g = max(0, min(255, int(round(rgb[1]))))
    b = max(0, min(255, int(round(rgb[2]))))
    return f"#{r:02X}{g:02X}{b:02X}"


def _srgb_to_lin(c: float) -> float:
    x = max(0.0, min(1.0, c / 255.0))
    return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4


def _lin_to_srgb(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 255.0 * (12.92 * x if x <= 0.0031308 else 1.055 * (x ** (1.0 / 2.4)) - 0.055)


def relative_luminance(hx: str) -> float:
    r, g, b = hex_to_rgb(hx)
    return 0.2126 * _srgb_to_lin(r) + 0.7152 * _srgb_to_lin(g) + 0.0722 * _srgb_to_lin(b)


def contrast_ratio(c1: str, c2: str) -> float:
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def simulate_cvd(hx: str, mode: str) -> str:
    mat = _CVD_MATRICES[mode]
    r, g, b = hex_to_rgb(hx)
    lr, lg, lb = _srgb_to_lin(r), _srgb_to_lin(g), _srgb_to_lin(b)
    sr = mat[0][0] * lr + mat[0][1] * lg + mat[0][2] * lb
    sg = mat[1][0] * lr + mat[1][1] * lg + mat[1][2] * lb
    sb = mat[2][0] * lr + mat[2][1] * lg + mat[2][2] * lb
    return rgb_to_hex((_lin_to_srgb(sr), _lin_to_srgb(sg), _lin_to_srgb(sb)))


def _rgb_to_lab(hx: str) -> Tuple[float, float, float]:
    r, g, b = hex_to_rgb(hx)
    lr, lg, lb = _srgb_to_lin(r), _srgb_to_lin(g), _srgb_to_lin(b)
    # sRGB -> XYZ (D65)
    x = (0.4124564 * lr + 0.3575761 * lg + 0.1804375 * lb) / 0.95047
    y = (0.2126729 * lr + 0.7151522 * lg + 0.0721750 * lb) / 1.00000
    z = (0.0193339 * lr + 0.1191920 * lg + 0.9503041 * lb) / 1.08883

    def f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > 0.008856 else (7.787 * t + 16.0 / 116.0)

    fx, fy, fz = f(x), f(y), f(z)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def delta_e_76(c1: str, c2: str) -> float:
    l1, a1, b1 = _rgb_to_lab(c1)
    l2, a2, b2 = _rgb_to_lab(c2)
    return math.sqrt((l1 - l2) ** 2 + (a1 - a2) ** 2 + (b1 - b2) ** 2)


def interpolate_colormap(stops: Sequence[str], t: float) -> str:
    """在色标停靠点间线性插值生成颜色。"""
    t = max(0.0, min(1.0, t))
    if len(stops) == 1:
        return stops[0]
    pos = t * (len(stops) - 1)
    idx = min(int(math.floor(pos)), len(stops) - 2)
    frac = pos - idx
    r1, g1, b1 = hex_to_rgb(stops[idx])
    r2, g2, b2 = hex_to_rgb(stops[idx + 1])
    return rgb_to_hex((r1 + (r2 - r1) * frac, g1 + (g2 - g1) * frac, b1 + (b2 - b1) * frac))


def audit_categorical_palette(colors: Sequence[str], n_used: Optional[int] = None) -> Dict[str, Any]:
    """定量审计分类色板在正常视觉、红/绿色盲模拟与灰度亮度下的可区分性。"""
    used = list(colors[:n_used]) if n_used is not None else list(colors)
    if len(used) <= 1:
        return {"status": "pass", "colors_checked": len(used), "min_delta_e_normal": None, "min_delta_e_protan": None, "min_delta_e_deutan": None, "min_luminance_diff": None}
    min_norm = float("inf")
    min_prot = float("inf")
    min_deut = float("inf")
    min_lum = float("inf")
    worst_cvd_pair = None
    for i in range(len(used)):
        for j in range(i + 1, len(used)):
            c1, c2 = used[i], used[j]
            dn = delta_e_76(c1, c2)
            dp = delta_e_76(simulate_cvd(c1, "protanopia"), simulate_cvd(c2, "protanopia"))
            dd = delta_e_76(simulate_cvd(c1, "deuteranopia"), simulate_cvd(c2, "deuteranopia"))
            dl = abs(relative_luminance(c1) - relative_luminance(c2))
            min_norm = min(min_norm, dn)
            min_lum = min(min_lum, dl)
            if dp < min_prot:
                min_prot = dp
            if dd < min_deut:
                min_deut = dd
            if min(dp, dd) <= min(min_prot, min_deut):
                worst_cvd_pair = [c1, c2]
    cvd_floor = min(min_prot, min_deut)
    status = "pass"
    warnings = []
    if cvd_floor < 10.0:
        status = "warn"
        warnings.append(f"色盲模拟最小色差 ΔE={cvd_floor:.1f} < 10，建议配合形状/线型/图案冗余编码。")
    if min_lum < 0.03:
        status = "warn"
        warnings.append(f"灰度亮度最小差值 {min_lum:.3f} < 0.03，黑白打印时部分组可能接近，建议叠加不同标记形状。")
    return {
        "status": status,
        "colors_checked": len(used),
        "min_delta_e_normal": round(min_norm, 2),
        "min_delta_e_protan": round(min_prot, 2),
        "min_delta_e_deutan": round(min_deut, 2),
        "min_luminance_diff": round(min_lum, 4),
        "worst_cvd_pair": worst_cvd_pair,
        "warnings": warnings,
    }


def audit_sequential_palette(stops: Sequence[str]) -> Dict[str, Any]:
    lums = [relative_luminance(c) for c in stops]
    inc = all(lums[i] <= lums[i + 1] + 1e-4 for i in range(len(lums) - 1))
    dec = all(lums[i] >= lums[i + 1] - 1e-4 for i in range(len(lums) - 1))
    monotonic = inc or dec
    return {
        "status": "pass" if monotonic else "warn",
        "luminances": [round(l, 4) for l in lums],
        "monotonic": monotonic,
    }


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def parse_png_info(path: Path) -> Dict[str, Any]:
    """纯标准库读取 PNG 宽高与 pHYs DPI 元数据。"""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return {"valid": False, "reason": "非合法 PNG 文件头"}
    pos = 8
    width = height = 0
    dpi_x = dpi_y = None
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        if ctype == b"IHDR" and len(chunk) >= 8:
            width, height = struct.unpack(">II", chunk[:8])
        elif ctype == b"pHYs" and len(chunk) >= 9:
            px_per_m_x, px_per_m_y, unit = struct.unpack(">IIB", chunk[:9])
            if unit == 1:
                dpi_x = round(px_per_m_x * 0.0254, 1)
                dpi_y = round(px_per_m_y * 0.0254, 1)
        elif ctype == b"IEND":
            break
        pos += 12 + length
    return {"valid": width > 0 and height > 0, "width_px": width, "height_px": height, "dpi_x": dpi_x, "dpi_y": dpi_y}


def parse_pdf_info(path: Path) -> Dict[str, Any]:
    """纯标准库检查 PDF 文件头、页数提示与字体嵌入/Type42 痕迹。"""
    raw = path.read_bytes()
    valid = raw.startswith(b"%PDF-")
    has_font = b"/Font" in raw
    has_truetype = b"/TrueType" in raw or b"/FontFile2" in raw or b"/Type0" in raw
    return {
        "valid": valid,
        "size_bytes": len(raw),
        "has_font_dict": has_font,
        "has_embedded_truetype_hint": has_truetype,
    }


def make_nice_ticks(vmin: float, vmax: float, target: int = 5) -> List[float]:
    """Heckbert 风格可读坐标轴刻度生成。"""
    if math.isnan(vmin) or math.isnan(vmax):
        return [0.0, 1.0]
    if vmin == vmax:
        pad = abs(vmin) * 0.1 if vmin != 0 else 1.0
        vmin, vmax = vmin - pad, vmax + pad
    span = vmax - vmin
    raw_step = span / max(1, target)
    mag = 10 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.5:
        step = 1.0 * mag
    elif norm <= 3.0:
        step = 2.0 * mag
    elif norm <= 7.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag
    start = math.floor(vmin / step) * step
    end = math.ceil(vmax / step) * step
    ticks = []
    cur = start
    while cur <= end + step * 1e-6 and len(ticks) < 20:
        ticks.append(round(cur, 10))
        cur += step
    return ticks


def format_tick(val: float) -> str:
    if abs(val) < 1e-12:
        return "0"
    if abs(val) >= 1e5 or (0 < abs(val) < 1e-3):
        return f"{val:.2e}"
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{val:.3g}"


_UNIT_SUFFIX_MAP = {
    "mpa": "MPa", "kpa": "kPa", "pa": "Pa", "gpa": "GPa",
    "kgm3": "kg/m³", "kg_m3": "kg/m³", "gm3": "g/m³", "g_l": "g/L", "mg_l": "mg/L", "ug_ml": "μg/mL",
    "mm": "mm", "cm": "cm", "m": "m", "nm": "nm", "um": "μm",
    "kg": "kg", "g": "g", "mg": "mg", "ug": "μg",
    "ml": "mL", "l": "L", "mol_l": "mol/L",
    "c": "°C", "degc": "°C", "k": "K",
    "pct": "%", "percent": "%",
    "h": "h", "hr": "h", "min": "min", "s": "s", "day": "days", "days": "days",
    "hz": "Hz", "v": "V", "a": "A", "w": "W",
}


def infer_unit_from_colname(col: str) -> str:
    """仅从列名显式括号/后缀提取单位，绝不凭空编造单位。"""
    if not col:
        return ""
    m = re.search(r"[\(\[（]([^\)\]）]{1,18})[\)\]）]", col)
    if m:
        raw = m.group(1).strip()
        if raw.lower() in ("dimensionless", "unitless", "无量纲"):
            return "dimensionless"
        return raw
    if col.endswith("%"):
        return "%"
    low = col.lower()
    for suf, std_unit in _UNIT_SUFFIX_MAP.items():
        if low.endswith("_" + suf) or low.endswith("-" + suf):
            return std_unit
    return ""


def pairwise_welch_fdr(group_values: Dict[str, List[float]], max_groups: int = 6) -> List[Dict[str, Any]]:
    """多组间两两 Welch t 检验并进行 Benjamini-Hochberg FDR 多重比较校正。"""
    names = [g for g, vals in group_values.items() if len(vals) >= 2]
    if len(names) < 2 or len(names) > max_groups:
        return []
    pairs: List[Dict[str, Any]] = []
    raw_ps: List[float] = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            ga, gb = names[i], names[j]
            res = welch_t_test(group_values[ga], group_values[gb])
            if not res.get("valid"):
                continue
            p_raw = float(res["p"])
            raw_ps.append(p_raw)
            pairs.append({
                "group_a": ga,
                "group_b": gb,
                "n_a": len(group_values[ga]),
                "n_b": len(group_values[gb]),
                "t": res["t"],
                "df": res["df"],
                "p_raw": round(p_raw, 12),
            })
    if not pairs:
        return []
    q_vals = bh_fdr(raw_ps)
    h_vals = holm_adjust(raw_ps)
    for item, q, ph in zip(pairs, q_vals, h_vals):
        item["q_fdr"] = q
        item["p_holm"] = ph
        item["stars"] = sig_stars(q)
    return pairs


def probe_fonts() -> Dict[str, Any]:
    """探测系统与 matplotlib 可用的中文字体和西文字体，避免中文方块乱码。"""
    import importlib.util
    cjk_hints = ["noto sans cjk", "source han sans", "microsoft yahei", "wenquanyi", "wqy", "pingfang", "simhei", "heiti", "droid sans fallback", "msyh", "simsun"]
    latin_hints = ["dejavu sans", "arial", "helvetica", "liberation sans", "times new roman", "calibri"]
    detected_cjk: List[str] = []
    detected_latin: List[str] = []
    mpl_fonts: List[str] = []

    if importlib.util.find_spec("matplotlib") is not None:
        try:
            from matplotlib import font_manager
            mpl_fonts = sorted({f.name for f in font_manager.fontManager.ttflist})
            for hint in cjk_hints:
                for fn in mpl_fonts:
                    if hint in fn.lower() and fn not in detected_cjk:
                        detected_cjk.append(fn)
            for hint in latin_hints:
                for fn in mpl_fonts:
                    if hint in fn.lower() and fn not in detected_latin:
                        detected_latin.append(fn)
        except Exception:
            pass

    if not detected_cjk:
        for d in (Path("C:/Windows/Fonts"), Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path("/System/Library/Fonts")):
            if not d.exists():
                continue
            try:
                for fp in d.rglob("*"):
                    if fp.suffix.lower() not in (".ttf", ".ttc", ".otf"):
                        continue
                    low = fp.stem.lower()
                    if any(h.replace(" ", "") in low.replace(" ", "").replace("-", "") for h in cjk_hints):
                        if fp.stem not in detected_cjk:
                            detected_cjk.append(fp.stem)
                    elif any(h.replace(" ", "") in low.replace(" ", "").replace("-", "") for h in latin_hints):
                        if fp.stem not in detected_latin:
                            detected_latin.append(fp.stem)
            except OSError:
                continue

    return {
        "has_cjk_font": len(detected_cjk) > 0,
        "detected_cjk_fonts": detected_cjk[:8],
        "detected_latin_fonts": detected_latin[:8],
    }


def audit_svg_font_sizes(svg_text: str, width_mm: float, min_font_pt: float) -> Dict[str, Any]:
    """核验 SVG 缩放到目标期刊物理栏宽（mm）后的实际最小印刷字号（pt）。"""
    m_vb = re.search(r'viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)\s*"', svg_text)
    if not m_vb:
        return {"status": "warn", "reason": "未找到 viewBox，无法换算物理印刷字号。"}
    vb_w = float(m_vb.group(1))
    if vb_w <= 0 or width_mm <= 0:
        return {"status": "warn", "reason": "viewBox 或 width_mm 非正数。"}
    pt_per_unit = (width_mm * 72.0 / 25.4) / vb_w
    # 兼容 XML font-size="7.5" 与 matplotlib CSS style="font-size: 7.5px; ..." / font: ... 7.5px ...
    sizes = [float(x) for x in re.findall(r'font-size="([\d.]+)"', svg_text)]
    if not sizes:
        sizes = [float(x) for x in re.findall(r'font-size:\s*([\d.]+)(?:px|pt)?', svg_text)]
    if not sizes:
        sizes = [float(x) for x in re.findall(r'font:\s*(?:\d+\s+){0,2}([\d.]+)(?:px|pt)\b', svg_text)]
    if not sizes:
        return {"status": "warn", "reason": "未检测到 font-size 属性。"}
    pts = [s * pt_per_unit for s in sizes]
    min_actual = round(min(pts), 2)
    max_actual = round(max(pts), 2)
    below = sum(1 for p in pts if p < min_font_pt - 1e-6)
    return {
        "status": "pass" if below == 0 else "warn",
        "width_mm": width_mm,
        "viewbox_width": vb_w,
        "pt_per_unit": round(pt_per_unit, 4),
        "journal_min_font_pt": min_font_pt,
        "min_font_pt_actual": min_actual,
        "max_font_pt_actual": max_actual,
        "below_floor_count": below,
        "text_elements_checked": len(sizes),
    }
