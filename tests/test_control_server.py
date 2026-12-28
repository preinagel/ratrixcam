"""Stop and the Replace SSD choices from the viewer page: the control server over real HTTP on
127.0.0.1, and the launcher's poll that acts on its mailbox. No cameras, no window on screen."""

import http.client
import json
import signal
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from multiprocessing import Process
from multiprocessing.synchronize import Event as ProcessEvent
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

if TYPE_CHECKING:  # the real modules for the checker; at run time the suite skips without Tk
    import tkinter as tk

    import ratrixcam_IO as io
else:
    io = pytest.importorskip("ratrixcam_IO")
    tk = pytest.importorskip("tkinter")

import ratrixcam_control  # noqa: E402
from ratrixcam_control import Control, start_control  # noqa: E402
from ratrixcam_naming import CONTROL_FILENAME  # noqa: E402
from ratrixcam_run_metadata import RunMetadata  # noqa: E402
from ratrixcam_status import StatusWriter  # noqa: E402
from test_run_metadata import make_config  # noqa: E402

ORIGIN = "http://127.0.0.1:8000"  # the viewer's, as the launcher hands it over
PROBLEM = "SSD drive not reachable"
Json = dict[str, object]


class Page:
    """The viewer page's side: requests with the headers a browser sends."""

    def __init__(self, control_file: Path):
        info = cast(Json, json.loads(control_file.read_text()))
        self.port: int = cast(int, info["port"])
        self.token: str = cast(str, info["token"])
        self.info: Json = info

    def ask(self, method: str, path: str, body: str | None = None, **changed: str | None) -> tuple[int, Json, dict[str, str]]:
        """(status, JSON, headers); `changed` replaces a header, or leaves it out when None."""
        headers = {"origin": ORIGIN, "x_ratrixcam_token": self.token, **changed}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items() if v is not None})
            r = connection.getresponse()
            raw = r.read()
            return r.status, cast(Json, json.loads(raw)) if raw else {}, {k.lower(): v for k, v in r.getheaders()}
        finally:
            connection.close()

    def state(self) -> Json:
        code, content, _ = self.ask("GET", "/state")
        assert code == 200
        return content

    def question(self) -> Json:
        return cast(Json, self.state()["question"])

    def choose(self, value: str, question_id: object = None) -> int:
        """Answer the question that is open, or the one given."""
        chosen = self.question()["id"] if question_id is None else question_id
        return self.ask("POST", "/choice", json.dumps({"id": chosen, "value": value}))[0]


@pytest.fixture
def control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Control]:
    monkeypatch.setattr(ratrixcam_control, "CONTROL_PORTS", range(18770, 18790))
    (tmp_path / "temp").mkdir()
    started = start_control(str(tmp_path / "temp"), "run1", ORIGIN + "/")
    assert started is not None
    yield started
    started.stop()


@pytest.fixture
def page(control: Control, tmp_path: Path) -> Page:
    assert control.run_id == "run1"
    return Page(tmp_path / "temp" / CONTROL_FILENAME)


# ------------------------------------------------- the server

def test_the_control_file_names_the_port_and_a_token_of_this_run(control: Control, page: Page, tmp_path: Path):
    assert page.info == {"schema": 1, "run_id": "run1", "port": page.port, "token": control.token}
    assert len(page.token) >= 32
    assert [p.name for p in (tmp_path / "temp").iterdir()] == [CONTROL_FILENAME]  # no temporary name left
    assert Control("run1").token != page.token


def test_a_taken_port_is_skipped_and_none_free_is_a_warning(control: Control, page: Page, tmp_path: Path, monkeypatch, capsys):
    other = start_control(str(tmp_path), "run2", ORIGIN + "/")
    assert other is not None
    assert Page(tmp_path / CONTROL_FILENAME).port != page.port
    other.stop()
    monkeypatch.setattr(ratrixcam_control, "CONTROL_PORTS", range(page.port, page.port + 1))
    assert start_control(str(tmp_path), "run3", ORIGIN + "/") is None
    assert "WARNING: no Stop in the viewer page: no free port" in capsys.readouterr().out
    assert control.take_stop() is False


@pytest.mark.usefixtures("control")
def test_a_control_file_that_cannot_be_written_is_a_warning(tmp_path: Path, capsys):
    assert start_control(str(tmp_path / "absent"), "run2", ORIGIN + "/") is None
    assert "WARNING: no Stop in the viewer page: the control file could not be written" in capsys.readouterr().out


def test_the_state_has_the_documented_shape(page: Page):
    state = page.state()
    age = state.pop("loop_age_s")
    assert isinstance(age, float) and 0 <= age < 5
    assert state == {"schema": 1, "run_id": "run1", "phase": "recording", "phase_text": "", "stopping_since": None, "question": None}


@pytest.mark.parametrize("changed", [
    {"x_ratrixcam_token": None},
    {"x_ratrixcam_token": "wrong"},
    {"origin": None},
    {"origin": "http://example.com"},
    {"origin": "http://127.0.0.1:8001"},
    {"host": "example.com"},
])
def test_requests_that_are_not_the_page_s_are_refused(control: Control, page: Page, changed: dict[str, str | None]):
    for method, path, body in (("GET", "/state", None), ("POST", "/stop", "{}"), ("POST", "/choice", "{}")):
        code, content, _ = page.ask(method, path, body, **changed)
        assert code == 403 and content == {"error": "refused"}
    assert control.take_stop() is False


def test_the_preflight_is_answered_for_the_viewer_s_origins_alone(page: Page):
    for origin in (ORIGIN, "http://localhost:8000"):
        code, _, headers = page.ask("OPTIONS", "/stop", origin=origin, x_ratrixcam_token=None)
        assert code == 204
        assert headers["access-control-allow-origin"] == origin
        assert "X-Ratrixcam-Token" in headers["access-control-allow-headers"]
        assert "POST" in headers["access-control-allow-methods"]
        assert page.ask("GET", "/state", origin=origin)[2]["access-control-allow-origin"] == origin
    code, _, headers = page.ask("OPTIONS", "/stop", origin="http://example.com", x_ratrixcam_token=None)
    assert code == 403 and "access-control-allow-origin" not in headers


def test_malformed_requests_are_refused_without_effect(control: Control, page: Page):
    assert page.ask("POST", "/stop", "not json")[0] == 400
    assert page.ask("POST", "/stop", "[]")[0] == 400
    assert page.ask("POST", "/stop", content_length="1000000")[0] == 413
    assert page.ask("POST", "/other", "{}")[0] == 404
    assert page.ask("GET", "/stop")[0] == 404
    assert control.take_stop() is False


def test_a_second_stop_is_answered_with_the_state(control: Control, page: Page):
    code, state, _ = page.ask("POST", "/stop", "{}")
    assert code == 202 and state["phase"] == "checking"
    code, state, _ = page.ask("POST", "/stop", "{}")
    assert code == 409 and state["phase"] == "checking"
    assert control.take_stop() is True and control.take_stop() is False  # one stop
    control.set_phase("stopping", "Stopping the run.")
    code, state, _ = page.ask("POST", "/stop", "{}")
    assert code == 409 and state["phase"] == "stopping" and state["phase_text"] == "Stopping the run."
    assert isinstance(state["stopping_since"], str)
    assert control.take_stop() is False


def test_an_answer_counts_once_and_only_for_the_open_question(control: Control, page: Page):
    assert page.choose("yes", 1) == 409  # nothing asked
    choices = (("yes", "Yes"), ("no", "No"))
    control.ask("cameras_off", "Sure?", choices)
    first = page.question()["id"]
    assert page.choose("maybe") == 400
    assert page.choose("no") == 202
    assert page.choose("yes") == 409  # another page was first
    assert control.take_answer() == "no" and control.take_answer() is None
    control.set_phase("recording")
    assert page.state()["question"] is None
    control.ask("cameras_off", "Sure?", choices)
    assert page.choose("yes", first) == 409  # a late click on the first question
    control.start_check()
    assert page.choose("yes") == 409
    assert control.take_answer() is None


def test_stop_ends_the_server_and_removes_the_file(control: Control, page: Page, tmp_path: Path):
    control.stop()
    assert not (tmp_path / "temp" / CONTROL_FILENAME).exists()
    with pytest.raises(OSError):
        _ = page.ask("GET", "/state")
    control.stop()  # harmless


# ------------------------------------------------- the launcher's side

class Cameras:
    """Stands for the camera process."""

    def __init__(self, alive: bool = True):
        self.alive: bool = alive

    def is_alive(self) -> bool:
        return self.alive


class Window:
    """Stands for the recording window: counts what the launcher asks of it."""

    def __init__(self):
        self.scheduled: int = 0
        self.updates: int = 0
        self.on_update: Callable[[], None] = lambda: None

    def after(self, *_args: object) -> None:
        self.scheduled += 1

    def update(self) -> None:
        self.updates += 1
        self.on_update()


class Rig:
    """A launcher state with cameras running, a control server and a page."""

    def __init__(self, tmp_path: Path, control: Control, page: Page, monkeypatch: pytest.MonkeyPatch):
        config, _ = make_config(tmp_path)
        self.page: Page = page
        self.control: Control = control
        self.status: StatusWriter = StatusWriter(config, "run1", datetime(2026, 1, 2, 3, 4, 5))
        self.cameras: Cameras = Cameras()
        self.window: Window = Window()
        self.closed: list[object] = []
        self.dialogs: list[object] = []
        self.problems: list[str | None] = []  # what the next save drive checks find; then none
        self.state: io.State = io.State()
        self.state.config = config
        self.state.camera_process = cast(Process, cast(object, self.cameras))
        self.state.run_metadata = cast(RunMetadata, cast(object, SimpleNamespace(status=self.status)))
        self.state.control = control
        self.state.viewer_address = ORIGIN + "/"
        monkeypatch.setattr(io, "CHECK_PAUSE", 0)
        monkeypatch.setattr(io, "close_window", self.closed.append)
        monkeypatch.setattr(io, "temp_drive_stop_reason", lambda _c, _r: None)
        monkeypatch.setattr(io, "save_drive_problem", lambda _c: self.problems.pop(0) if self.problems else None)
        monkeypatch.setattr(io, "replace_ssd_dialog", lambda *a: (self.dialogs.append(a), "continue")[1])

    @property
    def tk_window(self) -> tk.Tk:
        return cast(tk.Tk, cast(object, self.window))

    def poll(self) -> None:
        io.status_update_loop(self.tk_window, self.state, self.status, 1000)

    def message(self) -> object:
        return cast(dict[str, Json], json.loads(self.status.path.read_text()))["run"]["message"]

    def poll_while(self, act: Callable[[], None]) -> None:
        """Run the poll here, on the main thread, while act() plays the page on another; an
        act() that fails answers "continue", so that the poll returns."""
        failures: list[BaseException] = []

        def run() -> None:
            try:
                act()
            except BaseException as e:
                failures.append(e)
                _ = self.page.choose("continue")

        thread = threading.Thread(target=run)
        thread.start()
        self.poll()
        thread.join(10)
        if failures:
            raise failures[0]


@pytest.fixture
def rig(tmp_path: Path, control: Control, page: Page, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, control, page, monkeypatch)


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def test_the_poll_services_a_page_stop_once_on_the_main_thread(rig: Rig, monkeypatch, capsys):
    calls: list[object] = []
    monkeypatch.setattr(io, "stop_requested", lambda s, w: (calls.append((s, w, s.stop_owner, threading.current_thread())), True)[1])
    rig.poll()
    assert calls == [] and rig.window.scheduled == 1
    assert rig.page.ask("POST", "/stop", "{}")[0] == 202
    assert calls == []  # the server's thread only leaves the request
    rig.poll()
    assert calls == [(rig.state, rig.window, "page", threading.main_thread())]
    assert rig.closed == [rig.window] and rig.window.scheduled == 1  # the main loop ends
    assert rig.state.stop_owner is None
    assert f"{io.STOP_BANNER}\nStop pressed on the viewer page\n" in capsys.readouterr().out
    rig.poll()
    assert len(calls) == 1


def test_a_page_stop_with_a_good_drive_asks_nothing(rig: Rig):
    _ = rig.page.ask("POST", "/stop", "{}")
    rig.poll()
    assert rig.closed == [rig.window] and rig.state.abort is False and rig.dialogs == []


@pytest.mark.parametrize("value", ["continue", "abort"])
def test_the_page_decides_when_the_drive_fails(rig: Rig, value: str):
    rig.problems = [PROBLEM]
    _ = rig.page.ask("POST", "/stop", "{}")

    def act() -> None:
        until(lambda: rig.page.state()["phase"] == "question")
        question = rig.page.question()
        assert question["kind"] == "replace_ssd" and question["checking"] is False and question["note"] == ""
        assert cast(str, question["text"]).startswith(PROBLEM) and "window" not in cast(str, question["text"])
        assert question["choices"] == [
            {"value": "ready", "label": "SSD Ready"},
            {"value": "abort", "label": "Abort Run"},
            {"value": "continue", "label": "Continue Run"},
        ]
        until(lambda: PROBLEM in str(rig.message()))
        assert rig.page.ask("POST", "/stop", "{}")[0] == 409
        assert rig.page.choose(value) == 202

    rig.poll_while(act)
    assert rig.dialogs == []  # never the window's dialog
    assert rig.window.updates > 0  # which stayed alive meanwhile
    assert rig.message() == ""
    assert rig.state.stopping is False and rig.state.stop_owner is None
    if value == "continue":
        assert rig.closed == [] and rig.window.scheduled == 1 and rig.state.abort is False
        assert rig.page.state()["phase"] == "recording" and rig.page.state()["question"] is None
        assert rig.page.ask("POST", "/stop", "{}")[0] == 202  # the run can be stopped again
    else:
        assert rig.closed == [rig.window] and rig.window.scheduled == 0 and rig.state.abort is True


def test_ssd_ready_checks_again_until_the_drive_passes(rig: Rig, capsys):
    rig.problems = [PROBLEM, "SSD drive full: more needed", None]
    _ = rig.page.ask("POST", "/stop", "{}")

    def act() -> None:
        until(lambda: rig.page.state()["phase"] == "question")
        first = rig.page.question()["id"]
        assert rig.page.choose("ready") == 202
        until(lambda: rig.page.question()["note"] != "")
        question = rig.page.question()
        assert question["id"] == first and question["checking"] is False
        assert cast(str, question["text"]).startswith("SSD drive full: more needed")
        note = cast(str, question["note"])
        assert note.startswith("Checked 1 time(s), last at ") and note.endswith(": still SSD drive full: more needed")
        until(lambda: "SSD drive full: more needed" in str(rig.message()))
        assert rig.page.choose("ready") == 202

    rig.poll_while(act)
    assert rig.closed == [rig.window] and rig.state.abort is False
    out = capsys.readouterr().out
    assert "SSD Ready pressed, save drive check failed again: SSD drive full: more needed" in out
    assert f"Waiting for an answer on the viewer page: {ORIGIN}/" in out


def test_with_the_cameras_off_the_page_is_asked_whether_it_is_sure(rig: Rig):
    rig.cameras.alive = False
    for value in ("no", "yes"):
        _ = rig.page.ask("POST", "/stop", "{}")

        def act(value: str = value) -> None:
            until(lambda: rig.page.state()["phase"] == "question")
            assert rig.page.question()["kind"] == "cameras_off"
            assert rig.page.choose(value) == 202

        rig.poll_while(act)
        assert rig.closed == ([rig.window] if value == "yes" else [])


def test_the_window_s_stop_is_ignored_while_the_page_s_is_open(rig: Rig, capsys):
    rig.problems = [PROBLEM]
    presses: list[bool] = []

    def press() -> None:
        if not presses:
            presses.append(io.stop_recording(rig.state, rig.tk_window))
            _ = rig.page.choose("continue")

    rig.window.on_update = press
    _ = rig.page.ask("POST", "/stop", "{}")
    rig.poll()
    assert presses == [False] and rig.closed == [] and rig.dialogs == []
    assert "A stop from the viewer page is being handled" in capsys.readouterr().out


def test_the_window_s_stop_uses_its_dialog_and_refuses_the_page_s(rig: Rig, monkeypatch):
    rig.problems = [PROBLEM]
    seen: list[object] = []

    def dialog(*_args: object) -> str:
        state = rig.page.state()
        seen.extend([state["phase"], state["question"], rig.page.ask("POST", "/stop", "{}")[0]])
        rig.poll()  # the dialog's nested loop keeps the poll going
        return "continue"

    monkeypatch.setattr(io, "replace_ssd_dialog", dialog)
    assert io.stop_recording(rig.state, rig.tk_window) is False
    assert seen == ["question", None, 409]
    assert rig.page.state()["phase"] == "recording" and rig.closed == []


def test_a_signal_during_the_page_s_question_aborts(rig: Rig):
    rig.problems = [PROBLEM]

    def signalled() -> None:  # the handler runs on the main thread, inside the wait
        if rig.state.stopping:
            assert io.stop_requested(rig.state, None) is True
            raise SystemExit(0)  # as graceful_shutdown ends

    rig.window.on_update = signalled
    _ = rig.page.ask("POST", "/stop", "{}")
    with pytest.raises(SystemExit):
        rig.poll()
    assert rig.state.abort is True


def test_a_failure_while_handling_the_page_s_stop_does_not_end_the_poll(rig: Rig, monkeypatch, capsys):
    def fail(_state: object, _window: object) -> bool:
        raise RuntimeError("the reason")

    monkeypatch.setattr(io, "stop_requested", fail)
    _ = rig.page.ask("POST", "/stop", "{}")
    rig.poll()
    assert rig.window.scheduled == 1 and rig.closed == []
    assert rig.page.state()["phase"] == "recording"
    assert "ERROR: the stop from the viewer page failed: the reason; recording goes on" in capsys.readouterr().out


# ------------------------------------------------- the shutdown

class NoWindow:
    """Stands for the stopping window."""

    def __init__(self, _title: str):
        self.shown: list[str] = []

    def show(self, text: str) -> None:
        self.shown.append(text)

    def close(self) -> None:
        pass


def test_the_shutdown_reports_its_phases_and_ends_the_server(rig: Rig, tmp_path: Path, monkeypatch):
    control_file = tmp_path / "temp" / CONTROL_FILENAME
    seen: list[Json] = []
    runs: list[Json] = []

    def look() -> None:
        seen.append(rig.page.state())
        runs.append(cast(dict[str, Json], json.loads(rig.status.path.read_text()))["run"])

    def collect_at_shutdown(abort: bool) -> None:
        assert abort is False and not control_file.exists()  # gone before temp is gathered
        look()
        rig.status.write(cameras_alive=False, state="ended", message="the final message", force=True)
        time.sleep(0.3)  # the main thread goes on ticking

    class Stopping:  # the cameras: gone once the first phase has been seen
        def is_alive(self) -> bool:
            if not seen and rig.status.stopping_since is not None:
                assert control_file.exists()
                look()
            return not seen

    monkeypatch.setattr(io, "StoppingWindow", NoWindow)
    monkeypatch.setattr(signal, "signal", lambda *_a: None)  # pytest's handlers stay
    rig.state.camera_process = cast(Process, cast(object, Stopping()))
    rig.state.run_metadata = cast(RunMetadata, cast(object, SimpleNamespace(status=rig.status, collect_at_shutdown=collect_at_shutdown)))
    rig.state.hard_stop_reason = "temp drive nearly full"
    event = cast(ProcessEvent, cast(object, SimpleNamespace(set=lambda: None)))
    with pytest.raises(SystemExit):
        io.graceful_shutdown(rig.state, event, event)
    assert [s["phase"] for s in seen] == ["stopping", "collecting"]
    for state, run in zip(seen, runs):
        assert run["state"] == "stopping" and run["message"] == state["phase_text"]
        assert cast(str, run["message"]).startswith("Temp drive nearly full. ")
    assert runs[0]["stopping_since"] == runs[1]["stopping_since"]
    assert "Moving the run's files" in cast(str, runs[1]["message"])
    assert rig.message() == "the final message"
    assert rig.state.control is None
    with pytest.raises(OSError):
        _ = rig.page.ask("GET", "/state")
