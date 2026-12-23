"""Pure-Python unit tests covering v1.4.0 fixes and CLI state behavior."""
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import paper_bridge
import paper_sync


PROJECT_A = "https://latex.sysu.edu.cn/project/" + ("a" * 24)
PROJECT_B = "https://latex.sysu.edu.cn/project/" + ("b" * 24)


def write_zip(path, files):
    buf = io.BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    path.write_bytes(buf.getvalue())


class CoreFixesTest(unittest.TestCase):
    def test_crlf_remote_zip_matches_lf_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            paper = Path(tmp) / "paper"
            paper.mkdir()
            baseline = Path(tmp) / "remote.zip"
            # Remote has CRLF in .tex and .bib, raw bytes in .png, and a non-UTF-8 .txt (must not crash).
            write_zip(baseline, {
                "main.tex": b"\\section{Intro}\r\nHello\r\n",
                "ref.bib": b"@article{k,\r\n  title={T}\r\n}\r\n",
                "fig.png": b"\x89PNG\r\n\x1a\nRAW",
                "legacy.txt": b"\xff\xfe\r\n",
            })
            (paper / "main.tex").write_bytes(b"\\section{Intro}\nHello\n")
            (paper / "ref.bib").write_bytes(b"@article{k,\n  title={T}\n}\n")
            (paper / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\nRAW")
            (paper / "legacy.txt").write_bytes(b"\xff\xfe\r\n")

            paper_sync.initialize(root, PROJECT_A, paper, source=baseline, transport="background")
            changes = paper_sync.local_changes(root, PROJECT_A, paper)
            self.assertEqual(changes["modified"], [])
            self.assertEqual(changes["added"], [])
            self.assertEqual(changes["missing"], [])
            self.assertEqual(changes["invalid_utf8"], ["legacy.txt"])
            self.assertEqual(changes["unchanged_count"], 3)

    def test_init_from_remote_and_force_rebind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            paper = Path(tmp) / "paper"
            paper.mkdir()
            (paper / "main.tex").write_bytes(b"v2\n")

            remote_v1 = {"main.tex": b"v1\n"}
            remote_v2 = {"main.tex": b"v2\n", "extra.tex": b"x\n"}
            current = [remote_v1]

            class FakeTransport:
                def snapshot(self, path):
                    write_zip(Path(path), current[0])

            with mock.patch.object(paper_sync, "transport_for", return_value=FakeTransport()):
                res1 = paper_sync.initialize(root, PROJECT_A, paper, transport="background", from_remote=True)
                self.assertEqual(res1["status"], "bound")
                self.assertEqual(res1["baseline_files"], 1)
                self.assertNotIn("rebound", res1)

                # Without --force, init returns already_bound and preserves old baseline.
                current[0] = remote_v2
                res_dup = paper_sync.initialize(root, PROJECT_A, paper, transport="background", from_remote=True)
                self.assertEqual(res_dup["status"], "already_bound")
                self.assertEqual(paper_sync.local_changes(root, PROJECT_A, paper)["modified"], ["main.tex"])

                # With --force, baseline and transport update cleanly.
                res_force = paper_sync.initialize(
                    root, PROJECT_A, paper, transport="https", from_remote=True, force=True
                )
                self.assertEqual(res_force["status"], "bound")
                self.assertTrue(res_force["rebound"])
                self.assertEqual(res_force["baseline_files"], 2)
                self.assertEqual(res_force["transport"], "https")
                changes = paper_sync.local_changes(root, PROJECT_A, paper)
                self.assertEqual(changes["modified"], [])
                self.assertEqual(changes["missing"], ["extra.tex"])

    def test_verified_round_is_pruned_while_incomplete_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            paper = Path(tmp) / "paper"
            paper.mkdir()
            base_zip = Path(tmp) / "base.zip"
            write_zip(base_zip, {"main.tex": b"old\n"})
            paper_sync.initialize(root, PROJECT_A, paper, source=base_zip, transport="background")

            (paper / "main.tex").write_bytes(b"new\n")
            prep, code = paper_sync.prepare(root, PROJECT_A, ["main.tex"], paper)
            self.assertEqual(code, 0)
            round_dir = root / "rounds" / prep["round"]
            self.assertTrue(round_dir.is_dir())

            # Incomplete verification must keep round directory for resume.
            inc, inc_code = paper_sync.examine(root, PROJECT_A, prep["round"], base_zip, verify=True)
            self.assertEqual(inc_code, 2)
            self.assertEqual(inc["status"], "incomplete")
            self.assertTrue(round_dir.is_dir())

            # Verified round must prune its rounds/<id> directory after advancing baseline.
            after_zip = Path(tmp) / "after.zip"
            write_zip(after_zip, {"main.tex": b"new\n"})
            ver, ver_code = paper_sync.examine(root, PROJECT_A, prep["round"], after_zip, verify=True)
            self.assertEqual(ver_code, 0)
            self.assertEqual(ver["status"], "verified")
            self.assertFalse(round_dir.exists())

    def test_job_router_drops_stale_frames_without_blocking(self):
        router = paper_bridge._JobRouter()
        stale_id = "0" * 32
        active_id = "1" * 32
        # Dispatching many stale frames when idle must not block or raise.
        for _ in range(100):
            self.assertFalse(router.dispatch({"id": stale_id, "kind": "error", "status": "cancelled"}))

        q = router.activate(active_id)
        self.assertFalse(router.dispatch({"id": stale_id, "kind": "data", "data": "AA=="}))
        self.assertTrue(router.dispatch({"id": active_id, "kind": "done", "size": 0}))
        self.assertEqual(q.get_nowait(), {"id": active_id, "kind": "done", "size": 0})
        self.assertTrue(q.empty())

        router.deactivate(active_id)
        self.assertFalse(router.dispatch({"id": active_id, "kind": "error", "status": "late"}))

    def test_setup_bridge_optional_project_preserves_existing_projects(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            fake_bin = Path(tmp) / ("sysu-paper-native.exe" if os.name == "nt" else "sysu-paper-native")
            fake_bin.write_bytes(b"")
            with mock.patch.dict(os.environ, {"PAPER_SYNC_HOME": str(home)}), \
                 mock.patch.object(paper_bridge.shutil, "which", return_value=str(fake_bin)):
                if os.name == "nt":
                    fake_key = mock.MagicMock()
                    fake_key.__enter__.return_value = fake_key
                    with mock.patch("winreg.CreateKey", return_value=fake_key), \
                         mock.patch("winreg.SetValueEx"):
                        r0 = paper_bridge.setup()
                        self.assertEqual(r0["status"], "host_registered")
                        self.assertEqual(r0["projects"], [])
                        self.assertNotIn("project", r0)
                        self.assertTrue((home / "chrome-extension/manifest.json").is_file())

                        r1 = paper_bridge.setup(PROJECT_A)
                        self.assertEqual(r1["projects"], ["a" * 24])
                        r2 = paper_bridge.setup(PROJECT_B)
                        self.assertEqual(r2["projects"], ["a" * 24, "b" * 24])
                        # Calling without project must keep existing projects intact.
                        r3 = paper_bridge.setup()
                        self.assertEqual(r3["projects"], ["a" * 24, "b" * 24])
                else:
                    with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / "xdg")}):
                        r0 = paper_bridge.setup()
                        self.assertEqual(r0["projects"], [])
                        r1 = paper_bridge.setup(PROJECT_A)
                        self.assertEqual(r1["projects"], ["a" * 24])
                        r2 = paper_bridge.setup()
                        self.assertEqual(r2["projects"], ["a" * 24])

    def test_timeout_hierarchy_is_relaxed_and_ordered(self):
        site_js = (ROOT / "sysu_paper_extension/site.js").read_text(encoding="utf-8")
        req_match = re.search(r"options\.timeoutMs\s*\?\?\s*(\d+)", site_js)
        comp_match = re.search(r"compile\(consume\)[\s\S]*?timeoutMs:\s*(\d+)", site_js)
        self.assertIsNotNone(req_match)
        self.assertIsNotNone(comp_match)
        req_s = int(req_match.group(1)) / 1000
        comp_s = int(comp_match.group(1)) / 1000
        self.assertGreaterEqual(req_s, 120)
        self.assertGreaterEqual(comp_s, 300)
        self.assertGreater(paper_bridge.TIMEOUT, comp_s)

    def test_mcp_module_imports_cleanly(self):
        import paper_mcp
        self.assertTrue(callable(paper_mcp.main))


if __name__ == "__main__":
    unittest.main()
