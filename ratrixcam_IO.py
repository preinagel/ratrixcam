import argparse
import datetime as dt
import multiprocessing
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import tkinter as tk
import tkinter.font as font
from collections.abc import Callable
from multiprocessing import Process
from typing import Literal, cast
from multiprocessing.synchronize import Event
from tkinter import messagebox
from types import FrameType

import ratrixcam_multi
from ratrixcam_control import Control, Phase, start_control
from ratrixcam_run_metadata import RunMetadata, save_drive_problem
from ratrixcam_server import TRANSFER_PAUSE, TRANSFER_RETRY_WINDOW
from ratrixcam_status import StatusWriter
from ratrixcam_utils import (
    Calibration,
    Config,
    calibration_mismatches,
    calibration_path,
    ensure_dir_exists,
    load_calibration,
    load_settings,
    not_writable,
    read_camera_inventory,
    seconds_until_full,
    temp_is_clear,
    usb_ids_unread,
    write_rate,
)


class State:
    def __init__(self):
        self.camera_process: Process | None = None
        self.current_window: tk.Tk | None = None
        self.run_metadata: RunMetadata | None = None
        self.config: Config | None = None
        self.abort: bool = False  # the run ends without a usable save drive: the cleanup leaves temp untouched
        self.stopping: bool = False  # a stop request is being handled (the Replace SSD dialog may be up)
        self.viewer: subprocess.Popen[bytes] | None = None  # the viewer's server, gui/serve.py, for the run
        # why the run stopped itself (temp drive nearly full); None otherwise
        self.hard_stop_reason: str | None = None
        # Stop from the viewer page; None when it is not available
        self.control: Control | None = None
        self.viewer_address: str | None = None
        # who asked for the stop being handled, and so where its questions are
        # asked: this program's window or the viewer page; None otherwise
        self.stop_owner: Literal["window", "page"] | None = None


def set_phase(state: State, phase: Phase, text: str = "") -> None:
    """Tell the viewer page, where it can stop the run, what the launcher is doing."""
    if state.control is not None:
        state.control.set_phase(phase, text)


def cameras_are_distinct(config: Config) -> bool:
    """False, with a message, if two cameras share a subject ID and view (they would write
    identical file names) or share a display position."""
    ok = True
    seen_names: dict[tuple[str, str], int] = {}
    seen_positions: dict[str, int] = {}
    for idx, camera in enumerate(config.cameras, start=1):
        key = (camera.subjID, camera.view)
        if key in seen_names:
            print(f"ERROR: cameras {seen_names[key]} and {idx} both have subjID {camera.subjID!r} and view {camera.view!r}")
            ok = False
        _ = seen_names.setdefault(key, idx)
        if camera.position in seen_positions:
            print(f"ERROR: cameras {seen_positions[camera.position]} and {idx} both have position {camera.position!r}")
            ok = False
        _ = seen_positions.setdefault(camera.position, idx)
    return ok


def calibration_cameras_present(calibration: Calibration) -> bool:
    """False, with messages, if a camera the calibration was made with is not the one on its
    port now. A calibration that records no camera identities, or an inventory that cannot
    be read, gives a warning and no refusal."""
    if not any(entry.records_identity() for entry in calibration.cameras):
        print(
            "WARNING: the calibration file records no camera identities (made before the check, or "
            + "without the system's USB report); recalibrate to enable the check"
        )
        return True
    inventory = read_camera_inventory()
    if inventory is None:
        print("WARNING: the camera inventory could not be read; the calibration's camera identities are not checked")
        return True
    if any(usb_ids_unread(camera) for camera in inventory):
        print("WARNING: the USB report could not be read; the calibration's camera identities are not checked")
        return True
    mismatches = calibration_mismatches(calibration, inventory)
    for message in mismatches:
        print(f"ERROR: {message}")
    if mismatches:
        print(
            "ERROR: the camera on that port is not the one calibrated; recalibrate (ratrixcam_calibrate.py) "
            + "or restore the camera, then launch again"
        )
    return not mismatches


def run_without_handlers(
    config: Config, stop_event: Event, abort_event: Event, calibration: Calibration | None = None, solo_measure: bool = True
):
    _ = signal.signal(signal.SIGINT, signal.SIG_IGN)
    _ = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ratrixcam_multi.run(config, stop_event, abort_event, calibration, solo_measure=solo_measure)


def time_left_text(seconds: float) -> str:
    """'~N min' under two hours, '~N.N h' otherwise. The two-hour switch is arbitrary; any
    similar value would do."""
    if seconds < 7200:
        return f"~{seconds / 60:.0f} min"
    return f"~{seconds / 3600:.1f} h"


# The run is stopped when the temp drive has less than this many clip lengths
# (time_slice) of recording left at the current write rate: the cameras cannot
# go on once it is full, and the clips being written need room to be closed.
TEMP_STOP_CLIP_LENGTHS = 3


def temp_drive_stop_reason(config: Config, rate: float | None) -> str | None:
    """Why the run must stop now, when the temp drive has less than
    TEMP_STOP_CLIP_LENGTHS clip lengths of recording left at this write rate
    (None: the assumed rate for this rig's camera count); None while there is
    room, or when the drive cannot be queried."""
    try:
        free = shutil.disk_usage(config.temp_path).free
    except OSError:
        return None
    seconds = seconds_until_full(free, rate if rate is not None else write_rate(len(config.cameras)))
    if seconds >= TEMP_STOP_CLIP_LENGTHS * config.time_slice:
        return None
    room = f"{free / 1e9:.1f} GB" if free >= 1e9 else f"{free / 1e6:.1f} MB"
    return f"temp drive nearly full: {room} free, {time_left_text(seconds)} of recording left"


def status_update_loop(window: tk.Tk, state: State, status: StatusWriter, interval_ms: int) -> None:
    """Every preview_interval: write the status file the viewer reads, with the drive checks
    and the one-line terminal notices of the save drive's transitions that come with it. A
    temp drive that is nearly full stops the run from here: the window is closed, which ends
    the main loop, and the poll is not scheduled again. A stop asked for on the viewer page is
    handled from here too, as a press of the Stop button would be; the call lasts until it is
    settled."""
    if state.control is not None:
        state.control.loop_passed()
    cameras_alive = state.camera_process is not None and state.camera_process.is_alive()
    status.write(cameras_alive=cameras_alive)
    if cameras_alive and not state.stopping and state.hard_stop_reason is None and state.config is not None:
        reason = temp_drive_stop_reason(state.config, status.rate)
        if reason is not None:
            state.hard_stop_reason = reason
            print(STOP_BANNER)
            print(f"ERROR: {reason}: stopping the run")
            status.recording = False
            status.write(
                cameras_alive=True,
                state="stopping",
                message="Temp drive nearly full: the run is being stopped",
                force=True,
            )
            # no window, so no Replace SSD dialog: a full temp drive cannot wait
            # for a human, and a failed save drive check aborts the run
            _ = stop_requested(state, None)
            close_window(window)
            return
    if state.control is not None and state.control.take_stop():
        try:
            if stop_recording(state, window, "page"):
                return
        except Exception as e:
            # the poll must go on whatever happens here: it carries the status
            # file and the hard stop
            print(f"ERROR: the stop from the viewer page failed: {e}; recording goes on")
            set_phase(state, "recording")
    _ = window.after(interval_ms, status_update_loop, window, state, status, interval_ms)


VIEWER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui", "serve.py")
VIEWER_PORTS = range(8000, 8010)  # the first free one is used
VIEWER_START_WAIT = 3.0  # seconds to wait for the server to answer on its port


def start_viewer(temp_path: str) -> tuple[subprocess.Popen[bytes], str] | None:
    """Start the viewer's read-only server on the first free port of VIEWER_PORTS and return
    (process, address). None, with a WARNING, when it cannot start: the run goes on without
    the viewer. The server runs in its own session, so a Ctrl-C in the terminal does not
    reach it; the shutdown ends it after the temp folder is gone."""
    if not os.path.isfile(VIEWER_SCRIPT):
        print(f"WARNING: viewer not started: {VIEWER_SCRIPT} not found")
        return None
    for port in VIEWER_PORTS:
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", port))
        except OSError:
            continue  # in use
        try:
            # its output is discarded: it inherits the terminal log's pipe otherwise, and the log
            # could not close until the server ended; the address is printed by the caller
            server = subprocess.Popen(
                [sys.executable, VIEWER_SCRIPT, temp_path, "--port", str(port)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as e:
            print(f"WARNING: viewer not started: {e.strerror or e}")
            return None
        deadline = time.monotonic() + VIEWER_START_WAIT
        while server.poll() is None and time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                return server, f"http://127.0.0.1:{port}/"  # it answers: it is serving
            except OSError:
                time.sleep(0.1)
        if server.poll() is None:
            server.terminate()
            print(f"WARNING: viewer not started: the server did not answer on port {port}")
            return None
    print(f"WARNING: viewer not started: no free port in {VIEWER_PORTS.start}-{VIEWER_PORTS.stop - 1}")
    return None


def forced_exit(state: State, stop_event: Event, abort_event: Event) -> Callable[[int, FrameType | None], None]:
    """The handler for a second Ctrl-C: end the process at once, as the default action would,
    but first set the abort and stop events, so that the camera servers, which ignore the
    terminal's signal, wind down on their own instead of recording on with no launcher, and
    take the viewer's server with it, since it runs in its own session and would outlive
    the launcher otherwise."""

    def handler(_sig: int, _frame: FrameType | None) -> None:
        abort_event.set()
        stop_event.set()
        stop_viewer(state)
        os._exit(130)

    return handler


def stop_viewer(state: State) -> None:
    """End the viewer's server, at the very end of the shutdown."""
    if state.viewer is None:
        return
    state.viewer.terminate()
    try:
        _ = state.viewer.wait(timeout=5)
    except subprocess.TimeoutExpired:
        state.viewer.kill()
    state.viewer = None


def stop_control(state: State) -> None:
    """End the control server, just before the viewer's."""
    if state.control is not None:
        state.control.stop()
        state.control = None


REPLACE_SSD_CHOICES = {"SSD Ready": "ready", "Abort Run": "abort", "Continue Run": "continue"}
STOP_BANNER = "=" * 72  # printed before the stop click's lines, so they can be found in the log


CHECK_PAUSE = 0.7  # seconds the dialog shows "Checking the drive..." so that a press is seen to do something


def stop_requested(state: State, window: tk.Tk | None) -> bool:
    """Every way a running recording is stopped comes through here: the stop button and the
    window's close box (window given: the Replace SSD dialog can be shown), the viewer page
    (window given and state.stop_owner "page": the page asks in place of the dialog), Ctrl-C
    and SIGTERM (no window: no dialog). The save drive is checked; a drive that passes means
    the shutdown proceeds. One that fails means the dialog, where given, decides between
    SSD Ready, Abort Run and Continue Run; without a dialog the run is aborted. Returns
    True when the shutdown is to proceed, with state.abort saying how, False when the
    operator chose to go on recording. A second request from the window while one is being
    handled is ignored (the dialog's grab does not stop the close box); a signal arriving
    then counts as Abort."""
    if state.stopping:
        if window is not None:
            return False
        print("Signal received while the Replace SSD dialog is up: aborting the run; the cleanup will move nothing")
        state.abort = True
        return True
    config = state.config
    if config is None:
        return True
    state.stopping = True
    set_phase(state, "checking", "Checking the save drive")
    try:
        problem = save_drive_problem(config)
        if problem is None:
            print("Stop requested, save drive check passed: shutting down")
            return True
        if window is None:
            print(f"Save drive check failed ({problem}): aborting the run; the cleanup will move nothing")
            state.abort = True
            return True
        print(f"Stop requested, save drive check failed: {problem}")
        # SSD Ready re-runs the check inside the dialog, never the cached result; the
        # dialog returns 'ready' only once a check has passed
        rate = state.run_metadata.status.rate if state.run_metadata is not None else None
        if state.stop_owner == "page" and state.control is not None:
            choice = ask_replace_ssd(state, state.control, window, problem, lambda: save_drive_problem(config), config, rate)
        else:
            set_phase(state, "question")  # asked in the window: the page only says so
            choice = replace_ssd_dialog(window, problem, lambda: save_drive_problem(config), config, rate)
        if choice == "continue":
            print("Continue Run chosen: recording goes on")
            return False
        if choice == "abort":
            print("Abort Run chosen: the run ends; the cleanup will move nothing")
            state.abort = True
            return True
        print("Stop requested, save drive check passed: shutting down")
        return True
    finally:
        state.stopping = False


def temp_time_left_text(config: Config, rate: float | None = None) -> str:
    """How long the cameras can go on before the temp drive is full, at the given write rate
    (the status writer's), else at the assumed rate for this rig's camera count; 'unknown'
    if the drive cannot be queried."""
    try:
        free = shutil.disk_usage(config.temp_path).free
    except OSError:
        return "unknown"
    return time_left_text(seconds_until_full(free, rate if rate is not None else write_rate(len(config.cameras))))


def replace_ssd_text(problem: str, config: Config, rate: float | None = None, meanwhile: str = "while this window is up") -> str:
    """The body of the Replace SSD dialog for this problem, and of the same question on the
    viewer page, which words `meanwhile` its own way."""
    return (
        f"{problem}\n\n"
        f"This drive cannot take the files waiting in the temp folder. Recording continues {meanwhile}.\n"
        "Eject it and mount a drive with enough space at the same path, then press SSD Ready.\n"
        "Abort Run ends the run with every file left in the temp folder.\n"
        f"Continue Run returns to recording; the temp drive has room for {temp_time_left_text(config, rate)} more."
    )


def replace_ssd_dialog(
    window: tk.Tk, problem: str, check: Callable[[], str | None], config: Config, rate: float | None = None
) -> str:
    """Block on a small window telling the operator what is wrong with the save drive, with
    three buttons; returns 'ready' once a check has passed, else 'abort' or 'continue'. SSD
    Ready runs the check again from inside the window: the buttons go dead, "Checking the
    drive..." shows for a moment, and on failure the window stays where it is with the new
    result and a count of the checks made, so a press is never mistaken for nothing. No
    timeout: the window stays until a button is pressed. Its close box counts as Continue
    Run, the choice that changes nothing. A message box cannot carry three custom buttons,
    hence a Toplevel."""
    dialog = tk.Toplevel(window)
    dialog.title("Replace SSD")
    dialog.transient(window)
    dialog.resizable(False, False)
    choice = {"value": "continue"}
    checks = {"count": 0}

    def choose(value: str):
        choice["value"] = value
        dialog.destroy()

    dialog.protocol("WM_DELETE_WINDOW", lambda: choose("continue"))
    message = tk.Label(dialog, text=replace_ssd_text(problem, config, rate), justify="left", wraplength=520, padx=16, pady=12)
    message.pack()
    status = tk.Label(dialog, text="", justify="left", wraplength=520, padx=16, fg="#a00000")
    status.pack()
    row = tk.Frame(dialog)
    row.pack(pady=(0, 12))
    buttons: list[tk.Button] = []

    def ready():
        checks["count"] += 1
        for button in buttons:
            _ = button.config(state="disabled")
        dialog.protocol("WM_DELETE_WINDOW", lambda: None)  # inert while the check runs: the update below services the close box too
        _ = status.config(text="Checking the drive...")
        dialog.update()
        time.sleep(CHECK_PAUSE)
        found = check()
        if found is None:
            choose("ready")
            return
        print(f"SSD Ready pressed, save drive check failed again: {found}")
        _ = message.config(text=replace_ssd_text(found, config, rate))
        _ = status.config(text=f"Checked {checks['count']} time(s), last at {dt.datetime.now():%H:%M:%S}: still {found}")
        dialog.protocol("WM_DELETE_WINDOW", lambda: choose("continue"))
        for button in buttons:
            _ = button.config(state="normal")

    actions = {"ready": ready, "abort": lambda: choose("abort"), "continue": lambda: choose("continue")}
    for text, value in REPLACE_SSD_CHOICES.items():
        button = tk.Button(row, text=text, width=14, command=actions[value])
        button.pack(side="left", padx=8)
        buttons.append(button)
    # KNOWN: taken before the window is mapped. Fine on macOS, the only target; X11 would
    # want wait_visibility() first, which the tests' withdrawn windows could never satisfy
    dialog.grab_set()
    window.wait_window(dialog)
    return choice["value"]


def page_tick(state: State, window: tk.Tk) -> None:
    """One turn of a wait for the viewer page: the window stays alive and the status file is
    written, as the poll would, which waits for this stop to be settled."""
    window.update()
    if state.control is not None:
        state.control.loop_passed()
    if state.run_metadata is not None:
        cameras_alive = state.camera_process is not None and state.camera_process.is_alive()
        state.run_metadata.status.write(cameras_alive=cameras_alive)


def await_page_answer(state: State, control: Control, window: tk.Tk) -> str:
    """Block until the open question has its answer from the page. No timeout: a page that is
    closed answers nothing, recording goes on, and any page opened later shows the question."""
    while True:
        answer = control.take_answer()
        if answer is not None:
            return answer
        page_tick(state, window)
        time.sleep(0.1)


def say_question_is_on_page(state: State) -> None:
    print(f"Waiting for an answer on the viewer page: {state.viewer_address}  (Ctrl-C here ends the run without it)")


def ask_replace_ssd(
    state: State, control: Control, window: tk.Tk, problem: str, check: Callable[[], str | None], config: Config, rate: float | None = None
) -> str:
    """replace_ssd_dialog's counterpart on the viewer page, for a stop that came from there:
    the same text and choices, SSD Ready checking again in place, and the same results. The
    status file's message carries the problem while the question is open."""

    def announce(found: str) -> None:
        if state.run_metadata is not None:
            message = f"Stop requested, save drive check failed: {found}. Recording goes on until this is answered on the viewer page"
            state.run_metadata.status.write(cameras_alive=True, message=message, force=True)

    def text(found: str) -> str:
        return replace_ssd_text(found, config, rate, meanwhile="until you answer")

    control.ask("replace_ssd", text(problem), tuple((value, label) for label, value in REPLACE_SSD_CHOICES.items()))
    announce(problem)
    say_question_is_on_page(state)
    checks = 0
    while True:
        answer = await_page_answer(state, control, window)
        if answer != "ready":
            break
        checks += 1
        control.start_check()
        _ = wait_until(lambda: False, CHECK_PAUSE, lambda: page_tick(state, window))
        found = check()
        if found is None:
            break
        print(f"SSD Ready pressed, save drive check failed again: {found}")
        control.restate(text(found), f"Checked {checks} time(s), last at {dt.datetime.now():%H:%M:%S}: still {found}")
        announce(found)
    if state.run_metadata is not None:
        state.run_metadata.status.write(cameras_alive=True, message="", force=True)
    return answer


def cameras_off_confirmed(state: State, window: tk.Tk) -> bool:
    """The 'are you sure' of a stop with no cameras running, asked where the stop came from."""
    if state.stop_owner == "page" and state.control is not None:
        state.control.ask("cameras_off", "Cameras appear to be off already. Are you sure?", (("yes", "Yes"), ("no", "No")))
        say_question_is_on_page(state)
        return await_page_answer(state, state.control, window) == "yes"
    set_phase(state, "question")
    return messagebox.askquestion("Cameras appear to be off already", "Are you sure?", icon="warning") != "no"


def stop_recording(state: State, window: tk.Tk, owner: Literal["window", "page"] = "window") -> bool:
    """The stop button, the window's close box and the viewer page's Stop. With the cameras
    running, the save drive is checked instead of asking 'are you sure' (stop_requested); with
    no cameras running, the old 'are you sure' question is all there is to ask. Returns
    whether the run stops: the window is then closed, which ends the main loop. While a stop
    from the page is being handled the window's is ignored, and the other way round."""
    previous = state.stop_owner
    if previous is not None and "page" in (owner, previous):
        if owner == "window":
            print("A stop from the viewer page is being handled: answer it there, or press Ctrl-C here to end the run")
        return False
    state.stop_owner = owner
    try:
        cameras_running = state.camera_process is not None and state.camera_process.is_alive()
        if owner == "page" or (cameras_running and not state.stopping):
            print(STOP_BANNER)
        if owner == "page":
            print("Stop pressed on the viewer page")
        if not cameras_running:
            proceed = cameras_off_confirmed(state, window)
        else:
            proceed = stop_requested(state, window)
    finally:
        state.stop_owner = previous
    if proceed:
        close_window(window)
    elif previous is None:
        set_phase(state, "recording")
    return proceed


def create_recording_window(state: State, bgcolor: str, config: Config, viewer_address: str | None) -> tk.Tk:
    """The small window that owns the run: it says the cameras are running, where the viewer
    is, and carries the Stop button. The stills and the accounting are the viewer's; the
    status file it reads is written from this window's poll."""
    window = tk.Tk()
    _ = window.configure(background=bgcolor)
    window.title("ratrixcam")
    window.resizable(False, False)
    text_font = font.Font(family="Helvetica", size=14)
    button_font = font.Font(family="Helvetica", size=15)

    tk.Label(window, text="ratrixcam running", bg=bgcolor, fg="#ffffff", font=text_font).pack(padx=32, pady=(20, 4))
    tk.Label(
        window,
        text=f"Viewer: {viewer_address}" if viewer_address else "Viewer not started; see the terminal",
        bg=bgcolor,
        fg="#ffffff",
        font=text_font,
    ).pack(padx=32, pady=(0, 16))
    if state.run_metadata is not None:
        # the first poll runs once the main loop does: a hard stop closes the
        # window, which must be complete by then
        _ = window.after(0, status_update_loop, window, state, state.run_metadata.status, int(config.preview_interval * 1000))

    def stop_pressed() -> None:
        _ = stop_recording(state, window)

    window.protocol("WM_DELETE_WINDOW", stop_pressed)  # the close box takes the same path as the button

    tk.Button(
        window,
        text="Stop Recording",
        bg="red",
        fg="black",
        bd=0,
        height=3,
        width=19,
        font=button_font,
        command=stop_pressed,
    ).pack(padx=32, pady=(0, 20))

    # on top, so that a full-screen viewer does not hide the Stop button
    _ = window.attributes("-topmost", True)  # pyright: ignore[reportUnknownMemberType]  # untyped in the stubs
    if sys.platform == "darwin":
        window.lift()  # pyright: ignore[reportUnknownMemberType]  # untyped in the stubs

    return window


class StoppingWindow:
    """A small window shown while the run stops, in place of the recording window: it names
    the phase and counts the seconds. It is serviced from the wait loops below, so it never
    freezes. Without a display it does nothing and the terminal lines carry the story."""

    def __init__(self, title: str):
        self.started: float = time.monotonic()
        self.root: tk.Tk | None = None
        self.label: tk.Label | None = None
        try:
            self.root = tk.Tk()
            self.root.title(title)
            self.root.geometry("+600+400")
            self.root.protocol("WM_DELETE_WINDOW", lambda: None)  # closing it would stop nothing
            self.label = tk.Label(self.root, text="", justify="left", padx=24, pady=18, font=("Helvetica", 14))
            self.label.pack()
            self.root.update()
        except tk.TclError:
            self.root = None

    def show(self, text: str) -> None:
        """Refresh the window with this text and the time elapsed since the stop began."""
        if self.root is None or self.label is None:
            return
        minutes, seconds = divmod(int(time.monotonic() - self.started), 60)
        try:
            _ = self.label.config(text=f"{text}\n\nElapsed {minutes}:{seconds:02d}")
            self.root.update()
        except tk.TclError:
            self.root = None

    def close(self) -> None:
        if self.root is not None:
            try:
                self.root.destroy()
            except tk.TclError:
                pass
            self.root = None


def wait_until(done: Callable[[], bool], timeout: float, tick: Callable[[], None], interval: float = 0.1) -> bool:
    """Call tick() every interval seconds until done() is true or timeout seconds have passed;
    True if done() came true. The tick keeps a window alive during a long wait."""
    deadline = time.monotonic() + timeout
    while not done():
        if time.monotonic() >= deadline:
            return False
        tick()
        time.sleep(interval)
    return True


def close_window(window: tk.Tk) -> None:
    """Destroy the recording window after cancelling its pending timers (the stills, clock
    and drive-poll loops reschedule themselves with after). Left pending, they fire later
    from the stopping window's refreshes when the old event loop is still on the stack, as
    on a Ctrl-C during the Replace SSD dialog, and each prints an 'invalid command name'
    complaint into the log."""
    try:
        timers = cast(tuple[str, ...], window.tk.call("after", "info"))  # Tk returns untyped
        for timer in timers:
            window.after_cancel(timer)
    except tk.TclError:
        pass
    window.destroy()


def graceful_shutdown(state: State, stop_event: Event, abort_event: Event):
    _ = signal.signal(signal.SIGINT, forced_exit(state, stop_event, abort_event))
    _ = signal.signal(signal.SIGTERM, signal.SIG_DFL)

    if state.current_window is not None:
        print("ratrixcam IO: closing GUI window")
        close_window(state.current_window)
        state.current_window = None

    camera_process = state.camera_process
    if camera_process is None:
        print("No camera process to stop")
        if state.run_metadata is not None and state.run_metadata.terminal_log is not None:
            state.run_metadata.terminal_log.stop()
        stop_control(state)
        stop_viewer(state)
        return

    verb = "Aborting the run" if state.abort else "Stopping the run"
    stopping = StoppingWindow(f"ratrixcam: {verb.lower()}")
    print("ratrixcam IO: attempting graceful shutdown...")
    if state.abort:
        abort_event.set()  # before the stop, so a server reaching its shutdown sees the abort at once
    stop_event.set()
    status = state.run_metadata.status if state.run_metadata is not None else None
    cause = "Temp drive nearly full.\n" if state.hard_stop_reason is not None else ""

    def begin_phase(name: Phase, text: str, cameras_alive: bool) -> None:
        """Give the viewer page the stopping window's text, on one line. Once per phase and not
        in the tick, which goes on after the collection has written its final message."""
        message = " ".join((cause + text).split())
        set_phase(state, name, message)
        if status is not None:
            status.write(cameras_alive=cameras_alive, state="aborted" if state.abort else "stopping", message=message, force=True)

    def tick(text: str, cameras_alive: bool) -> None:
        stopping.show(cause + text)
        if state.control is not None:
            state.control.loop_passed()
        if status is not None:
            status.write(cameras_alive=cameras_alive)  # at most once per preview interval

    timeout = 600  # seconds for the supervisor and its cameras to finish or give up their transfers (a
                   # transfer retries for TRANSFER_RETRY_WINDOW on a failing drive) before they are killed.
                   # If on-the-fly transcoding is revived, allow about half the slice duration on top.
    print("Waiting for the camera supervisor and its cameras to terminate...")
    phase = (
        f"{verb}.\nStopping the cameras; their pending transfers are being stopped."
        if state.abort
        else f"{verb}.\nStopping the cameras and waiting for the clips in transfer to finish or give up\n"
        + f"(up to {time_left_text(TRANSFER_RETRY_WINDOW + TRANSFER_PAUSE)})."
    )
    begin_phase("stopping", phase, True)
    if not wait_until(lambda: not camera_process.is_alive(), timeout, lambda: tick(phase, camera_process.is_alive())):
        print("ratrixcam IO: timed out waiting for child processes to terminate, killing")
        camera_process.kill()
    print("ratrixcam IO: shutdown complete")

    # cameras are down: gather the run's artifacts (terminal log, stills, loose temp files),
    # or on an abort leave temp as it is. The collection runs on a thread so that the
    # window can be serviced meanwhile; it can take minutes when clips are re-requested
    run_metadata = state.run_metadata
    if run_metadata is not None:
        phase = "Cameras stopped.\n" + (
            "Leaving the temp folder as it is and closing the log."
            if state.abort
            else "Moving the run's files to the save drive; the terminal shows the details."
        )
        begin_phase("collecting", phase, False)
        if state.control is not None:
            state.control.remove_file()  # before the loose files of temp are gathered
        failure: list[Exception] = []

        def collect():
            try:
                run_metadata.collect_at_shutdown(abort=state.abort)
            except Exception as e:
                failure.append(e)

        worker = threading.Thread(target=collect)
        worker.start()
        _ = wait_until(lambda: not worker.is_alive(), float("inf"), lambda: tick(phase, False))
        if failure:
            print(f"WARNING: run metadata collection failed: {failure[0]}")

    stopping.close()
    set_phase(state, "ended")
    stop_control(state)
    stop_viewer(state)  # after the temp folder is gone: the viewer has shown the run-ended screen by now
    sys.exit(0)


def launch_parser() -> argparse.ArgumentParser:
    """The launcher's command line."""
    parser = argparse.ArgumentParser(description="ratrixcam", add_help=False)
    _ = parser.add_argument("-c", "--config", type=str, required=True)
    _ = parser.add_argument(
        "-k", "--calibration", type=str, default=None,
        help="the cameras' frame-rate calibration file, written by ratrixcam_calibrate.py; by default the one beside the config",
    )
    _ = parser.add_argument(
        "--no_solo_measure", action="store_true",
        help="launch without measuring each camera alone first; the rate each camera reports is then measured while the others stream",
    )
    return parser


# END FUNCTION DEFS
# ------------------------------------------------------------------------
def main():
    stop_event = multiprocessing.Event()
    abort_event = multiprocessing.Event()  # set before stop_event on an abort; the camera servers read it at their shutdown
    state = State()  # exists before any handler that uses it is installed

    def stop_from_signal():
        """Ctrl-C and SIGTERM: the same stop as the button, with no dialog. With the cameras
        running the save drive is checked and a failure aborts the run; with no cameras
        running there is nothing to check."""
        cameras_running = state.camera_process is not None and state.camera_process.is_alive()
        if not cameras_running or stop_requested(state, None):
            graceful_shutdown(state, stop_event, abort_event)

    def int_handler(_sig: int, _frame: FrameType | None):
        print(STOP_BANNER)
        print(
            "Received signal to terminate, shutting down gracefully.\nTo force exit, press Ctrl+C again; "
            + "once the cameras have stopped, the collection finishes before the program exits."
        )
        _ = signal.signal(signal.SIGINT, forced_exit(state, stop_event, abort_event))
        stop_from_signal()

    def term_handler(_sig: int, _frame: FrameType | None):
        print(STOP_BANNER)
        print("Received SIGTERM, shutting down gracefully.")
        stop_from_signal()

    _ = signal.signal(signal.SIGINT, int_handler)
    _ = signal.signal(signal.SIGTERM, term_handler)

    args = vars(launch_parser().parse_args())
    config_path: str = args["config"]  # pyright: ignore[reportAny]  # argparse hands back Any
    calibration_file: str = args["calibration"] or calibration_path(config_path)
    solo_measure: bool = not args["no_solo_measure"]

    if not os.path.isfile(config_path):
        print(f"ERROR: config file not found: {config_path}")
        return

    config = load_settings(config_path)
    if config is None:
        return
    state.config = config
    # the calibration is optional, a bad one is not: a camera without an entry is measured
    # at launch, and a file that fails its checks stops the launch like a bad config
    calibration: Calibration | None = None
    if os.path.isfile(calibration_file):
        calibration = load_calibration(calibration_file)
        if calibration is None:
            return
        print(f"Calibration of {calibration.calibrated} loaded from {os.path.basename(calibration_file)}")
        if not calibration_cameras_present(calibration):
            return
    else:
        print(f"No calibration file at {calibration_file}: each camera's frame rate is measured at launch instead")
    if not cameras_are_distinct(config):
        return
    if not temp_is_clear(config.temp_path):
        print(f"ERROR: temp folder is not empty: {config.temp_path}")
        print("       it holds leftovers of an earlier run; rename it (for example temp_<date>) and relaunch")
        sys.exit(1)
    # the save folder must already exist: creating it here would put a folder of the drive's
    # name on the system disk whenever the drive is not mounted. Checked before the terminal
    # log starts, so a launch refused here leaves nothing in temp
    if not os.path.isdir(config.save_path):
        print(f"ERROR: Save drive folder not found: {config.save_path}")
        return
    reason = not_writable(config.save_path)
    if reason is not None:
        print(f"ERROR: Save drive folder is not writable: {reason}")
        return
    if not ensure_dir_exists(config.temp_path):
        print("ERROR: temp folder unavailable")
        sys.exit(1)

    # from here on, everything printed by this process and the camera processes it spawns
    # also goes to a log file in the temp folder; it moves to the output drive at shutdown
    state.run_metadata = RunMetadata(config, config_path, calibration_path=calibration_file if calibration is not None else None)
    if not state.run_metadata.start_terminal_log():
        sys.exit(1)

    bgcolor = "#3b0a0a"

    state.camera_process = Process(target=run_without_handlers, args=(config, stop_event, abort_event, calibration, solo_measure))
    state.camera_process.start()
    state.run_metadata.record_start()

    address: str | None = None
    viewer = start_viewer(config.temp_path)
    if viewer is not None:
        state.viewer, address = viewer
        print(f"Viewer: {address}")
        state.viewer_address = address
        # before the browser opens, so that the page finds the control file
        state.control = start_control(config.temp_path, state.run_metadata.run_id, address)
        _ = webbrowser.open(address)

    state.current_window = create_recording_window(state, bgcolor, config, address)

    _ = signal.signal(signal.SIGINT, int_handler)
    _ = signal.signal(signal.SIGTERM, term_handler)

    state.current_window.mainloop()
    state.current_window = None
    graceful_shutdown(state, stop_event, abort_event)


if __name__ == "__main__":
    main()
