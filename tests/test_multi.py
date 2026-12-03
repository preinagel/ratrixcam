"""ratrixcam_multi, the supervisor, and the camera count it shares with the calibration
program: the count must never stall the caller, an unknown count launches nothing, a camera
that is not a USB camera is named once, and a camera that went offline waits its delay."""

import multiprocessing
import subprocess
import threading
import time
from typing import TYPE_CHECKING

import pytest

from test_run_metadata import make_config

from ratrixcam_utils import DEVICE_COUNT_TIMEOUT, count_video_devices

if TYPE_CHECKING:  # the real module for the checker; at run time the suite skips without OpenCV
    import ratrixcam_multi as multi
else:
    multi = pytest.importorskip("ratrixcam_multi")

PROFILER_OUTPUT = """Camera:

    USB Camera:

      Model ID: UVC Camera VendorID_3141 ProductID_25446
      Unique ID: 0x11410000c456366

    USB Camera:

      Model ID: UVC Camera VendorID_3141 ProductID_25449
      Unique ID: 0x1430000c456366

    HD Webcam C525:

      Model ID: UVC Camera VendorID_1133 ProductID_2086
      Unique ID: 0x14100000046d0826

"""

BUILT_IN_ENTRY = """    FaceTime HD Camera:

      Model ID: FaceTime HD Camera
      Unique ID: 0x8020000005ac8514

"""


def answering(monkeypatch: pytest.MonkeyPatch, outputs: list[str]) -> dict[str, object]:
    """Make the profiler answer with each output in turn (the last one again after that);
    the keyword arguments of the last call."""
    seen: dict[str, object] = {}

    def answer(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.update(kwargs)
        stdout = outputs.pop(0) if len(outputs) > 1 else outputs[0]
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", answer)
    return seen


def test_the_camera_count_takes_every_camera_entry_whatever_its_name(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    seen = answering(monkeypatch, [PROFILER_OUTPUT])
    assert count_video_devices(set()) == 3  # two "USB Camera" entries and the webcam
    assert seen["timeout"] == DEVICE_COUNT_TIMEOUT
    assert "WARNING" not in capsys.readouterr().out  # all three are USB cameras


def test_a_camera_that_is_not_a_usb_camera_is_counted_and_named_once_per_change(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    with_built_in = PROFILER_OUTPUT + BUILT_IN_ENTRY
    _ = answering(monkeypatch, [with_built_in, with_built_in, PROFILER_OUTPUT, with_built_in])
    non_usb: set[str] = set()
    assert count_video_devices(non_usb) == 4  # the built-in camera counts like the others
    warning = "WARNING: FaceTime HD Camera (Model ID: FaceTime HD Camera) is not a USB camera"
    assert warning in capsys.readouterr().out
    assert count_video_devices(non_usb) == 4
    assert "WARNING" not in capsys.readouterr().out  # the same camera again: silent
    assert count_video_devices(non_usb) == 3  # gone
    assert count_video_devices(non_usb) == 4  # back: named again
    assert capsys.readouterr().out.count(warning) == 1


def test_a_count_that_times_out_is_unknown_and_said(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    def hang(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, float(str(kwargs.get("timeout"))))

    monkeypatch.setattr(subprocess, "run", hang)
    assert count_video_devices(set()) is None
    assert "WARNING: the camera count timed out after" in capsys.readouterr().out


def test_a_count_that_fails_is_unknown(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    def fail(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise OSError(23, "Too many open files in system")

    monkeypatch.setattr(subprocess, "run", fail)
    assert count_video_devices(set()) is None
    assert "Error detecting video devices" in capsys.readouterr().out


class FakeCameraProcess:
    """Stands in for a camera server's process: records its launch, is never alive."""

    launched: list[int] = []

    def __init__(self, target: object = None, args: tuple[object, ...] = ()):
        self.args: tuple[object, ...] = args

    def start(self) -> None:
        FakeCameraProcess.launched.append(int(str(self.args[1])))  # the camera index

    def is_alive(self) -> bool:
        return False

    def kill(self) -> None:
        pass


def supervise(monkeypatch: pytest.MonkeyPatch, tmp_path: object, count: int | None, seconds: float) -> list[int]:
    """Run the supervisor's loop for this long with the camera count pinned; the cameras it
    launched, by index."""
    config, _ = make_config(tmp_path)  # pyright: ignore[reportArgumentType]  # a tmp_path
    FakeCameraProcess.launched = []
    monkeypatch.setattr(multi, "count_video_devices", lambda _non_usb: count)
    monkeypatch.setattr(multi, "read_camera_inventory", lambda: [])  # the system's reports are not consulted here
    monkeypatch.setattr(multi, "Process", FakeCameraProcess)
    monkeypatch.setattr(time, "sleep", lambda _s: None)  # the supervisor's pause between launches; the same module
    stop = multiprocessing.Event()
    threading.Timer(seconds, stop.set).start()
    multi.run(config, stop)
    return list(FakeCameraProcess.launched)


def test_an_unknown_count_launches_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: object, capsys: pytest.CaptureFixture[str]):
    assert supervise(monkeypatch, tmp_path, None, 1.5) == []
    out = capsys.readouterr().out
    assert "Only detected" not in out
    assert "Cameras the system reports: 0" in out  # the inventory is printed once at launch, before any camera is opened


def test_an_unreadable_inventory_is_said_and_the_cameras_launched_as_usual(monkeypatch: pytest.MonkeyPatch, tmp_path: object, capsys: pytest.CaptureFixture[str]):
    config, _ = make_config(tmp_path)  # pyright: ignore[reportArgumentType]  # a tmp_path
    FakeCameraProcess.launched = []
    monkeypatch.setattr(multi, "count_video_devices", lambda _non_usb: 1)
    monkeypatch.setattr(multi, "read_camera_inventory", lambda: None)
    monkeypatch.setattr(multi, "Process", FakeCameraProcess)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    stop = multiprocessing.Event()
    threading.Timer(1.5, stop.set).start()
    multi.run(config, stop)
    assert FakeCameraProcess.launched == [0]
    assert "WARNING: the camera inventory could not be read; the cameras are counted and launched as usual" in capsys.readouterr().out


def test_the_exact_count_launches_the_cameras_and_a_dead_one_waits_its_delay(monkeypatch: pytest.MonkeyPatch, tmp_path: object, capsys: pytest.CaptureFixture[str]):
    assert supervise(monkeypatch, tmp_path, 1, 2.5) == [0]  # the stand-in dies at once; its relaunch waits the delay
    assert "relaunched after 5 s" not in capsys.readouterr().out  # it was never seen alive: no offline line
    monkeypatch.setattr(multi, "CAMERA_RELAUNCH_DELAY", 0)
    assert supervise(monkeypatch, tmp_path, 1, 2.5) == [0, 0, 0]  # without a delay: a launch on every pass


def test_one_camera_too_many_launches_nothing_and_is_said_once(monkeypatch: pytest.MonkeyPatch, tmp_path: object, capsys: pytest.CaptureFixture[str]):
    assert supervise(monkeypatch, tmp_path, 2, 2.5) == []  # a count above the configured one: process i would not be camera i
    out = capsys.readouterr().out
    assert out.count("Detected 2 camera(s), 1 configured: nothing is launched until the count matches") == 1
    assert "Only detected" not in out
