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
from typing import cast
from multiprocessing.synchronize import Event
from tkinter import messagebox
from types import FrameType

import ratrixcam_multi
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
        self.low_temp_readings: int = 0  # consecutive polls that found the temp drive nearly full
        # closes the Replace SSD dialog as its Abort Run button does; None while no dialog is up
        self.abort_replace_dialog: Callable[[], None] | None = None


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


def calibration_cameras_present(calibration: Calibration, n_cameras: int | None = None) -> bool:
    """False, with messages, if a camera the calibration was made with is not the one on its
    port now. Entries beyond n_cameras, the number of cameras in the config, are not checked.
    A calibration that records no camera identities, or an inventory that cannot be read or
    comes back empty, gives a warning and no refusal."""
    if not any(entry.records_identity() for entry in calibration.cameras):
        print(
            "WARNING: the calibration file records no camera identities (made before the check, or "
            + "without the system's USB report); recalibrate to enable the check"
        )
        return True
    inventory = read_camera_inventory()
    if not inventory:  # None, or a camera report that came back empty
        print("WARNING: the camera inventory could not be read; the calibration's camera identities are not checked")
        return True
    if any(usb_ids_unread(camera) for camera in inventory):
        print("WARNING: the USB report could not be read; the calibration's camera identities are not checked")
        return True
    mismatches = calibration_mismatches(calibration, inventory, n_cameras)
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
# The run is stopped only when this many polls in a row found the temp drive
# nearly full, so that one odd free-space reading does not end a run.
TEMP_STOP_CONSECUTIVE_READINGS = 3


def size_text(size: float) -> str:
    """A number of bytes as 'N.N GB', or 'N.N MB' under one GB."""
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"


def temp_drive_large_enough(config: Config) -> bool:
    """The check before the launch: False, with a message, if the temp drive has less than
    TEMP_STOP_CLIP_LENGTHS clip lengths of recording left at the assumed rate for this rig's
    camera count, where the run would be stopped soon after its start. A drive that cannot
    be queried gives a warning and no refusal."""
    try:
        free = shutil.disk_usage(config.temp_path).free
    except OSError as e:
        print(f"WARNING: temp drive could not be queried, its free space is not checked: {e.strerror or e}")
        return True
    rate = write_rate(len(config.cameras))
    needed = TEMP_STOP_CLIP_LENGTHS * config.time_slice * rate
    if free >= needed:
        return True
    print(
        f"ERROR: temp drive too small for this rig: {size_text(free)} free on {config.temp_path}, "
        + f"about {seconds_until_full(free, rate) / 60:.0f} min of recording at the assumed rate; "
        + f"at least {size_text(needed)} is needed for {TEMP_STOP_CLIP_LENGTHS} clip lengths of {config.time_slice} s"
    )
    return False


def temp_drive_stop_reason(config: Config, rate: float | None) -> str | None:
    """Why the run must stop now, when the temp drive has less than
    TEMP_STOP_CLIP_LENGTHS clip lengths of recording left at this write rate
    (None, or a rate of 0 or less: the assumed rate for this rig's camera
    count); None while there is room, or when the drive cannot be queried."""
    try:
        free = shutil.disk_usage(config.temp_path).free
    except OSError:
        return None
    seconds = seconds_until_full(free, rate if rate is not None and rate > 0 else write_rate(len(config.cameras)))
    if seconds >= TEMP_STOP_CLIP_LENGTHS * config.time_slice:
        return None
    return f"temp drive nearly full: {size_text(free)} free, {time_left_text(seconds)} of recording left"


def status_update_loop(window: tk.Tk, state: State, status: StatusWriter, interval_ms: int) -> None:
    """Every preview_interval: write the status file the viewer reads, with the drive checks
    and the one-line terminal notices of the save drive's transitions that come with it. A
    temp drive found nearly full TEMP_STOP_CONSECUTIVE_READINGS times in a row stops the run
    from here: the window is closed, which ends the main loop, and the poll is not scheduled
    again. The poll also runs while the Replace SSD dialog is up, since the dialog's wait
    services this window's timers; the dialog is then closed as by its Abort Run button, and
    the stop it was holding up closes the window. An error in either part is a WARNING, and
    the poll goes on."""
    run_stopped = False
    try:
        cameras_alive = state.camera_process is not None and state.camera_process.is_alive()
        try:
            status.write(cameras_alive=cameras_alive)
        except Exception as e:
            print(f"WARNING: status poll: {type(e).__name__}: {e}")
        try:
            abort_dialog = state.abort_replace_dialog
            may_stop = not state.stopping or abort_dialog is not None
            if cameras_alive and may_stop and state.hard_stop_reason is None and state.config is not None:
                reason = temp_drive_stop_reason(state.config, status.rate)
                state.low_temp_readings = state.low_temp_readings + 1 if reason is not None else 0
                if reason is not None and state.low_temp_readings >= TEMP_STOP_CONSECUTIVE_READINGS:
                    state.hard_stop_reason = reason
                    run_stopped = True  # the run ends here, whatever the steps below do
                    try:
                        print(STOP_BANNER)
                        print(f"ERROR: {reason}: stopping the run")
                        status.recording = False
                        status.write(
                            cameras_alive=True,
                            state="stopping",
                            message="Temp drive nearly full: the run is being stopped",
                            force=True,
                        )
                        if abort_dialog is None:
                            # no window, so no Replace SSD dialog: a full temp drive
                            # cannot wait for a human, and a failed save drive check
                            # aborts the run
                            _ = stop_requested(state, None)
                    finally:
                        if abort_dialog is None:
                            close_window(window)
                        else:
                            # stop_requested, waiting for the dialog, takes this as
                            # Abort Run; its caller then closes the window
                            abort_dialog()
        except Exception as e:
            print(f"WARNING: status poll: {type(e).__name__}: {e}")
    finally:
        if not run_stopped:
            try:
                _ = window.after(interval_ms, status_update_loop, window, state, status, interval_ms)
            except tk.TclError:
                # the window is gone: a signal's shutdown ran inside this poll,
                # and its SystemExit must go on
                pass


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


REPLACE_SSD_CHOICES = {"SSD Ready": "ready", "Abort Run": "abort", "Continue Run": "continue"}
STOP_BANNER = "=" * 72  # printed before the stop click's lines, so they can be found in the log


CHECK_PAUSE = 0.7  # seconds the dialog shows "Checking the drive..." so that a press is seen to do something


def stop_requested(state: State, window: tk.Tk | None) -> bool:
    """Every way a running recording is stopped comes through here: the stop button and the
    window's close box (window given: the Replace SSD dialog can be shown), Ctrl-C and
    SIGTERM (no window: no dialog). The save drive is checked; a drive that passes means
    the shutdown proceeds. One that fails means the dialog, where given, decides between
    SSD Ready, Abort Run and Continue Run, or the status poll aborts the run through it when
    the temp drive is nearly full; without a dialog the run is aborted. Returns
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
        choice = replace_ssd_dialog(window, problem, lambda: save_drive_problem(config), config, rate, state)
        if choice == "continue":
            print("Continue Run chosen: recording goes on")
            return False
        if choice == "abort":
            if state.hard_stop_reason is not None:  # the status poll closed the dialog, not the operator
                print("Temp drive nearly full while the Replace SSD dialog is up: aborting the run; the cleanup will move nothing")
            else:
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


def replace_ssd_text(problem: str, config: Config, rate: float | None = None) -> str:
    """The body of the Replace SSD dialog for this problem."""
    return (
        f"{problem}\n\n"
        "This drive cannot take the files waiting in the temp folder. Recording continues while this window is up.\n"
        "Eject it and mount a drive with enough space at the same path, then press SSD Ready.\n"
        "Abort Run ends the run with every file left in the temp folder.\n"
        f"Continue Run returns to recording; the temp drive has room for {temp_time_left_text(config, rate)} more."
    )


def replace_ssd_dialog(
    window: tk.Tk,
    problem: str,
    check: Callable[[], str | None],
    config: Config,
    rate: float | None = None,
    state: State | None = None,
) -> str:
    """Block on a small window telling the operator what is wrong with the save drive, with
    three buttons; returns 'ready' once a check has passed, else 'abort' or 'continue'. SSD
    Ready runs the check again from inside the window: the buttons go dead, "Checking the
    drive..." shows for a moment, and on failure the window stays where it is with the new
    result and a count of the checks made, so a press is never mistaken for nothing. No
    timeout: the window stays until a button is pressed, or, with a state given, until the
    status poll calls state.abort_replace_dialog, which counts as Abort Run. Its close box
    counts as Continue Run, the choice that changes nothing. A message box cannot carry
    three custom buttons, hence a Toplevel."""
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
        if not dialog.winfo_exists():  # the update ran the status poll, which aborted the run
            return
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
    if state is not None:
        state.abort_replace_dialog = lambda: choose("abort")
    try:
        window.wait_window(dialog)  # an event loop of its own: the window's timers, the status poll among them, go on
    finally:
        if state is not None:
            state.abort_replace_dialog = None
    return choice["value"]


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

    def stop_recording():
        """The stop button, and the window's close box. With the cameras running, the save
        drive is checked instead of asking 'are you sure' (stop_requested); with no cameras
        running, the old 'are you sure' question is all there is to ask."""
        if state.camera_process is None or not state.camera_process.is_alive():
            confirmation = messagebox.askquestion(
                "Cameras appear to be off already", "Are you sure?", icon="warning"
            )
            if confirmation == "no":
                return
        else:
            if not state.stopping:
                print(STOP_BANNER)
            if not stop_requested(state, window):
                return
        close_window(window)

    window.protocol("WM_DELETE_WINDOW", stop_recording)  # the close box takes the same path as the button

    tk.Button(
        window,
        text="Stop Recording",
        bg="red",
        fg="black",
        bd=0,
        height=3,
        width=19,
        font=button_font,
        command=stop_recording,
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
        stop_viewer(state)
        return

    verb = "Aborting the run" if state.abort else "Stopping the run"
    stopping = StoppingWindow(f"ratrixcam: {verb.lower()}")
    print("ratrixcam IO: attempting graceful shutdown...")
    if state.abort:
        abort_event.set()  # before the stop, so a server reaching its shutdown sees the abort at once
    stop_event.set()
    status = state.run_metadata.status if state.run_metadata is not None else None
    if status is not None:
        status.write(cameras_alive=True, state="aborted" if state.abort else "stopping", force=True)

    cause = "Temp drive nearly full.\n" if state.hard_stop_reason is not None else ""

    def tick(text: str, cameras_alive: bool) -> None:
        stopping.show(cause + text)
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
        if not calibration_cameras_present(calibration, len(config.cameras)):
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
    if not temp_drive_large_enough(config):  # after the folder is made: a missing one cannot be queried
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
        _ = webbrowser.open(address)

    state.current_window = create_recording_window(state, bgcolor, config, address)

    _ = signal.signal(signal.SIGINT, int_handler)
    _ = signal.signal(signal.SIGTERM, term_handler)

    state.current_window.mainloop()
    state.current_window = None
    graceful_shutdown(state, stop_event, abort_event)


if __name__ == "__main__":
    main()
