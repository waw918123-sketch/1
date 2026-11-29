#!/usr/bin/env python3
"""Create stable, page-anchored source units from a UTF-8 text extraction.

No language translation, OCR repair, dehyphenation, column detection, or content
normalization is performed. The converter bytes remain authoritative.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

SCHEMA = "anchored-translation-source-unit/v1"
BLANK_BLOCK = re.compile(r"\n[\t ]*\n(?:[\t ]*\n)*")
TERMINAL = re.compile(r"[.!?。！？；;：:][\"')\]}]*$")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()



def load_printed_pages(path: Path | None) -> dict[int, Any]:
    if path is None:
        return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    result: dict[int, Any] = {}
    if isinstance(value, list):
        for index, printed in enumerate(value, start=1):
            result[index] = printed
    elif isinstance(value, dict):
        for key, printed in value.items():
            try:
                result[int(key)] = printed
            except ValueError as exc:
                raise ValueError(f"Printed-page key is not an integer PDF page: {key}") from exc
    else:
        raise ValueError("Printed-page map must be an object or page-ordered array")
    return result


def blocks_on_page(page_text: str) -> Iterable[tuple[int, str]]:
    cursor = 0
    block_number = 0
    for separator in BLANK_BLOCK.finditer(page_text):
        raw = page_text[cursor:separator.start()].strip("\n")
        if raw.strip():
            block_number += 1
            yield block_number, raw
        cursor = separator.end()
    raw = page_text[cursor:].strip("\n")
    if raw.strip():
        block_number += 1
        yield block_number, raw


def looks_like_continuation(previous: str, current: str) -> bool:
    if not previous.strip() or not current.strip() or TERMINAL.search(previous.rstrip()):
        return False
    first = current.lstrip()[0]
    return first.islower() or first in ",，、）)]}：:；;" or first.isdigit()


def layout_space_warning(text: str) -> bool:
    for line in text.splitlines():
        if len(line) >= 40 and len(re.findall(r"\S+[\t ]{4,}\S+", line)) >= 1:
            return True
    return False


def build(source_path: Path, manifest_path: Path, report_path: Path, printed_path: Path | None, pdf_start: int | None, pdf_end: int | None) -> dict[str, Any]:
    raw_bytes = source_path.read_bytes()
    text = raw_bytes.decode("utf-8-sig")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    printed_pages = load_printed_pages(printed_path)
    pages = normalized.split("\f")
    if pages and not pages[-1].strip():
        pages = pages[:-1]

    if not pages:
        pages = [""]
    first_page = 1 if pdf_start is None else pdf_start
    last_page = len(pages) if pdf_end is None else pdf_end
    if first_page < 1 or last_page > len(pages) or first_page > last_page:
        raise ValueError(f"Requested PDF range {first_page}–{last_page} is outside 1–{len(pages)}")

    units: list[dict[str, Any]] = []
    reports: dict[str, Any] = {
        "schema_version": "anchored-translation-source-report/v1",
        "tool": "prepare_segments.py",
        "tool_version": "1.0",
        "source_path": str(source_path),
        "manifest_path": str(manifest_path),
        "source_byte_sha256": sha256_bytes(raw_bytes),
        "normalized_text_sha256": sha256_bytes(normalized.encode("utf-8")),
        "source_bytes": len(raw_bytes),
        "normalized_characters": len(normalized),
        "pdf_page_count": len(pages),
        "included_pdf_page_start": first_page,
        "included_pdf_page_end": last_page,
        "included_pdf_page_count": last_page - first_page + 1,
        "empty_pdf_pages": [],
        "replacement_glyph_count": normalized.count("\ufffd"),
        "layout_whitespace_units": [],
        "continuation_candidates": [],
        "printed_page_map_used": bool(printed_pages),
        "warnings": [],
        "limitations": [
            "Blank-line blocks are not guaranteed to equal publisher paragraphs.",
            "Reading order, columns, headers, footers, dehyphenation, OCR errors, and mathematical notation require contextual or visual review.",
            "possible_continuation_of is a heuristic flag and must not be treated as a confirmed relationship.",
        ],
    }

    previous: dict[str, Any] | None = None
    if first_page != 1 or last_page != len(pages):
        reports["warnings"].append(f"A physical-page subset ({first_page}–{last_page}) was selected; inspect boundary continuations and task scope exclusions.")
    for pdf_page, page_text in enumerate(pages, start=1):
        if pdf_page < first_page or pdf_page > last_page:
            continue
        page_had_text = False
        page_block_count = 0
        for page_block, block in blocks_on_page(page_text):
            page_had_text = True
            page_block_count = page_block
            source_id = f"U{len(units) + 1:06d}"
            unit: dict[str, Any] = {
                "schema_version": SCHEMA,
                "source_id": source_id,
                "sequence": len(units) + 1,
                "source_file": str(source_path),
                "pdf_page_start": pdf_page,
                "pdf_page_end": pdf_page,
                "printed_page": printed_pages.get(pdf_page),
                "page_block": page_block,
                "source_text": block,
                "source_sha256": sha256_bytes(block.encode("utf-8")),
                "character_count": len(block),
                "possible_continuation_of": None,
            }
            if previous and previous["pdf_page_end"] == pdf_page - 1 and looks_like_continuation(previous["source_text"], block):
                unit["possible_continuation_of"] = previous["source_id"]
                reports["continuation_candidates"].append({"source_id": source_id, "previous_source_id": previous["source_id"]})
            if layout_space_warning(block):
                reports["layout_whitespace_units"].append(source_id)
            units.append(unit)
            previous = unit
        if not page_had_text:
            reports["empty_pdf_pages"].append(pdf_page)
        if page_block_count == 0 and page_text.strip():
            raise ValueError(f"Internal segmentation error on PDF page {pdf_page}")

    if reports["empty_pdf_pages"]:
        reports["warnings"].append("Some PDF pages yielded no text; inspect whether they are blank, images, tables, equations, or failed extraction.")
    if reports["replacement_glyph_count"]:
        reports["warnings"].append("Unicode replacement glyphs were preserved; do not silently infer their original characters.")
    if reports["layout_whitespace_units"]:
        reports["warnings"].append("Large internal whitespace groups may indicate columns or table layout; inspect page rendering before selecting reading order.")
    if reports["continuation_candidates"]:
        reports["warnings"].append("Potential cross-page continuations need confirmation; do not merge away source IDs or duplicate translation.")
    if not units:
        reports["warnings"].append("No translatable text units were extracted. OCR or another actual PDF reader is required; this is not an empty paper.")
    reports["source_unit_count"] = len(units)
    reports["status"] = "ready" if units else "needs_ocr_or_extraction"

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with manifest_path.open("w", encoding="utf-8", newline="\n") as handle:
        for unit in units:
            handle.write(json.dumps(unit, ensure_ascii=False) + "\n")
    report_path.write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return reports


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Actual UTF-8 pdftotext/OCR extraction")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--printed-pages", type=Path, help="Optional JSON map: PDF page number -> printed page label")
    parser.add_argument("--pdf-page-start", type=int, help="First physical PDF page to include, starting from 1")
    parser.add_argument("--pdf-page-end", type=int, help="Last physical PDF page to include, inclusive")
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = build(args.source, args.manifest, args.report, args.printed_pages, args.pdf_page_start, args.pdf_page_end)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        print(f"prepare_segments.py: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"status": report["status"], "source_units": report["source_unit_count"], "warnings": len(report["warnings"]), "manifest": str(args.manifest), "report": str(args.report)}, ensure_ascii=False))
    return 0 if report["source_unit_count"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
