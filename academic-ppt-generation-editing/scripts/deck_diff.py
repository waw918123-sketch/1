#!/usr/bin/env python3
"""逐页结构化差异报告与多轮修改日志生成器（slide_diff.{json,md} & change_log.{json,md}）。

核心校验输出：
- 按稳定 slide_id 对齐前后版本（兼容页面重排、新增、删除）；
- 精确列出每页文本/演讲备注增删行、图表引用变化、图片尺寸与纵横比变化；
- 专门告警科学数字/单位变化与疑似取整（如 87.3% -> 87%）；
- 显式给出 untouched_verified 与 master_theme_untouched 校验结论。
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_io import (
    atomic_write_json,
    atomic_write_text,
    parse_pptx,
    safe_read_json,
    utc_now_iso,
)

NUM_CORE_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)(.*)$")


def _detect_numeric_changes(before_tokens: list[str], after_tokens: list[str]) -> dict[str, Any]:
    cb = Counter(before_tokens)
    ca = Counter(after_tokens)
    removed = sorted((cb - ca).elements())
    added = sorted((ca - cb).elements())
    suspected_rounding: list[dict[str, str]] = []
    for r_tok in removed:
        rm = NUM_CORE_RE.match(r_tok)
        if not rm:
            continue
        r_num, r_unit = rm.group(1), rm.group(2)
        if "." not in r_num:
            continue
        r_val = float(r_num)
        for a_tok in added:
            am = NUM_CORE_RE.match(a_tok)
            if not am:
                continue
            a_num, a_unit = am.group(1), am.group(2)
            if r_unit == a_unit and len(a_num.split(".")[-1] if "." in a_num else "") < len(r_num.split(".")[-1]):
                a_val = float(a_num)
                if abs(r_val - a_val) <= max(0.5, abs(r_val) * 0.05):
                    suspected_rounding.append({"before": r_tok, "after": a_tok})
    return {
        "removed": removed,
        "added": added,
        "suspected_rounding": suspected_rounding,
        "changed": bool(removed or added),
    }


def _line_diff(before_text: str, after_text: str) -> dict[str, list[str]]:
    b_lines = [ln for ln in before_text.splitlines() if ln.strip()]
    a_lines = [ln for ln in after_text.splitlines() if ln.strip()]
    added: list[str] = []
    removed: list[str] = []
    for ln in difflib.unified_diff(b_lines, a_lines, lineterm=""):
        if ln.startswith("---") or ln.startswith("+++") or ln.startswith("@@"):
            continue
        if ln.startswith("+"):
            added.append(ln[1:])
        elif ln.startswith("-"):
            removed.append(ln[1:])
    return {"added": added, "removed": removed}


def build_diff(
    before_pptx: Path,
    after_pptx: Path,
    target_slide_ids: set[str] | None = None,
    version_manifest: dict[str, Any] | None = None,
    from_version: str = "before",
    to_version: str = "after",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """生成 (slide_diff, change_log) 结构化字典。"""
    pb = parse_pptx(before_pptx)
    pa = parse_pptx(after_pptx)
    targets = set(target_slide_ids or set())

    b_by_id = {s["slide_id"]: s for s in pb["slides"]}
    a_by_id = {s["slide_id"]: s for s in pa["slides"]}
    all_ids = list(dict.fromkeys([s["slide_id"] for s in pb["slides"]] + [s["slide_id"] for s in pa["slides"]]))

    # 母版/版式/主题硬校验
    master_changes: list[str] = []
    all_prot_keys = sorted(set(pb["protected_hashes"]) | set(pa["protected_hashes"]))
    for k in all_prot_keys:
        if pb["protected_hashes"].get(k) != pa["protected_hashes"].get(k):
            master_changes.append(k)
    master_theme_untouched = len(master_changes) == 0

    slide_diffs: list[dict[str, Any]] = []
    untouched_violations: list[dict[str, Any]] = []
    numeric_warnings: list[dict[str, Any]] = []
    citation_drifts: list[dict[str, Any]] = []
    modified_slides: list[str] = []
    reordered = [s["slide_id"] for s in pb["slides"] if s["slide_id"] in a_by_id] != [
        s["slide_id"] for s in pa["slides"] if s["slide_id"] in b_by_id
    ]

    for sid in all_ids:
        sb = b_by_id.get(sid)
        sa = a_by_id.get(sid)
        if sb is None and sa is not None:
            modified_slides.append(sid)
            slide_diffs.append({
                "slide_id": sid,
                "status": "added",
                "index_before": None,
                "index_after": sa["index"],
                "title": sa["title"],
                "is_target": sid in targets or not targets,
                "xml_raw_unchanged": False,
                "notes_raw_unchanged": False,
                "text_diff": {"added": sa["lines"], "removed": []},
                "notes_diff": {"added": sa["notes_text"].splitlines() if sa["notes_text"] else [], "removed": []},
                "numeric_changes": {"removed": [], "added": sa["numeric_tokens"], "suspected_rounding": [], "changed": bool(sa["numeric_tokens"])},
                "citation_drift": {"removed": [], "added": sa["citations"]},
                "image_changes": [{"part": im["part"], "pixel_size": im["pixel_size"], "box_aspect": im["box_aspect"]} for im in sa["images"]],
            })
            continue
        if sa is None and sb is not None:
            modified_slides.append(sid)
            slide_diffs.append({
                "slide_id": sid,
                "status": "deleted",
                "index_before": sb["index"],
                "index_after": None,
                "title": sb["title"],
                "is_target": sid in targets or not targets,
                "xml_raw_unchanged": False,
                "notes_raw_unchanged": False,
                "text_diff": {"added": [], "removed": sb["lines"]},
                "notes_diff": {"added": [], "removed": sb["notes_text"].splitlines() if sb["notes_text"] else []},
                "numeric_changes": {"removed": sb["numeric_tokens"], "added": [], "suspected_rounding": [], "changed": bool(sb["numeric_tokens"])},
                "citation_drift": {"removed": sb["citations"], "added": []},
                "image_changes": [],
            })
            continue

        assert sb is not None and sa is not None
        xml_same = sb["raw_sha256"] == sa["raw_sha256"]
        notes_same = sb["notes_raw_sha256"] == sa["notes_raw_sha256"]
        moved = sb["index"] != sa["index"]
        text_diff = _line_diff(sb["text"], sa["text"])
        notes_diff = _line_diff(sb["notes_text"], sa["notes_text"])
        num_chg = _detect_numeric_changes(sb["numeric_tokens"], sa["numeric_tokens"])

        cb_cit = Counter(sb["citations"])
        ca_cit = Counter(sa["citations"])
        cit_removed = sorted((cb_cit - ca_cit).elements())
        cit_added = sorted((ca_cit - cb_cit).elements())

        img_changed = [
            {"before": sb["images"], "after": sa["images"]}
        ] if [(i["part"], i["box_emu"]) for i in sb["images"]] != [(i["part"], i["box_emu"]) for i in sa["images"]] else []

        status = "unchanged"
        if not xml_same or not notes_same:
            status = "modified"
            modified_slides.append(sid)
        elif moved:
            status = "reordered_only"

        is_target = sid in targets
        if targets and (not is_target) and (not xml_same or not notes_same):
            untouched_violations.append({
                "slide_id": sid,
                "index_before": sb["index"],
                "index_after": sa["index"],
                "xml_changed": not xml_same,
                "notes_changed": not notes_same,
            })

        if num_chg["changed"]:
            numeric_warnings.append({
                "slide_id": sid,
                "index_after": sa["index"],
                **num_chg,
            })
        if cit_removed or cit_added:
            citation_drifts.append({
                "slide_id": sid,
                "index_after": sa["index"],
                "removed": cit_removed,
                "added": cit_added,
            })

        slide_diffs.append({
            "slide_id": sid,
            "status": status,
            "index_before": sb["index"],
            "index_after": sa["index"],
            "title": sa["title"],
            "is_target": is_target,
            "xml_raw_unchanged": xml_same,
            "notes_raw_unchanged": notes_same,
            "text_diff": text_diff,
            "notes_diff": notes_diff,
            "numeric_changes": num_chg,
            "citation_drift": {"removed": cit_removed, "added": cit_added},
            "image_changes": img_changed,
        })

    untouched_verified = master_theme_untouched and len(untouched_violations) == 0

    slide_diff: dict[str, Any] = {
        "schema_version": "1.0",
        "from_version": from_version,
        "to_version": to_version,
        "before_file": before_pptx.name,
        "after_file": after_pptx.name,
        "before_sha256": pb["file_sha256"],
        "after_sha256": pa["file_sha256"],
        "slide_count_before": pb["slide_count"],
        "slide_count_after": pa["slide_count"],
        "reordered": reordered,
        "modified_slide_ids": modified_slides,
        "target_slide_ids": sorted(targets),
        "master_theme_untouched": master_theme_untouched,
        "master_theme_changes": master_changes,
        "untouched_violations": untouched_violations,
        "untouched_verified": untouched_verified,
        "numeric_warnings": numeric_warnings,
        "citation_drifts": citation_drifts,
        "slides": slide_diffs,
        "generated_at": utc_now_iso(),
    }

    entries = []
    if version_manifest:
        for v in version_manifest.get("versions", []):
            entries.append({
                "version_id": v["version_id"],
                "parent_version": v.get("parent_version"),
                "action": v.get("action"),
                "reason": v.get("reason"),
                "deck_sha256": v.get("deck_sha256"),
                "slide_count": v.get("slide_count"),
                "target_slide_ids": v.get("target_slide_ids", []),
                "touched_parts_count": len(v.get("touched_parts", [])),
                "created_at": v.get("created_at"),
            })
    change_log: dict[str, Any] = {
        "schema_version": "1.0",
        "current_version": version_manifest.get("current_version") if version_manifest else to_version,
        "base_version": version_manifest.get("base_version") if version_manifest else from_version,
        "untouched_verified": untouched_verified,
        "master_theme_untouched": master_theme_untouched,
        "after_sha256": pa["file_sha256"],
        "entries": entries,
        "generated_at": utc_now_iso(),
    }
    return slide_diff, change_log


def render_diff_md(diff: dict[str, Any]) -> str:
    lines = [
        f"# 逐页差异报告（{diff['from_version']} → {diff['to_version']}）",
        "",
        f"- 页数变化：`{diff['slide_count_before']}` → `{diff['slide_count_after']}`",
        f"- 页面重排：`{diff['reordered']}`",
        f"- 母版/版式/主题未变更 (`master_theme_untouched`)：`{diff['master_theme_untouched']}`",
        f"- 非目标页保护通过 (`untouched_verified`)：`{diff['untouched_verified']}`",
        f"- 数字/单位变化告警数：`{len(diff['numeric_warnings'])}`",
        f"- 图表引用漂移告警数：`{len(diff['citation_drifts'])}`",
        "",
    ]
    if diff["master_theme_changes"]:
        lines.append(f"> ⚠️ 母版/主题被改动：{', '.join(diff['master_theme_changes'])}")
        lines.append("")
    if diff["untouched_violations"]:
        lines.append("> ⚠️ 非目标页越权改动：")
        for v in diff["untouched_violations"]:
            lines.append(f"- slide_id={v['slide_id']} (页 {v['index_before']}→{v['index_after']})")
        lines.append("")

    lines.append("## 逐页明细")
    lines.append("")
    for s in diff["slides"]:
        lines.append(f"### slide_id `{s['slide_id']}`（页 `{s['index_before']}` → `{s['index_after']}`，状态：`{s['status']}`）")
        lines.append(f"- 标题：{s['title']}")
        lines.append(f"- XML 原始字节一致：`{s['xml_raw_unchanged']}` | 备注一致：`{s['notes_raw_unchanged']}`")
        if s["text_diff"]["removed"]:
            lines.append("- 删除正文：" + " | ".join(s["text_diff"]["removed"]))
        if s["text_diff"]["added"]:
            lines.append("- 新增正文：" + " | ".join(s["text_diff"]["added"]))
        if s["notes_diff"]["removed"]:
            lines.append("- 删除备注：" + " | ".join(s["notes_diff"]["removed"]))
        if s["notes_diff"]["added"]:
            lines.append("- 新增备注：" + " | ".join(s["notes_diff"]["added"]))
        if s["numeric_changes"]["suspected_rounding"]:
            pairs = [f"{p['before']}→{p['after']}" for p in s["numeric_changes"]["suspected_rounding"]]
            lines.append(f"- ⚠️ 疑似数字取整：{', '.join(pairs)}")
        if s["citation_drift"]["removed"] or s["citation_drift"]["added"]:
            lines.append(f"- ⚠️ 引用变化：删除={s['citation_drift']['removed']} 新增={s['citation_drift']['added']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_changelog_md(log: dict[str, Any]) -> str:
    lines = [
        "# 演示稿多轮修改日志",
        "",
        f"- 基准版本：`{log['base_version']}` | 当前版本：`{log['current_version']}`",
        f"- 母版/主题未变更：`{log['master_theme_untouched']}` | 非目标页保护：`{log['untouched_verified']}`",
        "",
        "| 版本 | 父版本 | 动作 | 页数 | 受影响 slide_id | 触及部件数 | 说明 |",
        "|---|---|---|---:|---|---:|---|",
    ]
    for e in log["entries"]:
        tids = ",".join(e.get("target_slide_ids") or []) or "-"
        lines.append(
            f"| `{e['version_id']}` | `{e.get('parent_version') or '-'}` | `{e.get('action')}` | {e.get('slide_count')} | {tids} | {e.get('touched_parts_count', 0)} | {e.get('reason') or ''} |"
        )
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="生成逐页结构化差异报告 slide_diff.{json,md} 与 change_log.{json,md}")
    ap.add_argument("--before", default=None, help="基准 .pptx（省略时读取 versions/v000/deck.pptx）")
    ap.add_argument("--after", required=True, help="当前 .pptx 路径")
    ap.add_argument("--versions-dir", default=None, help="版本目录（默认与 --after 同级的 versions/）")
    ap.add_argument("--out-dir", default=None, help="报告输出目录（默认与 --after 同级）")
    ap.add_argument("--from-version", default=None, help="起始版本号")
    args = ap.parse_args()

    after_p = Path(args.after)
    out_dir = Path(args.out_dir) if args.out_dir else after_p.parent
    vdir = Path(args.versions_dir) if args.versions_dir else (after_p.parent / "versions")
    manifest_path = vdir / "manifest.json"
    manifest = safe_read_json(manifest_path) if manifest_path.exists() else None

    from_ver = args.from_version or (manifest["base_version"] if manifest else "before")
    to_ver = manifest["current_version"] if manifest else "after"
    before_p = Path(args.before) if args.before else (vdir / from_ver / "deck.pptx")
    if not before_p.exists():
        raise FileNotFoundError(f"基准 .pptx 不存在: {before_p}")

    # 汇总自 from_ver 之后历次编辑声明的目标 slide_id
    target_ids: set[str] = set()
    if manifest:
        seen_from = False
        for v in manifest.get("versions", []):
            if v["version_id"] == from_ver:
                seen_from = True
                continue
            if seen_from and v.get("action") == "edit":
                target_ids.update(str(x) for x in v.get("target_slide_ids", []))

    slide_diff, change_log = build_diff(
        before_p, after_p, target_slide_ids=target_ids, version_manifest=manifest, from_version=from_ver, to_version=to_ver
    )
    atomic_write_json(out_dir / "slide_diff.json", slide_diff)
    atomic_write_text(out_dir / "slide_diff.md", render_diff_md(slide_diff))
    atomic_write_json(out_dir / "change_log.json", change_log)
    atomic_write_text(out_dir / "change_log.md", render_changelog_md(change_log))
    print(json.dumps({
        "slide_diff": str(out_dir / "slide_diff.json"),
        "change_log": str(out_dir / "change_log.json"),
        "untouched_verified": slide_diff["untouched_verified"],
        "master_theme_untouched": slide_diff["master_theme_untouched"],
        "numeric_warnings": len(slide_diff["numeric_warnings"]),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
