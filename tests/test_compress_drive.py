"""Behavioral tests for compress_drive.py, driven as a subprocess against a synthetic
source/destination tree. run1/run2/run3 are the three sequential runs described in the
test brief; each test function checks one outcome from the already-completed run."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import numpy as np
import numpy.typing as npt
import pytest

from helpers import (
    NEAR_MISS_TIME, STUDYNAME, SUBJECT, SUBJECT_PREFIX, T11_DATE, T11_TIME, TIMES, VIDEOPROC_DIR,
    add_manifest_row, dest_path, fname, is_true, last_index_row, latest_run_dir, manifest_path,
    place, place_clip, read_log, read_rows, run_compress_drive, run_confirm_and_delete, session_folder_path,
    source_path,
)

sys.path.insert(0, str(VIDEOPROC_DIR))
if TYPE_CHECKING:  # the real module for the checker; at run time the suite skips without OpenCV
    import compress_drive
    import detect_motion
else:
    compress_drive = pytest.importorskip("compress_drive", exc_type=ImportError)
    detect_motion = pytest.importorskip("detect_motion", exc_type=ImportError)


# ---------------------------------------------------------------------------
# run 1: compress_drive <src> <dest> --manifest ... --studyname LS --subject_prefix rat
#        --n_threads 4 --motion_detection --motion_threshold 0.001
# ---------------------------------------------------------------------------

def test_run1_raw_with_nothing_at_destination_is_compressed(run1):
    assert run1["log"][fname(TIMES["t01"])]["status"] == "compressed"


def test_run1_compressed_source_is_copied(run1):
    assert run1["log"][fname(TIMES["t02"])]["status"] == "copied"


def test_copied_destination_is_dated_by_the_copy_not_the_source(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    source = place_clip(clips["C30"], source_root, "10-00-00")
    days_ago = time.time() - 5 * 24 * 3600
    os.utime(source, (days_ago, days_ago))

    started = time.time()
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    finished = time.time()
    assert result.returncode == 0, result.stderr
    assert read_log(latest_run_dir(dest_root, "compression_"))[fname("10-00-00")]["status"] == "copied"
    mtime = dest_path(dest_root, "10-00-00").stat().st_mtime
    assert started - 2 <= mtime <= finished + 2  # 2 s: coarse file-system time stamps


def test_run1_raw_at_destination_is_flagged(run1):
    row = run1["log"][fname(TIMES["t03"])]
    assert row["status"] == "raw_at_destination"
    assert is_true(row["action_item"])


def test_run1_frame_count_mismatch_is_collision(run1):
    row = run1["log"][fname(TIMES["t04"])]
    assert row["status"] == "collision"
    assert is_true(row["action_item"])


def test_run1_unopenable_destination_is_replaced(run1):
    assert run1["log"][fname(TIMES["t05"])]["status"] == "compressed"


def test_run1_invalid_source_nothing_at_destination(run1):
    row = run1["log"][fname(TIMES["t06"])]
    assert row["status"] == "invalid_source"
    assert not is_true(row["action_item"])


def test_run1_invalid_source_unopenable_destination(run1):
    row = run1["log"][fname(TIMES["t07"])]
    assert row["status"] == "invalid_source"
    assert not is_true(row["action_item"])


def test_run1_invalid_source_compressed_destination(run1):
    row = run1["log"][fname(TIMES["t08"])]
    assert row["status"] == "invalid_source"
    assert not is_true(row["action_item"])


def test_run1_invalid_source_raw_destination_is_flagged(run1):
    row = run1["log"][fname(TIMES["t09"])]
    assert row["status"] == "invalid_source"
    assert is_true(row["action_item"])
    assert "raw (uncompressed)" in row["skipped_reason"]


def test_run1_corrupted_raw_source_yields_invalid_output(run1):
    row = run1["log"][fname(TIMES["t10"])]
    assert row["status"] == "output_invalid"
    assert is_true(row["action_item"])


def test_run1_readonly_destination_folder_is_an_error(run1):
    row = run1["log"][fname(T11_TIME, date=T11_DATE)]
    assert row["status"] == "error"
    assert is_true(row["action_item"])


def test_run1_frame_time_file_is_copied_beside_the_clip_and_a_failed_copy_is_a_warning_on_the_row(run1, layout):
    source_root, dest_root, _ = layout
    sidecar = fname(TIMES["t01"])[:-4] + "_frames.csv"  # t01 was compressed; its frame-time file went with it
    assert (dest_path(dest_root, TIMES["t01"]).parent / sidecar).read_text() == (source_path(source_root, TIMES["t01"]).parent / sidecar).read_text()
    assert run1["result"].stdout.count("frame-time file copied beside it") == 1
    row = run1["log"][fname(TIMES["t02"])]  # t02 was copied; its frame-time file's copy could not be written
    assert row["status"] == "copied" and not is_true(row["action_item"])
    assert row["error"].startswith("WARNING: frame-time file not copied")
    assert "WARNING: frame-time file not copied beside it" in run1["result"].stdout
    assert not (dest_path(dest_root, TIMES["t03"]).parent / (fname(TIMES["t03"])[:-4] + "_frames.csv")).exists()  # none beside t03's source


def test_run1_files_not_in_the_manifest_are_left_alone(run1, layout):
    source_root, _, _ = layout
    for name in ("weird_clip.mp4", "stray_one.mp4", "stray_two.mp4"):
        assert name not in run1["log"]
    assert (session_folder_path(source_root) / "weird_clip.mp4").exists()
    assert (source_root / "not_a_session_folder" / "stray_one.mp4").exists()
    assert (source_root / "notes.txt").exists()
    assert "clips listed in the manifest(s): 12" in run1["result"].stdout


def test_run1_any_view_string_is_accepted(run1, layout):
    _, dest_root, _ = layout
    row = run1["log"][fname(NEAR_MISS_TIME, view="view")]
    assert row["status"] == "compressed"
    assert row["view"] == "view"
    assert dest_path(dest_root, NEAR_MISS_TIME, view="view").exists()


def test_run1_destination_layout_from_manifest_and_arguments(run1, layout):
    _, dest_root, _ = layout
    row = run1["log"][fname(TIMES["t01"])]
    assert row["output_path"] == str(dest_root / SUBJECT / f"{STUDYNAME}_{SUBJECT}_view1_20250101" / fname(TIMES["t01"]))
    assert row["subjID"] == "901" and row["crf"] == "25"


def test_run1_summary_and_index_row(run1, layout):
    _, dest_root, _ = layout
    summary = read_rows(run1["run_dir"] / "summary_by_subj_and_view.csv")
    assert [(r["subjID"], r["view"], r["file_count"]) for r in summary] == [("901", "view", "1"), ("901", "view1", "11")]
    index = last_index_row(dest_root)
    assert index["run_id"] == run1["run_dir"].name and index["run_id"].startswith("compression_")
    assert index["n_files"] == "12" and index["n_streams"] == "2"
    assert index["motion_detection"] == "True" and index["motion_threshold"] == "0.001"
    assert not (run1["run_dir"] / "compression_config.json").exists()


def test_run1_motion_timeseries_has_one_row_per_motion_detected_clip(run1):
    # t03 is skipped as raw_at_destination before reaching compression/motion detection
    rows = read_rows(run1["run_dir"] / "motion_timeseries.csv")
    expected_names = {
        fname(TIMES["t01"]), fname(TIMES["t05"]),
        fname(TIMES["t10"]), fname(NEAR_MISS_TIME, view="view"),
    }
    assert {row["clip_filename"] for row in rows} == expected_names
    for row in rows:
        assert [float(x) for x in row["motion_values"].split()]


# ---------------------------------------------------------------------------
# run 2: same as run 1 + --overwrite_raw
# ---------------------------------------------------------------------------

def test_run2_raw_destination_is_replaced(run2):
    assert run2["log"][fname(TIMES["t03"])]["status"] == "compressed"


def test_run2_already_compressed_destination_is_already_done(run2):
    assert run2["log"][fname(TIMES["t01"])]["status"] == "already_done"


def test_run2_already_copied_destination_is_already_done(run2):
    assert run2["log"][fname(TIMES["t02"])]["status"] == "already_done"


def test_run2_collision_unaffected_by_overwrite_raw(run2):
    assert run2["log"][fname(TIMES["t04"])]["status"] == "collision"


def test_run2_now_writable_destination_is_copied(run2):
    assert run2["log"][fname(T11_TIME, date=T11_DATE)]["status"] == "copied"


def test_run2_invalid_source_unaffected_by_overwrite_raw(run2):
    assert run2["log"][fname(TIMES["t09"])]["status"] == "invalid_source"


# ---------------------------------------------------------------------------
# run 3: same as run 1 + --overwrite_compressed
# ---------------------------------------------------------------------------

def test_run3_raw_source_is_recompressed(run3):
    assert run3["log"][fname(TIMES["t01"])]["status"] == "compressed"


def test_run3_compressed_source_is_recopied(run3):
    assert run3["log"][fname(TIMES["t02"])]["status"] == "copied"


def test_run3_collision_wins_over_overwrite_compressed(run3):
    assert run3["log"][fname(TIMES["t04"])]["status"] == "collision"


# ---------------------------------------------------------------------------
# motion detection on/off, independent of the three-run sequence
# ---------------------------------------------------------------------------

def test_motion_detection_off_leaves_motion_columns_blank(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")

    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    assert result.returncode == 0, result.stderr

    run_dir = latest_run_dir(dest_root, "compression_")
    row = read_log(run_dir)[fname("10-00-00")]
    assert row["status"] == "compressed"
    assert row["found_motion"] == ""
    assert row["motion_perc"] == ""
    assert not (run_dir / "motion_timeseries.csv").exists()
    assert last_index_row(dest_root)["motion_detection"] == "False"


# ---------------------------------------------------------------------------
# --motion_review on or off
# ---------------------------------------------------------------------------

OLD_FORM_WARNING = (
    "WARNING: --no-motion_review is replaced by --motion_review off; "
    + "the old form will be removed"
)


@pytest.mark.parametrize(
    "review_args, review, n_warnings",
    [
        ([], True, 0),
        (["--motion_review", "on"], True, 0),
        (["--motion_review", "off"], False, 0),
        (["--no-motion_review"], False, 1),
    ],
)
def test_motion_review_on_or_off_decides_the_review_material(
    tmp_path, clips, review_args, review, n_warnings
):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    # no motion at the 90th percentile, but one sampled frame at the threshold
    _ = place_clip(clips["R30_blip"], source_root, "10-00-00")
    result = run_compress_drive(source_root, dest_root, extra_args=[
        "--n_threads", "4", "--motion_detection", "--motion_threshold",
        "0.001", "--motion_percentile", "90", *review_args,
    ])
    assert result.returncode == 0, result.stderr
    run_dir = latest_run_dir(dest_root, "compression_")
    assert (run_dir / "no_motion_stills").exists() is review
    assert (run_dir / "motion_review.csv").exists() is review
    assert saved_settings(dest_root)["motion_review"] is review
    assert result.stdout.count(OLD_FORM_WARNING) == n_warnings


@pytest.mark.parametrize(
    "review_args, message",
    [
        (["--motion_review"], "expected one argument"),
        (["--motion_review", "maybe"], "'maybe': give on or off"),
    ],
)
def test_motion_review_without_on_or_off_is_refused(
    tmp_path, review_args, message
):
    result = run_compress_drive(tmp_path, tmp_path, extra_args=review_args)
    assert result.returncode == 2
    assert "usage:" in result.stderr
    assert f"argument --motion_review: {message}" in result.stderr


@pytest.mark.parametrize(
    "review_args, n_warnings",
    [(["--motion_review", "off"], 0), (["--no-motion_review"], 1)],
)
def test_motion_review_off_reaches_the_run_through_the_wrapper(
    tmp_path, clips, review_args, n_warnings
):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["C30"], source_root, "10-00-00")
    run_folder = source_root / "ratrixcam_run_metadata" / "ratrixcam_test"
    place(
        manifest_path(source_root),
        run_folder / "manifests" / "subj901_view1_manifest.csv",
    )
    _ = (run_folder / "camera_config_test.json").write_text(json.dumps(
        {"study_label": STUDYNAME, "subject_prefix": "subj", "cameras": []}
    ))
    result = subprocess.run(
        [
            sys.executable, "process_ratrixcam_output.py", "compress",
            str(source_root), str(dest_root), *review_args,
        ],
        cwd=VIDEOPROC_DIR, input="\n", capture_output=True, text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert saved_settings(dest_root)["motion_review"] is False
    assert result.stdout.count(OLD_FORM_WARNING) == n_warnings


# ---------------------------------------------------------------------------
# the manifest as the only source of truth
# ---------------------------------------------------------------------------

def test_manifest_crf_is_used_for_motion_clips_and_overridden_for_static_ones(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00", crf=28)
    _ = place_clip(clips["R30_static"], source_root, "10-01-00", crf=28)
    _ = place_clip(clips["R30"], source_root, "10-02-00")  # no crf column value: DEFAULT_CRF

    result = run_compress_drive(source_root, dest_root, extra_args=[
        "--n_threads", "4", "--motion_detection", "--motion_threshold", "0.001", "--motion_percentile", "90",
    ])
    assert result.returncode == 0, result.stderr
    log = read_log(latest_run_dir(dest_root, "compression_"))
    assert log[fname("10-00-00")]["crf"] == "28"
    assert log[fname("10-01-00")]["crf"] == "40"
    assert log[fname("10-02-00")]["crf"] == "25"


# ---------------------------------------------------------------------------
# --crf and --crf_for in place of the manifest's crf
# ---------------------------------------------------------------------------

def saved_settings(dest_root: Path) -> dict[str, object]:
    path = latest_run_dir(dest_root, "compression_") / "settings.json"
    return cast("dict[str, object]", json.loads(path.read_text()))


def place_two_cameras(clip: Path, source_root: Path) -> list[str]:
    """One clip with manifest crf 30 for each of view1 and view2, the second
    listed in a manifest of its own; returns the arguments that add it."""
    _ = place_clip(clip, source_root, "10-00-00", crf=30)
    name = fname("10-00-00", view="view2")
    place(clip, source_root / name)
    second = source_root / "second_manifest.csv"
    _ = second.write_text(
        "path,subjID,view,clip_start,crf\n"
        + f"{name},901,view2,2025-01-01 10:00:00,30\n"
    )
    return ["--n_threads", "4", "--manifest", str(second)]


def test_crf_replaces_the_manifest_crf_but_not_the_no_motion_crf(
    tmp_path, clips
):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00", crf=30)
    _ = place_clip(clips["R30"], source_root, "10-01-00")  # no manifest crf
    _ = place_clip(clips["R30_static"], source_root, "10-02-00", crf=30)
    _ = place_clip(clips["C30"], source_root, "10-03-00", crf=30)

    result = run_compress_drive(source_root, dest_root, extra_args=[
        "--n_threads", "4", "--motion_detection", "--motion_threshold",
        "0.001", "--motion_percentile", "90", "--crf", "28",
    ])
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines.count("crf override: 28 for every camera") == 1
    log = read_log(latest_run_dir(dest_root, "compression_"))
    assert log[fname("10-00-00")]["crf"] == "28"
    assert log[fname("10-01-00")]["crf"] == "28"
    assert log[fname("10-02-00")]["crf"] == "40"
    copied = log[fname("10-03-00")]
    assert copied["status"] == "copied" and copied["crf"] == ""
    settings = saved_settings(dest_root)
    assert settings["crf"] == 28 and settings["crf_for"] == {}


@pytest.mark.parametrize(
    "crf_args, other_crf, setting, printed",
    [
        ([], "30", None, "crf override: 0 for 901_view1"),
        (
            ["--crf", "28"], "28", 28,
            "crf override: 28 for every camera; 0 for 901_view1",
        ),
    ],
)
def test_crf_for_applies_to_its_camera_only_and_goes_before_crf(
    tmp_path, clips, crf_args, other_crf, setting, printed
):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    two_cameras = place_two_cameras(clips["R30"], source_root)

    # 0 is a crf like any other, not an absent one
    result = run_compress_drive(source_root, dest_root, extra_args=[
        *two_cameras, "--crf_for", "901_view1=0", *crf_args,
    ])
    assert result.returncode == 0, result.stderr
    assert printed in result.stdout.splitlines()
    log = read_log(latest_run_dir(dest_root, "compression_"))
    assert log[fname("10-00-00")]["crf"] == "0"
    assert log[fname("10-00-00", view="view2")]["crf"] == other_crf
    settings = saved_settings(dest_root)
    assert settings["crf"] == setting
    assert settings["crf_for"] == {"901_view1": 0}


@pytest.mark.parametrize(
    "crf_args, message",
    [
        (["--crf", "52"], "--crf 52: crf must be from 0 to 51"),
        (["--crf=-1"], "--crf -1: crf must be from 0 to 51"),
        (
            ["--crf_for", "901_view1=52"],
            "--crf_for 901_view1=52: crf must be from 0 to 51",
        ),
        (
            ["--crf_for", "901_view1"],
            "--crf_for 901_view1: give it as SUBJID_VIEW=N",
        ),
        (
            ["--crf_for", "901_view1=low"],
            "--crf_for 901_view1=low: crf 'low' is not an integer",
        ),
    ],
)
def test_an_unusable_crf_option_is_refused_and_nothing_is_written(
    tmp_path, clips, crf_args, message
):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    result = run_compress_drive(source_root, dest_root, extra_args=crf_args)
    assert f"ERROR: {message}. Exiting." in result.stdout
    assert list(dest_root.iterdir()) == []


def test_crf_for_an_unlisted_camera_is_a_warning_and_the_run_goes_on(tmp_path, clips):
    """The wrapper runs compress once per recording run; a camera absent from one
    run's manifests must not leave that run unprocessed."""
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00", crf=30)
    # the subject prefix is not part of the camera's name
    result = run_compress_drive(
        source_root, dest_root, extra_args=["--crf_for", "subj901_view1=23"]
    )
    assert result.returncode == 0, result.stderr
    assert (
        "WARNING: --crf_for: no camera subj901_view1 in the manifest(s), "
        + "which list 901_view1; that override does not apply here"
    ) in result.stdout
    log = read_log(latest_run_dir(dest_root, "compression_"))
    assert log[fname("10-00-00")]["crf"] == "30"  # the manifest's, untouched
    assert dest_path(dest_root, "10-00-00").exists()


def test_a_run_without_crf_options_records_and_prints_no_override(
    tmp_path, clips
):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["C30"], source_root, "10-00-00")
    result = run_compress_drive(source_root, dest_root)
    assert result.returncode == 0, result.stderr
    assert "crf override" not in result.stdout
    settings = saved_settings(dest_root)
    assert settings["crf"] is None and settings["crf_for"] == {}


@pytest.mark.parametrize("min_frames, k, found", [(1, 1, True), (2, 2, False)])
def test_motion_is_judged_on_the_kth_highest_frame_not_an_interpolation(monkeypatch, min_frames, k, found):
    scores = np.array([0.0] * 98 + [0.0005, 0.002])
    monkeypatch.setattr("detect_motion.motion_scores", lambda *a, **kw: (scores, None, None))
    motion = compress_drive.run_motion_detection(Path("clip.mp4"), 99.9, 0.0019, min_frames)
    assert motion is not None
    assert motion.motion_perc < 0.0019  # the interpolated percentile falls between the top two
    assert motion.motion_k == k and motion.found_motion is found


class FramesCapture:
    """A stand-in for cv2.VideoCapture: 60 identical grey frames but for a black one at
    0-based frame 49, which is one of the sampled frames."""

    def __init__(self, _path):
        self.frames: list[npt.NDArray[np.uint8]] = [np.full((90, 120, 3), 0 if i == 49 else 128, dtype=np.uint8) for i in range(60)]

    def read(self):
        return (True, self.frames.pop(0)) if self.frames else (False, None)

    def release(self):
        pass


def test_a_skipped_frame_is_not_scored_and_keeps_its_place_as_nan(monkeypatch):
    monkeypatch.setattr("detect_motion.cv.VideoCapture", FramesCapture)
    motion_scores = detect_motion.motion_scores

    # the strip rule is off in these calls, so the whole frame counts
    every = motion_scores("clip.mp4", False, overlay_strip=None)
    assert isinstance(every, np.ndarray)
    assert every.tolist() == [0.0, 1.0, 0.0]  # sampled frames 39, 49 (black) and 59

    result = motion_scores("clip.mp4", False, skip_frames={49, 50}, return_skipped=True, overlay_strip=None)
    assert isinstance(result, tuple) and len(result) == 2
    np.testing.assert_array_equal(result[0], [0.0, np.nan, 0.0])  # the model never saw black
    assert result[1] == 1  # 50 is not a sampled frame

    warm_up = motion_scores("clip.mp4", False, skip_frames={9}, return_skipped=True, overlay_strip=None)
    assert isinstance(warm_up, tuple) and len(warm_up) == 2
    assert len(warm_up[0]) == 3 and warm_up[1] == 1  # no score, so no place to hold

    with_peak = motion_scores(
        "clip.mp4", False, return_peak=True, skip_frames={49}, return_skipped=True, overlay_strip=None
    )
    assert isinstance(with_peak, tuple) and len(with_peak) == 4
    assert with_peak[2] == 39 and with_peak[3] == 1


def test_statistics_are_taken_over_the_scored_frames_only(monkeypatch):
    scores = np.array([0.0, np.nan, 0.001, 0.003, np.nan, 0.002])
    monkeypatch.setattr("detect_motion.motion_scores", lambda *a, **kw: (scores, None, None, 2))
    motion = compress_drive.run_motion_detection(Path("clip.mp4"), 50, 0.0015, 2, skip_frames={1})
    assert motion is not None
    assert motion.motion_perc == pytest.approx(0.0015) and motion.motion_max == 0.003
    assert motion.n_frames_over_threshold == 2 and motion.fract_frames_exceeding == 0.5
    assert motion.motion_k == 2 and motion.found_motion is True  # the 2nd highest is 0.002
    assert len(motion.motion_by_frame) == 6 and motion.filler_frames_skipped == 2

    scores = np.array([np.nan, np.nan])
    assert compress_drive.run_motion_detection(Path("clip.mp4"), 50, 0.0015, skip_frames={1}) is None


BRIGHTNESS_COLUMNS = ["y_mean", "y_p05", "y_p95", "bottom_pile_up_share", "top_pile_up_share"]


def grey_capture(frames: list[npt.NDArray[np.uint8]]):
    """A FramesCapture that delivers the given frames."""

    def make(path):
        capture = FramesCapture(path)
        capture.frames = list(frames)
        return capture

    return make


def test_brightness_means_and_percentiles_are_over_the_scored_frames(monkeypatch):
    # frame i has grey level i; the scored frames are 39, 49, ..., 139
    frames = [np.full((90, 120, 3), i, dtype=np.uint8) for i in range(140)]
    monkeypatch.setattr("detect_motion.cv.VideoCapture", grey_capture(frames))

    brightness: list[detect_motion.Brightness] = []
    scores = detect_motion.motion_scores("clip.mp4", False, brightness=brightness)
    assert isinstance(scores, np.ndarray) and len(scores) == 11
    assert len(brightness) == 1
    assert brightness[0].y_mean == pytest.approx(89)
    assert brightness[0].y_p05 == pytest.approx(44) and brightness[0].y_p95 == pytest.approx(134)
    assert brightness[0].bottom_pile_up_share == 0 and brightness[0].top_pile_up_share == 0

    # a skipped filler frame is left out: without 139 the mean is that of 39..129
    skipped: list[detect_motion.Brightness] = []
    _ = detect_motion.motion_scores("clip.mp4", False, skip_frames={139}, brightness=skipped)
    assert skipped[0].y_mean == pytest.approx(84)


def test_brightness_pile_up_shares_and_luminance_weights(monkeypatch):
    # of the 45 rows of every second one: 5 black, 9 white, 31 pure red (Y 76.245)
    frame = np.full((90, 120, 3), (0, 0, 255), dtype=np.uint8)
    frame[:10] = 0
    frame[10:28] = 255
    monkeypatch.setattr("detect_motion.cv.VideoCapture", grey_capture([frame] * 60))

    brightness: list[detect_motion.Brightness] = []
    _ = detect_motion.motion_scores("clip.mp4", False, brightness=brightness)
    assert brightness[0].y_mean == pytest.approx((9 * 255 + 31 * 0.299 * 255) / 45)
    assert brightness[0].bottom_pile_up_share == pytest.approx(5 / 45)
    assert brightness[0].top_pile_up_share == pytest.approx(9 / 45)


def test_no_brightness_where_no_frame_is_scored(monkeypatch):
    frames = [np.full((90, 120, 3), 128, dtype=np.uint8) for _ in range(30)]  # warm-up only
    monkeypatch.setattr("detect_motion.cv.VideoCapture", grey_capture(frames))
    brightness: list[detect_motion.Brightness] = []
    _ = detect_motion.motion_scores("clip.mp4", False, brightness=brightness)
    assert brightness == []


def test_brightness_is_logged_for_a_scored_clip_and_blank_for_a_copied_one(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    _ = place_clip(clips["C30"], source_root, "10-01-00")  # already compressed
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4", "--motion_detection"])
    assert result.returncode == 0, result.stderr
    assert "brightness statistics of every scored clip are logged" in result.stdout

    run_dir = latest_run_dir(dest_root, "compression_")
    log = read_log(run_dir)
    scored, copied = log[fname("10-00-00")], log[fname("10-01-00")]
    assert list(scored)[-6:] == ["filler_frames_skipped", *BRIGHTNESS_COLUMNS]
    for name in ("y_mean", "y_p05", "y_p95"):
        assert 0 <= float(scored[name]) <= 255
    for name in ("bottom_pile_up_share", "top_pile_up_share"):
        assert 0 <= float(scored[name]) <= 1
    for name in BRIGHTNESS_COLUMNS:
        assert scored[name] == f"{float(scored[name]):.4g}"  # 4 significant digits
        assert copied[name] == ""

    confirm = run_confirm_and_delete(source_root, dest_root, extra_args=["--min_age_hours", "0"])
    assert confirm.returncode == 0, confirm.stderr
    inspection = read_log(latest_run_dir(dest_root, "confirm_"))[fname("10-00-00")]
    assert not set(BRIGHTNESS_COLUMNS) & set(inspection)


def test_motion_detection_off_leaves_the_brightness_columns_blank(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    assert result.returncode == 0, result.stderr
    assert "brightness statistics" not in result.stdout
    row = read_log(latest_run_dir(dest_root, "compression_"))[fname("10-00-00")]
    assert [row[name] for name in BRIGHTNESS_COLUMNS] == [""] * 5


def one_change(top: int, bottom: int) -> list[npt.NDArray[np.uint8]]:
    """60 grey frames of which frame 49, a sampled one, is black in the given rows."""
    frames = [np.full((90, 120, 3), 128, dtype=np.uint8) for _ in range(60)]
    frames[49][top:bottom] = 0
    return frames


def scored(
    monkeypatch,
    frames: list[npt.NDArray[np.uint8]],
    overlay_strip: float | None = 0.91,
    brightness: "list[detect_motion.Brightness] | None" = None,
) -> list[float]:
    monkeypatch.setattr("detect_motion.cv.VideoCapture", grey_capture(frames))
    scores = detect_motion.motion_scores("clip.mp4", False, overlay_strip=overlay_strip, brightness=brightness)
    assert isinstance(scores, np.ndarray)
    return cast("list[float]", scores.tolist())


def test_a_change_inside_the_overlay_strip_is_counted_only_with_the_strip_off(monkeypatch):
    frames = one_change(84, 90)  # the strip of a 90-row frame starts at row 81
    monkeypatch.setattr("detect_motion.cv.VideoCapture", grey_capture(frames))
    default = detect_motion.motion_scores("clip.mp4", False)
    assert isinstance(default, np.ndarray) and not default.any()
    assert scored(monkeypatch, frames, overlay_strip=None)[1] > 0


def test_a_change_above_the_overlay_strip_scores_the_same_with_and_without_it(monkeypatch):
    frames = one_change(30, 60)
    with_strip = scored(monkeypatch, frames)
    assert with_strip[1] > 0
    assert with_strip == scored(monkeypatch, frames, overlay_strip=None)


def test_the_brightness_takes_the_whole_frame_the_overlay_strip_included(monkeypatch):
    with_strip: list[detect_motion.Brightness] = []
    without: list[detect_motion.Brightness] = []
    _ = scored(monkeypatch, one_change(84, 90), brightness=with_strip)
    _ = scored(monkeypatch, one_change(84, 90), overlay_strip=None, brightness=without)
    assert with_strip == without and with_strip[0].bottom_pile_up_share > 0


def test_the_recorders_running_clock_is_not_counted(monkeypatch):
    # at 800x600 the running clock survives the reduction and the opening
    width, height = 800, 600
    if TYPE_CHECKING:
        import ratrixcam_server as server
    else:
        server = pytest.importorskip("ratrixcam_server", exc_type=ImportError)
    frames: list[npt.NDArray[np.uint8]] = []
    writer = SimpleNamespace(write=frames.append)
    params = SimpleNamespace(width=width, height=height)
    for i in range(100):
        stamp = datetime(2025, 1, 1, 12, 0, i % 60, i * 9973 % 1_000_000)
        frame = np.full((height, width, 3), 128, dtype=np.uint8)
        # stand-ins with the only members write_frame uses
        server.write_frame(writer, frame, params, stamp, "cam1 Study")  # pyright: ignore[reportArgumentType]

    # whether the clock registers with the strip off depends on the OpenCV
    # build's text rendering (it does on macOS, not on the Linux runner), so
    # only the default is asserted: the text is never counted
    assert not any(scored(monkeypatch, frames))


@pytest.mark.parametrize(
    "extra, setting, printed",
    [
        ([], 0.91, "overlay strip from 0.91 of the height not counted"),
        (["--overlay_strip", "0.8"], 0.8, "overlay strip from 0.8 of the height not counted"),
        (["--overlay_strip", "-1"], None, "overlay strip off"),
        (["--overlay_strip", "none"], None, "overlay strip off"),
    ],
)
def test_the_overlay_strip_of_a_run_is_saved_and_printed(tmp_path, clips, extra, setting, printed):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["C30"], source_root, "10-00-00")
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4", "--motion_detection", *extra])
    assert result.returncode == 0, result.stderr
    assert printed in result.stdout
    run_dir = latest_run_dir(dest_root, "compression_")
    assert json.loads((run_dir / "settings.json").read_text())["overlay_strip"] == setting


@pytest.mark.parametrize("given, passed", [(None, 0.91), (-1.0, None), (0.5, 0.5)])
def test_a_run_passes_its_overlay_strip_to_the_scoring(tmp_path, clips, monkeypatch, given, passed):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    seen: list[float | None] = []

    def scores(*_args, **kwargs):
        seen.append(kwargs["overlay_strip"])
        return np.array([0.0]), np.zeros((90, 120, 3), dtype=np.uint8), 39

    monkeypatch.setattr("detect_motion.motion_scores", scores)
    options = {} if given is None else {"overlay_strip": given}
    _ = compress_drive.main(
        input=source_root, output=dest_root, manifest=[manifest_path(source_root)],
        studyname=STUDYNAME, subject_prefix=SUBJECT_PREFIX,
        motion_percentile=99.9, motion_threshold=0.0, n_threads=4,
        compress_spd="veryfast", recompress=False,
        overwrite_raw=False, overwrite_compressed=False,
        motion_detection=True, motion_review=False, **options,
    )
    assert seen == [passed]


def test_filler_frames_are_the_duplicate_and_blank_rows_and_a_cut_off_last_line_is_ignored(tmp_path, capsys):
    clip = tmp_path / "clip.mp4"
    assert compress_drive.read_filler_frames(clip) is None
    _ = (tmp_path / "clip_frames.csv").write_text(
        "frame,arrived,waited_s,worked_s,kind\n0,t,0,0,frame\n1,t,0,0,duplicate\n2,t,0,0,blank\n3,t,0"
    )
    assert compress_drive.read_filler_frames(clip) == {1, 2}
    assert capsys.readouterr().out == ""


def test_listed_file_missing_at_source_is_flagged(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    add_manifest_row(source_root, "Old Study_subj901_view1_20250101/missing.mp4", "901", "view1", "2025-01-01 10:05:00")

    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    assert result.returncode == 0, result.stderr
    log = read_log(latest_run_dir(dest_root, "compression_"))
    assert log[fname("10-00-00")]["status"] == "compressed"
    assert log["missing.mp4"]["status"] == "missing_source"
    assert is_true(log["missing.mp4"]["action_item"])


def test_no_studyname_and_blank_prefix_shape_the_destination(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    import subprocess, sys
    from helpers import VIDEOPROC_DIR
    cmd = [sys.executable, "compress_drive.py", str(source_root), str(dest_root), "--manifest", str(manifest_path(source_root)),
           "--subject_prefix", "", "--n_threads", "4"]
    result = subprocess.run(cmd, cwd=VIDEOPROC_DIR, input="\n", capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr
    assert (dest_root / "901" / "901_view1_20250101" / fname("10-00-00")).exists()


def test_manifest_missing_a_required_column_stops_the_run(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    _ = manifest_path(source_root).write_text("path,subjID,clip_start\nx.mp4,901,2025-01-01 10:00:00\n")
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    assert result.returncode == 0, result.stderr
    assert "ERROR" in result.stdout and "missing column(s) view" in result.stdout
    assert not (latest_run_dir(dest_root, "compression_") / "compression_log.csv").exists()


def test_the_run_summary_ends_with_the_clip_count_total_time_and_rate(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["C30"], source_root, "10-00-00")
    _ = place_clip(clips["C30"], source_root, "10-01-00")
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    assert result.returncode == 0, result.stderr
    wanted = re.compile(r"2 clips in \d+:\d\d:\d\d, \d+\.\d clips/min")
    timing = [line for line in result.stdout.splitlines() if wanted.fullmatch(line)]
    assert len(timing) == 1
    assert result.stdout.index("==== run summary ====") < result.stdout.index(timing[0])
    assert timing[0] in (latest_run_dir(dest_root, "compression_") / "terminal.log").read_text()
    assert "\r" not in result.stdout


def test_repeated_lines_prints_the_first_files_of_each_reason_and_counts_the_rest(capsys):
    from progress import RepeatedLines

    repeats = RepeatedLines("some_log.csv")
    for i in range(8):
        repeats.say("disk full", f"file{i}: disk full")
    repeats.say("no permission", "other: no permission")
    assert capsys.readouterr().out.splitlines() == [f"file{i}: disk full" for i in range(5)] + ["other: no permission"]
    assert repeats.summary() == ["3 more file(s): disk full; every one is listed in some_log.csv"]

    # several lines of one file count as one file, and all print if it is shown
    repeats = RepeatedLines("some_log.csv", shown=1)
    for name in ("a", "b"):
        for attempt in (1, 2):
            repeats.say("failed", f"{name} attempt {attempt}", file=name)
    assert capsys.readouterr().out.splitlines() == ["a attempt 1", "a attempt 2"]
    assert repeats.summary() == ["1 more file(s): failed; every one is listed in some_log.csv"]


def test_clips_too_short_for_motion_detection_are_warned_of_five_times(tmp_path, clips, monkeypatch):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    for minute in range(7):
        _ = place_clip(clips["R30"], source_root, f"10-{minute:02d}-00")
    # no scored frame, as for a clip that ends within the warm-up
    monkeypatch.setattr("detect_motion.motion_scores", lambda *a, **kw: (np.array([]), None, None))

    _ = compress_drive.main(
        input=source_root, output=dest_root, manifest=[manifest_path(source_root)],
        studyname=STUDYNAME, subject_prefix=SUBJECT_PREFIX,
        motion_percentile=99.9, motion_threshold=0.0, n_threads=4,
        compress_spd="veryfast", recompress=False,
        overwrite_raw=False, overwrite_compressed=False,
        motion_detection=True, motion_review=False,
    )

    run_dir = latest_run_dir(dest_root, "compression_")
    lines = (run_dir / "terminal.log").read_text().splitlines()
    assert len([line for line in lines if line.endswith(" has not enough frames for motion detection")]) == 5
    more = "    2 more file(s): has not enough frames for motion detection; every one is listed in compression_log.csv"
    assert lines.count(more) == 1
    assert lines.index(more) < lines.index("==== run summary ====")
    log = read_log(run_dir)
    assert len(log) == 7 and {row["status"] for row in log.values()} == {"compressed"}


def test_failed_copies_of_one_reason_are_warned_of_for_five_files(tmp_path, clips, monkeypatch):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    for minute in range(7):
        clip = place_clip(clips["C30"], source_root, f"10-{minute:02d}-00")
        _ = clip.with_name(clip.stem + "_frames.csv").write_text("frame,arrived,waited_s,worked_s,kind\n")
    real_copy = shutil.copy2

    def copy_all_but_frame_times(source, target):
        if str(source).endswith("_frames.csv"):
            raise OSError(28, "No space left on device", str(target))  # the text names the file
        return real_copy(source, target)

    monkeypatch.setattr("compress_drive.shutil.copy2", copy_all_but_frame_times)
    monkeypatch.setattr("compress_drive.time.sleep", lambda _seconds: None)

    encode_in_process(source_root, dest_root)

    run_dir = latest_run_dir(dest_root, "compression_")
    lines = (run_dir / "terminal.log").read_text().splitlines()
    assert len([line for line in lines if line.startswith("WARNING: Failed to copy ")]) == 25  # 5 files, 5 attempts
    assert len([line for line in lines if line.startswith("    WARNING: frame-time file not copied beside it: ")]) == 5
    for reason in ("copy attempt failed", "frame-time file not copied beside it"):
        assert (
            f"    2 more file(s): {reason}: [Errno 28] No space left on device; every one is listed in compression_log.csv"
            in lines
        )
    log = read_log(run_dir)
    assert len(log) == 7
    assert all(row["error"].startswith("WARNING: frame-time file not copied") for row in log.values())


def test_a_path_listed_twice_is_processed_once(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    target = place_clip(clips["R30"], source_root, "10-00-00")
    add_manifest_row(source_root, target.relative_to(source_root).as_posix(), "901", "view1", "2025-01-01 10:00:00")
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    assert result.returncode == 0, result.stderr
    assert "duplicate" in result.stdout.lower() or "already listed" in result.stdout
    assert "clips listed in the manifest(s): 1" in result.stdout


# ---------------------------------------------------------------------------
# the encode is written under a temporary name and renamed only when complete
# ---------------------------------------------------------------------------

def cut_short(how: str, written_to: list[Path]):
    """A stand-in for subprocess.run: ffmpeg leaves part of a file and then ends as `how`
    says; every other command runs as usual."""
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if command[0] != "ffmpeg":
            return real_run(command, *args, **kwargs)
        target = Path(command[-1])
        written_to.append(target)
        _ = target.write_bytes(b"part of an encode")
        if how == "ffmpeg fails":
            raise subprocess.CalledProcessError(1, command, stderr=b"No space left on device")
        if how == "interrupted":
            raise KeyboardInterrupt
        return subprocess.CompletedProcess(command, 0)  # success reported, output unusable

    return run


def encode_in_process(source_root: Path, dest_root: Path) -> None:
    _ = compress_drive.main(
        input=source_root, output=dest_root, manifest=[manifest_path(source_root)],
        studyname=STUDYNAME, subject_prefix=SUBJECT_PREFIX,
        motion_percentile=99.9, motion_threshold=0.0, n_threads=4,
        compress_spd="veryfast", recompress=False,
        overwrite_raw=False, overwrite_compressed=True,
        motion_detection=False, motion_review=True,
    )


@pytest.mark.parametrize("how", ["ffmpeg fails", "output invalid", "interrupted"])
def test_an_unfinished_encode_leaves_the_existing_destination_as_it_was(tmp_path, clips, monkeypatch, how):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    existing = dest_path(dest_root, "10-00-00")
    place(clips["C30"], existing)
    before = existing.read_bytes()
    written_to: list[Path] = []
    monkeypatch.setattr(subprocess, "run", cut_short(how, written_to))  # compress_drive's is this same module

    if how == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            encode_in_process(source_root, dest_root)
    else:
        encode_in_process(source_root, dest_root)
        row = read_log(latest_run_dir(dest_root, "compression_"))[fname("10-00-00")]
        assert row["status"] == "output_invalid" and is_true(row["action_item"])
        assert row["output_path"] == str(existing)
        assert row["compression_success"] == str(how != "ffmpeg fails")

    assert written_to == [existing.with_name(existing.name + ".part")]
    assert existing.read_bytes() == before
    assert list(existing.parent.iterdir()) == [existing]


def test_a_finished_encode_replaces_the_destination_and_leaves_no_temporary_file(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    existing = dest_path(dest_root, "10-00-00")
    place(clips["C30"], existing)
    before = existing.read_bytes()

    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4", "--overwrite_compressed"])
    assert result.returncode == 0, result.stderr

    row = read_log(latest_run_dir(dest_root, "compression_"))[fname("10-00-00")]
    assert row["status"] == "compressed" and row["output_path"] == str(existing)
    assert existing.read_bytes() != before
    assert list(existing.parent.iterdir()) == [existing]
    assert ".part" not in result.stdout

