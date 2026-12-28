"""The camera server's frame loop, run against a fake camera and a fake writer: every frame
is stamped with its own arrival time, the clips are cut by the clock and labelled with the
camera's rate, each clip's frame-time file travels with it to the save drive, a hole in the
arrivals is filled slot by slot, and a silent camera is given up on by the clock."""

import csv
import multiprocessing
import time
from datetime import datetime
from multiprocessing import Process
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import TYPE_CHECKING, cast

import numpy as np
import numpy.typing as npt
import pytest

from test_calibration import OpenableFakeCapture
from test_run_metadata import make_config

from ratrixcam_naming import frame_times_filename
from ratrixcam_utils import Calibration, CameraCalibration, Config

if TYPE_CHECKING:  # the real module for the checker; at run time the suite skips without OpenCV
    import cv2

    import ratrixcam_server as server
else:
    server = pytest.importorskip("ratrixcam_server")
    cv2 = pytest.importorskip("cv2")


class FakeWriter:
    """Stands in for cv2.VideoWriter: remembers how it was opened, keeps a copy of every
    frame, and leaves a small file at its path when released, so the transfer has something
    to move."""

    opened: list["FakeWriter"] = []

    def __init__(self, path: str, fourcc: int, fps: float, size: tuple[int, int]):
        self.path: str = path
        self.fps: float = fps
        self.size: tuple[int, int] = size
        self.written: list[npt.NDArray[np.uint8]] = []
        FakeWriter.opened.append(self)

    @property
    def frames(self) -> int:
        return len(self.written)

    def isOpened(self) -> bool:
        return True

    def write(self, frame: npt.NDArray[np.uint8]) -> None:
        self.written.append(frame.copy())

    def release(self) -> None:
        with open(self.path, "wb") as f:
            _ = f.write(b"clip" * self.frames)


# Stands in for the time module in the server and in the fake camera: time
# passes only when one of them sleeps, so a pause of the machine running the
# tests changes nothing. Each sleep overruns a little, as a real one does,
# so that a limit slept up to is passed and not met to a rounding error.
class FakeClock:
    EPOCH: float = 1_767_348_000.0  # what time() starts from
    OVERRUN: float = 0.0001  # seconds

    def __init__(self):
        self.now: float = 0.0

    def time(self) -> float:
        return self.EPOCH + self.now

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds + self.OVERRUN


# The loop reads the fake camera itself, without the reader's thread: the fake
# clock is not made for two threads, and the runs stay deterministic.
@pytest.fixture(autouse=True)
def read_without_a_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "FrameReader", server.DirectReader)


def run_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, frames: int, calibration: Calibration | None = None,
    silences: dict[int, float] | None = None, give_up: float = 1.0, time_slice: int = 1,
):
    """Run one camera server over a fake camera that delivers this many frames at 50 fps
    (the 3-s warm-up takes the first 150), with 1-s clips unless told otherwise, optionally silent for a while
    after given frames; the config and the writers it opened. The end of the frames looks
    like a freeze to the server, so the give-up is short unless a test needs a longer one,
    and the last clip of every run is filled to its boundary. The server and the camera share
    a fake clock until the capture loop has ended."""
    config, _ = make_config(tmp_path)
    config = config.model_copy(update={"time_slice": time_slice})
    FakeWriter.opened = []
    clock = FakeClock()
    monkeypatch.setattr(server, "time", clock)
    monkeypatch.setattr("test_camera_measure.time", clock)
    wait_for_transfers = server.wait_for_transfers

    # the transfers are real processes: the wait for them takes real time
    def wait_in_real_time(processes: list[Process], abort_event: Event | None) -> tuple[int, int]:
        monkeypatch.setattr(server, "time", time)
        return wait_for_transfers(processes, abort_event)

    monkeypatch.setattr(server, "wait_for_transfers", wait_in_real_time)
    monkeypatch.setattr("ratrixcam_server.cv2.VideoCapture", lambda index: OpenableFakeCapture(fps=50, width=64, height=48, frames=frames, silences=silences))
    monkeypatch.setattr("ratrixcam_server.cv2.VideoWriter", FakeWriter)
    monkeypatch.setattr(server, "GIVE_UP_SECONDS", give_up)
    monkeypatch.setattr(server, "rig_settled_at", lambda *_args: 0.0)  # every clip is compared by the watch
    server.run(config, 0, multiprocessing.Event(), None, calibration)
    return config, FakeWriter.opened


def sidecars(config: Config) -> list[list[dict[str, str]]]:
    """The rows of every clip's frame-time file on the save drive, clip by clip."""
    save = Path(config.save_path)
    out: list[list[dict[str, str]]] = []
    for path in sorted(save.glob("Test_subj001_cam1_*/*_frames.csv")):
        with open(path) as f:
            out.append(list(csv.DictReader(f)))
    return out


CALIBRATED = Calibration(
    calibrated="2026-11-19 10:00:00", code_version="x", config_file="cfg.json",
    cameras=[CameraCalibration(
        index=0, name="subj001_cam1", position="A", requested_width=640, requested_height=480, requested_fps=30,
        width=64, height=48, rate=50.0, uncertainty=0.002, frames=15000, seconds=300.0, gaps=0,
    )],
)


def test_the_loop_cuts_clips_by_the_clock_and_stamps_each_frame_with_its_arrival(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config, writers = run_server(monkeypatch, tmp_path, frames=270)  # 150 in the warm-up, then 2.4 s: three clips
    out = capsys.readouterr().out
    assert "records at" in out and "fps, measured at launch" in out
    assert 2 <= len(writers) <= 3
    assert all(48 < w.fps < 52 and w.size == (64, 48) for w in writers)  # labelled with the measured rate, not the requested 30
    assert 45 <= writers[0].frames <= 55  # a 1-s clip at 50 fps

    save = Path(config.save_path)
    clips = sorted(save.glob("Test_subj001_cam1_*/*.mp4"))
    times = sorted(save.glob("Test_subj001_cam1_*/*_frames.csv"))
    assert len(clips) == len(writers) == len(times)  # every clip and its frame-time file arrived
    assert not list(Path(config.temp_path).glob("Test_subj001_cam1/*"))  # and left temp
    for clip, times_file in zip(clips, times):
        assert times_file.name == frame_times_filename(clip.name)
    with open(times[0]) as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == writers[0].frames
    assert [int(r["frame"]) for r in rows] == list(range(len(rows)))  # the written counter, from 0
    assert all(r["kind"] == "frame" for r in rows)  # a steady camera: no filler
    arrivals = [r["arrived"] for r in rows]
    assert arrivals == sorted(arrivals) and arrivals[0] != arrivals[1]  # each frame's own time, increasing
    assert all(0 <= float(r["waited_s"]) < 0.1 and 0 <= float(r["worked_s"]) < 0.1 for r in rows)
    manifest = next(Path(config.temp_path).rglob("*_manifest.csv"))
    assert len(manifest.read_text().splitlines()) == len(writers) + 1  # a row per clip


def test_a_calibrated_camera_records_at_its_calibration_rate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    entry = CameraCalibration(
        index=0, name="subj001_cam1", position="A", requested_width=640, requested_height=480, requested_fps=30,
        width=64, height=48, rate=49.95, uncertainty=0.002, frames=15000, seconds=300.0, gaps=0,
    )
    calibration = Calibration(calibrated="2026-11-19 10:00:00", code_version="x", config_file="cfg.json", cameras=[entry])
    _, writers = run_server(monkeypatch, tmp_path, frames=190, calibration=calibration)
    out = capsys.readouterr().out
    assert "Cam_server: camera subj001_cam1 records at 49.950 fps\n" in out and "measured at launch" not in out
    assert writers and all(w.fps == 49.95 for w in writers)


# ------------------------------------------------- holes, freezes and the give-up

def test_a_hole_of_three_intervals_gets_a_duplicate_and_a_blank(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # frame 175 is followed by 40 ms of silence: the next frame comes 60 ms after it, three intervals at 50 fps
    config, writers = run_server(monkeypatch, tmp_path, frames=230, silences={175: 0.04})
    rows = sidecars(config)[0]  # the first clip holds the hole; the last clip of any run is filled to its boundary
    kinds = [r["kind"] for r in rows]
    assert kinds.count("duplicate") == 1 and kinds.count("blank") == 1
    i = kinds.index("duplicate")
    assert kinds[i - 1 : i + 3] == ["frame", "duplicate", "blank", "frame"]
    assert [int(r["frame"]) for r in rows] == list(range(len(rows)))  # the written counter counts the fillers
    assert rows[i]["waited_s"] == "" and rows[i]["worked_s"] == ""  # a filler's row: its slot time only
    before = datetime.fromisoformat(rows[i - 1]["arrived"]); slot = datetime.fromisoformat(rows[i]["arrived"])
    assert 0.015 < (slot - before).total_seconds() < 0.025  # the slot after the last written one
    frames = writers[0].written
    assert np.array_equal(frames[i], frames[i - 1])  # the duplicate: the previous frame's pixels, label and all
    assert not frames[i + 1].any()  # the blank: nothing on it


def test_a_hole_of_two_intervals_is_not_filled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # frame 175 is followed by 20 ms of silence: a two-interval gap, a pacing pause or a single loss, left alone
    config, _ = run_server(monkeypatch, tmp_path, frames=230, silences={175: 0.02})
    assert all(r["kind"] == "frame" for r in sidecars(config)[0])


def test_a_freeze_is_filled_as_it_goes_and_the_boundary_inside_it_closes_the_clip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # 3.5 s of silence after frame 175 (0.5 s into the first clip, 1-s clips): the clip closes by the clock
    # during the silence, filled to its boundary; the next clip opens at the frame that resumes, unfilled
    config, writers = run_server(monkeypatch, tmp_path, frames=260, silences={175: 3.5}, give_up=5.0)
    out = capsys.readouterr().out
    assert "has delivered no frame for 3 s" in out and "delivers frames again after 3.5 s" in out
    assert out.index("delivers frames again") < out.index("presumed offline")  # the give-up came only at the end of the frames
    clips = sidecars(config)
    frozen = clips[0]
    kinds = [r["kind"] for r in frozen]
    arrived = kinds.count("frame")
    assert 20 <= arrived <= 30 and kinds.count("duplicate") == 1 and 18 <= kinds.count("blank") <= 30  # filled to the 1-s boundary
    assert 47 <= len(kinds) <= 56  # about a second of slots at 50 fps, arrived and fillers together
    assert kinds[-1] in ("blank", "duplicate")  # the clip ended inside the silence
    assert all(r["kind"] == "frame" for r in clips[1][:5])  # the next clip starts at the resumed frame, no filler before it
    assert f"delivered {arrived} frames in 1.0 s" in out  # the watch counts arrived frames, not written ones
    assert writers[0].frames == len(frozen)


def test_a_camera_silent_past_the_give_up_is_presumed_offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config, writers = run_server(monkeypatch, tmp_path, frames=400, silences={175: 4.0}, give_up=2.0)
    out = capsys.readouterr().out
    assert "no frame from camera subj001_cam1 for 2 s" in out and "presumed offline" in out
    assert "shutdown complete" in out
    assert len(writers) == 1 and sidecars(config)  # the clip in progress was closed and transferred


def test_single_losses_are_not_filled_and_the_clip_stays_short(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # three single losses in the first clip, each a two-interval gap: nothing fills them, in the loop or at
    # the close; the clip is short and the watch says so with the arrived count
    config, _ = run_server(monkeypatch, tmp_path, frames=230, silences={160: 0.02, 170: 0.02, 180: 0.02}, calibration=CALIBRATED)
    first = sidecars(config)[0]
    assert all(r["kind"] == "frame" for r in first)
    assert 46 <= len(first) <= 49
    assert f"delivered {len(first)} frames in 1.0 s" in capsys.readouterr().out


# ------------------------------------------------- stalls made of several holes

def feed_hole(episodes: server.StallEpisodes, start: float, seconds: int) -> list[str]:
    """Record a hole at 30 fps as the loop does, a call per second of silence; the lines
    it gave."""
    lines = [episodes.fillers(30, start + s) for s in range(1, seconds + 1)]
    return [line for line in lines if line is not None]


def test_a_stall_of_short_holes_opens_one_episode_and_closes_it_once():
    episodes = server.StallEpisodes("cam", 30.0)
    base = FakeClock.EPOCH
    assert feed_hole(episodes, base, 2) == []  # 60 fillers
    started = datetime.fromtimestamp(base).strftime("%H:%M:%S")
    # the second hole crosses the 90 fillers that 30 s allow at 30 fps
    assert feed_hole(episodes, base + 6, 2) == [
        f"Cam_server: camera cam is losing frames: 120 lost in the last 30 s in 2 holes (stall episode started at {started})"
    ]
    assert feed_hole(episodes, base + 12, 2) == []
    assert feed_hole(episodes, base + 18, 2) == []
    assert episodes.tick(base + 49.9) is None
    assert episodes.tick(base + 50.1) == "Cam_server: camera cam stall episode over: 240 frames lost over 20.0 s in 4 holes"
    assert episodes.tick(base + 60) is None
    # the next stall is an episode of its own, counted from nothing
    assert feed_hole(episodes, base + 100, 2) == []
    assert len(feed_hole(episodes, base + 106, 2)) == 1


def test_holes_with_a_single_frame_between_them_are_counted_apart():
    # one frame every 2.25 s: 67.5 intervals, so 67 fillers after each frame
    episodes = server.StallEpisodes("cam", 30.0)
    base = FakeClock.EPOCH
    for k in range(4):
        _ = episodes.fillers(67, base + k * 2.25 + 67 / 30)
    closing = episodes.tick(base + 60)
    assert closing is not None and "268 frames lost" in closing and closing.endswith("in 4 holes")


def test_single_lost_frames_never_open_an_episode():
    episodes = server.StallEpisodes("cam", 30.0)
    for k in range(200):
        at = FakeClock.EPOCH + 3 * k
        assert episodes.fillers(1, at) is None
        assert episodes.fillers(0, at + 1) is None
        assert episodes.tick(at + 2) is None


def test_one_long_hole_opens_an_episode_too():
    # past 3 s the loop also prints its line for the hole itself: both the
    # per-hole line and the episode line then appear on the terminal
    episodes = server.StallEpisodes("cam", 30.0)
    lines = feed_hole(episodes, FakeClock.EPOCH, 4)
    assert len(lines) == 1 and "120 lost in the last 30 s in 1 holes" in lines[0]
    closing = episodes.tick(FakeClock.EPOCH + 40)
    assert closing is not None and closing.endswith("120 frames lost over 4.0 s in 1 holes")


def test_the_loop_reports_a_stall_of_short_holes_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # three holes of 60 frames, 150 being the limit at 50 fps, then more than
    # 30 s of steady frames, all in one clip
    _ = run_server(
        monkeypatch, tmp_path, frames=1750, silences={160: 1.2, 170: 1.2, 180: 1.2}, give_up=2.0, time_slice=60, calibration=CALIBRATED
    )
    out = capsys.readouterr().out
    assert out.count("Cam_server: camera subj001_cam1 is losing frames: ") == 1
    assert out.count("lost in the last 30 s in 3 holes (stall episode started at ") == 1
    assert out.count("stall episode over: ") == 1
    assert "Cam_server: camera subj001_cam1 stall episode over: 180 frames lost over 4.0 s in 3 holes\n" in out
    assert out.index("is losing frames") < out.index("stall episode over")
    assert "has delivered no frame for" not in out  # each hole is too short for its own line


def test_the_loop_says_nothing_of_one_short_silence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    _ = run_server(monkeypatch, tmp_path, frames=1750, silences={160: 1.2}, give_up=2.0, time_slice=60, calibration=CALIBRATED)
    out = capsys.readouterr().out
    assert "is losing frames" not in out and "stall episode" not in out


# ------------------------------------------------- the still frame's mean luminance

def test_the_row_of_each_still_frame_carries_its_mean_luminance_and_no_other_row_does(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # the fake camera's frames are uniform, each of its own value, which is
    # also the frame's gray mean; the overlay is drawn at the bottom only, so
    # the top left pixel of a written frame or a still keeps that value
    stills: list[int] = []

    def fake_imwrite(_path: str, frame: npt.NDArray[np.uint8]) -> bool:
        stills.append(frame.item(0, 0, 0))
        return True

    monkeypatch.setattr("ratrixcam_server.cv2.imwrite", fake_imwrite)
    # a hole of three intervals after frame 175: a duplicate and a blank
    config, writers = run_server(monkeypatch, tmp_path, frames=230, silences={175: 0.04})
    path = sorted(Path(config.save_path).glob("Test_subj001_cam1_*/*_frames.csv"))[0]
    lines = path.read_text().splitlines()
    assert lines[0] == "frame,arrived,waited_s,worked_s,kind,y_mean,dropped"  # dropped joined with #71
    assert all(line.count(",") == 6 for line in lines)

    clips = sidecars(config)
    assert [len(rows) for rows in clips] == [w.frames for w in writers]
    means: list[str] = []
    # the arrived frames that carry a mean, counted over the run
    paced: list[int] = []
    arrived = 0
    for rows, writer in zip(clips, writers):
        for row, frame in zip(rows, writer.written):
            if row["kind"] != "frame":
                assert row["y_mean"] == ""  # a filler
                continue
            if row["y_mean"]:
                assert row["y_mean"] == f"{frame.item(0, 0, 0)}.0"  # without the overlay's white
                means.append(row["y_mean"])
                paced.append(arrived)
            arrived += 1
    assert {"duplicate", "blank"} <= {row["kind"] for row in clips[0]}
    assert paced == [0, 50]  # once a second at 50 fps, counted in arrived frames
    # the stills themselves; the earlier ones are the warm-up's
    assert means == [f"{value}.0" for value in stills[-len(means):]]


def test_the_mean_is_the_only_field_a_still_frame_adds_to_its_row(tmp_path: Path):
    path = tmp_path / "clip_frames.csv"
    times = server.FrameTimes(str(path))
    times.add(0, 1763550000.123456, 0.0310, 0.0021)
    times.add(0, 1763550000.123456, 0.0310, 0.0021, y_mean=100.04)
    times.add_filler(1, 1763550000.157, "duplicate")
    times.close()
    _, plain, still, filler = path.read_text().splitlines()
    assert plain.endswith(",0.0310,0.0021,frame,,0")  # no mean; nothing dropped (#71's column)
    assert still.endswith(",0.0310,0.0021,frame,100.0,0")  # the mean to one decimal
    assert still.split(",")[:5] == plain.split(",")[:5]
    assert filler.endswith(",,,duplicate,,")


# ------------------------------------------------- frames dropped at the reader's queue

def test_dropped_frames_are_written_to_the_next_row_and_said_once_when_the_clip_closes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    counts = {5: 2, 9: 1, 60: 4}  # by arrived frame: two in the first clip, one in the second
    taken: list[int] = []

    def take_dropped(_reader: server.DirectReader) -> int:
        taken.append(counts.get(len(taken), 0))
        return taken[-1]

    monkeypatch.setattr(server.DirectReader, "take_dropped", take_dropped)
    config, _ = run_server(monkeypatch, tmp_path, frames=230, silences={175: 0.04})
    out = capsys.readouterr().out
    clips = sidecars(config)
    arrived = [row["dropped"] for rows in clips for row in rows if row["kind"] == "frame"]
    assert arrived == [str(n) for n in taken]
    assert all(row["dropped"] == "" for rows in clips for row in rows if row["kind"] != "frame")
    names = sorted(path.name for path in Path(config.save_path).glob("Test_subj001_cam1_*/*.mp4"))
    assert len(names) == 2
    assert out.count("the capture loop fell behind") == 2
    for name, n in zip(names, (3, 4)):
        assert f"WARNING: camera subj001_cam1: the capture loop fell behind: {n} frame(s) dropped at the reader's queue in {name}\n" in out


@pytest.mark.parametrize("stuck", [False, True])
def test_the_capture_is_released_only_once_the_reader_has_ended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], stuck: bool
):
    """A reader stuck in a read is still using the capture; the open clip is closed either way."""
    released: list[OpenableFakeCapture] = []

    def alive(_reader: server.DirectReader) -> bool:
        return True

    def release(capture: OpenableFakeCapture) -> None:
        released.append(capture)

    monkeypatch.setattr(OpenableFakeCapture, "release", release)
    if stuck:
        monkeypatch.setattr(server.DirectReader, "alive", property(alive))
    config, writers = run_server(monkeypatch, tmp_path, frames=190)
    warning = "WARNING: camera subj001_cam1's reader is still inside a read; the capture is not released\n"
    assert (warning in capsys.readouterr().out) is stuck
    assert len(released) == (0 if stuck else 1)
    assert writers
    manifest = next(Path(config.temp_path).rglob("*_manifest.csv"))
    assert len(manifest.read_text().splitlines()) == len(writers) + 1  # a row per clip, the last one included


def test_a_camera_without_an_entry_is_said_and_measured_instead(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    calibration = Calibration(calibrated="2026-11-19 10:00:00", code_version="x", config_file="cfg.json", cameras=[])
    _, writers = run_server(monkeypatch, tmp_path, frames=190, calibration=calibration)
    out = capsys.readouterr().out
    assert "WARNING: camera subj001_cam1 has no calibration for 640x480 at 30 fps" in out
    assert "fps, measured at launch" in out
    assert writers and all(48 < w.fps < 52 for w in writers)


def test_a_clip_whose_writer_did_not_open_is_reported_once_and_the_loop_goes_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    def not_opened(_writer: FakeWriter) -> bool:
        return False

    monkeypatch.setattr(FakeWriter, "isOpened", not_opened)
    _, writers = run_server(monkeypatch, tmp_path, frames=270)
    out = capsys.readouterr().out
    assert len(writers) >= 2  # the loop went on to the next clip
    assert out.count("could not open the clip for writing") == len(writers)
    for w in writers:
        assert out.count(f"WARNING: {w.path}: could not open the clip for writing\n") == 1
        assert w.frames > 0  # the frames are still handed to the writer
    assert "shutdown complete" in out


def test_a_clip_whose_writer_opened_is_not_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    _, writers = run_server(monkeypatch, tmp_path, frames=190)
    assert writers and "could not open the clip" not in capsys.readouterr().out


def test_the_frame_handed_to_the_writer_carries_the_overlay():
    """write_frame draws onto the frame it is given; a frame of zeros comes back with white pixels."""
    written: list[object] = []

    class Writer:
        def write(self, frame: object) -> None:
            written.append(frame)

    params = server.CameraParams(name="subj001_cam1", width=64, height=48, fps=30, cam_exposure=0.0, crf=25)
    frame: npt.NDArray[np.uint8] = np.zeros((48, 64, 3), dtype=np.uint8)
    server.write_frame(cast(cv2.VideoWriter, cast(object, Writer())), frame, params, datetime(2026, 1, 2, 3, 4, 5), "text")
    assert len(written) == 1 and written[0] is frame
    assert bool(frame.any())  # the text, anti-aliased, is the only thing on it


@pytest.mark.parametrize(("width", "height", "expected"), [(640, 480, 1), (1920, 1080, 2)])
def test_the_overlay_strokes_thicken_with_the_frame_height(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, width: int, height: int, expected: int):
    used: list[int] = []

    def fake_put_text(frame: object, *_args: object, thickness: int, lineType: int) -> object:
        _ = lineType
        used.append(thickness)
        return frame

    monkeypatch.setattr("ratrixcam_server.cv2.putText", fake_put_text)
    params = server.CameraParams(name="subj001_cam1", width=width, height=height, fps=30, cam_exposure=0.0, crf=25)
    frame: npt.NDArray[np.uint8] = np.zeros((height, width, 3), dtype=np.uint8)
    writer = FakeWriter(str(tmp_path / "clip.mp4"), 0, 30.0, (width, height))
    server.write_frame(cast(cv2.VideoWriter, cast(object, writer)), frame, params, datetime(2026, 1, 2, 3, 4, 5), "text")
    assert used == [expected] * 3  # the label, the date and the time
