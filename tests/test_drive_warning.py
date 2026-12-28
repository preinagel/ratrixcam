"""The launcher's window-side pieces: the Replace SSD dialog, the stop request, the stopping
window and its wait, the viewer's server at launch."""

import os
from multiprocessing import Process
from multiprocessing.synchronize import Event as ProcessEvent
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast, override

import pytest

if TYPE_CHECKING:  # the real modules for the checker; at run time the suite skips without Tk
    import tkinter as tk

    import ratrixcam_IO as io
else:
    io = pytest.importorskip("ratrixcam_IO")
    tk = pytest.importorskip("tkinter")

from ratrixcam_utils import ASSUMED_WRITE_RATE_PER_CAMERA as RATE_PER_CAMERA, Config  # noqa: E402

# the stand-ins below are duck-typed doubles; the casts hand them to the typed launcher functions
def as_config(double: object) -> Config:
    return cast(Config, double)


def as_event(double: object) -> ProcessEvent:
    return cast(ProcessEvent, double)


def as_process(double: object) -> Process:
    return cast(Process, double)


def test_time_left_text_switches_to_hours_at_two_hours():
    assert io.time_left_text(90 * 60) == "~90 min"
    assert io.time_left_text(2 * 3600) == "~2.0 h"
    assert io.time_left_text(9.25 * 3600) == "~9.2 h"


# ------------------------------------------------- the Replace SSD dialog at the stop click

@pytest.fixture(autouse=True)
def no_window_on_screen(monkeypatch):
    """Every Tk window a test makes is created withdrawn, so nothing flashes on the screen
    of whoever runs the suite; the widgets inside behave the same."""

    class HiddenTk(tk.Tk):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.withdraw()

    class HiddenToplevel(tk.Toplevel):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.withdraw()

        @override
        def grab_set(self):
            pass  # a withdrawn window cannot take the grab, and the tests do not need it

    monkeypatch.setattr(tk, "Tk", HiddenTk)  # the launcher's tk is this same module
    monkeypatch.setattr(tk, "Toplevel", HiddenToplevel)


def hidden_root():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    return tk, root


def the_dialog(tk, root):
    return [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)][-1]


def press_in_dialog(tk, root, label: str):
    buttons = [b for frame in the_dialog(tk, root).winfo_children() for b in frame.winfo_children() if isinstance(b, tk.Button)]
    next(b for b in buttons if b.cget("text") == label).invoke()


def labels_in_dialog(tk, root) -> list[str]:
    return [w.cget("text") for w in the_dialog(tk, root).winfo_children() if isinstance(w, tk.Label)]


PROBLEM = "SSD drive full: 1.0 GB needed for the files in temp, 0.1 GB free"


def one_camera(tmp_path) -> Config:
    """A stand-in config with one camera and tmp_path as the temp folder."""
    return as_config(SimpleNamespace(temp_path=str(tmp_path), cameras=[object()]))


@pytest.fixture
def no_check_pause(monkeypatch):
    monkeypatch.setattr(io, "CHECK_PAUSE", 0)


@pytest.mark.usefixtures("no_check_pause")
def test_replace_ssd_dialog_returns_the_choice_pressed(tmp_path):
    tk, root = hidden_root()
    results = []
    for label in io.REPLACE_SSD_CHOICES:
        _ = root.after(50, press_in_dialog, tk, root, label)
        results.append(io.replace_ssd_dialog(root, PROBLEM, lambda: None, one_camera(tmp_path)))  # the check passes
    root.destroy()
    assert results == ["ready", "abort", "continue"]


@pytest.mark.usefixtures("no_check_pause")
def test_ssd_ready_checks_again_in_place_until_the_check_passes(tmp_path):
    """Two failing checks, then a pass: the same window stays up, restating each result with
    a count of the checks, and closes with 'ready' on the third press."""
    tk, root = hidden_root()
    outcomes = iter(["SSD drive full: 1.0 GB needed for the files in temp, 0.2 GB free", "SSD drive not reachable", None])
    seen: list[list[str]] = []
    dialogs: list[object] = []

    def press_and_look():
        dialogs.append(the_dialog(tk, root))
        press_in_dialog(tk, root, "SSD Ready")
        if the_dialog(tk, root).winfo_exists():
            seen.append(labels_in_dialog(tk, root))
            _ = root.after(50, press_and_look)

    _ = root.after(50, press_and_look)
    result = io.replace_ssd_dialog(root, PROBLEM, lambda: next(outcomes), one_camera(tmp_path))
    root.destroy()
    assert result == "ready"
    assert len(set(map(id, dialogs))) == 1  # one window throughout, never recreated
    assert len(seen) == 2
    assert seen[0][0].startswith("SSD drive full: 1.0 GB needed for the files in temp, 0.2 GB free")
    assert seen[0][1].startswith("Checked 1 time(s), last at ") and seen[0][1].endswith(": still SSD drive full: 1.0 GB needed for the files in temp, 0.2 GB free")
    assert seen[1][0].startswith("SSD drive not reachable")
    assert seen[1][1].startswith("Checked 2 time(s), last at ") and seen[1][1].endswith(": still SSD drive not reachable")


def test_replace_ssd_text_says_how_long_temp_can_go_on(tmp_path, monkeypatch):
    import shutil

    from test_run_metadata import Usage

    free = int(RATE_PER_CAMERA * 1800)  # 30 minutes of one camera
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(10**12, 10**12 - free, free))
    text = io.replace_ssd_text(PROBLEM, one_camera(tmp_path))
    assert text.startswith(PROBLEM)
    assert "finish" not in text
    assert text.endswith("Continue Run returns to recording; the temp drive has room for ~30 min more.")
    # with the status writer's rate given (here twice the assumed one), the time halves
    text = io.replace_ssd_text(PROBLEM, one_camera(tmp_path), 2 * RATE_PER_CAMERA)
    assert text.endswith("the temp drive has room for ~15 min more.")


def test_replace_ssd_dialog_closed_by_its_close_box_means_continue(tmp_path):
    tk, root = hidden_root()

    _ = root.after(50, lambda: the_dialog(tk, root).destroy())  # what the window manager does when the close box is used
    result = io.replace_ssd_dialog(root, "SSD drive not reachable", lambda: None, one_camera(tmp_path))
    root.destroy()
    assert result == "continue"


# ------------------------------------------------- the wait while the run stops

class RunningCameras:  # stands for the camera process; the stop only asks whether it is alive
    def is_alive(self):
        return True


def stopping_state(monkeypatch, problem):
    """A state with the cameras running and a save drive check that reports `problem`."""
    state = io.State()
    state.config = as_config(SimpleNamespace(temp_path="/nowhere"))  # only what the stop reads
    state.camera_process = as_process(RunningCameras())
    monkeypatch.setattr(io, "save_drive_problem", lambda _c: problem)
    return state


def a_window() -> tk.Tk:
    """Stands for 'a window exists': stop_requested only tests it against None."""
    return cast(tk.Tk, object())


def test_stop_proceeds_when_the_check_passes(monkeypatch, capsys):
    state = stopping_state(monkeypatch, None)
    assert io.stop_requested(state, None) is True
    assert state.abort is False and state.stopping is False
    assert "save drive check passed: shutting down" in capsys.readouterr().out


def test_stop_without_a_window_aborts_when_the_check_fails(monkeypatch, capsys):
    state = stopping_state(monkeypatch, "SSD drive not reachable")
    assert io.stop_requested(state, None) is True
    assert state.abort is True
    assert "Save drive check failed (SSD drive not reachable): aborting the run" in capsys.readouterr().out


def test_stop_with_a_window_follows_the_dialog(monkeypatch, capsys):
    state = stopping_state(monkeypatch, "SSD drive not reachable")
    monkeypatch.setattr(io, "replace_ssd_dialog", lambda *a: "continue")
    assert io.stop_requested(state, a_window()) is False
    assert state.abort is False
    monkeypatch.setattr(io, "replace_ssd_dialog", lambda *a: "abort")
    assert io.stop_requested(state, a_window()) is True
    assert state.abort is True
    out = capsys.readouterr().out
    assert "Continue Run chosen" in out and "Abort Run chosen" in out


def test_a_second_window_request_during_the_dialog_is_ignored_but_a_signal_aborts(monkeypatch, capsys):
    state = stopping_state(monkeypatch, "SSD drive not reachable")
    state.stopping = True  # the dialog is up
    assert io.stop_requested(state, a_window()) is False
    assert state.abort is False
    assert io.stop_requested(state, None) is True
    assert state.abort is True
    assert "Signal received while the Replace SSD dialog is up: aborting the run" in capsys.readouterr().out


def test_wait_until_ticks_until_done():
    ticks = []
    assert io.wait_until(lambda: len(ticks) >= 3, timeout=5, tick=lambda: ticks.append(1), interval=0) is True
    assert len(ticks) == 3


def test_wait_until_gives_up_at_the_timeout():
    ticks = []
    assert io.wait_until(lambda: False, timeout=0.05, tick=lambda: ticks.append(1), interval=0.01) is False
    assert ticks


def test_stopping_window_shows_the_phase_and_the_elapsed_time():
    _, root = hidden_root()
    root.destroy()  # the stopping window makes its own root, as it does after the recording window is gone
    window = io.StoppingWindow("ratrixcam: stopping the run")
    if window.root is None:
        pytest.skip("no display")
    window.show("Stopping the run.\nWaiting for the cameras.")
    assert window.label is not None
    assert window.label.cget("text") == "Stopping the run.\nWaiting for the cameras.\n\nElapsed 0:00"
    window.close()
    assert window.root is None
    window.show("after close")  # harmless


def test_close_window_cancels_the_pending_timers_before_destroying():
    tk, root = hidden_root()
    fired = []
    _ = root.after(50, lambda: fired.append(1))
    _ = root.after(50, lambda: fired.append(2))
    assert len(cast(tuple[str, ...], root.tk.call("after", "info"))) == 2  # Tk returns untyped
    io.close_window(root)
    with pytest.raises(tk.TclError):  # pyright: ignore[reportAny]  # tkinter's exception class is untyped in the stubs
        _ = root.winfo_exists()  # destroyed
    assert fired == []


def test_an_abort_sets_the_abort_event_before_the_stop_event():
    order = []

    class Event:
        def __init__(self, name: str):
            self.name: str = name

        def set(self):
            order.append(self.name)

    class Gone:  # the camera process has already exited
        def is_alive(self):
            return False

    state = io.State()
    state.camera_process = as_process(Gone())
    state.abort = True
    with pytest.raises(SystemExit):
        io.graceful_shutdown(state, as_event(Event("stop")), as_event(Event("abort")))
    assert order == ["abort", "stop"]


# ------------------------------------------------- the hard stop for a nearly full temp drive

def temp_free(monkeypatch, free: int) -> None:
    """The temp drive reports this much free space."""
    import shutil  # the launcher's shutil is this same module

    from test_run_metadata import Usage

    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(10**13, 10**13 - free, free))


def two_cameras() -> Config:
    """A stand-in config with two cameras and 60-s clips: the stop is due under 180 s."""
    return as_config(SimpleNamespace(temp_path="/nowhere", cameras=[object(), object()], time_slice=60))


def test_the_temp_drive_stops_the_run_only_under_the_threshold(monkeypatch):
    rate = 10e6
    limit = int(io.TEMP_STOP_CLIP_LENGTHS * 60 * rate)
    temp_free(monkeypatch, 100 * limit)
    assert io.temp_drive_stop_reason(two_cameras(), rate) is None
    temp_free(monkeypatch, limit)
    assert io.temp_drive_stop_reason(two_cameras(), rate) is None
    temp_free(monkeypatch, 1_200_000_000)  # 120 s
    assert io.temp_drive_stop_reason(two_cameras(), rate) == "temp drive nearly full: 1.2 GB free, ~2 min of recording left"
    temp_free(monkeypatch, 600_000_000)
    assert io.temp_drive_stop_reason(two_cameras(), rate) == "temp drive nearly full: 600.0 MB free, ~1 min of recording left"


def test_a_temp_drive_that_cannot_be_queried_is_not_a_hard_stop(monkeypatch):
    import shutil

    def unreachable(_p):
        raise OSError(2, "No such file or directory")

    monkeypatch.setattr(shutil, "disk_usage", unreachable)
    assert io.temp_drive_stop_reason(two_cameras(), 10e6) is None


def test_without_a_rate_the_hard_stop_uses_the_assumed_one(monkeypatch):
    limit = io.TEMP_STOP_CLIP_LENGTHS * 60 * RATE_PER_CAMERA * 2  # two cameras
    temp_free(monkeypatch, int(limit * 1.01))
    assert io.temp_drive_stop_reason(two_cameras(), None) is None
    temp_free(monkeypatch, int(limit * 0.99))
    assert io.temp_drive_stop_reason(two_cameras(), None) is not None


def test_one_byte_under_the_threshold_is_a_hard_stop(monkeypatch):
    limit = io.TEMP_STOP_CLIP_LENGTHS * 60 * 10_000_000
    temp_free(monkeypatch, limit)
    assert io.temp_drive_stop_reason(two_cameras(), 10e6) is None
    temp_free(monkeypatch, limit - 1)
    assert io.temp_drive_stop_reason(two_cameras(), 10e6) == "temp drive nearly full: 1.8 GB free, ~3 min of recording left"


def test_a_full_temp_drive_is_a_hard_stop_at_any_rate(monkeypatch):
    temp_free(monkeypatch, 0)
    assert io.temp_drive_stop_reason(two_cameras(), 1.0) == "temp drive nearly full: 0.0 MB free, ~0 min of recording left"


def test_a_rate_of_zero_is_not_a_hard_stop(monkeypatch):
    """A drive that nothing is written to does not fill."""
    temp_free(monkeypatch, 10**12)
    assert io.temp_drive_stop_reason(two_cameras(), 0.0) is None


def recording_state(tmp_path):
    """A state with the cameras running and a real config and status writer."""
    from datetime import datetime

    from ratrixcam_status import StatusWriter
    from test_run_metadata import make_config

    state = io.State()
    state.config, _ = make_config(tmp_path)
    state.camera_process = as_process(RunningCameras())
    return state, StatusWriter(state.config, "run", datetime(2026, 1, 2, 3, 4, 5))


def test_the_poll_stops_the_run_once_when_temp_is_nearly_full(tmp_path, monkeypatch, capsys):
    import json

    _, root = hidden_root()
    state, status = recording_state(tmp_path)
    state.low_temp_readings = io.TEMP_STOP_CONSECUTIVE_READINGS - 1  # this poll's reading is the last of the row
    stops, closed = [], []
    really_close = io.close_window
    monkeypatch.setattr(io, "temp_drive_stop_reason", lambda _c, _r: "temp drive nearly full: the reason")
    monkeypatch.setattr(io, "stop_requested", lambda s, w: (stops.append((s, w)), True)[1])
    monkeypatch.setattr(io, "close_window", closed.append)
    io.status_update_loop(root, state, status, 60_000)
    out = capsys.readouterr().out
    assert f"{io.STOP_BANNER}\nERROR: temp drive nearly full: the reason: stopping the run\n" in out
    assert stops == [(state, None)]
    assert closed == [root]
    assert cast(tuple[str, ...], root.tk.call("after", "info")) in ((), "")  # not scheduled again
    written = cast(dict[str, object], json.loads(status.path.read_text()))
    run = cast(dict[str, object], written["run"])
    assert written["recording"] is False
    assert run["state"] == "stopping"
    assert run["message"] == "Temp drive nearly full: the run is being stopped"
    assert state.hard_stop_reason == "temp drive nearly full: the reason"

    io.status_update_loop(root, state, status, 60_000)
    assert len(stops) == 1 and len(closed) == 1
    assert capsys.readouterr().out == ""
    really_close(root)


def test_the_window_closes_even_when_the_hard_stop_s_steps_raise(tmp_path, monkeypatch, capsys):
    """Once the reason is recorded no later poll checks again, so the run must end from this one."""
    _, root = hidden_root()
    state, status = recording_state(tmp_path)
    state.low_temp_readings = io.TEMP_STOP_CONSECUTIVE_READINGS - 1  # this poll's reading is the last of the row
    closed = []
    really_close = io.close_window
    monkeypatch.setattr(io, "temp_drive_stop_reason", lambda _c, _r: "temp drive nearly full: the reason")

    def raises(_s, _w):
        raise RuntimeError("boom")

    monkeypatch.setattr(io, "stop_requested", raises)
    monkeypatch.setattr(io, "close_window", closed.append)
    io.status_update_loop(root, state, status, 60_000)
    assert closed == [root]
    assert state.hard_stop_reason == "temp drive nearly full: the reason"
    assert "WARNING: status poll: RuntimeError: boom\n" in capsys.readouterr().out
    assert cast(tuple[str, ...], root.tk.call("after", "info")) in ((), "")  # not scheduled again
    really_close(root)


def test_a_status_write_that_raises_does_not_end_the_poll(tmp_path, monkeypatch, capsys):
    _, root = hidden_root()
    state, status = recording_state(tmp_path)
    checked = []

    def fails(**_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(status, "write", fails)
    monkeypatch.setattr(io, "temp_drive_stop_reason", lambda _c, _r: checked.append(1))
    io.status_update_loop(root, state, status, 60_000)
    assert capsys.readouterr().out == "WARNING: status poll: RuntimeError: boom\n"
    assert checked == [1]  # the hard-stop check still ran
    assert len(cast(tuple[str, ...], root.tk.call("after", "info"))) == 1  # scheduled again
    io.close_window(root)


def test_a_temp_drive_nearly_full_at_launch_ends_the_main_loop(tmp_path, monkeypatch):
    """The first poll already finds the drive nearly full: the recording window is built whole,
    and its main loop then returns, as the launcher needs for the shutdown."""
    from ratrixcam_run_metadata import RunMetadata

    _, root = hidden_root()
    root.destroy()  # only to skip without a display
    state, status = recording_state(tmp_path)
    assert state.config is not None
    state.run_metadata = cast(RunMetadata, cast(object, SimpleNamespace(status=status)))
    monkeypatch.setattr(io, "temp_drive_stop_reason", lambda _c, _r: "temp drive nearly full: the reason")
    monkeypatch.setattr(io, "save_drive_problem", lambda _c: None)
    window = io.create_recording_window(state, "#3b0a0a", state.config, None)
    assert state.hard_stop_reason is None
    timed_out = []
    _ = window.after(5000, lambda: (timed_out.append(1), window.quit()))  # cancelled by the hard stop
    window.mainloop()
    assert not timed_out
    assert state.hard_stop_reason is not None and state.abort is False


def test_the_poll_stops_the_run_only_at_the_third_low_reading_in_a_row(tmp_path, monkeypatch, capsys):
    _, root = hidden_root()
    state, status = recording_state(tmp_path)
    stops, closed = [], []
    really_close = io.close_window
    low = "temp drive nearly full: the reason"
    readings = iter([low, low, None, low, low, low])
    monkeypatch.setattr(io, "temp_drive_stop_reason", lambda _c, _r: next(readings))
    monkeypatch.setattr(io, "stop_requested", lambda s, w: (stops.append((s, w)), True)[1])
    monkeypatch.setattr(io, "close_window", closed.append)
    assert io.TEMP_STOP_CONSECUTIVE_READINGS == 3
    counts = []
    for _ in range(5):
        io.status_update_loop(root, state, status, 60_000)
        counts.append(state.low_temp_readings)
    assert counts == [1, 2, 0, 1, 2]
    assert stops == [] and closed == [] and state.hard_stop_reason is None
    assert capsys.readouterr().out == ""
    io.status_update_loop(root, state, status, 60_000)
    assert stops == [(state, None)] and closed == [root]
    assert state.hard_stop_reason == low
    assert f"{io.STOP_BANNER}\nERROR: {low}: stopping the run\n" in capsys.readouterr().out
    really_close(root)


def test_a_nearly_full_temp_drive_aborts_the_run_under_the_dialog(tmp_path, monkeypatch, capsys):
    """The dialog is up and nobody answers: the third low reading closes it as Abort Run."""
    tk, root = hidden_root()
    state, status = recording_state(tmp_path)
    readings = []
    low = "temp drive nearly full: the reason"
    monkeypatch.setattr(io, "temp_drive_stop_reason", lambda _c, _r: (readings.append(1), low)[1])
    monkeypatch.setattr(io, "save_drive_problem", lambda _c: PROBLEM)
    dialogs, timed_out = [], []
    _ = root.after(20, lambda: dialogs.append(the_dialog(tk, root)))
    _ = root.after(50, io.status_update_loop, root, state, status, 10)
    _ = root.after(5000, lambda: (timed_out.append(1), the_dialog(tk, root).destroy()))
    assert io.stop_requested(state, root) is True
    assert not timed_out
    assert len(readings) == 3
    assert len(dialogs) == 1 and not dialogs[0].winfo_exists()
    assert state.abort is True and state.stopping is False and state.abort_replace_dialog is None
    assert state.hard_stop_reason == low
    out = capsys.readouterr().out
    assert f"{io.STOP_BANNER}\nERROR: {low}: stopping the run\n" in out
    assert "Temp drive nearly full while the Replace SSD dialog is up: aborting the run; the cleanup will move nothing\n" in out
    assert "Abort Run chosen" not in out
    io.close_window(root)


def test_a_temp_drive_with_room_leaves_the_dialog_alone(tmp_path, monkeypatch, capsys):
    tk, root = hidden_root()
    state, status = recording_state(tmp_path)
    readings, still_up = [], []

    def room(_c, _r):
        readings.append(1)
        if len(readings) == 5:
            still_up.append(the_dialog(tk, root).winfo_exists())
            _ = root.after(0, press_in_dialog, tk, root, "Continue Run")

    monkeypatch.setattr(io, "temp_drive_stop_reason", room)
    monkeypatch.setattr(io, "save_drive_problem", lambda _c: PROBLEM)
    _ = root.after(20, io.status_update_loop, root, state, status, 10)
    assert io.stop_requested(state, root) is False
    assert still_up == [1]
    assert state.abort is False and state.hard_stop_reason is None and state.abort_replace_dialog is None
    out = capsys.readouterr().out
    assert io.STOP_BANNER not in out and "ERROR" not in out
    io.close_window(root)


@pytest.mark.usefixtures("no_check_pause")
def test_a_hard_stop_during_ssd_ready_ends_the_check(tmp_path, monkeypatch):
    """The third low reading comes from inside SSD Ready's own window update: the press must
    not go on to check the drive or touch the closed dialog."""
    import time

    tk, root = hidden_root()
    state, status = recording_state(tmp_path)
    state.low_temp_readings = io.TEMP_STOP_CONSECUTIVE_READINGS - 1
    checks, errors = [], []
    monkeypatch.setattr(io, "temp_drive_stop_reason", lambda _c, _r: "temp drive nearly full: the reason")
    monkeypatch.setattr(io, "save_drive_problem", lambda _c: (checks.append(1), PROBLEM)[1])
    monkeypatch.setattr(root, "report_callback_exception", lambda *e: errors.append(e))

    def press():
        _ = root.after(1, io.status_update_loop, root, state, status, 60_000)
        time.sleep(0.02)  # the poll is due when SSD Ready updates the window
        press_in_dialog(tk, root, "SSD Ready")

    _ = root.after(20, press)
    assert io.stop_requested(state, root) is True
    assert state.abort is True and state.hard_stop_reason is not None
    assert len(checks) == 1  # the stop's own check; none from the button
    assert errors == []
    io.close_window(root)


# ------------------------------------------------- the temp drive check before the launch

class Launched(Exception):
    """Raised in place of starting the camera process."""


def launch(tmp_path, monkeypatch) -> None:
    """Run the launcher's main() as far as the camera process, on make_config's one camera
    with 60-s clips."""
    import signal
    import sys

    from test_run_metadata import make_config

    config, config_path = make_config(tmp_path)
    os.rmdir(os.path.join(config.temp_path, "status"))  # the launch wants an empty temp folder

    def start(**_kwargs):
        raise Launched

    monkeypatch.setattr(sys, "argv", ["ratrixcam_IO.py", "-c", str(config_path)])
    monkeypatch.setattr(signal, "signal", lambda _s, _h: None)
    monkeypatch.setattr(io, "RunMetadata", lambda *_a, **_k: SimpleNamespace(start_terminal_log=lambda: True))
    monkeypatch.setattr(io, "Process", start)
    io.main()


def test_a_temp_drive_too_small_for_the_rig_refuses_the_launch(tmp_path, monkeypatch, capsys):
    temp_free(monkeypatch, int(RATE_PER_CAMERA * 60))  # one clip length
    with pytest.raises(SystemExit) as caught:
        launch(tmp_path, monkeypatch)
    assert caught.value.code == 1
    assert (
        f"ERROR: temp drive too small for this rig: 125.0 MB free on {tmp_path / 'temp'}, about 1 min of recording "
        "at the assumed rate; at least 375.0 MB is needed for 3 clip lengths of 60 s\n"
    ) in capsys.readouterr().out
    assert os.listdir(tmp_path / "temp") == []


def test_a_temp_drive_large_enough_is_launched_on(tmp_path, monkeypatch, capsys):
    temp_free(monkeypatch, int(RATE_PER_CAMERA * 60 * io.TEMP_STOP_CLIP_LENGTHS) + 1)
    with pytest.raises(Launched):
        launch(tmp_path, monkeypatch)
    out = capsys.readouterr().out
    assert "ERROR" not in out and "WARNING" not in out


def test_a_temp_drive_that_cannot_be_queried_is_launched_on_with_a_warning(tmp_path, monkeypatch, capsys):
    import shutil

    def unreachable(_p):
        raise OSError(2, "No such file or directory")

    monkeypatch.setattr(shutil, "disk_usage", unreachable)
    with pytest.raises(Launched):
        launch(tmp_path, monkeypatch)
    out = capsys.readouterr().out
    assert "WARNING: temp drive could not be queried, its free space is not checked: No such file or directory\n" in out
    assert "ERROR" not in out


# ------------------------------------------------- the viewer's server at launch

FAKE_SERVER = """
import socket, sys, time
port = int(sys.argv[sys.argv.index("--port") + 1])
s = socket.socket(); s.bind(("127.0.0.1", port)); s.listen()
time.sleep(60)
"""


@pytest.fixture
def fake_viewer(tmp_path, monkeypatch):
    """A stand-in for gui/serve.py that holds its port, on high test ports, with no start wait."""
    script = tmp_path / "serve.py"
    script.write_text(FAKE_SERVER)
    monkeypatch.setattr(io, "VIEWER_SCRIPT", str(script))
    monkeypatch.setattr(io, "VIEWER_PORTS", range(18760, 18763))
    monkeypatch.setattr(io, "VIEWER_START_WAIT", 0.3)
    return script


@pytest.mark.usefixtures("fake_viewer")
def test_the_viewer_starts_on_the_first_free_port(tmp_path):
    import socket

    taken = socket.socket()
    taken.bind(("127.0.0.1", 18760))
    try:
        started = io.start_viewer(str(tmp_path))
        assert started is not None
        server, address = started
        assert address == "http://127.0.0.1:18761/"
        assert server.poll() is None
        state = io.State()
        state.viewer = server
        io.stop_viewer(state)
        assert state.viewer is None and server.poll() is not None
    finally:
        taken.close()


def test_a_missing_viewer_script_is_a_warning_not_a_stop(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(io, "VIEWER_SCRIPT", str(tmp_path / "absent.py"))
    assert io.start_viewer(str(tmp_path)) is None
    assert "WARNING: viewer not started" in capsys.readouterr().out


@pytest.mark.usefixtures("fake_viewer")
def test_no_free_port_is_a_warning_not_a_stop(tmp_path, capsys):
    import socket

    held = []
    try:
        for port in (18760, 18761, 18762):
            s = socket.socket()
            s.bind(("127.0.0.1", port))
            held.append(s)
        assert io.start_viewer(str(tmp_path)) is None
        assert "WARNING: viewer not started: no free port in 18760-18762" in capsys.readouterr().out
    finally:
        for s in held:
            s.close()


def test_a_second_ctrl_c_sets_both_events_before_the_forced_exit(monkeypatch):
    order = []

    class Event:
        def __init__(self, name: str):
            self.name: str = name

        def set(self):
            order.append(self.name)

    exits = []
    monkeypatch.setattr(os, "_exit", lambda code: exits.append(code))  # the launcher's os is this same module
    state = io.State()
    io.forced_exit(state, as_event(Event("stop")), as_event(Event("abort")))(2, None)
    assert order == ["abort", "stop"]  # the servers wind down and leave their clips in temp
    assert exits == [130]
