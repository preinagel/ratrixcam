#!/usr/bin/env python3 -u

import argparse
import concurrent.futures
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from pprint import pprint
from typing import TextIO, cast

import cv2
import detect_motion
import numpy as np
import numpy.typing as npt
from cv2.typing import MatLike

from classify import (
    ACTION_COPY,
    LOG_FIELDS,
    STATUS_COMPRESSED,
    STATUS_COPIED,
    STATUS_ERROR,
    STATUS_MISSING_SOURCE,
    STATUS_NOT_ATTEMPTED,
    STATUS_OUTPUT_INVALID,
    Logger,
    SkipFile,
    classify_file,
)
from manifest import (
    DEFAULT_CRF,
    SUMMARY_FILENAME,
    ManifestError,
    ManifestRow,
    SummaryRow,
    read_manifests,
    summarize_by_subject_and_view,
    write_summary,
)
from progress import Progress, RepeatedLines, run_timing
from util import build_output_path, code_version, file_lock, get_codec_nframes, shorten

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the repo root, where ratrixcam_naming lives
from ratrixcam_naming import frame_times_filename  # noqa: E402

# NON-NEGOTIABLE HARDWIRED CONSTANTS DEFINED HERE
# connectivity-loss handling: if the input/output root becomes unreachable (e.g. a
# network-mounted volume drops), retry fast at first, then patiently, before giving up --
# rather than spinning through the rest of the file list failing on every single file
CONNECTIVITY_FAST_RETRY_SECONDS = 10
CONNECTIVITY_FAST_RETRY_COUNT = 6  # 1 minute total
CONNECTIVITY_SLOW_RETRY_SECONDS = 600  # 10 minutes
CONNECTIVITY_TOTAL_TIMEOUT_HOURS = 10

VIDEO_CODEC = "libx264"
PIX_FMT = "yuv420p"
# aggressive compression for videos with no motion, if motion detection is
# used: 40 makes them a few percent of a CRF 25 file; inherited from the lab's
# first videoproc, the exact value not derived
CRF_NO_MOTION = 40
GOP_NO_MOTION = 1800  # group of pictures: keyframe interval for aggressive compression of no-motion videos
# the values --crf and --crf_for accept: libx264's range for 8-bit video
CRF_MIN, CRF_MAX = 0, 51

# an encode is written under the clip's name plus this suffix, and renamed once
# it has passed its checks; the name does not end as a video's does, so nothing
# that looks for clips takes it for one
PARTIAL_SUFFIX = ".part"
# ffmpeg cannot tell the container from a name ending in PARTIAL_SUFFIX: it is
# named from the clip's own extension, mp4 for one not listed here
CONTAINER_BY_EXTENSION = {".mp4": "mp4", ".mov": "mov", ".avi": "avi", ".mkv": "matroska"}

# motion review: material kept so a no-motion classification can be checked before the raw
# clip is deleted (see --motion_review)
NO_MOTION_STILLS_DIRNAME = "no_motion_stills"
MOTION_REVIEW_FILENAME = "motion_review.csv"
MOTION_REVIEW_FIELDS = [
    "clip_filename",
    "output_path",
    "motion_max",
    "n_frames_over_threshold",
    "motion_perc",
    "peak_frame_number",
    "still_path",
]

INDEX_FIELDS = [
    "run_id", "subjects", "range_start", "range_end", "n_streams", "n_files", "motion_detection", "motion_threshold",
]


def index_row(
    run_id: str, summary: list[SummaryRow], motion_detection: bool | None = None, motion_threshold: float | None = None
) -> dict[str, object]:
    """The one-line summary of a run that goes into index.csv. The scope columns derive from
    the run folder's summary_by_subj_and_view.csv (see rebuild_index.py); the motion columns
    are a compression run's settings, blank for a confirm run."""
    starts = [str(s["start"]) for s in summary if s["start"]]
    ends = [str(s["end"]) for s in summary if s["end"]]
    return {
        "run_id": run_id,
        "subjects": "_".join(sorted({str(s["subjID"]) for s in summary})),
        "range_start": min(starts) if starts else "",
        "range_end": max(ends) if ends else "",
        "n_streams": len(summary),
        "n_files": sum(int(s["file_count"]) for s in summary),
        "motion_detection": "" if motion_detection is None else motion_detection,
        "motion_threshold": "" if motion_threshold is None else motion_threshold,
    }


def append_index_row(
    index_path: Path, run_id: str, summary: list[SummaryRow], motion_detection: bool | None = None, motion_threshold: float | None = None
) -> bool:
    """Append one summary line for this run to the top-level run index (creating it with a
    header on first use), so later lookups don't require opening every run's own folder.
    Locked so concurrent runs sharing the same output root, on one or several machines,
    can't interleave writes or duplicate the header row. Returns False (after a warning)
    if the index stayed locked for the whole timeout; the run itself continues, since its
    own folder is the complete record and the index can be rebuilt from it."""
    index_path.parent.mkdir(parents=True, exist_ok=True)
    row = index_row(run_id, summary, motion_detection, motion_threshold)
    lock_path = index_path.with_suffix(index_path.suffix + ".lock")
    try:
        with file_lock(lock_path):
            is_new = not index_path.exists()
            with open(index_path, "a", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=INDEX_FIELDS)
                if is_new:
                    writer.writeheader()
                writer.writerow(row)
        return True
    except TimeoutError as e:
        print(
            f"WARNING: {e}; this run is recorded only in its own folder "
            + "(run rebuild_index.py to regenerate index.csv later)"
        )
        return False


def append_motion_timeseries(path: Path, clip_filename: str, motion_by_frame: detect_motion.Scores) -> None:
    """Append one clip's per-sampled-frame motion values as a single row (clip filename,
    then the values space-separated, 4 significant digits), so per-frame activity (e.g. for
    an occupancy timeline or picking high-activity sub-clips) survives past the single
    found_motion/motion_perc summary in the per-file log. detect_motion.py scores every
    SAMPLE_EVERY-th frame after the first N_FRAMES_TO_SKIP, so value i is the score of 0-based
    frame N_FRAMES_TO_SKIP + SAMPLE_EVERY*(i+1) - 1, the numbering peak_frame_number uses.
    A sampled filler frame (see read_filler_frames) is not scored: its value is written as
    nan, so every value keeps its position.
    Read back with `[float(x) for x in row['motion_values'].split()]`."""
    is_new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", newline="") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow(["clip_filename", "motion_values"])
        writer.writerow([clip_filename, " ".join(f"{value:.4g}" for value in motion_by_frame)])  # pyright: ignore[reportAny]  # numpy yields untyped scalars


def save_peak_still(stills_dir: Path, clip_filename: str, frame: MatLike, frame_number: int) -> Path:
    """JPEG of the sampled frame that scored highest in a clip classified no-motion, so the
    classification can be checked by eye before the raw clip is deleted."""
    stills_dir.mkdir(parents=True, exist_ok=True)
    path = stills_dir / f"{Path(clip_filename).stem}_frame{frame_number}.jpg"
    _ = cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return path


def append_motion_review_row(path: Path, row: dict[str, object]) -> None:
    """One row per no-motion clip with at least one sampled frame at or above the threshold."""
    is_new = not path.exists()
    with open(path, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=MOTION_REVIEW_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow(row)


class TeeStream:
    """File-like object that forwards each write to multiple underlying streams, so
    output reaches all of them (e.g. the live terminal and a log file) at once."""

    def __init__(self, *streams: TextIO):
        self.streams: tuple[TextIO, ...] = streams

    def write(self, data: str) -> None:
        for stream in self.streams:
            _ = stream.write(data)

    def flush(self) -> None:
        for stream in self.streams:
            stream.flush()


def start_terminal_log(log_path: Path) -> io.TextIOWrapper:
    """Duplicate everything printed via print()/sys.stdout/sys.stderr to both the live
    terminal and a log file, so a run's terminal output is preserved after the fact. Only
    captures Python-level output -- messages written directly by native libraries (e.g.
    OpenCV) bypass Python's stream objects and won't reach the log file."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    terminal_out, terminal_err = sys.__stdout__, sys.__stderr__
    assert terminal_out is not None and terminal_err is not None  # None only when there is no console at all
    # force line buffering so live output and the log file don't lag behind what's
    # actually been printed
    for stream in (terminal_out, terminal_err):
        stream.reconfigure(line_buffering=True)
    log_file = open(log_path, "a", buffering=1)
    sys.stdout = TeeStream(terminal_out, log_file)
    sys.stderr = TeeStream(terminal_err, log_file)
    return log_file

def write_settings(run_metadata_dir: Path, settings: dict[str, object]) -> None:
    """The settings the run is processed with, saved as settings.json in its metadata folder."""
    with open(run_metadata_dir / "settings.json", "w") as f:
        json.dump(settings, f, indent=2, default=str)
        _ = f.write("\n")

# a dropped network mount commonly makes exists() hang on a stale handle rather than
# raise -- bound the check with a timeout via a worker thread so a hang can't block the
# fast/slow retry schedule below indefinitely. A persistent small pool (rather than one
# throwaway executor per call) avoids spinning up a new OS thread on every reachability
# check; a hung check's thread is simply abandoned (leaked) rather than joined.
_REACHABILITY_CHECK_TIMEOUT_SECONDS = 5
_reachability_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="reachability-check"
)


def _is_reachable(path: Path) -> bool:
    future = _reachability_executor.submit(path.exists)
    try:
        return future.result(timeout=_REACHABILITY_CHECK_TIMEOUT_SECONDS)
    except (OSError, concurrent.futures.TimeoutError):
        return False


def wait_for_connectivity(input_root: Path, output_root: Path) -> bool:
    """Block until both roots are reachable again (e.g. a network-mounted volume that
    dropped has been restored), retrying fast at first then patiently. Returns True once
    reachable (immediately, if it already was); returns False if still unreachable after
    the full timeout, in which case the caller should abort rather than keep trying files
    that can't possibly succeed."""
    if _is_reachable(input_root) and _is_reachable(output_root):
        return True

    print(f"WARNING: {input_root} or {output_root} is unreachable -- pausing and retrying")
    deadline = time.time() + CONNECTIVITY_TOTAL_TIMEOUT_HOURS * 3600

    for _ in range(CONNECTIVITY_FAST_RETRY_COUNT):
        time.sleep(CONNECTIVITY_FAST_RETRY_SECONDS)
        if _is_reachable(input_root) and _is_reachable(output_root):
            print("Connectivity restored, resuming")
            return True

    while time.time() < deadline:
        time.sleep(CONNECTIVITY_SLOW_RETRY_SECONDS)
        if _is_reachable(input_root) and _is_reachable(output_root):
            print("Connectivity restored, resuming")
            return True

    return False


def failure_reason(error: BaseException) -> str:
    """An error's message without the file names, which an OSError's text ends
    with: what the failures of many files have in common."""
    if isinstance(error, OSError) and error.strerror:
        return f"[Errno {error.errno}] {error.strerror}"
    return str(error)


def copy_file(in_file: Path, out_file: Path, max_retries: int = 5, repeats: RepeatedLines | None = None) -> None:
    """
    Copy a file, retrying up to max_retries times if it fails.
    Raises an exception if all attempts fail, its cause the last attempt's error.
    With `repeats`, the warnings of failed attempts are limited per reason.
    """
    retry_pause: float = 0.1  # seconds between attempts
    out_file.parent.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None

    for attempt in range(1, max_retries + 1):
        try:
            _ = shutil.copy2(in_file, out_file)
            if out_file.exists() and out_file.is_file():
                return
        except Exception as e:
            last_error = e
            warning = (
                f"WARNING: Failed to copy {in_file} to {out_file} (attempt {attempt}/{max_retries}), retrying in {retry_pause} seconds: {e}"
            )
            if repeats is None:
                print(warning)
            else:
                repeats.say(f"copy attempt failed: {failure_reason(e)}", warning, file=out_file)
            time.sleep(retry_pause)
    raise RuntimeError(f"Failed to copy {in_file} to {out_file} after {max_retries} attempts") from last_error


def copy_frame_times(input_path: Path, output_path: Path, logger: Logger, repeats: RepeatedLines | None = None) -> None:
    """Copy the clip's frame-time file, where there is one beside the source, to beside the
    output: it is the clip's companion wherever the clip goes. A copy that fails is a warning
    on the clip's log row and the terminal, not an error: the clip's own outcome stands, and
    the raw file is safe, since the deletion step removes a frame-time file only when its copy
    sits beside the destination clip."""
    sidecar = input_path.with_name(frame_times_filename(input_path.name))
    if not sidecar.is_file():
        return
    try:
        copy_file(sidecar, output_path.with_name(sidecar.name), repeats=repeats)
    except Exception as e:
        logger.error = f"WARNING: frame-time file not copied ({e})"
        warning = f"    WARNING: frame-time file not copied beside it: {e}"
        if repeats is None:
            print(warning)
        else:
            cause = e.__cause__
            why = "no copy after all attempts" if cause is None else failure_reason(cause)
            repeats.say(f"frame-time file not copied beside it: {why}", warning)
        return
    print("    frame-time file copied beside it")


@dataclass
class MotionResult:
    motion_perc: float
    found_motion: bool
    detection_time: float
    fract_frames_exceeding: float
    motion_by_frame: npt.NDArray[np.float64]
    motion_max: float
    n_frames_over_threshold: int
    peak_frame: MatLike | None
    peak_frame_number: int | None
    motion_k: int  # the clip is judged on its motion_k-th highest scored frame
    filler_frames_skipped: int = 0  # sampled frames left unscored as filler
    brightness: detect_motion.Brightness | None = None  # of the scored frames


class CompressionLogger(Logger):
    """The compression log: the shared columns, then those of this tool alone."""

    motion_k: int | None = None
    filler_frames_skipped: int | None = None
    # the fields of detect_motion.Brightness, as written to the log
    y_mean: str | None = None
    y_p05: str | None = None
    y_p95: str | None = None
    bottom_pile_up_share: str | None = None
    top_pile_up_share: str | None = None

    def __init__(self, log_path: Path, action_items_path: Path):
        own_fields = ["motion_k", "filler_frames_skipped", *detect_motion.Brightness._fields]
        super().__init__(log_path, action_items_path, [*LOG_FIELDS, *own_fields])


FILLER_KINDS = ("duplicate", "blank")  # frame-time file kinds of the recorder's hole fillers


def read_filler_frames(input_path: Path) -> set[int] | None:
    """The 0-based numbers of the clip's filler frames, from the frame-time file beside
    it. None where there is no such file, or (after a warning) where it cannot be read.
    A last line without its line ending was cut off in writing and is ignored."""
    sidecar = input_path.with_name(frame_times_filename(input_path.name))
    if not sidecar.is_file():
        return None
    try:
        with open(sidecar, newline="") as f:
            lines = f.readlines()
        if lines and not lines[-1].endswith(("\n", "\r")):
            del lines[-1]
        reader = csv.DictReader(lines)
        if not {"frame", "kind"} <= set(reader.fieldnames or []):
            raise ValueError("no frame and kind columns")
        filler: set[int] = set()
        for row in reader:
            kind = cast("str | None", row["kind"])  # None where the row is short
            if kind is None:
                raise ValueError(f"line {reader.line_num} is incomplete")
            if kind in FILLER_KINDS:
                filler.add(int(row["frame"]))
    except (OSError, ValueError, csv.Error) as e:
        print(f"    WARNING: frame-time file not read, filler frames are scored ({e})")
        return None
    return filler


def run_motion_detection(
    input_path: Path,
    motion_percentile: float,
    motion_threshold: float,
    motion_min_frames: int = 1,
    skip_frames: set[int] | None = None,
    overlay_strip: float | None = detect_motion.OVERLAY_STRIP,
    repeats: RepeatedLines | None = None,
) -> MotionResult | None:
    """Motion detection on one clip. None when the clip has too few frames to score.

    The clip has motion when its k-th highest scored frame reaches the threshold,
    that is, when at least k scored frames do. k is the number of frames the
    percentile leaves at the top, or motion_min_frames where that is more; it is
    at least 1 and at most the number of scored frames.

    Sampled frames in skip_frames are not scored, and their number is printed
    where it is not zero. They are nan in motion_by_frame; every statistic, and
    the count of scored frames, is taken over the other values."""
    try:
        start = time.time()
        n_skipped = 0
        brightness: list[detect_motion.Brightness] = []  # filled with at most one
        if skip_frames:
            motion_by_frame, peak_frame, peak_frame_number, n_skipped = cast(
                "tuple[detect_motion.Scores, MatLike | None, int | None, int]",
                detect_motion.motion_scores(
                    input_path,
                    play_video=False,
                    return_peak=True,
                    skip_frames=skip_frames,
                    return_skipped=True,
                    brightness=brightness,
                    overlay_strip=overlay_strip,
                ),
            )
        else:
            motion_by_frame, peak_frame, peak_frame_number = cast(
                "tuple[detect_motion.Scores, MatLike | None, int | None]",
                detect_motion.motion_scores(
                    input_path, play_video=False, return_peak=True, brightness=brightness, overlay_strip=overlay_strip
                ),
            )
        if n_skipped:
            print(f"    {n_skipped} sampled filler frame(s) not scored")
        scored = motion_by_frame[~np.isnan(motion_by_frame)]
        motion_perc = float(np.percentile(scored, motion_percentile))
        over_threshold = scored >= motion_threshold
        print("     ", float(np.mean(over_threshold)), "of frames reached the motion threshold")
        n_scored = len(scored)
        k_percentile = round((100 - motion_percentile) / 100 * n_scored)
        motion_k = min(n_scored, max(1, motion_min_frames, k_percentile))
        kth_highest = float(np.sort(scored)[-motion_k])  # pyright: ignore[reportAny]  # numpy yields untyped scalars
        return MotionResult(
            motion_perc,
            kth_highest >= motion_threshold,  # a Python bool: the caller tests `is False`
            time.time() - start,
            float(np.mean(over_threshold)),
            motion_by_frame,
            float(scored.max()),  # pyright: ignore[reportAny]  # numpy reductions are untyped
            int(over_threshold.sum()),  # pyright: ignore[reportAny]  # numpy reductions are untyped
            peak_frame,
            peak_frame_number,
            motion_k,
            n_skipped,
            brightness[0] if brightness else None,
        )

    except IndexError:
        reason = "has not enough frames for motion detection"
        warning = f"     WARNING: {input_path.resolve()} {reason}"
        if repeats is None:
            print(warning)
        else:
            repeats.say(reason, warning)
        return None


def compress_video(
    input_path: Path,
    output_path: Path,
    threads: int,
    crf: int,
    gop: int | None,
    compress_spd: str,
    container: str | None = None,
):
    """Compress video using ffmpeg at the given CRF, with a keyframe interval only when gop is
    given, and in the named container (by default the one output_path's extension implies).
    Returns (success, error message, compression time)."""
    start = time.time()

    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),  # converts into platform-dependent path format
        "-c:v",
        VIDEO_CODEC,
        "-preset",
        compress_spd,
        "-pix_fmt",
        PIX_FMT,
        "-threads",
        str(threads),
        "-crf",
        str(crf),
    ]
    if gop is not None:
        command += ["-g", str(gop)]
    if container is not None:
        command += ["-f", container]
    command.append(str(output_path))

    # run ffmpeg compression
    try:
        _ = subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        compression_time = time.time() - start
        return True, None, compression_time
    except subprocess.CalledProcessError as e:
        compression_time = time.time() - start
        return False, cast(bytes, e.stderr).decode("utf-8"), compression_time


def remove_partial(partial_path: Path) -> None:
    """Remove what an unfinished encode left, where there is anything. A file that cannot be
    removed is a warning: it must not replace the outcome that is being reported."""
    try:
        partial_path.unlink(missing_ok=True)
    except OSError as e:
        print(f"    WARNING: partial encode not removed: {partial_path} ({e})")


def camera_label(row: ManifestRow) -> str:
    """The name --crf_for knows a manifest row's camera by."""
    return f"{row.subjID}_{row.view}"


def parse_crf_overrides(
    crf: int | None, crf_for: list[str] | None
) -> dict[str, int]:
    """The --crf_for values as a dict camera -> crf; of two for one camera the
    last counts. Raises ValueError, its message naming the option and value, for
    a malformed value or a crf (that of --crf included) out of range."""

    def check(value: int, option: str) -> None:
        if not CRF_MIN <= value <= CRF_MAX:
            raise ValueError(
                f"{option}: crf must be from {CRF_MIN} to {CRF_MAX}"
            )

    if crf is not None:
        check(crf, f"--crf {crf}")
    by_camera: dict[str, int] = {}
    for text in crf_for or []:
        option = f"--crf_for {text}"
        camera, _, number = text.rpartition("=")
        if not camera:
            raise ValueError(f"{option}: give it as SUBJID_VIEW=N")
        try:
            value = int(number)
        except ValueError:
            raise ValueError(
                f"{option}: crf {number!r} is not an integer"
            ) from None
        check(value, option)
        by_camera[camera] = value
    return by_camera


def log_not_attempted(logger: Logger, remaining: list[ManifestRow], input_root: Path) -> None:
    for row in remaining:
        logger.reset()
        logger.input_path = input_root / row.path
        logger.subjID, logger.view = row.subjID, row.view
        logger.status = STATUS_NOT_ATTEMPTED
        logger.action_item = True
        logger.skipped_reason = "run aborted before this file was attempted"
        try:
            logger.append()
        except Exception as e:
            print(f"CRITICAL: could not log the {len(remaining)} never-attempted file(s): {e}")
            return


def print_summary(
    logger: Logger,
    n_listed: int,
    motion_detection: bool,
    motion_review: bool = False,
    n_no_motion: int = 0,
    flagged_by_view: Counter[str] | None = None,
) -> None:
    flagged_by_view = flagged_by_view or Counter()
    n_rows = sum(logger.status_counts.values())
    print("\n==== run summary ====")
    print(f"clips listed in the manifest(s): {n_listed}")
    print(f"rows logged for them: {n_rows}")
    for status, count in sorted(logger.status_counts.items()):
        print(f"    {status}: {count}")
    if motion_detection:
        print("motion detection: on")
        if motion_review:
            print(f"no-motion clips: {n_no_motion}; peak still saved for each in {NO_MOTION_STILLS_DIRNAME}/")
            n_flagged = sum(flagged_by_view.values())
            by_view = ", ".join(f"{view} {n}" for view, n in sorted(flagged_by_view.items())) if n_flagged else ""
            print(
                f"    flagged for review (>= 1 sampled frame at the threshold): {n_flagged}"
                + (f" ({by_view}) -> {MOTION_REVIEW_FILENAME}" if n_flagged else "")
            )
    else:
        print("motion detection: off")
    print(f"rows flagged for human review: {logger.n_action_items} -> {logger.action_items_path}")


def main(
    input: Path,
    output: Path,
    manifest: list[Path],
    studyname: str | None,
    subject_prefix: str,
    motion_percentile: float,
    motion_threshold: float,
    n_threads: int,
    compress_spd: str,
    recompress: bool,
    overwrite_raw: bool,
    overwrite_compressed: bool,
    motion_detection: bool,
    motion_review: bool,
    call_note: str | None = None,
    motion_min_frames: int = 1,
    overlay_strip: float | None = detect_motion.OVERLAY_STRIP,
    crf: int | None = None,
    crf_for: list[str] | None = None,
) -> Path | None:
    """(optional motion detection) -> compression, for every clip the manifest(s) list.
    `call_note`, given by a caller such as the ratrixcam wrapper, is printed in place of the
    command line. Returns the run's metadata folder, or None if the run stopped before
    processing. An overlay_strip that is None or negative is off. `crf` replaces
    the manifest's crf for every camera, and each "SUBJID_VIEW=N" of `crf_for`
    for one camera, before `crf`; the no-motion crf stays as it is."""

    if overlay_strip is not None and overlay_strip < 0:
        overlay_strip = None

    try:
        crf_by_camera = parse_crf_overrides(crf, crf_for)
    except ValueError as e:
        print(f"ERROR: {e}. Exiting.")
        return

    # confirm both roots are reachable before creating the run's metadata folder or
    # writing anything else under `output`
    if not wait_for_connectivity(input, output):
        print(
            f"ABORTING: {input} or {output} unreachable after "
            + f"{CONNECTIVITY_TOTAL_TIMEOUT_HOURS} hours -- exiting before run setup"
        )
        return

    # each run gets its own metadata folder, named only for uniqueness (start time + a short
    # random suffix) -- what subjects/views/dates it covers is recorded inside, not encoded
    # into the folder name itself. Computed first, and the terminal log started immediately,
    # so the log captures the run from its very first message.
    def short(path: Path | str) -> str:
        return shorten(path, input, output)

    run_id = f"compression_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}"
    run_metadata_dir = output / "videoproc_run_metadata" / run_id
    log_file = start_terminal_log(run_metadata_dir / "terminal.log")
    print(f"Starting compression run {run_id} -- code version {code_version()}")
    print(call_note if call_note else f"Call: python3 {' '.join(sys.argv)}")
    print(f"source root      {input.resolve()}")
    print(f"destination root {output.resolve()}")

    # save the settings to json file
    write_settings(run_metadata_dir, {
        "run_id": run_id,
        "code_version": code_version(),
        "call": f"python3 {' '.join(sys.argv)}",
        "input": input.resolve(),
        "output": output.resolve(),
        "manifest": [str(m) for m in manifest],
        "studyname": studyname,
        "subject_prefix": subject_prefix,
        "motion_detection": motion_detection,
        "motion_percentile": motion_percentile,
        "motion_threshold": motion_threshold,
        "motion_min_frames": motion_min_frames,
        "overlay_strip": overlay_strip,
        "motion_review": motion_review,
        "n_threads": n_threads,
        "compress_spd": compress_spd,
        "recompress": recompress,
        "overwrite_raw": overwrite_raw,
        "overwrite_compressed": overwrite_compressed,
        "crf": crf,
        "crf_for": crf_by_camera,
    })

    progress: Progress | None = None
    try:
        # make sure ffmpeg exists as a shell command
        ffmpeg_cmd = shutil.which("ffmpeg")
        if ffmpeg_cmd is None:
            print("Cannot find ffmpeg!")
            return
        else:
            print(f"ffmpeg found at {ffmpeg_cmd}")

        try:
            rows = read_manifests(manifest)
        except ManifestError as e:
            print(f"ERROR: {e}. Exiting.")
            return
        if not rows:
            print("the manifest(s) list no clips. Exiting.")
            return
        print(f"{len(rows)} clip(s) listed in {len(manifest)} manifest(s)")

        cameras = {camera_label(row) for row in rows}
        unknown = [c for c in crf_by_camera if c not in cameras]
        if unknown:
            # the wrapper runs this once per recording run: a camera absent
            # from one run's manifests is no reason to leave that run raw
            print(
                f"WARNING: --crf_for: no camera {', '.join(unknown)} in the "
                + f"manifest(s), which list {', '.join(sorted(cameras))}; "
                + "that override does not apply here"
            )
        overrides = [f"{value} for {c}" for c, value in crf_by_camera.items()]
        if crf is not None:
            overrides.insert(0, f"{crf} for every camera")
        if overrides:
            print(f"crf override: {'; '.join(overrides)}")

        summary = summarize_by_subject_and_view(rows)
        write_summary(run_metadata_dir / SUMMARY_FILENAME, summary)
        index_path = output / "videoproc_run_metadata" / "index.csv"
        indexed = append_index_row(index_path, run_id, summary, motion_detection, motion_threshold)

        if motion_detection:
            print("motion detection ON: clips with no detected motion will be aggressively compressed")
            print(
                f"    threshold {motion_threshold} at the {motion_percentile}th percentile, "
                + f"at least {motion_min_frames} scored frame(s); "
                + (
                    "overlay strip off"
                    if overlay_strip is None
                    else f"overlay strip from {overlay_strip} of the height not counted"
                )
            )
            if motion_review:
                print(
                    f"motion review ON: peak still for every no-motion clip in {NO_MOTION_STILLS_DIRNAME}/; "
                    + "time series kept for every scored clip"
                )
            else:
                print("motion review OFF: no stills; time series kept for every scored clip")
            print("brightness statistics of every scored clip are logged in compression_log.csv")
        else:
            which = "manifest or override crf" if overrides else "manifest crf"
            print(f"motion detection OFF: all clips will be compressed at their {which} regardless of motion")

        log_path = run_metadata_dir / "compression_log.csv"
        motion_timeseries_path = run_metadata_dir / "motion_timeseries.csv"

        logger = CompressionLogger(log_path, run_metadata_dir / "action_items.csv")

        n_no_motion = 0
        flagged_by_view: Counter[str] = Counter()
        repeats = RepeatedLines(log_path.name)
        progress = Progress(len(rows), "compress", log=log_file)
        progress.start()
        for i, row in enumerate(rows):
            if not wait_for_connectivity(input, output):
                print(
                    f"ABORTING: {input} or {output} still unreachable after "
                    + f"{CONNECTIVITY_TOTAL_TIMEOUT_HOURS} hours -- stopping run rather than "
                    + "continuing to fail on every remaining file"
                )
                log_not_attempted(logger, rows[i:], input)
                break

            input_path = input / row.path
            view = row.view
            logger.reset()
            logger.start_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            logger.input_path = input_path
            logger.subjID, logger.view = row.subjID, row.view
            print(f"processing {row.path} at {logger.start_time}.")

            try:
                # (1) the file must be where the manifest says
                if not input_path.is_file():
                    raise SkipFile(STATUS_MISSING_SOURCE, "listed in the manifest but not found at the source", action_item=True)

                # (2) create output path
                output_path = build_output_path(
                    output, subject_prefix, studyname, row.subjID, row.view, row.clip_start, input_path.name
                )
                logger.output_path = output_path

                # (3) decide: skip, copy, or compress, from the state of source and destination
                decision = classify_file(
                    input_path,
                    output_path,
                    recompress=recompress,
                    overwrite_raw=overwrite_raw,
                    overwrite_compressed=overwrite_compressed,
                )
                if decision.skip:
                    raise decision.skip
                if decision.note:
                    print(f"    {decision.note}")
                input_n_frames = decision.input_n_frames

                # (4) make output directory
                print(f"    will attempt to save as {output_path.name}.")
                output_path.parent.mkdir(parents=True, exist_ok=True)

                # (5) if classify_file returned a decision to copy the file, do so
                #     (e.g.,an already-compressed source is copied as-is unless --recompress)
                if decision.action == ACTION_COPY:
                    copy_file(input_path, output_path, repeats=repeats)
                    # the deletion age gate reads this time: the copy's, not the source's
                    os.utime(output_path)
                    logger.status = STATUS_COPIED
                    print("    source already compressed; copied without re-encoding")
                    copy_frame_times(input_path, output_path, logger, repeats)
                    continue

                # (6) motion detection -- only when requested
                found_motion = None
                if motion_detection:
                    motion = run_motion_detection(
                        input_path, motion_percentile, motion_threshold, motion_min_frames,
                        skip_frames=read_filler_frames(input_path),
                        overlay_strip=overlay_strip,
                        repeats=repeats,
                    )
                    # too few frames to score: treated as motion, i.e. the conservative encoding
                    found_motion = True if motion is None else motion.found_motion
                    if motion is not None:
                        logger.motion_detection_time = motion.detection_time
                        logger.motion_perc = motion.motion_perc
                        logger.found_motion = motion.found_motion
                        logger.fract_frames_exceeding = motion.fract_frames_exceeding
                        logger.motion_max = motion.motion_max
                        logger.n_frames_over_threshold = motion.n_frames_over_threshold
                        logger.motion_k = motion.motion_k
                        logger.filler_frames_skipped = motion.filler_frames_skipped
                        if motion.brightness is not None:
                            for name, value in motion.brightness._asdict().items():  # pyright: ignore[reportAny]  # _asdict is untyped
                                setattr(logger, name, f"{value:.4g}")
                        if motion_review and not motion.found_motion:
                            n_no_motion += 1
                            assert motion.peak_frame is not None and motion.peak_frame_number is not None  # return_peak=True
                            still = save_peak_still(
                                run_metadata_dir / NO_MOTION_STILLS_DIRNAME,
                                input_path.name,
                                motion.peak_frame,
                                motion.peak_frame_number,
                            )
                            flagged = motion.n_frames_over_threshold > 0
                            logger.motion_review_flag = flagged
                            if flagged:
                                flagged_by_view[view] += 1
                                print(
                                    f"    REVIEW: no motion by the {motion_percentile}th-percentile rule, but "
                                    + f"{motion.n_frames_over_threshold} sampled frame(s) reach the threshold "
                                    + f"(max {motion.motion_max:.4g}); still and time series kept"
                                )
                                append_motion_review_row(
                                    run_metadata_dir / MOTION_REVIEW_FILENAME,
                                    {
                                        "clip_filename": input_path.name,
                                        "output_path": output_path,
                                        "motion_max": f"{motion.motion_max:.4g}",
                                        "n_frames_over_threshold": motion.n_frames_over_threshold,
                                        "motion_perc": f"{motion.motion_perc:.4g}",
                                        "peak_frame_number": motion.peak_frame_number,
                                        "still_path": still,
                                    },
                                )
                        append_motion_timeseries(motion_timeseries_path, input_path.name, motion.motion_by_frame)
                # (7) choose the encoding: if motion detection is in use, a motionless clip gets the
                # fixed aggressive setting; otherwise, or when motion was detected, the CRF comes
                # from --crf_for, else --crf, else the manifest (DEFAULT_CRF if
                # the row has none)
                if found_motion is False:
                    clip_crf, gop = CRF_NO_MOTION, GOP_NO_MOTION
                    print("    no motion, highly lossy compression will be used")
                else:
                    clip_crf, gop = DEFAULT_CRF, None
                    for choice in (crf_by_camera.get(camera_label(row)), crf, row.crf):
                        if choice is not None:
                            clip_crf = choice
                            break
                logger.crf = clip_crf

                # (8) video compression, under a temporary name beside the destination
                partial_path = output_path.with_name(output_path.name + PARTIAL_SUFFIX)
                try:
                    success, err_msg, compression_time = compress_video(
                        input_path,
                        partial_path,
                        n_threads,
                        clip_crf,
                        gop,
                        compress_spd,
                        container=CONTAINER_BY_EXTENSION.get(output_path.suffix.lower(), "mp4"),
                    )
                    logger.compression_time = compression_time
                    logger.compression_success = success

                    if err_msg:
                        logger.error = err_msg

                    # (9) check ffmpeg succeeded and the output exists, has non-zero size,
                    # and matches in frame count; only then does it take the clip's name
                    _, output_n_frames = get_codec_nframes(partial_path)
                    if (
                        (not success)
                        or (not partial_path.exists())
                        or (partial_path.stat().st_size == 0)
                        or (input_n_frames != output_n_frames)
                    ):
                        raise SkipFile(
                            STATUS_OUTPUT_INVALID,
                            "compressed output missing, empty, or frame count differs from source",
                            action_item=True,
                        )
                    _ = partial_path.replace(output_path)
                finally:
                    remove_partial(partial_path)

                logger.compression_ratio = input_path.stat().st_size / output_path.stat().st_size
                logger.valid_output = True
                logger.status = STATUS_COMPRESSED
                copy_frame_times(input_path, output_path, logger, repeats)

            except SkipFile as s:
                logger.status = s.status
                logger.action_item = s.action_item
                logger.skipped_reason = str(s)
                label = "FLAGGED" if s.action_item else "SKIPPED"
                print(f"    {label} {short(input_path)}: {s}")
            except Exception as e:
                logger.status = STATUS_ERROR
                logger.action_item = True
                logger.error = str(e)
                print(f"    ERROR {short(input_path)}: {e}")

            # one log row per file, whatever the outcome
            finally:
                try:
                    logger.append()
                except Exception as e:
                    print(f"CRITICAL: Failed to write log row for {short(input_path)}: {e}")
                progress.step()

        progress.close()
        for line in repeats.summary():
            print(f"    {line}")
        print_summary(
            logger,
            len(rows),
            motion_detection,
            motion_review,
            n_no_motion,
            flagged_by_view,
        )
        print(run_timing(progress.done, progress.elapsed()))
        if not indexed:
            _ = append_index_row(index_path, run_id, summary, motion_detection, motion_threshold)
        return run_metadata_dir

    finally:
        # flush and restore stdout/stderr and close the log file, even on an early return
        # or an uncaught exception, so terminal.log ends up complete
        if progress is not None:
            progress.close()
        _ = sys.stdout.flush()
        _ = sys.stderr.flush()
        sys.stdout = sys.__stdout__
        sys.stderr = sys.__stderr__
        log_file.close()


def overlay_strip_value(text: str) -> float:
    """The --overlay_strip option's value: a share of the frame height, or -1 for
    off, which may also be written none."""
    value = -1.0 if text.lower() == "none" else float(text)
    if value != -1 and not 0 <= value <= 1:
        raise argparse.ArgumentTypeError(f"{text}: give a value from 0 to 1, or -1 or none for off")
    return value


def on_or_off(text: str) -> bool:
    """The value of an option that takes the word on or off."""
    if text not in ("on", "off"):
        raise argparse.ArgumentTypeError(f"{text!r}: give on or off")
    return text == "on"


class OldMotionReviewOff(argparse.Action):
    """--no-motion_review: a warning, and the same result as --motion_review off."""

    # typing.override needs Python 3.12
    def __call__(  # pyright: ignore[reportImplicitOverride]
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        print(
            "WARNING: --no-motion_review is replaced by --motion_review off; "
            + "the old form will be removed"
        )
        setattr(namespace, self.dest, False)


def add_processing_arguments(parser: argparse.ArgumentParser) -> None:
    """The options that control how each clip is processed, shared with the ratrixcam wrapper
    (process_ratrixcam_output.py); the source, destination and manifest arguments are the
    caller's."""
    _ = parser.add_argument(
        "--motion_detection",
        action="store_true",
        help="analyse each raw clip for motion and compress clips without motion more strongly; also saves "
        + "motion_timeseries.csv (per-frame motion values), which can be used to develop a custom threshold. "
        + "Off by default",
    )
    _ = parser.add_argument(
        "--motion_percentile",
        default=99.9,
        type=float,
        help="with --motion_detection: sets k, the rank of the per-frame motion value used as the clip's "
        + "motion score (its k-th highest): the share of scored frames above this percentile, rounded, at least 1",
    )
    _ = parser.add_argument(
        "--motion_min_frames",
        default=1,
        type=int,
        help="with --motion_detection: the smallest k, i.e. the number of scored frames that must reach "
        + "--motion_threshold for a clip to count as having motion",
    )
    _ = parser.add_argument(
        "--motion_threshold",
        default=0.0,
        type=float,
        help="with --motion_detection: a clip whose motion score is at or above this counts as having motion. "
        + "The default 0 classifies every clip as motion (encoded according to camera policy) while still "
        + "recording motion_timeseries.csv; a working value is calibrated on the rig's own raw video, "
        + "e.g. from the motion_timeseries.csv of a run at the default",
    )
    _ = parser.add_argument(
        "--overlay_strip",
        default=detect_motion.OVERLAY_STRIP,
        type=overlay_strip_value,
        help="with --motion_detection: motion is not counted from this share of the frame height, measured from "
        + "the top, to the bottom, where the recorder's text is; -1 or none counts the whole frame",
    )
    _ = parser.add_argument(
        "--motion_review",
        default="on",
        type=on_or_off,
        metavar="{on,off}",
        help="with --motion_detection: on saves the highest-scoring frame of every no-motion clip as a still "
        + "in the run's no_motion_stills/ folder, and lists the no-motion clips in which at least one sampled "
        + "frame reaches --motion_threshold in motion_review.csv; off: no stills and no "
        + "motion_review.csv. The motion time series is kept for every scored clip either way",
    )
    # the older form of --motion_review off, accepted but not in the help
    _ = parser.add_argument(
        "--no-motion_review",
        dest="motion_review",
        action=OldMotionReviewOff,
        nargs=0,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    _ = parser.add_argument(
        "--n_threads",
        default=4,
        type=int,
        help="number of threads ffmpeg may use; about the machine's core count minus one",
    )
    _ = parser.add_argument(
        "--compress_spd",
        default="veryfast",
        type=str,
        help="compression speed {ultrafast, superfast, veryfast, ..., veryslow}",
    )
    _ = parser.add_argument(
        "--recompress",
        action="store_true",
        help="re-encode source files that are already compressed instead of copying them as-is "
        + "(emergency use only: compresses lossy video a second time)",
    )
    _ = parser.add_argument(
        "--overwrite_raw",
        action="store_true",
        help="replace a raw (uncompressed) video already at the destination with the processed source",
    )
    _ = parser.add_argument(
        "--overwrite_compressed",
        action="store_true",
        help="replace a compressed video already at the destination with a fresh processing of the source",
    )
    _ = parser.add_argument(
        "--crf",
        default=None,
        type=int,
        metavar="N",
        help="encode every clip with this crf (ffmpeg quality, "
        + f"{CRF_MIN} to {CRF_MAX}, lower is better) in place of the "
        + "manifest's; clips without motion under --motion_detection keep "
        + f"their crf {CRF_NO_MOTION}",
    )
    _ = parser.add_argument(
        "--crf_for",
        default=None,
        action="append",
        metavar="SUBJID_VIEW=N",
        help="as --crf, for the clips of one camera, named by the manifest's "
        + "subjID and view, e.g. 001_cam1=23; goes before --crf; repeat the "
        + "option for more cameras",
    )


if __name__ == "__main__":

    parser = argparse.ArgumentParser(
        description="compress and transfer the videos listed in a manifest",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    # positional arguments: required
    _ = parser.add_argument("input", type=Path, help="source root; manifest paths are relative to it")
    _ = parser.add_argument("output", type=Path, help="destination root")
    _ = parser.add_argument(
        "--manifest",
        type=Path,
        action="append",
        required=True,
        help="manifest CSV listing the clips to process (path, subjID, view, clip_start[, crf]); "
        + "repeat the option to process several manifests as one run",
    )

    # keyword arguments: optional
    _ = parser.add_argument(
        "--studyname",
        type=str,
        default=None,
        help="study-name prefix for the destination day folders; omitted, the folders have no prefix",
    )
    _ = parser.add_argument(
        "--subject_prefix",
        type=str,
        default="subj",
        help="prefix joined to the manifest's subjID to form the subject name in destination paths; '' for none",
    )
    add_processing_arguments(parser)
    kwargs = vars(parser.parse_args())
    source_root, destination_root = cast(Path, kwargs["input"]), cast(Path, kwargs["output"])
    manifests = cast(list[Path], kwargs["manifest"])

    # argument validation
    if not source_root.is_dir():
        raise NotADirectoryError(f"{source_root} is not a valid directory")

    if not destination_root.is_dir():
        raise NotADirectoryError(f"{destination_root} is not a valid directory")

    if source_root.resolve() == destination_root.resolve():
        raise ValueError("input and output paths cannot be the same")

    for m in manifests:
        if not m.is_file():
            raise FileNotFoundError(f"manifest {m} not found")

    # confirm configuration with user
    print("\nconfiguration:")
    pprint(kwargs, sort_dicts=False)
    _ = input("\n[enter] to continue: ")

    _ = main(**kwargs)  # pyright: ignore[reportAny]  # argparse hands back Any
