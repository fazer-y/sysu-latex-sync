"""Optional real Chrome for Testing integration. Uses a disposable profile, host name and local test site."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import winreg

from test_background import PROJECT, ROOT, ROOT_ID, School, ThreadingHTTPServer, URL, make_zip
from paper_bridge import extension_id


def run():
    node = os.environ["PAPER_SYNC_TEST_NODE"]
    browser = os.environ["PAPER_SYNC_TEST_CHROME"]
    playwright = os.environ["PAPER_SYNC_TEST_PLAYWRIGHT"]
    host_binary = os.environ["PAPER_SYNC_TEST_NATIVE"]
    with tempfile.TemporaryDirectory(prefix="sysu-paper-chrome-") as tmp:
        work = Path(tmp)
        assets, state, paper = (work / name for name in ("extension", "state", "paper"))
        for directory in (assets, state, paper):
            directory.mkdir()
        env = dict(os.environ, PAPER_SYNC_HOME=str(state), PYTHONUTF8="1")
        (state / "bridge.json").write_text(json.dumps({"projects": [PROJECT], "key": secrets.token_hex(32)}))
        host = "edu.sysu.paper_sync_test_" + secrets.token_hex(10)
        site = ThreadingHTTPServer(("127.0.0.1", 0), School)
        site.files = {"main.tex": b"old", "coauthor.tex": b"preserve"}
        site.tree = {"_id": ROOT_ID, "folders": []}
        site.folders = {ROOT_ID: ("", site.tree)}
        site.uploads = []
        site.expired = site.discard = False
        site.fail_once = None
        site.socket_only = True
        http = "http://127.0.0.1:" + str(site.server_port)
        baseline = work / "source.zip"
        baseline.write_bytes(make_zip(site.files))
        source = ROOT / "sysu_paper_extension"
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        manifest["host_permissions"] = ["http://127.0.0.1/*"]
        (assets / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        for name, old, new in (("background.js", "edu.sysu.paper_sync", host),
                               ("site.js", "https://latex.sysu.edu.cn", http)):
            (assets / name).write_text((source / name).read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
        descriptor = work / "host.json"
        descriptor.write_text(json.dumps({"name": host, "type": "stdio", "path": host_binary,
            "description": "Isolated integration test", "allowed_origins": ["chrome-extension://" + extension_id() + "/"]}))
        keys = []
        launch = None
        threading.Thread(target=site.serve_forever, daemon=True).start()
        try:
            for vendor in (r"Google\Chrome", r"Google\Chrome for Testing", "Chromium"):
                key = "Software\\" + vendor + "\\NativeMessagingHosts\\" + host
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as record:
                    winreg.SetValueEx(record, None, 0, winreg.REG_SZ, str(descriptor))
                keys.append(key)
            launch = subprocess.Popen([node, str(ROOT / "tests/chrome_driver.mjs"), playwright,
                                       browser, str(work / "profile"), str(assets), http],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
            assert launch.stdout.readline().strip() == b"BACKGROUND_READY", "test browser startup failed"

            def cli(*args):
                proc = subprocess.run([sys.executable, str(ROOT / "paper_sync.py"), *args],
                                      env=env, cwd=paper, capture_output=True, timeout=25)
                assert proc.stdout, proc.stderr
                return proc.returncode, json.loads(proc.stdout)

            assert cli("init", "--project", URL, "--baseline", str(baseline), "--transport", "background")[0] == 0
            for _ in range(20):
                code, result = cli("status", "--online")
                if code == 0: break
                time.sleep(0.25)
            assert code == 0, result
            (paper / "main.tex").write_bytes(b"new via real Chrome's background worker")
            (paper / "figures").mkdir()
            figure = os.urandom(1_400_000)
            (paper / "figures/result.pdf").write_bytes(figure)
            code, result = cli("publish", "main.tex", "figures/result.pdf")
            assert code == 0 and result["status"] == "verified", result
            assert site.files["figures/result.pdf"] == figure and site.files["coauthor.tex"] == b"preserve"
            assert site.files["main.tex"] == (paper / "main.tex").read_bytes()
            assert cli("publish", "main.tex")[1]["status"] == "no_local_changes"
            print("PASS: real headless Chromium, registered native executable, HttpOnly SameSite=Strict fixture "
                  "session, background HTTPS-client logic, multipart upload and ZIP verification. No project tab open.")
        finally:
            if launch:
                launch.stdin.close()
                try:
                    launch.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    launch.kill(); launch.wait()
            for key in reversed(keys):
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            site.shutdown(); site.server_close()


if __name__ == "__main__":
    run()
