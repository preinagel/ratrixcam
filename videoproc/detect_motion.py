#!/usr/bin/env python3

import argparse
import sys
from pathlib import Path
from typing import NamedTuple, cast

import cv2 as cv
import numpy as np
import numpy.typing as npt
from cv2.typing import MatLike

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the repo root, where ratrixcam_utils lives
from ratrixcam_utils import pile_up  # noqa: E402

Scores = npt.NDArray[np.float64]  # one motion score per sampled frame


class Brightness(NamedTuple):
    """How bright the picture of a clip was, over its scored frames. Defined as in
    the calibration program: Y = 0.299 R + 0.587 G + 0.114 B of every second pixel
    in each direction, and its pile_up rule on the histogram of Y."""

    y_mean: float  # mean of the per-frame Y means
    y_p05: float  # 5th and 95th percentiles of the per-frame Y means
    y_p95: float
    bottom_pile_up_share: float  # share of pixels in the pile-up, 0 where none
    top_pile_up_share: float


class BrightnessTally:
    """Accumulates a clip's Brightness over the frames it is given."""

    def __init__(self) -> None:
        self.means: list[float] = []
        self.hist: npt.NDArray[np.float64] = np.zeros(256)  # pixels per level of Y

    def add(self, frame: MatLike) -> None:
        sub = frame[::2, ::2]
        blue, green, red = cv.mean(sub)[:3]  # the frame is BGR
        self.means.append(0.114 * blue + 0.587 * green + 0.299 * red)
        # OpenCV's grey is the same weighting, rounded to a whole level
        grey = cv.cvtColor(sub, cv.COLOR_BGR2GRAY)
        self.hist += np.bincount(np.asarray(grey, dtype=np.uint8).ravel(), minlength=256)

    def result(self) -> Brightness | None:
        """The statistics so far; None before any frame."""
        if not self.means:
            return None
        counts = cast("list[float]", self.hist.tolist())
        total = sum(counts)
        shares = [count / total for count in counts]
        bottom, top = pile_up(shares, "bottom"), pile_up(shares, "top")
        p05, p95 = cast("list[float]", np.percentile(self.means, (5, 95)).tolist())
        return Brightness(
            sum(self.means) / len(self.means),
            p05,
            p95,
            bottom.share if bottom.found else 0.0,
            top.share if top.found else 0.0,
        )


def play_frame(frame: MatLike) -> bool:
    """display frame, exit if 'q' is pressed"""
    cv.imshow("motion detection", frame)
    return cv.waitKey(1) & 0xFF == ord("q")


N_FRAMES_TO_SKIP = 30  # frames used only to stabilize the background model
SAMPLE_EVERY = 10  # analyse every Nth frame
RESIZE_DIVISOR = 3  # frame dimensions divided by this before analysis
MOG2_HISTORY = 600  # number of frames that affect the background model
MOG2_VAR_THRESHOLD = 16  # sensitivity threshold
OPENING_KERNEL = (3, 3)
OVERLAY_STRIP = 0.91  # the recorder's upper text line starts at about 0.917


def motion_scores(
    path: Path | str,
    play_video: bool,
    return_peak: bool = False,
    skip_frames: set[int] | None = None,
    return_skipped: bool = False,
    brightness: list[Brightness] | None = None,
    overlay_strip: float | None = OVERLAY_STRIP,
) -> Scores | tuple[Scores, MatLike | None, int | None] | tuple[Scores, int] | tuple[Scores, MatLike | None, int | None, int]:
    """Per-sampled-frame motion scores for a clip. With return_peak, also returns the
    full-resolution frame that scored highest and its 0-based frame number, for a still
    image of the moment most likely to show an animal.

    A sampled frame whose 0-based number is in skip_frames is neither scored nor fed
    to the background model; its place in the scores holds nan, so that every score
    keeps its position. With return_skipped, the number of sampled frames so
    skipped is returned as one more value, after the others.

    Given a list as brightness, the clip's Brightness over the scored frames is
    appended to it (nothing where no frame is scored); the return is unchanged.

    Motion is not counted in the rows of the mask from overlay_strip (a share of
    the height, from the top) to the bottom, where the recorder burns its text;
    None counts every row. The model and the still take the whole frame."""
    cap = cv.VideoCapture(str(path))

    background_model = cv.createBackgroundSubtractorMOG2(
        history=MOG2_HISTORY, varThreshold=MOG2_VAR_THRESHOLD, detectShadows=False
    )
    kernel = cv.getStructuringElement(cv.MORPH_ELLIPSE, OPENING_KERNEL)

    motion_by_frame: list[float] = []
    frames_read = 0
    n_skipped = 0
    peak_value, peak_frame, peak_frame_number = -1.0, None, None
    peak_frame: MatLike | None
    peak_frame_number: int | None
    tally = BrightnessTally() if brightness is not None else None

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        frames_read += 1

        if frames_read % SAMPLE_EVERY != 0:
            continue

        if skip_frames is not None and frames_read - 1 in skip_frames:
            n_skipped += 1
            # the first frames have no score, so no place to hold
            if frames_read > N_FRAMES_TO_SKIP:
                motion_by_frame.append(np.nan)
            continue

        full_frame = frame
        frame = cv.resize(frame, (frame.shape[1] // RESIZE_DIVISOR, frame.shape[0] // RESIZE_DIVISOR))  # pyright: ignore[reportAny]  # OpenCV frames are untyped arrays

        # the first frames only feed the background model
        if frames_read <= N_FRAMES_TO_SKIP:
            _ = background_model.apply(frame)
            continue

        if tally is not None:
            tally.add(full_frame)

        # (1) background subtraction
        fg_mask = background_model.apply(frame)

        # (2) morphological opening to remove noise
        fg_mask_filt = cv.morphologyEx(fg_mask, cv.MORPH_OPEN, kernel)

        # (3) the score: the fraction of the mask that moved, the text strip
        # left out of the moving pixels
        if overlay_strip is not None:
            fg_mask_filt[round(overlay_strip * len(fg_mask_filt)):] = 0
        value = cv.countNonZero(fg_mask_filt) / fg_mask_filt.size
        motion_by_frame.append(value)
        if return_peak and value > peak_value:
            peak_value, peak_frame, peak_frame_number = value, full_frame.copy(), frames_read - 1

        if play_video and play_frame(fg_mask_filt):
            break

    cap.release()

    if brightness is not None and tally is not None:
        measured = tally.result()
        if measured is not None:
            brightness.append(measured)

    scores = np.asarray(motion_by_frame, dtype=np.float64)
    if return_peak:
        if return_skipped:
            return scores, peak_frame, peak_frame_number, n_skipped
        return scores, peak_frame, peak_frame_number
    if return_skipped:
        return scores, n_skipped
    return scores


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Detect motion in video.")
    _ = parser.add_argument("path", type=Path, help="Path to the video file.")
    _ = parser.add_argument("--play_video", action="store_true", help="Show the motion mask while processing (press 'q' to exit).")
    args = parser.parse_args()

    result = motion_scores(cast(Path, args.path), cast(bool, args.play_video))
    motion_by_frame = result[0] if isinstance(result, tuple) else result
    print(f"motion-99-perc: {np.percentile(motion_by_frame, 99)}")
