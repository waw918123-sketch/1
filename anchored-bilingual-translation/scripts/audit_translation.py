#!/usr/bin/env python3
"""Audit source-target alignment, preserve risk tokens, and render bilingual text.

A successful audit is a mechanical consistency result, not proof of translation
quality or semantic equivalence. Use actual source evidence for final review.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable
import json
from pathlib import Path
import re
import sys
from typing import Any

STATUSES = {"translated", "needs_review", "untranslatable", "preserved"}
NUMBER = r"[+\-−±]?(?:\d+(?:,\d{3})+|\d+|\.\d+)(?:\.\d+)?(?:[eE][+\-−]?\d+)?%?"
PATTERNS = {
    "numbers": re.compile(rf"(?<![\w.]){NUMBER}"),
    "measurements": re.compile(
        rf"(?<![\w.])(?:{NUMBER})[\t ]*(?:%|°[CF]|Å|μ[mgl]|nm|pm|mm|cm|km|[munp]?mol(?:/L)?|[munp]?M|[kMGT]?Hz|[kmunp]?g|kDa|Da|bp|kb|Mb|[munp]?m|m[lsh]|min|h|s|Pa|kPa|MPa|GPa|bar|V|mV|A|mA|W|kW|J|kJ|eV|keV|MeV|rpm|例|名|个|小时|分钟|天|年)(?![\w])"
    ),
    "citations": re.compile(
        r"\[\[cite:[^\]]+\]\]|\\(?:cite\w*|ref|eqref|autoref)(?:\[[^\]]*\])?\{[^{}]+\}|\[(?:\d+(?:\s*(?:,|[-–—])\s*\d+)*)\]|\([A-Z][A-Za-z'\-]+(?: et al\.?)?,\s*\d{4}[a-z]?\)"
    ),
    "cross_references": re.compile(
        r"(?:补充图|补充表|图|表|式|附录|章节|Fig(?:ure)?|Table|Eq(?:uation)?|Section|Appendix)\.?\s*[A-Za-z]?\d+(?:[.\-–—]\d+)*",
        re.IGNORECASE,
    ),
    "math_spans": re.compile(
        r"\\begin\{(?:equation\*?|align\*?|gather\*?|multline\*?|eqnarray\*?)\}.*?\\end\{(?:equation\*?|align\*?|gather\*?|multline\*?|eqnarray\*?)\}|\$\$.*?\$\$|(?<!\$)\$[^$\n]+\$(?!\$)|\\\[.*?\\\]|\\\(.*?\\\)",
        re.DOTALL,
    ),
    "persistent_identifiers": re.compile(r"https?://[^\s<>]+|\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.IGNORECASE),
}

RELATION_CHECKS = [
    ("hedge", re.compile(r"\b(?:may|might|could|possibly|potentially)\b", re.I), re.compile(r"可能|或许|也许|潜在")),
    ("negation", re.compile(r"\b(?:not|no|never|none|neither|nor)\b", re.I), re.compile(r"不|未|无|没有|并非|绝不|均非")),
    ("concession", re.compile(r"\b(?:although|though|despite|even if|even though)\b", re.I), re.compile(r"尽管|虽然|即使|即便|虽")),
    ("condition", re.compile(r"(?<!even )\bif\b|\b(?:unless|provided that|only if)\b", re.I), re.compile(r"如果|若|除非|只有|条件|当")),
    ("hedge_zh", re.compile(r"可能|或许|也许"), re.compile(r"\b(?:may|might|could|possibly|potentially)\b", re.I)),
    ("negation_zh", re.compile(r"不|未|无|没有|并非"), re.compile(r"\b(?:not|no|never|none|neither|nor)\b", re.I)),
    ("concession_zh", re.compile(r"尽管|虽然|即使|即便"), re.compile(r"\b(?:although|though|despite|even if|even though)\b", re.I)),
    ("condition_zh", re.compile(r"如果|若|除非|只有"), re.compile(r"\b(?:if|unless|provided that|only if)\b", re.I)),
]


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    text = path.read_text(encoding="utf-8-sig")
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_number}: {exc.msg}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_number}: JSONL record must be an object")
        value["__line__"] = line_number
        records.append(value)
    return records


def counter_delta(before: Counter[str], after: Counter[str]) -> dict[str, dict[str, int]]:
    return {
        "missing": {item: before[item] - after[item] for item in sorted(before - after)},
        "added": {item: after[item] - before[item] for item in sorted(after - before)},
    }


def canonical_cross_reference(value: str) -> str:
    result = value.strip().lower().replace(" ", "")
    replacements = [
        ("补充图", "fig"), ("补充表", "table"), ("figure", "fig"), ("fig.", "fig"),
        ("图", "fig"), ("table", "table"), ("表", "table"), ("equation", "eq"),
        ("eq.", "eq"), ("式", "eq"), ("section", "section"), ("章节", "section"),
        ("appendix", "appendix"), ("附录", "appendix"),
    ]
    for source, target in replacements:
        if result.startswith(source):
            result = target + result[len(source):]
            break
    return result


def token_counter(pattern_name: str, text: str) -> Counter[str]:
    pattern = PATTERNS[pattern_name]
    if pattern_name == "cross_references":
        return Counter(canonical_cross_reference(match.group(0)) for match in pattern.finditer(text))
    return Counter(match.group(0) for match in pattern.finditer(text))


def literal_count(text: str, phrase: str) -> int:
    if not phrase:
        return 0
    if re.fullmatch(r"[A-Za-z0-9_ .+\-]+", phrase):
        left = r"(?<![A-Za-z0-9_])" if re.match(r"[A-Za-z0-9_]", phrase) else ""
        right = r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]$", phrase) else ""
        return len(re.findall(left + re.escape(phrase) + right, text, re.IGNORECASE))
    return text.count(phrase)


def add_error(errors: list[dict[str, Any]], source_id: str, kind: str, **details: Any) -> None:
    errors.append({"severity": "error", "source_id": source_id, "kind": kind, **details})


def add_review(reviews: list[dict[str, Any]], source_id: str, kind: str, **details: Any) -> None:
    reviews.append({"severity": "review", "source_id": source_id, "kind": kind, **details})


def check_tokens(source_id: str, source: str, target: str, reviews: list[dict[str, Any]]) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    for name in PATTERNS:
        before = token_counter(name, source)
        after = token_counter(name, target)
        delta = counter_delta(before, after)
        different = bool(delta["missing"] or delta["added"])
        checks[name] = {"status": "review" if different else "pass", **delta}
        if different:
            add_review(reviews, source_id, f"{name}_changed", **delta)
    return checks


def check_glossary(source_id: str, source: str, target: str, glossary: dict[str, Any], errors: list[dict[str, Any]], reviews: list[dict[str, Any]]) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    if not isinstance(glossary, dict) or not isinstance(glossary.get("terms", []), list):
        raise ValueError("Glossary must be an object with a terms array")
    for index, term in enumerate(glossary.get("terms", []), start=1):
        if not isinstance(term, dict):
            raise ValueError(f"Glossary term {index} must be an object")
        source_term = term.get("source", "")
        target_term = term.get("target", "")
        forbidden = term.get("forbidden_target", [])
        scope = term.get("scope", "global")
        if not all(isinstance(value, str) for value in (source_term, target_term, scope)) or not isinstance(forbidden, list):
            raise ValueError(f"Glossary term {index} has invalid string/array fields")
        if scope != "global" and scope and scope not in source:
            continue
        count = literal_count(source, source_term)
        if count and term.get("required", True):
            target_count = literal_count(target, target_term)
            if target_term and target_count < count:
                finding = {"source_term": source_term, "target_term": target_term, "source_count": count, "target_count": target_count, "scope": scope}
                findings.append(finding)
                add_review(reviews, source_id, "required_term_not_aligned", **finding)
        for variant in forbidden:
            if not isinstance(variant, str):
                raise ValueError(f"Glossary term {index} has non-string forbidden_target entry")
            if variant and literal_count(target, variant):
                finding = {"source_term": source_term, "forbidden_target": variant, "count": literal_count(target, variant)}
                findings.append(finding)
                add_review(reviews, source_id, "forbidden_target_term", **finding)
    protected = glossary.get("protected_exact", [])
    if not isinstance(protected, list):
        raise ValueError("Glossary protected_exact must be an array")
    for phrase in protected:
        if not isinstance(phrase, str):
            raise ValueError("protected_exact entries must be strings")
        source_count = source.count(phrase) if phrase else 0
        target_count = target.count(phrase) if phrase else 0
        if source_count > target_count:
            finding = {"protected_exact": phrase, "source_count": source_count, "target_count": target_count}
            findings.append(finding)
            add_review(reviews, source_id, "protected_exact_reduced", **finding)
    return {"status": "review" if findings else "pass", "findings": findings}


def check_relations(source_id: str, source: str, target: str, reviews: list[dict[str, Any]]) -> None:
    for name, source_pattern, target_pattern in RELATION_CHECKS:
        sources = source_pattern.findall(source)
        if sources and not target_pattern.search(target):
            add_review(reviews, source_id, f"possible_{name}_loss", source_matches=sources)


def validate_locator(record: dict[str, Any], expected: dict[str, Any], errors: list[dict[str, Any]]) -> None:
    source_id = expected["source_id"]
    locator = record.get("locator")
    if not isinstance(locator, dict):
        add_error(errors, source_id, "locator_missing")
        return
    for key in ("pdf_page_start", "pdf_page_end", "printed_page", "page_block"):
        if key not in locator:
            add_error(errors, source_id, "locator_field_missing", field=key)
        elif locator[key] != expected.get(key):
            add_error(errors, source_id, "locator_mismatch", field=key, expected=expected.get(key), actual=locator[key])
    if "source_text" in record and record["source_text"] != expected["source_text"]:
        add_error(errors, source_id, "source_text_mismatch")
    if "source_sha256" in record and record["source_sha256"] != expected["source_sha256"]:
        add_error(errors, source_id, "source_hash_mismatch")


def normalized_evidence(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def validate_sentence_map(record: dict[str, Any], expected: dict[str, Any], errors: list[dict[str, Any]], reviews: list[dict[str, Any]]) -> None:
    source_id = record["source_id"]
    mapping = record.get("sentence_map")
    if not isinstance(mapping, list) or not mapping:
        add_error(errors, source_id, "sentence_map_missing_or_empty")
        return
    normalized_source = normalized_evidence(expected["source_text"])
    for index, item in enumerate(mapping):
        if not isinstance(item, dict) or not isinstance(item.get("source"), str) or not item["source"].strip() or not isinstance(item.get("target"), str) or not item["target"].strip():
            add_error(errors, source_id, "invalid_sentence_map_entry", entry=index)
        elif normalized_evidence(item["source"]) not in normalized_source:
            add_review(reviews, source_id, "sentence_map_source_not_found", entry=index, quote=item["source"])


def audit(manifest: list[dict[str, Any]], alignment: list[dict[str, Any]], glossary: dict[str, Any]) -> dict[str, Any]:
    expected: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    for item in manifest:
        source_id = item.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            raise ValueError("Every manifest unit needs nonempty source_id")
        if source_id in expected:
            raise ValueError(f"Duplicate manifest source_id: {source_id}")
        if not isinstance(item.get("source_text"), str):
            raise ValueError(f"Manifest unit {source_id} lacks source_text")
        expected[source_id] = item

    by_id: dict[str, dict[str, Any]] = {}
    duplicates: list[str] = []
    orphans: list[str] = []
    seen_order: list[str] = []
    for record in alignment:
        source_id = record.get("source_id", "<missing>")
        if not isinstance(source_id, str) or not source_id:
            add_error(errors, "<missing>", "alignment_source_id_missing", line=record.get("__line__"))
            continue
        seen_order.append(source_id)
        if source_id in by_id:
            duplicates.append(source_id)
            add_error(errors, source_id, "duplicate_translation_unit", line=record.get("__line__"))
            continue
        if source_id not in expected:
            orphans.append(source_id)
            add_error(errors, source_id, "orphan_translation_unit")
            continue
        by_id[source_id] = record

    filtered_order = [source_id for source_id in seen_order if source_id in expected and source_id not in duplicates]
    expected_order = [source_id for source_id in expected if source_id in by_id]
    order_matches = filtered_order == expected_order
    if not order_matches:
        add_error(errors, "<document>", "translation_order_mismatch", expected=expected_order, actual=filtered_order)

    unit_checks: list[dict[str, Any]] = []
    status_counts = Counter()
    for source_id, source_unit in expected.items():
        source_text = source_unit["source_text"]
        record = by_id.get(source_id)
        if record is None:
            add_error(errors, source_id, "missing_translation_unit")
            status_counts["missing"] += 1
            unit_checks.append({"source_id": source_id, "status": "missing"})
            continue
        status = record.get("status")
        if status not in STATUSES:
            add_error(errors, source_id, "invalid_status", actual=status)
            status = "invalid"
        status_counts[status] += 1
        target = record.get("target")
        if not isinstance(target, str):
            add_error(errors, source_id, "target_not_string")
            target = ""
        if status != "untranslatable" and not target.strip():
            add_error(errors, source_id, "target_empty")
        uncertainties = record.get("uncertainties")
        if not isinstance(uncertainties, list):
            add_error(errors, source_id, "uncertainties_not_array")
            uncertainties = []
        if status in {"needs_review", "untranslatable"} and not uncertainties:
            add_error(errors, source_id, "review_or_untranslatable_without_uncertainty")
        note = record.get("translation_note")
        if not isinstance(note, str) or not note.strip():
            add_error(errors, source_id, "translation_note_missing")
        validate_locator(record, source_unit, errors)
        validate_sentence_map(record, source_unit, errors, reviews)
        checks = check_tokens(source_id, source_text, target, reviews)
        checks["terminology"] = check_glossary(source_id, source_text, target, glossary, errors, reviews)
        check_relations(source_id, source_text, target, reviews)
        unit_checks.append({"source_id": source_id, "status": status, "checks": checks})

    has_unresolved_units = bool(status_counts["needs_review"] or status_counts["untranslatable"])
    status_value = "fail" if errors else ("review" if reviews or has_unresolved_units else "pass")
    return {
        "schema_version": "anchored-translation-audit/v1",
        "tool": "audit_translation.py",
        "tool_version": "1.0",
        "status": status_value,
        "ready_for_completion": not errors and not has_unresolved_units,
        "coverage": {
            "source_units": len(expected),
            "alignment_records": len(alignment),
            "recognized_units": len(by_id),
            **dict(status_counts),
            "missing_ids": [source_id for source_id in expected if source_id not in by_id],
            "duplicate_ids": duplicates,
            "orphan_ids": orphans,
            "order_matches": order_matches,
        },
        "errors": errors,
        "review_flags": reviews,
        "unit_checks": unit_checks,
        "limitations": [
            "Mechanical token equality and glossary matches do not prove semantic equivalence or natural translation.",
            "Negation/hedge/concession/condition rules are review heuristics, not automatic errors.",
            "Reading order, OCR glyphs, dehyphenation, image formulas, and table structure require source-layout review.",
        ],
    }


def page_label(value: Any) -> str:
    return "未知" if value is None or value == "" else str(value)


def render_bilingual(manifest: list[dict[str, Any]], alignment: list[dict[str, Any]], destination: Path, title: str) -> None:
    by_id = {record.get("source_id"): record for record in alignment if isinstance(record.get("source_id"), str)}
    chunks = [
        f"# {title}",
        "",
        "<!-- Generated from source-units.jsonl and alignment.jsonl. IDs and source text are retained for evidence review. -->",
        "",
    ]
    for unit in manifest:
        source_id = unit["source_id"]
        record = by_id.get(source_id, {})
        status = record.get("status", "missing")
        locator = (
            f"PDF 第 {unit.get('pdf_page_start')}–{unit.get('pdf_page_end')} 页；"
            f"印刷页 {page_label(unit.get('printed_page'))}；页内块 {unit.get('page_block')}；"
            f"源哈希 `{unit.get('source_sha256')}`"
        )
        chunks.extend([f"## {source_id}", "", f"**定位**：{locator}  ", f"**状态**：{status}", "", "### 原文", "", unit["source_text"], "", "### 译文", ""])
        target = record.get("target", "")
        chunks.append(target if isinstance(target, str) and target.strip() else "**【未翻译：见审计与不确定性记录】**")
        note = record.get("translation_note", "")
        chunks.extend(["", "**译注**：" + (note if isinstance(note, str) and note.strip() else "未提供。"), ""])
        uncertainties = record.get("uncertainties", [])
        if uncertainties:
            chunks.extend(["**不确定项**：", "", "```json", json.dumps(uncertainties, ensure_ascii=False, indent=2), "```", ""])
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(chunks).rstrip() + "\n", encoding="utf-8")


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--alignment", type=Path, required=True)
    parser.add_argument("--glossary", type=Path)
    parser.add_argument("--bilingual", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--title", default="科研文献双语对照译文")
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        manifest = read_jsonl(args.manifest)
        alignment = read_jsonl(args.alignment)
        glossary = read_json(args.glossary) if args.glossary else {"terms": [], "protected_exact": []}
        report = audit(manifest, alignment, glossary)
        render_bilingual(manifest, alignment, args.bilingual, args.title)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        print(f"audit_translation.py: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"status": report["status"], "coverage": report["coverage"], "errors": len(report["errors"]), "review_flags": len(report["review_flags"]), "report": str(args.report), "bilingual": str(args.bilingual)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
