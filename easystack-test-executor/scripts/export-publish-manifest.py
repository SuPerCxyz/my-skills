#!/usr/bin/env python3
"""Export a system-neutral publish manifest from a result root."""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from _harness import atomic_json, read_json, safe_component
from _publish_manifest import IMAGE_SUFFIXES, LABELS, STATUS_TO_DISPOSITION, image_path
from _run_validation import checked_results
from _validation import Findings, disposition_error, disposition_of


CAPTION_PREFIX = re.compile(
    r"^(?:步骤)?\s*(\d+)(?:[a-zA-Z])?(?:[._-](\d+))?[\s._-]*(.*)$"
)
FIGURE = re.compile(
    r"\*\*图\s*(\d+)(?:-(\d+))?\s+(.+?)\*\*\s*\n+\s*<p[^>]*>\s*"
    r'<img[^>]+src="([^"]+)"',
    re.MULTILINE,
)
MARKDOWN_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")


def confined(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"path outside the result directory: {path}")
    return resolved


def caption_from_name(path: Path) -> tuple[int, str]:
    stem = path.stem.strip()
    match = CAPTION_PREFIX.match(stem)
    if match and int(match.group(1)) <= 200:
        number = max(1, int(match.group(1)))
        caption = (match.group(3) or stem).strip(" ._-")
    else:
        number, caption = 1, stem
    return number, re.sub(r"[_\s]+", " ", caption).strip()


def numbered_steps(images: list[tuple[int, str, str]]) -> list[dict[str, Any]]:
    ordered = sorted(images, key=lambda item: item[0])
    return [
        {"step": index, "caption": caption, "image": image}
        for index, (_, caption, image) in enumerate(ordered, 1)
    ]


def screenshots(case_root: Path, root: Path) -> list[dict[str, Any]]:
    nested = confined(case_root / "screenshots", root)
    directory = nested if nested.is_dir() else case_root
    if not directory.is_dir():
        return []
    candidates = sorted(
        item for item in directory.iterdir()
        if item.suffix.lower() in IMAGE_SUFFIXES and item.is_file()
    )
    images = [item for item in candidates if item.name.startswith("步骤")] or candidates
    return numbered_steps([
        (*caption_from_name(item), str(confined(item, root).relative_to(root))) for item in images
    ])


def report_steps(case_root: Path, root: Path) -> list[dict[str, Any]]:
    path = confined(case_root / "result.md", root)
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    figures = [
        (int(number), caption.strip(), image)
        for number, _, caption, image in FIGURE.findall(text)
    ]
    markdown = [(*caption_from_name(Path(alt or image)), image)
                for alt, image in MARKDOWN_IMAGE.findall(text)]
    steps = []
    for number, caption, image in figures or markdown:
        source = confined(case_root / image, root)
        if source.suffix.lower() in IMAGE_SUFFIXES and source.is_file():
            steps.append((number, caption, str(source.relative_to(root))))
    return numbered_steps(steps)


def publication_case(
    case_id: str, title: Any, disposition: Any, evidence: dict[str, Any],
    steps: list[dict[str, Any]], source: str,
) -> dict[str, Any]:
    if not isinstance(disposition, str) or disposition not in LABELS:
        raise ValueError(f"{case_id}: invalid {source} execution disposition")
    return {
        "case_id": case_id,
        "title": title,
        "status": LABELS[disposition],
        "disposition": disposition,
        "executor": evidence.get("executor", ""),
        "defect": evidence.get("defect", ""),
        "notes": evidence.get("notes", ""),
        "sources": [source],
        "steps": steps,
    }


def read_external(
    case_id: str, case_root: Path, root: Path, manual_title: str | None
) -> dict[str, Any] | None:
    path = confined(case_root / "external-evidence.json", root)
    legacy = confined(case_root / "publish-case.json", root)
    if path.is_file() and legacy.is_file():
        raise ValueError(f"{case_id}: multiple external evidence files")
    if not path.is_file() and legacy.is_file():
        path = legacy
    if not path.is_file():
        return None
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"{case_id}: external evidence must be a JSON object")
    if path == legacy:
        declared = data.get("case_id", case_id)
        version = data.get("schema_version", 1)
    else:
        declared = data.get("case_id")
        version = data.get("schema_version")
    if type(version) is not int or version != 1 or declared != case_id:
        raise ValueError(f"{case_id}: external evidence version or case ID differs")
    title = data.get("title") or ((manual_title or case_id) if path == legacy else None)
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"{case_id}: external evidence requires a title")
    if not isinstance(data.get("steps"), list):
        raise ValueError(f"{case_id}: external evidence steps must be an array")
    if path == legacy:
        data = {**data, **{key: str(data.get(key) or "") for key in ("notes", "defect", "executor")}}
    elif not isinstance(data.get("executor", ""), str):
        raise ValueError(f"{case_id}: external evidence executor must be a string")
    error = disposition_error(data.get("disposition"), data.get("notes", ""), data.get("defect", ""))
    if error:
        raise ValueError(f"{case_id}: {error}")
    steps = []
    for index, step in enumerate(data["steps"], 1):
        if (
            not isinstance(step, dict)
            or type(step.get("step")) is not int
            or step["step"] != index
            or not isinstance(step.get("caption"), str)
        ):
            raise ValueError(f"{case_id}: invalid external step {index}")
        source = image_path(root if path == legacy else case_root, step.get("image"))
        steps.append({
            "step": index,
            "caption": step["caption"],
            "image": str(source.relative_to(root)),
        })
    return publication_case(case_id, title, data.get("disposition"), data, steps, "external")


def merge_case(cases: dict[str, dict[str, Any]], entry: dict[str, Any]) -> None:
    case_id = entry["case_id"]
    current = cases.get(case_id)
    if current is None:
        cases[case_id] = entry
        return
    overlap = set(current["sources"]) & set(entry["sources"])
    if overlap:
        raise ValueError(f"{case_id}: duplicate {'/'.join(sorted(overlap))} case evidence")
    for field in ("title", "disposition", "steps", "notes", "defect", "executor"):
        first, second = current[field], entry[field]
        if first and second and first != second:
            raise ValueError(
                f"{case_id}: conflicting {field} between "
                f"{'/'.join(current['sources'])} and {'/'.join(entry['sources'])} evidence"
            )
        if not first:
            current[field] = second
    current["sources"].extend(entry["sources"])


def build_manifest(
    root: Path,
    only: set[str],
    plan: dict[str, str],
    project: dict[str, str],
    caption_map: dict[str, Any],
) -> dict[str, Any]:
    cases: dict[str, dict[str, Any]] = {}
    withheld = []
    contract_file = confined(root / "execution-contract.json", root)
    status_file = confined(root / "execution-status.json", root)
    manual_rows: dict[str, dict[str, Any]] = {}
    case_dirs = {}
    case_parent = confined(root / "cases", root)
    if case_parent.is_dir():
        for directory in sorted(case_parent.iterdir()):
            if directory.is_dir() and any(
                (directory / name).is_file() for name in ("external-evidence.json", "publish-case.json")
            ):
                case_dirs[safe_component(directory.name, "case ID")] = confined(directory, root)
    if status_file.is_file():
        raw = read_json(status_file)
        if not isinstance(raw, dict) or not isinstance(raw.get("rows"), list):
            raise ValueError("execution-status.json must contain rows")
        for row in raw["rows"]:
            if not isinstance(row, dict):
                raise ValueError("invalid execution-status.json row")
            case_id = safe_component(str(row.get("num") or row.get("case_id") or ""), "case ID")
            if only and case_id not in only:
                continue
            if case_id in manual_rows:
                raise ValueError(f"{case_id}: duplicate manual case evidence")
            manual_rows[case_id] = row
            result_dir = row.get("resultDir")
            default = confined(case_parent / case_id, root)
            if result_dir and result_dir not in {"—", "-"}:
                directory = confined(root / result_dir, root)
                previous = case_dirs.get(case_id)
                if directory.is_dir():
                    if previous and previous != directory and any(
                        (previous / name).is_file() for name in ("external-evidence.json", "publish-case.json")
                    ):
                        raise ValueError(f"{case_id}: more than one external evidence directory")
                    case_dirs[case_id] = directory
            case_dirs.setdefault(case_id, default)

    for case_id, directory in case_dirs.items():
        if not only or case_id in only:
            external = read_external(case_id, directory, root, manual_rows.get(case_id, {}).get("name"))
            if external:
                merge_case(cases, external)
    for case_id, row in manual_rows.items():
        case_root = case_dirs[case_id]
        legacy = {
            "notes": str(row.get("note") or row.get("notes") or ""),
            "defect": str(row.get("defect") or ""),
            "executor": str(row.get("executor") or ""),
        }
        title = row.get("name") or ("" if case_id in cases else case_id)
        steps = [] if case_id in cases else screenshots(case_root, root)
        entry = publication_case(
            case_id, title, STATUS_TO_DISPOSITION.get(row.get("status")),
            legacy, steps, "manual",
        )
        merge_case(cases, entry)

    if contract_file.is_file():
        findings = Findings()
        results = checked_results(root, findings, allow_partial=True, check_state_cache=False)
        if findings.errors:
            raise ValueError("V3 evidence validation failed: " + "; ".join(findings.errors))
        for case in results:
            case_id = case["case_id"]
            if only and case_id not in only:
                continue
            if case.get("partial_status"):
                withheld.append({
                    "case_id": case_id,
                    "phase": case["partial_phase"],
                    "reason": case["partial_reason"],
                })
                if case_id in cases:
                    raise ValueError(f"{case_id}: unfinished V3 case conflicts with other evidence")
                continue
            case_root = confined(case_parent / case_id, root)
            steps = report_steps(case_root, root) or screenshots(case_root, root)
            merge_case(cases, publication_case(
                case_id, case["title"], disposition_of(case), case, steps, "v3",
            ))

    for case_id, case in cases.items():
        entries = caption_map.get(case_id)
        if entries is None:
            continue
        if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
            raise ValueError(f"{case_id}: invalid caption map")
        case["steps"] = [
            {
                "step": item.get("step"),
                "caption": item.get("caption"),
                "image": str(image_path(root, item.get("image") or item.get("file")).relative_to(root)),
            }
            for item in entries
        ]
    missing = only - cases.keys() - {item["case_id"] for item in withheld}
    if missing:
        raise ValueError("requested cases not found: " + ", ".join(sorted(missing)))
    if not cases and not withheld:
        raise ValueError("no execution results or external evidence found")
    sources = {source for case in cases.values() for source in case["sources"]}
    if withheld:
        sources.add("v3")
    return {
        "schema_version": 1,
        "generated_local": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": {"kind": next(iter(sources)) if len(sources) == 1 else "mixed", "root": str(root)},
        "project": project,
        "plan": plan,
        "cases": [cases[key] for key in sorted(cases)],
        "withheld_cases": withheld,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--result-root", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--plan-id", default="")
    parser.add_argument("--plan-name", default="")
    parser.add_argument("--project-id", default="")
    parser.add_argument("--project-name", default="")
    parser.add_argument("--only", default="", help="逗号分隔的用例编号")
    parser.add_argument("--caption-map", type=Path, help="用例编号到截图和说明的 JSON 映射")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    root = args.result_root.resolve()
    output = args.output or root / "publish" / "manifest.json"
    only = {item.strip() for item in args.only.split(",") if item.strip()}
    try:
        if output.is_symlink():
            raise ValueError("manifest output must not be a symlink")
        if not args.output or output.absolute().is_relative_to(root):
            confined(output, root)
        if output.exists() and not args.force:
            raise ValueError(f"{output} exists; use --force")
        caption_map = read_json(args.caption_map) if args.caption_map else {}
        if not isinstance(caption_map, dict):
            raise ValueError("caption map must be a JSON object")
        manifest = build_manifest(
            root, only,
            {"id": args.plan_id, "name": args.plan_name},
            {"id": args.project_id, "name": args.project_name},
            caption_map,
        )
        atomic_json(output, manifest)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"export-publish-manifest: {error}", file=sys.stderr)
        return 2
    images = sum(len(case["steps"]) for case in manifest["cases"])
    print(f"export-publish-manifest: cases={len(manifest['cases'])} "
          f"withheld={len(manifest['withheld_cases'])} images={images} output={output}")
    for case in manifest["withheld_cases"]:
        print(f"  {case['case_id']}: {case['phase']} {case['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
