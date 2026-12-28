"""The measurement of each camera by itself before the launch (GitHub #64): one camera open at
a time, a failed one left out, the result handed to the servers as their calibration, and
the ways it is skipped. No test opens a device."""

import multiprocessing
import sys
import time
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from test_run_metadata import make_config

from ratrixcam_utils import Calibration, CameraCalibration, CameraConfig, CameraInventoryEntry, Config

if TYPE_CHECKING:  # the real modules for the checker; at run time the suite skips without OpenCV or Tk
    import cv2

    import ratrixcam_IO as io
    import ratrixcam_multi as multi
    from ratrixcam_server import Measured
else:
    cv2 = pytest.importorskip("cv2")
    multi = pytest.importorskip("ratrixcam_multi")
    io = pytest.importorskip("ratrixcam_IO")
    Measured = pytest.importorskip("ratrixcam_server").Measured


class FakeCapture:
    """Stands in for cv2.VideoCapture: records what was asked of it, delivers nothing."""

    def __init__(self, index: int, events: list[str], opens: bool):
        self.index: int = index
        self.events: list[str] = events
        self.opens: bool = opens
        self.settings: dict[int, float] = {}
        events.append(f"open {index}")

    def set(self, prop: int, value: float) -> bool:
        self.settings[prop] = value
        return True

    def isOpened(self) -> bool:
        return self.opens

    def release(self) -> None:
        self.events.append(f"release {self.index}")


class Rig:
    """Fake cameras by index: `closed` do not open, `silent` deliver no frame, `single`
    deliver one frame in the measurement. The rate of camera k is 30 - k."""

    def __init__(self, closed: tuple[int, ...] = (), silent: tuple[int, ...] = (), single: tuple[int, ...] = ()):
        self.closed: tuple[int, ...] = closed
        self.silent: tuple[int, ...] = silent
        self.single: tuple[int, ...] = single
        self.events: list[str] = []
        self.captures: list[FakeCapture] = []

    def open(self, index: int) -> "cv2.VideoCapture":
        capture = FakeCapture(index, self.events, index not in self.closed)
        self.captures.append(capture)
        return cast("cv2.VideoCapture", cast(object, capture))

    def measure(self, capture: "cv2.VideoCapture", seconds: float) -> "Measured | None":
        index = cast(FakeCapture, cast(object, capture)).index
        self.events.append(f"measure {index} {seconds:g}")
        if index in self.silent:
            return None
        if index in self.single:
            return Measured(0, 0.0, 0.0, 0, 640, 480, 30.0, 640, 480, 1)
        return Measured(30 - index, 30.0 - index, 0.17, index, 640, 480, 30.0, 640, 480, 180)


def rig_config(tmp_path: Path, n: int) -> Config:
    """make_config's config with n cameras; the second asks for a mode of its own."""
    config, _ = make_config(tmp_path)
    cameras = [
        CameraConfig(subjID=f"00{i + 1}", view=f"cam{i + 1}", position=position)
        for i, position in zip(range(n), ("A", "B", "C", "D"))
    ]
    if n > 1:
        cameras[1] = cameras[1].model_copy(update={"width": 800, "height": 600, "fps": 25})
    return config.model_copy(update={"cameras": cameras})


def solo_events(index: int) -> list[str]:
    return [f"open {index}", f"measure {index} 3", f"measure {index} 6", f"release {index}"]


def test_the_cameras_are_measured_one_at_a_time_in_index_order(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    rig = Rig()
    calibration = multi.measure_cameras_alone(rig_config(tmp_path, 3), rig.open, rig.measure)
    assert rig.events == solo_events(0) + solo_events(1) + solo_events(2)
    assert rig.captures[1].settings == {cv2.CAP_PROP_FRAME_WIDTH: 800, cv2.CAP_PROP_FRAME_HEIGHT: 600, cv2.CAP_PROP_FPS: 25}
    assert calibration is not None
    assert calibration.calibrated and calibration.code_version
    assert [(e.index, e.name, e.position, e.rate) for e in calibration.cameras] == [
        (0, "subj001_cam1", "A", 30.0),
        (1, "subj002_cam2", "B", 29.0),
        (2, "subj003_cam3", "C", 28.0),
    ]
    entry = calibration.cameras[1]
    assert (entry.requested_width, entry.requested_height, entry.requested_fps) == (800, 600, 25)
    assert (entry.width, entry.height) == (640, 480)  # the mode delivered, not the one requested
    assert (entry.uncertainty, entry.frames, entry.gaps, entry.picture) == (0.17, 180, 1, None)
    assert entry.seconds >= 0
    # the server's lookup finds the entry
    assert calibration.for_camera(1, "subj002_cam2", 800, 600, 25) is entry
    out = capsys.readouterr().out
    assert "Solo measurement: camera subj002_cam2 29.00 fps (uncertainty 0.17) at 640x480\n" in out
    assert out.count("Solo measurement:") == 3
    assert "WARNING" not in out


def test_a_camera_that_fails_is_released_and_left_out_with_a_warning(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    rig = Rig(closed=(0,), silent=(1,), single=(2,))
    calibration = multi.measure_cameras_alone(rig_config(tmp_path, 4), rig.open, rig.measure)
    assert calibration is not None
    assert [e.index for e in calibration.cameras] == [3]
    assert rig.events == ["open 0", "release 0", "open 1", "measure 1 3", "release 1"] + solo_events(2) + solo_events(3)
    out = capsys.readouterr().out
    assert "WARNING: camera subj001_cam1 not measured alone: did not open at index 0" in out
    assert "WARNING: camera subj002_cam2 not measured alone: delivered no frames" in out
    assert "WARNING: camera subj003_cam3 not measured alone: delivered 1 frame(s) in its measurement" in out


def test_a_rate_under_half_the_requested_one_is_left_out(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """As from a camera reopened within a minute of a stop."""
    rig = Rig()
    rates = {0: 2.0, 1: 12.5, 2: 14.99}  # requested: 30, 25 and 30

    def measure(capture: "cv2.VideoCapture", seconds: float) -> "Measured | None":
        measured = rig.measure(capture, seconds)
        assert measured is not None
        return measured._replace(rate=rates[cast(FakeCapture, cast(object, capture)).index])

    calibration = multi.measure_cameras_alone(rig_config(tmp_path, 3), rig.open, measure)
    assert calibration is not None
    assert [(e.index, e.rate) for e in calibration.cameras] == [(1, 12.5)]  # exactly half is kept
    out = capsys.readouterr().out
    assert (
        "WARNING: camera subj001_cam1 measured alone at 2.00 fps, under half the 30 requested: left out; its rate is measured at launch instead\n"
    ) in out
    assert out.count("under half the") == 2 and out.count("Solo measurement:") == 1


def test_a_camera_whose_open_raises_is_left_out_and_the_others_measured(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    rig = Rig()

    def open_capture(index: int) -> "cv2.VideoCapture":
        if index == 1:
            raise RuntimeError("the device is gone")
        return rig.open(index)

    calibration = multi.measure_cameras_alone(rig_config(tmp_path, 3), open_capture, rig.measure)
    assert calibration is not None
    assert [e.index for e in calibration.cameras] == [0, 2]
    assert rig.events == solo_events(0) + solo_events(2)
    assert "WARNING: camera subj002_cam2 not measured alone: RuntimeError: the device is gone\n" in capsys.readouterr().out


def test_no_camera_measured_gives_none(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    rig = Rig(closed=(0, 1))
    assert multi.measure_cameras_alone(rig_config(tmp_path, 2), rig.open, rig.measure) is None
    assert capsys.readouterr().out.count("WARNING: no camera could be measured alone") == 1


class FakeCameraProcess:
    """Stands in for a camera server's process: its launch records its arguments and stops
    the run."""

    launched: list[tuple[object, ...]] = []

    def __init__(self, target: object = None, args: tuple[object, ...] = ()):
        self.args: tuple[object, ...] = args

    def start(self) -> None:
        FakeCameraProcess.launched.append(self.args)
        cast(Event, self.args[2]).set()

    def is_alive(self) -> bool:
        return False

    def kill(self) -> None:
        pass


def a_calibration() -> Calibration:
    entry = CameraCalibration(
        index=0, name="subj001_cam1", position="A", requested_width=640, requested_height=480, requested_fps=30,
        width=640, height=480, rate=30.0, uncertainty=0.17, frames=180, seconds=6.0, gaps=0,
    )
    return Calibration(calibrated="now", code_version="x", config_file="", cameras=[entry])


def inventory_of(n: int) -> list[CameraInventoryEntry]:
    return [
        CameraInventoryEntry(
            expected_index=i, name="USB Camera", model="UVC Camera", unique_id=f"0x{i}", location=None,
            usb_name="", vendor=None, product=None, serial="", tested="",
        )
        for i in range(n)
    ]


def launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, solo_result: Calibration | None,
    calibration: Calibration | None = None, solo_measure: bool | None = None, listed: int = 1,
) -> tuple[int, object]:
    """Run the supervisor for one launch of a one-camera rig: how often it measured the
    cameras alone, and the calibration it handed to the server. solo_measure None leaves
    the parameter at its default."""
    config = rig_config(tmp_path, 1)
    measured: list[Config] = []

    def alone(config: Config) -> Calibration | None:
        assert FakeCameraProcess.launched == []  # before any camera process
        measured.append(config)
        return solo_result

    FakeCameraProcess.launched = []
    monkeypatch.setattr(multi, "measure_cameras_alone", alone)
    monkeypatch.setattr(multi, "count_video_devices", lambda _non_usb: 1)
    monkeypatch.setattr(multi, "read_camera_inventory", lambda: inventory_of(listed))
    monkeypatch.setattr(multi, "Process", FakeCameraProcess)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    stop = multiprocessing.Event()
    if solo_measure is None:
        multi.run(config, stop, None, calibration)
    else:
        multi.run(config, stop, None, calibration, solo_measure=solo_measure)
    assert len(FakeCameraProcess.launched) == 1
    return len(measured), FakeCameraProcess.launched[0][4]


def test_the_launch_measures_the_cameras_alone_and_hands_the_result_to_the_servers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    result = a_calibration()
    times, handed = launch(monkeypatch, tmp_path, result)
    assert times == 1 and handed is result
    out = capsys.readouterr().out
    said = out.index("Measuring each camera alone before the launch (about 10 s); launch with --no_solo_measure to skip")
    assert out.index("Cameras the system reports: 1") < said < out.index("Multicam: Starting cameras...")


def test_a_solo_measurement_that_failed_launches_without_a_calibration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    assert launch(monkeypatch, tmp_path, None) == (1, None)


def test_the_opt_out_measures_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert launch(monkeypatch, tmp_path, a_calibration(), solo_measure=False) == (0, None)
    assert "alone" not in capsys.readouterr().out


@pytest.mark.parametrize("solo_measure", [True, False])
def test_a_calibration_in_use_is_kept_and_nothing_is_said(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], solo_measure: bool
):
    given = a_calibration()
    times, handed = launch(monkeypatch, tmp_path, a_calibration(), calibration=given, solo_measure=solo_measure)
    assert times == 0 and handed is given
    assert "alone" not in capsys.readouterr().out


def test_an_inventory_of_another_size_is_not_measured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """Camera k is index k only when the system lists exactly the configured cameras."""
    assert launch(monkeypatch, tmp_path, a_calibration(), listed=2) == (0, None)
    assert "WARNING: the cameras are not measured alone" in capsys.readouterr().out


def test_the_launcher_flag_parses():
    parser = io.launch_parser()
    assert vars(parser.parse_args(["-c", "x.json"]))["no_solo_measure"] is False
    assert vars(parser.parse_args(["-c", "x.json", "--no_solo_measure"]))["no_solo_measure"] is True


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["-c", "x.json"], ("x.json", None, False)),
        (["--config", "x.json", "--calibration", "k.json"], ("x.json", "k.json", False)),
        (["--no_solo_measure", "-k", "k.json", "-c", "a folder/x.json"], ("a folder/x.json", "k.json", True)),
    ],
)
def test_the_launcher_command_line_is_read_in_its_short_and_long_forms(args: list[str], expected: tuple[str, str | None, bool]):
    parsed = cast("dict[str, object]", vars(io.launch_parser().parse_args(args)))
    config, calibration, no_solo_measure = expected
    assert parsed == {"config": config, "calibration": calibration, "no_solo_measure": no_solo_measure}


@pytest.mark.parametrize("args", [[], ["--no_solo_measure"], ["-c"], ["-c", "x.json", "--no_solo_measure", "yes"]])
def test_an_incomplete_launcher_command_line_is_refused(args: list[str], capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as refused:
        _ = io.launch_parser().parse_args(args)
    assert refused.value.code == 2 and "usage:" in capsys.readouterr().err


def test_a_camera_is_released_when_its_measurement_raises(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """The exception stays inside the measurement: the supervisor goes on to launch the cameras."""
    rig = Rig()

    def fails(_capture: "cv2.VideoCapture", _seconds: float) -> "Measured | None":
        raise RuntimeError("the device is gone")

    assert multi.measure_cameras_alone(rig_config(tmp_path, 2), rig.open, fails) is None
    assert rig.events == ["open 0", "release 0", "open 1", "release 1"]
    out = capsys.readouterr().out
    assert out.count("not measured alone: RuntimeError: the device is gone\n") == 2
    assert "WARNING: no camera could be measured alone" in out


def test_without_an_inventory_nothing_is_measured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(sys.modules[__name__], "inventory_of", lambda _n: None)  # what launch() hands the supervisor
    assert launch(monkeypatch, tmp_path, a_calibration()) == (0, None)
    out = capsys.readouterr().out
    assert "WARNING: the camera inventory could not be read" in out
    assert "WARNING: the cameras are not measured alone" in out


@pytest.mark.parametrize("solo_measure", [True, False])
def test_the_launcher_passes_the_choice_to_the_supervisor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, solo_measure: bool):
    seen: list[bool] = []

    def supervisor(_config: Config, _stop: object, _abort: object, _calibration: object, solo_measure: bool = True) -> None:
        seen.append(solo_measure)

    monkeypatch.setattr(multi, "run", supervisor)  # ratrixcam_IO's ratrixcam_multi is this same module
    monkeypatch.setattr("signal.signal", lambda *_args: None)  # the test process keeps its handlers
    stop, abort = multiprocessing.Event(), multiprocessing.Event()
    io.run_without_handlers(rig_config(tmp_path, 1), stop, abort, None, solo_measure)
    assert seen == [solo_measure]
