"""Shared validation and evidence resolution for publication inputs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from _harness import read_json, redact, safe_component
from _validation import (
    CJK, DISPOSITION_LABELS, EXECUTED_DISPOSITIONS, PLACEHOLDERS, disposition_error,
)

LABELS = {**DISPOSITION_LABELS, "EXECUTED_PASS": "通过"}
STATUS_TO_DISPOSITION = {label: disposition for disposition, label in LABELS.items()}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
FORBIDDEN = ("页面 E2E 验证通过", "页面E2E验证通过", "详见本地结果目录", "见附件")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def image_path(root: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value or "\\" in value or CONTROL.search(value):
        raise ValueError("invalid screenshot path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"screenshot path must be relative and below the result directory: {value}")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError(f"screenshot missing or outside the result directory: {value}")
    if resolved.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError(f"unsupported screenshot type: {value}")
    with resolved.open("rb") as image:
        header = image.read(8)
    signature = b"\x89PNG\r\n\x1a\n" if resolved.suffix.lower() == ".png" else b"\xff\xd8\xff"
    if not header.startswith(signature):
        raise ValueError(f"invalid screenshot file: {value}")
    return resolved


def manifest_target(manifest: dict[str, Any], target: str) -> str:
    entry = manifest.get(target, {})
    if not isinstance(entry, dict) or not isinstance(entry.get("id", ""), str):
        raise ValueError(f"invalid manifest {target}")
    return entry.get("id", "")


def load_manifest(path: Path) -> dict[str, Any]:
    data = read_json(path)
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("manifest schema_version must be 1")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("manifest cases must be a non-empty array")
    for name in ("plan", "project"):
        manifest_target(data, name)
    return data


def selected_root(path: Path, result_root: Path | None) -> Path:
    if result_root is None:
        publish_dir = path.absolute().parent
        if publish_dir.name != "publish":
            raise ValueError("use --result-root for a manifest outside the result publish directory")
        result_root = publish_dir.parent.resolve()
        if not path.resolve().is_relative_to(result_root):
            raise ValueError("manifest path escapes the selected result directory")
    return result_root.resolve()


def check_evidence_root(manifest: dict[str, Any], root: Path) -> None:
    source = manifest.get("source")
    declared = source.get("root") if isinstance(source, dict) else None
    if (
        not isinstance(declared, str)
        or not Path(declared).is_absolute()
        or Path(declared).resolve() != root
        or not root.is_dir()
    ):
        raise ValueError("manifest source root differs from the selected result directory")
    if source.get("kind") not in ("manual", "v3", "external", "mixed"):
        raise ValueError("invalid manifest source kind")


def case_id(case: Any) -> str:
    if not isinstance(case, dict) or not isinstance(case.get("case_id"), str):
        raise ValueError("invalid case ID")
    return safe_component(case["case_id"], "case ID")


def validate_case(case: dict[str, Any], root: Path) -> list[Path]:
    title = case.get("title")
    notes, defect = case.get("notes", ""), case.get("defect", "")
    disposition = case.get("disposition")
    error = disposition_error(disposition, notes, defect)
    if error:
        raise ValueError(error)
    if not isinstance(title, str) or not title.strip() or CONTROL.search(title):
        raise ValueError("title must be a non-empty line")
    if "status" in case and case["status"] != LABELS[disposition]:
        raise ValueError("status disagrees with disposition")
    if any(redact(value) != value or any(phrase in value for phrase in FORBIDDEN)
           for value in (title, notes, defect)):
        raise ValueError("title, notes or defect contains restricted text")
    steps = case.get("steps")
    if not isinstance(steps, list) or (disposition in EXECUTED_DISPOSITIONS and not steps):
        raise ValueError("steps must be an array and an executed case requires a screenshot")
    images = []
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict) or type(step.get("step")) is not int or step["step"] != index:
            raise ValueError(f"step {index}: steps must be numbered consecutively from 1")
        caption = step.get("caption")
        if (
            not isinstance(caption, str)
            or not 4 <= len(caption.strip()) <= 120
            or not CJK.search(caption)
            or CONTROL.search(caption)
            or caption.strip().lower() in PLACEHOLDERS
            or any(phrase in caption for phrase in FORBIDDEN)
            or redact(caption) != caption
        ):
            raise ValueError(f"step {index}: invalid caption, use 4-120 characters including Chinese")
        image = image_path(root, step.get("image"))
        if image in images:
            raise ValueError(f"step {index}: screenshot is already used by another step")
        images.append(image)
    return images


def inspect_manifest(
    path: Path, result_root: Path | None = None
) -> tuple[dict[str, Any], dict[str, list[Path]], list[str]]:
    root = selected_root(path, result_root)
    manifest = load_manifest(path)
    check_evidence_root(manifest, root)
    attachments = {}
    errors = []
    seen: set[str] = set()
    for index, case in enumerate(manifest["cases"], 1):
        label = f"case#{index}"
        try:
            label = case_id(case)
            if label in seen:
                raise ValueError("duplicate case ID")
            seen.add(label)
            attachments[label] = validate_case(case, root)
        except (OSError, ValueError) as error:
            errors.append(f"{label}: {error}")
    return manifest, attachments, errors
