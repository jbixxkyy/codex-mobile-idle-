import atexit
import importlib
import json
import os
import queue
import shutil
import socket
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for
try:
    Sock: Any = importlib.import_module("flask_sock").Sock
except ImportError:
    Sock = None

try:
    websocket_connect: Any = importlib.import_module("websockets.sync.client").connect
except ImportError:
    websocket_connect = None


app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "codexweb-dev-secret")
if Sock is None:
    raise RuntimeError("flask-sock is not installed. Run: py -3 -m pip install -r requirements.txt")
if websocket_connect is None:
    raise RuntimeError("websockets is not installed. Run: py -3 -m pip install -r requirements.txt")
sock = Sock(app)
session_managers: dict[str, "CodexProcessManager"] = {}
session_managers_lock = threading.Lock()
REPO_ROOT = Path(__file__).resolve().parent
LOCKED_WORKSPACE_ROOT = REPO_ROOT / "codex folder"


def workspace_lock_enabled() -> bool:
    return LOCKED_WORKSPACE_ROOT.is_dir()


def path_is_within(base_path: str, target_path: str) -> bool:
    try:
        return os.path.commonpath([base_path, target_path]) == base_path
    except ValueError:
        return False


def get_workspace_root() -> str:
    normalized_root = normalize_path(str(LOCKED_WORKSPACE_ROOT)) if workspace_lock_enabled() else get_default_root()
    if not os.path.isdir(normalized_root):
        raise RuntimeError(f"Configured workspace root does not exist: {normalized_root}")
    return normalized_root


def get_default_root() -> str:
    home = os.path.expanduser("~")
    if os.path.isdir(home):
        return home
    return Path.home().anchor or os.path.abspath(os.sep)


def normalize_path(path: str | None) -> str:
    candidate = path or get_default_root()
    return os.path.abspath(os.path.expanduser(candidate))


def normalize_workspace_path(path: str | None) -> str:
    if not workspace_lock_enabled():
        return normalize_path(path)
    workspace_root = get_workspace_root()
    normalized_path = normalize_path(path or workspace_root)
    if not path_is_within(workspace_root, normalized_path):
        return workspace_root
    return normalized_path


def directory_entries(path: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    try:
        with os.scandir(path) as scan:
            for entry in scan:
                if entry.is_dir():
                    entries.append(
                        {
                            "name": entry.name,
                            "path": os.path.abspath(entry.path),
                        }
                    )
    except OSError:
        return []
    return sorted(entries, key=lambda item: item["name"].lower())


def ensure_active_directory() -> str:
    workspace_root = get_workspace_root()
    active_directory = session.get("active_directory")
    if (
        not active_directory
        or not os.path.isdir(active_directory)
        or (workspace_lock_enabled() and not path_is_within(workspace_root, normalize_path(active_directory)))
    ):
        active_directory = workspace_root if workspace_lock_enabled() else get_default_root()
        session["active_directory"] = active_directory
    return active_directory


def within_active_directory(target_path: str) -> str:
    active_directory = ensure_active_directory()
    normalized_target = normalize_path(target_path)
    if not path_is_within(active_directory, normalized_target):
        abort(403, description="Path is outside the active directory.")
    return normalized_target


def within_workspace_root(target_path: str) -> str:
    if not workspace_lock_enabled():
        return normalize_path(target_path)
    workspace_root = get_workspace_root()
    normalized_target = normalize_path(target_path)
    if not path_is_within(workspace_root, normalized_target):
        abort(403, description="Path is outside the locked workspace.")
    return normalized_target


def build_file_tree(
    root_path: str,
    current_path: str | None = None,
    *,
    depth: int = 0,
    max_depth: int = 2,
) -> list[dict]:
    items: list[dict] = []
    try:
        entries = sorted(os.scandir(root_path), key=lambda entry: (not entry.is_dir(), entry.name.lower()))
    except OSError:
        return items

    for entry in entries:
        absolute_path = os.path.abspath(entry.path)
        node = {
            "name": entry.name,
            "path": absolute_path,
            "is_dir": entry.is_dir(),
            "children": [],
            "selected": absolute_path == current_path,
        }
        if entry.is_dir() and depth < max_depth:
            node["children"] = build_file_tree(
                absolute_path,
                current_path,
                depth=depth + 1,
                max_depth=max_depth,
            )
        items.append(node)
    return items


def file_nodes(path: str) -> list[dict[str, str]]:
    nodes: list[dict[str, str]] = []
    try:
        entries = sorted(os.scandir(path), key=lambda entry: (not entry.is_dir(), entry.name.lower()))
    except OSError:
        return nodes

    for entry in entries:
        nodes.append(
            {
                "name": entry.name,
                "path": os.path.abspath(entry.path),
                "type": "directory" if entry.is_dir() else "file",
            }
        )
    return nodes


def file_language(path: str) -> str:
    extension = Path(path).suffix.lower()
    mapping = {
        ".py": "python",
        ".js": "javascript",
        ".ts": "typescript",
        ".html": "xml",
        ".css": "css",
        ".json": "json",
        ".md": "markdown",
        ".yml": "yaml",
        ".yaml": "yaml",
        ".sh": "bash",
    }
    return mapping.get(extension, "plaintext")


def read_file_contents(file_path: str) -> str:
    try:
        with open(file_path, "r", encoding="utf-8") as file_handle:
            return file_handle.read()
    except UnicodeDecodeError:
        with open(file_path, "r", encoding="latin-1") as file_handle:
            return file_handle.read()


def create_directory(parent_path: str, folder_name: str) -> str:
    cleaned_name = (folder_name or "").strip()
    if not cleaned_name:
        raise ValueError("Folder name is required.")
    if any(separator in cleaned_name for separator in (os.sep, os.altsep) if separator):
        raise ValueError("Folder name cannot contain path separators.")
    if cleaned_name in {".", ".."}:
        raise ValueError("Invalid folder name.")

    normalized_parent = within_workspace_root(parent_path)
    new_directory = os.path.abspath(os.path.join(normalized_parent, cleaned_name))
    if not path_is_within(normalized_parent, new_directory):
        raise ValueError("Folder must be created inside the current directory.")
    if os.path.exists(new_directory):
        raise ValueError("A file or folder with that name already exists.")

    os.makedirs(new_directory, exist_ok=False)
    return new_directory


def delete_directory(target_path: str) -> str:
    normalized_target = within_workspace_root(target_path)
    workspace_root = get_workspace_root()
    if normalized_target == workspace_root:
        raise ValueError("You cannot delete the locked workspace root.")
    if not os.path.isdir(normalized_target):
        raise ValueError("Folder not found.")

    parent_directory = os.path.dirname(normalized_target)
    shutil.rmtree(normalized_target)
    return parent_directory


def request_payload() -> dict:
    payload = request.get_json(silent=True)
    if isinstance(payload, dict):
        return payload
    return request.form.to_dict()


def set_directory_notice(message: str, *, level: str = "info") -> None:
    session["directory_notice"] = {"message": message, "level": level}


def pop_directory_notice() -> dict[str, str] | None:
    notice = session.pop("directory_notice", None)
    if isinstance(notice, dict):
        return notice
    return None


def get_session_key(create: bool = True) -> str | None:
    session_key = session.get("codex_session_id")
    if session_key:
        return session_key
    if not create:
        return None
    session_key = uuid.uuid4().hex
    session["codex_session_id"] = session_key
    return session_key


def get_manager(create: bool = False) -> "CodexProcessManager | None":
    session_key = get_session_key(create=create)
    if not session_key:
        return None

    with session_managers_lock:
        manager = session_managers.get(session_key)
        if manager is None and create:
            manager = CodexProcessManager()
            session_managers[session_key] = manager
        return manager


def remove_manager() -> None:
    session_key = get_session_key(create=False)
    if not session_key:
        return
    with session_managers_lock:
        manager = session_managers.pop(session_key, None)
    if manager is not None:
        manager.stop()


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock_handle:
        sock_handle.bind(("127.0.0.1", 0))
        sock_handle.listen(1)
        return sock_handle.getsockname()[1]


@dataclass
class CodexProcessManager:
    process: subprocess.Popen | None = None
    ws: Any | None = None
    working_directory: str | None = None
    app_server_url: str | None = None
    thread_id: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    request_counter: int = 0
    response_waiters: dict[str, queue.Queue[dict]] = field(default_factory=dict)
    turn_waiters: dict[str, queue.Queue[dict]] = field(default_factory=dict)
    completed_turns: dict[str, dict] = field(default_factory=dict)
    turn_texts: dict[str, list[str]] = field(default_factory=dict)
    reader_thread: threading.Thread | None = None
    output_buffer: str = ""
    listener_queues: list[queue.Queue[str]] = field(default_factory=list)
    max_buffer_chars: int = 200000

    def start(self, directory: str) -> str:
        normalized_directory = normalize_path(directory)
        if not os.path.isdir(normalized_directory):
            raise ValueError("Invalid directory")

        self.stop()
        port = find_free_port()
        app_server_url = f"ws://127.0.0.1:{port}"

        process = subprocess.Popen(
            [
                "powershell",
                "-NoLogo",
                "-NoProfile",
                "-Command",
                f"codex app-server --listen {app_server_url}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )

        try:
            ws = self._connect_to_app_server(app_server_url)
            with self.lock:
                self.process = process
                self.ws = ws
                self.working_directory = normalized_directory
                self.app_server_url = app_server_url
                self.thread_id = None
                self.output_buffer = ""
                self.listener_queues = []
                self.response_waiters = {}
                self.turn_waiters = {}
                self.completed_turns = {}
                self.turn_texts = {}
                self.request_counter = 0
                self.reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
                self.reader_thread.start()

            self._request(
                "initialize",
                {
                    "clientInfo": {"name": "codexweb", "version": "0.1"},
                    "capabilities": None,
                },
            )

            result = self._request(
                "thread/start",
                {
                    "cwd": normalized_directory,
                    "approvalPolicy": "never",
                    "sandbox": "danger-full-access",
                    "experimentalRawEvents": False,
                    "persistExtendedHistory": False,
                },
            )

            with self.lock:
                self.thread_id = result["thread"]["id"]
            self._append_output(f"Started Codex session in {normalized_directory}\n")
            return "Codex session started."
        except Exception:
            try:
                process.terminate()
                process.wait(timeout=5)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
            raise

    def send_message(self, message: str) -> str:
        cleaned_message = (message or "").strip()
        if not cleaned_message:
            raise ValueError("Message is required")

        with self.lock:
            self._require_running_process()
            thread_id = self.thread_id
        if not thread_id:
            raise RuntimeError("Codex thread is not initialized.")

        self._append_output(f"\n> {cleaned_message}\n")
        turn_result = self._request(
            "turn/start",
            {
                "threadId": thread_id,
                "input": [
                    {
                        "type": "text",
                        "text": cleaned_message,
                        "text_elements": [],
                    }
                ],
            },
        )
        turn_id = turn_result["turn"]["id"]
        turn_queue: queue.Queue[dict] = queue.Queue()
        with self.lock:
            completed_turn = self.completed_turns.pop(turn_id, None)
            if completed_turn is None:
                self.turn_waiters[turn_id] = turn_queue

        if completed_turn is None:
            try:
                completed_turn = turn_queue.get(timeout=180)
            except queue.Empty as exc:
                with self.lock:
                    self.turn_waiters.pop(turn_id, None)
                raise RuntimeError("Timed out waiting for Codex to respond.") from exc

        final_text = self._extract_final_text(completed_turn)
        if not final_text:
            final_text = self._extract_fallback_text(completed_turn)
        if not final_text:
            final_text = self._extract_turn_text(turn_id)
        if not final_text:
            raise RuntimeError("No response received from Codex.")
        return final_text

    def send_input(self, text: str, add_newline: bool = True) -> None:
        if text is None:
            raise ValueError("Input is required")
        if add_newline:
            self.send_message(text)
            return
        self._append_output(text)

    def stop(self) -> None:
        with self.lock:
            self.stop_locked()

    def stop_locked(self) -> None:
        process = self.process
        ws = self.ws
        self.process = None
        self.ws = None
        self.working_directory = None
        self.app_server_url = None
        self.thread_id = None
        self.output_buffer = ""
        self.listener_queues = []
        self.response_waiters = {}
        self.turn_waiters = {}
        self.completed_turns = {}
        self.turn_texts = {}

        if ws is not None:
            try:
                ws.close()
            except OSError:
                pass

        if process is not None:
            try:
                process.terminate()
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            except OSError:
                pass

    def status(self) -> dict[str, str | bool | None]:
        with self.lock:
            running = not self._is_session_dead()
            return {
                "running": running,
                "directory": self.working_directory,
                "shell": "codex app-server",
                "host_terminal": False,
            }

    def get_transcript(self) -> list[dict[str, str]]:
        with self.lock:
            return []

    def get_output_buffer(self) -> str:
        with self.lock:
            return self.output_buffer

    def add_listener(self) -> queue.Queue[str]:
        listener: queue.Queue[str] = queue.Queue()
        with self.lock:
            self.listener_queues.append(listener)
        return listener

    def remove_listener(self, listener: queue.Queue[str]) -> None:
        with self.lock:
            if listener in self.listener_queues:
                self.listener_queues.remove(listener)

    def _append_output(self, chunk: str) -> None:
        with self.lock:
            self.output_buffer = (self.output_buffer + chunk)[-self.max_buffer_chars :]
            stale: list[queue.Queue[str]] = []
            for listener in self.listener_queues:
                try:
                    listener.put_nowait(chunk)
                except Exception:
                    stale.append(listener)
            for listener in stale:
                if listener in self.listener_queues:
                    self.listener_queues.remove(listener)

    def _require_running_process(self) -> subprocess.Popen:
        if self._is_session_dead():
            raise RuntimeError("Codex is not running.")
        return self.process

    def _is_session_dead(self) -> bool:
        return self.process is None or self.process.poll() is not None or self.ws is None

    def _connect_to_app_server(self, url: str):
        deadline = time.time() + 20
        last_error: Exception | None = None
        while time.time() < deadline:
            try:
                return websocket_connect(url, open_timeout=5, close_timeout=1, max_size=2**23)
            except Exception as exc:
                last_error = exc
                time.sleep(0.25)
        raise RuntimeError(f"Could not connect to Codex app-server at {url}: {last_error}")

    def _reader_loop(self) -> None:
        while True:
            ws = self.ws
            if ws is None:
                return
            try:
                raw = ws.recv()
            except Exception:
                return
            if raw is None:
                return
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            self._handle_event(payload)

    def _handle_event(self, payload: dict) -> None:
        if "id" in payload and ("result" in payload or "error" in payload):
            request_id = str(payload["id"])
            with self.lock:
                waiter = self.response_waiters.get(request_id)
            if waiter is not None:
                waiter.put(payload)
            return

        method = payload.get("method")
        params = payload.get("params", {})
        if method == "item/agentMessage/delta":
            self._append_output(params.get("delta", ""))
        elif method == "item/completed":
            item = params.get("item", {})
            if item.get("type") == "agentMessage":
                text = item.get("text", "")
                turn_id = params.get("turnId")
                if turn_id and text:
                    with self.lock:
                        self.turn_texts.setdefault(turn_id, []).append(text)
                if text:
                    self._append_output("\n")
        elif method == "turn/completed":
            turn = params.get("turn", {})
            turn_id = turn.get("id")
            if turn_id:
                with self.lock:
                    waiter = self.turn_waiters.pop(turn_id, None)
                    if waiter is None:
                        self.completed_turns[turn_id] = payload
                if waiter is not None:
                    waiter.put(payload)
        elif method == "error":
            error = params.get("error", {})
            message = error.get("message") or str(error)
            self._append_output(f"\n[error] {message}\n")

    def _request(self, method: str, params: dict | None) -> dict:
        with self.lock:
            ws = self.ws
            if ws is None:
                raise RuntimeError("Codex app-server websocket is not connected.")
            self.request_counter += 1
            request_id = str(self.request_counter)
            waiter: queue.Queue[dict] = queue.Queue()
            self.response_waiters[request_id] = waiter
        ws.send(json.dumps({"id": request_id, "method": method, "params": params}))
        try:
            response = waiter.get(timeout=60)
        except queue.Empty as exc:
            with self.lock:
                self.response_waiters.pop(request_id, None)
            raise RuntimeError(f"Timed out waiting for response to {method}.") from exc
        finally:
            with self.lock:
                self.response_waiters.pop(request_id, None)

        if "error" in response:
            raise RuntimeError(str(response["error"]))
        return response["result"]

    @staticmethod
    def _extract_final_text(turn_completed_event: dict) -> str:
        turn = turn_completed_event.get("params", {}).get("turn", {})
        items = turn.get("items", [])
        for item in items:
            if item.get("type") == "agentMessage" and item.get("phase") == "final_answer":
                return item.get("text", "")
        return ""

    @staticmethod
    def _extract_fallback_text(turn_completed_event: dict) -> str:
        turn = turn_completed_event.get("params", {}).get("turn", {})
        items = turn.get("items", [])
        texts: list[str] = []
        for item in items:
            if item.get("type") == "agentMessage":
                text = item.get("text", "").strip()
                if text:
                    texts.append(text)
        return "\n\n".join(texts)

    def _extract_turn_text(self, turn_id: str) -> str:
        with self.lock:
            texts = self.turn_texts.pop(turn_id, [])
        cleaned = [text.strip() for text in texts if text and text.strip()]
        return "\n\n".join(cleaned)


def start_codex_session(directory: str) -> str:
    manager = get_manager(create=True)
    if manager is None:
        raise RuntimeError("Could not create a session manager.")
    manager.start(within_workspace_root(directory))
    session["active_directory"] = manager.working_directory
    return manager.working_directory or directory


def send_chat_to_codex(message: str) -> str:
    manager = get_manager(create=False)
    if manager is None:
        raise RuntimeError("Codex is not running.")
    return manager.send_message(message)


@app.get("/")
def start_page():
    return render_template("start.html")


@app.get("/directories")
def directories():
    workspace_root = get_workspace_root()
    current_path = normalize_workspace_path(request.args.get("path") or ensure_active_directory())
    if not os.path.isdir(current_path):
        current_path = workspace_root

    parent_candidate = os.path.dirname(current_path.rstrip(os.sep)) or current_path
    parent_path = parent_candidate if path_is_within(workspace_root, parent_candidate) else current_path
    return render_template(
        "directories.html",
        current_path=current_path,
        parent_path=parent_path,
        folders=directory_entries(current_path),
        active_directory=session.get("active_directory"),
        directory_notice=pop_directory_notice(),
        workspace_root=workspace_root,
        workspace_locked=workspace_lock_enabled(),
    )


@app.post("/set_directory")
def set_directory():
    path = within_workspace_root(normalize_workspace_path(request.form.get("path")))
    try:
        start_codex_session(path)
    except ValueError as exc:
        abort(400, description=str(exc))
    except RuntimeError as exc:
        abort(500, description=str(exc))
    return redirect(url_for("chat_page"))


@app.post("/create_folder")
def create_folder():
    parent_path = normalize_workspace_path(request.form.get("path"))
    folder_name = request.form.get("folder_name", "")
    try:
        new_directory = create_directory(parent_path, folder_name)
        set_directory_notice(f'Folder "{folder_name}" created.', level="success")
    except ValueError as exc:
        set_directory_notice(str(exc), level="error")
        return redirect(url_for("directories", path=parent_path))

    return redirect(url_for("directories", path=os.path.dirname(new_directory)))


@app.get("/create_folder")
def create_folder_redirect():
    return redirect(url_for("directories"))


@app.post("/delete_folder")
def delete_folder():
    target_path = normalize_workspace_path(request.form.get("path"))
    try:
        next_path = delete_directory(target_path)
        set_directory_notice("Folder deleted.", level="success")
    except ValueError as exc:
        set_directory_notice(str(exc), level="error")
        return redirect(url_for("directories", path=os.path.dirname(target_path) or get_workspace_root()))

    return redirect(url_for("directories", path=next_path))


@app.post("/start_codex")
def start_codex():
    payload = request_payload()
    directory = payload.get("directory") or payload.get("path")
    if not directory:
        return jsonify({"error": "Directory is required"}), 400

    try:
        active_directory = start_codex_session(within_workspace_root(directory))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 500

    return jsonify({"status": "codex_started", "directory": active_directory})


@app.get("/chat")
def chat_page():
    manager = get_manager(create=False)
    active_directory = session.get("active_directory") or (manager.working_directory if manager else None) or get_default_root()
    return render_template(
        "chat.html",
        active_directory=active_directory,
        terminal_output=manager.get_output_buffer() if manager else "",
        codex_running=manager.status()["running"] if manager else False,
    )


@app.post("/chat")
def chat():
    payload = request_payload()
    message = (payload.get("message") or "").strip()
    if not message:
        if request.is_json:
            return jsonify({"error": "Message is required"}), 400
        return redirect(url_for("chat_page"))

    try:
        response = send_chat_to_codex(message)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        error_message = str(exc)
        status_code = 409 if error_message == "Codex is not running." else 500
        return jsonify({"error": error_message}), status_code

    if request.is_json:
        return jsonify({"response": response, "active_directory": session.get("active_directory")})
    return redirect(url_for("chat_page"))


@app.post("/stop_codex")
def stop_codex():
    remove_manager()
    session.pop("chat_messages", None)
    session.pop("active_directory", None)
    session.pop("codex_session_id", None)
    return jsonify({"status": "stopped"})


@app.get("/status")
def status():
    manager = get_manager(create=False)
    return jsonify(manager.status() if manager else {"running": False, "directory": None, "shell": None, "host_terminal": False})


@app.get("/editor")
def editor():
    active_directory = ensure_active_directory()
    requested_path = request.args.get("path")
    selected_path = None
    file_content = ""
    language = "plaintext"

    if requested_path:
        candidate_path = within_active_directory(requested_path)
        if os.path.isfile(candidate_path):
            selected_path = candidate_path
            file_content = read_file_contents(selected_path)
            language = file_language(selected_path)

    return render_template(
        "editor.html",
        active_directory=active_directory,
        tree=build_file_tree(active_directory, selected_path),
        selected_path=selected_path,
        file_content=file_content,
        language=language,
    )


@app.get("/file")
def file_route():
    file_path = within_active_directory(request.args.get("path", ""))
    if not os.path.isfile(file_path):
        abort(404, description="File not found.")

    return jsonify(
        {
            "path": file_path,
            "content": read_file_contents(file_path),
            "language": file_language(file_path),
        }
    )


@app.post("/save_file")
def save_file():
    file_path = within_active_directory(request.form.get("path", ""))
    if not os.path.isfile(file_path):
        abort(404, description="File not found.")

    with open(file_path, "w", encoding="utf-8") as file_handle:
        file_handle.write(request.form.get("content", ""))

    return jsonify({"status": "ok", "path": file_path})


@app.get("/api/directories")
def api_directories():
    workspace_root = get_workspace_root()
    current_path = normalize_workspace_path(request.args.get("path") or ensure_active_directory())
    if not os.path.isdir(current_path):
        return jsonify({"error": "Path does not exist"}), 400

    parent_candidate = os.path.dirname(current_path.rstrip(os.sep)) or current_path
    parent_path = parent_candidate if path_is_within(workspace_root, parent_candidate) else current_path
    return jsonify(
        {
            "path": current_path,
            "parent_path": parent_path,
            "folders": directory_entries(current_path),
            "active_directory": session.get("active_directory"),
            "workspace_root": workspace_root,
            "workspace_locked": workspace_lock_enabled(),
        }
    )


@app.post("/api/set_directory")
def api_set_directory():
    payload = request_payload()
    directory = payload.get("directory") or payload.get("path")
    if not directory:
        return jsonify({"error": "Directory is required"}), 400

    try:
        active_directory = start_codex_session(within_workspace_root(directory))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 500

    return jsonify({"message": "Directory set", "directory": active_directory})


@app.post("/api/create_folder")
def api_create_folder():
    payload = request_payload()
    parent_path = normalize_workspace_path(payload.get("path"))
    folder_name = payload.get("folder_name", "")

    try:
        new_directory = create_directory(parent_path, folder_name)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"message": "Folder created", "path": new_directory})


@app.post("/api/delete_folder")
def api_delete_folder():
    payload = request_payload()
    target_path = normalize_workspace_path(payload.get("path"))

    try:
        next_path = delete_directory(target_path)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"message": "Folder deleted", "path": next_path})


@app.get("/api/chat")
def api_chat_state():
    manager = get_manager(create=False)
    return jsonify(
        {
            "active_directory": session.get("active_directory"),
            "output": manager.get_output_buffer() if manager else "",
            "running": manager.status()["running"] if manager else False,
        }
    )


@app.post("/api/chat")
def api_chat():
    payload = request_payload()
    message = (payload.get("message") or "").strip()
    if not message:
        return jsonify({"error": "Message is required"}), 400

    try:
        response = send_chat_to_codex(message)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        error_message = str(exc)
        status_code = 409 if error_message == "Codex is not running." else 500
        return jsonify({"error": error_message}), status_code

    return jsonify(
        {
            "assistant": response,
            "output": get_manager(create=False).get_output_buffer() if get_manager(create=False) else "",
            "active_directory": session.get("active_directory"),
        }
    )


@sock.route("/ws/codex")
def codex_socket(ws) -> None:
    manager = get_manager(create=False)
    if manager is None or not manager.status()["running"]:
        ws.send(json.dumps({"type": "status", "running": False, "error": "Codex is not running."}))
        return

    listener = manager.add_listener()
    stop_event = threading.Event()

    def sender() -> None:
        try:
            ws.send(
                json.dumps(
                    {
                        "type": "snapshot",
                        "running": manager.status()["running"],
                        "output": manager.get_output_buffer(),
                    }
                )
            )
            while not stop_event.is_set():
                try:
                    chunk = listener.get(timeout=0.5)
                except queue.Empty:
                    continue
                ws.send(json.dumps({"type": "output", "data": chunk}))
        except Exception:
            stop_event.set()

    sender_thread = threading.Thread(target=sender, daemon=True)
    sender_thread.start()

    try:
        while not stop_event.is_set():
            raw_message = ws.receive()
            if raw_message is None:
                break

            try:
                payload = json.loads(raw_message)
            except json.JSONDecodeError:
                continue

            message_type = payload.get("type")
            if message_type == "input":
                try:
                    manager.send_input(payload.get("data", ""), add_newline=False)
                except Exception as exc:
                    ws.send(json.dumps({"type": "status", "running": False, "error": str(exc)}))
                    break
            elif message_type == "line":
                try:
                    manager.send_input(payload.get("data", ""), add_newline=True)
                except Exception as exc:
                    ws.send(json.dumps({"type": "status", "running": False, "error": str(exc)}))
                    break
            elif message_type == "stop":
                manager.stop()
                ws.send(json.dumps({"type": "status", "running": False}))
                break
    finally:
        stop_event.set()
        manager.remove_listener(listener)


@app.get("/api/editor")
def api_editor():
    active_directory = ensure_active_directory()
    requested_path = request.args.get("path")
    listing_path = active_directory

    if requested_path:
        candidate_path = within_active_directory(requested_path)
        if os.path.isdir(candidate_path):
            listing_path = candidate_path
        elif os.path.isfile(candidate_path):
            listing_path = os.path.dirname(candidate_path)

    return jsonify(
        {
            "active_directory": active_directory,
            "path": listing_path,
            "items": file_nodes(listing_path),
            "tree": build_file_tree(active_directory),
        }
    )


@app.get("/api/file")
def api_file():
    file_path = within_active_directory(request.args.get("path", ""))
    if not os.path.isfile(file_path):
        return jsonify({"error": "Invalid file path"}), 400

    return jsonify(
        {
            "path": file_path,
            "content": read_file_contents(file_path),
            "language": file_language(file_path),
        }
    )


@app.post("/api/save_file")
def api_save_file():
    payload = request_payload()
    file_path = within_active_directory(payload.get("path", ""))
    if not os.path.isfile(file_path):
        return jsonify({"error": "Invalid file path"}), 400

    content = payload.get("content")
    if content is None:
        content = payload.get("contents", "")

    with open(file_path, "w", encoding="utf-8") as file_handle:
        file_handle.write(content)

    return jsonify({"message": "File saved", "path": file_path})


@atexit.register
def cleanup_on_exit() -> None:
    with session_managers_lock:
        managers = list(session_managers.values())
        session_managers.clear()
    for manager in managers:
        manager.stop()


if __name__ == "__main__":
    app.run(debug=True, use_reloader=False)
