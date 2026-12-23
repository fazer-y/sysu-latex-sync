import os
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from test_background import PROJECT, ROOT, ROOT_ID, School, ThreadingHTTPServer, URL, make_zip


class HttpsOnly(unittest.TestCase):
    def test_authorized_http_without_browser(self):
        node = os.environ.get("PAPER_SYNC_TEST_NODE") or shutil.which("node")
        if not node or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 22:
            self.skipTest("Set PAPER_SYNC_TEST_NODE to Node 22+.")
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp); paper = work / "paper"; client = work / "client"
            paper.mkdir(); client.mkdir()
            (client / "package.json").write_text('{"type":"module"}')
            (client / "cli.js").write_text("// fixture login client")
            (client / "config.js").write_text("export const getSessionCookieName = () => 'overleaf.sid';\n"
                                             "export const getSessionCookie = () => 'dedicated-test';")
            site = ThreadingHTTPServer(("127.0.0.1", 0), School)
            site.files = {"main.tex": b"original", "other.tex": b"collaborator"}
            site.tree = {"_id": ROOT_ID, "folders": []}; site.folders = {ROOT_ID: ("", site.tree)}
            site.uploads = []; site.expired = site.discard = False; site.fail_once = None
            site.socket_only = True
            baseline = work / "common.zip"; baseline.write_bytes(make_zip(site.files))
            env = dict(os.environ, PAPER_SYNC_HOME=str(work / "state"), PYTHONUTF8="1",
                       PAPER_SYNC_TEST_ORIGIN="http://127.0.0.1:" + str(site.server_port),
                       NODE_OPTIONS="--import=" + (ROOT / "tests/fixture_fetch.mjs").as_uri())
            threading.Thread(target=site.serve_forever, daemon=True).start()
            def cli(*args, code=0):
                p = subprocess.run([sys.executable, str(ROOT / "paper_sync.py"), *args],
                                   cwd=paper, env=env, capture_output=True, timeout=20)
                self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
                return json.loads(p.stdout)
            try:
                cli("setup-https", "--node", node, "--client", str(client / "cli.js"))
                cli("init", "--project", URL, "--baseline", str(baseline), "--transport", "https")
                self.assertEqual(cli("status", "--online")["transport"], "https")
                first_list = cli("list-files")
                self.assertEqual(first_list["project"], URL)
                self.assertEqual(first_list["count"], 2)
                (paper / "main.tex").write_bytes(b"edited\r\n")
                (paper / "图").mkdir()
                binary = os.urandom(1_100_000); (paper / "图/fig.pdf").write_bytes(binary)
                self.assertEqual(cli("publish", "--", "main.tex", "图/fig.pdf")["status"], "verified")
                self.assertEqual(site.files, {"main.tex": b"edited\n", "other.tex": b"collaborator", "图/fig.pdf": binary})
                self.assertIn({"path": "图/fig.pdf", "type": "file"}, cli("list-files")["files"])
                self.assertEqual(cli("publish", "--", "main.tex", "图/fig.pdf")["status"], "no_local_changes")
                compiled = cli("compile", "--pdf", str(work / "compiled.pdf"))
                self.assertEqual(compiled["status"], "compiled")
                self.assertTrue((work / "compiled.pdf").read_bytes().startswith(b"%PDF-1.7"))
                (paper / "main.tex").write_bytes(b"local next")
                site.files["main.tex"] = b"coauthor next"
                self.assertEqual(cli("publish", "main.tex", code=2)["conflicts"], ["main.tex"])
                self.assertEqual(len(site.uploads), 2)
                site.listing_project = "f" * 24
                self.assertEqual(cli("list-files", code=1)["status"], "wrong_project")
                site.expired = True
                self.assertEqual(cli("list-files", code=3)["status"], "authorization_required")
                self.assertEqual(cli("status", "--online", code=3)["status"], "authorization_required")
            finally:
                site.shutdown(); site.server_close()
