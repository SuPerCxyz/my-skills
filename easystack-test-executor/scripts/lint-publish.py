#!/usr/bin/env python3
"""Lint a publish manifest before uploading it to an external system."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from _harness import atomic_text
from _publish_manifest import inspect_manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--result-root", "--image-root", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--strict", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        manifest, attachments, errors = inspect_manifest(args.manifest, args.result_root)
    except (OSError, ValueError) as error:
        print(f"lint-publish: {error}", file=sys.stderr)
        return 2

    lines = [
        "# Publish Lint",
        "",
        f"- manifest: `{args.manifest}`",
        f"- cases: {len(manifest['cases'])}",
        f"- images: {sum(len(images) for images in attachments.values())}",
        f"- errors: {len(errors)}",
        "",
    ]
    if errors:
        lines += ["## Errors", "", *[f"- {error}" for error in errors], ""]
    report = "\n".join(lines) + "\n"
    if args.report:
        atomic_text(args.report, report)
    print(report, end="")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
