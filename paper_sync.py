#!/usr/bin/env python3
"""Publish selected files from a local manuscript mirror to SYSU LaTeX."""

import argparse
import datetime
import errno
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

LATEX_TEXT = {
    ".tex", ".latex", ".ltx", ".bib", ".bibtex", ".bst", ".bbl",
    ".cls", ".sty", ".bbx", ".cbx", ".lbx", ".def", ".cfg", ".clo",
    ".tikz", ".pgf", ".txt", ".md",
}


class Busy(Exception):
    pass


@contextmanager
def exclusive(path):
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise Busy(path.name) from exc
            raise
        # Closing the handle releases the lock on both platforms, including on process exit.
        yield


def app_home():
    override = os.environ.get("PAPER_SYNC_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "SYSUPaperSync"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "sysu-paper-sync"


def binding_path(worktree):
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(worktree.resolve())))).hexdigest()
    return app_home() / "projects" / key


def find_root(start):
    for parent in (start, *start.parents):
        bound = binding_path(parent)
        if (bound / "project.json").is_file():
            return bound
        if (parent / "project.json").is_file() and (parent / "source.zip").is_file():
            return parent
    raise ValueError("No project binding here. Run paper-sync init in the manuscript folder.")


def project_id_from(url):
    match = re.fullmatch(r"https://latex\.sysu\.edu\.cn/project/([a-f0-9]{24})/?", url)
    if not match:
        raise ValueError("Expected an HTTPS project URL on latex.sysu.edu.cn.")
    return match.group(1)


def initialize(root, project, worktree, source=None, transport="background", from_remote=False, force=False):
    project_id_from(project)
    if not worktree.is_dir():
        raise ValueError("The local manuscript folder does not exist.")
    if bool(source) == bool(from_remote):
        raise ValueError("Specify either --baseline or --from-remote (not both).")
    root.mkdir(parents=True, exist_ok=True)
    with exclusive(root / "sync.lock"):
        config_path = root / "project.json"
        existed = config_path.exists()
        if existed and not force:
            old = json.loads(config_path.read_text(encoding="utf-8"))
            if old.get("url", "").rstrip("/") != project.rstrip("/") or Path(old.get("worktree", root / "paper")).resolve() != worktree:
                raise ValueError("This state directory is already bound to another mirror. Pass --force to rebind.")
            return {"status": "already_bound", "project": old["url"], "state": str(root)}
        # The baseline snapshot is read as data, never extracted over the manuscript.
        if from_remote:
            with tempfile.TemporaryDirectory(dir=root) as temporary:
                snapshot_path = Path(temporary) / "baseline.zip"
                transport_for(root, project, transport).snapshot(snapshot_path)
                files = zip_hashes(snapshot_path)
        else:
            files = zip_hashes(source)
        if not files:
            raise ValueError("The source ZIP contains no files.")
        save_json(root / "sync-state.json", {"project": project, "files": files})
        save_json(config_path, {"url": project, "worktree": str(worktree), "transport": transport})
        result = {"status": "bound", "project": project, "worktree": str(worktree),
                  "baseline_files": len(files), "transport": transport, "state": str(root)}
        if existed:
            result["rebound"] = True
        return result


def digest(stream):
    result = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        result.update(block)
    return result.hexdigest()


def canonical_zip_bytes(data, name):
    if PurePosixPath(name).suffix.lower() in LATEX_TEXT:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return data
        return data.replace(b"\r\n", b"\n")
    return data


def zip_hashes(path, selected=None):
    hashes = {}
    with ZipFile(path) as archive:
        for entry in archive.infolist():
            name = entry.filename
            if entry.is_dir() or (selected is not None and name not in selected):
                continue
            if name in hashes:
                raise ValueError("Duplicate path in source ZIP: " + name)
            with archive.open(entry) as stream:
                if PurePosixPath(name).suffix.lower() in LATEX_TEXT:
                    hashes[name] = hashlib.sha256(canonical_zip_bytes(stream.read(), name)).hexdigest()
                else:
                    hashes[name] = digest(stream)
    return hashes


def save_json(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            json.dump(value, output, ensure_ascii=False, indent=2, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


@contextmanager
def baseline(root, project):
    with exclusive(root / "sync.lock"):
        path = root / "sync-state.json"
        if path.exists():
            state = json.loads(path.read_text(encoding="utf-8"))
        else:
            state = {"project": project, "files": zip_hashes(root / "source.zip")}
            save_json(path, state)
        if state["project"] != project:
            raise ValueError("The baseline belongs to a different project.")
        yield state


def source_path(paper, name):
    relative = PurePosixPath(name)
    if (not relative.parts or relative.is_absolute() or ".." in relative.parts
            or "\\" in name or ":" in name or relative.as_posix() != name):
        raise ValueError("Expected a project-relative file path: " + name)
    path = paper / name
    resolved = path.resolve()
    try:
        actual = resolved.relative_to(paper).as_posix()
    except ValueError as exc:
        raise ValueError("Expected a regular manuscript file: " + name) from exc
    if actual != name or not resolved.is_file():
        raise ValueError("Expected a regular manuscript file (exact relative path): " + name)
    return resolved


def canonical_bytes(path, name):
    data = path.read_bytes()
    if PurePosixPath(name).suffix.lower() in LATEX_TEXT:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Overleaf expects UTF-8 text for " + name) from exc
        data = data.replace(b"\r\n", b"\n")
    return data


def local_changes(root, project, worktree=None):
    paper = Path(worktree or root / "paper").resolve()
    with baseline(root, project) as state:
        previous = state["files"]
    modified, added, invalid_utf8 = [], [], []
    seen = set()
    unchanged = 0
    for dirpath, dirnames, filenames in os.walk(paper):
        dirnames[:] = sorted(d for d in dirnames if d != ".git" and not (Path(dirpath) / d).is_symlink())
        for filename in sorted(filenames):
            full = Path(dirpath) / filename
            if full.is_symlink() or not full.is_file():
                continue
            name = full.relative_to(paper).as_posix()
            seen.add(name)
            try:
                target = hashlib.sha256(canonical_bytes(full, name)).hexdigest()
            except ValueError:
                invalid_utf8.append(name)
                continue
            if name not in previous:
                added.append(name)
            elif previous[name] != target:
                modified.append(name)
            else:
                unchanged += 1
    missing = sorted(name for name in previous if name not in seen)
    return {
        "status": "ok",
        "project": project,
        "worktree": str(paper),
        "modified": modified,
        "added": added,
        "missing": missing,
        "invalid_utf8": invalid_utf8,
        "unchanged_count": unchanged,
    }


def prepare(root, project, names, worktree=None):
    paper = Path(worktree or root / "paper").resolve()
    with baseline(root, project) as state:
        previous = state["files"]

    # The same bytes are hashed and archived, even if editing continues later.
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        staging = Path(temporary)
        files = {}
        with ZipFile(staging / "payload.zip", "w", compression=ZIP_DEFLATED) as payload:
            canonical = {name.replace("\\", "/") if os.name == "nt" else name for name in names}
            for name in sorted(canonical):
                data = canonical_bytes(source_path(paper, name), name)
                target = hashlib.sha256(data).hexdigest()
                if previous.get(name) != target:
                    files[name] = {"base": previous.get(name), "target": target}
                    payload.writestr(name, data)
        if not files:
            return {"status": "no_local_changes", "project": project}, 0
        round_id = uuid.uuid4().hex
        folder = root / "rounds" / round_id
        folder.parent.mkdir(exist_ok=True)
        save_json(staging / "manifest.json", {"project": project, "files": files})
        staging.rename(folder)
    return {"status": "prepared", "round": round_id, "project": project,
            "files": sorted(files), "bundle": str(folder / "payload.zip")}, 0


def read_round(root, project, round_id):
    if not re.fullmatch("[a-f0-9]{32}", round_id):
        raise ValueError("Invalid publication round.")
    folder = root / "rounds" / round_id
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if manifest["project"] != project:
        raise ValueError("The round belongs to a different project.")
    return folder, manifest["files"]


def examine(root, project, round_id, web_zip, verify):
    folder, files = read_round(root, project, round_id)
    remote = zip_hashes(web_zip, files)
    upload, matching, conflicts = [], [], []
    with baseline(root, project) as state:
        for name, expected in files.items():
            known = state["files"].get(name)
            current = remote.get(name)
            if known not in (expected["base"], expected["target"]):
                conflicts.append(name)
            elif current == expected["target"]:
                matching.append(name)
            elif known == expected["base"] and current == expected["base"]:
                upload.append(name)
            else:
                conflicts.append(name)

        if conflicts:
            status = "conflict"
        elif verify and upload:
            status = "incomplete"
        elif verify:
            state["files"].update({name: entry["target"] for name, entry in files.items()})
            save_json(root / "sync-state.json", state)
            shutil.rmtree(folder, ignore_errors=True)
            status = "verified"
        else:
            status = "checked"
    return {"status": status, "round": round_id, "upload": upload,
            "matching": matching, "conflicts": conflicts}, (2 if status in ("conflict", "incomplete") else 0)


class HttpsCLI:
    """Optional HTTPS client using an independently authorized olcli installation."""

    def __init__(self, root, project):
        from paper_bridge import BridgeError
        self.root = root
        self.project_id = project_id_from(project)
        bundled = root / "cli/node_modules/.bin/olcli"
        auth_root = root / "auth" if (root / "auth").is_dir() else app_home() / "olcli-auth"
        self.env = dict(os.environ, OVERLEAF_BASE_URL="https://latex.sysu.edu.cn",
                        OVERLEAF_COOKIE_NAME="overleaf.sid", XDG_CONFIG_HOME=str(auth_root))
        if os.name == "nt":
            self.env["APPDATA"] = str(app_home() / "olcli-auth/roaming")
            self.env["LOCALAPPDATA"] = str(app_home() / "olcli-auth/local")
        configured = app_home() / "https-client.json"
        if configured.is_file():
            tool = json.loads(configured.read_text(encoding="utf-8"))
            self.command = [tool["node"], tool["cli"]]
        else:
            tool = bundled if bundled.is_file() else shutil.which("olcli")
            if not tool:
                raise BridgeError("cli_unavailable", "Install olcli or configure the background transport.")
            js = Path(tool).resolve()
            if os.name == "nt" and js.suffix.lower() in (".cmd", ".bat", ".ps1"):
                js = Path(tool).parent / "node_modules/@aloth/olcli/dist/cli.js"
            node = shutil.which("node")
            if not node or not (js.parent / "config.js").is_file():
                raise BridgeError("cli_unavailable", "Use setup-https with the installed olcli entry file.")
            self.command = [node, str(js)]

    def request(self, op, *args):
        from paper_bridge import BridgeError
        adapter = Path(__file__).resolve().parent / "sysu_paper_extension/https_client.mjs"
        node, entry = self.command
        proc = subprocess.run([node, str(adapter), entry, op, self.project_id, *args],
                              cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=360)
        try:
            reply = json.loads(proc.stdout)
        except ValueError as exc:
            raise BridgeError("transport_error", "The HTTPS client did not return a valid response.") from exc
        if proc.returncode or reply.get("status") != "ok":
            raise BridgeError(reply.get("status", "transport_error"), reply.get("detail", "HTTPS request failed."))

    def check(self):
        self.request("check")

    def login(self, email):
        # Only a school-provisioned local account can use this terminal flow.
        completed = subprocess.run([*self.command, "auth", "--email", email], cwd=self.root, env=self.env,
                                   stdout=sys.stderr)
        if completed.returncode:
            from paper_bridge import BridgeError
            raise BridgeError("authorization_required", "The school login did not complete.")

    def snapshot(self, path):
        self.request("snapshot", str(path))

    def entities(self, path):
        self.request("entities", str(path))

    def compile(self, path):
        self.request("compile", str(path))

    def output(self, path, output_url):
        self.request("output", str(path), output_url)

    def review(self, path, file_path=None):
        self.request("review", str(path), file_path or "")

    def comment_action(self, path, payload_json):
        self.request("comment_action", str(path), payload_json)

    def upload(self, path, name):
        self.request("upload", str(path), name, mimetypes.guess_type(name)[0] or "application/octet-stream")


def transport_for(root, project, mode):
    if mode == "background":
        from paper_bridge import BrowserTransport
        return BrowserTransport(project)
    if mode == "https":
        return HttpsCLI(root, project)
    raise ValueError("Unknown publishing transport.")


def list_files(root, project, mode):
    from paper_bridge import BridgeError
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        path = Path(temporary) / "entities.json"
        transport_for(root, project, mode).entities(path)
        try:
            payload = json.loads(path.read_bytes())
        except ValueError as exc:
            raise BridgeError("unexpected_response", "The project file list was not valid JSON.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("entities"), list):
        raise BridgeError("unexpected_response", "Missing project file list.")
    if "project_id" in payload and payload["project_id"] != project_id_from(project):
        raise BridgeError("wrong_project", "The file list belongs to a different project.")
    files = []
    for item in payload["entities"]:
        if (not isinstance(item, dict) or item.get("type") not in ("doc", "file")
                or not isinstance(item.get("path"), str) or not item["path"].strip("/")):
            raise BridgeError("unexpected_response", "Invalid entry in the project file list.")
        files.append({"path": item["path"].lstrip("/"), "type": item["type"]})
    return {"status": "listed", "project": project, "count": len(files), "files": files}


def format_timestamp(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if value > 1e11 else float(value)
        return datetime.datetime.fromtimestamp(seconds, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value)


def format_author(user, users_map=None):
    if isinstance(user, dict):
        full = " ".join(part for part in (user.get("first_name"), user.get("last_name")) if part).strip()
        return full or user.get("name") or user.get("email") or user.get("id") or user.get("_id")
    if isinstance(user, str) and users_map and user in users_map:
        return format_author(users_map[user])
    return str(user) if user else None


def fetch_comments(root, project, mode, file_path=None, include_resolved=False):
    from paper_bridge import BridgeError
    target_file = file_path.replace("\\", "/").lstrip("/") if file_path else None
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        path = Path(temporary) / "review.json"
        transport_for(root, project, mode).review(path, target_file)
        try:
            payload = json.loads(path.read_bytes())
        except ValueError as exc:
            raise BridgeError("unexpected_response", "The review payload was not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise BridgeError("unexpected_response", "Unexpected review response.")

    threads = payload.get("threads") if isinstance(payload.get("threads"), dict) else {}
    users_map = payload.get("users") if isinstance(payload.get("users"), dict) else {}
    anchors = payload.get("comment_anchors") if isinstance(payload.get("comment_anchors"), list) else []
    raw_changes = payload.get("changes") if isinstance(payload.get("changes"), list) else []

    def build_messages(thread_obj):
        msgs = []
        for msg in (thread_obj.get("messages") or []):
            if not isinstance(msg, dict):
                continue
            msgs.append({
                "id": msg.get("id"),
                "timestamp": format_timestamp(msg.get("timestamp")),
                "author": format_author(msg.get("user"), users_map),
                "content": msg.get("content", ""),
            })
        return msgs

    all_comments = []
    seen_threads = set()
    for anchor in anchors:
        if not isinstance(anchor, dict):
            continue
        tid = anchor.get("thread_id")
        if tid:
            seen_threads.add(tid)
        thread = threads.get(tid) if (tid and isinstance(threads.get(tid), dict)) else {}
        resolved = bool(thread.get("resolved", False))
        all_comments.append({
            "thread_id": tid,
            "id": anchor.get("id"),
            "doc_id": anchor.get("doc_id"),
            "file": anchor.get("file"),
            "start_line": anchor.get("start_line"),
            "start_col": anchor.get("start_col"),
            "end_line": anchor.get("end_line"),
            "end_col": anchor.get("end_col"),
            "quote": anchor.get("quote", ""),
            "context": anchor.get("context", ""),
            "resolved": resolved,
            "resolved_by": format_author(thread.get("resolved_by_user"), users_map),
            "resolved_at": format_timestamp(thread.get("resolved_at")),
            "messages": build_messages(thread),
        })

    if not target_file:
        for tid, thread in sorted(threads.items()):
            if tid in seen_threads or not isinstance(thread, dict):
                continue
            resolved = bool(thread.get("resolved", False))
            all_comments.append({
                "thread_id": tid,
                "id": None,
                "doc_id": None,
                "file": None,
                "start_line": None,
                "start_col": None,
                "end_line": None,
                "end_col": None,
                "quote": "",
                "context": "",
                "resolved": resolved,
                "resolved_by": format_author(thread.get("resolved_by_user"), users_map),
                "resolved_at": format_timestamp(thread.get("resolved_at")),
                "messages": build_messages(thread),
            })

    all_comments.sort(key=lambda c: (
        c.get("file") or "\uffff",
        c.get("start_line") or 0,
        c.get("start_col") or 0,
        c.get("thread_id") or c.get("id") or "",
    ))
    open_count = sum(1 for c in all_comments if not c["resolved"])
    resolved_count = sum(1 for c in all_comments if c["resolved"])
    visible_comments = all_comments if include_resolved else [c for c in all_comments if not c["resolved"]]

    changes = []
    for item in raw_changes:
        if not isinstance(item, dict):
            continue
        changes.append({
            "id": item.get("id"),
            "file": item.get("file"),
            "type": item.get("type"),
            "start_line": item.get("start_line"),
            "start_col": item.get("start_col"),
            "end_line": item.get("end_line"),
            "end_col": item.get("end_col"),
            "text": item.get("text", ""),
            "context": item.get("context", ""),
            "author": format_author(item.get("user_id"), users_map),
            "timestamp": format_timestamp(item.get("timestamp")),
        })
    changes.sort(key=lambda c: (
        c.get("file") or "\uffff",
        c.get("start_line") or 0,
        c.get("start_col") or 0,
        c.get("id") or "",
    ))

    result = {
        "status": "ok",
        "project": project,
        "threads_supported": bool(payload.get("threads_supported", True)),
        "scanned_docs": payload.get("scanned_docs", []),
        "comments": visible_comments,
        "changes": changes,
        "comment_count": len(visible_comments),
        "open_comment_count": open_count,
        "resolved_comment_count": resolved_count,
        "change_count": len(changes),
    }
    if payload.get("doc_errors"):
        result["doc_errors"] = payload["doc_errors"]
    return result


def run_comment_action(root, project, mode, action, thread_id, content=None, doc_id=None):
    from paper_bridge import BridgeError
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", thread_id or ""):
        raise ValueError("Invalid comment thread ID.")
    payload = {"action": action, "thread_id": thread_id}
    if action == "reply":
        if not content or not content.strip():
            raise ValueError("Reply content cannot be empty.")
        payload["content"] = content
    elif action in ("resolve", "reopen"):
        if doc_id:
            if not re.fullmatch(r"[a-f0-9]{24}", doc_id):
                raise ValueError("Invalid doc ID.")
            payload["doc_id"] = doc_id
    else:
        raise ValueError("Unsupported comment action: " + str(action))
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        path = Path(temporary) / "comment_action.json"
        transport_for(root, project, mode).comment_action(
            path, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
        try:
            reply = json.loads(path.read_bytes())
        except ValueError as exc:
            raise BridgeError("unexpected_response", "The comment action response was not valid JSON.") from exc
    if not isinstance(reply, dict):
        raise BridgeError("unexpected_response", "Unexpected comment action response.")
    reply.setdefault("project", project)
    return reply


def download_snapshot(root, project, mode, destination):
    target = Path(destination).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
        transport_for(root, project, mode).snapshot(temporary)
        files = zip_hashes(temporary)
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return {"status": "downloaded", "project": project, "output": str(target), "files": len(files)}


def atomic_output_download(client, output_url, destination, expected_prefix=None):
    from paper_bridge import BridgeError
    target = Path(destination).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
        client.output(temporary, output_url)
        size = temporary.stat().st_size
        with temporary.open("rb") as stream:
            head = stream.read(len(expected_prefix) if expected_prefix else 5)
            if expected_prefix and not head.startswith(expected_prefix):
                raise BridgeError("unexpected_response", "Downloaded compile output did not match expected format.")
            stream.seek(0)
            sha = digest(stream)
        os.replace(temporary, target)
        temporary = None
        return target, size, sha
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def compile_project(root, project, mode, pdf_path=None, log_path=None):
    from paper_bridge import BridgeError
    client = transport_for(root, project, mode)
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        temp_dir = Path(temporary)
        meta_path = temp_dir / "compile.json"
        client.compile(meta_path)
        try:
            meta = json.loads(meta_path.read_bytes())
        except ValueError as exc:
            raise BridgeError("unexpected_response", "The compile endpoint did not return valid JSON.") from exc
        if not isinstance(meta, dict):
            raise BridgeError("unexpected_response", "Unexpected compile response.")
        compile_status = str(meta.get("status") or "unknown")
        output_files = [item for item in (meta.get("outputFiles") or []) if isinstance(item, dict)]
        pdf_entry = (
            next((item for item in output_files if item.get("path") == "output.pdf"), None)
            or next((item for item in output_files
                     if item.get("type") == "pdf" or str(item.get("path", "")).lower().endswith(".pdf")), None)
        )
        log_entry = (
            next((item for item in output_files if item.get("path") == "output.log"), None)
            or next((item for item in output_files
                     if item.get("type") == "log" or str(item.get("path", "")).lower().endswith(".log")), None)
        )
        result = {
            "project": project,
            "compile_status": compile_status,
            "output_files": [item.get("path") for item in output_files if item.get("path")],
        }
        if log_entry and log_entry.get("url") and (log_path or compile_status != "success"):
            if log_path:
                saved_log, log_size, _ = atomic_output_download(client, log_entry["url"], log_path)
                result["log"] = str(saved_log)
                result["log_bytes"] = log_size
                log_text = saved_log.read_text(encoding="utf-8", errors="replace")
            else:
                tmp_log = temp_dir / "output.log"
                client.output(tmp_log, log_entry["url"])
                log_text = tmp_log.read_text(encoding="utf-8", errors="replace")
            if compile_status != "success":
                lines = [line for line in log_text.splitlines() if line.strip()]
                result["log_tail"] = lines[-40:]
        if compile_status != "success":
            result["status"] = "compile_failed"
            return result, 1
        if pdf_path:
            if not pdf_entry or not pdf_entry.get("url"):
                result["status"] = "compile_failed"
                result["detail"] = "Compile succeeded but no PDF output file was listed."
                return result, 1
            saved_pdf, pdf_size, pdf_sha = atomic_output_download(
                client, pdf_entry["url"], pdf_path, expected_prefix=b"%PDF-")
            result["pdf"] = str(saved_pdf)
            result["bytes"] = pdf_size
            result["sha256"] = pdf_sha
        result["status"] = "compiled"
        return result, 0


def publish(root, project, round_id, mode):
    from paper_bridge import BridgeError
    folder, files = read_round(root, project, round_id)
    result = {"project": project, "round": round_id, "files": sorted(files),
              "bundle": str(folder / "payload.zip")}
    # Local publishers share one writer. The web editor remains independently editable.
    with exclusive(root / "publish.lock"), tempfile.TemporaryDirectory(dir=root) as temporary:
        work = Path(temporary)
        phase = "auth"
        try:
            client = transport_for(root, project, mode)
            client.check()
            phase = "download_before"
            before = work / "before.zip"
            client.snapshot(before)
            check, code = examine(root, project, round_id, before, verify=False)
            if code:
                return check, code
            if not check["upload"]:
                return examine(root, project, round_id, before, verify=True)
            with ZipFile(folder / "payload.zip") as payload:
                for name in check["upload"]:
                    phase = "upload " + name
                    data = payload.read(name)
                    if hashlib.sha256(data).hexdigest() != files[name]["target"]:
                        raise ValueError("Frozen content differs from manifest: " + name)
                    staged = work / "upload"
                    staged.write_bytes(data)
                    client.upload(staged, name)
            phase = "download_after"
            after = work / "after.zip"
            client.snapshot(after)
            return examine(root, project, round_id, after, verify=True)
        except BridgeError as exc:
            return dict(result, status=exc.status, operation=phase, detail=str(exc)), exc.exit_code
        except (OSError, ValueError, BadZipFile) as exc:
            return dict(result, status="verification_error", operation=phase, detail=str(exc)), 1
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return dict(result, status="transport_error", operation=phase), 1


def main():
    from paper_bridge import BridgeError, setup
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="Explicit per-project state directory.")
    parser.add_argument("--worktree", type=Path, help="Local manuscript mirror directory.")
    actions = parser.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init", help="Bind a local mirror using a known common source ZIP or remote snapshot.")
    init.add_argument("--project", required=True)
    init.add_argument("--worktree", type=Path, default=argparse.SUPPRESS)
    baseline_group = init.add_mutually_exclusive_group(required=True)
    baseline_group.add_argument("--baseline", type=Path, help="Local source ZIP representing the common baseline.")
    baseline_group.add_argument("--from-remote", action="store_true",
                                help="Download the current remote project ZIP as the baseline.")
    init.add_argument("--transport", choices=("https", "background"), default="background")
    init.add_argument("--force", action="store_true",
                      help="Rebind and reset baseline even if this directory is already bound.")
    status = actions.add_parser("status", help="Show the binding or test the authenticated API.")
    status.add_argument("--online", action="store_true")
    actions.add_parser("list-files", help="Query remote file paths and types using the project's JSON endpoint.")
    actions.add_parser("local-changes", help="Compare the local mirror against the last verified baseline.")
    dl = actions.add_parser("download", help="Download the current remote project ZIP without modifying the mirror.")
    dl.add_argument("output", type=Path)
    comp = actions.add_parser("compile", help="Compile the bound project on SYSU LaTeX and optionally download PDF/log.")
    comp.add_argument("--pdf", type=Path, help="Destination path for the compiled PDF.")
    comp.add_argument("--log", type=Path, help="Destination path for the compiler log.")
    rev = actions.add_parser("comments", help="Fetch review comments and tracked-change suggestions from SYSU LaTeX.")
    rev.add_argument("--file", dest="file_path", help="Optional project-relative document path to scan only one file.")
    rev.add_argument("--all", dest="include_resolved", action="store_true",
                     help="Include resolved comment threads in addition to open comments.")
    rep = actions.add_parser("reply-comment", help="Post a reply to an existing review comment thread.")
    rep.add_argument("--thread", required=True, help="Comment thread ID from `paper-sync comments`.")
    rep.add_argument("--content", required=True, help="Reply text content.")
    res = actions.add_parser("resolve-comment", help="Mark an existing review comment thread as resolved.")
    res.add_argument("--thread", required=True, help="Comment thread ID from `paper-sync comments`.")
    res.add_argument("--doc-id", dest="doc_id", help="Optional document ID (auto-detected if omitted).")
    reop = actions.add_parser("reopen-comment", help="Reopen a previously resolved review comment thread.")
    reop.add_argument("--thread", required=True, help="Comment thread ID from `paper-sync comments`.")
    reop.add_argument("--doc-id", dest="doc_id", help="Optional document ID (auto-detected if omitted).")
    bridge = actions.add_parser("setup-bridge", help="Register a user-local Chrome Native Messaging host.")
    bridge.add_argument("--project", help="Optional SYSU LaTeX project URL to authorize.")
    cli_setup = actions.add_parser("setup-https", help="Select a local Node runtime and olcli CLI entry file.")
    cli_setup.add_argument("--node", type=Path, required=True)
    cli_setup.add_argument("--client", type=Path, required=True)
    login = actions.add_parser("login", help="Sign in in the terminal with a school-provisioned local LaTeX account.")
    login.add_argument("--email", required=True, help="Email for a provisioned LaTeX account, distinct from NetID SSO.")
    mode = actions.add_parser("set-transport", help="Choose how this mirror publishes.")
    mode.add_argument("transport", choices=("background", "https"))
    for verb in ("prepare", "publish"):
        actions.add_parser(verb).add_argument("files", nargs="+")
    actions.add_parser("resume").add_argument("round_id")
    for verb in ("check", "verify"):
        sub = actions.add_parser(verb)
        sub.add_argument("round_id")
        sub.add_argument("web_zip", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "setup-bridge":
            result, code = setup(args.project), 0
        elif args.action == "setup-https":
            node, client = args.node.resolve(), args.client.resolve()
            if not node.is_file() or not client.is_file():
                raise ValueError("Give existing executable and olcli entry file paths.")
            app_home().mkdir(parents=True, exist_ok=True)
            save_json(app_home() / "https-client.json", {"node": str(node), "cli": str(client)})
            result, code = {"status": "client_configured"}, 0
        elif args.action == "init":
            worktree = (args.worktree or Path.cwd()).expanduser().resolve()
            root = args.root.resolve() if args.root else binding_path(worktree)
            result, code = initialize(
                root, args.project.rstrip("/"), worktree,
                source=args.baseline, transport=args.transport,
                from_remote=args.from_remote, force=args.force,
            ), 0
        else:
            if args.root and args.worktree:
                raise ValueError("Specify either --root or --worktree, not both.")
            if args.root:
                root = args.root.resolve()
            elif args.worktree:
                root = find_root(args.worktree.expanduser().resolve())
            else:
                root = find_root(Path.cwd().resolve())
            config = json.loads((root / "project.json").read_text(encoding="utf-8"))
            project = config["url"]
            transport = config.get("transport", "https")
            worktree = Path(config.get("worktree", root / "paper")).resolve()
            if args.action == "status":
                if args.online:
                    transport_for(root, project, transport).check()
                result, code = {"status": "bound", "project": project, "worktree": str(worktree),
                                "state": str(root), "transport": transport,
                                "connection": "ready" if args.online else "unchecked"}, 0
            elif args.action == "list-files":
                result, code = list_files(root, project, transport), 0
            elif args.action == "local-changes":
                result, code = local_changes(root, project, worktree), 0
            elif args.action == "download":
                result, code = download_snapshot(root, project, transport, args.output), 0
            elif args.action == "compile":
                result, code = compile_project(root, project, transport, args.pdf, args.log)
            elif args.action == "comments":
                result, code = fetch_comments(root, project, transport, args.file_path, args.include_resolved), 0
            elif args.action == "reply-comment":
                result, code = run_comment_action(root, project, transport, "reply", args.thread, content=args.content), 0
            elif args.action == "resolve-comment":
                result, code = run_comment_action(root, project, transport, "resolve", args.thread, doc_id=args.doc_id), 0
            elif args.action == "reopen-comment":
                result, code = run_comment_action(root, project, transport, "reopen", args.thread, doc_id=args.doc_id), 0
            elif args.action == "login":
                client = HttpsCLI(root, project)
                client.login(args.email)
                client.check()
                result, code = {"status": "authorized", "transport": "https"}, 0
            elif args.action == "set-transport":
                with exclusive(root / "sync.lock"):
                    config["transport"] = args.transport
                    save_json(root / "project.json", config)
                result, code = {"status": "configured", "project": project, "transport": args.transport}, 0
            elif args.action in ("prepare", "publish"):
                result, code = prepare(root, project, args.files, worktree)
                if args.action == "publish" and result["status"] == "prepared":
                    result, code = publish(root, project, result["round"], transport)
            elif args.action == "resume":
                result, code = publish(root, project, args.round_id, transport)
            else:
                result, code = examine(root, project, args.round_id, args.web_zip, args.action == "verify")
    except Busy as exc:
        result, code = {"status": "busy", "lock": str(exc)}, 5
    except BridgeError as exc:
        result, code = {"status": exc.status, "detail": str(exc)}, exc.exit_code
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        result, code = {"status": "transport_error"}, 1
    except (OSError, ValueError, KeyError, BadZipFile) as exc:
        result, code = {"status": "error", "message": str(exc)}, 1
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.modules.setdefault("paper_sync", sys.modules[__name__])
    sys.exit(main())
