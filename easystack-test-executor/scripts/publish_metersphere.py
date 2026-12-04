#!/usr/bin/env python3
"""Publish and verify execution comments for a MeterSphere test plan."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import html
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from _harness import atomic_json, object_digest, read_json, safe_component
from _publish_manifest import LABELS, inspect_manifest, manifest_target
from _validation import PLACEHOLDERS

IMAGE_URL = "/resource/md/get?fileName={name}"
FILE_NAME = re.compile(r"[a-zA-Z0-9]+\.(?:png|jpg|jpeg)")
IMAGE_LINE = re.compile(
    r"^!\[\]\(/resource/md/get\?fileName=([a-zA-Z0-9]+\.(?:png|jpg|jpeg))\)$", re.MULTILINE
)
MARKER = re.compile(r"<!-- easystack-test-executor:([a-f0-9]{64}):([a-f0-9]{64}) -->")
REQUEST_TIMEOUT = 60


class PublishError(RuntimeError):
    pass


class AuthError(PublishError):
    pass


class UncertainWrite(PublishError):
    pass


class RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect must never resend our authentication headers or turn a write into a GET.
        return None


OPENER = urllib.request.build_opener(RejectRedirect())
SETTINGS: dict[str, str] = {}


def origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
        raise ValueError("MeterSphere URL must have an HTTP(S) origin without embedded credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("MeterSphere base URL must omit query and fragment")
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def load_settings() -> dict[str, str]:
    settings = {
        "base_url": os.environ.get("METERSPHERE_BASE_URL", "").rstrip("/"),
        "session_id": os.environ.get("METERSPHERE_SESSION_ID", ""),
        "csrf_token": os.environ.get("METERSPHERE_CSRF_TOKEN", ""),
        "project_id": os.environ.get("METERSPHERE_PROJECT_ID", ""),
        "workspace_id": os.environ.get("METERSPHERE_WORKSPACE_ID", ""),
    }
    configured_origin = origin(settings["base_url"])
    state_file = os.environ.get("METERSPHERE_STATE_FILE")
    if state_file and not settings["session_id"] and not settings["csrf_token"]:
        state = read_json(Path(state_file))
        if isinstance(state, dict):
            for entry in state.get("origins", []):
                if origin(entry["origin"]) != configured_origin:
                    continue
                for item in entry.get("localStorage", []):
                    if item.get("name") == "Admin-Token":
                        token = json.loads(item["value"])
                        settings["session_id"] = token.get("sessionId", "")
                        settings["csrf_token"] = token.get("csrfToken", "")
    if not settings["session_id"] or not settings["csrf_token"]:
        raise AuthError("MeterSphere session and CSRF token are required")
    return settings


def request_for(method: str, path: str, raw: bytes | None = None) -> urllib.request.Request:
    headers = {
        "X-AUTH-TOKEN": SETTINGS["session_id"],
        "CSRF-TOKEN": SETTINGS["csrf_token"],
    }
    for setting, header in (("project_id", "PROJECT"), ("workspace_id", "WORKSPACE")):
        if SETTINGS.get(setting):
            headers[header] = SETTINGS[setting]
    return urllib.request.Request(SETTINGS["base_url"] + path, data=raw, method=method, headers=headers)


def api(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    raw: bytes | None = None,
    content_type: str | None = None,
    *,
    write: bool = False,
) -> Any:
    if body is not None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        content_type = "application/json"
    request = request_for(method, path, raw)
    request.add_header("Accept", "application/json")
    if content_type:
        request.add_header("Content-Type", content_type)

    attempts = 1 if write else 3
    for attempt in range(attempts):
        try:
            with OPENER.open(request, timeout=REQUEST_TIMEOUT) as response:
                result = json.loads(response.read())
                if not isinstance(result, dict) or not isinstance(result.get("success"), bool):
                    raise ValueError("invalid response envelope")
                return result
        except urllib.error.HTTPError as error:
            code = error.code
            invalid_session = error.headers.get("authentication-status", "").lower() == "invalid"
            error.close()
            if invalid_session or code in (401, 403):
                raise AuthError("MeterSphere rejected the session") from error
            if 300 <= code < 400:
                message = f"{method} {path}: unexpected redirect (HTTP {code})"
            else:
                message = f"{method} {path}: HTTP {code}"
            if code < 500 and code not in (408, 429) and not 300 <= code < 400:
                raise PublishError(message) from error
        except (OSError, http.client.HTTPException, ValueError):
            message = f"{method} {path}: response unavailable or invalid"
        if attempt + 1 < attempts:
            time.sleep(attempt + 1)
        elif write:
            raise UncertainWrite(message)
        else:
            raise PublishError(message)
    raise AssertionError("unreachable request loop")


def data_of(response: dict[str, Any], action: str) -> Any:
    if not response["success"]:
        raise PublishError(f"MeterSphere rejected {action}")
    return response.get("data")


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return stream_hash(stream)


def stream_hash(stream) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(256 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def verify_images(names: list[str], checksums: tuple[str, ...]) -> None:
    if len(names) != len(checksums) or len(set(names)) != len(names):
        raise PublishError("comment screenshot list differs from manifest")
    for name, checksum in zip(names, checksums):
        if not FILE_NAME.fullmatch(name):
            raise PublishError("invalid MeterSphere screenshot name")
        request = request_for("GET", IMAGE_URL.format(name=name))
        try:
            with OPENER.open(request, timeout=REQUEST_TIMEOUT) as response:
                match = 200 <= response.status < 300 and stream_hash(response) == checksum
        except (OSError, http.client.HTTPException):
            match = False
        if not match:
            raise PublishError(f"screenshot {name} is inaccessible or differs from local evidence")


def current_user() -> str:
    data = data_of(api("GET", "/track/is-login"), "session check")
    account = str(data.get("id") or "") if isinstance(data, dict) else ""
    if not account:
        raise AuthError("MeterSphere session response lacks a user identity")
    return account


def plan_cases(plan_id: str, project_id: str) -> dict[str, dict[str, Any]]:
    safe_component(plan_id, "plan ID")
    safe_component(project_id, "project ID")
    if SETTINGS.get("project_id") not in ("", None, project_id):
        raise PublishError("configured MeterSphere project differs from the selected project")
    SETTINGS["project_id"] = project_id
    cases = {}
    page = 1
    while True:
        body = {
            "components": [], "custom": False, "orders": [], "selectAll": False,
            "unSelectIds": [], "planId": plan_id, "nodeIds": [], "projectId": project_id,
        }
        data = data_of(
            api("POST", f"/track/test/plan/case/list/{page}/100", body), "plan case list"
        )
        if not isinstance(data, dict) or not isinstance(data.get("listObject"), list):
            raise PublishError("invalid MeterSphere plan case list")
        batch = data["listObject"]
        for item in batch:
            if not isinstance(item, dict):
                raise PublishError("invalid MeterSphere plan case")
            number = str(item.get("num") or "")
            if not number or number in cases:
                raise PublishError("MeterSphere returned missing or duplicate case numbers")
            cases[number] = item
        total = data.get("itemCount")
        if total is not None:
            if len(cases) >= int(total):
                return cases
            if not batch:
                raise PublishError("MeterSphere plan pagination ended before itemCount")
        elif not batch or page >= int(data.get("pageCount") or page):
            return cases
        page += 1


def upload_image(path: Path, checksum: str) -> str:
    identifier = uuid.uuid4().hex[:8]
    suffix = path.suffix.lower()
    meta = json.dumps({"id": identifier, "fileName": suffix}, separators=(",", ":"))
    boundary = "----ms" + uuid.uuid4().hex
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != checksum:
        raise PublishError("local screenshot changed after preflight")
    image_type = "png" if suffix == ".png" else "jpeg"
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="request"\r\n'
        f"Content-Type: application/json\r\n\r\n{meta}\r\n"
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
        f'filename="{identifier}{suffix}"\r\nContent-Type: image/{image_type}\r\n\r\n'
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
    name = data_of(api(
        "POST", "/track/resource/md/temp/upload", raw=body,
        content_type=f"multipart/form-data; boundary={boundary}", write=True,
    ), "screenshot upload")
    if not isinstance(name, str) or not FILE_NAME.fullmatch(name):
        raise UncertainWrite("screenshot upload response lacks a valid filename")
    return name


def save_images(project_id: str, case_id: str, names: list[str]) -> None:
    if names:
        data_of(api("POST", "/track/resource/md/save/image", {
            "projectId": project_id, "resourceId": case_id, "fileNames": names,
        }, write=True), "screenshot registration")


def comment_text(case: dict[str, Any]) -> str:
    lines = [f"执行结论: {LABELS[case['disposition']]}"]
    for key, label in (("notes", "依据"), ("defect", "缺陷")):
        if case.get(key, "").strip().casefold() not in PLACEHOLDERS:
            lines.append(f"{label}: {html.escape(' '.join(case[key].split()))}")
    return "\n".join(lines)


@dataclass(frozen=True)
class Publication:
    number: str
    case_id: str
    plan_case_id: str
    account: str
    scope: str
    revision: str
    text: str
    captions: tuple[str, ...]
    images: tuple[Path, ...]
    checksums: tuple[str, ...]

    def description(self, names: list[str]) -> str:
        parts = [f"<!-- easystack-test-executor:{self.scope}:{self.revision} -->", self.text]
        parts.extend(
            f"步骤{index}：{caption}\n![]({IMAGE_URL.format(name=name)})"
            for index, (caption, name) in enumerate(zip(self.captions, names), 1)
        )
        return "\n\n".join(parts)


def publications(args: argparse.Namespace) -> list[Publication]:
    manifest, images, errors = inspect_manifest(args.manifest, args.result_root)
    if errors:
        raise PublishError("; ".join(errors))
    for target, value in (("plan", args.plan_id), ("project", args.project_id)):
        safe_component(value, target + " ID")
        if manifest_target(manifest, target) != value:
            raise PublishError(f"manifest {target} does not match the selected target")
    only = {value.strip() for value in args.only.split(",") if value.strip()}
    missing = only - images.keys()
    if missing:
        raise PublishError("requested cases missing from manifest: " + ", ".join(sorted(missing)))
    account = current_user()
    target_cases = plan_cases(args.plan_id, args.project_id)
    result = []
    for case in manifest["cases"]:
        number = case["case_id"]
        if only and number not in only:
            continue
        target = target_cases.get(number)
        if not target:
            raise PublishError(f"{number}: case missing from target plan")
        case_id = safe_component(str(target.get("caseId") or ""), "functional case ID")
        plan_case_id = safe_component(str(target.get("id") or ""), "plan case ID")
        scope = object_digest([
            origin(SETTINGS["base_url"]), urllib.parse.urlsplit(SETTINGS["base_url"]).path,
            args.project_id, args.plan_id, plan_case_id, case_id, account,
        ])
        text = comment_text(case)
        captions = tuple(html.escape(step["caption"].strip()) for step in case["steps"])
        paths = tuple(images[number])
        checksums = tuple(file_hash(image) for image in paths)
        revision = object_digest([text, captions, checksums])
        result.append(Publication(number, case_id, plan_case_id, account, scope, revision,
                                  text, captions, paths, checksums))
    return result


def managed_comments(item: Publication) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = data_of(api("GET", f"/track/test/case/comment/list/{item.case_id}/PLAN"), "comment list")
    if data is None:
        data = []
    if not isinstance(data, list) or not all(isinstance(comment, dict) for comment in data):
        raise PublishError("invalid PLAN comment list")
    exact, previous = [], []
    for comment in data:
        if (
            str(comment.get("author") or "") != item.account
            or str(comment.get("belongId") or "") != item.plan_case_id
            or comment.get("type", "PLAN") != "PLAN"
            or str(comment.get("caseId", item.case_id)) != item.case_id
        ):
            continue
        description = str(comment.get("description") or "")
        first_line = description.split("\n", 1)[0].rstrip("\r")
        match = MARKER.fullmatch(first_line)
        if match and match[1] == item.scope:
            safe_component(str(comment.get("id") or ""), "comment ID")
            (exact if match[2] == item.revision else previous).append(comment)
    if len(exact) > 1 or len(previous) > 1:
        raise PublishError("multiple managed comments require reconciliation")
    return exact, previous


def verified_comment(
    item: Publication, comment: dict[str, Any], known_names: list[str] | None = None
) -> list[str]:
    description = comment["description"].replace("\r\n", "\n").rstrip("\n")
    names = IMAGE_LINE.findall(description)
    if description != item.description(names) or (known_names is not None and names != known_names):
        raise PublishError("comment body or screenshot references differ from manifest")
    verify_images(names, item.checksums)
    return names


def state_path(args: argparse.Namespace) -> Path:
    path = args.state or args.manifest.absolute().parent / "state.json"
    if path.is_symlink():
        raise ValueError("publication state must not be a symlink")
    return path.resolve()


def read_state(path: Path) -> dict[str, Any]:
    data = read_json(path)
    if data is None:
        return {"schema_version": 2, "cases": {}}
    if isinstance(data, dict) and data.get("schema_version") == 1 and isinstance(data.get("cases"), dict):
        return {"schema_version": 2, "cases": {}, "legacy_cases": data["cases"]}
    if not isinstance(data, dict) or data.get("schema_version") != 2 or not isinstance(data.get("cases"), dict):
        raise ValueError("invalid publication state")
    return data


@contextmanager
def state_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(
        path.with_name(path.name + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(descriptor, "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise PublishError("another publication uses this state file") from error
        yield


def record(path: Path, state: dict[str, Any], item: Publication, stage: str, **fields: Any) -> None:
    state["cases"][item.scope] = {"revision": item.revision, "stage": stage, **fields}
    atomic_json(path, state)


def save_new_comment(
    item: Publication, args: argparse.Namespace, path: Path, state: dict[str, Any],
    previous_id: str,
) -> tuple[dict[str, Any], list[str]]:
    names = []
    if item.images:
        record(path, state, item, "upload")
        try:
            for image, checksum in zip(item.images, item.checksums):
                names.append(upload_image(image, checksum))
            record(path, state, item, "register", images=names)
            save_images(args.project_id, item.case_id, names)
        except UncertainWrite:
            raise
        except (OSError, PublishError):
            record(path, state, item, "rejected")
            raise
    record(path, state, item, "save", images=names, previous=previous_id)
    try:
        data_of(api("POST", "/track/test/case/comment/save", {
            "caseId": item.case_id, "description": item.description(names),
            "type": "PLAN", "belongId": item.plan_case_id,
        }, write=True), "comment save")
    except UncertainWrite:
        pass
    except PublishError:
        record(path, state, item, "rejected")
        raise
    exact, _ = managed_comments(item)
    if not exact:
        raise UncertainWrite("comment save is pending verification; automatic resubmission is disabled")
    return exact[0], names


def publish_case(
    item: Publication, args: argparse.Namespace, path: Path, state: dict[str, Any]
) -> str:
    pending = state["cases"].get(item.scope, {})
    stage = pending.get("stage")
    if stage in {"upload", "register"}:
        raise UncertainWrite(f"screenshot {stage} is pending; confirm the remote result before recovery")
    if stage in {"save", "delete"} and pending["revision"] != item.revision:
        raise UncertainWrite("another revision is pending verification in this state file")
    exact, previous = managed_comments(item)
    if stage in {"save", "delete"} and not exact:
        raise UncertainWrite("pending comment is not visible; automatic resubmission is disabled")
    if previous and not args.replace_own:
        raise PublishError("a different managed revision is present; use --replace-own for replacement")
    previous_id = str(previous[0]["id"]) if previous else ""
    if stage in {"save", "delete"} and previous_id and pending.get("previous") != previous_id:
        raise PublishError("previous comment changed after publication started")
    if stage == "delete" and previous:
        raise UncertainWrite("deletion is pending verification; automatic resubmission is disabled")

    if exact:
        comment = exact[0]
        names = verified_comment(item, comment, pending.get("images") if stage == "save" else None)
    elif args.dry_run:
        return "would publish and verify" + (" before replacing previous revision" if previous else "")
    else:
        comment, names = save_new_comment(item, args, path, state, previous_id)
        verified_comment(item, comment, names)

    if args.dry_run:
        return "verified existing revision" + ("; would remove previous revision" if previous else "")

    # Recheck the verified comment and the previously observed revision before declaring success.
    current, current_previous = managed_comments(item)
    if not current or current[0] != comment or current_previous != previous:
        raise PublishError("comment set changed during publication verification")

    if previous:
        record(path, state, item, "delete", images=names, previous=previous_id)
        try:
            data_of(api("GET", f"/track/test/case/comment/delete/{previous_id}", write=True),
                    "old comment deletion")
        except UncertainWrite:
            pass
        except PublishError:
            record(path, state, item, "save", images=names, previous=previous_id)
            raise
        remaining, older = managed_comments(item)
        if older or not remaining or remaining[0]["id"] != comment["id"]:
            raise UncertainWrite("replacement cleanup is pending verification")
    record(path, state, item, "verified", commentId=comment["id"], images=names)
    return "verified existing revision" if exact and not previous else "published and verified"


def run_publication(
    args: argparse.Namespace, items: list[Publication], path: Path, state: dict[str, Any]
) -> int:
    failures = 0
    for item in items:
        try:
            print(f"{item.number}: {publish_case(item, args, path, state)}")
        except (OSError, PublishError) as error:
            print(f"{item.number}: {error}", file=sys.stderr)
            failures += 1
            if isinstance(error, AuthError):
                break
    print(f"publish: cases={len(items)} failures={failures} dry_run={args.dry_run}")
    return int(failures > 0)


def command_publish(args: argparse.Namespace) -> int:
    items = publications(args)
    path = state_path(args)
    if args.dry_run:
        return run_publication(args, items, path, read_state(path))
    with state_lock(path):
        return run_publication(args, items, path, read_state(path))


def command_verify(args: argparse.Namespace) -> int:
    items = publications(args)
    if args.skip_image_check and any(item.images for item in items):
        raise PublishError("verification of published screenshots requires checking their bytes")
    failures = 0
    for item in items:
        try:
            exact, older = managed_comments(item)
            if len(exact) != 1 or older:
                raise PublishError("expected one verified revision and no previous managed comment")
            verified_comment(item, exact[0])
        except PublishError as error:
            print(f"{item.number}: {error}", file=sys.stderr)
            failures += 1
    print(f"verify: cases={len(items)} errors={failures}")
    return int(failures > 0)


def command_check(_: argparse.Namespace) -> int:
    print(f"metersphere: session ok user={current_user()}")
    return 0


def command_fetch(args: argparse.Namespace) -> int:
    cases = plan_cases(args.plan_id, args.project_id)
    output = {
        "plan_id": args.plan_id,
        "project_id": args.project_id,
        "cases": [
            {
                "num": number, "caseId": item.get("caseId"), "planCaseId": item.get("id"),
                "status": item.get("status"), "executor": item.get("executor") or "",
                "executorName": item.get("executorName") or "",
            }
            for number, item in cases.items()
        ],
    }
    atomic_json(args.output, output)
    print(f"fetch-status: cases={len(cases)} output={args.output}")
    return 0


def command_status(args: argparse.Namespace) -> int:
    item = plan_cases(args.plan_id, args.project_id).get(args.case)
    if not item:
        print(f"status: case {args.case} not found", file=sys.stderr)
        return 2
    print(f"status: case={args.case} current={item.get('status')} executor={item.get('executor') or '-'}")
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser()
    sub = root.add_subparsers(dest="command", required=True)
    sub.add_parser("check").set_defaults(func=command_check)
    fetch = sub.add_parser("fetch-status")
    fetch.add_argument("--output", required=True, type=Path)
    fetch.set_defaults(func=command_fetch)
    status = sub.add_parser("status")
    status.add_argument("--case", required=True)
    status.set_defaults(func=command_status)

    publish = sub.add_parser("publish")
    publish.add_argument("--replace-own", action="store_true")
    publish.add_argument("--dry-run", action="store_true")
    publish.set_defaults(func=command_publish)
    verify = sub.add_parser("verify")
    verify.add_argument("--skip-image-check", action="store_true")
    verify.set_defaults(func=command_verify)
    for command in (publish, verify):
        command.add_argument("--manifest", required=True, type=Path)
        command.add_argument("--result-root", type=Path)
        command.add_argument("--only", default="")
        command.add_argument("--state", type=Path)
    for command in (fetch, status, publish, verify):
        command.add_argument("--plan", required=True, dest="plan_id")
        command.add_argument("--project", required=True, dest="project_id")
    return root


def main() -> int:
    global SETTINGS
    args = parser().parse_args()
    try:
        SETTINGS = load_settings()
        return args.func(args)
    except AuthError as error:
        print(f"metersphere auth error: {error}", file=sys.stderr)
        return 3
    except (OSError, ValueError, PublishError) as error:
        print(f"metersphere error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
