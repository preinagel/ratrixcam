"""The launcher's control server: Stop and the questions of a stop, from the viewer page.

A small HTTP server on 127.0.0.1, on threads inside the launcher process. It never stops
anything itself: a request is left in the mailbox of Control, which the launcher's main thread
empties from its poll, and every answer reports what the main thread last said it was doing.

The page finds the server through <temp_path>/ratrixcam_control.json, which gui/serve.py serves
like any other file in temp: the port, and a token drawn anew for each run. Every request
carries the token in the X-Ratrixcam-Token header and must come from the viewer's own origin.
This keeps other web pages open on the computer from stopping a run; it is no protection against
other programs running there.

    GET  /state                          200, the state (Control.snapshot)
    POST /stop    {}                     202 accepted, 409 a stop is already being handled
    POST /choice  {"id": 3, "value": ..} 202 accepted, 409 not open (any more), 400 unknown value

202 and 409 answer with the state too. 403: wrong token, origin or host.
"""

import json
import os
import secrets
import socketserver
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar, Literal, cast, override
from urllib.parse import urlsplit

from ratrixcam_manifest import format_time
from ratrixcam_naming import CONTROL_FILENAME

SCHEMA = 1
CONTROL_PORTS = range(8010, 8020)  # the first free one is used
TOKEN_HEADER = "X-Ratrixcam-Token"
MAX_BODY_BYTES = 4096  # the largest valid request is well under 100 bytes
REQUEST_TIMEOUT = 5.0  # seconds without data before a connection is dropped

Phase = Literal["recording", "checking", "question", "stopping", "collecting", "ended"]


@dataclass
class Question:
    """A question of the launcher's for the page, open until it is answered."""

    id: int
    kind: str
    text: str
    choices: tuple[tuple[str, str], ...]  # (value, label), in display order
    note: str = ""
    checking: bool = False  # the save drive is being checked: no answer is taken

    def as_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "text": self.text,
            "note": self.note,
            "checking": self.checking,
            "choices": [{"value": value, "label": label} for value, label in self.choices],
        }


class Control:
    """What the main thread and the server's threads share: the state the page is told, and the
    mailbox with at most one stop request and one answer."""

    def __init__(self, run_id: str):
        self.run_id: str = run_id
        self.token: str = secrets.token_urlsafe(32)
        # reentrant: a signal handler runs on the main thread, possibly while
        # that thread is inside one of the methods below
        self._lock: threading.RLock = threading.RLock()
        self._phase: Phase = "recording"
        self._phase_text: str = ""
        self._stopping_since: datetime | None = None
        self._question: Question | None = None
        self._questions_asked: int = 0
        self._stop_pending: bool = False
        self._answer: str | None = None
        self._last_pass: float = time.monotonic()
        self._server: ControlServer | None = None
        self._path: Path | None = None

    # ---------- for the launcher's main thread ----------

    def loop_passed(self) -> None:
        """The main thread is alive: called from its poll and its wait loops."""
        self._last_pass = time.monotonic()

    def set_phase(self, phase: Phase, text: str = "") -> None:
        """What the launcher is doing now. Any phase but "question" closes an open question, and
        any but "recording" drops a stop request not yet taken: a stop is being handled."""
        with self._lock:
            self._phase = phase
            self._phase_text = text
            if phase == "stopping" and self._stopping_since is None:
                self._stopping_since = datetime.now()
            if phase != "question":
                self._question = None
                self._answer = None
            if phase != "recording":
                self._stop_pending = False

    def take_stop(self) -> bool:
        """Whether the page has asked for a stop; the request is then gone from the mailbox."""
        with self._lock:
            pending = self._stop_pending
            self._stop_pending = False
            return pending

    def ask(self, kind: str, text: str, choices: tuple[tuple[str, str], ...]) -> None:
        """Open a question; its answer is fetched with take_answer()."""
        with self._lock:
            self.set_phase("question")
            self._questions_asked += 1
            self._answer = None
            self._question = Question(self._questions_asked, kind, text, choices)

    def start_check(self) -> None:
        """No answer is taken until restate()."""
        with self._lock:
            if self._question is not None:
                self._question.checking = True

    def restate(self, text: str, note: str) -> None:
        """The check failed again: the same question, with the new problem."""
        with self._lock:
            if self._question is not None:
                self._question.text = text
                self._question.note = note
                self._question.checking = False

    def take_answer(self) -> str | None:
        """The page's answer to the open question, once; None while there is none."""
        with self._lock:
            answer = self._answer
            self._answer = None
            return answer

    # ---------- for the server's threads ----------

    def snapshot(self) -> dict[str, object]:
        """The state as the page is told it, from memory alone."""
        with self._lock:
            pending = self._stop_pending
            return {
                "schema": SCHEMA,
                "run_id": self.run_id,
                "phase": "checking" if pending else self._phase,
                "phase_text": "Stop requested" if pending else self._phase_text,
                "stopping_since": format_time(self._stopping_since) if self._stopping_since is not None else None,
                "loop_age_s": round(time.monotonic() - self._last_pass, 1),
                "question": self._question.as_json() if self._question is not None else None,
            }

    def request_stop(self) -> bool:
        """Leave a stop request; False if a stop is already waiting or being handled."""
        with self._lock:
            if self._stop_pending or self._phase != "recording":
                return False
            self._stop_pending = True
            return True

    def request_choice(self, question_id: object, value: object) -> HTTPStatus:
        """Leave an answer to the open question; the HTTP status says whether it was taken."""
        with self._lock:
            question = self._question
            if question is None or question.id != question_id or question.checking or self._answer is not None:
                return HTTPStatus.CONFLICT
            for known, _label in question.choices:
                if known == value:
                    self._answer = known
                    return HTTPStatus.ACCEPTED
            return HTTPStatus.BAD_REQUEST

    # ---------- the server and its file ----------

    def serve(self, server: "ControlServer", path: Path) -> None:
        """Write the control file and start answering. Raises OSError, with nothing started, if
        the file cannot be written."""
        tmp = path.with_name(path.name + ".tmp")
        content = {"schema": SCHEMA, "run_id": self.run_id, "port": server.server_port, "token": self.token}
        self._path = path
        with open(tmp, "w") as f:
            json.dump(content, f, indent=2)
        os.replace(tmp, path)
        self._server = server
        threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True).start()

    def remove_file(self) -> None:
        """Delete the control file, so that the token does not travel to the save drive with the
        loose files of temp. A page that has read it goes on working."""
        if self._path is None:
            return
        for path in (self._path, self._path.with_name(self._path.name + ".tmp")):
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                print(f"WARNING: could not remove the control file {path}: {e.strerror or e}")

    def stop(self) -> None:
        """End the server and delete its file; harmless when repeated."""
        self.remove_file()
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()


class ControlServer(ThreadingHTTPServer):
    """The HTTP side. Its threads are daemons: they cannot hold up the launcher's exit."""

    daemon_threads: bool = True

    def __init__(self, port: int, control: Control, viewer_port: int):
        self.control: Control = control
        self.origins: tuple[str, ...] = (f"http://127.0.0.1:{viewer_port}", f"http://localhost:{viewer_port}")
        self._error_reported: bool = False
        super().__init__(("127.0.0.1", port), ControlHandler)
        self.hosts: tuple[str, ...] = (f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}")

    @override
    def server_bind(self) -> None:
        # not HTTPServer's own: it looks the host name up, which can take
        # seconds, and this runs on the launcher's main thread
        socketserver.TCPServer.server_bind(self)
        self.server_name: str = "127.0.0.1"
        self.server_port: int = cast(tuple[str, int], self.socket.getsockname())[1]

    @override
    def handle_error(self, request: object, client_address: object) -> None:
        """One WARNING for the run, in place of a traceback per failed request."""
        if not self._error_reported:
            self._error_reported = True
            print("WARNING: a request to the control server failed; the run goes on")


class ControlHandler(BaseHTTPRequestHandler):
    timeout: ClassVar[float | None] = REQUEST_TIMEOUT

    @property
    def owner(self) -> ControlServer:
        return cast(ControlServer, self.server)

    def do_OPTIONS(self) -> None:
        """The browser's question before a request with the token header."""
        if not self._from_viewer():
            self._answer(HTTPStatus.FORBIDDEN, {"error": "refused"})
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._allow_origin()
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Access-Control-Allow-Headers", f"{TOKEN_HEADER}, Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self) -> None:
        if not self._authorised():
            return
        if self.path != "/state":
            self._answer(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        self._answer(HTTPStatus.OK, self.owner.control.snapshot())

    def do_POST(self) -> None:
        # read before any refusal: closing a connection with data unread can
        # cost the client the answer
        body = self._read_body()
        if body is None or not self._authorised():
            return
        if self.path not in ("/stop", "/choice"):
            self._answer(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            parsed = cast(object, json.loads(body or b"{}"))
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            self._answer(HTTPStatus.BAD_REQUEST, {"error": "the body is not a JSON object"})
            return
        fields = cast(dict[str, object], parsed)
        control = self.owner.control
        if self.path == "/stop":
            status = HTTPStatus.ACCEPTED if control.request_stop() else HTTPStatus.CONFLICT
        else:
            status = control.request_choice(fields.get("id"), fields.get("value"))
        if status == HTTPStatus.BAD_REQUEST:
            self._answer(status, {"error": "unknown value"})
            return
        self._answer(status, control.snapshot())

    def _read_body(self) -> bytes | None:
        """The request's body, or None after refusing its size."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY_BYTES:
            self._answer(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large or of unknown size"})
            return None
        return self.rfile.read(length)

    def _from_viewer(self) -> bool:
        """Whether the request comes from the viewer's page and names this server."""
        return self.headers.get("Origin") in self.owner.origins and self.headers.get("Host") in self.owner.hosts

    def _authorised(self) -> bool:
        """Whether to go on; False after answering 403."""
        token = self.headers.get(TOKEN_HEADER) or ""
        if self._from_viewer() and secrets.compare_digest(token.encode("utf-8", "replace"), self.owner.control.token.encode()):
            return True
        self._answer(HTTPStatus.FORBIDDEN, {"error": "refused"})
        return False

    def _allow_origin(self) -> None:
        """Let the viewer's page, and no other, read the answer."""
        origin = self.headers.get("Origin")
        self.send_header("Vary", "Origin")
        if origin in self.owner.origins:
            self.send_header("Access-Control-Allow-Origin", origin or "")

    def _answer(self, status: HTTPStatus, content: dict[str, object]) -> None:
        body = json.dumps(content).encode()
        self.send_response(status)
        self._allow_origin()
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        _ = self.wfile.write(body)

    @override
    def log_message(self, format: str, *args: object) -> None:
        # the page asks once a second; the launcher prints the stops and
        # answers it acts on
        pass


def start_control(temp_path: str, run_id: str, viewer_address: str) -> Control | None:
    """Start the control server for the viewer at this address, on the first free port of
    CONTROL_PORTS, and write its file into temp. None, with a WARNING, when it cannot start:
    the run goes on and the page says that Stop is not available."""
    control = Control(run_id)
    viewer_port = urlsplit(viewer_address).port or 80
    for port in CONTROL_PORTS:
        try:
            server = ControlServer(port, control, viewer_port)
        except OSError:
            continue  # in use
        try:
            control.serve(server, Path(temp_path) / CONTROL_FILENAME)
        except OSError as e:
            server.server_close()
            control.remove_file()
            print(f"WARNING: no Stop in the viewer page: the control file could not be written: {e.strerror or e}")
            return None
        return control
    print(f"WARNING: no Stop in the viewer page: no free port in {CONTROL_PORTS.start}-{CONTROL_PORTS.stop - 1}")
    return None
