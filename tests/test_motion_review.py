"""Motion review: peak stills for no-motion clips, the review flag for no-motion clips with
a sampled frame at the threshold, which clips keep a motion time series, and the rank of the
scored frame a clip is judged on."""

import json
import math
from pathlib import Path

import pytest
from helpers import (
    fname, is_true, last_index_row, latest_run_dir, place_clip, read_log, read_rows, run_compress_drive,
)

MOVING, STATIC, BLIP = "10-00-00", "10-01-00", "10-02-00"
# 90th percentile: with 87 sampled frames per test clip, one frame over the threshold must
# not count as motion (at 99.9 it would, see the manual)
ARGS = ["--n_threads", "4", "--motion_detection", "--motion_threshold", "0.001", "--motion_percentile", "90"]


def _run(tmp_path, clips, extra=()):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, MOVING)
    _ = place_clip(clips["R30_static"], source_root, STATIC)
    _ = place_clip(clips["R30_blip"], source_root, BLIP)
    result = run_compress_drive(source_root, dest_root, extra_args=[*ARGS, *extra])
    assert result.returncode == 0, result.stderr
    return result, latest_run_dir(dest_root, "compression_")


def test_review_classifies_moving_static_and_blip(tmp_path, clips):
    result, run_dir = _run(tmp_path, clips)
    log = read_log(run_dir)
    moving, static, blip = log[fname(MOVING)], log[fname(STATIC)], log[fname(BLIP)]

    assert is_true(moving["found_motion"]) and moving["motion_review_flag"] == ""
    assert not is_true(static["found_motion"]) and not is_true(static["motion_review_flag"])
    assert static["n_frames_over_threshold"] == "0"
    assert not is_true(blip["found_motion"]) and is_true(blip["motion_review_flag"])
    assert int(blip["n_frames_over_threshold"]) >= 1
    assert float(blip["motion_max"]) >= 0.001

    stills = {p.name for p in (run_dir / "no_motion_stills").glob("*.jpg")}
    assert len(stills) == 2
    assert any(name.startswith(Path(fname(STATIC)).stem) for name in stills)
    assert any(name.startswith(Path(fname(BLIP)).stem) for name in stills)
    assert not any(name.startswith(Path(fname(MOVING)).stem) for name in stills)

    series = {row["clip_filename"] for row in read_rows(run_dir / "motion_timeseries.csv")}
    assert series == {fname(MOVING), fname(STATIC), fname(BLIP)}

    review = read_rows(run_dir / "motion_review.csv")
    assert [row["clip_filename"] for row in review] == [fname(BLIP)]
    still = Path(review[0]["still_path"])
    assert still.exists() and still.name.endswith(f"_frame{review[0]['peak_frame_number']}.jpg")

    assert "no-motion clips: 2" in result.stdout
    assert "flagged for review (>= 1 sampled frame at the threshold): 1 (view1 1)" in result.stdout
    assert "motion review ON" in result.stdout


def test_review_off_keeps_every_timeseries_and_no_stills(tmp_path, clips):
    result, run_dir = _run(tmp_path, clips, extra=["--no-motion_review"])
    assert not (run_dir / "no_motion_stills").exists()
    assert not (run_dir / "motion_review.csv").exists()
    series = {row["clip_filename"] for row in read_rows(run_dir / "motion_timeseries.csv")}
    assert series == {fname(MOVING), fname(STATIC), fname(BLIP)}
    log = read_log(run_dir)
    assert log[fname(BLIP)]["motion_review_flag"] == ""
    assert "motion review OFF" in result.stdout
    assert last_index_row(run_dir.parents[1])["motion_threshold"] == "0.001"


def _series(run_dir):
    rows = read_rows(run_dir / "motion_timeseries.csv")
    return {row["clip_filename"]: [float(x) for x in row["motion_values"].split()] for row in rows}


def test_review_keeps_the_scores_of_an_unflagged_no_motion_clip(tmp_path, clips):
    result, run_dir = _run(tmp_path, clips)
    static = read_log(run_dir)[fname(STATIC)]
    assert not is_true(static["found_motion"]) and not is_true(static["motion_review_flag"])

    values = _series(run_dir)[fname(STATIC)]
    assert len(values) == 87  # one per sampled frame
    # the series is written to 4 significant digits
    assert max(values) == pytest.approx(float(static["motion_max"]), rel=1e-3)
    assert "time series kept for every scored clip" in result.stdout

    # the unflagged clip has a series and is still not listed for review
    review = read_rows(run_dir / "motion_review.csv")
    assert [row["clip_filename"] for row in review] == [fname(BLIP)]
    still = Path(review[0]["still_path"])
    assert still.exists() and still.name.endswith(f"_frame{review[0]['peak_frame_number']}.jpg")
    assert "no-motion clips: 2" in result.stdout
    assert "flagged for review (>= 1 sampled frame at the threshold): 1 (view1 1)" in result.stdout


def test_review_off_keeps_the_scores_of_every_scored_clip(tmp_path, clips):
    result, run_dir = _run(tmp_path, clips, extra=["--no-motion_review"])
    series = _series(run_dir)
    assert set(series) == {fname(MOVING), fname(STATIC), fname(BLIP)}
    assert all(len(values) == 87 for values in series.values())
    assert "time series kept for every scored clip" in result.stdout


def _run_default_percentile(tmp_path, clips, extra=()):
    return _run(tmp_path, clips, extra=["--motion_percentile", "99.9", *extra])  # the later value wins


def test_min_frames_above_the_frames_over_threshold_is_no_motion(tmp_path, clips):
    result, run_dir = _run_default_percentile(tmp_path, clips, extra=["--motion_min_frames", "3"])
    log = read_log(run_dir)
    blip, moving = log[fname(BLIP)], log[fname(MOVING)]
    assert blip["n_frames_over_threshold"] in ("1", "2")
    assert blip["motion_k"] == "3"
    assert not is_true(blip["found_motion"]) and blip["crf"] == "40"
    assert is_true(blip["motion_review_flag"])
    assert is_true(moving["found_motion"]) and moving["motion_k"] == "3"
    assert "at least 3 scored frame(s)" in result.stdout
    assert json.loads((run_dir / "settings.json").read_text())["motion_min_frames"] == 3


def test_default_min_frames_judges_a_short_clip_on_its_highest_frame(tmp_path, clips):
    result, run_dir = _run_default_percentile(tmp_path, clips)
    log = read_log(run_dir)
    assert {name: is_true(row["found_motion"]) for name, row in log.items()} == {
        fname(MOVING): True, fname(STATIC): False, fname(BLIP): True,
    }
    assert [row["motion_k"] for row in log.values()] == ["1", "1", "1"]
    assert "at least 1 scored frame(s)" in result.stdout
    assert json.loads((run_dir / "settings.json").read_text())["motion_min_frames"] == 1


def test_k_follows_the_percentile_where_that_is_more_than_the_minimum(tmp_path, clips):
    _, run_dir = _run(tmp_path, clips, extra=["--motion_min_frames", "3"])  # 90th percentile
    log = read_log(run_dir)
    for name, values in _series(run_dir).items():
        assert log[name]["motion_k"] == str(round(0.10 * len(values))) == "9"


def test_min_frames_above_the_number_of_scored_frames_asks_for_all_of_them(tmp_path, clips):
    _, run_dir = _run(tmp_path, clips, extra=["--motion_min_frames", "1000"])
    log = read_log(run_dir)
    assert [row["motion_k"] for row in log.values()] == ["87", "87", "87"]
    assert not is_true(log[fname(BLIP)]["found_motion"])


@pytest.mark.parametrize("extra", [[], ["--no-motion_review"]])
def test_copied_clip_is_not_scored_and_has_no_timeseries_row(tmp_path, clips, extra):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30_static"], source_root, STATIC)
    _ = place_clip(clips["C30"], source_root, MOVING)  # already compressed
    result = run_compress_drive(source_root, dest_root, extra_args=[*ARGS, *extra])
    assert result.returncode == 0, result.stderr
    run_dir = latest_run_dir(dest_root, "compression_")
    assert read_log(run_dir)[fname(MOVING)]["status"] == "copied"
    assert set(_series(run_dir)) == {fname(STATIC)}


SIDECAR_HEADER = "frame,arrived,waited_s,worked_s,kind\n"
# 0-based; the sampled frames are 9, 19, ...: 99, 199 and 299 are sampled, 98 and 100 are not
FILLERS = {98: "duplicate", 99: "blank", 100: "blank", 199: "blank", 299: "duplicate"}


def _sidecar_text(n_frames=900):
    rows = [f"{i},2025-01-01 10:01:00.000000,0.0330,0.0010,{FILLERS.get(i, 'frame')}\n" for i in range(n_frames)]
    return SIDECAR_HEADER + "".join(rows)


def _run_static(tmp_path, clips, sidecar_text):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    clip = place_clip(clips["R30_static"], source_root, STATIC)
    if sidecar_text is not None:
        _ = clip.with_name(clip.stem + "_frames.csv").write_text(sidecar_text)
    result = run_compress_drive(source_root, dest_root, extra_args=ARGS)
    assert result.returncode == 0, result.stderr
    run_dir = latest_run_dir(dest_root, "compression_")
    return result, read_log(run_dir)[fname(STATIC)], _series(run_dir)[fname(STATIC)]


def test_sampled_filler_frames_are_not_scored(tmp_path, clips):
    result, row, values = _run_static(tmp_path, clips, _sidecar_text())
    assert len(values) == 87
    # value i is frame 39 + 10 * i: frames 99, 199 and 299 are values 6, 16 and 26
    assert [i for i, value in enumerate(values) if math.isnan(value)] == [6, 16, 26]
    scored = [value for value in values if not math.isnan(value)]
    assert float(row["motion_max"]) == pytest.approx(max(scored), rel=1e-3)
    assert not math.isnan(float(row["motion_perc"]))
    assert row["filler_frames_skipped"] == "3"
    assert "3 sampled filler frame(s) not scored" in result.stdout
    assert "WARNING: frame-time file not read" not in result.stdout


def test_without_a_frame_time_file_every_sampled_frame_is_scored(tmp_path, clips):
    result, row, values = _run_static(tmp_path, clips, None)
    assert len(values) == 87
    assert row["filler_frames_skipped"] == "0"
    assert "filler frame" not in result.stdout


def test_unreadable_frame_time_file_is_a_warning_and_the_clip_is_scored_fully(tmp_path, clips):
    bad_row = "not_a_number,2025-01-01 10:01:00.000000,0.0330,0.0010,blank\n"
    result, row, values = _run_static(tmp_path, clips, _sidecar_text() + bad_row)
    assert "WARNING: frame-time file not read" in result.stdout
    assert len(values) == 87
    assert row["status"] == "compressed" and row["filler_frames_skipped"] == "0"


def test_motion_detection_off_leaves_the_filler_column_blank(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    clip = place_clip(clips["R30_static"], source_root, STATIC)
    _ = clip.with_name(clip.stem + "_frames.csv").write_text(_sidecar_text())
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    assert result.returncode == 0, result.stderr
    assert read_log(latest_run_dir(dest_root, "compression_"))[fname(STATIC)]["filler_frames_skipped"] == ""


def test_motion_detection_off_writes_no_timeseries(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30_static"], source_root, STATIC)
    result = run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"])
    assert result.returncode == 0, result.stderr
    run_dir = latest_run_dir(dest_root, "compression_")
    assert read_log(run_dir)[fname(STATIC)]["status"] == "compressed"
    assert not (run_dir / "motion_timeseries.csv").exists()
