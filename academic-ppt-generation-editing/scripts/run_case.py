#!/usr/bin/env python3
"""一站式学术 PPT 任务执行入口（v2，支持 --auto / --ops / --rollback）。

核心职责：
1. 递归只读扫描 --input-dir（容忍乱序/深层子目录），自动识别 case.json、task.md、
   起始 .pptx、参考模板、提纲 JSON、source_anchors.json、论文 PDF/MD/TXT、CSV/TSV/JSON 数据表与位图。
2. 探测环境与中英双字体（a:ea + a:latin），记录首轮输入 SHA-256 指纹（不覆盖基线）。
3. 立刻落盘保留原始 case_id 和全部 output_contract 键的诚实 partial result.json 骨架。
4. 有起始 .pptx 时自动备份 v000 快照并导出 deck_inventory.{json,md}；
   无起始 .pptx 时自动按提纲或真实材料/CSV 生成诚实的学术级初始 .pptx 骨架。
5. 若提供 --ops（或存在 work/edit_ops.json），自动串联 deck_edit -> deck_diff -> deck_render ->
   更新 result.json -> verify_edits 全链路。
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_diff import build_diff, render_changelog_md, render_diff_md
from deck_edit import _load_or_init_manifest, apply_edits, rollback_version
from deck_generate import generate_deck
from deck_io import (
    atomic_write_json,
    atomic_write_text,
    export_deck_inventory,
    init_result_skeleton,
    parse_pptx,
    probe_environment,
    safe_read_json,
    scan_input_dir,
    utc_now_iso,
)
from deck_render import render_deck
from verify_edits import verify_deck

TEMPLATE_HINTS = ("template", "master", "layout", "theme", "模板", "母版")
DOC_SUFFIXES = {".pdf", ".md", ".txt", ".tex"}
DATA_SUFFIXES = {".csv", ".tsv"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg"}


def _depth(rel_posix: str) -> int:
    return rel_posix.count("/")


def _extract_doc_preview(doc_path: Path, max_chars: int = 1600) -> str:
    """只读提取论文/材料文本前段用于构建诚实骨架（绝不修改原文件）。"""
    suf = doc_path.suffix.lower()
    if suf in (".md", ".txt", ".tex"):
        try:
            return doc_path.read_text(encoding="utf-8", errors="ignore")[:max_chars]
        except Exception:
            return ""
    if suf == ".pdf":
        # 优先 pypdf，其次 pdftotext
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(doc_path))
            chunks = []
            for page in reader.pages[:4]:
                chunks.append(page.extract_text() or "")
            return "\n".join(chunks)[:max_chars]
        except Exception:
            pass
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            try:
                proc = subprocess.run(
                    [pdftotext, "-l", "4", str(doc_path), "-"],
                    capture_output=True, text=True, timeout=20, check=False,
                )
                if proc.returncode == 0:
                    return proc.stdout[:max_chars]
            except Exception:
                pass
    return ""


def _discover_inputs(input_dir: Path) -> dict[str, Any]:
    """递归扫描并分类输入目录中的全部资源（零写死路径）。"""
    scan = scan_input_dir(input_dir)
    case_candidates: list[str] = []
    task_candidates: list[str] = []
    pptx_starting: list[str] = []
    pptx_templates: list[str] = []
    outline_candidates: list[str] = []
    anchor_candidates: list[str] = []
    data_files: list[str] = []
    doc_files: list[str] = []
    image_files: list[str] = []

    for item in scan["files"]:
        rel = item["path"]
        fp = input_dir / rel
        name_l = fp.name.lower()
        suf = item["suffix"]

        if suf == ".json":
            try:
                obj = safe_read_json(fp)
            except Exception:
                continue
            if name_l == "case.json" or ("case_id" in obj and "output_contract" in obj):
                case_candidates.append(rel)
            elif "required_tokens" in obj:
                anchor_candidates.append(rel)
            elif isinstance(obj.get("slides"), list) and obj.get("slides"):
                outline_candidates.append(rel)
            elif "categories" in obj and "series" in obj:
                data_files.append(rel)
        elif suf == ".pptx":
            if any(h in name_l for h in TEMPLATE_HINTS):
                pptx_templates.append(rel)
            else:
                pptx_starting.append(rel)
        elif suf in DATA_SUFFIXES:
            data_files.append(rel)
        elif suf in IMAGE_SUFFIXES:
            image_files.append(rel)
        elif suf in DOC_SUFFIXES:
            if suf == ".md" and (name_l == "task.md" or any(k in name_l for k in ("task", "prompt", "instruction"))):
                task_candidates.append(rel)
            else:
                doc_files.append(rel)

    case_candidates.sort(key=lambda r: (_depth(r), 0 if Path(r).name.lower() == "case.json" else 1, r))
    task_candidates.sort(key=lambda r: (_depth(r), 0 if Path(r).name.lower() == "task.md" else 1, r))
    pptx_starting.sort(key=lambda r: (_depth(r), r))
    pptx_templates.sort(key=lambda r: (_depth(r), r))
    outline_candidates.sort(key=lambda r: (_depth(r), r))
    anchor_candidates.sort(key=lambda r: (_depth(r), r))

    manifest = {
        "input_dir_name": scan["input_dir_name"],
        "file_count": scan["file_count"],
        "case_json": case_candidates[0] if case_candidates else None,
        "task_md": task_candidates[0] if task_candidates else None,
        "starting_deck": pptx_starting[0] if pptx_starting else None,
        "template_pptx": pptx_templates[0] if pptx_templates else None,
        "outline_json": outline_candidates[0] if outline_candidates else None,
        "source_anchors_json": anchor_candidates[0] if anchor_candidates else None,
        "all_pptx": pptx_starting + pptx_templates,
        "data_files": data_files,
        "doc_files": doc_files,
        "image_files": image_files,
        "files": scan["files"],
        "discovered_at": utc_now_iso(),
    }
    return {"scan": scan, "manifest": manifest}


def _build_auto_outline(input_dir: Path, manifest: dict[str, Any], out_outline: Path) -> dict[str, Any]:
    """在无起始 .pptx 与无现成提纲时，仅依据真实输入文件构建诚实学术初始稿提纲（绝不编造数据）。"""
    deck_title = "学术汇报初始稿"
    subtitle = "依据输入材料自动抽取生成（待结合原文核对精排）"
    if manifest.get("case_json"):
        cj = safe_read_json(input_dir / manifest["case_json"])
        if cj.get("title"):
            deck_title = str(cj["title"])
        subtitle = f"Case: {cj.get('case_id', 'unknown')} · 自动抽取初始骨架"

    slides: list[dict[str, Any]] = [
        {
            "role": "cover",
            "layout": "title",
            "title": deck_title,
            "subtitle": subtitle,
            "notes": "封面由 run_case.py --auto 自动生成；请核对标题、作者与汇报场合。",
        }
    ]

    # 文档要点页（只取真实文本行，绝不改写或编造）
    for doc_rel in manifest.get("doc_files", [])[:3]:
        txt = _extract_doc_preview(input_dir / doc_rel, max_chars=1400)
        lines = [ln.strip().lstrip("#").strip() for ln in txt.splitlines() if ln.strip()]
        if not lines:
            slides.append({
                "role": "background",
                "title": f"材料占位：{Path(doc_rel).name}",
                "bullets": [f"未从 {doc_rel} 自动提取到纯文本（可能为扫描 PDF 或缺失解析器），需人工/OCR 核阅。"],
                "source_ref": doc_rel,
                "notes": f"来源文件：{doc_rel}。提取失败已如实标注。",
            })
            continue
        title = lines[0][:44]
        body = [ln[:96] for ln in lines[1:6]] or [lines[0][:96]]
        slides.append({
            "role": "background",
            "title": title,
            "bullets": body,
            "source_ref": doc_rel,
            "notes": f"摘自 {doc_rel} 前段真实文本，仅供初稿组织，请精简提炼并保留精确数字。",
        })

    # 数据表页（真实 CSV/TSV/JSON 自动绑图 redraw_from_data）
    for d_idx, data_rel in enumerate(manifest.get("data_files", [])[:3], start=1):
        dp = input_dir / data_rel
        chart_spec: dict[str, Any] | None = None
        bullets: list[str] = [f"数据来源：{data_rel}（真实绑定 redraw_from_data）。"]
        if dp.suffix.lower() in (".csv", ".tsv"):
            delim = "\t" if dp.suffix.lower() == ".tsv" else ","
            try:
                with dp.open("r", encoding="utf-8-sig", newline="") as fh:
                    rows = list(csv.DictReader(fh, delimiter=delim))
                if rows:
                    cols = list(rows[0].keys())
                    cat_col = cols[0]
                    num_cols = []
                    for c in cols[1:]:
                        try:
                            [float(r[c]) for r in rows]
                            num_cols.append(c)
                        except Exception:
                            continue
                    if num_cols:
                        chart_spec = {
                            "chart_id": f"auto_data_{d_idx}",
                            "chart_policy": "redraw_from_data",
                            "kind": "bar",
                            "title": f"{Path(data_rel).stem}",
                            "source_data": str(dp.resolve()),
                            "category_col": cat_col,
                            "value_cols": num_cols[:2],
                            "source_ref": data_rel,
                            "caption": f"数据表 {data_rel} 自动绑定（类别列：{cat_col}；数值列：{', '.join(num_cols[:2])}）。",
                        }
                        bullets.append(f"样本行数：{len(rows)}；数值列：{', '.join(num_cols[:2])}。")
            except Exception as exc:
                bullets.append(f"CSV 解析异常：{exc}")
        elif dp.suffix.lower() == ".json":
            chart_spec = {
                "chart_id": f"auto_data_{d_idx}",
                "chart_policy": "redraw_from_data",
                "kind": "bar",
                "title": f"{Path(data_rel).stem}",
                "source_data": str(dp.resolve()),
                "source_ref": data_rel,
                "caption": f"JSON 数据 {data_rel} 自动绑定。",
            }

        sl_obj: dict[str, Any] = {
            "role": "results",
            "title": f"定量数据：{Path(data_rel).stem}",
            "bullets": bullets,
            "source_ref": data_rel,
            "notes": f"依据真实数据文件 {data_rel} 自动生成。",
        }
        if chart_spec:
            sl_obj["chart"] = chart_spec
        slides.append(sl_obj)

    # 位图原图页（严格 cite_original_only，严禁臆造数据）
    for i_idx, img_rel in enumerate(manifest.get("image_files", [])[:3], start=1):
        ip = input_dir / img_rel
        if ip.suffix.lower() == ".svg":
            continue
        slides.append({
            "role": "evidence_bitmap",
            "title": f"原图引用：{Path(img_rel).stem}",
            "bullets": [
                f"文件 {img_rel} 为位图原图，未附原始数值表。",
                "严格执行 cite_original_only 策略等比引用，禁止臆造曲线。",
            ],
            "source_ref": img_rel,
            "chart": {
                "chart_id": f"auto_img_{i_idx}",
                "chart_policy": "cite_original_only",
                "image_path": str(ip.resolve()),
                "source_ref": img_rel,
                "reason": "位图无原始数值表，仅等比引用原图",
                "caption": f"原图引用：{img_rel}",
            },
            "notes": f"来源位图：{img_rel}。",
        })

    if len(slides) == 1:
        slides.append({
            "role": "limitations",
            "title": "待补充研究材料",
            "bullets": ["当前输入目录未检测到可自动抽取的论文文本或数据表，请基于真实任务文件补充内容。"],
            "source_ref": "input_dir",
            "notes": "诚实空材料提示页，绝不编造实验数据。",
        })

    outline = {
        "deck_title": deck_title,
        "footer": deck_title[:36],
        "theme": {"primary_color": "1B365D", "accent_color": "0072B2"},
        "slides": slides,
    }
    atomic_write_json(out_outline, outline)
    return outline


def _ensure_result_json(
    case_json_path: Path | None,
    result_path: Path,
    updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """确保 result.json 存在且保留原始 case_id 和全部 output_contract 键。"""
    if not result_path.exists():
        doc = init_result_skeleton(case_json_path, result_path, status="partial")
    else:
        doc = safe_read_json(result_path)
        # 补齐任何缺失的契约键但不覆盖已有值
        if case_json_path and case_json_path.exists():
            case_data = safe_read_json(case_json_path)
            doc.setdefault("case_id", str(case_data.get("case_id") or case_data.get("id") or "unknown"))
            oc = case_data.get("output_contract")
            oc_keys: list[str] = []
            if isinstance(oc, dict):
                if isinstance(oc.get("required_fields"), list):
                    oc_keys = [str(k) for k in oc["required_fields"]]
                elif isinstance(oc.get("fields"), dict):
                    oc_keys = [str(k) for k in oc["fields"].keys()]
                else:
                    oc_keys = [str(k) for k in oc.keys()]
            elif isinstance(oc, list):
                oc_keys = [str(k) for k in oc]
            for k in oc_keys:
                doc.setdefault(k, None)
        for req_k in ("sources", "uncertainty", "change_records", "artifacts", "status"):
            if req_k not in doc:
                doc[req_k] = [] if req_k in ("sources", "uncertainty", "change_records") else ({} if req_k == "artifacts" else "partial")

    if updates:
        for k, v in updates.items():
            if k == "uncertainty" and isinstance(v, list):
                existing = doc.get("uncertainty") or []
                for msg in v:
                    if msg not in existing:
                        existing.append(msg)
                doc["uncertainty"] = existing
            elif k == "sources" and isinstance(v, list):
                existing = doc.get("sources") or []
                for s in v:
                    if s not in existing:
                        existing.append(s)
                doc["sources"] = existing
            elif k == "artifacts" and isinstance(v, dict):
                art = doc.get("artifacts") or {}
                art.update(v)
                doc["artifacts"] = art
            else:
                doc[k] = v
    doc["updated_at"] = utc_now_iso()
    atomic_write_json(result_path, doc)
    return doc


def _run_post_edit_bundle(
    deck_pptx: Path,
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    case_json_path: Path | None,
    source_anchors_path: Path | None,
    dpi: int = 120,
) -> tuple[dict[str, Any], int]:
    """统一执行 diff -> render -> result.json 更新 -> verify_edits。"""
    vdir = out_dir / "versions"
    manifest_p = vdir / "manifest.json"
    manifest = safe_read_json(manifest_p) if manifest_p.exists() else None
    from_ver = manifest["base_version"] if manifest else "v000"
    to_ver = manifest["current_version"] if manifest else "after"
    before_p = vdir / from_ver / "deck.pptx"
    if not before_p.exists():
        before_p = deck_pptx

    target_ids: set[str] = set()
    if manifest:
        cur_v = next((v for v in manifest.get("versions", []) if v["version_id"] == manifest.get("current_version")), None)
        if not (cur_v and cur_v.get("action") == "rollback" and cur_v.get("rollback_to") == from_ver):
            seen_from = False
            for v in manifest.get("versions", []):
                if v["version_id"] == from_ver:
                    seen_from = True
                    continue
                if seen_from and v.get("action") == "edit":
                    target_ids.update(str(x) for x in v.get("target_slide_ids", []))

    slide_diff, change_log = build_diff(
        before_p, deck_pptx, target_slide_ids=target_ids, version_manifest=manifest, from_version=from_ver, to_version=to_ver
    )
    atomic_write_json(out_dir / "slide_diff.json", slide_diff)
    atomic_write_text(out_dir / "slide_diff.md", render_diff_md(slide_diff))
    atomic_write_json(out_dir / "change_log.json", change_log)
    atomic_write_text(out_dir / "change_log.md", render_changelog_md(change_log))

    export_deck_inventory(parse_pptx(deck_pptx), out_dir, deck_label=deck_pptx.name)

    render_rep = render_deck(deck_pptx, out_dir, before_pptx=before_p if before_p != deck_pptx else None, dpi=dpi)

    artifacts: dict[str, Any] = {
        "deck": deck_pptx.name,
        "slide_diff_json": "slide_diff.json",
        "slide_diff_md": "slide_diff.md",
        "change_log_json": "change_log.json",
        "change_log_md": "change_log.md",
        "render_report": "render_report.json",
        "deck_inventory_md": "deck_inventory.md",
    }
    for key in ("pdf_file", "overview_image", "before_after_diff_image"):
        if render_rep.get(key):
            artifacts[key] = render_rep[key]

    unc: list[str] = []
    if render_rep["render_status"] == "unavailable_fallback_svg":
        unc.append("当前环境缺失 LibreOffice/pdftoppm，render_status=unavailable_fallback_svg，仅导出 SVG 线框预览。")
    if render_rep.get("blank_pages"):
        unc.append(f"渲染检测到疑似空白页：{render_rep['blank_pages']}，请复核视觉预览。")
    if render_rep.get("fonts_missing_risk"):
        unc.append(f"潜在缺失字体替换风险：{render_rep['fonts_missing_risk']}。")

    result_p = out_dir / "result.json"
    _ensure_result_json(
        case_json_path,
        result_p,
        {
            "render_status": render_rep["render_status"],
            "change_records": change_log["entries"],
            "artifacts": artifacts,
            "uncertainty": unc,
        },
    )

    hashes_p = work_dir / "input_hashes.json"
    ver = verify_deck(
        deck_pptx=deck_pptx,
        versions_dir=vdir if vdir.exists() else None,
        source_anchors_path=source_anchors_path,
        input_dir=input_dir,
        input_hashes_path=hashes_p if hashes_p.exists() else None,
        case_json_path=case_json_path,
        result_json_path=result_p,
    )
    atomic_write_json(out_dir / "verification_report.json", ver)

    final_status = "completed" if (ver["passed"] and render_rep["render_status"] == "rendered_pdf_png") else "partial"
    _ensure_result_json(
        case_json_path,
        result_p,
        {
            "status": final_status,
            "verification_passed": ver["passed"],
            "artifacts": {"verification_report": "verification_report.json"},
        },
    )
    return {
        "render_status": render_rep["render_status"],
        "overview_image": render_rep.get("overview_image"),
        "before_after_diff_image": render_rep.get("before_after_diff_image"),
        "untouched_verified": slide_diff["untouched_verified"],
        "master_theme_untouched": slide_diff["master_theme_untouched"],
        "verification_passed": ver["passed"],
        "checks": f"{ver['checks_passed']}/{ver['checks_total']}",
        "status": final_status,
    }, (0 if ver["passed"] else 1)


def run_case(
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    auto: bool = False,
    ops_path: Path | None = None,
    skip_ops: bool = False,
    rollback_to: str | None = None,
    template_override: Path | None = None,
    source_anchors_override: Path | None = None,
    dpi: int = 120,
    force_stdlib: bool = False,
) -> tuple[dict[str, Any], int]:
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. 探测环境与中英双字体
    env = probe_environment()
    atomic_write_json(work_dir / "env.json", env)

    # 2. 递归只读扫描输入并保存基线 SHA-256（若已存在则保留首轮指纹防掩盖篡改）
    discovered = _discover_inputs(input_dir)
    manifest = discovered["manifest"]
    atomic_write_json(work_dir / "input_manifest.json", manifest)
    hashes_p = work_dir / "input_hashes.json"
    if not hashes_p.exists():
        atomic_write_json(hashes_p, discovered["scan"])

    case_p = (input_dir / manifest["case_json"]) if manifest.get("case_json") else None
    anchors_p = source_anchors_override or (
        (input_dir / manifest["source_anchors_json"]) if manifest.get("source_anchors_json") else None
    )
    template_p = template_override or (
        (input_dir / manifest["template_pptx"]) if manifest.get("template_pptx") else None
    )

    # 3. 立刻落盘诚实 partial result.json
    result_p = out_dir / "result.json"
    _ensure_result_json(
        case_p,
        result_p,
        {
            "sources": [f["path"] for f in discovered["scan"]["files"]],
        },
    )

    summary: dict[str, Any] = {
        "mode": "rollback" if rollback_to else ("auto+ops" if (auto and ops_path) else ("ops" if ops_path else "auto")),
        "pptx_backend": env["pptx_backend"],
        "render_backend": env["render_backend"],
        "cjk_font": env["cjk_font"],
        "latin_font": env["latin_font"],
        "input_manifest": str(work_dir / "input_manifest.json"),
        "starting_deck": manifest.get("starting_deck"),
        "template_pptx": manifest.get("template_pptx"),
        "outline_json": manifest.get("outline_json"),
    }

    deck_out = out_dir / "deck.pptx"
    vdir = out_dir / "versions"
    cm_out = out_dir / "chart_manifest.json"

    # 回退快捷路径
    if rollback_to:
        rb = rollback_version(rollback_to, deck_out, versions_dir=vdir, chart_manifest_path=cm_out)
        post, rc = _run_post_edit_bundle(deck_out, input_dir, work_dir, out_dir, case_p, anchors_p, dpi=dpi)
        summary["rollback"] = {"version_id": rb["version_id"], "rollback_to": rollback_to, "deck_sha256": rb["deck_sha256"]}
        summary.update(post)
        return summary, rc

    # 4. --auto：准备初始基线 v000 与清单（或无起始稿时自动生成初始 .pptx）
    if auto or (not deck_out.exists() and not (work_dir / "starting_deck.pptx").exists()):
        if manifest.get("starting_deck"):
            src_deck = input_dir / manifest["starting_deck"]
            work_start = work_dir / "starting_deck.pptx"
            if not work_start.exists():
                shutil.copy2(src_deck, work_start)
            _load_or_init_manifest(vdir, work_start, cm_out if cm_out.exists() else None)
            inv = export_deck_inventory(parse_pptx(work_start), work_dir, deck_label=src_deck.name)
            summary["deck_inventory_md"] = str(work_dir / "deck_inventory.md")
            summary["starting_slide_count"] = inv["slide_count"]
            summary["baseline_version"] = "v000"
        else:
            if manifest.get("outline_json"):
                outline_p = input_dir / manifest["outline_json"]
                gen_mode = "input_outline"
            else:
                outline_p = work_dir / "auto_outline.json"
                _build_auto_outline(input_dir, manifest, outline_p)
                gen_mode = "auto_extracted_outline"
            gen_res = generate_deck(
                outline_p,
                deck_out,
                manifest_dir=out_dir,
                force_stdlib=force_stdlib,
                template_pptx=template_p,
            )
            _load_or_init_manifest(vdir, deck_out, cm_out if cm_out.exists() else None)
            inv = export_deck_inventory(parse_pptx(deck_out), work_dir, deck_label=deck_out.name)
            export_deck_inventory(parse_pptx(deck_out), out_dir, deck_label=deck_out.name)
            summary["generated"] = {**gen_res, "gen_mode": gen_mode}
            summary["deck_inventory_md"] = str(work_dir / "deck_inventory.md")
            summary["baseline_version"] = "v000"
            if gen_mode == "auto_extracted_outline":
                _ensure_result_json(
                    case_p, result_p,
                    {"uncertainty": ["初始 .pptx 由 run_case.py --auto 自动从输入材料抽取生成，请结合 task.md 与原文深改精排。"]},
                )

    # 5. 若提供 --ops（或 work/edit_ops.json 自动发现且未禁用）则跑完整编辑+diff+渲染+核验链路
    effective_ops = ops_path
    if effective_ops is None and auto and not skip_ops:
        cand_ops = work_dir / "edit_ops.json"
        if cand_ops.exists():
            effective_ops = cand_ops

    if effective_ops is not None:
        if not effective_ops.exists():
            raise FileNotFoundError(f"编辑指令文件不存在: {effective_ops}")
        if deck_out.exists():
            edit_src = deck_out
        elif (work_dir / "starting_deck.pptx").exists():
            edit_src = work_dir / "starting_deck.pptx"
        else:
            raise FileNotFoundError("找不到待编辑的起始 .pptx（请先运行 --auto）")

        ver_rec = apply_edits(edit_src, effective_ops, deck_out, versions_dir=vdir, chart_manifest_path=cm_out)
        summary["edit_version"] = ver_rec["version_id"]
        summary["touched_parts_count"] = len(ver_rec["touched_parts"])
        post, rc = _run_post_edit_bundle(deck_out, input_dir, work_dir, out_dir, case_p, anchors_p, dpi=dpi)
        summary.update(post)
        return summary, rc

    # 仅跑 --auto 未编辑时：若已生成 deck.pptx，导出渲染预览；若只有 starting_deck，也导出初始预览便于 Agent 审视
    preview_src = deck_out if deck_out.exists() else (work_dir / "starting_deck.pptx")
    if preview_src.exists():
        rep = render_deck(preview_src, out_dir if deck_out.exists() else (work_dir / "baseline_preview"), dpi=dpi)
        summary["render_status"] = rep["render_status"]
        if rep.get("overview_image"):
            summary["overview_image"] = rep["overview_image"]
        if deck_out.exists():
            _ensure_result_json(
                case_p, result_p,
                {
                    "render_status": rep["render_status"],
                    "artifacts": {"deck": deck_out.name, "render_report": "render_report.json", "deck_inventory_md": "deck_inventory.md"},
                    "uncertainty": (
                        ["当前环境缺失 LibreOffice/pdftoppm，仅导出 SVG 线框预览。"]
                        if rep["render_status"] == "unavailable_fallback_svg"
                        else []
                    ),
                },
            )
    return summary, 0


def main() -> int:
    ap = argparse.ArgumentParser(description="学术 PPT 生成与编辑一站式入口（--auto / --ops / --rollback）")
    ap.add_argument("--auto", action="store_true", help="自动递归扫描输入、早落盘 result.json、初始化 v000 与清单或生成初始稿")
    ap.add_argument("--input-dir", required=True, help="只读输入目录（如 /input）")
    ap.add_argument("--work-dir", required=True, help="工作目录（如 /app/work）")
    ap.add_argument("--out-dir", required=True, help="最终输出目录（如 /app/output）")
    ap.add_argument("--ops", default=None, help="声明式 edit_ops.json 路径（触发 edit -> diff -> render -> verify）")
    ap.add_argument("--skip-ops", action="store_true", help="即使 work/edit_ops.json 存在也不自动执行")
    ap.add_argument("--rollback", default=None, help="一键回退到指定版本 ID（如 v000）并重跑 diff/render/verify")
    ap.add_argument("--template", default=None, help="可选：显式指定模板 .pptx")
    ap.add_argument("--source-anchors", default=None, help="可选：显式指定 source_anchors.json")
    ap.add_argument("--dpi", type=int, default=120, help="PNG 渲染 DPI")
    ap.add_argument("--force-stdlib", action="store_true", help="强制使用纯标准库 OpenXML 生成后端")
    args = ap.parse_args()

    summary, rc = run_case(
        input_dir=Path(args.input_dir),
        work_dir=Path(args.work_dir),
        out_dir=Path(args.out_dir),
        auto=args.auto,
        ops_path=Path(args.ops) if args.ops else None,
        skip_ops=args.skip_ops,
        rollback_to=args.rollback,
        template_override=Path(args.template) if args.template else None,
        source_anchors_override=Path(args.source_anchors) if args.source_anchors else None,
        dpi=args.dpi,
        force_stdlib=args.force_stdlib,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
