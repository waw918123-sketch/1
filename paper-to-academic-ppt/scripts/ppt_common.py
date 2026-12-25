#!/usr/bin/env python3
"""论文转学术 PPT 公共基础工具模块（纯 Python 3 标准库）。

提供工具链探测、多编码安全读取、SHA-256 指纹、result.json 契约初始化、
图表编号与数值/单位正则提取、文本重叠度计算及图像尺寸解析能力。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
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
    # 兜底近亲字体（仅在主优先级均缺失时使用）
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

# 常见字体文件名到字体族名映射（无 fc-list 时扫描系统字体目录）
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

# 图表与公式编号正则（支持中英文常见写法与子图号如 Fig. 1a）
REF_ID_RE = re.compile(
    r"(?:"
    r"(?P<en_kind>Figures?|Figs?|Tables?|Tbls?|Equations?|Eqs?|Algorithms?|Alg)\s*\.?\s*\(?(?P<en_num>[IVX]+|\d+[a-zA-Z]?)\)?"
    r"|"
    r"(?P<zh_kind>附图|附表|图|表|公式|算法)\s*\(?(?P<zh_num>\d+[a-zA-Z]?)\)?"
    r")",
    re.IGNORECASE,
)

# 示意图与实验图判定词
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

# 常见节名映射（归类到标准叙事角色）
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
        found: set[str] = set()
        for ln in proc.stdout.splitlines():
            for fam in ln.split(","):
                f = fam.strip()
                if f:
                    found.add(f)
        return found
    except Exception:
        return set()


def _list_installed_fonts_via_dirs() -> set[str]:
    """在无 fc-list 时通过系统常见字体目录快速扫描可用字体族名。"""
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
            for root_dir, _dirs, files in os.walk(d):
                for fn in files:
                    low = fn.lower()
                    if not low.endswith((".ttf", ".ttc", ".otf")):
                        continue
                    compact = re.sub(r"[\s_\-]+", "", low)
                    for hint, fam in _FONT_FILE_HINTS:
                        h_comp = re.sub(r"[\s_\-]+", "", hint)
                        if h_comp in compact:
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
    dir_fonts: set[str] = set()
    source = "default"
    if fc_fonts:
        source = "fc-list"
    else:
        dir_fonts = _list_installed_fonts_via_dirs()
        if dir_fonts:
            source = "font_dirs"

    all_fonts = fc_fonts | dir_fonts
    lower_map = {f.lower(): f for f in all_fonts}

    ea_hits: list[str] = []
    for cand in CJK_FONT_PRIORITY:
        if cand.lower() in lower_map:
            ea_hits.append(cand)
    latin_hits: list[str] = []
    for cand in LATIN_FONT_PRIORITY:
        if cand.lower() in lower_map:
            latin_hits.append(cand)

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
    """清理 PDF 提取文本中的空字节、常见连字、软连字符与异常换行。"""
    if not text:
        return ""
    s = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00ad", "")
    lig_map = {
        "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl",
        "\ufb03": "ffi", "\ufb04": "ffl", "\u00a0": " ",
    }
    for bad, good in lig_map.items():
        if bad in s:
            s = s.replace(bad, good)
    # 合并明显被硬断行的英文单词（如 "accur-\nacy" -> "accuracy"）
    s = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", s)
    return s


def parse_markdown_tables(text: str, source_file: str = "", page: int = 1, section: str = "") -> list[dict[str, Any]]:
    """从 Markdown/文本中解析结构化表格（仅提取真实存在的管道表格，绝不捏造）。"""
    lines = (text or "").splitlines()
    tables: list[dict[str, Any]] = []
    i = 0
    while i < len(lines) - 1:
        hdr_ln = lines[i].strip()
        sep_ln = lines[i + 1].strip()
        if "|" in hdr_ln and "|" in sep_ln and re.match(r"^\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?$", sep_ln):
            headers = [c.strip() for c in hdr_ln.strip("|").split("|")]
            rows: list[list[str]] = []
            j = i + 2
            while j < len(lines):
                rln = lines[j].strip()
                if not rln or "|" not in rln or re.match(r"^\|?\s*[-:\s|]+\|?$", rln):
                    break
                cells = [c.strip() for c in rln.strip("|").split("|")]
                if len(cells) < len(headers):
                    cells.extend([""] * (len(headers) - len(cells)))
                elif len(cells) > len(headers):
                    cells = cells[:len(headers)]
                rows.append(cells)
                j += 1
            if headers and rows:
                caption = ""
                if i > 0 and re.match(r"^(?:Table|Tbl|表)\s*\.?\s*\d+", lines[i - 1].strip(), re.I):
                    caption = lines[i - 1].strip()
                tables.append({
                    "headers": headers,
                    "rows": rows,
                    "caption": caption,
                    "source_file": source_file,
                    "page": page,
                    "section": section,
                })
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
        for name in (
            "pdftotext", "pdftoppm", "pdfinfo",
            "libreoffice", "soffice", "fc-list", "tesseract",
        )
    }
    return {
        "python_modules": py_mods,
        "cli_commands": cli_cmds,
        "has_pptx_lib": py_mods["pptx"],
        "has_pdf_text_tool": bool(
            cli_cmds["pdftotext"] or py_mods["fitz"] or py_mods["pypdf"]
            or py_mods["PyPDF2"] or py_mods["pdfplumber"]
        ),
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
    """计算输入目录下全部文件的相对路径 -> SHA-256（只读）。"""
    hashes: dict[str, str] = {}
    if not input_dir.exists():
        return hashes
    for p in sorted(input_dir.rglob("*")):
        if p.is_file() and not p.is_symlink():
            rel = p.relative_to(input_dir).as_posix()
            try:
                hashes[rel] = sha256_file(p)
            except OSError:
                continue
    return hashes


def read_text_safe(path: Path) -> tuple[str, str]:
    """自动探测 UTF-8-SIG/UTF-8/UTF-16/GB18030 读取文本，返回 (文本, 编码名)。"""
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
    if isinstance(data, dict):
        return data
    return {"_raw": data}


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sanitize_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", name).strip("_") or "item"


def normalize_ref_id(raw: str) -> str:
    """将 Figure 1 / Fig.1 / 图 1 归一化为便于对账的标准 ID。"""
    s = raw.strip()
    m = REF_ID_RE.search(s)
    if not m:
        return re.sub(r"\s+", " ", s.lower())
    if m.group("en_kind"):
        kind = m.group("en_kind").lower()
        num = m.group("en_num").lower()
        if kind.startswith("fig"):
            canon = "fig"
        elif kind.startswith(("tab", "tbl")):
            canon = "table"
        elif kind.startswith("eq"):
            canon = "eq"
        else:
            canon = "alg"
        return f"{canon}:{num}"
    zh_kind = m.group("zh_kind")
    zh_num = m.group("zh_num").lower()
    if zh_kind in ("图", "附图"):
        canon = "fig"
    elif zh_kind in ("表", "附表"):
        canon = "table"
    elif zh_kind == "公式":
        canon = "eq"
    else:
        canon = "alg"
    return f"{canon}:{zh_num}"


def format_ref_display(canon_id: str, lang: str = "zh") -> str:
    if ":" not in canon_id:
        return canon_id
    kind, num = canon_id.split(":", 1)
    num_disp = num.upper() if num in ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii") else num
    if lang == "zh":
        mapping = {"fig": "图", "table": "表", "eq": "公式", "alg": "算法"}
        return f"{mapping.get(kind, kind.title())} {num_disp}"
    mapping = {"fig": "Fig.", "table": "Table", "eq": "Eq.", "alg": "Alg."}
    return f"{mapping.get(kind, kind.title())} {num_disp}"


def extract_ref_ids(text: str) -> list[str]:
    """提取文本中出现的全部归一化图表/公式 ID（去重保序）。"""
    seen: list[str] = []
    for m in REF_ID_RE.finditer(text or ""):
        cid = normalize_ref_id(m.group(0))
        if cid not in seen:
            seen.append(cid)
    return seen


def normalize_number_token(raw: str) -> str:
    """规范化数值表示（去空白/千分位逗号/统一减号），保留精度防止误放行篡改。"""
    s = raw.strip().lower()
    s = s.replace("−", "-").replace("–", "-").replace("℃", "°c").replace("μ", "u")
    s = s.replace(",", "").replace("+/-", "±")
    s = re.sub(r"\s+", "", s)
    return s


def extract_quant_numbers(text: str) -> list[str]:
    """提取定量数值（含单位、百分比、小数、误差与 p/R² 表达式），跳过图表/公式引用号（如 Fig. 2a）。"""
    src = text or ""
    ref_spans = [rm.span() for rm in REF_ID_RE.finditer(src)]
    found: list[str] = []
    for m in QUANT_NUMBER_RE.finditer(src):
        ms, me = m.span(1)
        if any(ms < re_ and me > rs for rs, re_ in ref_spans):
            continue
        val = re.sub(r"\s+", " ", m.group(1).strip())
        # 排除明显年份/章节号如 2.1（只保留有单位、%、p=、±、或不是独立小节编号的）
        if val and val not in found:
            found.append(val)
    return found


def classify_visual_type(kind: str, caption: str) -> str:
    """区分示意图（schematic）与实验数据图（experimental）/表格/公式。"""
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
    return "schematic" if has_schem else "figure_unspecified"


def detect_language(text: str) -> str:
    """基于中文字符占比判断文档主语言。"""
    if not text:
        return "en"
    sample = text[:8000]
    zh_chars = len(re.findall(r"[\u4e00-\u9fff]", sample))
    alpha_chars = len(re.findall(r"[A-Za-z]", sample))
    if zh_chars > 30 and zh_chars * 2 >= max(alpha_chars, 1):
        return "zh"
    return "en"


def text_ngrams(text: str, n: int = 2) -> set[str]:
    """构建中英文混合词/字符 n-gram 集合，用于备注与页内文字去重检测。"""
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", " ", (text or "").lower()).strip()
    if not cleaned:
        return set()
    grams: set[str] = set()
    # 英文词级 n-gram + 单词
    words = [w for w in cleaned.split() if len(w) >= 2]
    for w in words:
        if re.search(r"[\u4e00-\u9fff]", w):
            # 中文按字符 bigram
            compact = re.sub(r"\s+", "", w)
            if len(compact) <= n:
                grams.add(compact)
            else:
                for i in range(len(compact) - n + 1):
                    grams.add(compact[i:i + n])
        else:
            grams.add(w)
    if len(words) >= 2:
        for i in range(len(words) - 1):
            if not (re.search(r"[\u4e00-\u9fff]", words[i]) or re.search(r"[\u4e00-\u9fff]", words[i + 1])):
                grams.add(f"{words[i]} {words[i + 1]}")
    return grams


def compute_overlap_metrics(slide_text: str, notes_text: str) -> dict[str, float]:
    """计算页内文字与演讲备注的重叠指标：Jaccard 与页文本被包含率（containment）。"""
    s_grams = text_ngrams(slide_text)
    n_grams = text_ngrams(notes_text)
    if not s_grams or not n_grams:
        return {"jaccard": 0.0, "containment": 0.0, "exact_line_ratio": 0.0}
    inter = len(s_grams & n_grams)
    union = len(s_grams | n_grams)
    jaccard = inter / union if union else 0.0
    containment = inter / len(s_grams) if s_grams else 0.0

    # 检查整句逐字照抄比例
    s_lines = [
        re.sub(r"\s+", " ", ln.strip().lower())
        for ln in (slide_text or "").splitlines()
        if len(ln.strip()) >= 8
    ]
    notes_low = re.sub(r"\s+", " ", (notes_text or "").lower())
    copied = sum(1 for ln in s_lines if ln in notes_low)
    exact_line_ratio = copied / len(s_lines) if s_lines else 0.0

    return {
        "jaccard": round(jaccard, 4),
        "containment": round(containment, 4),
        "exact_line_ratio": round(exact_line_ratio, 4),
    }


def extract_case_constraints(case_json: dict[str, Any] | None, task_md: str = "") -> dict[str, Any]:
    """从 case.json 和 task.md 解析页数上限、受众、时长、语言与契约键。"""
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
    # 扫描 case.json 顶层及嵌套约束字典
    search_dicts = [cj]
    for k in ("constraints", "requirements", "presentation", "inputs", "task"):
        v = cj.get(k)
        if isinstance(v, dict):
            search_dicts.append(v)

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

    # 从 task.md 文本中补提显式页数与时长约束
    if task_md:
        if constraints["max_slides"] is None:
            m = re.search(r"(?:不超过|最多|上限|<=|≤|max(?:imum)?|at most|no more than)\s*(\d{1,2})\s*(?:页|张|slides?)", task_md, re.I)
            if m:
                constraints["max_slides"] = int(m.group(1))
            else:
                m2 = re.search(r"(\d{1,2})\s*(?:[-–~到至])\s*(\d{1,2})\s*(?:页|张|slides?)", task_md, re.I)
                if m2:
                    constraints["min_slides"] = int(m2.group(1))
                    constraints["max_slides"] = int(m2.group(2))
        if constraints["duration_min"] is None:
            m = re.search(r"(\d{1,3})\s*(?:分钟|min(?:utes?)?)", task_md, re.I)
            if m:
                constraints["duration_min"] = int(m.group(1))

    if constraints["max_slides"] is None:
        constraints["max_slides"] = 12
    constraints["max_slides"] = max(3, min(constraints["max_slides"], 40))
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
    """初始化或更新保留原始 case_id 与全部 output_contract 键的诚实 result.json。"""
    cj = case_json or {}
    case_id = cj.get("case_id") or cj.get("id") or "unknown_case"
    contract = cj.get("output_contract") if isinstance(cj.get("output_contract"), dict) else {}

    existing: dict[str, Any] = {}
    if out_path.exists():
        try:
            existing = read_json_safe(out_path)
        except Exception:
            existing = {}

    result: dict[str, Any] = dict(existing)
    # 确保全部 output_contract 声明键均存在（不覆盖已有非空实际值）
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
        for k, v in extra.items():
            result[k] = v

    write_json(out_path, result)
    return result


def get_image_size(path: Path) -> tuple[int, int] | None:
    """获取 PNG/JPEG 像素尺寸（优先 PIL，缺失时纯标准库解析文件头）。"""
    try:
        from PIL import Image  # type: ignore
        with Image.open(path) as im:
            return im.size
    except Exception:
        pass
    try:
        data = path.read_bytes()
        # PNG IHDR
        if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            w, h = struct.unpack(">II", data[16:24])
            return (w, h)
        # JPEG SOF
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
                seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
                i += 2 + seg_len
    except Exception:
        return None
    return None


def estimate_text_wrap_lines(text: str, width_pt: float, font_pt: float) -> int:
    """估算文本在指定宽度(pt)与字号(pt)下需要的行数（兼容中英文宽字符）。"""
    if not text or width_pt <= 4 or font_pt <= 1:
        return 1
    total_lines = 0
    for para in text.split("\n"):
        if not para.strip():
            total_lines += 1
            continue
        cur_w = 0.0
        lines = 1
        for ch in para:
            # 中文与全角符号约 1.02 * font_pt，英文与数字平均约 0.54 * font_pt
            cw = font_pt * (1.02 if ord(ch) > 127 else (0.30 if ch == " " else 0.54))
            if cur_w + cw > width_pt and cur_w > 0:
                lines += 1
                cur_w = cw
            else:
                cur_w += cw
        total_lines += lines
    return max(1, total_lines)


def truncate_smart(text: str, max_len: int) -> tuple[str, bool]:
    """智能截断（不破坏单词/数字完整性，返回 (文本, 是否发生截断)）。"""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= max_len:
        return clean, False
    cut = clean[:max_len - 1]
    # 若结尾是英文半个单词则回退到空格
    if re.search(r"[A-Za-z0-9]$", cut) and " " in cut[max_len // 2:]:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;；，、") + "…", True
