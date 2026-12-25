#!/usr/bin/env python3
"""论文转学术 PPT 公共基础与核心算法模块（纯 Python 3 标准库）。

提供：
1. 工具链探测、跨平台 CJK/Latin 字体探测、多编码读取、SHA-256 指纹与 result.json 契约；
2. 图表编号、定量数值/单位正则提取、中英文保护切句与 Markdown 管道表解析；
3. 轻量 NLP 与优化算法：学术分词、BM25、TextRank、TF-IDF 余弦、精确最大权二分匹配、
   Knuth-Plass 简化平方惩罚 DP 断行（含不可拆科研原子保护）、二分字号求解与 DP 均匀分页。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import struct
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 核心标准字体候选（优先无衬线跨平台安全字体）
DEFAULT_LATIN_FONT = "Arial"
DEFAULT_EA_FONT = "Noto Sans CJK SC"

# 中英文跨平台字体探测优先级（消灭 Linux LibreOffice 方块乱码）
CJK_FONT_PRIORITY: tuple[str, ...] = (
    "Noto Sans CJK SC",
    "Source Han Sans SC",
    "WenQuanYi Zen Hei",
    "Microsoft YaHei",
    "PingFang SC",
    "SimHei",
    "Noto Sans SC",
    "WenQuanYi Micro Hei",
    "Hiragino Sans GB",
    "Droid Sans Fallback",
    "Noto Sans CJK TC",
)

LATIN_FONT_PRIORITY: tuple[str, ...] = (
    "Calibri",
    "Liberation Sans",
    "DejaVu Sans",
    "Arial",
)

_FONT_FILE_HINTS: tuple[tuple[str, str], ...] = (
    ("notosanscjksc", "Noto Sans CJK SC"),
    ("notosanscjk-regular", "Noto Sans CJK SC"),
    ("notosanscjk", "Noto Sans CJK SC"),
    ("notosanssc", "Noto Sans SC"),
    ("sourcehansanssc", "Source Han Sans SC"),
    ("sourcehansanscn", "Source Han Sans SC"),
    ("wqy-zenhei", "WenQuanYi Zen Hei"),
    ("zenhei", "WenQuanYi Zen Hei"),
    ("wqy-microhei", "WenQuanYi Micro Hei"),
    ("microhei", "WenQuanYi Micro Hei"),
    ("msyh", "Microsoft YaHei"),
    ("pingfang", "PingFang SC"),
    ("simhei", "SimHei"),
    ("hiraginosansgb", "Hiragino Sans GB"),
    ("droidsansfallback", "Droid Sans Fallback"),
    ("calibri", "Calibri"),
    ("liberationsans", "Liberation Sans"),
    ("dejavusans", "DejaVu Sans"),
    ("arial", "Arial"),
)

_FONT_DETECT_CACHE: dict[str, Any] | None = None

# 常见科研数值与单位正则（保留原字符串便于严格溯源）
UNIT_PATTERN = (
    r"(?:%|pp|pts|ms|μs|us|ns|s|min|hr|h|day|days|"
    r"kHz|MHz|GHz|Hz|nm|μm|um|mm|cm|m|km|"
    r"mg|μg|ug|g|kg|dB|eV|keV|MeV|GeV|K|°C|℃|"
    r"mol|mmol|μmol|mM|μM|nM|Pa|kPa|MPa|GPa|"
    r"mW|W|kW|mV|V|mA|A|fps|KB|MB|GB|TB|"
    r"params|tokens|×|x)"
)

QUANT_NUMBER_RE = re.compile(
    rf"(?<![A-Za-z0-9_])("
    rf"(?:p\s*[<>≤≥=]\s*0?\.\d+(?:e[-+]?\d+)?)|"
    rf"(?:R[²2]\s*=\s*\d+(?:\.\d+)?)|"
    rf"(?:[-+−]?\d+(?:,\d{{3}})*(?:\.\d+)?\s*(?:±|\+/-)\s*\d+(?:\.\d+)?\s*(?:{UNIT_PATTERN})?)|"
    rf"(?:[-+−]?\d+(?:,\d{{3}})*(?:\.\d+)?\s*(?:{UNIT_PATTERN}))|"
    rf"(?:[-+−]?\d+\.\d+)"
    rf")(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

# 图表与公式编号正则（仅匹配同行水平空白，绝不跨行误拼上一行尾词与下一行数字）
REF_ID_RE = re.compile(
    r"(?:"
    r"(?P<en_kind>Figures?|Figs?|Tables?|Tbls?|Equations?|Eqs?|Algorithms?|Alg)\.?[ \t]*\(?(?P<en_num>[IVX]+|\d+[a-zA-Z]?)\)?"
    r"|"
    r"(?P<zh_kind>附图|附表|图|表|公式|算法)[ \t]*\(?(?P<zh_num>\d+[a-zA-Z]?)\)?"
    r")",
    re.IGNORECASE,
)

SCHEMATIC_KEYWORDS = (
    "overview", "architecture", "pipeline", "framework", "workflow",
    "schematic", "diagram", "illustration", "concept", "block diagram",
    "system design", "methodology", "model structure", "network structure",
    "示意", "架构", "流程", "框架", "原理图", "概念图", "结构图", "总体设计",
)
EXPERIMENTAL_KEYWORDS = (
    "accuracy", "precision", "recall", "f1", "auc", "roc", "ablation",
    "benchmark", "comparison", "curve", "error bar", "boxplot", "scatter",
    "histogram", "loss", "latency", "throughput", "correlation", "regression",
    "confusion matrix", "measured", "result", "evaluation", "performance",
    "p =", "p=", "p <", "p<", "±", "n =", "n=", "r²", "r2",
    "实验", "结果", "对比", "消融", "误差", "曲线", "准确率", "性能", "回归", "实测", "显著性",
)

SECTION_ROLE_KEYWORDS = {
    "abstract": ("abstract", "summary", "摘要", "概述"),
    "problem": (
        "introduction", "background", "motivation", "related work",
        "problem", "challenge", "引言", "背景", "研究现状", "问题", "动机",
    ),
    "method": (
        "method", "methodology", "approach", "model", "framework",
        "architecture", "algorithm", "design", "system", "materials and methods",
        "方法", "模型", "框架", "算法", "材料与方法", "技术路线", "系统设计",
    ),
    "experiment": (
        "experiment", "setup", "experimental", "dataset", "implementation",
        "protocol", "data collection", "evaluation setup", "实验设置", "数据集",
        "实现细节", "实验设计", "评估协议",
    ),
    "result": (
        "result", "evaluation", "finding", "benchmark", "performance",
        "main result", "empirical", "结果", "实验结果", "评估", "主要发现", "性能评估",
    ),
    "comparison": (
        "comparison", "baseline", "ablation", "sensitivity", "analysis",
        "case study", "对比", "消融", "敏感性", "分析", "案例分析",
    ),
    "limitation": (
        "limitation", "threat", "caveat", "failure mode", "weakness",
        "ethical", "scope", "future work", "discussion",
        "局限", "不足", "适用边界", "风险", "讨论", "未来工作", "假设与限制",
    ),
    "conclusion": (
        "conclusion", "concluding", "takeaway", "summary and conclusion",
        "结论", "总结", "结语",
    ),
    "references": ("reference", "acknowledg", "appendix", "参考文献", "致谢", "附录"),
}

_STOP_EN = frozenset({
    "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
    "has", "have", "had", "not", "but", "our", "their", "they", "them", "its",
    "can", "may", "will", "would", "could", "also", "into", "over", "under",
    "than", "then", "when", "where", "which", "while", "both", "each", "more",
    "most", "such", "some", "only", "very", "used", "using", "based", "been",
    "being", "between", "through", "across", "during", "after", "before",
    "about", "against", "without", "within", "these", "those", "there", "here",
    "all", "any", "one", "two", "three", "show", "shows", "shown", "fig", "table",
})
_STOP_ZH_CHARS = frozenset("的了在是和与为等对将及中上下也并通过本文我们提出方法进行使用可以")

# 不可拆原子正则（用于 DP 断行保护：图表编号 / 比较式 / 数值+误差+单位）
_WRAP_ATOMIC_RE = re.compile(
    rf"(?:"
    rf"(?:Figures?|Figs?|Tables?|Tbls?|Equations?|Eqs?|Algorithms?|Alg)\s*\.?\s*\(?(?:[IVX]+|\d+[a-zA-Z]?)\)?|"
    rf"(?:附图|附表|图|表|公式|算法)\s*\(?\d+[a-zA-Z]?\)?|"
    rf"p\s*[<>≤≥=]\s*0?\.\d+(?:e[-+]?\d+)?|"
    rf"R[²2]\s*=\s*\d+(?:\.\d+)?|"
    rf"n\s*=\s*\d+(?:,\d{{3}})*|"
    rf"[-+−]?\d+(?:,\d{{3}})*(?:\.\d+)?\s*(?:±|\+/-)\s*\d+(?:\.\d+)?\s*(?:{UNIT_PATTERN})?|"
    rf"[-+−]?\d+(?:,\d{{3}})*(?:\.\d+)?\s*(?:{UNIT_PATTERN})(?![A-Za-z0-9_])|"
    rf"[A-Za-z][A-Za-z0-9_\-\.]*[A-Za-z0-9]|"
    rf"[\u4e00-\u9fff]|"
    rf"\S"
    rf")",
    re.IGNORECASE,
)
_NO_LINE_START = frozenset("，。；：、！？）》】」』”’%‰,.!?;:)]}")
_NO_LINE_END = frozenset("（《【「『“‘([{#")
_NARROW_LATIN = frozenset("iljtfr.,:;!'|()[]{}")
_WIDE_LATIN = frozenset("mwMWQGDO@%")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _list_installed_fonts_via_fc() -> set[str]:
    fc_list = shutil.which("fc-list")
    if not fc_list:
        return set()
    try:
        proc = subprocess.run([fc_list, ":", "family"], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            return set()
        return {fam.strip() for ln in proc.stdout.splitlines() for fam in ln.split(",") if fam.strip()}
    except Exception:
        return set()


def _list_installed_fonts_via_dirs() -> set[str]:
    candidate_dirs: list[Path] = []
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    if windir:
        candidate_dirs.append(Path(windir) / "Fonts")
    candidate_dirs.extend([
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".local/share/fonts",
        Path.home() / ".fonts",
        Path("/System/Library/Fonts"),
        Path("/Library/Fonts"),
    ])
    found: set[str] = set()
    for d in candidate_dirs:
        if not d.exists() or not d.is_dir():
            continue
        try:
            for _root_dir, _dirs, files in os.walk(d):
                for fn in files:
                    low = fn.lower()
                    if not low.endswith((".ttf", ".ttc", ".otf")):
                        continue
                    compact = re.sub(r"[\s_\-]+", "", low)
                    for hint, fam in _FONT_FILE_HINTS:
                        if re.sub(r"[\s_\-]+", "", hint) in compact:
                            found.add(fam)
        except OSError:
            continue
    return found


def detect_cjk_and_latin_fonts(force_refresh: bool = False) -> dict[str, Any]:
    """自动探测跨平台中文字体（ea）与拉丁字体（latin），优先避免 LibreOffice 方块乱码。"""
    global _FONT_DETECT_CACHE
    if _FONT_DETECT_CACHE is not None and not force_refresh:
        return dict(_FONT_DETECT_CACHE)

    fc_fonts = _list_installed_fonts_via_fc()
    dir_fonts = set() if fc_fonts else _list_installed_fonts_via_dirs()
    source = "fc-list" if fc_fonts else ("font_dirs" if dir_fonts else "default")

    lower_map = {f.lower(): f for f in (fc_fonts | dir_fonts)}
    ea_hits = [c for c in CJK_FONT_PRIORITY if c.lower() in lower_map]
    latin_hits = [c for c in LATIN_FONT_PRIORITY if c.lower() in lower_map]

    ea_font = ea_hits[0] if ea_hits else DEFAULT_EA_FONT
    latin_font = latin_hits[0] if latin_hits else DEFAULT_LATIN_FONT
    info: dict[str, Any] = {
        "latin": latin_font,
        "ea": ea_font,
        "cs": latin_font,
        "source": source,
        "ea_installed": bool(ea_hits),
        "latin_installed": bool(latin_hits),
        "detected_ea_candidates": ea_hits,
        "detected_latin_candidates": latin_hits,
        "installed_families_lower": sorted(lower_map.keys())[:200],
    }
    _FONT_DETECT_CACHE = info
    return dict(info)


def normalize_pdf_text(text: str) -> str:
    """清理 PDF 提取文本中的空字节、常见连字、软连字符与英文跨行断词。"""
    if not text:
        return ""
    s = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00ad", "")
    for bad, good in (("\ufb00", "ff"), ("\ufb01", "fi"), ("\ufb02", "fl"), ("\ufb03", "ffi"), ("\ufb04", "ffl"), ("\u00a0", " ")):
        if bad in s:
            s = s.replace(bad, good)
    return re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", s)


def split_sentences_academic(text: str) -> list[str]:
    """中英文学术兼容切句：保护小数点、Fig. 1、Eq. (2)、et al.、e.g.、i.e.、vs. 等不误切。"""
    if not text:
        return []
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    # 先保护多词缩写，再保护单词缩写与小数点
    s = re.sub(r"\bet\s+al\.\s*", "et al<DOT> ", s, flags=re.I)
    s = re.sub(r"\b(e\.g|i\.e|cf|resp)\.\s*", lambda m: m.group(0).replace(".", "<DOT>"), s, flags=re.I)
    s = re.sub(
        r"\b(Fig|Figs|Eq|Eqs|Tab|Tabs|Table|Tbl|Ref|Refs|Sec|Alg|vs|approx|Dr|Prof|Mr|Mrs|Ms|No|Vol|pp)\.\s*",
        r"\1<DOT> ", s, flags=re.I,
    )
    # 保护单字母人名缩写（如 "J. Smith"）及小数点（"92.4%", "v2.0"）
    s = re.sub(r"\b([A-Z])\.\s+(?=[A-Z][a-z])", r"\1<DOT> ", s)
    s = re.sub(r"(\d)\.(\d)", r"\1<DEC>\2", s)
    # 英文句末切分：句点/问号/感叹号/分号后接空白+大写/数字/引号/中文；中文句末符直接切
    raw_parts = re.split(r"(?<=[。！？；!?])\s*|(?<=[\.;])\s+(?=[A-Z0-9\u4e00-\u9fff\"'“(（])|\n+", s)
    sents: list[str] = []
    for p in raw_parts:
        clean = p.replace("<DOT>", ".").replace("<DEC>", ".")
        clean = re.sub(r"\s+", " ", clean).strip()
        if not clean:
            continue
        # 极短碎片合并到前句（如单独的 "et al." 或编号前缀）
        if len(clean) < 8 and sents and not clean.startswith(("#", "|")):
            sents[-1] = sents[-1] + " " + clean
        elif len(clean) >= 8:
            sents.append(clean)
    return sents


def parse_markdown_tables(text: str, source_file: str = "", page: int = 1, section: str = "") -> list[dict[str, Any]]:
    """从 Markdown/文本中解析真实存在的管道表格（绝不捏造）。"""
    lines = (text or "").splitlines()
    tables: list[dict[str, Any]] = []
    i = 0
    while i < len(lines) - 1:
        hdr_ln, sep_ln = lines[i].strip(), lines[i + 1].strip()
        if "|" in hdr_ln and "|" in sep_ln and re.match(r"^\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?$", sep_ln):
            headers = [c.strip() for c in hdr_ln.strip("|").split("|")]
            rows: list[list[str]] = []
            j = i + 2
            while j < len(lines):
                rln = lines[j].strip()
                if not rln or "|" not in rln or re.match(r"^\|?\s*[-:\s|]+\|?$", rln):
                    break
                cells = [c.strip() for c in rln.strip("|").split("|")]
                cells = (cells + [""] * len(headers))[:len(headers)]
                rows.append(cells)
                j += 1
            if headers and rows:
                caption = lines[i - 1].strip() if (i > 0 and re.match(r"^(?:Table|Tbl|表)\s*\.?\s*\d+", lines[i - 1].strip(), re.I)) else ""
                tables.append({"headers": headers, "rows": rows, "caption": caption, "source_file": source_file, "page": page, "section": section})
            i = j
            continue
        i += 1
    return tables


def detect_tools() -> dict[str, Any]:
    """探测当前环境可用的 Python 库与命令行工具。"""
    py_mods = {
        name: bool(importlib.util.find_spec(name))
        for name in ("pptx", "pypdf", "PyPDF2", "fitz", "pdfplumber", "PIL", "lxml", "matplotlib")
    }
    cli_cmds = {
        name: shutil.which(name) or ""
        for name in ("pdftotext", "pdftoppm", "pdfinfo", "libreoffice", "soffice", "fc-list", "tesseract")
    }
    return {
        "python_modules": py_mods,
        "cli_commands": cli_cmds,
        "has_pptx_lib": py_mods["pptx"],
        "has_pdf_text_tool": bool(cli_cmds["pdftotext"] or py_mods["fitz"] or py_mods["pypdf"] or py_mods["PyPDF2"] or py_mods["pdfplumber"]),
        "has_pdf_render_tool": bool(cli_cmds["pdftoppm"] or py_mods["fitz"]),
        "has_office_renderer": bool(cli_cmds["libreoffice"] or cli_cmds["soffice"]),
        "has_ocr_tool": bool(cli_cmds["tesseract"]),
        "has_font_discovery": bool(cli_cmds["fc-list"]),
        "pptx_backend": "python-pptx" if py_mods["pptx"] else "stdlib_openxml",
    }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot_input_hashes(input_dir: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if not input_dir.exists():
        return hashes
    for p in sorted(input_dir.rglob("*")):
        if p.is_file() and not p.is_symlink():
            try:
                hashes[p.relative_to(input_dir).as_posix()] = sha256_file(p)
            except OSError:
                continue
    return hashes


def read_text_safe(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace"), "utf-16"
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-lossy"


def read_json_safe(path: Path) -> dict[str, Any]:
    text, _ = read_text_safe(path)
    data = json.loads(text)
    return data if isinstance(data, dict) else {"_raw": data}


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sanitize_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", name).strip("_") or "item"


def normalize_ref_id(raw: str) -> str:
    m = REF_ID_RE.search(raw.strip())
    if not m:
        return re.sub(r"\s+", " ", raw.strip().lower())
    if m.group("en_kind"):
        kind, num = m.group("en_kind").lower(), m.group("en_num").lower()
        canon = "fig" if kind.startswith("fig") else ("table" if kind.startswith(("tab", "tbl")) else ("eq" if kind.startswith("eq") else "alg"))
        return f"{canon}:{num}"
    zh_kind, zh_num = m.group("zh_kind"), m.group("zh_num").lower()
    canon = "fig" if zh_kind in ("图", "附图") else ("table" if zh_kind in ("表", "附表") else ("eq" if zh_kind == "公式" else "alg"))
    return f"{canon}:{zh_num}"


def format_ref_display(canon_id: str, lang: str = "zh") -> str:
    if ":" not in canon_id:
        return canon_id
    kind, num = canon_id.split(":", 1)
    num_disp = num.upper() if num in ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii") else num
    mapping = {"fig": "图", "table": "表", "eq": "公式", "alg": "算法"} if lang == "zh" else {"fig": "Fig.", "table": "Table", "eq": "Eq.", "alg": "Alg."}
    return f"{mapping.get(kind, kind.title())} {num_disp}"


def extract_ref_ids(text: str) -> list[str]:
    seen: list[str] = []
    for m in REF_ID_RE.finditer(text or ""):
        cid = normalize_ref_id(m.group(0))
        if cid not in seen:
            seen.append(cid)
    return seen


def normalize_number_token(raw: str) -> str:
    s = raw.strip().lower().replace("−", "-").replace("–", "-").replace("℃", "°c").replace("μ", "u")
    return re.sub(r"\s+", "", s.replace(",", "").replace("+/-", "±"))


def extract_quant_numbers(text: str) -> list[str]:
    found: list[str] = []
    for m in QUANT_NUMBER_RE.finditer(text or ""):
        val = re.sub(r"\s+", " ", m.group(1).strip())
        if val and val not in found:
            found.append(val)
    return found


def classify_visual_type(kind: str, caption: str, context: str = "") -> str:
    if kind == "table":
        return "table"
    if kind == "eq":
        return "equation"
    low = (caption or "").lower()
    has_schem = any(k in low for k in SCHEMATIC_KEYWORDS)
    has_exp = any(k in low for k in EXPERIMENTAL_KEYWORDS)
    if has_schem and not has_exp:
        return "schematic"
    if has_exp:
        return "experimental"
    # 题注模糊时结合正文引用上下文二次判断
    if context:
        ctx_low = context.lower()
        c_schem = sum(1 for k in SCHEMATIC_KEYWORDS if k in ctx_low)
        c_exp = sum(1 for k in EXPERIMENTAL_KEYWORDS if k in ctx_low)
        if c_schem > c_exp and c_schem >= 1:
            return "schematic"
        if c_exp > c_schem and c_exp >= 1:
            return "experimental"
    return "schematic" if has_schem else "figure_unspecified"


def detect_language(text: str) -> str:
    if not text:
        return "en"
    sample = text[:8000]
    zh_chars = len(re.findall(r"[\u4e00-\u9fff]", sample))
    alpha_chars = len(re.findall(r"[A-Za-z]", sample))
    return "zh" if (zh_chars > 30 and zh_chars * 2 >= max(alpha_chars, 1)) else "en"


# ==================== 轻量 NLP：学术分词 / BM25 / TextRank / TF-IDF ====================

def tokenize_academic(text: str) -> list[str]:
    """中英文混合学术分词（英文保留指标词与数值 token，中文输出有效 2-gram）。"""
    if not text:
        return []
    low = text.lower().replace("−", "-").replace("℃", "°c")
    tokens: list[str] = []
    # 英文词/指标/数字百分比
    for m in re.finditer(r"[a-z][a-z0-9\-_]{1,}|(?:\d+(?:\.\d+)?%?)", low):
        tok = m.group(0).strip("-_")
        if len(tok) < 2 and not tok.isdigit():
            continue
        if tok in _STOP_EN:
            continue
        tokens.append(tok)
    # 中文连续段 2-gram（过滤双字全停用）
    for seg in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(seg) == 1:
            if seg not in _STOP_ZH_CHARS:
                tokens.append(seg)
            continue
        for i in range(len(seg) - 1):
            bg = seg[i:i + 2]
            if bg[0] in _STOP_ZH_CHARS and bg[1] in _STOP_ZH_CHARS:
                continue
            tokens.append(bg)
    return tokens


def text_ngrams(text: str, n: int = 2) -> set[str]:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", " ", (text or "").lower()).strip()
    if not cleaned:
        return set()
    grams: set[str] = set()
    words = [w for w in cleaned.split() if len(w) >= 2]
    for w in words:
        if re.search(r"[\u4e00-\u9fff]", w):
            compact = re.sub(r"\s+", "", w)
            if len(compact) <= n:
                grams.add(compact)
            else:
                grams.update(compact[i:i + n] for i in range(len(compact) - n + 1))
        else:
            grams.add(w)
    for i in range(len(words) - 1):
        if not (re.search(r"[\u4e00-\u9fff]", words[i]) or re.search(r"[\u4e00-\u9fff]", words[i + 1])):
            grams.add(f"{words[i]} {words[i + 1]}")
    return grams


class BM25Index:
    """轻量纯标准库 BM25 索引（k1=1.5, b=0.75）。"""

    def __init__(self, docs_tokens: list[list[str]], k1: float = 1.5, b: float = 0.75) -> None:
        self.docs = docs_tokens
        self.k1 = k1
        self.b = b
        self.n_docs = len(docs_tokens)
        self.doc_lens = [len(d) for d in docs_tokens]
        self.avg_dl = (sum(self.doc_lens) / self.n_docs) if self.n_docs else 1.0
        self.doc_tfs = [Counter(d) for d in docs_tokens]
        df: Counter[str] = Counter()
        for tf in self.doc_tfs:
            for term in tf:
                df[term] += 1
        self.idf = {
            t: math.log((self.n_docs - freq + 0.5) / (freq + 0.5) + 1.0)
            for t, freq in df.items()
        }

    def score_all(self, query_tokens: list[str]) -> list[float]:
        if not self.n_docs or not query_tokens:
            return [0.0] * self.n_docs
        uniq_q = Counter(query_tokens)
        scores: list[float] = []
        for idx, tf in enumerate(self.doc_tfs):
            dl = self.doc_lens[idx]
            norm_base = self.k1 * (1.0 - self.b + self.b * (dl / max(self.avg_dl, 1e-6)))
            sc = 0.0
            for q_tok, q_wt in uniq_q.items():
                freq = tf.get(q_tok, 0)
                if freq <= 0:
                    continue
                idf = self.idf.get(q_tok, 0.0)
                sc += (1.0 + 0.2 * min(q_wt - 1, 3)) * idf * (freq * (self.k1 + 1.0)) / (freq + norm_base)
            scores.append(sc)
        return scores


def compute_textrank_scores(docs_tokens: list[list[str]], damping: float = 0.85, max_iter: int = 12) -> list[float]:
    """轻量幂迭代 TextRank 句子中心度（纯标准库，上限 90 句防耗时）。"""
    n = len(docs_tokens)
    if n == 0:
        return []
    if n == 1:
        return [1.0]
    sets = [set(d) for d in docs_tokens]
    weights = [[0.0] * n for _ in range(n)]
    out_sum = [0.0] * n
    for i in range(n):
        if not sets[i]:
            continue
        for j in range(i + 1, n):
            if not sets[j]:
                continue
            inter = len(sets[i] & sets[j])
            if inter == 0:
                continue
            sim = inter / math.sqrt(len(sets[i]) * len(sets[j]))
            if sim >= 0.08:
                weights[i][j] = weights[j][i] = sim
                out_sum[i] += sim
                out_sum[j] += sim
    ranks = [1.0 / n] * n
    base = (1.0 - damping) / n
    for _ in range(max_iter):
        new_r = [base] * n
        for j in range(n):
            if out_sum[j] <= 1e-9:
                continue
            contrib = damping * ranks[j] / out_sum[j]
            for i in range(n):
                if weights[j][i] > 0:
                    new_r[i] += contrib * weights[j][i]
        ranks = new_r
    mx = max(ranks) or 1.0
    return [r / mx for r in ranks]


def tfidf_cosine_similarity(text_a: str, text_b: str, idf_map: dict[str, float] | None = None) -> float:
    """计算两段文本之间的 TF-IDF 加权余弦相似度。"""
    ta, tb = tokenize_academic(text_a), tokenize_academic(text_b)
    if not ta or not tb:
        return 0.0
    ca, cb = Counter(ta), Counter(tb)
    if idf_map is None:
        # 双文档平滑 IDF
        keys = set(ca) | set(cb)
        idf_map = {k: (1.0 if (k in ca and k in cb) else 1.4) for k in keys}
    va = {k: (1.0 + math.log(v)) * idf_map.get(k, 1.0) for k, v in ca.items()}
    vb = {k: (1.0 + math.log(v)) * idf_map.get(k, 1.0) for k, v in cb.items()}
    dot = sum(val * vb[k] for k, val in va.items() if k in vb)
    if dot <= 0:
        return 0.0
    na = math.sqrt(sum(v * v for v in va.values()))
    nb = math.sqrt(sum(v * v for v in vb.values()))
    return dot / (na * nb) if (na > 0 and nb > 0) else 0.0


def build_idf_map(texts: list[str]) -> dict[str, float]:
    n = len(texts)
    if n == 0:
        return {}
    df: Counter[str] = Counter()
    for t in texts:
        for tok in set(tokenize_academic(t)):
            df[tok] += 1
    return {t: math.log((n + 1.0) / (c + 1.0)) + 1.0 for t, c in df.items()}


def compute_overlap_metrics(slide_text: str, notes_text: str, idf_map: dict[str, float] | None = None) -> dict[str, float]:
    """计算页内文字与演讲备注重叠指标：Jaccard、containment、整行照抄率与 TF-IDF 余弦。"""
    s_grams, n_grams = text_ngrams(slide_text), text_ngrams(notes_text)
    if not s_grams or not n_grams:
        return {"jaccard": 0.0, "containment": 0.0, "exact_line_ratio": 0.0, "tfidf_cosine": 0.0}
    inter = len(s_grams & n_grams)
    union = len(s_grams | n_grams)
    jaccard = inter / union if union else 0.0
    containment = inter / len(s_grams) if s_grams else 0.0
    s_lines = [re.sub(r"\s+", " ", ln.strip().lower()) for ln in (slide_text or "").splitlines() if len(ln.strip()) >= 8]
    notes_low = re.sub(r"\s+", " ", (notes_text or "").lower())
    exact_line_ratio = sum(1 for ln in s_lines if ln in notes_low) / len(s_lines) if s_lines else 0.0
    cos = tfidf_cosine_similarity(slide_text, notes_text, idf_map=idf_map)
    return {
        "jaccard": round(jaccard, 4),
        "containment": round(containment, 4),
        "exact_line_ratio": round(exact_line_ratio, 4),
        "tfidf_cosine": round(cos, 4),
    }


# ==================== 优化算法：精确最大权二分匹配（匈牙利/Kuhn-Munkres） ====================

def max_weight_bipartite_matching(weights: list[list[float]], min_weight: float = 1e-6) -> list[tuple[int, int, float]]:
    """纯标准库 O(n^3) 精确匈牙利最大权二分匹配，返回 [(row_idx, col_idx, weight)]。

    weights[i][j] <= min_weight 的边视作不可匹配（不强制分配）；内部自动补齐为方阵并转为最小权分配。
    """
    n_rows = len(weights)
    n_cols = max((len(r) for r in weights), default=0)
    if n_rows == 0 or n_cols == 0:
        return []
    k = max(n_rows, n_cols)
    # 以 0 作为“不匹配”哑边权（将有效边转为负成本，无效边成本为 0）
    cost = [[0.0] * k for _ in range(k)]
    for i in range(n_rows):
        for j in range(len(weights[i])):
            w = float(weights[i][j])
            if w > min_weight:
                cost[i][j] = -w

    u = [0.0] * (k + 1)
    v = [0.0] * (k + 1)
    p = [0] * (k + 1)
    way = [0] * (k + 1)
    inf = 1e18

    for i in range(1, k + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (k + 1)
        used = [False] * (k + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            for j in range(1, k + 1):
                if used[j]:
                    continue
                cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                if cur < minv[j]:
                    minv[j] = cur
                    way[j] = j0
                if minv[j] < delta:
                    delta = minv[j]
                    j1 = j
            for j in range(k + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    pairs: list[tuple[int, int, float]] = []
    for j in range(1, k + 1):
        i = p[j]
        if 1 <= i <= n_rows and 1 <= j <= n_cols and j - 1 < len(weights[i - 1]):
            w = float(weights[i - 1][j - 1])
            if w > min_weight:
                pairs.append((i - 1, j - 1, round(w, 4)))
    pairs.sort(key=lambda x: x[0])
    return pairs


# ==================== 排版算法：DP 均衡断行 / 二分字号 / DP 均匀分页 ====================

def char_width_pt(ch: str, font_pt: float) -> float:
    """更贴近真实字体的中英字符宽度估算（pt）。"""
    if ch == " ":
        return font_pt * 0.28
    o = ord(ch)
    if o > 127:
        if ch in "±≤≥×÷−–°":
            return font_pt * 0.68
        if ch in "，。；：、！？）》】」』”’（《【「『“‘":
            return font_pt * 0.88
        return font_pt * 1.02
    if ch in _NARROW_LATIN:
        return font_pt * 0.33
    if ch in _WIDE_LATIN:
        return font_pt * 0.72
    if ch.isupper():
        return font_pt * 0.62
    return font_pt * 0.54


def string_width_pt(text: str, font_pt: float) -> float:
    return sum(char_width_pt(ch, font_pt) for ch in text)


def _tokenize_for_wrap(para: str) -> list[str]:
    """切分为不可拆断的排版原子，并执行中文避头避尾标点黏连。"""
    raw = _WRAP_ATOMIC_RE.findall(para)
    if not raw:
        return []
    tokens: list[str] = []
    for tk in raw:
        if tokens and tk[0] in _NO_LINE_START:
            tokens[-1] = tokens[-1] + tk
        elif tokens and tokens[-1][-1] in _NO_LINE_END:
            tokens[-1] = tokens[-1] + tk
        else:
            tokens.append(tk)
    return tokens


def _join_wrap_tokens(tokens: list[str]) -> str:
    """按中英文自然间距拼接行内原子。"""
    if not tokens:
        return ""
    out = tokens[0]
    for prev, cur in zip(tokens, tokens[1:]):
        prev_cjk = bool(re.search(r"[\u4e00-\u9fff\uff00-\uffef\u3000-\u303f]", prev[-1]))
        cur_cjk = bool(re.search(r"[\u4e00-\u9fff\uff00-\uffef\u3000-\u303f]", cur[0]))
        if prev_cjk and cur_cjk:
            out += cur
        elif prev[-1] in _NO_LINE_END or cur[0] in _NO_LINE_START:
            out += cur
        else:
            out += " " + cur
    return out


def dp_wrap_lines(text: str, width_pt: float, font_pt: float, orphan_penalty: float = 65.0) -> list[str]:
    """Knuth-Plass 简化平方惩罚 DP 断行：均衡行宽、保护数值+单位/Fig. N、惩罚孤字尾行。"""
    if not text or width_pt <= 8 or font_pt <= 1:
        return [text or ""]
    all_lines: list[str] = []
    for para in text.split("\n"):
        p = re.sub(r"\s+", " ", para).strip()
        if not p:
            all_lines.append("")
            continue
        if string_width_pt(p, font_pt) <= width_pt:
            all_lines.append(p)
            continue
        raw_toks = _tokenize_for_wrap(p)
        # 极长单个非原子词按字符安全拆分，避免死循环或溢出
        toks: list[str] = []
        for tk in raw_toks:
            if string_width_pt(tk, font_pt) <= width_pt or len(tk) <= 1:
                toks.append(tk)
            else:
                buf = ""
                for ch in tk:
                    if buf and string_width_pt(buf + ch, font_pt) > width_pt:
                        toks.append(buf)
                        buf = ch
                    else:
                        buf += ch
                if buf:
                    toks.append(buf)
        n = len(toks)
        tok_ws = [string_width_pt(t, font_pt) for t in toks]
        inf = 1e18
        dp = [inf] * (n + 1)
        prev_idx = [-1] * (n + 1)
        dp[0] = 0.0

        def _seg_width(i: int, j: int) -> float:
            w = sum(tok_ws[i:j])
            for k in range(i, j - 1):
                p_cjk = bool(re.search(r"[\u4e00-\u9fff\uff00-\uffef\u3000-\u303f]", toks[k][-1]))
                c_cjk = bool(re.search(r"[\u4e00-\u9fff\uff00-\uffef\u3000-\u303f]", toks[k + 1][0]))
                if not (p_cjk and c_cjk) and toks[k][-1] not in _NO_LINE_END and toks[k + 1][0] not in _NO_LINE_START:
                    w += font_pt * 0.28
            return w

        for j in range(1, n + 1):
            for i in range(j - 1, -1, -1):
                lw = _seg_width(i, j)
                if lw > width_pt and i < j - 1:
                    break
                slack = max(0.0, width_pt - lw)
                ratio = slack / max(width_pt, 1.0)
                if j == n:
                    # 末行避免孤字/极短尾行
                    txt_seg = _join_wrap_tokens(toks[i:j])
                    eff_len = len(re.sub(r"\s+", "", txt_seg))
                    cost = (ratio ** 2) * 18.0
                    if i > 0 and (lw < width_pt * 0.22 or eff_len <= 2):
                        cost += orphan_penalty
                else:
                    cost = (ratio ** 2) * 100.0
                if dp[i] + cost < dp[j]:
                    dp[j] = dp[i] + cost
                    prev_idx[j] = i

        cur = n
        para_lines: list[str] = []
        while cur > 0:
            st = prev_idx[cur]
            if st < 0:
                st = cur - 1
            para_lines.append(_join_wrap_tokens(toks[st:cur]))
            cur = st
        para_lines.reverse()
        all_lines.extend(para_lines)
    return all_lines or [""]


def line_width_variance(lines: list[str], font_pt: float) -> float:
    """计算多行文本非末行宽度方差（衡量排版均衡度）。"""
    sample = lines[:-1] if len(lines) > 1 else lines
    if len(sample) < 2:
        return 0.0
    ws = [string_width_pt(ln, font_pt) for ln in sample]
    mean = sum(ws) / len(ws)
    return round(sum((w - mean) ** 2 for w in ws) / len(ws), 2)


def solve_font_size_binary(
    text: str,
    width_pt: float,
    height_pt: float,
    max_pt: float,
    min_pt: float = 11.0,
    line_spacing: float = 1.26,
    step_pt: float = 0.25,
) -> tuple[float, list[str], bool]:
    """二分法在 [min_pt, max_pt] 求解满足高度约束的最大可读字号（步长 0.25pt）。"""
    if max_pt <= min_pt:
        lines = dp_wrap_lines(text, max(width_pt - 8, 12), min_pt)
        return round(min_pt, 2), lines, False
    n_steps = max(0, int(round((max_pt - min_pt) / step_pt)))
    lo, hi = 0, n_steps
    best_idx = 0
    best_lines = dp_wrap_lines(text, max(width_pt - 8, 12), min_pt)
    while lo <= hi:
        mid = (lo + hi) // 2
        sz = min_pt + mid * step_pt
        lines = dp_wrap_lines(text, max(width_pt - 8, 12), sz)
        needed_h = len(lines) * sz * line_spacing + 6
        if needed_h <= height_pt:
            best_idx = mid
            best_lines = lines
            lo = mid + 1
        else:
            hi = mid - 1
    best_sz = round(min_pt + best_idx * step_pt, 2)
    return best_sz, best_lines, (best_sz < max_pt - 0.05)


def dp_paginate_items(loads: list[float], max_pages: int, page_capacity: float) -> list[tuple[int, int]]:
    """DP 均匀分页：将有序条目划分为 <= max_pages 页，最小化各页负载方差并消除孤零零末页。"""
    n = len(loads)
    if n == 0 or max_pages <= 0:
        return []
    if max_pages == 1 or sum(loads) <= page_capacity:
        return [(0, n)]
    # 估算最少可行页数
    total = sum(loads)
    min_k = max(1, min(max_pages, math.ceil(total / max(page_capacity, 1e-6))))
    target = total / min_k
    prefix = [0.0]
    for ld in loads:
        prefix.append(prefix[-1] + ld)

    inf = 1e18
    # dp[k][i]: 前 i 个元素分为 k 页的最小平方惩罚
    dp = [[inf] * (n + 1) for _ in range(min_k + 1)]
    cut = [[-1] * (n + 1) for _ in range(min_k + 1)]
    dp[0][0] = 0.0
    for k in range(1, min_k + 1):
        for i in range(k, n + 1):
            for j in range(k - 1, i):
                seg = prefix[i] - prefix[j]
                if seg > page_capacity and i - j > 1:
                    continue
                pen = (seg - target) ** 2
                if i - j == 1 and n >= min_k * 2:
                    pen += target * target * 0.6  # 惩罚单条孤页
                if dp[k - 1][j] + pen < dp[k][i]:
                    dp[k][i] = dp[k - 1][j] + pen
                    cut[k][i] = j
    if dp[min_k][n] >= inf / 2:
        # 若页容量不足以装入 min_k 页，则放宽到 max_pages 均分
        chunk = max(1, math.ceil(n / max_pages))
        return [(s, min(n, s + chunk)) for s in range(0, n, chunk)]

    spans: list[tuple[int, int]] = []
    cur, k = n, min_k
    while k > 0:
        st = cut[k][cur]
        spans.append((st, cur))
        cur = st
        k -= 1
    spans.reverse()
    return spans


def estimate_text_wrap_lines(text: str, width_pt: float, font_pt: float) -> int:
    """使用 DP 断行估算文本在指定宽度(pt)与字号(pt)下的行数（兼容旧接口）。"""
    return max(1, len(dp_wrap_lines(text, width_pt, font_pt)))


def truncate_smart(text: str, max_len: int) -> tuple[str, bool]:
    """智能截断（不破坏单词/数字+单位/图表编号完整性）。"""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= max_len:
        return clean, False
    cut = clean[:max_len - 1]
    # 避免切断未完成的图表前缀（如 "... and Fig" / "... Table" / "... 图"）
    cut = re.sub(r"(?:^|[\s,;，；])(?:and\s+|in\s+|see\s+)?(?:Figures?|Figs?|Tables?|Tbls?|Equations?|Eqs?|Alg(?:orithms?)?|图|表|公式|算法)\.?$", "", cut, flags=re.I)
    # 避免切断小数/百分比/单位（如 "92.4%"）
    if re.search(r"\d(?:\.\d*)?$", cut) and len(cut) > max_len // 2:
        m_num = re.search(r"\s+\S*\d\S*$", cut)
        if m_num:
            cut = cut[:m_num.start()]
    elif re.search(r"[A-Za-z0-9]$", cut) and " " in cut[max_len // 2:]:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;；，、.") + "…", True


# ==================== 约束解析、result.json 契约与图像尺寸 ====================

def extract_case_constraints(case_json: dict[str, Any] | None, task_md: str = "") -> dict[str, Any]:
    cj = case_json or {}
    constraints: dict[str, Any] = {
        "case_id": cj.get("case_id") or cj.get("id") or "unknown_case",
        "output_contract": cj.get("output_contract") if isinstance(cj.get("output_contract"), dict) else {},
        "max_slides": None,
        "min_slides": None,
        "duration_min": None,
        "audience": "",
        "language": "",
        "template_hint": "",
    }
    search_dicts = [cj] + [cj[k] for k in ("constraints", "requirements", "presentation", "inputs", "task") if isinstance(cj.get(k), dict)]
    for d in search_dicts:
        for key in ("max_slides", "slide_limit", "slide_count_max", "page_limit", "max_pages"):
            if d.get(key) is not None and constraints["max_slides"] is None:
                try:
                    constraints["max_slides"] = int(d[key])
                except (ValueError, TypeError):
                    pass
        if d.get("slide_count") is not None and constraints["max_slides"] is None:
            raw_sc = d["slide_count"]
            if isinstance(raw_sc, int):
                constraints["max_slides"] = raw_sc
            elif isinstance(raw_sc, str):
                nums = [int(x) for x in re.findall(r"\d+", raw_sc)]
                if nums:
                    constraints["min_slides"] = min(nums) if len(nums) > 1 else None
                    constraints["max_slides"] = max(nums)
        for key in ("duration_min", "duration_minutes", "talk_minutes", "time_minutes"):
            if d.get(key) is not None and constraints["duration_min"] is None:
                try:
                    constraints["duration_min"] = int(float(d[key]))
                except (ValueError, TypeError):
                    pass
        for key in ("audience", "target_audience"):
            if d.get(key) and not constraints["audience"]:
                constraints["audience"] = str(d[key])
        for key in ("language", "lang"):
            if d.get(key) and not constraints["language"]:
                constraints["language"] = str(d[key]).lower()[:2]
        for key in ("template", "template_path", "starting_deck"):
            if d.get(key) and not constraints["template_hint"]:
                constraints["template_hint"] = str(d[key])

    if task_md:
        if constraints["max_slides"] is None:
            m = re.search(r"(?:不超过|最多|上限|<=|≤|max(?:imum)?|at most|no more than)\s*(\d{1,2})\s*(?:页|张|slides?)", task_md, re.I)
            if m:
                constraints["max_slides"] = int(m.group(1))
            else:
                m2 = re.search(r"(\d{1,2})\s*(?:[-–~到至])\s*(\d{1,2})\s*(?:页|张|slides?)", task_md, re.I)
                if m2:
                    constraints["min_slides"], constraints["max_slides"] = int(m2.group(1)), int(m2.group(2))
        if constraints["duration_min"] is None:
            m = re.search(r"(\d{1,3})\s*(?:分钟|min(?:utes?)?)", task_md, re.I)
            if m:
                constraints["duration_min"] = int(m.group(1))

    constraints["max_slides"] = max(3, min(constraints["max_slides"] or 12, 40))
    return constraints


def init_result_json(
    out_path: Path,
    case_json: dict[str, Any] | None,
    status: str = "partial",
    sources: list[str] | None = None,
    uncertainty: list[str] | None = None,
    change_log: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cj = case_json or {}
    case_id = cj.get("case_id") or cj.get("id") or "unknown_case"
    contract = cj.get("output_contract") if isinstance(cj.get("output_contract"), dict) else {}
    existing: dict[str, Any] = {}
    if out_path.exists():
        try:
            existing = read_json_safe(out_path)
        except Exception:
            existing = {}

    result = dict(existing)
    for key, spec in contract.items():
        if key not in result:
            if isinstance(spec, dict) and "default" in spec:
                result[key] = spec["default"]
            elif isinstance(spec, str) and spec.lower().startswith("list"):
                result[key] = []
            elif isinstance(spec, str) and spec.lower().startswith("dict"):
                result[key] = {}
            else:
                result[key] = None

    result["case_id"] = case_id
    result["status"] = status
    result["updated_at"] = utc_now_iso()
    result["sources"] = sources if sources is not None else result.get("sources", [])
    result["uncertainty"] = uncertainty if uncertainty is not None else result.get("uncertainty", [])
    result["change_log"] = change_log if change_log is not None else result.get("change_log", [])
    if extra:
        result.update(extra)
    write_json(out_path, result)
    return result


def get_image_size(path: Path) -> tuple[int, int] | None:
    try:
        from PIL import Image  # type: ignore
        with Image.open(path) as im:
            return im.size
    except Exception:
        pass
    try:
        data = path.read_bytes()
        if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            return struct.unpack(">II", data[16:24])
        if len(data) >= 4 and data[:2] == b"\xff\xd8":
            i = 2
            while i < len(data) - 9:
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return (w, h)
                if marker in (0xD8, 0xD9):
                    i += 2
                    continue
                i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    except Exception:
        return None
    return None
