#!/usr/bin/env python3
"""Validate common result.json output contracts and declared artifact paths.

Supported contracts include JSON-Schema-like required/properties declarations,
required_fields/fields lists, and top-level files declarations. Unsupported
contract constructs are reported as warnings for manual inspection.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import json
import os
from pathlib import Path
import sys
from typing import Any

TYPE_MAP: dict[str, type | tuple[type, ...]] = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "number": (int, float),
    "integer": int,
    "null": type(None),
}


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def path_parts(path: str) -> list[str]:
    return [part for part in path.split(".") if part]


def value_at_path(value: Any, parts: list[str]) -> tuple[bool, Any]:
    current = value
    for part in parts:
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def required_item(value: Any) -> tuple[str, str | None] | None:
    if isinstance(value, str):
        return value, None
    if isinstance(value, dict):
        name = value.get("path", value.get("name", value.get("key")))
        expected = value.get("type")
        if isinstance(name, str) and (expected is None or isinstance(expected, str)):
            return name, expected
    return None


def validate_type(value: Any, expected: str, location: str, errors: list[str]) -> None:
    if expected not in TYPE_MAP:
        return
    python_type = TYPE_MAP[expected]
    valid = isinstance(value, python_type)
    if expected in {"number", "integer"} and isinstance(value, bool):
        valid = False
    if not valid:
        errors.append(f"{location} must be {expected}")


def validate_schema(value: Any, schema: dict[str, Any], location: str, errors: list[str], warnings: list[str]) -> None:
    expected = schema.get("type")
    if isinstance(expected, str):
        validate_type(value, expected, location, errors)
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        errors.append(f"{location} is not in the declared enum")
    if "properties" in schema and not isinstance(schema["properties"], dict):
        warnings.append(f"{location}: properties is not an object and was not validated")
        return
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if not isinstance(required, list):
        warnings.append(f"{location}: required is not an array and was not validated")
        required = []
    if isinstance(value, dict):
        for name in required:
            if not isinstance(name, str):
                continue
            found = value_at_path(value, path_parts(name))[0] if "." in name else name in value
            if not found:
                errors.append(f"Missing required field: {location}.{name}" if location != "result" else f"Missing required field: {name}")
        for name, child_schema in properties.items():
            if name not in value or not isinstance(child_schema, dict):
                continue
            child_location = f"{location}.{name}" if location != "result" else name
            validate_schema(value[name], child_schema, child_location, errors, warnings)
        if schema.get("additionalProperties") is False:
            extras = sorted(set(value) - set(properties))
            if extras:
                errors.append(f"{location}: undeclared additional fields: {', '.join(extras)}")
    elif properties or required:
        errors.append(f"{location} must be object")


def declared_result_schema(case: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    contract = case.get("output_contract", case.get("outputContract"))
    warnings: list[str] = []
    if contract is None:
        return {"type": "object", "required": ["case_id"], "properties": {"case_id": {"type": "string"}}}, ["No output_contract found; only the fallback case_id requirement was validated."]
    if isinstance(contract, str):
        return None, ["String output_contract requires manual interpretation."]
    if isinstance(contract, list):
        contract = {"required_fields": contract}
    if not isinstance(contract, dict):
        return None, ["Unrecognized output_contract root requires manual interpretation."]
    for key in ("result_json", "result"):
        if isinstance(contract.get(key), dict):
            candidate = contract[key]
            if any(name in candidate for name in ("properties", "required", "required_fields", "fields")):
                contract = candidate
                break

    schema: dict[str, Any] = {"type": "object", "properties": {}}
    if isinstance(contract.get("properties"), dict):
        schema["properties"] = contract["properties"]
        schema["required"] = contract.get("required", [])
        if "additionalProperties" in contract:
            schema["additionalProperties"] = contract["additionalProperties"]
        return schema, warnings

    declarations = contract.get("required_fields", contract.get("requiredFields", contract.get("fields", contract.get("required"))))
    if declarations is None:
        return None, ["Dictionary output_contract has no recognized required/properties declaration; inspect it manually."]
    if not isinstance(declarations, list):
        return None, ["Required-fields declaration is not an array; inspect it manually."]
    required: list[str] = []
    for index, item in enumerate(declarations, start=1):
        parsed = required_item(item)
        if parsed is None:
            warnings.append(f"Unsupported required-field declaration at index {index}")
            continue
        dotted, expected = parsed
        required.append(dotted)
        if expected:
            schema["properties"][dotted] = {"type": expected}
    schema["required"] = required
    return schema, warnings


def validate_dotted_declarations(result: dict[str, Any], schema: dict[str, Any], errors: list[str]) -> None:
    properties = schema.get("properties", {})
    for dotted, child_schema in properties.items():
        if "." not in dotted:
            continue
        found, value = value_at_path(result, path_parts(dotted))
        if found and isinstance(child_schema, dict) and isinstance(child_schema.get("type"), str):
            validate_type(value, child_schema["type"], dotted, errors)


def artifact_path(raw_path: str, output_root: Path) -> Path:
    posix_prefix = "/app/output/"
    if raw_path == "/app/output":
        return output_root
    if raw_path.startswith(posix_prefix):
        return output_root.joinpath(*raw_path[len(posix_prefix):].split("/"))
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else output_root / candidate


def is_within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([str(path.resolve()), str(root.resolve())]) == str(root.resolve())
    except (OSError, ValueError):
        return False


def looks_like_path(value: str) -> bool:
    return "/" in value or "\\" in value or "." in Path(value).name


def artifact_entries(value: Any, location: str) -> Iterable[tuple[str, str]]:
    if isinstance(value, str):
        if looks_like_path(value) and "://" not in value:
            yield location, value
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from artifact_entries(child, f"{location}[{index}]")
    elif isinstance(value, dict):
        candidate = value.get("path", value.get("file"))
        if isinstance(candidate, str):
            yield from artifact_entries(candidate, location)
        else:
            for key, child in value.items():
                yield from artifact_entries(child, f"{location}.{key}")


def validate_artifacts(value: Any, output_root: Path, errors: list[str], location: str = "result") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            child_location = f"{location}.{key}"
            if key in {"artifacts", "deliverables", "files", "previews"}:
                for item_location, raw_path in artifact_entries(child, child_location):
                    target = artifact_path(raw_path, output_root)
                    if not is_within(target, output_root):
                        errors.append(f"{item_location}: artifact path escapes the output root")
                    elif not target.is_file():
                        errors.append(f"{item_location}: artifact does not exist: {raw_path}")
                    elif target.stat().st_size == 0:
                        errors.append(f"{item_location}: artifact is empty: {raw_path}")
            elif isinstance(child, (dict, list)):
                validate_artifacts(child, output_root, errors, child_location)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            if isinstance(child, (dict, list)):
                validate_artifacts(child, output_root, errors, f"{location}[{index}]")


def validate_declared_files(case: dict[str, Any], output_root: Path, errors: list[str]) -> None:
    contract = case.get("output_contract", case.get("outputContract"))
    if not isinstance(contract, dict) or not isinstance(contract.get("files"), list):
        return
    for index, item in enumerate(contract["files"]):
        parsed = required_item(item)
        if parsed is None:
            continue
        raw_path = parsed[0]
        target = artifact_path(raw_path, output_root)
        if not is_within(target, output_root) or not target.is_file() or target.stat().st_size == 0:
            errors.append(f"Declared output file missing, empty, or outside output root at files[{index}]: {raw_path}")


def build_validation(case: dict[str, Any], result: Any, output_root: Path) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(result, dict):
        return {"valid": False, "errors": ["result.json root must be an object"], "warnings": warnings}
    schema, schema_warnings = declared_result_schema(case)
    warnings.extend(schema_warnings)
    if schema is not None:
        validate_schema(result, schema, "result", errors, warnings)
        validate_dotted_declarations(result, schema, errors)

    expected_case_id = case.get("case_id")
    if expected_case_id is not None and result.get("case_id") != expected_case_id:
        errors.append("case_id does not exactly match case.json")
    elif expected_case_id is None:
        warnings.append("case.json has no top-level case_id; exact case_id matching was not available")

    validate_artifacts(result, output_root, errors)
    validate_declared_files(case, output_root, errors)
    return {
        "tool": "validate_result.py",
        "tool_version": "1.0",
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "note": "Schema support is deliberately limited; manually inspect every warning and the original output_contract.",
    }


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        case = read_json(args.case)
        result = read_json(args.result)
        if not isinstance(case, dict):
            raise ValueError("case.json root must be an object")
        report = build_validation(case, result, args.output_root)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        print(f"validate_result.py: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["valid"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
