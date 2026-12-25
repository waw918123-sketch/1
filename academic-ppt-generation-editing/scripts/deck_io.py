#!/usr/bin/env python3
"""学术 PPT 生成与编辑 Skill 的共享 I/O、环境探测、OpenXML 解析与指纹模块。

设计目标：
1. 零强制第三方依赖：有 python-pptx / libreoffice / pdftoppm / pdftotext / pypdf / fc-list / PIL 时自动识别并优先利用；
   缺失时完全依靠 Python 3 标准库 (zipfile + xml.etree.ElementTree) 完整解析 .pptx 并计算部件级哈希。
2. 只读安全访问 /input，记录 SHA-256 指纹以验证输入不可变性。
3. 提供原始字节哈希 (raw_hashes) 与规范化 XML 哈希 (canonical_hashes)，硬性保护母版、主题、版式与未编辑页。
4. 提供科学数值/单位/图表引用锚点提取与安全 result.json 契约初始化。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
}

REL_TYPE_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
REL_TYPE_NOTES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"
REL_TYPE_NOTES_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster"
REL_TYPE_SLIDE_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster"
REL_TYPE_SLIDE_LAYOUT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
REL_TYPE_THEME = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"
REL_TYPE_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
REL_TYPE_CHART = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"

PROTECTED_PREFIXES = (
    "ppt/slideMasters/",
    "ppt/slideLayouts/",
    "ppt/theme/",
    "ppt/notesMasters/",
)

# 科学数值与单位/统计量正则：覆盖百分数、科学计数法(含上标)、p/q 值、带常见单位数值(防单词前缀误匹配)、区间/误差等
NUMBER_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:"
    r"(?:p|q|FDR|α)\s*[<>≤≥=]\s*\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
    r"|[+-]?\d+(?:\.\d+)?(?:\s*[×x*]\s*10(?:\^[+-]?\d+|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))"
    r"|[+-]?\d+(?:\.\d+)?\s*(?:±\s*\d+(?:\.\d+)?)?\s*(?:%|‰|μg/mL|mg/mL|mg/kg|ug/mL|kg/m²|m/s²?|cells/mL|mol/L|kHz|MHz|GHz|Hz|ms|μs|us|ns|min|s|h|mm|cm|km|nm|μm|um|m²|cm³|m|mg|kg|μg|ug|ng|g|mL|μL|uL|L|mmol|μmol|umol|mol|fM|pM|nM|μM|uM|mM|M|°C|℃|K|keV|MeV|GeV|eV|mW|kW|W|mV|V|mA|A|dB|bp|kb|Mb|TB|GB|MB|KB|ppm|ppb|kDa|Da|kPa|MPa|Pa|rpm|kcal|kJ|J|fps)(?![A-Za-z])"
    r"|[+-]?\d+(?:\.\d+)?\s*[×x]"
    r"|[+-]?\d+(?:\.\d+)?[eE][+-]?\d+"
    r"|[+-]?\d+\.\d+"
    r")"
)

# 科学限定词正则（严禁在要点压缩或改写中丢失；中文“约/仅”避开“约束/约定/仅此”等非限定词）
QUALIFIER_RE = re.compile(
    r"(?i)(?<![A-Za-z])(?:"
    r"not\s+significant(?:ly)?|non-significant|statistically\s+significant|insignificant|significant(?:ly)?"
    r"|approximate(?:ly)?|approx\.?|in\s+vitro|in\s+vivo|ex\s+vivo|in\s+silico"
    r"|limited\s+to|only\s+for|only\s+in|only|preliminary|marginal(?:ly)?|tentative(?:ly)?"
    r"|at\s+least|at\s+most|up\s+to|potential(?:ly)?|correlat(?:e|ed|es|ion)|associat(?:e|ed|es|ion)"
    r")(?![A-Za-z])"
    r"|无显著差异|不显著|统计学?显著|显著|近似|大致|仅限|仅在|仅用于|仅覆盖|仅针对|仅占|仅有|仅含"
    r"|体外|体内|初步|至少|至多|不超过|不低于|暂定|可能|相关|并非因果"
    r"|(?<![制条简节合预契大])约(?=\s*[+-]?\d|为|占|达|有|等)"
    r"|(?<![不])仅(?=\s*[\d一二三四五六七八九十适受支持])"
)

# 图表/文献编号引用正则
CITATION_RE = re.compile(
    r"(?:(?:(?:Supplementary|Extended\s+Data)\s+)?(?:Fig(?:ure|\.)\s*\d+[A-Za-z]?(?:\s*[-–]\s*\d+[A-Za-z]?)?|Table\s*\d+[A-Za-z]?|Eq(?:uation|\.)\s*\(?\d+\)?)"
    r"|(?:附)?图\s*\d+[A-Za-z]?"
    r"|(?:附)?表\s*\d+[A-Za-z]?"
    r"|式\s*\(?\d+\)?"
    r"|Ref\.?\s*\[\d+\])",
    re.IGNORECASE,
)

# 跨页术语变体对照表（缩写 <-> 常见中英文全称）
_TERMINOLOGY_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("LLM", ("LLM", "大语言模型", "大型语言模型", "Large Language Model")),
    ("CNN", ("CNN", "卷积神经网络", "Convolutional Neural Network")),
    ("GNN", ("GNN", "图神经网络", "Graph Neural Network")),
    ("NLP", ("NLP", "自然语言处理", "Natural Language Processing")),
    ("RL", ("RL", "强化学习", "Reinforcement Learning")),
    ("RAG", ("RAG", "检索增强生成", "Retrieval-Augmented Generation")),
    ("SFT", ("SFT", "监督微调", "Supervised Fine-Tuning")),
    ("GPU", ("GPU", "图形处理器")),
    ("CPU", ("CPU", "中央处理器")),
    ("CI", ("CI", "置信区间", "Confidence Interval")),
    ("SD", ("SD", "标准差", "Standard Deviation")),
    ("SE", ("SE", "标准误", "Standard Error")),
    ("IQR", ("IQR", "四分位距")),
    ("FDR", ("FDR", "错误发现率", "False Discovery Rate")),
    ("AUC", ("AUC", "曲线下面积")),
    ("RMSE", ("RMSE", "均方根误差")),
    ("MAE", ("MAE", "平均绝对误差")),
)
_INLINE_DEF_RE = re.compile(
    r"([\u4e00-\u9fff]{2,12}|[A-Z][a-z]+(?:\s+[A-Za-z][a-z-]+){1,4})\s*[（(]\s*([A-Z]{2,6})\s*[)）]"
)

# 常见单位与中文标点归一化空白
WS_RE = re.compile(r"\s+")


def has_cjk(text: str) -> bool:
    """判断文本是否包含中日韩字符或全角标点。"""
    return any("\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef" for ch in text)


def extract_contract_keys(case_data: dict[str, Any] | None) -> list[str]:
    """从 case.json 对象提取全部 output_contract 必填键名（统一单一真源）。"""
    if not isinstance(case_data, dict):
        return []
    oc = case_data.get("output_contract")
    if isinstance(oc, dict):
        if isinstance(oc.get("required_fields"), list):
            return [str(k) for k in oc["required_fields"]]
        if isinstance(oc.get("fields"), dict):
            return [str(k) for k in oc["fields"].keys()]
        return [str(k) for k in oc.keys()]
    if isinstance(oc, list):
        return [str(k) for k in oc]
    return []


def utc_now_iso() -> str:
    """返回 ISO 8601 UTC 时间戳。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    """计算字节串 SHA-256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """计算文件 SHA-256 十六进制摘要。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# OOXML CT_TextCharacterProperties 子元素顺序基准（确保 solidFill 等先于 latin/ea/cs）
_RPR_ORDER = {
    "ln": 1,
    "noFill": 2, "solidFill": 2, "gradFill": 2, "blipFill": 2, "pattFill": 2, "grpFill": 2,
    "effectLst": 3, "effectDag": 3,
    "highlight": 4,
    "uLnTx": 5, "uLn": 5,
    "uFillTx": 6, "uFill": 6,
    "latin": 7,
    "ea": 8,
    "cs": 9,
    "sym": 10,
    "hlinkClick": 11,
    "hlinkMouseOver": 12,
    "rtl": 13,
    "extLst": 14,
}

# 中英双字体候选优先级（Linux 容器优先 Noto/WenQuanYi，Windows 兜底微软雅黑/Calibri）
_CJK_FONT_PRIORITY = (
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "WenQuanYi Zen Hei",
    "WenQuanYi Micro Hei",
    "Droid Sans Fallback",
    "Microsoft YaHei",
    "PingFang SC",
    "SimHei",
    "DengXian",
    "Microsoft JhengHei",
    "Noto Serif CJK SC",
)
_LATIN_FONT_PRIORITY = (
    "Liberation Sans",
    "DejaVu Sans",
    "Calibri",
    "Arial",
    "Segoe UI",
    "Noto Sans",
    "Helvetica",
)

_FONT_CACHE: dict[str, Any] | None = None


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _scan_system_fonts() -> tuple[list[str], list[str]]:
    """探测系统全部字体家族与支持中文的字体家族（不截断前 40，避免漏掉 CJK）。"""
    import subprocess

    fc_list = shutil.which("fc-list")
    all_fams: set[str] = set()
    cjk_fams: set[str] = set()

    if fc_list:
        for args, target in (
            ([fc_list, ":", "family"], all_fams),
            ([fc_list, ":lang=zh", "family"], cjk_fams),
        ):
            try:
                proc = subprocess.run(args, capture_output=True, text=True, timeout=10, check=False)
                if proc.returncode == 0:
                    for line in proc.stdout.splitlines():
                        for part in line.split(","):
                            fam = part.strip()
                            if fam:
                                target.add(fam)
            except Exception:
                pass
    elif os.name == "nt":
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        if fonts_dir.exists():
            win_map = {
                "msyh.ttc": "Microsoft YaHei",
                "msyhbd.ttc": "Microsoft YaHei",
                "simhei.ttf": "SimHei",
                "simsun.ttc": "SimSun",
                "deng.ttf": "DengXian",
                "calibri.ttf": "Calibri",
                "arial.ttf": "Arial",
                "segoeui.ttf": "Segoe UI",
            }
            cjk_keys = {"msyh.ttc", "msyhbd.ttc", "simhei.ttf", "simsun.ttc", "deng.ttf"}
            try:
                existing = {p.name.lower() for p in fonts_dir.iterdir() if p.is_file()}
            except Exception:
                existing = set()
            for fname, fam in win_map.items():
                if fname in existing:
                    all_fams.add(fam)
                    if fname in cjk_keys:
                        cjk_fams.add(fam)

    return sorted(all_fams), sorted(cjk_fams)


def detect_cjk_and_latin_fonts(force_refresh: bool = False) -> dict[str, Any]:
    """探测并返回当前环境最合适的中英双字体（a:ea + a:latin）。"""
    global _FONT_CACHE
    if _FONT_CACHE is not None and not force_refresh:
        return dict(_FONT_CACHE)

    all_fams, cjk_fams = _scan_system_fonts()
    all_lower = {f.lower(): f for f in all_fams}
    cjk_lower = {f.lower(): f for f in cjk_fams}

    cjk_font = ""
    cjk_detected = False
    for cand in _CJK_FONT_PRIORITY:
        if cand.lower() in cjk_lower:
            cjk_font = cjk_lower[cand.lower()]
            cjk_detected = True
            break
    if not cjk_font:
        for cand in _CJK_FONT_PRIORITY:
            if cand.lower() in all_lower:
                cjk_font = all_lower[cand.lower()]
                cjk_detected = True
                break
    if not cjk_font and cjk_fams:
        cjk_font = cjk_fams[0]
        cjk_detected = True
    if not cjk_font:
        cjk_font = "Microsoft YaHei" if os.name == "nt" else "Noto Sans CJK SC"

    latin_font = ""
    latin_detected = False
    for cand in _LATIN_FONT_PRIORITY:
        if cand.lower() in all_lower:
            latin_font = all_lower[cand.lower()]
            latin_detected = True
            break
    if not latin_font:
        latin_font = "Calibri" if os.name == "nt" else "Liberation Sans"

    info = {
        "cjk_font": cjk_font,
        "latin_font": latin_font,
        "cjk_font_detected": cjk_detected,
        "latin_font_detected": latin_detected,
        "all_fonts_count": len(all_fams),
        "cjk_fonts_available": cjk_fams[:20],
        "all_fonts_sample": all_fams[:40],
        "all_fonts_lower": sorted(all_lower.keys()),
    }
    _FONT_CACHE = info
    return dict(info)


def ensure_run_fonts(
    r_pr: ET.Element,
    latin_font: str | None = None,
    cjk_font: str | None = None,
    override: bool = False,
) -> None:
    """在 a:rPr 中补齐 a:latin 与 a:ea，并严格维持 OOXML Schema 子元素顺序（solidFill 先于 latin/ea）。"""
    if latin_font is None or cjk_font is None:
        detected = detect_cjk_and_latin_fonts()
        latin_font = latin_font or detected["latin_font"]
        cjk_font = cjk_font or detected["cjk_font"]

    a_ns = NS["a"]
    for tag, fam in (("latin", latin_font), ("ea", cjk_font)):
        el = r_pr.find(f"{{{a_ns}}}{tag}")
        if el is None:
            el = ET.Element(f"{{{a_ns}}}{tag}", {"typeface": fam})
            r_pr.append(el)
        elif override or not el.attrib.get("typeface"):
            el.attrib["typeface"] = fam

    # 按 ECMA-376 CT_TextCharacterProperties 顺序稳定重排子元素
    children = list(r_pr)
    if len(children) > 1:
        ordered = sorted(
            enumerate(children),
            key=lambda item: (_RPR_ORDER.get(_local_tag(item[1].tag), 99), item[0]),
        )
        new_children = [c for _, c in ordered]
        if new_children != children:
            for c in children:
                r_pr.remove(c)
            for c in new_children:
                r_pr.append(c)


def probe_environment() -> dict[str, Any]:
    """探测当前运行环境可用的 Python 库、命令行渲染/解析工具及中英双字体。"""
    py_mods: dict[str, bool] = {}
    for mod in ("pptx", "PIL", "lxml", "pypdf", "fitz", "matplotlib", "pandas"):
        try:
            __import__(mod)
            py_mods[mod] = True
        except Exception:
            py_mods[mod] = False

    cli_tools: dict[str, str | None] = {}
    for cmd in ("libreoffice", "soffice", "pdftoppm", "pdftotext", "fc-list", "gs"):
        cli_tools[cmd] = shutil.which(cmd)

    office_bin = cli_tools["libreoffice"] or cli_tools["soffice"]
    render_backend = (
        "libreoffice_pdftoppm"
        if (office_bin and cli_tools["pdftoppm"])
        else "unavailable_fallback_svg"
    )
    pptx_backend = "python-pptx" if py_mods["pptx"] else "stdlib-openxml"
    font_info = detect_cjk_and_latin_fonts()

    return {
        "python_modules": py_mods,
        "cli_tools": {k: bool(v) for k, v in cli_tools.items()},
        "pptx_backend": pptx_backend,
        "render_backend": render_backend,
        "cjk_font": font_info["cjk_font"],
        "latin_font": font_info["latin_font"],
        "cjk_font_detected": font_info["cjk_font_detected"],
        "latin_font_detected": font_info["latin_font_detected"],
        "cjk_fonts_available": font_info["cjk_fonts_available"],
        "fonts_detected_count": font_info["all_fonts_count"],
        "fonts_sample": font_info["all_fonts_sample"],
        "probed_at": utc_now_iso(),
    }


def scan_input_dir(input_dir: Path) -> dict[str, Any]:
    """只读扫描输入目录，记录文件清单、大小与 SHA-256 指纹。"""
    if not input_dir.exists():
        raise FileNotFoundError(f"输入目录不存在: {input_dir}")
    files: list[dict[str, Any]] = []
    hashes: dict[str, str] = {}
    for p in sorted(input_dir.rglob("*")):
        if p.is_file():
            rel = p.relative_to(input_dir).as_posix()
            digest = sha256_file(p)
            hashes[rel] = digest
            files.append(
                {
                    "path": rel,
                    "size_bytes": p.stat().st_size,
                    "suffix": p.suffix.lower(),
                    "sha256": digest,
                }
            )
    return {
        "input_dir_name": input_dir.name,
        "file_count": len(files),
        "files": files,
        "input_hashes": hashes,
        "scanned_at": utc_now_iso(),
    }


def safe_read_json(path: Path) -> dict[str, Any]:
    """以 UTF-8 安全读取 JSON 对象文件。"""
    raw = path.read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"期望 JSON 对象: {path}")
    return data


def atomic_write_text(path: Path, text: str) -> None:
    """原子写入 UTF-8 文本文件，避免中途中断破坏产物。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def atomic_write_json(path: Path, data: Any) -> None:
    """原子写入格式化的 UTF-8 JSON 文件。"""
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def init_result_skeleton(case_json_path: Path | None, out_path: Path, status: str = "partial") -> dict[str, Any]:
    """尽早落盘诚实的 result.json 骨架，保留原始 case_id 和全部 output_contract 键。"""
    case_id = "unknown"
    contract_keys: list[str] = []
    contract_template: dict[str, Any] = {}

    if case_json_path and case_json_path.exists():
        case_data = safe_read_json(case_json_path)
        case_id = str(case_data.get("case_id") or case_data.get("id") or "unknown")
        contract_keys = extract_contract_keys(case_data)
        contract_template = {k: None for k in contract_keys}

    result: dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "summary": "已初始化诚实 partial 骨架，待执行编辑/生成/渲染/核验步骤后增量完善。",
        "output_contract_keys": contract_keys,
        "sources": [],
        "uncertainty": [
            "初始骨架阶段尚未完成全量内容核对与渲染检查。",
        ],
        "change_records": [],
        "artifacts": {},
        "updated_at": utc_now_iso(),
    }
    for k, v in contract_template.items():
        if k not in result:
            result[k] = v

    atomic_write_json(out_path, result)
    return result


def resolve_part_target(source_part: str, target: str) -> str:
    """将 OOXML .rels 中的相对 Target 解析为 ZIP 内规范正斜杠路径。"""
    target = target.replace("\\", "/")
    if target.startswith("/"):
        return target.lstrip("/")
    if source_part == "_rels/.rels":
        return target.lstrip("/")
    # 例如 ppt/slides/_rels/slide1.xml.rels -> 基准目录 ppt/slides
    if "/_rels/" in source_part:
        base_dir = source_part.split("/_rels/")[0]
    else:
        base_dir = os.path.dirname(source_part)
    parts = [seg for seg in (base_dir.split("/") + target.split("/")) if seg and seg != "."]
    resolved: list[str] = []
    for seg in parts:
        if seg == "..":
            if resolved:
                resolved.pop()
        else:
            resolved.append(seg)
    return "/".join(resolved)


def _canonical_xml_str(elem: ET.Element) -> str:
    """生成确定性的规范化 XML 序列化字符串（属性按序排列、去除纯缩进空白）。"""
    tag = elem.tag
    attrs = " ".join(f'{k}="{elem.attrib[k]}"' for k in sorted(elem.attrib))
    head = f"<{tag} {attrs}>" if attrs else f"<{tag}>"
    # 文本节点保留实质内容，去掉跨节点缩进换行
    text = elem.text if elem.text and elem.text.strip() != "" else ""
    # 针对 OOXML <a:t> 保留其原始文本内容（含前导/尾随空格）
    if tag.endswith("}t") or tag == "t":
        text = elem.text or ""
    children = "".join(_canonical_xml_str(child) for child in list(elem))
    if not text and not children:
        return f"<{tag} {attrs}/>" if attrs else f"<{tag}/>"
    return f"{head}{_xml_escape(text)}{children}</{tag}>"


def _xml_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def canonical_xml_hash(xml_bytes: bytes) -> str:
    """计算 XML 字节串的规范化 SHA-256 哈希；解析失败时抛出异常。"""
    root = ET.fromstring(xml_bytes)
    canon = _canonical_xml_str(root).encode("utf-8")
    return sha256_bytes(canon)


def read_image_dimensions(data: bytes) -> tuple[int, int] | None:
    """读取 PNG/JPEG/GIF/BMP 图像像素宽高（优先 PIL，无 PIL 时纯标准库解析文件头）。"""
    try:
        from io import BytesIO
        from PIL import Image

        with Image.open(BytesIO(data)) as img:
            return int(img.width), int(img.height)
    except Exception:
        pass

    # PNG: 8 字节签名 + IHDR
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return int(w), int(h)
    # GIF
    if len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        return int(w), int(h)
    # BMP
    if len(data) >= 26 and data[:2] == b"BM":
        w, h = struct.unpack("<ii", data[18:26])
        return abs(int(w)), abs(int(h))
    # JPEG SOF
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
                i += 2
                continue
            if i + 4 > len(data):
                break
            seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 9 <= len(data):
                    h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                    return int(w), int(h)
                break
            i += 2 + seg_len
    return None


def _parse_rels(zf: zipfile.ZipFile, rels_path: str) -> list[dict[str, str]]:
    if rels_path not in zf.namelist():
        return []
    root = ET.fromstring(zf.read(rels_path))
    items: list[dict[str, str]] = []
    for rel in root.findall(f"{{{NS['rel']}}}Relationship"):
        items.append(
            {
                "id": rel.attrib.get("Id", ""),
                "type": rel.attrib.get("Type", ""),
                "target": rel.attrib.get("Target", ""),
                "target_mode": rel.attrib.get("TargetMode", "Internal"),
            }
        )
    return items


def _extract_txbody_paragraphs(tx_body: ET.Element | None) -> list[dict[str, Any]]:
    if tx_body is None:
        return []
    paras: list[dict[str, Any]] = []
    for p_el in tx_body.findall(f"{{{NS['a']}}}p"):
        p_pr = p_el.find(f"{{{NS['a']}}}pPr")
        level = int(p_pr.attrib.get("lvl", "0")) if p_pr is not None else 0
        runs: list[str] = []
        font_sizes: list[float] = []
        fonts: list[str] = []
        for r_el in p_el.findall(f"{{{NS['a']}}}r"):
            r_pr = r_el.find(f"{{{NS['a']}}}rPr")
            if r_pr is not None:
                sz = r_pr.attrib.get("sz")
                if sz and sz.isdigit():
                    font_sizes.append(int(sz) / 100.0)
                for ftag in ("latin", "ea", "cs"):
                    fe = r_pr.find(f"{{{NS['a']}}}{ftag}")
                    if fe is not None and fe.attrib.get("typeface"):
                        fonts.append(fe.attrib["typeface"])
            t_el = r_el.find(f"{{{NS['a']}}}t")
            if t_el is not None and t_el.text:
                runs.append(t_el.text)
        # 也捕获字段（如页码 <a:fld>）
        for fld in p_el.findall(f"{{{NS['a']}}}fld"):
            t_el = fld.find(f"{{{NS['a']}}}t")
            if t_el is not None and t_el.text:
                runs.append(t_el.text)
        text = "".join(runs)
        paras.append(
            {
                "text": text,
                "level": level,
                "font_sizes_pt": sorted(set(font_sizes)),
                "fonts": sorted(set(fonts)),
            }
        )
    return paras


def _extract_xfrm(sp_pr: ET.Element | None) -> dict[str, int] | None:
    if sp_pr is None:
        return None
    xfrm = sp_pr.find(f"{{{NS['a']}}}xfrm")
    if xfrm is None:
        return None
    off = xfrm.find(f"{{{NS['a']}}}off")
    ext = xfrm.find(f"{{{NS['a']}}}ext")
    if off is None or ext is None:
        return None
    return {
        "x": int(off.attrib.get("x", "0")),
        "y": int(off.attrib.get("y", "0")),
        "cx": int(ext.attrib.get("cx", "0")),
        "cy": int(ext.attrib.get("cy", "0")),
    }


def _extract_chart_summary(zf: zipfile.ZipFile, chart_path: str) -> dict[str, Any]:
    if chart_path not in zf.namelist():
        return {"path": chart_path, "missing": True}
    root = ET.fromstring(zf.read(chart_path))
    title_texts = [el.text for el in root.findall(f".//{{{NS['c']}}}title//{{{NS['a']}}}t") if el.text]
    chart_types: list[str] = []
    for ct in ("barChart", "bar3DChart", "lineChart", "scatterChart", "pieChart", "pie3DChart", "doughnutChart", "areaChart", "radarChart"):
        if root.find(f".//{{{NS['c']}}}{ct}") is not None:
            chart_types.append(ct)
    series_list: list[dict[str, Any]] = []
    for ser in root.findall(f".//{{{NS['c']}}}ser"):
        name_el = ser.find(f".//{{{NS['c']}}}tx//{{{NS['c']}}}v")
        cats = [el.text for el in ser.findall(f".//{{{NS['c']}}}cat//{{{NS['c']}}}pt/{{{NS['c']}}}v") if el.text is not None]
        vals = [el.text for el in ser.findall(f".//{{{NS['c']}}}val//{{{NS['c']}}}pt/{{{NS['c']}}}v") if el.text is not None]
        # 兼容 scatterChart 的 xVal / yVal 结构
        if not cats:
            cats = [el.text for el in ser.findall(f".//{{{NS['c']}}}xVal//{{{NS['c']}}}pt/{{{NS['c']}}}v") if el.text is not None]
        if not vals:
            vals = [el.text for el in ser.findall(f".//{{{NS['c']}}}yVal//{{{NS['c']}}}pt/{{{NS['c']}}}v") if el.text is not None]
        formula_el = ser.find(f".//{{{NS['c']}}}val//{{{NS['c']}}}f")
        if formula_el is None:
            formula_el = ser.find(f".//{{{NS['c']}}}yVal//{{{NS['c']}}}f")
        series_list.append(
            {
                "name": name_el.text if name_el is not None else "",
                "categories": cats,
                "values": vals,
                "formula": formula_el.text if formula_el is not None else None,
            }
        )
    return {
        "path": chart_path,
        "title": "".join(title_texts).strip(),
        "chart_types": chart_types,
        "series": series_list,
        "point_count": sum(len(s["values"]) for s in series_list),
    }


def extract_numeric_tokens(text: str) -> list[str]:
    """提取文本中的科学数值+单位/统计量 token，保留规范化空白以便比较。"""
    return [WS_RE.sub("", m.group(0)) for m in NUMBER_UNIT_RE.finditer(text)]


def extract_qualifiers(text: str) -> list[str]:
    """提取文本中的科学限定词/证据强度词（如 significant/approximate/in vitro/显著/约/仅限）。"""
    hits: list[str] = []
    for m in QUALIFIER_RE.finditer(text):
        tok = WS_RE.sub(" ", m.group(0)).strip()
        if tok:
            hits.append(tok)
    return hits


def normalize_token_key(token: str) -> str:
    """将 token 去空白并小写，用于引用与锚点宽松一致比对。"""
    return WS_RE.sub("", token).lower()


def extract_citations(text: str) -> list[str]:
    """提取图表/表格/公式/文献编号引用。"""
    return [WS_RE.sub(" ", m.group(0)).strip() for m in CITATION_RE.finditer(text)]


def _term_present(term: str, text: str) -> bool:
    if has_cjk(term):
        return term in text
    pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])", re.IGNORECASE if len(term) > 3 else 0)
    return bool(pat.search(text))


def scan_terminology_consistency(parsed_deck: dict[str, Any]) -> dict[str, Any]:
    """扫描全册跨页术语变体（如混用 LLM 与大语言模型且首现未定义），返回一致性矩阵与提示。"""
    groups: dict[str, set[str]] = {k: set(vs) for k, vs in _TERMINOLOGY_GROUPS}
    defined_acronyms: dict[str, int] = {}

    for sl in parsed_deck.get("slides", []):
        full_txt = (sl.get("text") or "") + "\n" + (sl.get("notes_text") or "")
        for full_term, acro in _INLINE_DEF_RE.findall(full_txt):
            ft = full_term.strip()
            ac = acro.strip()
            if ft and ac and ac not in {"FIG", "REF", "EQ"}:
                groups.setdefault(ac, {ac}).add(ft)
                groups[ac].add(ac)
                defined_acronyms.setdefault(ac, int(sl["index"]))

    findings: list[dict[str, Any]] = []
    for canonical, variants in sorted(groups.items()):
        # 按长度降序检查避免长词内子串重复计入
        var_stats: dict[str, dict[str, Any]] = {}
        for v in sorted(variants, key=len, reverse=True):
            pages: list[dict[str, Any]] = []
            for sl in parsed_deck.get("slides", []):
                txt = (sl.get("text") or "") + "\n" + (sl.get("notes_text") or "")
                if _term_present(v, txt):
                    pages.append({"slide_index": sl["index"], "slide_id": sl["slide_id"]})
            if pages:
                var_stats[v] = {
                    "first_slide": pages[0]["slide_index"],
                    "slide_indices": [p["slide_index"] for p in pages],
                    "slide_ids": [p["slide_id"] for p in pages],
                }
        if len(var_stats) < 2:
            continue
        def_slide = defined_acronyms.get(canonical)
        acro_info = var_stats.get(canonical)
        undefined_before_use = bool(
            acro_info is not None and (def_slide is None or acro_info["first_slide"] < def_slide)
        )
        all_pages = {idx for st in var_stats.values() for idx in st["slide_indices"]}
        findings.append({
            "concept": canonical,
            "variants": var_stats,
            "defined_on_slide": def_slide,
            "undefined_before_use": undefined_before_use,
            "mixed_across_slides": len(all_pages) >= 1 and len(var_stats) >= 2,
            "suggestion": (
                f"检测到 {sorted(var_stats.keys())} 混用；建议在第 {min(st['first_slide'] for st in var_stats.values())} 页首现时统一定义全称与缩写。"
                if undefined_before_use
                else f"检测到 {sorted(var_stats.keys())} 跨页共现，建议全册统一主用写法。"
            ),
        })

    return {
        "concepts_flagged": len(findings),
        "undefined_before_use_count": sum(1 for f in findings if f["undefined_before_use"]),
        "findings": findings,
    }


def parse_pptx(pptx_path: Path) -> dict[str, Any]:
    """纯标准库完整解析 .pptx：母版、版式、主题、页面顺序、文本、备注、图表、图片及哈希。"""
    if not pptx_path.exists():
        raise FileNotFoundError(f"演示文件不存在: {pptx_path}")

    with zipfile.ZipFile(pptx_path, "r") as zf:
        names = set(zf.namelist())
        if "ppt/presentation.xml" not in names:
            raise ValueError(f"非法 .pptx：缺少 ppt/presentation.xml ({pptx_path})")

        raw_hashes: dict[str, str] = {}
        canonical_hashes: dict[str, str] = {}
        for name in sorted(names):
            data = zf.read(name)
            raw_hashes[name] = sha256_bytes(data)
            if name.endswith(".xml") or name.endswith(".rels"):
                canonical_hashes[name] = canonical_xml_hash(data)

        pres_root = ET.fromstring(zf.read("ppt/presentation.xml"))
        pres_rels = _parse_rels(zf, "ppt/_rels/presentation.xml.rels")
        rid_to_rel = {r["id"]: r for r in pres_rels}

        sld_sz = pres_root.find(f"{{{NS['p']}}}sldSz")
        slide_width = int(sld_sz.attrib.get("cx", "12192000")) if sld_sz is not None else 12192000
        slide_height = int(sld_sz.attrib.get("cy", "6858000")) if sld_sz is not None else 6858000

        # 主题信息
        themes: list[dict[str, Any]] = []
        for name in sorted(n for n in names if n.startswith("ppt/theme/") and n.endswith(".xml")):
            t_root = ET.fromstring(zf.read(name))
            t_name = t_root.attrib.get("name", "")
            colors: dict[str, str] = {}
            clr_scheme = t_root.find(f".//{{{NS['a']}}}clrScheme")
            if clr_scheme is not None:
                for child in clr_scheme:
                    cname = child.tag.split("}")[-1]
                    srgb = child.find(f"{{{NS['a']}}}srgbClr")
                    sys_c = child.find(f"{{{NS['a']}}}sysClr")
                    if srgb is not None:
                        colors[cname] = "#" + srgb.attrib.get("val", "")
                    elif sys_c is not None:
                        colors[cname] = "#" + sys_c.attrib.get("lastClr", sys_c.attrib.get("val", ""))
            fonts: dict[str, str] = {}
            font_scheme = t_root.find(f".//{{{NS['a']}}}fontScheme")
            if font_scheme is not None:
                for grp in ("majorFont", "minorFont"):
                    ge = font_scheme.find(f"{{{NS['a']}}}{grp}")
                    if ge is not None:
                        lat = ge.find(f"{{{NS['a']}}}latin")
                        if lat is not None and lat.attrib.get("typeface"):
                            fonts[grp] = lat.attrib["typeface"]
            themes.append(
                {
                    "part": name,
                    "name": t_name,
                    "colors": colors,
                    "fonts": fonts,
                    "raw_sha256": raw_hashes[name],
                    "canonical_sha256": canonical_hashes.get(name),
                }
            )

        masters = sorted(n for n in names if n.startswith("ppt/slideMasters/") and n.endswith(".xml"))
        layouts = sorted(n for n in names if n.startswith("ppt/slideLayouts/") and n.endswith(".xml"))

        # 按 sldIdLst 解析页面顺序
        slides: list[dict[str, Any]] = []
        sld_id_lst = pres_root.find(f"{{{NS['p']}}}sldIdLst")
        sld_entries = sld_id_lst.findall(f"{{{NS['p']}}}sldId") if sld_id_lst is not None else []
        for idx, sld_el in enumerate(sld_entries, start=1):
            sld_id = sld_el.attrib.get("id", "")
            rid = sld_el.attrib.get(f"{{{NS['r']}}}id", "")
            rel = rid_to_rel.get(rid)
            if not rel:
                raise ValueError(f"presentation.xml 引用缺失关系 rId={rid}")
            slide_part = resolve_part_target("ppt/_rels/presentation.xml.rels", rel["target"])
            if slide_part not in names:
                raise ValueError(f"幻灯片部件缺失: {slide_part}")

            s_root = ET.fromstring(zf.read(slide_part))
            s_rels_path = slide_part.replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
            s_rels = _parse_rels(zf, s_rels_path)
            s_rid_map = {r["id"]: r for r in s_rels}

            shapes: list[dict[str, Any]] = []
            images: list[dict[str, Any]] = []
            charts: list[dict[str, Any]] = []
            tables: list[dict[str, Any]] = []
            all_lines: list[str] = []
            font_set: set[str] = set()

            sp_tree = s_root.find(f".//{{{NS['p']}}}spTree")
            if sp_tree is not None:
                for child in sp_tree:
                    local = child.tag.split("}")[-1]
                    if local == "sp":
                        nv = child.find(f".//{{{NS['p']}}}cNvPr")
                        ph = child.find(f".//{{{NS['p']}}}ph")
                        name = nv.attrib.get("name", "") if nv is not None else ""
                        shape_id = nv.attrib.get("id", "") if nv is not None else ""
                        ph_type = ph.attrib.get("type", "") if ph is not None else ""
                        box = _extract_xfrm(child.find(f"{{{NS['p']}}}spPr"))
                        paras = _extract_txbody_paragraphs(child.find(f"{{{NS['p']}}}txBody"))
                        texts = [p["text"] for p in paras if p["text"].strip()]
                        for p in paras:
                            font_set.update(p["fonts"])
                        all_lines.extend(texts)
                        shapes.append(
                            {
                                "id": shape_id,
                                "name": name,
                                "placeholder_type": ph_type,
                                "box_emu": box,
                                "paragraphs": paras,
                                "text": "\n".join(texts),
                            }
                        )
                    elif local == "pic":
                        nv = child.find(f".//{{{NS['p']}}}cNvPr")
                        blip = child.find(f".//{{{NS['a']}}}blip")
                        box = _extract_xfrm(child.find(f"{{{NS['p']}}}spPr"))
                        img_rid = blip.attrib.get(f"{{{NS['r']}}}embed", "") if blip is not None else ""
                        img_rel = s_rid_map.get(img_rid)
                        img_part = resolve_part_target(s_rels_path, img_rel["target"]) if img_rel else None
                        px_size = read_image_dimensions(zf.read(img_part)) if (img_part and img_part in names) else None
                        aspect = (
                            round(px_size[0] / px_size[1], 4)
                            if (px_size and px_size[1] > 0)
                            else None
                        )
                        box_aspect = (
                            round(box["cx"] / box["cy"], 4)
                            if (box and box["cy"] > 0)
                            else None
                        )
                        images.append(
                            {
                                "id": nv.attrib.get("id", "") if nv is not None else "",
                                "name": nv.attrib.get("name", "") if nv is not None else "",
                                "rid": img_rid,
                                "part": img_part,
                                "box_emu": box,
                                "pixel_size": list(px_size) if px_size else None,
                                "pixel_aspect": aspect,
                                "box_aspect": box_aspect,
                            }
                        )
                    elif local == "graphicFrame":
                        nv = child.find(f".//{{{NS['p']}}}cNvPr")
                        box = _extract_xfrm(child.find(f"{{{NS['p']}}}xfrm") if child.find(f"{{{NS['p']}}}xfrm") is not None else child)
                        # 检查图表
                        c_ref = child.find(f".//{{{NS['c']}}}chart")
                        if c_ref is not None:
                            c_rid = c_ref.attrib.get(f"{{{NS['r']}}}id", "")
                            c_rel = s_rid_map.get(c_rid)
                            c_part = resolve_part_target(s_rels_path, c_rel["target"]) if c_rel else None
                            info = _extract_chart_summary(zf, c_part) if c_part else {"missing": True}
                            info["rid"] = c_rid
                            info["name"] = nv.attrib.get("name", "") if nv is not None else ""
                            charts.append(info)
                        # 检查表格
                        tbl = child.find(f".//{{{NS['a']}}}tbl")
                        if tbl is not None:
                            rows: list[list[str]] = []
                            for tr in tbl.findall(f"{{{NS['a']}}}tr"):
                                row: list[str] = []
                                for tc in tr.findall(f"{{{NS['a']}}}tc"):
                                    ps = _extract_txbody_paragraphs(tc.find(f"{{{NS['a']}}}txBody"))
                                    txt = " ".join(p["text"] for p in ps if p["text"].strip())
                                    row.append(txt)
                                    if txt:
                                        all_lines.append(txt)
                                rows.append(row)
                            tables.append(
                                {
                                    "name": nv.attrib.get("name", "") if nv is not None else "",
                                    "rows": rows,
                                }
                            )

            # 备注与版式
            notes_part: str | None = None
            notes_text = ""
            layout_part: str | None = None
            for r in s_rels:
                if r["type"] == REL_TYPE_NOTES:
                    notes_part = resolve_part_target(s_rels_path, r["target"])
                    if notes_part in names:
                        n_root = ET.fromstring(zf.read(notes_part))
                        n_lines: list[str] = []
                        for sp in n_root.findall(f".//{{{NS['p']}}}sp"):
                            ph = sp.find(f".//{{{NS['p']}}}ph")
                            # 过滤纯页码占位
                            if ph is not None and ph.attrib.get("type") == "sldNum":
                                continue
                            ps = _extract_txbody_paragraphs(sp.find(f"{{{NS['p']}}}txBody"))
                            for p in ps:
                                if p["text"].strip():
                                    n_lines.append(p["text"])
                        notes_text = "\n".join(n_lines)
                elif r["type"] == REL_TYPE_SLIDE_LAYOUT:
                    layout_part = resolve_part_target(s_rels_path, r["target"])

            full_text = "\n".join(all_lines)
            title = ""
            for sh in shapes:
                if sh["placeholder_type"] in ("title", "ctrTitle") or sh["name"].lower().startswith("title"):
                    title = sh["text"]
                    break
            if not title and all_lines:
                title = all_lines[0]

            slides.append(
                {
                    "index": idx,
                    "slide_id": sld_id,
                    "rid": rid,
                    "part": slide_part,
                    "rels_part": s_rels_path if s_rels_path in names else None,
                    "layout_part": layout_part,
                    "notes_part": notes_part,
                    "title": title,
                    "shapes": shapes,
                    "lines": all_lines,
                    "text": full_text,
                    "notes_text": notes_text,
                    "images": images,
                    "charts": charts,
                    "tables": tables,
                    "fonts_used": sorted(font_set),
                    "numeric_tokens": extract_numeric_tokens(full_text + "\n" + notes_text),
                    "citations": extract_citations(full_text + "\n" + notes_text),
                    "raw_sha256": raw_hashes[slide_part],
                    "canonical_sha256": canonical_hashes[slide_part],
                    "notes_raw_sha256": raw_hashes.get(notes_part) if notes_part else None,
                    "notes_canonical_sha256": canonical_hashes.get(notes_part) if notes_part else None,
                }
            )

        protected_hashes = {
            k: v
            for k, v in raw_hashes.items()
            if any(k.startswith(pref) for pref in PROTECTED_PREFIXES)
        }
        protected_canonical = {
            k: v
            for k, v in canonical_hashes.items()
            if any(k.startswith(pref) for pref in PROTECTED_PREFIXES)
        }

        return {
            "file_name": pptx_path.name,
            "file_sha256": sha256_file(pptx_path),
            "size_bytes": pptx_path.stat().st_size,
            "slide_size_emu": {"cx": slide_width, "cy": slide_height},
            "slide_count": len(slides),
            "masters": masters,
            "layouts": layouts,
            "themes": themes,
            "slides": slides,
            "part_hashes": raw_hashes,
            "canonical_part_hashes": canonical_hashes,
            "protected_hashes": protected_hashes,
            "protected_canonical_hashes": protected_canonical,
        }


def validate_pptx_integrity(pptx_path: Path) -> list[str]:
    """独立校验 .pptx ZIP/XML 良构性、.rels 断链与 [Content_Types].xml 覆盖完整性。返回错误列表。"""
    errors: list[str] = []
    if not pptx_path.exists():
        return [f"文件不存在: {pptx_path}"]
    try:
        zf = zipfile.ZipFile(pptx_path, "r")
    except Exception as exc:
        return [f"ZIP 打开失败: {exc}"]

    with zf:
        bad = zf.testzip()
        if bad is not None:
            errors.append(f"ZIP CRC 校验损坏: {bad}")
        names = set(zf.namelist())
        required = ("[Content_Types].xml", "_rels/.rels", "ppt/presentation.xml")
        for req in required:
            if req not in names:
                errors.append(f"缺少必需部件: {req}")

        # 校验全部 XML / .rels 良构
        for name in sorted(names):
            if name.endswith(".xml") or name.endswith(".rels"):
                try:
                    ET.fromstring(zf.read(name))
                except Exception as exc:
                    errors.append(f"XML 解析失败 ({name}): {exc}")

        # 校验所有 .rels 目标存在（排除 External 模式）
        for rels_name in sorted(n for n in names if n.endswith(".rels")):
            try:
                rels = _parse_rels(zf, rels_name)
            except Exception:
                continue
            for r in rels:
                if r["target_mode"] == "External":
                    continue
                resolved = resolve_part_target(rels_name, r["target"])
                if resolved not in names:
                    errors.append(f".rels 断链 ({rels_name} -> {r['target']} 解析为 {resolved} 不存在)")

        # 校验 [Content_Types].xml 覆盖
        if "[Content_Types].xml" in names:
            try:
                ct_root = ET.fromstring(zf.read("[Content_Types].xml"))
                default_exts = {
                    el.attrib.get("Extension", "").lower()
                    for el in ct_root.findall(f"{{{NS['ct']}}}Default")
                }
                override_parts = {
                    el.attrib.get("PartName", "").lstrip("/")
                    for el in ct_root.findall(f"{{{NS['ct']}}}Override")
                }
                for name in sorted(names):
                    if name == "[Content_Types].xml":
                        continue
                    fname = Path(name).name
                    ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
                    if name not in override_parts and ext not in default_exts:
                        errors.append(f"[Content_Types].xml 未声明部件或扩展名: {name}")
            except Exception as exc:
                errors.append(f"[Content_Types].xml 校验异常: {exc}")

    return errors


def export_deck_inventory(parsed: dict[str, Any], out_dir: Path, deck_label: str | None = None) -> dict[str, Any]:
    """导出逐页结构清单 deck_inventory.{json,md}，供 Agent 精准定位 slide_id 与编辑目标。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    slides_inv: list[dict[str, Any]] = []
    md_lines = [
        f"# 演示稿逐页结构清单（{deck_label or parsed['file_name']}）",
        "",
        f"- 总页数：`{parsed['slide_count']}` | 画布尺寸（EMU）：`{parsed['slide_size_emu']['cx']} × {parsed['slide_size_emu']['cy']}`",
        f"- 母版数：`{len(parsed['masters'])}` | 版式数：`{len(parsed['layouts'])}` | 主题数：`{len(parsed['themes'])}`",
        f"- 文件 SHA-256：`{parsed['file_sha256']}`",
        "",
        "| 页码 | slide_id | 标题 | 正文行数 | 图表 | 图片 | 表格 | 备注字数 | raw_sha256(前12) |",
        "|---:|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for sl in parsed["slides"]:
        title_clean = (sl["title"] or "(无标题)").replace("\n", " ").replace("|", "/")[:48]
        md_lines.append(
            f"| {sl['index']} | `{sl['slide_id']}` | {title_clean} | {len(sl['lines'])} | "
            f"{len(sl['charts'])} | {len(sl['images'])} | {len(sl['tables'])} | {len(sl['notes_text'])} | `{sl['raw_sha256'][:12]}` |"
        )
        slides_inv.append({
            "index": sl["index"],
            "slide_id": sl["slide_id"],
            "part": sl["part"],
            "layout_part": sl.get("layout_part"),
            "title": sl["title"],
            "shapes_summary": [
                {
                    "name": sh["name"],
                    "placeholder_type": sh["placeholder_type"],
                    "line_count": len([p for p in sh["paragraphs"] if p["text"].strip()]),
                    "text_preview": sh["text"][:160],
                }
                for sh in sl["shapes"]
                if sh["text"].strip()
            ],
            "bullets_or_lines": sl["lines"],
            "charts": [
                {
                    "name": c.get("name"),
                    "path": c.get("path"),
                    "title": c.get("title"),
                    "chart_types": c.get("chart_types", []),
                    "point_count": c.get("point_count", 0),
                }
                for c in sl["charts"]
            ],
            "images": [
                {
                    "name": im.get("name"),
                    "part": im.get("part"),
                    "pixel_size": im.get("pixel_size"),
                    "pixel_aspect": im.get("pixel_aspect"),
                    "box_aspect": im.get("box_aspect"),
                }
                for im in sl["images"]
            ],
            "tables": [
                {"name": t.get("name"), "row_count": len(t.get("rows", [])), "col_count": max((len(r) for r in t.get("rows", [])), default=0)}
                for t in sl["tables"]
            ],
            "fonts_used": sl["fonts_used"],
            "numeric_tokens": sl["numeric_tokens"],
            "citations": sl["citations"],
            "notes_preview": sl["notes_text"][:300],
            "notes_chars": len(sl["notes_text"]),
            "raw_sha256": sl["raw_sha256"],
            "notes_raw_sha256": sl.get("notes_raw_sha256"),
        })

    md_lines.extend(["", "## 逐页详情（编辑定位用 `slide_id`）", ""])
    for sl_i in slides_inv:
        md_lines.append(f"### 第 {sl_i['index']} 页 · `slide_id={sl_i['slide_id']}` · {sl_i['title'] or '(无标题)'}")
        if sl_i["bullets_or_lines"]:
            md_lines.append("- 文本摘要：" + " / ".join(ln.replace("\n", " ")[:60] for ln in sl_i["bullets_or_lines"][:6]))
        if sl_i["numeric_tokens"]:
            md_lines.append("- 数值锚点：" + ", ".join(dict.fromkeys(sl_i["numeric_tokens"])))
        if sl_i["citations"]:
            md_lines.append("- 引用锚点：" + ", ".join(dict.fromkeys(sl_i["citations"])))
        if sl_i["charts"]:
            md_lines.append("- 图表：" + "; ".join(f"{c['name']}({','.join(c['chart_types'])},{c['point_count']}pts)" for c in sl_i["charts"]))
        if sl_i["images"]:
            md_lines.append("- 图片：" + "; ".join(f"{im['name']}({im['pixel_size']}, aspect={im['pixel_aspect']})" for im in sl_i["images"]))
        if sl_i["tables"]:
            md_lines.append("- 表格：" + "; ".join(f"{t['name']}({t['row_count']}x{t['col_count']})" for t in sl_i["tables"]))
        if sl_i["notes_preview"]:
            md_lines.append("- 备注摘要：" + sl_i["notes_preview"].replace("\n", " ")[:180])
        md_lines.append(f"- 哈希：`raw={sl_i['raw_sha256'][:16]}` | 字体：{', '.join(sl_i['fonts_used']) or '继承母版'}")
        md_lines.append("")

    term_matrix = scan_terminology_consistency(parsed)
    if term_matrix["findings"]:
        md_lines.extend(["## 全册术语一致性提示", ""])
        for tf in term_matrix["findings"]:
            md_lines.append(f"- `{tf['concept']}`：{tf['suggestion']}（定义页={tf['defined_on_slide']}）")
        md_lines.append("")

    inv_doc = {
        "deck_file": deck_label or parsed["file_name"],
        "deck_sha256": parsed["file_sha256"],
        "slide_count": parsed["slide_count"],
        "slide_size_emu": parsed["slide_size_emu"],
        "masters": parsed["masters"],
        "layouts": parsed["layouts"],
        "themes": [{"part": t["part"], "name": t["name"], "fonts": t["fonts"], "colors": t["colors"]} for t in parsed["themes"]],
        "terminology_consistency": term_matrix,
        "slides": slides_inv,
        "exported_at": utc_now_iso(),
    }
    atomic_write_json(out_dir / "deck_inventory.json", inv_doc)
    atomic_write_text(out_dir / "deck_inventory.md", "\n".join(md_lines).rstrip() + "\n")
    return inv_doc
