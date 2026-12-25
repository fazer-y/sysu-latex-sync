"""Run with PAPER_SYNC_TEST_NODE set to Node 22+ (the production extension uses Chrome)."""
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from paper_bridge import extension_id

PROJECT = "111111111111111111111111"
BASE = "/project/" + PROJECT
URL = "https://latex.sysu.edu.cn" + BASE
ROOT_ID = "a" * 24


def make_zip(files):
    data = io.BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as output:
        for name, value in files.items():
            output.writestr(name, value)
    return data.getvalue()


class School(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status, content, kind="application/json"):
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/login")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        site = self.server
        if self.path == "/fixture-sign-in":
            content = b"Local integration test fixture"
            self.send_response(200)
            self.send_header("Set-Cookie", "paper_fixture=synthetic; Path=/; HttpOnly; SameSite=Strict")
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return
        fixture_auth = (self.headers.get("X-Fixture-Session") == "unit-test"
                        or bool({"paper_fixture=synthetic", "overleaf.sid=dedicated-test"}
                                .intersection(self.headers.get("Cookie", "").split("; "))))
        if site.expired or not fixture_auth:
            if self.path == BASE + "/entities" and self.headers.get("Accept") == "application/json":
                return self.reply(401, b"Unauthorized", "text/plain")
            return self.reply(302, b"")
        uri = urlsplit(self.path)
        if uri.path == BASE + "/entities":
            if self.headers.get("Accept") != "application/json":
                return self.reply(406, b"{}")
            listing = [{"path": "/" + name, "type": "doc" if name.endswith(".tex") else "file"}
                       for name in sorted(site.files)]
            result = {"project_id": getattr(site, "listing_project", PROJECT), "entities": listing}
            return self.reply(200, json.dumps(result).encode())
        if uri.path == BASE + "/threads":
            return self.reply(200, json.dumps(getattr(site, "threads", {})).encode())
        tree = {
            "_id": PROJECT,
            "rootFolder": [site.tree],
            "owner": getattr(site, "owner", {"_id": "u" * 24, "first_name": "Advisor", "last_name": "Wang"}),
            "members": getattr(site, "members", []),
        }
        if uri.path == "/socket.io/1/" and parse_qs(uri.query).get("projectId") == [PROJECT]:
            site.socket_queue = []
            return self.reply(200, b"testsession:15:45:xhr-polling", "text/plain")
        if uri.path == "/socket.io/1/xhr-polling/testsession":
            queue_list = getattr(site, "socket_queue", None)
            if queue_list:
                packet = queue_list.pop(0)
                return self.reply(200, packet.encode("utf-8"), "text/plain")
            event = "5:::" + json.dumps({"name": "joinProjectResponse", "args": [{"project": tree}]}, ensure_ascii=False)
            frames = "\ufffd3\ufffd1::\ufffd" + str(len(event.encode("utf-16-le")) // 2) + "\ufffd" + event
            return self.reply(200, frames.encode(), "text/plain")
        if self.path == BASE:
            if getattr(site, "socket_only", False):
                html = '<main id="ide-root"></main><meta name="ol-csrfToken" content="fixture-csrf">'
                return self.reply(200, html.encode(), "text/html")
            html = ('<div id="ide-root"></div><meta name="ol-csrfToken" content="fixture-csrf">'
                    "<meta name='ol-project' content='" + json.dumps(tree) + "'>")
            return self.reply(200, html.encode(), "text/html")
        if self.path == BASE + "/download/zip":
            return self.reply(200, make_zip(site.files), "application/zip")
        if uri.path == BASE + "/user/" + ("c" * 24) + "/build/b1/output/output.pdf":
            return self.reply(200, getattr(site, "compiled_pdf", b"%PDF-1.7\nfixture pdf\n"), "application/pdf")
        if uri.path == BASE + "/user/" + ("c" * 24) + "/build/b1/output/fig-eps-converted-to.pdf":
            return self.reply(200, b"%PDF-1.7\nwrong figure pdf\n", "application/pdf")
        if uri.path == BASE + "/user/" + ("c" * 24) + "/build/b1/output/output.log":
            return self.reply(200, getattr(site, "compiled_log", b"This is pdfTeX\n! Undefined control sequence.\n"), "text/plain")
        return self.reply(404, b"{}")

    def do_POST(self):
        site = self.server
        if urlsplit(self.path).path == "/socket.io/1/xhr-polling/testsession":
            raw = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8", errors="replace")
            ack_id = None
            payload = None
            if raw.startswith("5:") and "+::" in raw:
                head, rest = raw.split("+::", 1)
                ack_id = head.split(":", 1)[1]
                payload = json.loads(rest)
            elif raw.startswith("5:::"):
                payload = json.loads(raw[4:])
            if payload and payload.get("name") == "joinDoc" and ack_id is not None:
                doc_id = payload["args"][0]
                doc_info = getattr(site, "doc_state", {}).get(doc_id, {"lines": [], "ranges": {}, "version": 1})
                ack = "6:::" + ack_id + "+" + json.dumps(
                    [None, doc_info["lines"], doc_info.get("version", 1), [], doc_info["ranges"]], ensure_ascii=False
                )
                site.socket_queue.append(ack)
            elif payload and payload.get("name") == "applyOtUpdate":
                doc_id, upd = payload["args"]
                doc_info = getattr(site, "doc_state", {}).get(doc_id)
                if doc_info is not None and upd.get("v") == doc_info.get("version", 1):
                    text = "\n".join(
                        line.encode("latin1").decode("utf-8") if all(ord(c) <= 255 for c in line) else line
                        for line in doc_info["lines"]
                    )
                    comments = doc_info["ranges"].get("comments", [])
                    for op in upd.get("op", []):
                        p = op["p"]
                        if "d" in op:
                            d = op["d"]
                            assert text[p:p + len(d)] == d
                            text = text[:p] + text[p + len(d):]
                            for cm in comments:
                                if cm["op"]["p"] >= p + len(d):
                                    cm["op"]["p"] -= len(d)
                        if "i" in op:
                            ins = op["i"]
                            text = text[:p] + ins + text[p:]
                            for cm in comments:
                                if cm["op"]["p"] >= p:
                                    cm["op"]["p"] += len(ins)
                    doc_info["lines"] = [ln.encode("utf-8").decode("latin1") for ln in text.split("\n")]
                    doc_info["version"] = doc_info.get("version", 1) + 1
                    if doc_info.get("path"):
                        site.files[doc_info["path"]] = text.encode("utf-8")
                    site.ot_updates = getattr(site, "ot_updates", [])
                    site.ot_updates.append((doc_id, upd["op"]))
                    if ack_id is not None:
                        site.socket_queue.append("6:::" + ack_id)
                    applied = "5:::" + json.dumps({"name": "otUpdateApplied", "args": [{"v": upd["v"], "doc": doc_id}]})
                    site.socket_queue.append(applied)
            return self.reply(200, b"1", "text/plain")
        if self.headers.get("X-Csrf-Token") != "fixture-csrf" or site.expired:
            return self.reply(403, b"{}")
        uri = urlsplit(self.path)
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if uri.path.startswith(BASE + "/thread/") and uri.path.endswith("/messages"):
            tid = uri.path.split("/thread/", 1)[1].rsplit("/messages", 1)[0]
            data = json.loads(body)
            site.threads.setdefault(tid, {"resolved": False, "messages": []})["messages"].append({
                "id": "m_new", "timestamp": 1735094300000, "content": data["content"],
                "user": {"id": "u" * 24, "first_name": "Author"},
            })
            return self.reply(204, b"", "text/plain")
        if "/thread/" in uri.path and (uri.path.endswith("/resolve") or uri.path.endswith("/reopen")):
            action = uri.path.rsplit("/", 1)[1]
            tid = uri.path.split("/thread/", 1)[1].rsplit("/" + action, 1)[0]
            if tid in getattr(site, "threads", {}):
                site.threads[tid]["resolved"] = (action == "resolve")
            return self.reply(204, b"", "text/plain")
        if uri.path == BASE + "/compile":
            prefix = BASE + "/user/" + ("c" * 24) + "/build/b1/output/"
            if getattr(site, "compile_fail", False):
                payload = {
                    "status": "failure",
                    "outputFiles": [
                        {"path": "output.log", "type": "log", "url": prefix + "output.log?compileGroup=standard"}
                    ],
                }
            else:
                payload = {
                    "status": "success",
                    "outputFiles": [
                        {"path": "fig-eps-converted-to.pdf", "type": "pdf", "url": prefix + "fig-eps-converted-to.pdf"},
                        {"path": "output.pdf", "type": "pdf", "url": prefix + "output.pdf?compileGroup=standard"},
                        {"path": "output.log", "type": "log", "url": prefix + "output.log?compileGroup=standard"},
                    ],
                }
            return self.reply(200, json.dumps(payload).encode())
        if uri.path == BASE + "/folder":
            args = json.loads(body)
            parent = site.folders[args["parent_folder_id"]]
            new = {"_id": secrets.token_hex(12), "name": args["name"], "folders": []}
            parent[1]["folders"].append(new)
            site.folders[new["_id"]] = (parent[0] + args["name"] + "/", new)
            return self.reply(200, json.dumps(new).encode())
        if uri.path != BASE + "/upload":
            return self.reply(404, b"{}")
        folder = parse_qs(uri.query)["folder_id"][0]
        envelope = ("Content-Type: " + self.headers["Content-Type"] + "\r\n\r\n").encode() + body
        parts = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                 for p in BytesParser(policy=default).parsebytes(envelope).iter_parts()}
        assert parts["targetFolderId"].decode() == folder
        name = site.folders[folder][0] + parts["name"].decode()
        if site.fail_once == name:
            site.fail_once = None
            return self.reply(503, b"{}")
        site.uploads.append(name)
        if not site.discard:
            site.files[name] = parts["qqfile"]
        return self.reply(200, b'{"success":true,"entity_id":"eeeeeeeeeeeeeeeeeeeeeeee"}')


class Publication(unittest.TestCase):
    def test_roundtrip_and_failures(self):
        node = os.environ.get("PAPER_SYNC_TEST_NODE") or shutil.which("node")
        version = subprocess.check_output([node, "-p", "process.versions.node"], text=True) if node else "0"
        if int(version.split(".")[0]) < 22:
            self.skipTest("Set PAPER_SYNC_TEST_NODE to Node 22+.")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paper, home = root / "paper", root / "state"
            paper.mkdir(); home.mkdir()
            env = dict(os.environ, PAPER_SYNC_HOME=str(home), PYTHONUTF8="1")
            config = {"projects": [PROJECT], "key": secrets.token_hex(32)}
            (home / "bridge.json").write_text(json.dumps(config))
            initial = {"main.tex": b"before", "remote.tex": b"coauthor"}
            baseline = root / "source.zip"
            baseline.write_bytes(make_zip(initial))
            site = ThreadingHTTPServer(("127.0.0.1", 0), School)
            site.files = initial.copy()
            site.tree = {"_id": ROOT_ID, "folders": []}
            site.folders = {ROOT_ID: ("", site.tree)}
            site.expired = site.discard = False
            site.fail_once = None
            site.uploads = []
            thread = threading.Thread(target=site.serve_forever, daemon=True)
            thread.start()
            process = subprocess.Popen([node, str(ROOT / "tests/native_shim.mjs"), sys.executable,
                                        extension_id(), "http://127.0.0.1:" + str(site.server_port)],
                                       stdin=subprocess.PIPE, cwd=ROOT, env=env)

            def cli(*args, code=0):
                proc = subprocess.run([sys.executable, str(ROOT / "paper_sync.py"), *args],
                                      cwd=paper, env=env, capture_output=True, timeout=50)
                self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
                return json.loads(proc.stdout)

            try:
                cli("init", "--project", URL, "--baseline", str(baseline), "--transport", "background")
                for _ in range(60):
                    proc = subprocess.run([sys.executable, str(ROOT / "paper_sync.py"), "status", "--online"],
                                          cwd=paper, env=env, capture_output=True, timeout=10)
                    if proc.returncode == 0: break
                    time.sleep(0.1)
                self.assertEqual(proc.returncode, 0, (proc.stdout,proc.stderr))
                self.assertEqual(cli("list-files")["files"], [
                    {"path": "main.tex", "type": "doc"}, {"path": "remote.tex", "type": "doc"}])
                # Verify --worktree works from outside the paper folder
                outside = subprocess.run(
                    [sys.executable, str(ROOT / "paper_sync.py"), "--worktree", str(paper), "status", "--online"],
                    cwd=root, env=env, capture_output=True, timeout=20)
                self.assertEqual(outside.returncode, 0, (outside.stdout, outside.stderr))
                self.assertEqual(json.loads(outside.stdout)["connection"], "ready")
                figure = "图表/new/图.pdf"
                (paper / figure).parent.mkdir(parents=True)
                pdf = os.urandom(1_400_000)  # Bigger than a native messaging frame in both directions.
                (paper / figure).write_bytes(pdf)
                (paper / "main.tex").write_bytes(b"after\r\nline two\r\n")
                changes = cli("local-changes")
                self.assertEqual(changes["modified"], ["main.tex"])
                self.assertEqual(changes["added"], [figure])
                self.assertEqual(changes["missing"], ["remote.tex"])
                if os.name == "nt":
                    wrong_case = cli("prepare", "MAIN.TEX", code=1)
                    self.assertEqual(wrong_case["status"], "error")
                site.fail_once = figure
                interrupted = cli("publish", "--", "main.tex", figure, code=1)
                self.assertEqual(interrupted["status"], "service_error")
                self.assertEqual(cli("resume", interrupted["round"])["status"], "verified")
                self.assertEqual(site.uploads, ["main.tex", figure])
                self.assertEqual(site.files["main.tex"], b"after\nline two\n")
                self.assertEqual(hashlib.sha256(site.files[figure]).digest(), hashlib.sha256(pdf).digest())
                self.assertEqual(site.files["remote.tex"], initial["remote.tex"])
                self.assertEqual(cli("publish", "main.tex", figure)["status"], "no_local_changes")
                # Download snapshot ZIP and verify contents
                snap_zip = root / "remote.zip"
                dl = cli("download", str(snap_zip))
                self.assertEqual(dl["status"], "downloaded")
                self.assertEqual(dl["files"], 3)
                with ZipFile(snap_zip) as zf:
                    self.assertEqual(zf.read("main.tex"), b"after\nline two\n")
                # Remote compile + PDF/log download (success and failure)
                out_pdf = root / "out/preview.pdf"
                out_log = root / "out/build.log"
                compiled = cli("compile", "--pdf", str(out_pdf), "--log", str(out_log))
                self.assertEqual(compiled["status"], "compiled")
                self.assertEqual(out_pdf.read_bytes(), b"%PDF-1.7\nfixture pdf\n")
                self.assertIn("pdfTeX", out_log.read_text(encoding="utf-8"))
                site.compile_fail = True
                failed = cli("compile", "--pdf", str(out_pdf), code=1)
                self.assertEqual(failed["status"], "compile_failed")
                self.assertTrue(any("Undefined control sequence" in line for line in failed.get("log_tail", [])))
                site.compile_fail = False
                (paper / "main.tex").write_bytes(b"next")
                site.files["main.tex"] = b"web edit"
                self.assertEqual(cli("publish", "main.tex", code=2)["conflicts"], ["main.tex"])
                self.assertEqual(len(site.uploads), 2)
                site.files["main.tex"] = b"after\nline two\n"
                site.discard = True
                pending = cli("publish", "main.tex", code=2)
                self.assertEqual(pending["status"], "incomplete")
                site.discard = False
                self.assertEqual(cli("resume", pending["round"])["status"], "verified")
                site.expired = True
                self.assertEqual(cli("status", "--online", code=3)["status"], "authorization_required")
                site.expired = False

                # Verify CLI init --from-remote & --force end-to-end through the native host,
                # and confirm verified publish rounds are pruned from disk.
                paper2 = root / "paper_remote_init"
                paper2.mkdir()
                (paper2 / "main.tex").write_bytes(b"next")
                (paper2 / "remote.tex").write_bytes(initial["remote.tex"])
                (paper2 / figure).parent.mkdir(parents=True)
                (paper2 / figure).write_bytes(pdf)
                bound = cli("--worktree", str(paper2), "init", "--project", URL, "--from-remote")
                self.assertEqual(bound["status"], "bound")
                self.assertEqual(bound["transport"], "background")
                self.assertEqual(bound["baseline_files"], 3)
                self.assertEqual(cli("--worktree", str(paper2), "local-changes")["modified"], [])

                # Remote advances outside CLI; init --from-remote --force refreshes baseline cleanly.
                site.files["main.tex"] = b"coauthor update\n"
                (paper2 / "main.tex").write_bytes(b"coauthor update\n")
                rebound = cli("--worktree", str(paper2), "init", "--project", URL, "--from-remote", "--force")
                self.assertEqual(rebound["status"], "bound")
                self.assertTrue(rebound["rebound"])
                self.assertEqual(cli("--worktree", str(paper2), "local-changes")["modified"], [])

                # Verified publish removes rounds/<id> so old payloads do not accumulate.
                (paper2 / "main.tex").write_bytes(b"final round\n")
                pub = cli("--worktree", str(paper2), "publish", "--", "main.tex")
                self.assertEqual(pub["status"], "verified")
                rounds_dir = Path(bound["state"]) / "rounds"
                remaining = list(rounds_dir.iterdir()) if rounds_dir.is_dir() else []
                self.assertEqual(remaining, [])

                # Fetch inline review comments (including UTF-8 wire encoding) & Track Changes suggestions.
                doc_main_id = "d" * 24
                site.tree["docs"] = [{"_id": doc_main_id, "name": "main.tex"}]
                wire_line2 = "这里测试 the typeset article 结尾".encode("utf-8").decode("latin1")
                wire_quote = "the typeset article".encode("utf-8").decode("latin1")
                wire_ins = "建议修改".encode("utf-8").decode("latin1")
                line1 = "First line"
                offset_quote = len(line1) + 1 + len("这里测试 ")
                site.doc_state = {
                    doc_main_id: {
                        "path": "main.tex",
                        "version": 7,
                        "lines": [line1, wire_line2],
                        "ranges": {
                            "comments": [
                                {"id": "c1", "op": {"p": offset_quote, "c": wire_quote, "t": "t_open"}},
                            ],
                            "changes": [
                                {"id": "ch1", "op": {"p": 0, "i": wire_ins},
                                 "metadata": {"user_id": "u" * 24, "ts": 1735094160000}},
                            ],
                        },
                    }
                }
                site.threads = {
                    "t_open": {
                        "resolved": False,
                        "messages": [{
                            "id": "m1", "timestamp": 1735094160000, "content": "1111，测试",
                            "user": {"id": "u" * 24, "first_name": "Reviewer"}
                        }],
                    },
                    "t_done": {
                        "resolved": True,
                        "resolved_by_user": {"id": "u" * 24, "first_name": "Reviewer"},
                        "resolved_at": 1735094200000,
                        "messages": [{
                            "id": "m2", "timestamp": 1735094100000, "content": "已处理意见",
                            "user": {"id": "u" * 24, "first_name": "Reviewer"}
                        }],
                    },
                }
                open_rev = cli("--worktree", str(paper2), "comments")
                self.assertEqual(open_rev["status"], "ok")
                self.assertEqual(open_rev["open_comment_count"], 1)
                self.assertEqual(open_rev["resolved_comment_count"], 1)
                self.assertEqual(open_rev["comment_count"], 1)
                self.assertEqual(open_rev["comments"][0]["file"], "main.tex")
                self.assertEqual(open_rev["comments"][0]["start_line"], 2)
                self.assertEqual(open_rev["comments"][0]["quote"], "the typeset article")
                self.assertEqual(open_rev["comments"][0]["messages"][0]["content"], "1111，测试")
                self.assertEqual(open_rev["change_count"], 1)
                self.assertEqual(open_rev["changes"][0]["type"], "insert")
                self.assertEqual(open_rev["changes"][0]["text"], "建议修改")
                self.assertEqual(open_rev["changes"][0]["author"], "Advisor Wang")

                all_rev = cli("--worktree", str(paper2), "comments", "--all")
                self.assertEqual(all_rev["comment_count"], 2)
                only_file = cli("--worktree", str(paper2), "comments", "--file", "main.tex", "--all")
                self.assertEqual(only_file["comment_count"], 1)
                self.assertEqual(only_file["comments"][0]["doc_id"], doc_main_id)

                # Test reply-comment, resolve-comment (auto doc_id), and reopen-comment.
                rep = cli("--worktree", str(paper2), "reply-comment", "--thread", "t_open", "--content", "已按建议修改")
                self.assertEqual(rep["status"], "replied")
                after_rep = cli("--worktree", str(paper2), "comments", "--file", "main.tex")
                self.assertEqual(len(after_rep["comments"][0]["messages"]), 2)
                self.assertEqual(after_rep["comments"][0]["messages"][1]["content"], "已按建议修改")

                res = cli("--worktree", str(paper2), "resolve-comment", "--thread", "t_open")
                self.assertEqual(res["status"], "resolved")
                self.assertEqual(res["doc_id"], doc_main_id)
                self.assertEqual(cli("--worktree", str(paper2), "comments", "--file", "main.tex")["comment_count"], 0)

                reop = cli("--worktree", str(paper2), "reopen-comment", "--thread", "t_open", "--doc-id", doc_main_id)
                self.assertEqual(reop["status"], "reopened")
                self.assertEqual(cli("--worktree", str(paper2), "comments", "--file", "main.tex")["comment_count"], 1)

                # Test OT minimal-diff publish preserves inline comment and shifts its line from 2 -> 3!
                site.files["main.tex"] = (line1 + "\n这里测试 the typeset article 结尾").encode("utf-8")
                (paper2 / "main.tex").write_bytes(site.files["main.tex"])
                cli("--worktree", str(paper2), "init", "--project", URL, "--from-remote", "--force")
                uploads_before = len(site.uploads)
                (paper2 / "main.tex").write_bytes(
                    ("Inserted top line\n" + line1 + "\n这里测试 the typeset article 结尾").encode("utf-8")
                )
                ot_pub = cli("--worktree", str(paper2), "publish", "--", "main.tex")
                self.assertEqual(ot_pub["status"], "verified")
                self.assertEqual(len(site.uploads), uploads_before)  # Did NOT fall back to full-file /upload!
                self.assertEqual(len(getattr(site, "ot_updates", [])), 1)
                shifted = cli("--worktree", str(paper2), "comments", "--file", "main.tex")
                self.assertEqual(shifted["comments"][0]["start_line"], 3)
                self.assertEqual(shifted["comments"][0]["quote"], "the typeset article")
            finally:
                process.stdin.close()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                site.shutdown()
                site.server_close()

    def test_multi_profile_failover(self):
        node = os.environ.get("PAPER_SYNC_TEST_NODE") or shutil.which("node")
        version = subprocess.check_output([node, "-p", "process.versions.node"], text=True) if node else "0"
        if int(version.split(".")[0]) < 22:
            self.skipTest("Set PAPER_SYNC_TEST_NODE to Node 22+.")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paper, home = root / "paper", root / "state"
            paper.mkdir(); home.mkdir()
            env = dict(os.environ, PAPER_SYNC_HOME=str(home), PYTHONUTF8="1")
            (home / "bridge.json").write_text(json.dumps({"projects": [PROJECT], "key": secrets.token_hex(32)}))
            initial = {"main.tex": b"before"}
            baseline = root / "source.zip"
            baseline.write_bytes(make_zip(initial))

            # Old profile (expired school login) + New profile (valid school login) running simultaneously.
            old_site = ThreadingHTTPServer(("127.0.0.1", 0), School)
            old_site.files = initial.copy()
            old_site.tree = {"_id": ROOT_ID, "folders": []}
            old_site.folders = {ROOT_ID: ("", old_site.tree)}
            old_site.expired = True
            old_site.discard = False
            old_site.fail_once = None
            old_site.uploads = []

            new_site = ThreadingHTTPServer(("127.0.0.1", 0), School)
            new_site.files = initial.copy()
            new_site.tree = {"_id": ROOT_ID, "folders": []}
            new_site.folders = {ROOT_ID: ("", new_site.tree)}
            new_site.expired = False
            new_site.discard = False
            new_site.fail_once = None
            new_site.uploads = []

            threading.Thread(target=old_site.serve_forever, daemon=True).start()
            threading.Thread(target=new_site.serve_forever, daemon=True).start()

            old_proc = subprocess.Popen(
                [node, str(ROOT / "tests/native_shim.mjs"), sys.executable,
                 extension_id(), "http://127.0.0.1:" + str(old_site.server_port)],
                stdin=subprocess.PIPE, cwd=ROOT, env=env)
            new_proc = None

            def cli(*args, code=0):
                proc = subprocess.run([sys.executable, str(ROOT / "paper_sync.py"), *args],
                                      cwd=paper, env=env, capture_output=True, timeout=50)
                self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
                return json.loads(proc.stdout)

            def active_host_records():
                hosts = home / "hosts"
                return [p for p in hosts.glob("*.json") if not p.name.startswith("_")] if hosts.is_dir() else []

            try:
                cli("init", "--project", URL, "--baseline", str(baseline), "--transport", "background")
                # Wait until old profile host registers, and verify it reports authorization_required.
                for _ in range(60):
                    if len(active_host_records()) >= 1:
                        break
                    time.sleep(0.1)
                self.assertEqual(len(active_host_records()), 1)
                self.assertEqual(cli("status", "--online", code=3)["status"], "authorization_required")

                # Start second (new) profile while old profile stays open — no lock contention!
                new_proc = subprocess.Popen(
                    [node, str(ROOT / "tests/native_shim.mjs"), sys.executable,
                     extension_id(), "http://127.0.0.1:" + str(new_site.server_port)],
                    stdin=subprocess.PIPE, cwd=ROOT, env=env)
                for _ in range(60):
                    if len(active_host_records()) >= 2:
                        break
                    time.sleep(0.1)
                self.assertEqual(len(active_host_records()), 2)
                self.assertIsNone(old_proc.poll())
                self.assertIsNone(new_proc.poll())

                # Also drop a stale crashed host record to confirm automatic pruning.
                stale_id = "f" * 32
                stale_ep = (r"\\.\pipe\sysu-paper-sync-" + hashlib.sha256(
                    os.fsencode(os.path.normcase(str(home.resolve())))).hexdigest()[:24] + "-" + stale_id[:12]
                    if os.name == "nt" else str(home.resolve() / "hosts" / (stale_id + ".sock")))
                stale_record = home / "hosts" / (stale_id + ".json")
                stale_record.write_text(json.dumps({
                    "id": stale_id, "endpoint": stale_ep,
                    "family": "AF_PIPE" if os.name == "nt" else "AF_UNIX",
                    "pid": 999999, "started": time.time() + 1000.0
                }), encoding="utf-8")

                # CLI should prune stale host, skip expired old profile, and succeed via new profile!
                self.assertEqual(cli("status", "--online")["connection"], "ready")
                self.assertFalse(stale_record.exists())
                (paper / "main.tex").write_bytes(b"updated via new profile\n")
                self.assertEqual(cli("publish", "--", "main.tex")["status"], "verified")
                self.assertEqual(new_site.files["main.tex"], b"updated via new profile\n")
                self.assertEqual(old_site.uploads, [])

                # Close old profile cleanly; new profile keeps working and old record is cleaned up.
                old_proc.stdin.close()
                old_proc.wait(timeout=10)
                old_proc = None
                for _ in range(40):
                    if len(active_host_records()) == 1:
                        break
                    time.sleep(0.1)
                self.assertEqual(len(active_host_records()), 1)
                self.assertEqual(cli("status", "--online")["connection"], "ready")
            finally:
                for p in (old_proc, new_proc):
                    if p is not None:
                        try:
                            p.stdin.close()
                        except OSError:
                            pass
                        try:
                            p.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            p.kill()
                            p.wait()
                old_site.shutdown(); old_site.server_close()
                new_site.shutdown(); new_site.server_close()


if __name__ == "__main__":
    unittest.main()
