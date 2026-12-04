#!/usr/bin/env python3
"""Compare a local publish manifest with an external execution status export."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from _harness import atomic_text, markdown_cell, read_json
from _publish_manifest import LABELS, case_id, load_manifest, manifest_target


REMOTE_STATUS = {
    "Pass": "EXECUTED_PASS",
    "Failure": "EXECUTED_FAIL",
    "Blocked": "BLOCKED",
    "Skip": "SKIPPED",
    "Prepare": "NOT_EXECUTED",
}


def remote_cases(data: Any, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    for target in ("plan", "project"):
        bound = manifest_target(manifest, target)
        if bound and (not isinstance(data, dict) or data.get(f"{target}_id") != bound):
            raise ValueError(f"remote status {target} differs from manifest")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("cases"), list):
            return data["cases"]
        payload = data.get("data")
        if isinstance(payload, dict) and isinstance(payload.get("listObject"), list):
            return payload["listObject"]
        if isinstance(payload, list):
            return payload
    raise ValueError("remote status must contain a case list")


def compare(manifest: dict[str, Any], remote: list[dict[str, Any]], account: str) -> tuple[str, int]:
    by_number = {}
    for item in remote:
        if not isinstance(item, dict):
            raise ValueError("invalid remote result")
        number = str(item.get("num") or item.get("case_id") or item.get("caseId") or "")
        if not number or number in by_number:
            raise ValueError("remote case ID missing or duplicated")
        by_number[number] = item

    rows = []
    differences = 0
    seen: set[str] = set()
    for case in manifest["cases"]:
        number = case_id(case)
        if number in seen:
            raise ValueError(f"{number}: duplicate local case ID")
        seen.add(number)
        disposition = case.get("disposition")
        if not isinstance(disposition, str) or disposition not in LABELS:
            raise ValueError(f"{number}: invalid local execution disposition")
        item = by_number.get(number)
        status = item.get("status") if item is not None else None
        remote_disposition = REMOTE_STATUS.get(status) if isinstance(status, str) else None
        notes = []
        if item is None:
            notes.append("远端缺少用例")
        elif remote_disposition != disposition:
            notes.append("状态差异" if remote_disposition else "外部状态未映射")
        if notes:
            differences += 1
        executor = str(item.get("executor") or "") if item else ""
        executor_name = str((item or {}).get("executorName") or executor or "-")
        if account and executor and executor != account:
            notes.append("其他执行人")
        remote_label = LABELS.get(
            remote_disposition, "未找到" if item is None else str(status or "未返回状态")
        )
        rows.append((number, case.get("title", ""), LABELS[disposition],
                     remote_label, executor_name, "、".join(notes) or "-"))

    lines = [
        "# 本地与外部状态对账",
        "",
        f"- 本地用例: {len(rows)}",
        f"- 外部用例: {len(remote)}",
        f"- 清单内差异: {differences}",
        "",
        "| 用例 | 名称 | 本地 | 外部 | 外部执行人 | 差异 |",
        "|---|---|---|---|---|---|",
    ]
    lines.extend("| " + " | ".join(markdown_cell(value) for value in row) + " |" for row in rows)
    return "\n".join(lines) + "\n", differences


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--remote", required=True, type=Path)
    parser.add_argument("--executor", default="")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    try:
        manifest = load_manifest(args.manifest)
        report, differences = compare(
            manifest, remote_cases(read_json(args.remote), manifest), args.executor
        )
        if args.output:
            atomic_text(args.output, report)
    except (OSError, ValueError) as error:
        print(f"reconcile-results: {error}", file=sys.stderr)
        return 2
    print(report, end="")
    return int(args.strict and differences > 0)


if __name__ == "__main__":
    raise SystemExit(main())
