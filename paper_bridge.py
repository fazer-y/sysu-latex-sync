"""Project-scoped transport between a local CLI and a Chrome background worker."""

import base64
import hashlib
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import stat
import struct
import sys
import threading
import time
import uuid
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from pathlib import Path

from paper_sync import app_home, exclusive, project_id_from, save_json


HOST = "edu.sysu.paper_sync"
CHUNK = 128 * 1024
MAX_FRAME = 768 * 1024
TIMEOUT = 360


class BridgeError(Exception):
    def __init__(self, status, detail=""):
        super().__init__(detail or status)
        self.status = status

    @property
    def exit_code(self):
        setup_status = {"bridge_not_configured", "bridge_offline", "project_not_authorized",
                        "host_not_installed", "authorization_required", "cli_unavailable"}
        return 3 if self.status in setup_status else 1


class BrowserTransport:
    def __init__(self, project):
        self.project = project

    def check(self):
        call(self.project, "check")

    def snapshot(self, path):
        call(self.project, "snapshot", path)

    def entities(self, path):
        call(self.project, "entities", path)

    def compile(self, path):
        call(self.project, "compile", path)

    def output(self, path, output_url):
        call(self.project, "output", path, output_url)

    def review(self, path, file_path=None):
        call(self.project, "review", path, file_path or None)

    def comment_action(self, path, payload_json):
        call(self.project, "comment_action", path, payload_json)

    def upload(self, path, name):
        call(self.project, "upload", path, name)


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def extension_dir():
    return Path(__file__).resolve().parent / "sysu_paper_extension"


def extension_id():
    manifest = json.loads((extension_dir() / "manifest.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(base64.b64decode(manifest["key"])).digest()[:16]
    return "".join(chr(ord("a") + int(char, 16)) for char in digest.hex())


def settings():
    path = app_home() / "bridge.json"
    if not path.is_file():
        raise BridgeError("bridge_not_configured", "Run paper-sync setup-bridge for this project.")
    return json.loads(path.read_text(encoding="utf-8"))


def home_identity():
    home = app_home().resolve()
    return hashlib.sha256(os.fsencode(os.path.normcase(str(home)))).hexdigest()[:24]


def address(host_id=None):
    home = app_home().resolve()
    if os.name == "nt":
        suffix = "-" + host_id[:12] if host_id else ""
        return r"\\.\pipe\sysu-paper-sync-" + home_identity() + suffix, "AF_PIPE"
    if host_id:
        return str(home / "hosts" / (host_id + ".sock")), "AF_UNIX"
    return str(home / "publisher.sock"), "AF_UNIX"


def hosts_dir():
    return app_home().resolve() / "hosts"


def is_valid_host_endpoint(endpoint, family):
    if not isinstance(endpoint, str):
        return False
    if os.name == "nt":
        return family == "AF_PIPE" and endpoint.startswith(r"\\.\pipe\sysu-paper-sync-" + home_identity() + "-")
    if family != "AF_UNIX":
        return False
    try:
        resolved = Path(endpoint).resolve()
        return resolved.parent == hosts_dir() and resolved.suffix == ".sock"
    except OSError:
        return False


def preferred_host_id():
    path = hosts_dir() / "_preferred.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        host_id = data.get("id")
        return host_id if isinstance(host_id, str) and re.fullmatch("[a-f0-9]{32}", host_id) else None
    except (OSError, ValueError, AttributeError):
        return None


def remember_preferred_host(host_id):
    if not host_id or not re.fullmatch("[a-f0-9]{32}", host_id):
        return
    directory = hosts_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        save_json(directory / "_preferred.json", {"id": host_id, "updated": time.time()})
    except OSError:
        pass


def candidate_hosts():
    """Return active multi-profile host records (preferred first, then newest) plus legacy fallback."""
    directory = hosts_dir()
    records = []
    if directory.is_dir():
        for entry in directory.glob("*.json"):
            if entry.name.startswith("_"):
                continue
            try:
                data = json.loads(entry.read_text(encoding="utf-8"))
                host_id = data.get("id")
                endpoint = data.get("endpoint")
                family = data.get("family")
                started = float(data.get("started", 0))
            except (OSError, ValueError, TypeError):
                continue
            if not (isinstance(host_id, str) and re.fullmatch("[a-f0-9]{32}", host_id)
                    and is_valid_host_endpoint(endpoint, family)):
                continue
            records.append({"id": host_id, "endpoint": endpoint, "family": family,
                            "started": started, "record": entry})
    preferred = preferred_host_id()
    records.sort(key=lambda item: (item["id"] == preferred, item["started"]), reverse=True)
    legacy_endpoint, legacy_family = address()
    records.append({"id": None, "endpoint": legacy_endpoint, "family": legacy_family,
                    "started": -1.0, "record": None})
    return records


def cleanup_host_record(record_path, endpoint=None, family=None):
    if record_path is not None:
        try:
            record_path.unlink(missing_ok=True)
        except OSError:
            pass
    if family == "AF_UNIX" and endpoint and is_valid_host_endpoint(endpoint, family):
        try:
            if os.path.lexists(endpoint) and stat.S_ISSOCK(os.lstat(endpoint).st_mode):
                os.unlink(endpoint)
        except OSError:
            pass


def setup(project=None):
    project_id = project_id_from(project) if project else None
    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    binary_name = "sysu-paper-native.exe" if os.name == "nt" else "sysu-paper-native"
    nearby = Path(sys.argv[0]).resolve().parent / binary_name
    private = home / "runtime" / ("Scripts" if os.name == "nt" else "bin") / binary_name
    host_path = next((p for p in (nearby, private) if p.is_file()), None) or shutil.which(binary_name)
    if not host_path:
        raise BridgeError("host_not_installed", "Install the sysu-paper-sync Python package first.")
    origin = "chrome-extension://" + extension_id() + "/"
    manifest = {"name": HOST, "description": "SYSU LaTeX background publishing",
                "path": str(Path(host_path).resolve()), "type": "stdio", "allowed_origins": [origin]}
    with exclusive(home / "setup.lock"):
        config = settings() if (home / "bridge.json").is_file() else {
            "key": secrets.token_hex(32), "projects": []}
        if project_id:
            config["projects"] = sorted(set(config["projects"]) | {project_id})
        save_json(home / "bridge.json", config)
        assets = home / "chrome-extension"
        assets.mkdir(exist_ok=True)
        for name in ("manifest.json", "background.js", "site.js"):
            shutil.copyfile(extension_dir() / name, assets / name)
        if os.name == "nt":
            import winreg
            descriptor = home / (HOST + ".json")
            save_json(descriptor, manifest)
            key = "Software\\Google\\Chrome\\NativeMessagingHosts\\" + HOST
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as record:
                winreg.SetValueEx(record, None, 0, winreg.REG_SZ, str(descriptor))
        else:
            if sys.platform == "darwin":
                chrome = Path.home() / "Library/Application Support/Google/Chrome"
            else:
                chrome = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "google-chrome"
            reg = chrome / "NativeMessagingHosts"
            reg.mkdir(parents=True, exist_ok=True)
            save_json(reg / (HOST + ".json"), manifest)
    result = {"status": "host_registered", "extension": str(assets),
              "extension_id": extension_id(), "projects": config["projects"]}
    if project:
        result["project"] = project
    return result


FAILOVER_STATUSES = {"bridge_offline", "authorization_required", "permission_denied", "unsupported_operation"}


class _HostUnreachable(BridgeError):
    def __init__(self):
        super().__init__("bridge_offline", "The Chrome background extension is not connected.")


def call_endpoint(endpoint, family, authkey, project_id, operation, path=None, name=None):
    try:
        connection = Client(endpoint, family=family, authkey=authkey)
    except (OSError, AuthenticationError) as exc:
        raise _HostUnreachable() from exc
    job = uuid.uuid4().hex
    with connection:
        try:
            request = {"id": job, "kind": "request", "project": project_id, "op": operation, "name": name}
            if operation == "upload":
                request["size"] = Path(path).stat().st_size
                request["mime"] = mimetypes.guess_type(name)[0] or "application/octet-stream"
            connection.send_bytes(encoded(request))
            if operation == "upload":
                with Path(path).open("rb") as source:
                    for block in iter(lambda: source.read(CHUNK), b""):
                        connection.send_bytes(encoded({"id": job, "kind": "data",
                                                       "data": base64.b64encode(block).decode("ascii")}))
                connection.send_bytes(encoded({"id": job, "kind": "end"}))
            output = Path(path).open("wb") if operation in ("snapshot", "entities", "compile", "output", "review", "comment_action") else None
            received = 0
            try:
                while connection.poll(TIMEOUT):
                    frame = json.loads(connection.recv_bytes(MAX_FRAME))
                    if frame.get("id") != job:
                        raise BridgeError("protocol_error", "Unexpected response identifier.")
                    kind = frame.get("kind")
                    if kind == "error":
                        raise BridgeError(frame["status"], frame.get("detail", ""))
                    if kind == "done":
                        if output and received != frame.get("size"):
                            raise BridgeError("protocol_error", "Incomplete project response.")
                        return
                    if kind != "data" or output is None:
                        raise BridgeError("protocol_error", "Unexpected response packet.")
                    block = base64.b64decode(frame["data"], validate=True)
                    output.write(block)
                    received += len(block)
                raise BridgeError("transport_timeout", "The background request timed out. Recheck before retrying.")
            finally:
                if output:
                    output.close()
        except (EOFError, BrokenPipeError, ConnectionError) as exc:
            raise BridgeError("bridge_offline", "The background connection closed.") from exc


def call(project, operation, path=None, name=None):
    project_id = project_id_from(project)
    config = settings()
    if project_id not in config["projects"]:
        raise BridgeError("project_not_authorized", "Run setup-bridge with the intended project URL.")
    authkey = bytes.fromhex(config["key"])
    last_error = None
    for candidate in candidate_hosts():
        try:
            call_endpoint(candidate["endpoint"], candidate["family"], authkey,
                          project_id, operation, path=path, name=name)
            if candidate["id"]:
                remember_preferred_host(candidate["id"])
            return
        except _HostUnreachable as exc:
            if candidate["record"] is not None:
                cleanup_host_record(candidate["record"], candidate["endpoint"], candidate["family"])
            if last_error is None:
                last_error = exc
        except BridgeError as exc:
            if exc.status not in FAILOVER_STATUSES:
                raise
            # Keep the most informative failure if every connected profile fails.
            if last_error is None or (last_error.status == "bridge_offline" and exc.status != "bridge_offline"):
                last_error = exc
    if last_error is not None:
        raise last_error
    raise BridgeError("bridge_offline", "The Chrome background extension is not connected.")


def read_exact(stream, size):
    data = bytearray()
    while len(data) < size:
        block = stream.read(size - len(data))
        if not block:
            raise EOFError()
        data.extend(block)
    return bytes(data)


def read_native(stream):
    size, = struct.unpack("=I", read_exact(stream, 4))
    if not 0 < size <= MAX_FRAME:
        raise ValueError("Invalid message size.")
    return json.loads(read_exact(stream, size))


def write_native(stream, frame):
    body = encoded(frame)
    if len(body) > MAX_FRAME:
        raise ValueError("Message is too large.")
    stream.write(struct.pack("=I", len(body)) + body)
    stream.flush()


class _JobRouter:
    """Route native frames only to the currently active job, discarding stale frames from cancelled jobs."""

    def __init__(self):
        self._lock = threading.Lock()
        self._job_id = None
        self._queue = None

    def activate(self, job_id):
        job_queue = queue.Queue()
        with self._lock:
            self._job_id = job_id
            self._queue = job_queue
        return job_queue

    def deactivate(self, job_id):
        with self._lock:
            if self._job_id == job_id:
                self._job_id = None
                self._queue = None

    def dispatch(self, frame):
        with self._lock:
            if self._job_id is not None and frame.get("id") == self._job_id and self._queue is not None:
                self._queue.put(frame)
                return True
        return False


def forward(connection, router, output):
    request = json.loads(connection.recv_bytes(MAX_FRAME))
    job = request["id"]
    if not re.fullmatch("[a-f0-9]{32}", job):
        return
    if request.get("project") not in settings()["projects"]:
        connection.send_bytes(encoded({"id": job, "kind": "error", "status": "project_not_authorized"}))
        return
    if request.get("kind") != "request" or request.get("op") not in (
            "check", "snapshot", "entities", "upload", "compile", "output", "review", "comment_action"):
        connection.send_bytes(encoded({
            "id": job, "kind": "error", "status": "unsupported_operation",
            "detail": "Reload the Chrome extension so the native host picks up the latest version."
        }))
        return
    incoming = router.activate(job)
    try:
        write_native(output, request)
        if request["op"] == "upload":
            while connection.poll(TIMEOUT):
                part = json.loads(connection.recv_bytes(MAX_FRAME))
                if part.get("id") != job or part.get("kind") not in ("data", "end"):
                    raise ValueError("Invalid upload frame.")
                write_native(output, part)
                if part["kind"] == "end":
                    break
            else:
                raise TimeoutError()
        while True:
            frame = incoming.get(timeout=TIMEOUT)
            if frame.get("id") != job:
                continue
            connection.send_bytes(encoded(frame))
            if frame.get("kind") == "data":
                write_native(output, {"id": job, "kind": "ack"})
            if frame.get("kind") in ("done", "error"):
                return
    finally:
        router.deactivate(job)


def host_main():
    """Chrome starts this stdio process. Each Chrome profile registers its own endpoint."""
    origin = "chrome-extension://" + extension_id() + "/"
    if len(sys.argv) < 2 or sys.argv[1] != origin:
        return 1
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    os.umask(0o077)
    config = settings()
    directory = hosts_dir()
    directory.mkdir(parents=True, exist_ok=True)
    host_id = uuid.uuid4().hex
    endpoint, family = address(host_id)
    record_path = directory / (host_id + ".json")
    router = _JobRouter()
    try:
        if family == "AF_UNIX" and os.path.lexists(endpoint):
            if not stat.S_ISSOCK(os.lstat(endpoint).st_mode):
                return 1
            os.unlink(endpoint)
        with Listener(endpoint, family=family, authkey=bytes.fromhex(config["key"])) as listener:
            def serve():
                while True:
                    try:
                        connection = listener.accept()
                    except AuthenticationError:
                        continue
                    except OSError:
                        return
                    try:
                        with connection:
                            forward(connection, router, sys.stdout.buffer)
                    except (OSError, EOFError, ValueError, KeyError, queue.Empty):
                        # A dropped client can leave a partial upload in the worker. Reset before accepting new work.
                        try:
                            write_native(sys.stdout.buffer, {"kind": "cancel"})
                        except OSError:
                            return
            threading.Thread(target=serve, daemon=True).start()
            save_json(record_path, {
                "id": host_id,
                "endpoint": endpoint,
                "family": family,
                "pid": os.getpid(),
                "started": time.time(),
            })
            try:
                while True:
                    router.dispatch(read_native(sys.stdin.buffer))
            except (EOFError, BrokenPipeError):
                return 0
    finally:
        cleanup_host_record(record_path, endpoint, family)
