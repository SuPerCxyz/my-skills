from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO/"
    "X2okAAAAASUVORK5CYII="
)
PLAN = ["--plan", "plan-1", "--project", "project-1"]


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def external_case(root: Path, *, name: str = "41", disposition: str = "EXECUTED_PASS") -> Path:
    folder = root / "cases" / name
    steps = []
    if disposition == "EXECUTED_PASS":
        image = folder / "screenshots" / "步骤01-页面显示创建完成.png"
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(PNG)
        steps = [{"step": 1, "caption": "页面显示创建完成", "image": str(image.relative_to(folder))}]
    evidence = folder / "external-evidence.json"
    write_json(evidence, {
        "schema_version": 1,
        "case_id": name,
        "title": "创建云硬盘",
        "disposition": disposition,
        "notes": "",
        "steps": steps,
    })
    return evidence


class FakeMeterSphere:
    def __init__(self) -> None:
        self.comments: list[dict] = []
        self.temporary: dict[str, bytes] = {}
        self.registered: dict[str, bytes] = {}
        self.writes: list[str] = []
        self.saved = 0
        self.lose_save_receipt = False
        self.lose_delete_receipt = False
        self.hide_saved = False
        self.corrupt_image = None
        self.redirect = None
        self.requests: list[str] = []
        self.on_comment_list = None

    def handle(self, handler: BaseHTTPRequestHandler) -> None:
        parsed = urlsplit(handler.path)
        self.requests.append(parsed.path)
        if self.redirect:
            handler.send_response(302)
            handler.send_header("Location", self.redirect)
            handler.end_headers()
            return
        payload = handler.rfile.read(int(handler.headers.get("Content-Length", 0)))
        status = 200
        if parsed.path == "/track/is-login":
            data = {"id": "account-1"}
        elif parsed.path == "/track/test/plan/case/list/1/100":
            request = json.loads(payload)
            if request["planId"] != "plan-1" or request["projectId"] != "project-1":
                raise AssertionError("wrong publication target")
            data = {"itemCount": 1, "listObject": [{
                "num": "41", "caseId": "library-41", "id": "plan-case-41",
                "status": "Skip", "executor": "account-2",
            }]}
        elif parsed.path == "/track/resource/md/temp/upload":
            self.writes.append("upload")
            match = re.search(rb'"id":"([a-f0-9]+)","fileName":"(\.[a-z]+)"', payload)
            data = (match[1] + match[2]).decode()
            self.temporary[data] = PNG
        elif parsed.path == "/track/resource/md/save/image":
            self.writes.append("register")
            request = json.loads(payload)
            if request["resourceId"] != "library-41" or request["projectId"] != "project-1":
                raise AssertionError("wrong screenshot target")
            for name in request["fileNames"]:
                self.registered[name] = self.temporary.pop(name)
            if self.corrupt_image == "next":
                self.corrupt_image = request["fileNames"][0]
            data = None
        elif parsed.path == "/resource/md/get":
            name = parse_qs(parsed.query)["fileName"][0]
            binary = self.registered.get(name)
            if binary is not None:
                handler.send_response(200)
                handler.end_headers()
                handler.wfile.write(b"wrong image" if name == self.corrupt_image else binary)
                return
            status, data = 404, None
        elif parsed.path == "/track/test/case/comment/list/library-41/PLAN":
            if self.on_comment_list:
                callback, self.on_comment_list = self.on_comment_list, None
                callback()
            data = [comment for comment in self.comments
                    if not (self.hide_saved and comment["id"] == f"saved-{self.saved}")]
        elif parsed.path == "/track/test/case/comment/save":
            self.writes.append("save")
            self.saved += 1
            data = {**json.loads(payload), "id": f"saved-{self.saved}", "author": "account-1"}
            self.comments.append(data)
            if self.lose_save_receipt:
                handler.close_connection = True
                return
        elif parsed.path.startswith("/track/test/case/comment/delete/"):
            self.writes.append("delete")
            comment_id = parsed.path.rsplit("/", 1)[1]
            self.comments[:] = [comment for comment in self.comments if comment["id"] != comment_id]
            if self.lose_delete_receipt:
                handler.close_connection = True
                return
            data = None
        else:
            status, data = 404, None
        handler.send_response(status)
        handler.end_headers()
        handler.wfile.write(json.dumps({"success": status == 200, "data": data}).encode())


class PublicationTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.manifest = self.root / "publish" / "manifest.json"
        self.state = self.manifest.with_name("state.json")

    def server(self, api: FakeMeterSphere) -> str:
        class Handler(BaseHTTPRequestHandler):
            do_GET = do_POST = lambda self: api.handle(self)

            def log_message(self, *_: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def script(self, name: str, *args: str | Path, expected: int = 0) -> subprocess.CompletedProcess:
        env = {
            **os.environ, "METERSPHERE_BASE_URL": getattr(self, "base_url", "http://127.0.0.1:1"),
            "METERSPHERE_SESSION_ID": "test-session", "METERSPHERE_CSRF_TOKEN": "test-csrf",
            "METERSPHERE_PROJECT_ID": "", "METERSPHERE_WORKSPACE_ID": "",
            "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1", "PYTHONDONTWRITEBYTECODE": "1",
        }
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / name), *map(str, args)],
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(expected, completed.returncode, completed.stdout + completed.stderr)
        return completed

    def export(self, *args: str, expected: int = 0) -> subprocess.CompletedProcess:
        return self.script(
            "export-publish-manifest.py", "--result-root", self.root,
            "--plan-id", "plan-1", "--project-id", "project-1", *args, expected=expected,
        )

    def meter(self, command: str, *args: str, expected: int = 0) -> subprocess.CompletedProcess:
        return self.script("publish_metersphere.py", command, "--manifest", self.manifest,
                           *PLAN, *args, expected=expected)

    def test_external_evidence_export_lint_and_verify(self) -> None:
        api = FakeMeterSphere()
        self.base_url = self.server(api)
        external_case(self.root)
        self.export()
        data = json.loads(self.manifest.read_text())
        self.assertEqual("external", data["source"]["kind"])
        self.assertTrue(data["cases"][0]["steps"][0]["image"].startswith("cases/41/screenshots/"))
        self.script("lint-publish.py", "--manifest", self.manifest)
        remote = self.root / "publish" / "remote.json"
        self.script("publish_metersphere.py", "fetch-status", *PLAN, "--output", remote)
        report = self.script(
            "reconcile-results.py", "--manifest", self.manifest, "--remote", remote,
            "--strict", expected=1,
        )
        self.assertIn("跳过 | account-2 | 状态差异", report.stdout)
        self.meter("publish", "--dry-run")
        self.assertFalse(self.state.exists())
        self.assertFalse(self.state.with_name("state.json.lock").exists())
        self.assertEqual([], api.writes)
        self.meter("publish")
        self.meter("verify")
        self.assertEqual(["upload", "register", "save"], api.writes)
        first = api.comments[0]["description"]
        self.assertIn("步骤1：页面显示创建完成", first)
        self.meter("publish")
        self.assertEqual(1, api.saved)
        api.comments[0]["description"] = first.replace("页面显示创建完成", "页面没有创建完成")
        self.meter("verify", expected=1)

    def test_notes_only_case_preserves_other_plan_and_unmarked_comments(self) -> None:
        api = FakeMeterSphere()
        self.base_url = self.server(api)
        evidence = external_case(self.root, disposition="BLOCKED")
        data = json.loads(evidence.read_text())
        data["notes"] = "依赖环境准备失败"
        write_json(evidence, data)
        self.export()
        for identifier, target in (("other-plan-comment", "other-plan-case"), ("manual-comment", "plan-case-41")):
            api.comments.append({
                "id": identifier, "author": "account-1", "belongId": target,
                "description": "步骤1：页面显示创建完成",
            })
        self.meter("publish", "--replace-own")
        self.meter("verify")
        self.assertEqual(["save"], api.writes)
        self.assertEqual(3, len(api.comments))
        self.assertIn("执行结论: 阻塞", api.comments[-1]["description"])
        self.assertIn("依据: 依赖环境准备失败", api.comments[-1]["description"])

    def test_placeholder_basis_cannot_be_published(self) -> None:
        api = FakeMeterSphere()
        self.base_url = self.server(api)
        evidence = external_case(self.root, disposition="BLOCKED")
        data = json.loads(evidence.read_text())
        data.update(notes="无", defect="-")
        write_json(evidence, data)
        rejected = self.export(expected=2)
        self.assertIn("requires notes or defect", rejected.stderr)
        data["defect"] = "DEMO-123"
        write_json(evidence, data)
        self.export()
        manifest = json.loads(self.manifest.read_text())
        manifest["cases"][0]["defect"] = "-"
        write_json(self.manifest, manifest)
        self.script("lint-publish.py", "--manifest", self.manifest, expected=1)
        self.meter("publish", expected=2)
        self.assertEqual([], api.requests)
        self.export("--force")
        self.meter("publish")
        self.assertIn("缺陷: DEMO-123", api.comments[0]["description"])
        self.assertNotIn("依据: 无", api.comments[0]["description"])

    def test_save_with_lost_receipt_recovers_from_remote_comment(self) -> None:
        api = FakeMeterSphere()
        api.lose_save_receipt = True
        api.hide_saved = True
        self.base_url = self.server(api)
        external_case(self.root)
        self.export()
        self.assertIn("pending verification", self.meter("publish", expected=1).stderr)
        self.assertIn("not visible", self.meter("publish", expected=1).stderr)
        self.assertEqual(1, api.saved)
        self.assertEqual("save", next(iter(json.loads(self.state.read_text())["cases"].values()))["stage"])
        api.hide_saved = False
        self.meter("publish")
        self.meter("verify")
        self.assertEqual(1, api.saved)

    def test_failed_replacement_keeps_previous_until_new_image_is_verified(self) -> None:
        api = FakeMeterSphere()
        self.base_url = self.server(api)
        evidence = external_case(self.root)
        self.export()
        self.meter("publish")
        previous_id = api.comments[0]["id"]
        data = json.loads(evidence.read_text())
        data["steps"][0]["caption"] = "核对页面上的磁盘容量"
        write_json(evidence, data)
        self.export("--force")
        api.corrupt_image = "next"
        self.meter("publish", "--replace-own", expected=1)
        self.assertIn(previous_id, {comment["id"] for comment in api.comments})
        self.assertNotIn("delete", api.writes)
        api.corrupt_image = None
        api.lose_delete_receipt = True
        self.meter("publish", "--replace-own")
        self.meter("verify")
        self.assertEqual(2, api.saved)
        self.assertEqual(["delete"], api.writes[-1:])
        self.assertNotIn(previous_id, {comment["id"] for comment in api.comments})

    def test_screenshot_disappearing_after_preflight_can_be_retried(self) -> None:
        api = FakeMeterSphere()
        self.base_url = self.server(api)
        evidence = external_case(self.root)
        image = evidence.parent / json.loads(evidence.read_text())["steps"][0]["image"]
        moved = image.with_suffix(".temporary")
        self.export()
        api.on_comment_list = lambda: image.replace(moved)
        self.meter("publish", expected=1)
        self.assertEqual([], api.writes)
        self.assertEqual("rejected", next(iter(json.loads(self.state.read_text())["cases"].values()))["stage"])
        moved.replace(image)
        self.meter("publish")
        self.meter("verify")
        self.assertEqual(["upload", "register", "save"], api.writes)

    def test_lock_and_cross_origin_redirects(self) -> None:
        api = FakeMeterSphere()
        other = FakeMeterSphere()
        self.base_url = self.server(api)
        other_url = self.server(other)
        external_case(self.root)
        self.export()
        lock_path = self.state.with_name("state.json.lock")
        with lock_path.open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            locked = self.meter("publish", expected=2)
        self.assertIn("another publication", locked.stderr)
        self.assertEqual([], api.writes)
        for url in (other_url, self.base_url.replace("http:", "https:")):
            api.redirect = url + "/receive"
            result = self.script("publish_metersphere.py", "check", expected=2)
            self.assertIn("unexpected redirect", result.stderr)
        self.assertNotIn("/receive", api.requests)
        self.assertEqual([], other.requests)

    def test_lint_and_publish_reject_unsafe_paths_and_wrong_targets(self) -> None:
        api = FakeMeterSphere()
        self.base_url = self.server(api)
        external_case(self.root)
        self.export()
        data = json.loads(self.manifest.read_text())
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory) / "other.png"
            outside.write_bytes(PNG)
            link = self.root / "escape.png"
            link.symlink_to(outside)
            for image in (str(outside), "cases/../escape.png", "escape.png"):
                data["cases"][0]["steps"][0]["image"] = image
                write_json(self.manifest, data)
                self.script("lint-publish.py", "--manifest", self.manifest, expected=1)
                self.meter("publish", expected=2)
        self.export("--force")
        wrong = self.script(
            "publish_metersphere.py", "publish", "--manifest", self.manifest,
            "--plan", "other-plan", "--project", "project-1", expected=2,
        )
        self.assertIn("manifest plan", wrong.stderr)
        self.assertEqual([], api.requests)
        self.assertEqual([], api.writes)

    def test_default_root_and_output_do_not_follow_external_manifest_symlinks(self) -> None:
        external_case(self.root)
        with tempfile.TemporaryDirectory() as other:
            other_root = Path(other)
            external_case(other_root)
            self.script("export-publish-manifest.py", "--result-root", other_root)
            other_manifest = other_root / "publish" / "manifest.json"
            original = other_manifest.read_bytes()
            self.manifest.parent.mkdir()
            self.manifest.symlink_to(other_manifest)
            self.script("lint-publish.py", "--manifest", self.manifest, expected=2)
            self.export("--force", expected=2)
            self.manifest.unlink()
            self.manifest.parent.rmdir()
            self.manifest.parent.symlink_to(other_manifest.parent, target_is_directory=True)
            self.script("lint-publish.py", "--manifest", self.manifest, expected=2)
            self.export("--force", expected=2)
            self.assertEqual(original, other_manifest.read_bytes())

    def test_legacy_evidence_path_and_conflicting_status(self) -> None:
        evidence = external_case(self.root)
        data = json.loads(evidence.read_text())
        data["steps"][0]["image"] = "cases/41/" + data["steps"][0]["image"]
        evidence.unlink()
        write_json(evidence.with_name("publish-case.json"), data)
        manual_status = self.root / "execution-status.json"
        write_json(manual_status, {"rows": [{
            "num": "41", "status": "通过", "executor": None, "defect": None,
        }]})
        self.export()
        self.script("lint-publish.py", "--manifest", self.manifest)
        write_json(manual_status, {"rows": [{"num": "41", "status": "失败"}]})
        conflict = self.export("--force", expected=2)
        self.assertIn("conflicting disposition", conflict.stderr)

    def test_strict_reconcile_matches_target_and_detects_nonpassing_differences(self) -> None:
        evidence = external_case(self.root, disposition="BLOCKED")
        data = json.loads(evidence.read_text())
        data["notes"] = "等待依赖节点恢复"
        write_json(evidence, data)
        self.export()
        remote = self.root / "status.json"
        for plan, project, expected in (
            ("plan-1", "project-1", 1), ("plan-2", "project-1", 2), ("plan-1", "project-2", 2),
        ):
            write_json(remote, {
                "plan_id": plan, "project_id": project,
                "cases": [{"num": "41", "status": "Skip", "executor": "account-2"}],
            })
            result = self.script("reconcile-results.py", "--manifest", self.manifest,
                                 "--remote", remote, "--strict", expected=expected)
            if expected == 1:
                self.assertIn("阻塞 | 跳过 | account-2 | 状态差异", result.stdout)


if __name__ == "__main__":
    unittest.main()
