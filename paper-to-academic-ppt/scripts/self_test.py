#!/usr/bin/env python3
"""paper-to-academic-ppt v2 双环境离线端到端、边界与负向篡改拦截自测脚本。

全程在系统临时目录（tempfile.TemporaryDirectory）运行，绝不污染 submission/ 目录。
覆盖：
- 原有 8 项：正例 1（无模板 --auto）、正例 2（模板继承+PNG嵌入）、负向 A–F（6 类篡改拦截）
- 新增 4 项边界：中文 KPI/流程/三线表与双字体 XML 顺序、极紧 max_slides=4、缺失 PDF 诚实降级、字体探测
- 原生依赖实测（按当前 Python 环境实际可用性自动执行，缺包时诚实 [SKIP]）：
  * python-pptx：模板继承(含 4:3) + 图片 + 备注 + 三线表 + 原生图表 + 双字体 a:ea/a:latin XML 顺序校验 + 重开
  * pypdf：纯标准库构造合法 3 页合成 PDF，验证页码/图号/定量数值提取与加密 PDF 拦截
  * PIL：合成含空白页与低对比页的 PNG，验证异常检测与 slides_overview.png 网格总览图合成
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import struct
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from build_deck import _try_write_pptx_python_pptx, _write_pptx_from_scratch_stdlib, run_auto_pipeline
from extract_paper import extract_all, extract_pdf_pages
from outline_planner import _collect_sentence_pool, build_complementary_notes, match_visuals_hungarian, select_claims_bm25_mmr
from ppt_common import (
    build_idf_map,
    compute_overlap_metrics,
    detect_cjk_and_latin_fonts,
    detect_tools,
    dp_paginate_items,
    dp_wrap_lines,
    extract_quant_numbers,
    line_width_variance,
    solve_font_size_binary,
    split_sentences_academic,
    tokenize_academic,
)
from render_and_preview import analyze_pngs_and_build_overview
from verify_deck import verify_all

SYNTHETIC_PAPER_MD = """# Sparse-Adaptive Spectral Fusion for Fast Battery SOH Forecasting

Authors: Alice Zhang, Bob Li, Demo Institute
Year: 2025

## Abstract
Accurate state-of-health (SOH) forecasting enables safer fleet management, yet dense transformer models exceed edge latency budgets.
We propose Sparse-Adaptive Spectral Fusion (SASF) to combine frequency-domain compression with gated temporal attention.
Across three public benchmarks, SASF achieves 92.4% accuracy with an inference latency of 14.3 ms.

## 1. Introduction
Existing battery diagnostics rely on long raw voltage cycles that degrade rapidly under irregular charging intervals.
Dense attention architectures demand high memory bandwidth and struggle to run on embedded controllers.
Therefore, a compact representation that preserves degradation signatures under real-world noise remains missing.

## 2. Method
Our framework processes raw voltage windows through a spectral tokenizer followed by adaptive sparse gating.
Fig. 1: Overview architecture diagram of the SASF pipeline, illustrating frequency tokenization and sparse gating blocks.
The spectral retention ratio is dynamically adjusted using a lightweight controller trained jointly with the forecasting head.
Equation (1): L_total = L_huber + 0.25 * L_spectral defines the training objective with regularization weight 0.25.

## 3. Experiments
We evaluate on three lithium-ion aging benchmarks spanning 25°C to 45°C cycling protocols.
Baseline methods include LSTM-Attn, PatchTST, and standard dense Transformer models evaluated under identical 5-fold splits.
All latency metrics are measured on a single edge CPU with batch size 1 and 100 warmup runs.

## 4. Results
SASF outperforms dense Transformer baselines while cutting compute cost substantially.
Fig. 2: Experimental accuracy comparison curve across aging cycles showing error bars (±0.4%) for SASF and baselines.
Table 1: Benchmark evaluation summary reporting accuracy 92.4% (±0.4%), RMSE 1.82%, latency 14.3 ms, and p < 0.001 vs baseline 86.1%.
Specifically, SASF raises accuracy from 86.1% to 92.4% (p < 0.001, R² = 0.96) and lowers latency to 14.3 ms compared with 41.7 ms for PatchTST.
Removing the spectral gate drops accuracy to 88.5%, confirming the contribution of frequency filtering.

## 5. Limitations
All experiments are only tested on cylindrical NMC cells; prismatic and solid-state chemistries have not been evaluated.
Extreme sub-zero environments below -10°C may violate the current spectral stationarity assumption.
Sample sizes under fast-charge anomalies remain limited and require future multi-lab validation.

## 6. Conclusion
Sparse-Adaptive Spectral Fusion bridges edge efficiency and forecasting accuracy on lithium-ion SOH tasks.
Verified evidence in Table 1 and Fig. 2 supports 92.4% accuracy at 14.3 ms latency, while Section 5 scopes chemistry boundaries honestly.
"""

SYNTHETIC_ZH_PAPER_MD = """# 面向边缘储能监测的稀疏频谱融合电池健康预测方法

作者：张明，李华（示例研究院）
年份：2025

## 摘要
现有稠密注意力模型在边缘控制器上推理延迟过高，难以满足实时电池健康状态（SOH）预测需求。
本文提出稀疏频谱融合方法（SASF），在三个公开数据集上实现 92.4% 准确率与 14.3 ms 推理延迟。

## 1. 引言
传统电压曲线特征在复杂充放电间隔下容易退化，难以兼顾精度与边缘算力约束。
现有长序列网络需要较高显存带宽，缺乏面向嵌入式场景的紧凑频域表征。

## 2. 方法
频谱分块编码：将原始电压窗口映射至低维频域令牌以保留退化特征。
自适应稀疏门控：利用轻量控制器动态调整保留比例并与预测头联合训练。
联合损失优化：采用 Huber 损失与权重 0.25 的频谱正则项共同约束收敛。

## 3. 实验结果
Table 1: 不同方法在基准集上的准确率、RMSE 与推理延迟对比。

| 模型 | 准确率 | RMSE | 延迟 |
| --- | --- | --- | --- |
| LSTM-Attn | 84.2% | 2.91% | 26.5 ms |
| PatchTST | 86.1% | 2.34% | 41.7 ms |
| SASF (本文) | 92.4% | 1.82% | 14.3 ms |

实验表明 SASF 准确率达 92.4%（p < 0.001，R² = 0.96），延迟降至 14.3 ms，优于基线 86.1%。
Fig. 2: 不同循环阶段的准确率对比实验曲线及误差范围。

## 4. 局限与讨论
本文仅在圆柱形 NMC 电芯上完成验证，尚未覆盖方形及固态电芯体系。
在低于 -10°C 的极端低温条件下，现有频谱平稳性假设可能失效。

## 5. 结论
SASF 在 14.3 ms 延迟下取得 92.4% 准确率，兼顾边缘效率与预测精度，并清晰界定了电芯化学体系边界。
"""

CASE_JSON = {
    "case_id": "synthetic-selftest-001",
    "title": "Synthetic Paper to Academic PPT Self-Test",
    "constraints": {
        "max_slides": 8,
        "duration_min": 10,
        "audience": "Battery & ML Reviewers",
        "language": "en",
    },
    "output_contract": {
        "presentation_pptx": "path",
        "evidence_map": "dict",
        "render_status": "str",
        "verification_report": "path",
        "slide_count": "int",
        "narrative_arc": "list",
    },
}


def _make_minimal_png(path: Path, width: int = 160, height: int = 100, rgb: tuple[int, int, int] = (14, 124, 123)) -> None:
    """用纯标准库生成合法最小 PNG（避免依赖 matplotlib）。"""
    px = bytes(rgb)
    raw_rows = b"".join(b"\x00" + (px * width) for _ in range(height))

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw_rows)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def _make_minimal_template_pptx(path: Path, size_emu: tuple[int, int] | None = None) -> None:
    """生成一个含自定义主题色 7C3AED 与可选自定义尺寸的最小合法 .pptx 模板。"""
    dummy_spec = {
        "paper_title": "Template Starter",
        "language": "en",
        "slides": [{
            "slide_number": 1,
            "role": "cover",
            "role_label": "TEMPLATE",
            "title": "Starter Placeholder",
            "subtitle": "Conference Template",
            "meta_line": "Template Check",
            "bullets": [],
            "speaker_notes": "Template starter slide note.",
            "evidence_refs": [{"source_file": "tpl"}],
        }],
    }
    _write_pptx_from_scratch_stdlib(dummy_spec, path)
    with zipfile.ZipFile(path, "r") as zin:
        items = {n: zin.read(n) for n in zin.namelist()}
    t = items["ppt/theme/theme1.xml"].decode("utf-8")
    t = t.replace('<a:accent1><a:srgbClr val="1B365D"/></a:accent1>', '<a:accent1><a:srgbClr val="7C3AED"/></a:accent1>')
    items["ppt/theme/theme1.xml"] = t.encode("utf-8")
    if size_emu is not None:
        cx, cy = size_emu
        p = items["ppt/presentation.xml"].decode("utf-8")
        p = re.sub(r'<p:sldSz cx="\d+" cy="\d+"/>', f'<p:sldSz cx="{cx}" cy="{cy}"/>', p)
        items["ppt/presentation.xml"] = p.encode("utf-8")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in items.items():
            zout.writestr(k, v)


def _make_synthetic_pdf(path: Path, pages_lines: list[list[str]]) -> None:
    """使用纯 Python 标准库生成多页合法 PDF 1.4（含标准 Helvetica Type1 字体，供 pypdf 真读取）。"""
    objs: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    catalog_id = add_obj(b"")  # placeholder 1
    pages_id = add_obj(b"")    # placeholder 2
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids: list[int] = []

    for lines in pages_lines:
        stream_cmds = ["BT", "/F1 12 Tf", "50 750 Td", "16 TL"]
        for li, ln in enumerate(lines):
            esc = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            if li > 0:
                stream_cmds.append("T*")
            stream_cmds.append(f"({esc}) Tj")
        stream_cmds.append("ET")
        stream = "\n".join(stream_cmds).encode("latin-1", errors="replace")
        content_id = add_obj(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
        )
        pid = add_obj(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(pid)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
    objs[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objs, 1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(bytes(buf))


def _rewrite_zip_entry(pptx_path: Path, entry_name: str, new_bytes: bytes) -> None:
    with zipfile.ZipFile(pptx_path, "r") as zin:
        items = {n: zin.read(n) for n in zin.namelist()}
    items[entry_name] = new_bytes
    with zipfile.ZipFile(pptx_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in items.items():
            zout.writestr(k, v)


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _copy_case_outputs(src_out: Path, dst_out: Path) -> None:
    if dst_out.exists():
        shutil.rmtree(dst_out)
    shutil.copytree(src_out, dst_out)


def _check_pptx_fonts_and_rpr_order(pptx_path: Path, require_ea: bool = True) -> dict[str, int]:
    """核查所有 slide XML 中的 a:solidFill→a:latin→a:ea→a:cs 顺序与双字体覆盖。"""
    ns = {
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    }
    stats = {"runs_checked": 0, "ea_runs": 0, "latin_runs": 0, "order_violations": 0, "tbl_count": 0}
    with zipfile.ZipFile(pptx_path, "r") as zf:
        for nm in sorted(zf.namelist()):
            if not re.match(r"^ppt/slides/slide\d+\.xml$", nm):
                continue
            root = ET.fromstring(zf.read(nm))
            stats["tbl_count"] += len(root.findall(".//a:tbl", ns))
            for r in root.findall(".//a:r", ns):
                rpr = r.find("a:rPr", ns)
                if rpr is None:
                    continue
                stats["runs_checked"] += 1
                tags = [el.tag.split("}")[-1] for el in list(rpr)]
                if "latin" in tags:
                    stats["latin_runs"] += 1
                if "ea" in tags:
                    stats["ea_runs"] += 1
                if "solidFill" in tags and "latin" in tags and tags.index("solidFill") > tags.index("latin"):
                    stats["order_violations"] += 1
                if "latin" in tags and "ea" in tags and tags.index("latin") > tags.index("ea"):
                    stats["order_violations"] += 1
                if "ea" in tags and "cs" in tags and tags.index("ea") > tags.index("cs"):
                    stats["order_violations"] += 1
    _assert(stats["order_violations"] == 0, f"发现 <a:rPr> 元素顺序违规: {stats}")
    if require_ea:
        _assert(stats["runs_checked"] > 0 and stats["ea_runs"] == stats["runs_checked"], f"存在缺失 a:ea 的 Run: {stats}")
        _assert(stats["latin_runs"] == stats["runs_checked"], f"存在缺失 a:latin 的 Run: {stats}")
    return stats


def run_all_tests() -> None:
    tools = detect_tools()
    print(
        f"[ENV] python={sys.version.split()[0]}, pptx={tools['python_modules']['pptx']}, "
        f"pypdf={tools['python_modules']['pypdf']}, PIL={tools['python_modules']['PIL']}, "
        f"lxml={tools['python_modules']['lxml']}"
    )
    passed = 0
    skipped: list[str] = []

    with tempfile.TemporaryDirectory(prefix="ppt_skill_selftest_") as td:
        root = Path(td)

        # ---- 正例 1：无模板 --auto 端到端全链路 ----
        in1, work1, out1 = root / "case1_in", root / "case1_work", root / "case1_out"
        in1.mkdir()
        (in1 / "paper.md").write_text(SYNTHETIC_PAPER_MD, encoding="utf-8")
        (in1 / "case.json").write_text(json.dumps(CASE_JSON, indent=2), encoding="utf-8")
        (in1 / "task.md").write_text("Convert this paper into an academic talk of at most 8 slides (10 minutes).", encoding="utf-8")

        rc1 = run_auto_pipeline(in1, work1, out1)
        _assert(rc1 == 0, f"正例 1 应通过，实际 rc={rc1}")
        v1 = json.loads((out1 / "verification_report.json").read_text(encoding="utf-8"))
        _assert(v1["overall_passed"], f"正例 1 核验失败: {v1['errors']}")
        r1 = json.loads((out1 / "result.json").read_text(encoding="utf-8"))
        _assert(r1["case_id"] == "synthetic-selftest-001", "result.json case_id 不一致")
        for k in CASE_JSON["output_contract"]:
            _assert(k in r1, f"result.json 缺失契约键: {k}")
        rr1 = json.loads((out1 / "render_report.json").read_text(encoding="utf-8"))
        _assert(rr1["render_status"] in ("rendered_pdf_and_png", "rendered_pdf_only", "unavailable_fallback_svg"), f"异常渲染状态: {rr1['render_status']}")
        spec1 = json.loads((work1 / "deck_spec.json").read_text(encoding="utf-8"))
        _assert(not spec1["schematic_misuse_slides"], f"示意图被误用于实验结果页: {spec1['schematic_misuse_slides']}")
        _check_pptx_fonts_and_rpr_order(out1 / "presentation.pptx", require_ea=True)
        print(f"[PASS] 正例 1（无模板 --auto）: slides={v1['slide_count']}, backend={r1['backend']}, render={rr1['render_status']}")
        passed += 1

        # ---- 正例 2：模板继承 + 合成 PNG 位图嵌入 ----
        in2, work2, out2 = root / "case2_in", root / "case2_work", root / "case2_out"
        in2.mkdir()
        (in2 / "paper.md").write_text(SYNTHETIC_PAPER_MD, encoding="utf-8")
        (in2 / "case.json").write_text(json.dumps(CASE_JSON, indent=2), encoding="utf-8")
        (in2 / "task.md").write_text("Use the provided template, max 8 slides.", encoding="utf-8")
        _make_minimal_template_pptx(in2 / "conf_template.pptx")
        _make_minimal_png(in2 / "fig2.png", 180, 100)

        rc2 = run_auto_pipeline(in2, work2, out2)
        _assert(rc2 == 0, f"正例 2（模板+图片）应通过，实际 rc={rc2}")
        m2 = json.loads((out2 / "build_manifest.json").read_text(encoding="utf-8"))
        _assert(m2["template_inherited"] is True, "模板未被继承")
        _assert(m2["embedded_images"] >= 1, "fig2.png 未被嵌入")
        with zipfile.ZipFile(out2 / "presentation.pptx", "r") as zf:
            _assert(zf.testzip() is None, "模板继承产物 ZIP CRC 失败")
            theme_txt = zf.read("ppt/theme/theme1.xml").decode("utf-8")
            _assert("7C3AED" in theme_txt, "模板主题色 7C3AED 未保留")
            media_entries = [n for n in zf.namelist() if n.startswith("ppt/media/")]
            _assert(len(media_entries) >= 1, "包内缺失嵌入图片媒体文件")
            for nm in zf.namelist():
                if nm.endswith((".xml", ".rels")):
                    ET.fromstring(zf.read(nm))
        _check_pptx_fonts_and_rpr_order(out2 / "presentation.pptx", require_ea=True)
        print(f"[PASS] 正例 2（模板继承+PNG嵌入）: backend={m2['backend']}, embedded={m2['embedded_images']}, theme_kept=True")
        passed += 1

        digest1, cj1 = work1 / "paper_digest.json", in1 / "case.json"

        # ---- 负向 A–F（原有 6 类篡改拦截）----
        neg_a = root / "neg_a"
        _copy_case_outputs(out1, neg_a)
        ev_a = json.loads((neg_a / "evidence_map.json").read_text(encoding="utf-8"))
        ev_a["rows"][1]["fig_or_table_id"] = "fig:9"
        (neg_a / "evidence_map.json").write_text(json.dumps(ev_a, indent=2), encoding="utf-8")
        rep_a = verify_all(neg_a, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_a["overall_passed"] and any(e.startswith("[evidence_ref_ids_exist]") for e in rep_a["errors"]), f"负向 A 未拦截: {rep_a['errors']}")
        print("[PASS] 负向 A 拦截（捏造 Fig. 9）")
        passed += 1

        neg_b = root / "neg_b"
        _copy_case_outputs(out1, neg_b)
        pptx_b = neg_b / "presentation.pptx"
        replaced = False
        with zipfile.ZipFile(pptx_b, "r") as zf:
            for nm in sorted(zf.namelist()):
                if re.match(r"^ppt/slides/slide\d+\.xml$", nm):
                    txt = zf.read(nm).decode("utf-8")
                    if "92.4%" in txt:
                        _rewrite_zip_entry(pptx_b, nm, txt.replace("92.4%", "95.0%", 1).encode("utf-8"))
                        replaced = True
                        break
        _assert(replaced, "未能构造负向 B：幻灯片中未找到 92.4%")
        rep_b = verify_all(neg_b, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_b["overall_passed"] and any(e.startswith("[numeric_fidelity]") for e in rep_b["errors"]), f"负向 B 未拦截: {rep_b['errors']}")
        print("[PASS] 负向 B 拦截（数字篡改 92.4% → 95.0%）")
        passed += 1

        neg_c = root / "neg_c"
        _copy_case_outputs(out1, neg_c)
        pptx_c = neg_c / "presentation.pptx"
        with zipfile.ZipFile(pptx_c, "r") as zf:
            s2_xml = zf.read("ppt/slides/slide2.xml").decode("utf-8")
            n2_xml = zf.read("ppt/notesSlides/notesSlide2.xml").decode("utf-8")
        s2_root = ET.fromstring(s2_xml.encode("utf-8"))
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main", "p": "http://schemas.openxmlformats.org/presentationml/2006/main"}
        s2_lines = []
        for sp in s2_root.findall(".//p:sp", ns):
            c_nv = sp.find("p:nvSpPr/p:cNvPr", ns)
            if c_nv is not None and c_nv.attrib.get("name") in ("SlideNumber", "EvidenceFooter", "RoleBadge", "DeckHeaderTag"):
                continue
            tx = sp.find("p:txBody", ns)
            if tx is not None:
                for t in tx.findall(".//a:t", ns):
                    if t.text:
                        s2_lines.append(t.text)
        copied_blob = " ".join(s2_lines).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        # 同时兼容 stdlib 与 python-pptx 两种 notesSlide txBody XML 结构（含自闭合 <p:spPr/>）
        n2_mod, n_sub = re.subn(
            r'(<p:ph[^>]*type="body"[^>]*/>.*?(?:<p:spPr/>|</p:spPr>)<p:txBody>.*?<a:lstStyle/>).*?(</p:txBody>)',
            lambda m: m.group(1) + f'<a:p><a:r><a:rPr lang="en-US" sz="1200"/><a:t>{copied_blob}</a:t></a:r></a:p>' + m.group(2),
            n2_xml,
            count=1,
            flags=re.S,
        )
        _assert(n_sub == 1, "未能构造负向 C：无法定位 notesSlide2 body txBody")
        _rewrite_zip_entry(pptx_c, "ppt/notesSlides/notesSlide2.xml", n2_mod.encode("utf-8"))
        rep_c = verify_all(neg_c, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_c["overall_passed"] and any(e.startswith("[notes_deduplication]") for e in rep_c["errors"]), f"负向 C 未拦截: {rep_c['errors']}")
        print("[PASS] 负向 C 拦截（演讲备注照抄页内文字）")
        passed += 1

        neg_d = root / "neg_d"
        _copy_case_outputs(out1, neg_d)
        ev_d = json.loads((neg_d / "evidence_map.json").read_text(encoding="utf-8"))
        ev_d["rows"] = [r for r in ev_d["rows"] if int(r["slide_number"]) != 3]
        (neg_d / "evidence_map.json").write_text(json.dumps(ev_d, indent=2), encoding="utf-8")
        rep_d = verify_all(neg_d, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_d["overall_passed"] and any(e.startswith("[evidence_map_coverage]") for e in rep_d["errors"]), f"负向 D 未拦截: {rep_d['errors']}")
        print("[PASS] 负向 D 拦截（删除第 3 页 evidence_map 映射）")
        passed += 1

        neg_e = root / "neg_e"
        _copy_case_outputs(out1, neg_e)
        rep_e = verify_all(neg_e, digest_path=digest1, case_json_path=cj1, input_dir=in1, max_slides_override=3)
        _assert(not rep_e["overall_passed"] and any(e.startswith("[slide_count_limit]") for e in rep_e["errors"]), f"负向 E 未拦截: {rep_e['errors']}")
        print("[PASS] 负向 E 拦截（超出 max_slides 页数上限）")
        passed += 1

        neg_f = root / "neg_f"
        _copy_case_outputs(out1, neg_f)
        _rewrite_zip_entry(neg_f / "presentation.pptx", "ppt/slides/slide1.xml", b"<p:sld><broken")
        rep_f = verify_all(neg_f, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_f["overall_passed"] and any(e.startswith("[pptx_xml_well_formed]") for e in rep_f["errors"]), f"负向 F 未拦截: {rep_f['errors']}")
        print("[PASS] 负向 F 拦截（损坏 .pptx XML 结构）")
        passed += 1

        # ---- 边界 1：中文论文（KPI + 方法流程卡片 + 三线对比表 + 双字体 XML + 正文 >= 11pt）----
        in_zh, work_zh, out_zh = root / "zh_in", root / "zh_work", root / "zh_out"
        in_zh.mkdir()
        (in_zh / "zh_paper.md").write_text(SYNTHETIC_ZH_PAPER_MD, encoding="utf-8")
        (in_zh / "case.json").write_text(json.dumps({
            "case_id": "synthetic-zh-002",
            "constraints": {"max_slides": 7, "duration_min": 8, "language": "zh", "audience": "储能领域同行"},
            "output_contract": CASE_JSON["output_contract"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        rc_zh = run_auto_pipeline(in_zh, work_zh, out_zh)
        _assert(rc_zh == 0, f"边界 1（中文学术排版）失败 rc={rc_zh}")
        spec_zh = json.loads((work_zh / "deck_spec.json").read_text(encoding="utf-8"))
        has_pipe = any(sl.get("pipeline_steps") for sl in spec_zh["slides"])
        has_tbl = any(sl.get("table_data") for sl in spec_zh["slides"])
        _assert(has_pipe, "边界 1：中文方法页未生成 pipeline_steps 流程卡片")
        _assert(has_tbl, "边界 1：中文结果页未解析并挂载 table_data 三线对比表")
        st_zh = _check_pptx_fonts_and_rpr_order(out_zh / "presentation.pptx", require_ea=True)
        _assert(st_zh["tbl_count"] >= 1, "边界 1：PPTX XML 中未生成原生 <a:tbl> 三线表")
        applied_zh = json.loads((out_zh / "deck_spec_applied.json").read_text(encoding="utf-8"))
        for m in applied_zh["applied_slide_metrics"]:
            if m["body_font_pt"] is not None:
                _assert(m["body_font_pt"] >= 11.0, f"边界 1：正文字号低于 11pt: {m}")
        v_zh = json.loads((out_zh / "verification_report.json").read_text(encoding="utf-8"))
        _assert(v_zh["overall_passed"], f"边界 1 核验失败: {v_zh['errors']}")
        print(f"[PASS] 边界 1（中文 KPI/流程/三线表 + >=11pt + 双字体顺序）: tables={st_zh['tbl_count']}, runs={st_zh['runs_checked']}")
        passed += 1

        # ---- 边界 2：极紧预算 max_slides=4 ----
        in_t, work_t, out_t = root / "tight_in", root / "tight_work", root / "tight_out"
        in_t.mkdir()
        (in_t / "paper.md").write_text(SYNTHETIC_PAPER_MD, encoding="utf-8")
        (in_t / "case.json").write_text(json.dumps({
            "case_id": "synthetic-tight-003",
            "constraints": {"max_slides": 4, "language": "en"},
            "output_contract": CASE_JSON["output_contract"],
        }, indent=2), encoding="utf-8")
        rc_t = run_auto_pipeline(in_t, work_t, out_t)
        _assert(rc_t == 0, f"边界 2（max_slides=4）失败 rc={rc_t}")
        vt = json.loads((out_t / "verification_report.json").read_text(encoding="utf-8"))
        _assert(vt["slide_count"] <= 4 and vt["overall_passed"], f"边界 2 违规: {vt}")
        print(f"[PASS] 边界 2（极紧预算 max_slides=4）: slides={vt['slide_count']}")
        passed += 1

        # ---- 边界 3：空输入 / 缺失论文文件诚实降级告警 ----
        in_e = root / "empty_in"
        in_e.mkdir()
        (in_e / "task.md").write_text("Please prepare slides for an upcoming paper.", encoding="utf-8")
        dg_e = extract_all(in_e)
        _assert(any("NO_PAPER_FILE" in w for w in dg_e["warnings"]), f"边界 3 未产生 NO_PAPER_FILE 告警: {dg_e['warnings']}")
        print("[PASS] 边界 3（缺失论文文件诚实告警 NO_PAPER_FILE）")
        passed += 1

        # ---- 边界 4：跨平台字体探测 detect_cjk_and_latin_fonts ----
        finfo = detect_cjk_and_latin_fonts(force_refresh=True)
        _assert(bool(finfo.get("latin")) and bool(finfo.get("ea")) and bool(finfo.get("cs")), f"边界 4 字体探测字段缺失: {finfo}")
        print(f"[PASS] 边界 4（字体探测）: latin={finfo['latin']}, ea={finfo['ea']}, source={finfo['source']}")
        passed += 1

        # ---- 算法消融 1：保护切句 + BM25+TextRank+MMR(λ=0.7) vs 顺序截断前 N 句 ----
        trick_txt = (
            "Smith et al. (2024) evaluate e.g. voltage drift of 92.4% at p < 0.05 in Fig. 1. "
            "See Eq. (2) for details; i.e., latency dropped from 41.7 ms to 14.3 ms vs. baseline."
        )
        split_out = split_sentences_academic(trick_txt)
        _assert(len(split_out) == 2, f"保护切句误切缩写或小数: {split_out}")

        ab_in = root / "ab_in"
        ab_in.mkdir()
        redundant_md = """# Redundancy Test Paper
## 1. Introduction
Battery SOH estimation is important for grid storage safety and fleet management.
Battery SOH estimation is critical for grid storage safety and fleet operations.
Battery SOH estimation is vital for grid storage safety and fleet monitoring.
Existing dense transformers exceed edge memory and latency budgets during real-time inference.
## 2. Method
Our framework introduces sparse spectral gating with a lightweight retention controller.
Fig. 1: Overview schematic architecture diagram of the proposed sparse gating framework.
## 3. Experiments
Evaluated on three aging datasets at 25°C to 45°C under 5-fold cross-validation with batch size 1.
Baseline PatchTST and LSTM-Attn run with 100 warmup iterations on a single edge CPU.
## 4. Results
In our experiments we observe stable training convergence across all random seeds.
In our experiments we observe stable training behavior across all random seeds.
SASF achieves 92.4% accuracy with 14.3 ms latency (p < 0.001, R² = 0.96) vs baseline 86.1%.
Removing the spectral gate drops accuracy to 88.5%, isolating the ablation gain.
Fig. 2: Experimental accuracy comparison curve with error bars (±0.4%) across aging cycles.
Table 1: Benchmark evaluation summary with accuracy 92.4%, RMSE 1.82%, and latency 14.3 ms.
## 5. Limitations
Only tested on cylindrical NMC cells; prismatic and solid-state chemistries remain unevaluated.
Below -10°C extreme cold conditions may violate the spectral stationarity assumption.
## 6. Conclusion
SASF delivers 92.4% accuracy at 14.3 ms latency while scoping chemistry boundaries honestly.
"""
        (ab_in / "paper.md").write_text(redundant_md, encoding="utf-8")
        dg_ab = extract_all(ab_in)
        pool_ab = _collect_sentence_pool(dg_ab["paper"]["sections"])

        def _mean_pair_jaccard(items: list[dict]) -> float:
            if len(items) < 2:
                return 0.0
            vals = []
            for a_i in range(len(items)):
                for b_i in range(a_i + 1, len(items)):
                    sa, sb = set(tokenize_academic(items[a_i]["text"])), set(tokenize_academic(items[b_i]["text"]))
                    vals.append(len(sa & sb) / max(len(sa | sb), 1))
            return sum(vals) / len(vals)

        # 顺序截断基线：仅取前 4 句
        seq_pick = pool_ab[:4]
        mmr_pick, _ = select_claims_bm25_mmr(pool_ab, "result", dg_ab["paper"]["title"], 4, mmr_lambda=0.7, prefer_numbers=True)
        # 比较：覆盖关键角色数、提取数值数、句间 Jaccard 冗余度
        seq_nums = len({n for x in seq_pick for n in extract_quant_numbers(x["text"])})
        mmr_nums = len({n for x in mmr_pick for n in extract_quant_numbers(x["text"])})
        seq_red = _mean_pair_jaccard(seq_pick)
        mmr_red = _mean_pair_jaccard(mmr_pick)
        _assert(mmr_nums > seq_nums, f"消融 1 失败：BM25+MMR 数值覆盖未优于顺序截断 ({mmr_nums} vs {seq_nums})")
        _assert(mmr_red < seq_red, f"消融 1 失败：MMR 句间冗余度未低于顺序截断 ({mmr_red:.3f} vs {seq_red:.3f})")
        print(f"[PASS] 消融 1（BM25+TextRank+MMR vs 顺序截断）: quant_nums {mmr_nums} vs {seq_nums}, avg_jaccard {mmr_red:.3f} vs {seq_red:.3f}")
        passed += 1

        # ---- 算法消融 2：跨模态精确最大权二分匹配（schematic/experimental 100% 隔离且无错配）----
        draft_s = [
            {"role": "problem", "title": "Dense transformers fail under edge latency budgets", "bullets": ["Existing models degrade under noise"], "evidence_refs": [{"section": "Introduction", "page": 1}], "_raw_claim_blob": "background problem"},
            {"role": "method", "title": "Sparse spectral gating architecture pipeline", "bullets": ["Framework overview and retention controller"], "evidence_refs": [{"section": "Method", "page": 2}], "_raw_claim_blob": "Fig. 1 schematic diagram pipeline"},
            {"role": "result", "title": "SASF reaches 92.4% accuracy with error bars", "bullets": ["Fig. 2 experimental curve outperforms baseline"], "evidence_refs": [{"section": "Results", "page": 4}], "_raw_claim_blob": "Fig. 2 accuracy curve error bars"},
            {"role": "comparison", "title": "Table 1 benchmark summary and ablation", "bullets": ["RMSE 1.82% latency 14.3 ms"], "evidence_refs": [{"section": "Results", "page": 4}], "_raw_claim_blob": "Table 1 benchmark latency RMSE"},
        ]
        vis_cands = [
            {"id": "fig:2", "visual_type": "experimental", "caption": "Experimental accuracy curve with error bars (±0.4%)", "section": "Results", "page": 4, "context_snippets": ["accuracy comparison"]},
            {"id": "fig:1", "visual_type": "schematic", "caption": "Overview architecture schematic diagram of the framework pipeline", "section": "Method", "page": 2, "context_snippets": ["architecture pipeline"]},
            {"id": "table:1", "visual_type": "table", "caption": "Benchmark table RMSE 1.82% latency 14.3 ms", "section": "Results", "page": 4, "context_snippets": ["benchmark summary"]},
        ]
        # 即使把实验图排在前面也必须精确匹配到正确角色且绝不跨类误配
        matched = match_visuals_hungarian(draft_s, vis_cands, [])
        _assert(matched.get(1, {}).get("id") == "fig:1", f"消融 2：方法页未匹配 fig:1 示意图: {matched}")
        _assert(matched.get(2, {}).get("id") == "fig:2", f"消融 2：结果页未匹配 fig:2 实验图: {matched}")
        _assert(matched.get(3, {}).get("id") == "table:1", f"消融 2：对比页未匹配 table:1 实验表: {matched}")
        _assert(0 not in matched, f"消融 2：不应强行将实验图错配到 problem 页: {matched}")
        print(f"[PASS] 消融 2（精确匈牙利跨模态匹配）: 100% 角色隔离与图号精确匹配 { {k: v['id'] for k, v in matched.items()} }")
        passed += 1

        # ---- 算法消融 3：DP 均衡断行 vs 贪心断行 + 不可拆原子 + 二分字号 + DP 分页 ----
        sample_line = "SASF achieves 92.4% accuracy with latency 12.5 ms (p < 0.05) across three aging benchmarks shown in Fig. 2 under irregular charging."
        wrap_w, wrap_f = 260.0, 12.0
        dp_lines = dp_wrap_lines(sample_line, wrap_w, wrap_f)
        # 简易贪心断行基线
        greedy_lines: list[str] = []
        cur = ""
        for w in sample_line.split():
            cand = (cur + " " + w).strip()
            if cur and sum(wrap_f * (0.28 if c == " " else 0.54) for c in cand) > wrap_w:
                greedy_lines.append(cur)
                cur = w
            else:
                cur = cand
        if cur:
            greedy_lines.append(cur)
        dp_var = line_width_variance(dp_lines, wrap_f)
        gr_var = line_width_variance(greedy_lines, wrap_f)
        joined_check = "\n".join(dp_lines)
        _assert("12.5 ms" in joined_check and "p < 0.05" in joined_check and "Fig. 2" in joined_check, f"消融 3：科研原子被拆断: {dp_lines}")
        _assert(len(re.sub(r"\s+", "", dp_lines[-1])) > 10, f"消融 3：出现孤字尾行: {dp_lines}")
        _assert(dp_var < gr_var, f"消融 3：DP 行宽方差未严格优于贪心 ({dp_var} vs {gr_var})")
        bsz_ok, _, _ = solve_font_size_binary(sample_line, 260.0, 90.0, 16.0, 11.0)
        _assert(11.0 <= bsz_ok <= 16.0, f"消融 3：二分字号越界: {bsz_ok}")
        spans = dp_paginate_items([40.0, 42.0, 38.0, 41.0, 39.0], max_pages=3, page_capacity=120.0)
        _assert(all(ed - st >= 2 for st, ed in spans), f"消融 3：DP 分页产生单条孤页: {spans}")
        print(f"[PASS] 消融 3（DP 断行/二分字号/DP 分页）: var {dp_var:.1f} < greedy {gr_var:.1f}, atoms_intact=True, font={bsz_ok}pt, spans={spans}")
        passed += 1

        # ---- 算法消融 4：TF-IDF 备注差异化互补（低重叠 + 筛除复述 + 保留 Q&A 证据）----
        idf_ab = build_idf_map([x["text"] for x in pool_ab])
        sl_txt = "Result: SASF achieves 92.4% accuracy at 14.3 ms latency\nSASF achieves 92.4% accuracy with 14.3 ms latency (p < 0.001, R² = 0.96) vs baseline 86.1%."
        naive_copy_ov = compute_overlap_metrics(sl_txt, sl_txt, idf_map=idf_ab)
        comp_notes, comp_ov = build_complementary_notes(
            role="result", lang="en", page_num=4, total_pages=7,
            prev_role="experiment", next_role="limitation",
            slide_text=sl_txt, ref_display="Fig. 2", section_name="4. Results", source_page=4,
            candidate_sentences=pool_ab, visual_type="experimental", idf_map=idf_ab,
        )
        _assert(comp_ov["jaccard"] < 0.35 and comp_ov["tfidf_cosine"] < naive_copy_ov["tfidf_cosine"] * 0.5, f"消融 4：备注重叠过高: {comp_ov}")
        _assert("[Anticipated Q&A]" in comp_notes and ("NMC" in comp_notes or "88.5%" in comp_notes or "-10" in comp_notes), f"消融 4：备注未吸收真实 Q&A/消融证据: {comp_notes}")
        print(f"[PASS] 消融 4（TF-IDF 备注互补）: jaccard={comp_ov['jaccard']:.3f}, tfidf_cos={comp_ov['tfidf_cosine']:.3f} (vs copy 1.000), qa_grounded=True")
        passed += 1

        # ---- 真 python-pptx 实测（含 4:3 模板继承 + 图片 + 三线表 + KPI + 图表 + 备注 + 重开）----
        if tools["python_modules"]["pptx"]:
            from pptx import Presentation  # type: ignore

            tpl_43 = root / "tpl_43.pptx"
            _make_minimal_template_pptx(tpl_43, size_emu=(9144000, 6858000))  # 4:3
            img_p = root / "exp_fig.png"
            _make_minimal_png(img_p, 240, 120)
            out_pp = root / "native_pptx_out.pptx"
            spec_pp = {
                "case_id": "native-pptx-check",
                "paper_title": "中文与 English 混合标题实测",
                "language": "zh",
                "slides": [
                    {
                        "slide_number": 1, "role": "cover", "role_label": "学术汇报",
                        "title": "中文与 English 混合学术汇报", "subtitle": "测试作者 A, Author B",
                        "meta_line": "2025 | 受众: 评审 | 10 min", "bullets": [], "visual": None,
                        "evidence_refs": [{"source_file": "paper.pdf", "page": 1, "section": "Cover"}],
                        "speaker_notes": "[过渡] 开场说明核心主线与溯源。\n[讲解重点] 简要交代范围。\n[预判 Q&A] 后续详述边界。",
                    },
                    {
                        "slide_number": 2, "role": "result", "role_label": "关键结果",
                        "title": "结果：SASF 在 14.3 ms 达到 92.4% 准确率",
                        "kpi_cards": [
                            {"value": "92.4%", "label": "准确率"},
                            {"value": "14.3 ms", "label": "推理延迟"},
                            {"value": "p < 0.001", "label": "显著性"},
                        ],
                        "bullets": ["准确率显著优于基线 86.1%。", "延迟由 41.7 ms 降至 14.3 ms。"],
                        "visual": {
                            "ref_id": "fig:2", "display_label": "图 2", "visual_type": "experimental",
                            "caption": "实验对比曲线", "page": 4, "section": "实验结果", "image_path": str(img_p),
                        },
                        "evidence_refs": [{"source_file": "paper.pdf", "page": 4, "section": "实验结果", "fig_display": "图 2"}],
                        "speaker_notes": "[过渡] 展示核心量化证据。\n[讲解重点] 解读图 2 趋势。\n[预判 Q&A] 核对基线协议。",
                    },
                    {
                        "slide_number": 3, "role": "comparison", "role_label": "对比与消融",
                        "title": "对比：三线表汇总关键基准",
                        "bullets": ["表 1 验证各模块贡献。"],
                        "table_data": {
                            "headers": ["方法", "准确率", "RMSE", "延迟"],
                            "rows": [["LSTM-Attn", "84.2%", "2.91%", "26.5 ms"], ["SASF", "92.4%", "1.82%", "14.3 ms"]],
                            "caption": "Table 1 基准对比结果",
                        },
                        "evidence_refs": [{"source_file": "paper.pdf", "page": 5, "section": "对比", "fig_display": "表 1"}],
                        "speaker_notes": "[过渡] 表格汇总。\n[讲解重点] 对比误差与延迟权衡。\n[预判 Q&A] 说明统计口径。",
                    },
                    {
                        "slide_number": 4, "role": "result", "role_label": "关键结果",
                        "title": "图表：原生柱状图嵌入校验",
                        "bullets": ["原生可编辑图表数据与正文一致。"],
                        "chart_data": {
                            "title": "Accuracy (%)",
                            "categories": ["LSTM-Attn", "PatchTST", "SASF"],
                            "series": [{"name": "Accuracy", "values": [84.2, 86.1, 92.4]}],
                            "chart_type": "COLUMN_CLUSTERED",
                        },
                        "evidence_refs": [{"source_file": "paper.pdf", "page": 5, "section": "结果"}],
                        "speaker_notes": "[过渡] 补充柱状对比。\n[讲解重点] 图表可编辑。\n[预判 Q&A] 原始数据见表 1。",
                    },
                ],
            }
            info_pp = _try_write_pptx_python_pptx(spec_pp, out_pp, template_path=tpl_43)
            _assert(info_pp["backend"] == "python-pptx" and info_pp["template_inherited"], f"python-pptx 模板继承失败: {info_pp}")
            _assert(info_pp["slide_size_emu"]["cx"] == 9144000, f"4:3 模板 sldSz 未保留: {info_pp['slide_size_emu']}")
            _assert(info_pp["embedded_images"] == 1, "python-pptx 未嵌入图片")
            st_pp = _check_pptx_fonts_and_rpr_order(out_pp, require_ea=True)
            _assert(st_pp["tbl_count"] == 1, f"python-pptx 三线表缺失: {st_pp}")
            with zipfile.ZipFile(out_pp, "r") as zf:
                chart_parts = [n for n in zf.namelist() if n.startswith("ppt/charts/chart") and n.endswith(".xml")]
                _assert(len(chart_parts) == 1, "python-pptx 原生图表缺失")
                _assert("7C3AED" in zf.read("ppt/theme/theme1.xml").decode("utf-8"), "python-pptx 模板主题色丢失")
                for nm in zf.namelist():
                    if nm.endswith((".xml", ".rels")):
                        ET.fromstring(zf.read(nm))
            # 二次用 python-pptx 真实重新打开验证零报错
            reopen = Presentation(str(out_pp))
            _assert(len(reopen.slides) == 4, f"重开页数不对: {len(reopen.slides)}")
            _assert("解读图 2" in reopen.slides[1].notes_slide.notes_text_frame.text, "python-pptx 备注未正确写入")
            print(f"[PASS] 真 python-pptx 实测（4:3模板+图片+三线表+原生图表+备注+双字体XML顺序）: fonts={info_pp['fonts_used']}, runs={st_pp['runs_checked']}")
            passed += 1
        else:
            skipped.append("python-pptx（当前环境未安装）")

        # ---- 真 pypdf 实测（合成 3 页 PDF 页码/图号/数字提取 + 加密拦截）----
        if tools["python_modules"]["pypdf"]:
            pdf_p = root / "synth_paper.pdf"
            _make_synthetic_pdf(pdf_p, [
                ["Sparse-Adaptive Spectral Fusion for Edge SOH", "Authors: Alice Zhang, Bob Li", "Abstract: SASF achieves 92.4% accuracy at 14.3 ms latency."],
                ["2. Method", "Fig. 1: Overview architecture diagram of the SASF pipeline.", "Spectral gating compresses voltage cycles efficiently."],
                ["4. Results", "Table 1: Accuracy 92.4%, RMSE 1.82%, latency 14.3 ms, p < 0.001.", "Fig. 2: Experimental accuracy comparison curve vs baseline 86.1%."],
            ])
            # 强制只启用 pypdf 分支验证真实代码路径
            pypdf_only_tools = {
                "python_modules": {k: (k == "pypdf") for k in tools["python_modules"]},
                "cli_commands": {k: "" for k in tools["cli_commands"]},
                "has_pdf_text_tool": True,
                "has_pdf_render_tool": False,
                "has_office_renderer": False,
                "has_ocr_tool": False,
            }
            pages, mode, warns = extract_pdf_pages(pdf_p, pypdf_only_tools)
            _assert(mode == "pypdf" and len(pages) == 3, f"pypdf 读取页数异常: mode={mode}, pages={len(pages)}, warns={warns}")
            _assert("92.4%" in pages[0]["text"] and "Fig. 1" in pages[1]["text"] and "Table 1" in pages[2]["text"], f"pypdf 提取文本缺失: {pages}")

            # 通过完整 extract_all 管道验证 PDF Digest 生成
            pdf_in = root / "pdf_in"
            pdf_in.mkdir()
            shutil.copy(pdf_p, pdf_in / "paper.pdf")
            dg_pdf = extract_all(pdf_in)
            known_refs = set(dg_pdf["paper"]["known_ref_ids"])
            _assert({"fig:1", "fig:2", "table:1"}.issubset(known_refs), f"PDF 图表引用提取不全: {known_refs}")

            # 模拟加密 PDF 拦截（decrypt("") 返回 0）
            class _FakeEncryptedReader:
                is_encrypted = True
                def __init__(self, _p: str) -> None:
                    pass
                def decrypt(self, _pw: str) -> int:
                    return 0

            import pypdf  # type: ignore
            with mock.patch.object(pypdf, "PdfReader", _FakeEncryptedReader):
                epages, emode, ewarns = extract_pdf_pages(pdf_p, pypdf_only_tools)
            _assert(epages == [] and emode == "encrypted" and any("ENCRYPTED_PDF" in w for w in ewarns), f"加密 PDF 未拦截: {emode}, {ewarns}")
            print(f"[PASS] 真 pypdf 实测（3页合成PDF+图号/数值提取+加密拦截）: refs={sorted(known_refs)}")
            passed += 1
        else:
            skipped.append("pypdf（当前环境未安装）")

        # ---- 真 PIL slides_overview.png 合成与异常检测实测 ----
        if tools["python_modules"]["PIL"]:
            from PIL import Image, ImageDraw  # type: ignore

            pv_dir = root / "pv_test"
            pv_dir.mkdir()
            p_paths: list[str] = []
            # 2 张正常丰富页
            for i in (1, 2):
                im = Image.new("RGB", (640, 360), (255, 255, 255))
                d = ImageDraw.Draw(im)
                d.rectangle([0, 0, 640, 24], fill=(27, 54, 93))
                d.rectangle([40, 60, 320, 280], fill=(244, 246, 249), outline=(14, 124, 123), width=3)
                d.rectangle([360, 60, 600, 280], fill=(14, 124, 123))
                p = pv_dir / f"slide-0{i}.png"
                im.save(p)
                p_paths.append(str(p))
            # 1 张异常纯白空白页
            p_blank = pv_dir / "slide-03.png"
            Image.new("RGB", (640, 360), (255, 255, 255)).save(p_blank)
            p_paths.append(str(p_blank))
            # 1 张异常低对比灰页
            im_low = Image.new("RGB", (640, 360), (235, 235, 235))
            ImageDraw.Draw(im_low).rectangle([60, 60, 300, 260], fill=(220, 220, 220))
            p_low = pv_dir / "slide-04.png"
            im_low.save(p_low)
            p_paths.append(str(p_low))

            va = analyze_pngs_and_build_overview(p_paths, pv_dir, deck_title="SelfTest Overview")
            _assert(va["visual_audit_status"] == "checked", f"PIL 审计失败: {va}")
            _assert(Path(va["overview_png_path"]).exists() and Path(va["overview_png_path"]).name == "slides_overview.png", "slides_overview.png 未生成")
            _assert(3 in va["blank_or_solid_slides"], f"未检出空白页 3: {va}")
            _assert(4 in va["low_contrast_slides"], f"未检出低对比页 4: {va}")
            with Image.open(va["overview_png_path"]) as ov_im:
                _assert(ov_im.size[0] >= 800 and ov_im.size[1] >= 400, f"overview 尺寸异常: {ov_im.size}")
            print(f"[PASS] 真 PIL 实测（slides_overview.png 合成 + 空白/低对比检测）: blank={va['blank_or_solid_slides']}, low_c={va['low_contrast_slides']}")
            passed += 1
        else:
            skipped.append("PIL（当前环境未安装）")

    print(f"\nSUMMARY: {passed} PASSED, {len(skipped)} SKIPPED" + (f" ({', '.join(skipped)})" if skipped else ""))


if __name__ == "__main__":
    run_all_tests()
