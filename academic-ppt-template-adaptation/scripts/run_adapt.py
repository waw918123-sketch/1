#!/usr/bin/env python3
"""一站式学术 PPT 模板与格式适配入口（支持 --auto，零硬编码输入文件名）。"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from adapt_deck import (  # noqa: E402
    adapt_deck,
    extract_content_from_pdf_or_txt,
    extract_content_from_pptx,
    load_content_json,
    load_content_markdown,
)
from audit_consistency import audit_deck, render_deviation_markdown  # noqa: E402
from inspect_template import inspect_template  # noqa: E402
from render_verify import render_and_verify  # noqa: E402
from template_common import (  # noqa: E402
    NS,
    REL_TYPE_NOTES,
    extract_placeholder_meta,
    init_result_skeleton,
    is_boilerplate_text,
    list_slides_in_order,
    parse_rels,
    read_json,
    read_text_safe,
    read_xml_part,
    sha256_file,
    update_result_json,
    write_json,
)
from verify_adaptation import verify_adaptation  # noqa: E402

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg"}
TEMPLATE_NAME_RE = re.compile(r"(template|tpl|master|theme|brand|style|format|layout|模板|母版|版式|样式|规范|格式)", re.I)
DRAFT_NAME_RE = re.compile(r"(draft|source|src|old|raw|paper|slides|deck|talk|report|manuscript|草稿|初稿|原稿|旧版|论文|汇报|演讲|材料)", re.I)
LOCKED_SLIDES_TASK_RE = re.compile(
    r"(?:固定\s*\d+\s*页|页数固定|锁定页数|严禁增减页|不得增删页|严格\s*\d+\s*页|"
    r"fixed\s+(?:slide\s+count|\d+\s+slides)|exact(?:ly)?\s+\d+\s+slides|locked\s+slide\s+count)",
    re.I,
)


def _scan_input_dir(input_dir: Path) -> Dict[str, Any]:
    """递归扫描 input_dir，跳过临时/锁文件并记录全部文件 SHA-256。"""
    files_rec: List[Dict[str, Any]] = []
    buckets: Dict[str, List[Path]] = {
        "pptx": [], "pdf": [], "md": [], "txt": [], "json": [], "images": [], "other": [],
    }
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        if p.name.startswith("~$") or p.name.startswith(".") or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(input_dir).as_posix()
        files_rec.append({"rel_path": rel, "name": p.name, "size": p.stat().st_size, "sha256": sha256_file(p)})
        ext = p.suffix.lower()
        if ext == ".pptx":
            buckets["pptx"].append(p)
        elif ext == ".pdf":
            buckets["pdf"].append(p)
        elif ext in (".md", ".markdown"):
            buckets["md"].append(p)
        elif ext == ".txt":
            buckets["txt"].append(p)
        elif ext == ".json":
            buckets["json"].append(p)
        elif ext in IMAGE_EXTS:
            buckets["images"].append(p)
        else:
            buckets["other"].append(p)
    return {"input_dir": str(input_dir.resolve()), "files": files_rec, "buckets": buckets}


def _score_pptx_role(pptx_path: Path) -> Dict[str, Any]:
    """启发式评分区分目标模板 .pptx（正分高）与源草稿 .pptx（负分/低分）。"""
    score = 0.0
    reasons: List[str] = []
    stem = pptx_path.stem
    if TEMPLATE_NAME_RE.search(stem):
        score += 6.0
        reasons.append("filename_matches_template(+6)")
    if DRAFT_NAME_RE.search(stem):
        score -= 5.0
        reasons.append("filename_matches_draft(-5)")

    p_ns = NS["p"]
    layout_count = 0
    ph_types: set[str] = set()
    slide_count = 0
    non_bp_chars = 0
    bp_hits = 0
    notes_slides = 0
    content_pics = 0

    try:
        with zipfile.ZipFile(pptx_path, "r") as zf:
            names = zf.namelist()
            layout_count = sum(1 for n in names if n.startswith("ppt/slideLayouts/") and n.endswith(".xml") and "/_rels/" not in n)
            for n in names:
                if n.startswith("ppt/slideLayouts/") and n.endswith(".xml") and "/_rels/" not in n:
                    lr = read_xml_part(zf, n)
                    if lr is not None:
                        for sp in lr.findall(f".//{{{p_ns}}}sp"):
                            m = extract_placeholder_meta(sp)
                            if m["is_ph"]:
                                ph_types.add(m["ph_type"])
            ordered = list_slides_in_order(zf)
            slide_count = len(ordered)
            for item in ordered:
                sr = read_xml_part(zf, item["part"]) if item["exists"] else None
                if sr is None:
                    continue
                for sp in sr.findall(f".//{{{p_ns}}}sp"):
                    m = extract_placeholder_meta(sp)
                    txt = m["text"]
                    if not txt:
                        continue
                    if is_boilerplate_text(txt):
                        bp_hits += 1
                    elif m["ph_type"] not in ("ftr", "sldNum", "dt"):
                        non_bp_chars += len(txt)
                content_pics += len(sr.findall(f".//{{{p_ns}}}pic"))
                for rel in parse_rels(zf, item["part"]):
                    if rel["type"] == REL_TYPE_NOTES and not rel["external"]:
                        nr = read_xml_part(zf, rel["resolved"])
                        if nr is not None:
                            nt = " ".join(
                                extract_placeholder_meta(sp)["text"]
                                for sp in nr.findall(f".//{{{p_ns}}}sp")
                                if extract_placeholder_meta(sp)["ph_type"] == "body"
                            ).strip()
                            if nt and not is_boilerplate_text(nt):
                                notes_slides += 1
                        break
    except Exception as exc:
        reasons.append(f"inspect_error({exc})")

    score += min(4.0, layout_count * 0.5)
    score += min(2.0, len(ph_types) * 0.3)
    if bp_hits > 0:
        score += 3.0
        reasons.append(f"has_boilerplate_prompts={bp_hits}(+3)")
    if slide_count <= 2:
        score += 4.0
        reasons.append(f"few_slides={slide_count}(+4)")
    elif slide_count >= 5:
        score -= 2.0
        reasons.append(f"many_slides={slide_count}(-2)")

    avg_chars = non_bp_chars / max(1, slide_count) if slide_count > 0 else 0.0
    if slide_count == 0 or avg_chars < 120:
        score += 3.0
        reasons.append(f"low_body_chars={avg_chars:.0f}(+3)")
    elif avg_chars > 320:
        score -= 3.0
        reasons.append(f"high_body_chars={avg_chars:.0f}(-3)")

    if notes_slides >= 2:
        score -= 2.0
        reasons.append(f"has_notes={notes_slides}(-2)")
    if content_pics >= 2:
        score -= 1.5
        reasons.append(f"has_content_pics={content_pics}(-1.5)")

    return {
        "path": str(pptx_path),
        "name": pptx_path.name,
        "template_score": round(score, 2),
        "layout_count": layout_count,
        "slide_count": slide_count,
        "avg_non_bp_chars": round(avg_chars, 1),
        "bp_hits": bp_hits,
        "notes_slides": notes_slides,
        "content_pics": content_pics,
        "reasons": reasons,
    }


def _select_pptx_roles(
    pptx_files: List[Path],
    override_tpl: Optional[Path] = None,
    override_src: Optional[Path] = None,
) -> Tuple[Optional[Path], Optional[Path], List[Dict[str, Any]]]:
    scores = [_score_pptx_role(p) for p in pptx_files]
    if override_tpl is not None:
        tpl = override_tpl
        if override_src is not None:
            return tpl, override_src, scores
        rem = [p for p in pptx_files if p.resolve() != tpl.resolve()]
        if rem:
            rem_scores = sorted(
                [s for s in scores if Path(s["path"]).resolve() != tpl.resolve()],
                key=lambda s: (s["template_score"], -s["slide_count"], -s["avg_non_bp_chars"]),
            )
            return tpl, Path(rem_scores[0]["path"]), scores
        return tpl, None, scores

    if not pptx_files:
        return None, override_src, scores
    if len(pptx_files) == 1:
        return pptx_files[0], override_src, scores

    ranked = sorted(scores, key=lambda s: (-s["template_score"], s["slide_count"], -s["layout_count"]))
    tpl = Path(ranked[0]["path"])
    if override_src is not None:
        return tpl, override_src, scores
    rem = sorted(ranked[1:], key=lambda s: (s["template_score"], -s["slide_count"], -s["avg_non_bp_chars"]))
    src = Path(rem[0]["path"])
    return tpl, src, scores


def _detect_case_and_lock(
    buckets: Dict[str, List[Path]], override_case: Optional[Path]
) -> Tuple[Optional[Path], Optional[Path], bool, Optional[str], Optional[str]]:
    """自动识别 case.json、task.md、锁页数约束与推荐页脚。"""
    case_path = override_case
    if case_path is None:
        for jp in buckets["json"]:
            if jp.name.lower() == "case.json":
                case_path = jp
                break
        if case_path is None:
            for jp in buckets["json"]:
                try:
                    d = read_json(jp)
                    if isinstance(d, dict) and ("case_id" in d or "output_contract" in d):
                        case_path = jp
                        break
                except Exception:
                    continue

    task_md = next((m for m in buckets["md"] if m.name.lower() == "task.md"), None)
    lock_slides = False
    lock_reason: Optional[str] = None
    footer_hint: Optional[str] = None

    if case_path and case_path.is_file():
        try:
            cd = read_json(case_path)
            if isinstance(cd, dict):
                cons = cd.get("constraints") if isinstance(cd.get("constraints"), dict) else {}
                for container in (cd, cons):
                    for key in ("fixed_slide_count", "exact_slides", "slide_count_locked", "locked_slide_count"):
                        val = container.get(key)
                        if val is True or (isinstance(val, int) and val > 0):
                            lock_slides = True
                            lock_reason = f"case.json:{key}={val}"
                            break
                    if not lock_slides and isinstance(container.get("slide_count"), int) and container["slide_count"] > 0:
                        lock_slides = True
                        lock_reason = f"case.json:slide_count={container['slide_count']}"
                    if not lock_slides and isinstance(container.get("max_slides"), int) and container["max_slides"] > 0:
                        lock_slides = True
                        lock_reason = f"case.json:max_slides={container['max_slides']}"
                meta = cd.get("metadata") if isinstance(cd.get("metadata"), dict) else {}
                footer_hint = meta.get("footer_text") or cd.get("footer_text") or cd.get("title") or cd.get("case_id")
        except Exception:
            pass

    if not lock_slides and task_md and task_md.is_file():
        txt, _ = read_text_safe(task_md)
        m = LOCKED_SLIDES_TASK_RE.search(txt)
        if m:
            lock_slides = True
            lock_reason = f"task.md:{m.group(0)}"

    return case_path, task_md, lock_slides, lock_reason, (str(footer_hint).strip() if footer_hint else None)


def _find_content_json(json_files: List[Path], case_path: Optional[Path]) -> Optional[Path]:
    for jp in json_files:
        if case_path and jp.resolve() == case_path.resolve():
            continue
        try:
            d = read_json(jp)
            if isinstance(d, dict) and isinstance(d.get("slides"), list) and d["slides"]:
                return jp
        except Exception:
            continue
    return None


def _fill_contract_slots(res_path: Path, case_path: Optional[Path], updates: Dict[str, Any]) -> None:
    """按实际输出更新 result.json，并安全补齐未填的常见合同键（绝不覆写已有值）。"""
    cur = read_json(res_path) if res_path.is_file() else {}
    if not isinstance(cur, dict):
        cur = {}
    merged = dict(updates)
    # 针对常见合同键做安全映射（仅当原值为 None / 空时填入）
    alias_map = {
        "deck_file": updates.get("_deck_name"),
        "pptx_file": updates.get("_deck_name"),
        "output_pptx": updates.get("_deck_name"),
        "evidence_map": updates.get("_evidence_map"),
        "deviation_summary": updates.get("_dev_summary"),
        "render_status": updates.get("_render_status"),
        "verification_status": updates.get("_ver_status"),
    }
    for k, val in alias_map.items():
        if k in cur and cur[k] in (None, [], {}) and val is not None:
            merged[k] = val
    for priv in list(merged.keys()):
        if priv.startswith("_"):
            merged.pop(priv)
    update_result_json(res_path, merged, case_json_path=case_path)


def run_auto(args: argparse.Namespace) -> int:
    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    out_dir = Path(args.out_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not input_dir.is_dir():
        print(f"[run_adapt] error: input-dir 不存在: {input_dir}", file=sys.stderr)
        return 2

    scan = _scan_input_dir(input_dir)
    buckets = scan["buckets"]
    case_path, task_md, auto_lock, lock_reason, footer_hint = _detect_case_and_lock(
        buckets, Path(args.case_json) if args.case_json else None
    )

    # 立刻落盘诚实 partial result.json（保留原始 case_id 和全部 output_contract 键）
    res_path = out_dir / "result.json"
    init_result_skeleton(case_path, res_path, status="partial")

    tpl_path, src_pptx, pptx_scores = _select_pptx_roles(
        buckets["pptx"],
        override_tpl=Path(args.template) if args.template else None,
        override_src=Path(args.source_pptx) if args.source_pptx else None,
    )

    input_manifest = {
        "input_dir": scan["input_dir"],
        "file_count": len(scan["files"]),
        "files": scan["files"],
        "detected_case_json": case_path.name if case_path else None,
        "detected_task_md": task_md.name if task_md else None,
        "detected_template_pptx": tpl_path.relative_to(input_dir).as_posix() if (tpl_path and tpl_path.is_relative_to(input_dir)) else (str(tpl_path) if tpl_path else None),
        "detected_source_pptx": src_pptx.relative_to(input_dir).as_posix() if (src_pptx and src_pptx.is_relative_to(input_dir)) else (str(src_pptx) if src_pptx else None),
        "pptx_role_scores": pptx_scores,
        "auto_no_split": auto_lock,
        "auto_no_split_reason": lock_reason,
    }
    input_manifest_path = work_dir / "input_manifest.json"
    write_json(input_manifest_path, input_manifest)

    if tpl_path is None or not tpl_path.is_file():
        update_result_json(
            res_path,
            {
                "status": "partial",
                "uncertainty": ["输入目录未发现可用目标 .pptx 模板，已保留诚实 partial result.json，请通过 --template 显式指定模板。"],
                "sources": [f["rel_path"] for f in scan["files"]],
            },
            case_json_path=case_path,
        )
        print("[run_adapt] error: 未找到目标 .pptx 模板", file=sys.stderr)
        return 1

    # Step 1: 深度探测模板
    profile = inspect_template(tpl_path)
    write_json(work_dir / "template_profile.json", profile)

    # Step 2: 确定内容源（支持显式 --content / 输入 JSON / 源草稿 .pptx / MD / PDF / TXT）
    content_data: Optional[Dict[str, Any]] = None
    content_source_desc = ""
    source_paths: List[Path] = []
    warnings_note: List[str] = []

    if args.content:
        cp = Path(args.content)
        source_paths.append(cp)
        content_data = load_content_markdown(cp) if cp.suffix.lower() in (".md", ".markdown") else load_content_json(cp)
        content_source_desc = f"explicit:{cp.name}"
    else:
        c_json = _find_content_json(buckets["json"], case_path)
        if c_json is not None:
            source_paths.append(c_json)
            content_data = load_content_json(c_json)
            content_source_desc = f"json:{c_json.name}"
        elif src_pptx is not None and src_pptx.is_file():
            source_paths.append(src_pptx)
            content_data = extract_content_from_pptx(src_pptx, work_dir / "extracted_media")
            content_source_desc = f"source_pptx:{src_pptx.name}"
            if buckets["pdf"] or [m for m in buckets["md"] if m.name.lower() != "task.md"]:
                warnings_note.append("同时发现论文 PDF/MD 补充材料，建议 Agent 结合原文逐页校对与补齐证据映射。")
        else:
            paper_mds = [m for m in buckets["md"] if m.name.lower() not in ("task.md", "readme.md")]
            if not paper_mds:
                paper_mds = [m for m in buckets["md"] if m.name.lower() != "task.md"]
            if paper_mds:
                mp = paper_mds[0]
                source_paths.append(mp)
                content_data = load_content_markdown(mp)
                content_source_desc = f"markdown:{mp.name}"
            elif buckets["pdf"]:
                pp = buckets["pdf"][0]
                source_paths.append(pp)
                content_data, pdf_warn = extract_content_from_pdf_or_txt(pp, asset_images=buckets["images"], max_slides=args.max_slides)
                content_source_desc = f"pdf:{pp.name}"
                if pdf_warn:
                    warnings_note.append(pdf_warn)
            elif buckets["txt"]:
                tp = buckets["txt"][0]
                source_paths.append(tp)
                content_data, _ = extract_content_from_pdf_or_txt(tp, asset_images=buckets["images"], max_slides=args.max_slides)
                content_source_desc = f"txt:{tp.name}"

    if not content_data or not content_data.get("slides"):
        update_result_json(
            res_path,
            {
                "status": "partial",
                "sources": [f["rel_path"] for f in scan["files"]],
                "uncertainty": warnings_note + ["未能从输入目录自动提取可用幻灯片内容，请先构建 content_mapping.json 后重传 --content。"],
            },
            case_json_path=case_path,
        )
        print("[run_adapt] error: 未提取到可用幻灯片内容", file=sys.stderr)
        return 1

    if args.footer_text:
        content_data.setdefault("metadata", {})["footer_text"] = args.footer_text
    elif footer_hint and not (content_data.get("metadata") or {}).get("footer_text"):
        content_data.setdefault("metadata", {})["footer_text"] = footer_hint

    # 持久化自动解析的内容映射，便于后续定向精修
    auto_content_path = work_dir / "content_mapping_auto.json"
    write_json(auto_content_path, content_data)

    allow_split = not (args.no_split or auto_lock)
    out_pptx = out_dir / "adapted_deck.pptx"
    manifest = adapt_deck(
        template_path=tpl_path,
        content_data=content_data,
        out_pptx=out_pptx,
        profile=profile,
        engine=args.engine,
        allow_split=allow_split,
        case_json_path=case_path,
        source_paths=source_paths,
    )
    manifest["content_source"] = content_source_desc
    manifest["auto_no_split_applied"] = bool(auto_lock and not args.no_split)
    manifest["auto_no_split_reason"] = lock_reason
    manifest_path = out_dir / "adaptation_manifest.json"
    write_json(manifest_path, manifest)

    # Step 3: 全册逐页一致性量化审计
    dev_rep = audit_deck(out_pptx, template_path=tpl_path, manifest=manifest)
    dev_json_path = out_dir / "deviation_report.json"
    dev_md_path = out_dir / "deviation_report.md"
    write_json(dev_json_path, dev_rep)
    dev_md_path.write_text(render_deviation_markdown(dev_rep, manifest=manifest), encoding="utf-8")

    # Step 4: 导出渲染核验（含 slides_overview.png 或诚实 SVG 回退）
    ren_rep = render_and_verify(out_pptx, out_dir, manifest=manifest)
    ren_path = out_dir / "render_report.json"
    write_json(ren_path, ren_rep)

    # 汇总不确定性与修改记录
    uncertainty: List[str] = list(warnings_note)
    if manifest.get("font_substitutions"):
        uncertainty.append(
            "字体替代映射：" + "; ".join(f"{s['slot']}:{s['from']}->{s['to']}({s['reason']})" for s in manifest["font_substitutions"])
        )
    if not ren_rep.get("real_pdf_png_rendered"):
        uncertainty.append(ren_rep.get("note") or "未完成真实 LibreOffice PDF/PNG 渲染。")
    if ren_rep.get("font_substitution_warnings"):
        uncertainty.append(f"PDF 字体核验发出 {len(ren_rep['font_substitution_warnings'])} 条替换/未嵌入告警，详见 render_report.json。")
    if dev_rep["summary"]["warnings"] > 0:
        uncertainty.append(f"全册审计存在 {dev_rep['summary']['warnings']} 条警告（详见 deviation_report.md）。")

    evidence_map = [
        {"slide": s["slide_num"], "title": s["title"], "source_ref": s["source_ref"], "evidence_ids": s["evidence_ids"]}
        for s in manifest["slides"]
    ]
    change_records = [
        {
            "engine": manifest["engine_used"],
            "template": tpl_path.name,
            "content_source": content_source_desc,
            "slide_count": manifest["slide_count"],
            "allow_split": allow_split,
            "deviations_count": len(manifest["adaptation_deviations"]),
        }
    ]

    # Step 5: 独立终检（含全部输入 SHA-256 不可变性）
    prelim_status = "completed" if dev_rep["summary"]["status"] == "pass" else "partial"
    _fill_contract_slots(
        res_path,
        case_path,
        {
            "status": prelim_status,
            "sources": [f["rel_path"] for f in scan["files"]],
            "uncertainty": uncertainty,
            "change_records": change_records,
            "_deck_name": out_pptx.name,
            "_evidence_map": evidence_map,
            "_dev_summary": dev_rep["summary"],
            "_render_status": ren_rep["render_status"],
            "_ver_status": "pending",
        },
    )

    ver = verify_adaptation(
        pptx_path=out_pptx,
        template_path=tpl_path,
        manifest_path=manifest_path,
        deviation_path=dev_json_path,
        render_report_path=ren_path,
        case_json_path=case_path,
        result_json_path=res_path,
        input_manifest_path=input_manifest_path,
    )
    ver_path = out_dir / "verification_report.json"
    write_json(ver_path, ver)

    final_status = "completed" if ver["overall_status"] == "pass" else "partial"
    _fill_contract_slots(
        res_path,
        case_path,
        {
            "status": final_status,
            "sources": [f["rel_path"] for f in scan["files"]],
            "uncertainty": uncertainty,
            "change_records": change_records,
            "_deck_name": out_pptx.name,
            "_evidence_map": evidence_map,
            "_dev_summary": dev_rep["summary"],
            "_render_status": ren_rep["render_status"],
            "_ver_status": ver["overall_status"],
        },
    )

    print(
        f"[run_adapt] {ver['overall_status']}: tpl={tpl_path.name}, src={content_source_desc}, "
        f"engine={manifest['engine_used']}, slides={manifest['slide_count']}, "
        f"no_split={not allow_split}, render={ren_rep['render_status']}, "
        f"errors={ver['error_count']}"
    )
    return 0 if ver["overall_status"] == "pass" else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="一键自动识别模板与内容并完成学术 PPT 套模全闭环")
    parser.add_argument("--auto", action="store_true", help="自动扫描 input-dir 区分模板与草稿/论文并执行全闭环")
    parser.add_argument("--input-dir", default="/input", help="只读输入目录（默认 /input）")
    parser.add_argument("--work-dir", default="/app/work", help="中间工作目录（默认 /app/work）")
    parser.add_argument("--out-dir", default="/app/output", help="最终输出目录（默认 /app/output）")
    parser.add_argument("--template", help="可选：显式指定目标模板 .pptx")
    parser.add_argument("--source-pptx", help="可选：显式指定源草稿 .pptx")
    parser.add_argument("--content", help="可选：显式指定内容映射 .json 或 .md")
    parser.add_argument("--case-json", help="可选：显式指定 case.json")
    parser.add_argument("--engine", choices=["auto", "openxml", "python-pptx"], default="auto")
    parser.add_argument("--no-split", action="store_true", help="锁定页数，禁止溢出自动续页")
    parser.add_argument("--footer-text", help="可选：覆盖全册统一页脚文本")
    parser.add_argument("--max-slides", type=int, default=12, help="PDF/TXT 自动提取时的最大页数上限")
    args = parser.parse_args(argv)
    return run_auto(args)


if __name__ == "__main__":
    raise SystemExit(main())
