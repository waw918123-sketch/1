#!/usr/bin/env python3
"""paper-to-academic-ppt 离线端到端与负向篡改拦截自测脚本。

全程在系统临时目录（tempfile.TemporaryDirectory）运行，绝不污染 submission/ 目录。
覆盖：
- 正例 1：无模板 --auto 全链路（extract -> plan -> build -> render -> verify）
- 正例 2：最小 .pptx 模板继承 + 合成 PNG 位图等比嵌入 --auto 全链路
- 负向 A：捏造论文不存在的 Fig. 9
- 负向 B：篡改页面定量数字 92.4% -> 95.0%
- 负向 C：演讲备注直接复制粘贴页内文字
- 负向 D：删除某页 evidence_map 映射
- 负向 E：超出 max_slides 页数上限
- 负向 F：损坏 .pptx 包内 XML 结构
"""

from __future__ import annotations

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

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from build_deck import _write_pptx_from_scratch_stdlib, run_auto_pipeline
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


def _make_minimal_png(path: Path, width: int = 160, height: int = 100) -> None:
    """用纯标准库生成合法最小 PNG（避免依赖 matplotlib）。"""
    raw_rows = b"".join(b"\x00" + (b"\x0e\x7c\x7b" * width) for _ in range(height))

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw_rows)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def _make_minimal_template_pptx(path: Path) -> None:
    """生成一个含自定义主题色与示例页的最小合法 .pptx 模板。"""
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
    # 修改模板 theme1.xml 中的 accent1 为独特紫红色 7C3AED 以便验证继承！
    with zipfile.ZipFile(path, "r") as zin:
        items = {n: zin.read(n) for n in zin.namelist()}
    t = items["ppt/theme/theme1.xml"].decode("utf-8")
    t = t.replace('<a:accent1><a:srgbClr val="1B365D"/></a:accent1>', '<a:accent1><a:srgbClr val="7C3AED"/></a:accent1>')
    items["ppt/theme/theme1.xml"] = t.encode("utf-8")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in items.items():
            zout.writestr(k, v)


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


def run_all_tests() -> None:
    with tempfile.TemporaryDirectory(prefix="ppt_skill_selftest_") as td:
        root = Path(td)

        # ---- 正例 1：无模板 --auto 端到端全链路 ----
        in1 = root / "case1_in"
        work1 = root / "case1_work"
        out1 = root / "case1_out"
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
        print(f"[PASS] 正例 1（无模板 --auto）: slides={v1['slide_count']}, render={rr1['render_status']}, warnings={v1['warning_count']}")

        # ---- 正例 2：模板继承 + 合成 PNG 位图嵌入 ----
        in2 = root / "case2_in"
        work2 = root / "case2_work"
        out2 = root / "case2_out"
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
        print(f"[PASS] 正例 2（模板继承+PNG嵌入）: backend={m2['backend']}, embedded={m2['embedded_images']}, theme_kept=True")

        digest1 = work1 / "paper_digest.json"
        cj1 = in1 / "case.json"

        # ---- 负向 A：捏造不存在的 Fig. 9 ----
        neg_a = root / "neg_a"
        _copy_case_outputs(out1, neg_a)
        ev_a = json.loads((neg_a / "evidence_map.json").read_text(encoding="utf-8"))
        ev_a["rows"][1]["fig_or_table_id"] = "fig:9"
        (neg_a / "evidence_map.json").write_text(json.dumps(ev_a, indent=2), encoding="utf-8")
        rep_a = verify_all(neg_a, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_a["overall_passed"], "负向 A（捏造 Fig. 9）应被拦截")
        _assert(any(e.startswith("[evidence_ref_ids_exist]") for e in rep_a["errors"]), f"负向 A 未命中图号检查: {rep_a['errors']}")
        print("[PASS] 负向 A 拦截（捏造 Fig. 9）")

        # ---- 负向 B：篡改页面定量数字 92.4% -> 95.0% ----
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
        _assert(not rep_b["overall_passed"], "负向 B（数字篡改 92.4%->95.0%）应被拦截")
        _assert(any(e.startswith("[numeric_fidelity]") for e in rep_b["errors"]), f"负向 B 未命中数值检查: {rep_b['errors']}")
        print("[PASS] 负向 B 拦截（数字篡改 92.4% → 95.0%）")

        # ---- 负向 C：演讲备注直接复制粘贴页内文字 ----
        neg_c = root / "neg_c"
        _copy_case_outputs(out1, neg_c)
        pptx_c = neg_c / "presentation.pptx"
        with zipfile.ZipFile(pptx_c, "r") as zf:
            s2_xml = zf.read("ppt/slides/slide2.xml").decode("utf-8")
            n2_xml = zf.read("ppt/notesSlides/notesSlide2.xml").decode("utf-8")
        # 抽提 slide2 所有正文 <a:t> 替换进 notesSlide2 的正文 <a:t>
        s2_root = ET.fromstring(s2_xml.encode("utf-8"))
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main", "p": "http://schemas.openxmlformats.org/presentationml/2006/main"}
        s2_lines = []
        for sp in s2_root.findall(".//p:sp", ns):
            c_nv = sp.find("p:nvSpPr/p:cNvPr", ns)
            if c_nv is not None and c_nv.attrib.get("name") in ("SlideNumber", "EvidenceFooter", "RoleBadge"):
                continue
            tx = sp.find("p:txBody", ns)
            if tx is not None:
                for t in tx.findall(".//a:t", ns):
                    if t.text:
                        s2_lines.append(t.text)
        copied_blob = " ".join(s2_lines)
        n2_mod = re.sub(
            r'(<p:ph type="body" idx="1"/>.*?</p:spPr><p:txBody><a:bodyPr/><a:lstStyle/>).*?(</p:txBody>)',
            lambda m: m.group(1) + f'<a:p><a:r><a:rPr lang="en-US" sz="1200"/><a:t>{copied_blob}</a:t></a:r></a:p>' + m.group(2),
            n2_xml,
            count=1,
            flags=re.S,
        )
        _rewrite_zip_entry(pptx_c, "ppt/notesSlides/notesSlide2.xml", n2_mod.encode("utf-8"))
        rep_c = verify_all(neg_c, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_c["overall_passed"], "负向 C（备注照抄页面）应被拦截")
        _assert(any(e.startswith("[notes_deduplication]") for e in rep_c["errors"]), f"负向 C 未命中备注去重: {rep_c['errors']}")
        print("[PASS] 负向 C 拦截（演讲备注照抄页内文字）")

        # ---- 负向 D：删除某页 evidence_map 映射 ----
        neg_d = root / "neg_d"
        _copy_case_outputs(out1, neg_d)
        ev_d = json.loads((neg_d / "evidence_map.json").read_text(encoding="utf-8"))
        ev_d["rows"] = [r for r in ev_d["rows"] if int(r["slide_number"]) != 3]
        (neg_d / "evidence_map.json").write_text(json.dumps(ev_d, indent=2), encoding="utf-8")
        rep_d = verify_all(neg_d, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_d["overall_passed"], "负向 D（缺失第 3 页证据映射）应被拦截")
        _assert(any(e.startswith("[evidence_map_coverage]") for e in rep_d["errors"]), f"负向 D 未命中覆盖检查: {rep_d['errors']}")
        print("[PASS] 负向 D 拦截（删除第 3 页 evidence_map 映射）")

        # ---- 负向 E：超出 max_slides 页数上限 ----
        neg_e = root / "neg_e"
        _copy_case_outputs(out1, neg_e)
        rep_e = verify_all(neg_e, digest_path=digest1, case_json_path=cj1, input_dir=in1, max_slides_override=3)
        _assert(not rep_e["overall_passed"], "负向 E（超出页数上限）应被拦截")
        _assert(any(e.startswith("[slide_count_limit]") for e in rep_e["errors"]), f"负向 E 未命中页数上限: {rep_e['errors']}")
        print("[PASS] 负向 E 拦截（超出 max_slides 页数上限）")

        # ---- 负向 F：损坏 .pptx 包内 XML ----
        neg_f = root / "neg_f"
        _copy_case_outputs(out1, neg_f)
        _rewrite_zip_entry(neg_f / "presentation.pptx", "ppt/slides/slide1.xml", b"<p:sld><broken")
        rep_f = verify_all(neg_f, digest_path=digest1, case_json_path=cj1, input_dir=in1)
        _assert(not rep_f["overall_passed"], "负向 F（损坏 XML）应被拦截")
        _assert(any(e.startswith("[pptx_xml_well_formed]") for e in rep_f["errors"]), f"负向 F 未命中 XML 合法性: {rep_f['errors']}")
        print("[PASS] 负向 F 拦截（损坏 .pptx XML 结构）")

    print("\nALL 8 SELF-TESTS PASSED (2 positive + 6 negative tamper interceptions).")


if __name__ == "__main__":
    run_all_tests()
