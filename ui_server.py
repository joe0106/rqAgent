"""rqAgent chat UI server (Python standard library only).

Runs alongside the existing console app without modifying it: this module
reuses ``agent.graph.compile_app()`` / ``agent.state.get_new_state()``, gives
every web session its own LangGraph ``thread_id``, and replicates the stream
loop of ``agent.runner`` with two runtime adapters:

- ``count_f_req_attempts`` reads user input via ``builtins.input()``. The
  adapter installed in ``main()`` routes that call to a per-session queue,
  so the prompt becomes a chat message and the answer comes from the
  browser. No original source file is changed. The owning session is
  carried by a ``ContextVar``: LangGraph's Pregel executor submits node
  tasks with ``copy_context()``, so the value set in the session worker
  thread is visible inside the node thread that calls ``input()``
  (a plain ``threading.local`` would not propagate there).
- The review ``interrupt()`` waits on the same queue instead of console
  input, then resumes with ``Command(resume={"response": ...})``.
- A session starts its graph worker at creation time and the agent speaks
  first: a greeting event is emitted, then the graph's first prompt,
  before any user reply is accepted.

Sessions live in memory (same lifetime as the ``InMemorySaver``
checkpointer): restarting this server discards them.

Usage:
    uv run python ui_server.py [--host 127.0.0.1] [--port 8000]
"""

from __future__ import annotations

import argparse
import builtins
import json
import queue
import threading
import time
from contextvars import ContextVar
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import uuid4

from dotenv import load_dotenv
from langgraph.types import Command

from agent.graph import compile_app
from agent.state import get_new_state

BASE_DIR = Path(__file__).resolve().parent
UI_DIR = BASE_DIR / "ui"

_current_session: ContextVar = ContextVar("rqagent_ui_session", default=None)
_real_input = builtins.input
_STOP = object()

GREETING_TEXT = (
    "你好，我是 rqAgent，需求整理助手。"
    "請先敘述你想做的功能性需求，我會逐步追問、整理成草稿，最後請你確認要不要存檔。"
)


class _SessionClosed(Exception):
    """Raised in a worker thread when its session was deleted mid-run."""


def _message_text(message):
    "將message中的content解析成str（與 agent.runner 相同的解析規則）"
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(item.get("text", ""))
        return "".join(parts)
    return str(content)


def _chat_prompt_text(prompt):
    """泡泡文字：去掉 console input 的「輸入:/答覆:」標籤（僅 chat 呈現，不改 node 傳入的 prompt）。"""
    text = prompt.strip()
    for label in ("輸入:", "答覆:"):
        suffix = f": \n{label}"
        if text.endswith(suffix):
            return text[: -len(suffix)].strip()
    return text


def _patched_input(prompt=""):
    """Route input() to the owning web session, if any (node thread)."""
    session = _current_session.get()
    if session is None:
        return _real_input(prompt)
    return session.ask(str(prompt))


class WebSession:
    """One chat session == one LangGraph thread_id + one inbox queue."""

    def __init__(self, app):
        self.id = str(uuid4())
        self.config = {"configurable": {"thread_id": self.id}}
        self.title = "未命名需求"
        self.title_custom = False
        # idle | running | waiting_input | waiting_review | done | error
        self.status = "idle"
        self.pending_prompt = None
        self.snapshot = {}
        self.events = []
        self.inbox: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.started = False
        self.deleted = False
        self.created_at = time.time()
        self.updated_at = self.created_at
        self._app = app
        self._last_score = None
        self._stream_open = False

    # -- transcript helpers -------------------------------------------------
    def add_event(self, type_, role="assistant", text="", **extra):
        if type_ not in ("draft", "answer"):
            self._stream_open = False
        event = {
            "id": uuid4().hex,
            "type": type_,
            "role": role,
            "text": text,
            "ts": time.time(),
            **extra,
        }
        with self.lock:
            self.events.append(event)
            self.updated_at = event["ts"]
        return event

    def append_delta(self, text, event_type="draft"):
        """Coalesce draft_stream tokens into a single transcript bubble."""
        with self.lock:
            if self._stream_open and self.events and self.events[-1]["type"] == event_type:
                self.events[-1]["text"] += text
                self.events[-1]["ts"] = time.time()
                self.updated_at = self.events[-1]["ts"]
                return
            self._stream_open = True
        self.add_event(event_type, text=text)

    # -- input routing (called from the worker thread) ----------------------
    def ask(self, prompt):
        self.status = "waiting_input"
        self.pending_prompt = prompt
        self.add_event("prompt", text=_chat_prompt_text(prompt))
        reply = self.inbox.get()
        self.pending_prompt = None
        if reply is _STOP or self.deleted:
            raise _SessionClosed
        self.status = "running"
        return reply

    def _wait_reply(self):
        self.status = "waiting_review"
        reply = self.inbox.get()
        if reply is _STOP or self.deleted:
            return None
        self.status = "running"
        return reply

    # -- graph worker (replicates agent.runner's stream loop) ---------------
    def _update_snapshot(self, data):
        summary = {
            "req_total_attempts": data.get("req_total_attempts", 0),
            "req_min_attempt": data.get("req_min_attempt", 0),
            "req_complete_score": data.get("req_complete_score", 0),
            "req_score_threshold": data.get("req_score_threshold", 8),
            "llm_advice_round_limit": data.get("llm_advice_round_limit", 0),
            "has_draft": bool(data.get("llm_gen_schema")),
            "review_action": data.get("review_action"),
            "save_filename": data.get("save_filename"),
        }
        with self.lock:
            self.snapshot = summary
        score = summary["req_complete_score"]
        if score and score != self._last_score:
            self.add_event(
                "score",
                role="system",
                text=(
                    f"需求完整度分數：{score}（門檻 {summary['req_score_threshold']}），"
                    f"建議回合剩餘 {summary['llm_advice_round_limit']}"
                ),
            )
        self._last_score = score

    def _format_command(self, command):
        snapshot = self._app.get_state(self.config)
        state = snapshot.values or {}
        if command == "/status":
            return (
                "--- thread status ---\n"
                f"thread_id: {self.id}\n"
                f"next_nodes: {snapshot.next}\n"
                f"interrupts: {len(snapshot.interrupts)}\n"
                f"requirement_count: {len(state.get('req_desc', []))}\n"
                f"has_draft: {bool(state.get('llm_gen_schema'))}"
            )
        lines = ["--- checkpoint history ---"]
        for checkpoint in self._app.get_state_history(self.config):
            cfg = checkpoint.config.get("configurable", {})
            if cfg.get("checkpoint_id"):
                lines.append(f"checkpoint_id: {cfg['checkpoint_id']}")
            lines.append(f"next_nodes: {checkpoint.next}")
            lines.append(f"created_at: {checkpoint.created_at}")
        return "\n".join(lines)

    def _run(self):
        token = _current_session.set(self)
        try:
            stream_input = get_new_state()
            while True:
                interrupted = None
                input_token, output_token = 0, 0
                chunks = self._app.stream(
                    stream_input,
                    self.config,
                    stream_mode=["values", "messages"],
                    version="v2",
                )
                for chunk in chunks:
                    if self.deleted:
                        return
                    if chunk.get("type") == "messages":
                        data = chunk.get("data") or (None, {})
                        msg, metadata = data[0], (data[1] if len(data) > 1 else {})
                        node = metadata.get("langgraph_node")
                        tags = metadata.get("tags", []) or []
                        if node in ["wrapup", "answer"] and "draft_stream" in tags:
                            text = _message_text(msg)
                            if text:
                                self.append_delta(text, "draft" if node == "wrapup" else "answer")
                        if msg.__class__.__name__ == "ToolMessage":
                            text = _message_text(msg).strip()
                            if text:
                                self.add_event("tool", role="system", text=text)
                        usage = getattr(msg, "usage_metadata", None)
                        if usage and "usage" in tags:
                            input_token += usage.get("input_tokens") or 0
                            output_token += usage.get("output_tokens") or 0
                            if msg.response_metadata.get("finish_reason"):
                                self._stream_open = False
                                self.add_event(
                                    "usage",
                                    role="system",
                                    text=(
                                        "Token 使用量 — "
                                        f"輸入 {input_token}、輸出 {output_token}、"
                                        f"總計 {input_token + output_token}"
                                    ),
                                )
                                input_token, output_token = 0, 0
                    elif chunk.get("type") == "values":
                        data = chunk.get("data")
                        if isinstance(data, dict):
                            self._update_snapshot(data)
                        if chunk.get("interrupts"):
                            interrupted = chunk["interrupts"][0].value
                if interrupted is None:
                    break

                self.pending_prompt = (
                    interrupted.get("question") if isinstance(interrupted, dict) else None
                )
                self.add_event(
                    "review",
                    text=(interrupted.get("question", "") if isinstance(interrupted, dict) else ""),
                    outline=(interrupted.get("outline") if isinstance(interrupted, dict) else None),
                    draft=(interrupted.get("draft") if isinstance(interrupted, dict) else None),
                )
                reply = self._wait_reply()
                if reply is None:
                    return
                # 與 console 版相同的本機指令：不送進 graph，留在 review 等待
                while reply.strip() in ("/status", "/history"):
                    self.add_event(
                        "system", role="system", text=self._format_command(reply.strip())
                    )
                    reply = self._wait_reply()
                    if reply is None:
                        return
                stream_input = Command(resume={"response": reply})

            self.status = "done"
            self.pending_prompt = None
            saved = bool(self.snapshot.get("save_filename")) and any(
                e["type"] == "tool" for e in self.events
            )
            if not saved:
                self.add_event("system", role="system", text="本次需求整理流程已結束。")
        except _SessionClosed:
            pass
        except Exception as exc:  # keep the session inspectable in the UI
            traceback.print_exc()
            if not self.deleted:
                self.status = "error"
                self.pending_prompt = None
                self.add_event(
                    "error",
                    role="system",
                    text=(
                        f"執行錯誤（{exc.__class__.__name__}）：{exc}。"
                        "若尚未設定金鑰，請確認 .env 的 GOOGLE_API_KEY；"
                        "此 session 已停止，請新建 session 後重試。"
                    ),
                )
        finally:
            _current_session.reset(token)

    # -- API-facing operations ----------------------------------------------
    def _start(self):
        """Start the graph worker immediately so the agent speaks first."""
        if self.started:
            return
        self.started = True
        self.status = "running"
        self.add_event("greeting", text=GREETING_TEXT)
        thread = threading.Thread(
            target=self._run, daemon=True, name=f"rq-{self.id[:8]}"
        )
        thread.start()

    def send(self, text):
        if self.deleted:
            raise LookupError("session not found")
        if self.status in ("done", "error"):
            raise ValueError("此 session 已結束或出錯，請新增一個 session")
        self.add_event("user", role="user", text=text)
        if not self.title_custom and self.title == "未命名需求":
            self.title = text.strip().splitlines()[0][:24] or self.title
        self.inbox.put(text)
        self._start()

    def rename(self, title):
        title = title.strip()
        if title:
            self.title = title[:80]
            self.title_custom = True
            with self.lock:
                self.updated_at = time.time()

    def close(self):
        self.deleted = True
        self.inbox.put(_STOP)

    def to_dict(self, include_events=False):
        with self.lock:
            data = {
                "id": self.id,
                "title": self.title,
                "status": self.status,
                "pending_prompt": self.pending_prompt,
                "snapshot": dict(self.snapshot),
                "message_count": sum(1 for e in self.events if e["role"] == "user"),
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }
            if include_events:
                data["events"] = [dict(e) for e in self.events]
            return data


class SessionManager:
    def __init__(self, app):
        self._app = app
        self._sessions = {}
        self._lock = threading.Lock()

    def create(self, title=None):
        session = WebSession(self._app)
        if title:
            session.rename(title)
        with self._lock:
            self._sessions[session.id] = session
        session._start()
        return session

    def get(self, session_id):
        with self._lock:
            return self._sessions.get(session_id)

    def list(self):
        with self._lock:
            sessions = list(self._sessions.values())
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions

    def delete(self, session_id):
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is not None:
            session.close()
        return session is not None


STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


def make_handler(manager):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            print(f"[ui] {self.command} {self.path} - {format % args}")

        def _send_json(self, payload, status=200):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 1_000_000:
                return {}
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return {}

        def do_GET(self):
            path = urlparse(self.path).path
            if path in STATIC_FILES:
                name, content_type = STATIC_FILES[path]
                body = (UI_DIR / name).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/health":
                self._send_json({"ok": True, "sessions": len(manager.list())})
                return
            if path == "/api/sessions":
                self._send_json({"sessions": [s.to_dict() for s in manager.list()]})
                return
            parts = [unquote(p) for p in path.split("/") if p]
            if len(parts) == 3 and parts[:2] == ["api", "sessions"]:
                session = manager.get(parts[2])
                if session is None:
                    self._send_json({"error": "session not found"}, 404)
                    return
                self._send_json(session.to_dict(include_events=True))
                return
            self._send_json({"error": "not found"}, 404)

        def do_POST(self):
            path = urlparse(self.path).path
            parts = [unquote(p) for p in path.split("/") if p]
            payload = self._read_json()
            if parts == ["api", "sessions"]:
                session = manager.create(payload.get("title"))
                self._send_json(session.to_dict(include_events=True), 201)
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"]:
                session = manager.get(parts[2])
                if session is None:
                    self._send_json({"error": "session not found"}, 404)
                    return
                if parts[3] == "messages":
                    text = (payload.get("text") or "").strip()
                    if not text:
                        self._send_json({"error": "text is required"}, 400)
                        return
                    try:
                        session.send(text)
                    except ValueError as exc:
                        self._send_json({"error": str(exc)}, 409)
                        return
                    self._send_json(session.to_dict(include_events=True))
                    return
                if parts[3] == "rename":
                    session.rename(payload.get("title") or "")
                    self._send_json(session.to_dict())
                    return
            self._send_json({"error": "not found"}, 404)

        def do_DELETE(self):
            parts = [unquote(p) for p in urlparse(self.path).path.split("/") if p]
            if len(parts) == 3 and parts[:2] == ["api", "sessions"]:
                if manager.delete(parts[2]):
                    self._send_json({"ok": True})
                else:
                    self._send_json({"error": "session not found"}, 404)
                return
            self._send_json({"error": "not found"}, 404)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="rqAgent chat UI server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    load_dotenv(BASE_DIR / ".env")
    builtins.input = _patched_input
    manager = SessionManager(compile_app())
    server = ThreadingHTTPServer((args.host, args.port), make_handler(manager))
    print(f"--- rqAgent chat UI: http://{args.host}:{args.port} (Ctrl+C to stop) ---")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n--- stopping rqAgent chat UI ---")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
