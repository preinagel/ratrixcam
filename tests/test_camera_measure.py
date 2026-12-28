"""measure_camera: what a camera really delivers at launch, counted from its frames, next
to what the driver reports; the writer is opened with the measured values. RateWatch: a
camera whose clips depart from that rate during the run is reported once."""

import os
import time
from typing import TYPE_CHECKING, cast

import numpy as np
import numpy.typing as npt
import pytest

from ratrixcam_naming import frame_times_filename

if TYPE_CHECKING:  # the real module for the checker; at run time the suite skips without OpenCV
    import cv2

    import ratrixcam_server as server
else:
    server = pytest.importorskip("ratrixcam_server")
    cv2 = pytest.importorskip("cv2")


class FakeCapture:
    """Frames of a given size at a given rate, as cv2.VideoCapture.read() would hand them
    out: each read blocks until the next frame is due. `repeat` makes every frame come back
    a second time, as a backend handing out its latest frame again. `silences` maps a frame
    number to seconds of silence after it, during which the frames are lost: a read blocks
    until the silence ends, or comes back empty after a second, as the backend's does."""

    def __init__(
        self, fps: float, width: int, height: int, reported: tuple[float, int, int] = (0.0, 0, 0),
        repeat: bool = False, frames: int | None = None, drop_every: int = 0, silences: dict[int, float] | None = None,
    ):
        self.interval: float = 1 / fps
        self.drop_every: int = drop_every  # every n-th frame is lost, as when the reader was busy
        self.width: int = width
        self.height: int = height
        self.reported: tuple[float, int, int] = reported
        self.repeat: bool = repeat
        self.frames_left: int | None = frames
        self.silences: dict[int, float] = silences or {}
        self.silent_until: float | None = None
        self.n: int = 0
        self.next_at: float = time.monotonic()
        self.last: npt.NDArray[np.uint8] | None = None

    def get(self, prop: int) -> float:
        import cv2

        return {cv2.CAP_PROP_FPS: self.reported[0], cv2.CAP_PROP_FRAME_WIDTH: self.reported[1], cv2.CAP_PROP_FRAME_HEIGHT: self.reported[2]}[prop]

    def read(self):
        if self.frames_left is not None and self.frames_left <= 0:
            time.sleep(self.interval)
            return False, None
        if self.silent_until is not None:
            remaining = self.silent_until - time.monotonic()
            if remaining > 1.0:  # the backend blocks for about a second, then gives up on this read
                time.sleep(1.0)
                return False, None
            if remaining > 0:  # a shorter silence is only a late frame: the read blocks until it comes
                time.sleep(remaining)
            self.silent_until = None
        if self.repeat and self.last is not None and self.n % 2 == 1:
            self.n += 1
            return True, self.last  # the same frame again, at once
        delay = self.next_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_at += self.interval
        self.n += 1
        if self.drop_every and self.n % self.drop_every == 0:
            self.next_at += self.interval  # that frame went by unread
        if self.n in self.silences:
            self.silent_until = time.monotonic() + self.silences[self.n]
            self.next_at += self.silences[self.n]  # the frames of the silence are gone
        if self.frames_left is not None:
            self.frames_left -= 1
        self.last = np.full((self.height, self.width, 3), self.n % 256, dtype=np.uint8)
        return True, self.last


def capture(fake: FakeCapture) -> cv2.VideoCapture:
    """The stand-in handed to measure_camera, which only calls read() and get()."""
    return cast(cv2.VideoCapture, cast(object, fake))


def test_the_rate_and_size_come_from_the_frames_not_the_driver():
    cap = capture(FakeCapture(fps=50, width=64, height=48, reported=(30.0, 640, 480)))
    m = server.measure_camera(cap, seconds=0.5)
    assert m is not None
    assert 45 <= m.fps <= 55
    assert round(m.rate) == m.fps  # the unrounded rate is kept beside the label
    assert (m.width, m.height) == (64, 48)
    assert (m.reported_fps, m.reported_width, m.reported_height) == (30.0, 640, 480)
    assert m.frames >= 20


def test_a_frame_handed_back_twice_is_counted_once():
    cap = capture(FakeCapture(fps=50, width=64, height=48, repeat=True))
    m = server.measure_camera(cap, seconds=0.5)
    assert m is not None
    assert 45 <= m.fps <= 55


def test_no_frame_at_all_is_none():
    cap = capture(FakeCapture(fps=50, width=64, height=48, frames=0))
    assert server.measure_camera(cap, seconds=0.2, first_frame_wait=0.2) is None


def test_a_camera_that_stops_delivering_is_given_up_on_only_when_asked():
    cap = capture(FakeCapture(fps=50, width=64, height=48, frames=10))  # ten frames, then silence
    started = time.monotonic()
    assert server.measure_camera(cap, seconds=3.0, first_frame_wait=0.2, give_up_after=0.3) is None
    assert time.monotonic() - started < 1.5  # abandoned at the give-up, not at the 3-s deadline
    cap = capture(FakeCapture(fps=50, width=64, height=48, frames=10))
    m = server.measure_camera(cap, seconds=0.6, first_frame_wait=0.2)  # the server's warm-up: runs to its deadline as before
    assert m is not None and m.frames == 10


def test_the_first_frame_is_awaited_for_its_own_allowance():
    fake = FakeCapture(fps=50, width=64, height=48)
    fake.next_at += 0.4  # a slow starter: the first frame comes after 0.4 s
    m = server.measure_camera(capture(fake), seconds=0.3, first_frame_wait=1.0)
    assert m is not None and 45 <= m.fps <= 55


def test_a_single_frame_gives_a_size_but_no_rate():
    cap = capture(FakeCapture(fps=50, width=64, height=48, frames=1))
    m = server.measure_camera(cap, seconds=0.2, first_frame_wait=0.2)
    assert m is not None
    assert m.fps == 0 and (m.width, m.height) == (64, 48) and m.frames == 1  # the server treats a rate of 0 as no camera


def test_a_frame_is_handed_out_for_the_still_at_the_given_interval():
    cap = capture(FakeCapture(fps=50, width=64, height=48))
    stills: list[tuple[int, ...]] = []
    m = server.measure_camera(cap, seconds=0.5, on_frame=lambda f: stills.append(np.shape(f)), still_every=0.1)
    assert m is not None
    assert 4 <= len(stills) <= 6  # one at the first frame, then every 0.1 s of a 0.5 s warm-up
    assert stills[0] == (48, 64, 3)


def test_frames_the_reader_missed_lower_the_rate_as_the_clips_would_hold_them():
    cap = capture(FakeCapture(fps=50, width=64, height=48, drop_every=4))  # a quarter of the frames lost
    m = server.measure_camera(cap, seconds=0.5)
    assert m is not None
    assert 34 <= m.fps <= 41  # three quarters of 50: the frames that arrive, not the camera's clock


def test_the_rate_counts_the_frames_over_the_span_and_its_uncertainty_is_one_frame():
    rate, uncertainty, gaps = server.rate_from_intervals([0.02] * 50)  # 51 frames over 1 s
    assert abs(rate - 50) < 1e-9 and abs(uncertainty - 1.0) < 1e-9 and gaps == 0
    rate, uncertainty, _ = server.rate_from_intervals([1 / 30] * 90)  # a 3-s warm-up at 30 fps
    assert abs(rate - 30) < 1e-9 and abs(uncertainty - 1 / 3) < 1e-9


def test_a_missed_frame_lowers_the_rate_and_only_a_longer_hole_is_a_gap():
    rate, _, gaps = server.rate_from_intervals([0.02] * 50 + [0.04])  # one frame missing, or the host's pacing pause
    assert abs(rate - 51 / 1.04) < 1e-9 and gaps == 0
    rate, _, gaps = server.rate_from_intervals([0.02] * 50 + [0.06])  # two frames missing: a hole
    assert abs(rate - 51 / 1.06) < 1e-9 and gaps == 1
    assert server.GAP_THRESHOLD == 2.5  # the same line the server fills a hole from


def test_a_single_interval_has_a_rate_whose_uncertainty_is_itself():
    rate, uncertainty, gaps = server.rate_from_intervals([0.025])
    assert rate == 40 and uncertainty == rate and gaps == 0
    assert server.rate_from_intervals([]) == (0.0, 0.0, 0)  # fewer than two frames: nothing to count


# ------------------------------------------------- the frame count of each clip against the camera's rate

def calibrated(fps: float, uncertainty: float = 0.004) -> server.Rate:
    return server.Rate(fps, uncertainty, "the test")

def test_the_rig_is_settled_once_the_last_camera_has_started_its_second_clip():
    from ratrixcam_utils import CAMERA_LAUNCH_PAUSE

    launch = CAMERA_LAUNCH_PAUSE
    first_clip = server.FIRST_FRAME_WAIT + server.WARM_UP_SECONDS  # what a camera spends before its first clip
    # the first of seven cameras, 60-s clips: the last camera starts six pauses later
    assert server.rig_settled_at(1000.0, 0, 7, 60) == 1000.0 + 6 * launch + first_clip + 60
    # the last camera: nobody launches after it
    assert server.rig_settled_at(1000.0, 6, 7, 60) == 1000.0 + first_clip + 60
    # a one-camera rig with 10-minute clips: its own second clip
    assert server.rig_settled_at(1000.0, 0, 1, 600) == 1000.0 + first_clip + 600


def test_rate_watch_leaves_the_clips_before_the_rig_settled_alone():
    watch = server.RateWatch("cam1", calibrated(30.0), settled_at=1120.0)
    assert watch.clip_closed(1497, 60.0, clip_started=1000.0) is None  # the ragged launch clips
    assert watch.clip_closed(1497, 60.0, clip_started=1060.0) is None
    assert watch.clip_closed(1497, 60.0, clip_started=1120.0) is not None


def test_a_steady_camera_holds_one_of_two_adjacent_counts():
    watch = server.RateWatch("cam1", calibrated(29.6), settled_at=0.0)  # the opening frame plus 29.6 x 60.03 = 1777.9 frames expected
    assert watch.clip_closed(1778, 60.03, clip_started=10.0) is None  # the boundary fell after a frame
    assert watch.clip_closed(1777, 60.03, clip_started=70.0) is None  # or before it
    assert watch.clip_closed(1776, 60.03, clip_started=130.0) is not None  # any other count is a departure
    assert watch.clip_closed(1779, 60.03, clip_started=190.0) is not None


def test_rate_watch_says_a_departure_once_and_the_return_once():
    watch = server.RateWatch("cam1", calibrated(29.6), settled_at=100.0)
    assert watch.clip_closed(1778, 60.03, clip_started=120.0) is None  # its own rate
    warning = watch.clip_closed(1497, 60.03, clip_started=180.0)
    assert warning == "WARNING: cam1 delivered 1497 frames in 60.0 s, vs. 1778 expected at 29.60 fps"
    assert watch.clip_closed(1497, 60.03, clip_started=240.0) is None  # still low: silent
    assert watch.clip_closed(1777, 60.03, clip_started=300.0) == "cam1 delivers 29.60 fps again"
    assert watch.clip_closed(1778, 60.03, clip_started=360.0) is None
    assert watch.clip_closed(1497, 60.03, clip_started=420.0) is not None  # a second departure is said again
    over = server.RateWatch("cam2", calibrated(29.6), settled_at=0.0).clip_closed(1900, 60.03, clip_started=10.0)
    assert over == "WARNING: cam2 delivered 1900 frames in 60.0 s, vs. 1778 expected at 29.60 fps"  # the same line either way


def test_an_uncalibrated_rate_widens_the_budget_by_its_uncertainty():
    # a rate measured in a 3-s warm-up is good to a third of a frame per second: twenty frames over a minute
    quick = server.RateWatch("cam1", server.Rate(30.1, 1 / 3, "the launch measurement"), settled_at=0.0)
    assert quick.budget(60.0) == 1 + 20.0
    assert quick.clip_closed(1800, 60.0, clip_started=10.0) is None  # six frames short: within the budget
    assert quick.clip_closed(1704, 60.0, clip_started=70.0) is not None  # a hundred short: a departure
    exact = server.RateWatch("cam1", calibrated(30.1, 0.0), settled_at=0.0)
    assert exact.budget(60.0) == 1


def test_rate_watch_ignores_an_empty_clip():
    watch = server.RateWatch("cam1", calibrated(30.0), settled_at=0.0)
    assert watch.clip_closed(0, 0.0, clip_started=120.0) is None
    assert watch.summary() == "camera cam1: no clip was compared with its 30.00 fps"


def test_the_shutdown_tally_counts_every_short_clip_not_only_the_one_that_was_said():
    watch = server.RateWatch("cam1", calibrated(30.55), settled_at=100.0)
    assert watch.clip_closed(1834, 60.0, clip_started=10.0) is None  # before the rig settled: not compared
    assert watch.clip_closed(1834, 60.0, clip_started=120.0) is None  # at its rate (the opening frame plus 1833 expected)
    assert watch.clip_closed(1825, 60.0, clip_started=180.0) is not None  # 9 short: said
    assert watch.clip_closed(1820, 60.0, clip_started=240.0) is None  # 14 short: silent, but counted
    assert watch.clip_closed(1833, 60.0, clip_started=300.0) is not None  # back, at the other valid count
    assert watch.clip_closed(1840, 60.0, clip_started=360.0) is not None  # 6 over: said
    assert watch.summary() == "camera cam1: 2 of 5 clips short of its 30.55 fps, 23 frames in all, largest shortfall 14, 1 clip(s) over"
    steady = server.RateWatch("cam2", calibrated(29.6), settled_at=0.0)
    for n, start in ((1778, 10.0), (1777, 70.0), (1778, 130.0)):
        assert steady.clip_closed(n, 60.03, clip_started=start) is None
    assert steady.summary() == "camera cam2: all 3 clips at its 29.60 fps"


# ------------------------------------------------- the frame-time file beside each clip

def test_frame_times_go_beside_the_clip_one_line_per_frame(tmp_path: object):
    path = os.path.join(str(tmp_path), frame_times_filename("rat1_cam1_20261119_10-00-00.mp4"))
    assert path.endswith("rat1_cam1_20261119_10-00-00_frames.csv")
    times = server.FrameTimes(path)
    times.add(0, 1763550000.123456, 0.0310, 0.0021)
    times.add_filler(1, 1763550000.157, "duplicate")  # the slot no frame arrived in, at its nominal time
    times.add_filler(2, 1763550000.190, "blank")
    times.add(3, 1763550000.256789, 0.0333, 0.0019)
    times.close()
    with open(path) as f:
        lines = f.read().splitlines()
    assert lines[0] == "frame,arrived,waited_s,worked_s,kind,y_mean,dropped"
    assert len(lines) == 5 and lines[1].startswith("0,") and lines[1].endswith(",0.0310,0.0021,frame,,0")  # no still: empty y_mean
    assert lines[2].endswith(",,,duplicate,,") and lines[3].endswith(",,,blank,,")  # no wait, no work, no luminance, no count
    assert lines[4].split(",")[1].endswith(".256789")  # the arrival to the microsecond


def test_the_mean_is_rounded_to_a_decimal_and_the_dropped_count_written_whole(tmp_path: object):
    path = os.path.join(str(tmp_path), "x_frames.csv")
    times = server.FrameTimes(path)
    # a black frame's mean is 0.0, not an empty field
    for n, (y_mean, dropped) in enumerate(((0.0, 0), (0.04, 1), (99.96, 30), (254.96, 1234567), (None, 1234567))):
        times.add(n, 1763550000.0 + n, 0.03, 0.002, y_mean=y_mean, dropped=dropped)
    times.close()
    with open(path) as f:
        fields = [line.split(",") for line in f.read().splitlines()[1:]]
    assert [row[5:] for row in fields] == [
        ["0.0", "0"], ["0.0", "1"], ["100.0", "30"], ["255.0", "1234567"], ["", "1234567"],
    ]


# ------------------------------------------------- StallEpisodes at the edges of its window and limit

def test_an_episode_opens_past_the_limit_not_at_it():
    episodes = server.StallEpisodes("cam", 30.0)
    assert episodes.limit == 90  # a tenth of the 900 frames due in 30 s
    assert episodes.fillers(90, 1000.0) is None
    opening = episodes.fillers(1, 1000.0 + 1 / 30)  # the next slot of the same hole
    assert opening is not None and "91 lost in the last 30 s in 1 holes" in opening


def test_fillers_leave_the_window_once_it_has_passed_since_the_last_of_them():
    episodes = server.StallEpisodes("cam", 30.0)
    assert episodes.fillers(60, 1000.0) is None
    assert episodes.fillers(60, 1030.0) is None  # exactly the window later: the first 60 are out
    # a call counts whole until its last filler is out, even though the first
    # ones of this hole (from 1028 s) are older than the window at 1059.5 s
    opening = episodes.fillers(60, 1059.5)
    assert opening is not None and "120 lost in the last 30 s in 2 holes" in opening


def test_a_tick_without_an_episode_says_nothing():
    episodes = server.StallEpisodes("cam", 30.0)
    assert episodes.tick(1000.0) is None  # before any filler
    assert episodes.fillers(60, 1000.0) is None
    assert episodes.tick(2000.0) is None  # fillers, but too few for an episode


def test_an_episode_is_over_exactly_a_window_after_its_last_filler_and_the_next_starts_from_nothing():
    episodes = server.StallEpisodes("cam", 30.0)
    assert episodes.fillers(120, 1000.0) is not None
    assert episodes.tick(1029.9) is None
    assert episodes.tick(1030.0) == "Cam_server: camera cam stall episode over: 120 frames lost over 4.0 s in 1 holes"
    assert episodes.fillers(91, 1100.0) is not None
    assert episodes.fillers(30, 1105.0) is None  # said already
    # its own fillers, holes and start: none of the first episode's
    assert episodes.tick(1135.0) == "Cam_server: camera cam stall episode over: 121 frames lost over 8.0 s in 2 holes"


def test_a_frame_time_file_that_cannot_be_opened_is_reported_and_skipped(tmp_path: object, capsys: pytest.CaptureFixture[str]):
    times = server.FrameTimes(os.path.join(str(tmp_path), "no_such_folder", "x_frames.csv"))
    times.add(0, 1763550000.0, 0.03, 0.002)  # nothing to write to, nothing raised
    times.close()
    assert "WARNING: could not open the frame-time file x_frames.csv" in capsys.readouterr().out
