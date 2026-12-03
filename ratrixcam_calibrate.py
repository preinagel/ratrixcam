"""Measure the frame rate each camera of a config delivers on its own, one camera at a time,
and write the calibration file the camera program reads at launch.

    python3 ratrixcam_calibrate.py -c <config.json> [-o <calibration.json>] [--discard 30] [--measure 300]

Each camera is opened in the config's order with its requested size and rate, streamed for
`discard` seconds while it settles (its first frames are not what it delivers later), then
measured for `measure` seconds: the rate is the frames that arrived, less one, over the span
from the first to the last, with one frame over that span as its uncertainty, and a gap is
an interval of more than two and a half typical ones (a hole of two or more frames). No
other camera streams meanwhile, so the rate is the camera's own and not what a shared USB
link leaves it. An attempt is abandoned as soon as the camera has delivered no frame for
GIVE_UP_SECONDS (or no first frame in FIRST_FRAME_WAIT), the camera is released and, after
RETRY_PAUSE, tried again, up to ATTEMPTS times: some cameras open and then deliver nothing
in one session out of a dozen or so, and deliver normally in the next (GitHub #47). The
camera program must not be running, and a minute should have passed since it was stopped: a
camera opened within seconds of its release can deliver almost nothing for a while. The
system must list exactly the config's cameras, as for a launch: camera k is OpenCV's index
k only then, so another count stops the calibration before any camera is opened. The file
goes beside the config unless -o says otherwise, and holds an entry for every camera that
delivered frames; a camera that failed every attempt is reported and left out, and the
camera program measures it at launch. A camera's entry holds only for the mode it was made
in; recalibrate after changing a camera, its mode, or its port.

The measurement also records what the camera's picture looked like, in its own automatic
mode, from a frame sampled once a second and the frame that follows it (PictureStatistics
in the entry: Y mean and percentiles, the noise between two adjacent frames, the 256-level
histograms of Y and of each colour channel, and the pile-ups found in them, where the
picture clips at the top or sits on a black floor at the bottom). Measurements only;
nothing here judges a picture."""

import argparse
import math
import os
import re
import statistics
import sys
import time
from datetime import datetime
from typing import Literal, cast

import cv2
import numpy as np
import numpy.typing as npt
from cv2.typing import MatLike

from ratrixcam_naming import camera_name, code_version
from ratrixcam_server import FIRST_FRAME_WAIT, GIVE_UP_SECONDS, measure_camera
from ratrixcam_utils import (
    Calibration,
    CameraCalibration,
    Config,
    PictureStatistics,
    PileUp,
    calibration_path,
    count_video_devices,
    load_settings,
)

DISCARD_SECONDS = 30.0  # the camera streams this long before the measurement starts
MEASURE_SECONDS = 300.0  # the measurement: 9000 frames at 30 fps, a rate good to about a hundredth
ATTEMPTS = 3  # sessions a camera gets before it is left out
RETRY_PAUSE = 5.0  # seconds from a failed session's release to the next attempt, as the supervisor's relaunch delay

# The pile-up rule's parameters (shares of the picture's pixels, and histogram levels).
STRAY = 1e-4  # a level holding less than this share counts as stray pixels
REGION = 16  # the pile-up is looked for within this many levels of the outermost non-stray level
PEAK_HALF = 1  # the pile-up is its peak level +- this many levels (compression smears it)
GAP = 3  # levels between the pile-up and the comparison window
WINDOW = 9  # levels in the comparison window
RATIO = 3.0  # the pile-up's share per level must be at least this many times the window's
MIN_SHARE = 1e-3  # and its total share at least this
EDGE = 32  # a pile-up lies within this many levels of its end (0 or 255): a camera's output range
# ends there, also a reduced one (16-235)
# How the rule was checked before it came here: on synthetic histograms (a pile-up at 244 with
# stray pixels above it, one at 255, smooth pictures with none, a black floor, an almost fully
# clipped picture with no false floor; these are the tests); on lossless live frames of one
# camera model on an eight-camera rig (ceilings found at 253-255 wherever pixels reached the
# top, none on unclipped pictures, black floors at 0-10 on dark settings); and on re-encoded
# recordings of three models over a day of changing room light (each model showed its own
# consistent ceiling, about 242, 237-239 and 252-253 in the recorded video against 244-245,
# 244-245 and 255 live: compression shifts and smears the levels; mid-range "floors" found in
# two frames led to the EDGE limit). Known limits: a small clipped area (under about half a
# percent of the picture) can fall below the thresholds, especially in compressed video; a
# uniform bright surface just inside the ceiling can look like a pile-up; a colour channel can
# clip before Y does, which is why the channels get their own top pile-ups.


def pile_up(hist: list[float], side: Literal["top", "bottom"]) -> PileUp:
    """A pile-up at one end of a histogram (shares per level 0-255, summing to 1), from the
    histogram alone: skip the levels holding less than STRAY from that end inward; within
    REGION levels of the outermost remaining level take the level with the most pixels as the
    peak; the pile-up is the peak +- PEAK_HALF levels, and its share per level is compared
    with the mean share per level of a WINDOW of levels further in, GAP levels away; it is
    found if that ratio is at least RATIO, the band holds at least MIN_SHARE, and the peak
    lies within EDGE levels of its end, so that a uniform patch mid-range is not taken for
    one. The reported share is every pixel at or beyond the band's inner edge."""
    h = list(hist) if side == "top" else list(reversed(hist))

    def level(i: int) -> int:
        return i if side == "top" else 255 - i

    hi = 255
    while hi > 0 and h[hi] < STRAY:
        hi -= 1
    if h[hi] < STRAY:
        return PileUp(found=False)
    region_low = max(0, hi - REGION + 1)
    peak = max(range(region_low, hi + 1), key=lambda i: h[i])
    if peak < 256 - EDGE:
        return PileUp(found=False)
    band = range(max(0, peak - PEAK_HALF), min(255, peak + PEAK_HALF) + 1)
    in_band = sum(h[i] for i in band)
    share = sum(h[band.start :])
    window_high = band.start - GAP
    window = [h[i] for i in range(max(0, window_high - WINDOW + 1), window_high + 1)] if window_high >= 0 else []
    base = sum(window) / len(window) if window else 0.0
    per_level = in_band / len(band)
    ratio = per_level / base if base > 0 else math.inf
    found = ratio >= RATIO and in_band >= MIN_SHARE
    return PileUp(found=found, level=level(peak), edge=level(band.start), share=share, ratio=None if ratio == math.inf else ratio)


PICTURE_SAMPLE_SECONDS = 1.0  # how often the measurement's frames are sampled for the picture statistics


class PictureStats:
    """Accumulates the picture statistics over the frames it is given: every frame of the
    measurement, through measure_camera's on_frame with still_every 0, so that no camera is
    opened twice and nothing is added to the schedule. It samples a frame every `every`
    seconds for the histograms, percentiles and means, and takes the frame that follows the
    sample, its neighbour about a frame interval later, for the noise: the difference between
    two adjacent frames is mostly the sensor's noise, where frames a second apart would show
    the scene's motion. Every other frame costs only a clock check. Every second pixel in each
    direction is used, as in the sandbox where the rule was checked. A frame without three
    channels is skipped."""

    def __init__(self, every: float = PICTURE_SAMPLE_SECONDS) -> None:
        self.every: float = every
        self.next_at: float = 0.0
        self.hist_y: npt.NDArray[np.float64] = np.zeros(256)
        self.hist_c: npt.NDArray[np.float64] = np.zeros((3, 256))
        self.pending: npt.NDArray[np.float32] | None = None  # a sample's Y, waiting for its neighbour
        self.pending_shape: tuple[int, ...] = ()
        self.pixels: int = 0  # in a sampled frame
        self.noises: list[float] = []
        self.rows: list[tuple[float, float, float, float, float]] = []

    def add(self, frame: MatLike) -> None:
        if self.pending is not None:  # the frame after a sample: the noise between the two
            sub8, shape = self._subsampled(frame)
            if len(shape) == 3 and shape[2] == 3 and shape == self.pending_shape:
                self.noises.append(float(cast(np.float64, (self._luminance(sub8) - self.pending).std())) / math.sqrt(2))
            self.pending = None
            return
        now = time.monotonic()
        if now < self.next_at:
            return
        sub8, shape = self._subsampled(frame)
        if len(shape) != 3 or shape[2] != 3:
            return
        self.next_at = now + self.every
        y = self._luminance(sub8)
        self.pending, self.pending_shape = y, shape
        n = self.pixels = y.size
        self.hist_y += np.bincount(np.clip(np.rint(y), 0, 255).astype(np.int64).ravel(), minlength=256) / n
        for k in range(3):
            self.hist_c[k] += np.bincount(sub8[..., k].ravel().astype(np.int64), minlength=256)[:256] / n
        p1, p50, p99 = cast(list[float], np.percentile(y, (1, 50, 99)).tolist())
        self.rows.append((float(cast(np.float64, y.mean())), p1, p50, p99, float(cast(np.float64, y.max()))))

    @staticmethod
    def _subsampled(frame: MatLike) -> tuple[npt.NDArray[np.uint8], tuple[int, ...]]:
        sub8: npt.NDArray[np.uint8] = np.asarray(frame, dtype=np.uint8)[::2, ::2]
        return sub8, cast(tuple[int, ...], sub8.shape)

    @staticmethod
    def _luminance(sub8: npt.NDArray[np.uint8]) -> npt.NDArray[np.float32]:
        sub = sub8.astype(np.float32)
        return 0.114 * sub[..., 0] + 0.587 * sub[..., 1] + 0.299 * sub[..., 2]  # the frame is BGR

    def result(self) -> PictureStatistics | None:
        """The statistics so far; None before any frame."""
        if not self.rows:
            return None
        n = len(self.rows)
        means = [sum(column) / n for column in zip(*self.rows)]
        hist_y = [v / n for v in cast(list[float], self.hist_y.tolist())]  # shares, for the rule
        channels = cast(list[list[float]], self.hist_c.tolist())
        red, green, blue = ([v / n for v in channels[k]] for k in (2, 1, 0))

        def counts(shares: list[float]) -> list[int]:  # pixels per level in a sampled frame, for the file
            return [round(s * self.pixels) for s in shares]

        return PictureStatistics(
            frames=n,
            y_mean=means[0],
            y_p1=means[1],
            y_p50=means[2],
            y_p99=means[3],
            y_max=means[4],
            noise=statistics.median(self.noises) if self.noises else None,
            pixels=self.pixels,
            hist_y=counts(hist_y),
            hist_red=counts(red),
            hist_green=counts(green),
            hist_blue=counts(blue),
            top=pile_up(hist_y, "top"),
            bottom=pile_up(hist_y, "bottom"),
            top_red=pile_up(red, "top"),
            top_green=pile_up(green, "top"),
            top_blue=pile_up(blue, "top"),
        )


def describe_pile_up(p: PileUp) -> str:
    return f"{p.level}: {p.share * 100:.2f} %" if p.found else "none"


def attempt_camera(
    config: Config, index: int, discard: float, measure: float, first_frame_wait: float, give_up_after: float
) -> CameraCalibration | str:
    """One session with the camera at index: open it, let it run for `discard` seconds,
    measure it for `measure` seconds and close it. The entry, or the reason it failed."""
    camera = config.cameras[index]
    name = camera_name(config.subject_prefix, camera.subjID, camera.view)
    width, height, fps = camera.width or config.default_width, camera.height or config.default_height, camera.fps or config.default_fps
    capture = cv2.VideoCapture(index)
    _ = capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    _ = capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    _ = capture.set(cv2.CAP_PROP_FPS, fps)
    if not capture.isOpened():
        return f"did not open at index {index}"
    no_frame = f"no first frame in {first_frame_wait:.0f} s, or none for {give_up_after:.0f} s after that"
    try:
        print(f"  settling for {discard:.0f} s...", flush=True)
        settled = measure_camera(capture, seconds=discard, first_frame_wait=first_frame_wait, give_up_after=give_up_after)
        if settled is None:
            return f"delivered no frame while settling ({no_frame})"
        print(f"  measuring for {measure:.0f} s...", flush=True)
        stats = PictureStats()
        started = time.monotonic()
        measured = measure_camera(  # every frame reaches the accumulator (still_every 0), which samples once a second
            capture, seconds=measure, on_frame=stats.add, still_every=0.0, first_frame_wait=first_frame_wait, give_up_after=give_up_after
        )
        seconds = time.monotonic() - started
    finally:
        capture.release()
    if measured is None:
        return f"stopped delivering during the measurement ({no_frame})"
    if measured.frames < 2:
        return f"delivered {measured.frames} frame(s) in the measurement"
    print(
        f"  {name}: {measured.rate:.3f} fps (uncertainty {measured.uncertainty:.3f}) at {measured.width}x{measured.height}, "
        + f"{measured.frames} frames in {seconds:.1f} s, {measured.gaps} gap(s)"
    )
    if measured.gaps:
        print(f"WARNING: {measured.gaps} hole(s) of two or more frames during camera {name}'s measurement; the rate counts the frames that arrived")
    if (measured.width, measured.height) != (width, height):
        print(f"WARNING: camera {name} delivers {measured.width}x{measured.height}, not the {width}x{height} requested")
    picture = stats.result()
    if picture is not None:
        noise = f"{picture.noise:.2f}" if picture.noise is not None else "-"
        print(
            f"  picture: Y mean {picture.y_mean:.1f}, p1/p50/p99/max {picture.y_p1:.0f}/{picture.y_p50:.0f}/{picture.y_p99:.0f}/{picture.y_max:.0f}, "
            + f"noise {noise}, top pile-up {describe_pile_up(picture.top)}, bottom pile-up {describe_pile_up(picture.bottom)} "
            + f"({picture.frames} frame(s) sampled)"
        )
        channels = [f"{c} at {p.level}" for c, p in (("red", picture.top_red), ("green", picture.top_green), ("blue", picture.top_blue)) if p.found]
        if channels and not picture.top.found:
            print(f"  colour channel pile-up without one in Y: {', '.join(channels)}")
    return CameraCalibration(
        index=index,
        name=name,
        position=camera.position,
        requested_width=width,
        requested_height=height,
        requested_fps=fps,
        width=measured.width,
        height=measured.height,
        rate=measured.rate,
        uncertainty=measured.uncertainty,
        frames=measured.frames,
        seconds=seconds,
        gaps=measured.gaps,
        picture=picture,
    )


def calibrate_camera(
    config: Config,
    index: int,
    discard: float,
    measure: float,
    attempts: int = ATTEMPTS,
    retry_pause: float = RETRY_PAUSE,
    first_frame_wait: float = FIRST_FRAME_WAIT,
    give_up_after: float = GIVE_UP_SECONDS,
) -> CameraCalibration | None:
    """The camera at index, in up to `attempts` sessions `retry_pause` apart, each abandoned
    once the camera has delivered nothing for `give_up_after` seconds (`first_frame_wait`
    for its first frame). The first session's entry; None, after a line per failed session
    and one at the end, when every session failed."""
    camera = config.cameras[index]
    name = camera_name(config.subject_prefix, camera.subjID, camera.view)
    width, height, fps = camera.width or config.default_width, camera.height or config.default_height, camera.fps or config.default_fps
    print(f"Camera {index + 1} of {len(config.cameras)}, {name} at position {camera.position}: requesting {width}x{height} at {fps} fps")
    for attempt in range(1, attempts + 1):
        result = attempt_camera(config, index, discard, measure, first_frame_wait, give_up_after)
        if not isinstance(result, str):
            return result
        print(f"WARNING: camera {name} {result} (attempt {attempt} of {attempts})")
        if attempt < attempts:
            print(f"  trying again in {retry_pause:.0f} s...", flush=True)
            time.sleep(retry_pause)
    print(f"WARNING: camera {name} left out of the calibration after {attempts} attempt(s); the camera program measures it at launch")
    return None


def calibrate(
    config: Config, config_file: str, discard: float, measure: float, attempts: int = ATTEMPTS, retry_pause: float = RETRY_PAUSE
) -> Calibration:
    """Every camera of the config in turn; the Calibration to write."""
    entries = [calibrate_camera(config, index, discard, measure, attempts, retry_pause) for index in range(len(config.cameras))]
    return Calibration(
        calibrated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        code_version=code_version(),
        config_file=os.path.basename(config_file),
        cameras=[entry for entry in entries if entry is not None],
    )


NUMBER_LIST = re.compile(r"\[\s+((?:-?\d+(?:\.\d+)?,\s+)*-?\d+(?:\.\d+)?)\s+\]")  # an indented JSON list of numbers


def calibration_json(calibration: Calibration) -> str:
    """The file's text: indented, but with each list of numbers on one line, since the four
    histograms of a camera are 1,024 values and would otherwise take a line each."""
    text = calibration.model_dump_json(indent=2)
    return NUMBER_LIST.sub(lambda m: "[" + re.sub(r",\s+", ", ", m.group(1)) + "]", text) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="ratrixcam frame-rate calibration, one camera at a time")
    _ = parser.add_argument("-c", "--config", type=str, required=True, help="the camera config file")
    _ = parser.add_argument("-o", "--output", type=str, default=None, help="where to write the calibration; by default beside the config")
    _ = parser.add_argument("--discard", type=float, default=DISCARD_SECONDS, help="seconds each camera streams before its measurement")
    _ = parser.add_argument("--measure", type=float, default=MEASURE_SECONDS, help="seconds each camera is measured for")
    args = vars(parser.parse_args())
    config_file: str = args["config"]  # pyright: ignore[reportAny]  # argparse hands back Any
    output: str = args["output"] or calibration_path(config_file)
    discard: float = args["discard"]  # pyright: ignore[reportAny]  # argparse hands back Any
    measure: float = args["measure"]  # pyright: ignore[reportAny]  # argparse hands back Any

    config = load_settings(config_file)
    if config is None:
        return 1
    n = len(config.cameras)
    counted = count_video_devices(set())
    if counted is None:
        print("ERROR: the cameras could not be counted; nothing is calibrated")
        return 1
    if counted != n:
        print(
            f"ERROR: {counted} camera(s) counted, {n} configured: camera k is index k only when the counts match; "
            + "connect, disconnect or configure cameras until they do, then run again"
        )
        return 1
    print(f"Calibrating {n} camera(s), about {n * (discard + measure + FIRST_FRAME_WAIT) / 60:.0f} min in all; the camera program must not be running")
    print("A minute should have passed since the camera program was stopped: a camera reopened sooner can deliver almost nothing for a while")
    calibration = calibrate(config, config_file, discard, measure, ATTEMPTS, RETRY_PAUSE)
    try:
        with open(output, "w") as f:
            _ = f.write(calibration_json(calibration))
    except OSError as e:
        print(f"ERROR: cannot write the calibration file {output}: {e.strerror or e}")
        return 1
    missing = n - len(calibration.cameras)
    print(f"Calibration of {len(calibration.cameras)} camera(s) written to {output}" + (f"; {missing} camera(s) left out, see the warnings above" if missing else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
