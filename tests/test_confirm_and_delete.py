"""Behavioral tests for confirm_and_delete.py. Scenarios A/B/D run in sequence against the
tree compress_drive's three runs (run1/run2/run3) left behind, after the "preparation"
mutations described in the test brief. Scenario C and the source/destination-nesting checks
use their own independent, minimal layouts."""

import os
import re
import subprocess
import sys
import time

import pytest

from helpers import (
    NEAR_MISS_TIME, T11_DATE, T11_TIME, T12_TIME, TIMES, VIDEOPROC_DIR,
    add_manifest_row, dest_path, fname, is_true, latest_run_dir, manifest_path, place, place_clip, read_log, read_rows,
    run_compress_drive, run_confirm_and_delete, session_folder_path, source_path,
)


@pytest.fixture(scope="module")
def cd_prepared(run3, layout, clips):
    _ = run3  # requested so that compress_drive's three runs have happened first
    source_root, dest_root, _ = layout

    _ = place_clip(clips["R30"], source_root, T12_TIME)
    place(clips["R30"], dest_path(dest_root, T12_TIME))

    place(clips["C30_corrupt"], dest_path(dest_root, TIMES["t01"]))
    place(clips["junk"], dest_path(dest_root, TIMES["t05"]))
    dest_path(dest_root, TIMES["t02"]).unlink()

    # frame-time files beside clips scenario D deletes: t11's with a matching copy beside the destination clip, t03's
    # with none (compressed before the copies existed); and beside t05 (flagged, kept). t01's is from the layout
    text = "frame,arrived,waited_s,worked_s,kind\n"
    for key, date in (("t03", None), ("t05", None), ("t11", T11_DATE)):
        src = source_path(source_root, TIMES[key]) if date is None else source_path(source_root, T11_TIME, date=date)
        _ = src.with_name(src.name[:-4] + "_frames.csv").write_text(text)
    t11_dest = dest_path(dest_root, T11_TIME, date=T11_DATE)
    _ = t11_dest.with_name(t11_dest.name[:-4] + "_frames.csv").write_text(text)

    return source_root, dest_root


@pytest.fixture(scope="module")
def confirm_a(cd_prepared):
    source_root, dest_root = cd_prepared
    result = run_confirm_and_delete(source_root, dest_root, extra_args=["--min_age_hours", "0", "--decode"])
    assert result.returncode == 0, result.stderr
    run_dir = latest_run_dir(dest_root, "confirm_")
    return {"result": result, "run_dir": run_dir, "log": read_log(run_dir)}


def test_confirm_a_decode_failure_is_flagged(confirm_a):
    row = confirm_a["log"][fname(TIMES["t01"])]
    assert row["status"] == "decode_failed"
    assert is_true(row["action_item"])


def test_confirm_a_missing_destination_is_flagged(confirm_a):
    row = confirm_a["log"][fname(TIMES["t02"])]
    assert row["status"] == "not_at_destination"
    assert is_true(row["action_item"])


def test_confirm_a_clean_match_is_deletable(confirm_a):
    row = confirm_a["log"][fname(TIMES["t03"])]
    assert row["status"] == "already_done"
    assert is_true(row["deletable"])


def test_confirm_a_frame_mismatch_is_collision(confirm_a):
    assert confirm_a["log"][fname(TIMES["t04"])]["status"] == "collision"


def test_confirm_a_unopenable_destination_is_flagged(confirm_a):
    row = confirm_a["log"][fname(TIMES["t05"])]
    assert row["status"] == "destination_invalid"
    assert is_true(row["action_item"])


def test_confirm_a_invalid_source_is_flagged(confirm_a):
    row = confirm_a["log"][fname(TIMES["t09"])]
    assert row["status"] == "invalid_source"
    assert is_true(row["action_item"])


def test_confirm_a_new_raw_at_destination_is_flagged(confirm_a):
    row = confirm_a["log"][fname(T12_TIME)]
    assert row["status"] == "raw_at_destination"
    assert is_true(row["action_item"])


def test_confirm_a_clean_copy_decodes_and_is_deletable(confirm_a):
    row = confirm_a["log"][fname(T11_TIME, date=T11_DATE)]
    assert row["status"] == "already_done"
    assert row["decode_ok"] == "True"
    assert is_true(row["deletable"])


def test_confirm_a_checks_only_listed_files(confirm_a):
    assert "weird_clip.mp4" not in confirm_a["log"]
    assert "stray_one.mp4" not in confirm_a["log"]
    assert (confirm_a["run_dir"] / "inspection_log.csv").exists()
    assert not (confirm_a["run_dir"] / "config.json").exists()


def test_confirm_listed_file_missing_at_source_is_flagged_but_does_not_block_deletion(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["R30"], source_root, "10-00-00")
    assert run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"]).returncode == 0
    add_manifest_row(source_root, "Old Study_subj901_view1_20250101/missing.mp4", "901", "view1", "2025-01-01 10:05:00")
    result = run_confirm_and_delete(source_root, dest_root, extra_args=["--min_age_hours", "0", "--no-decode"], delete=True)
    assert result.returncode == 0, result.stderr
    run_dir = latest_run_dir(dest_root, "confirm_")
    log = read_log(run_dir)
    assert log["missing.mp4"]["status"] == "missing_source"
    assert is_true(log["missing.mp4"]["action_item"])
    assert "no destination copy" in log["missing.mp4"]["skipped_reason"]
    assert "REFUSING" not in result.stdout
    assert not source_path(source_root, "10-00-00").exists()  # the verified clip was deleted anyway
    assert len(read_rows(run_dir / "deletion_log.csv")) == 1


@pytest.mark.parametrize("extra, delete", [
    (["--no-decode"], False),  # report only
    (["--decode"], False),
    (["--decode"], True),
    (["--min_age_hours", "24"], True),  # refused: nothing is decoded
])
def test_confirm_prints_the_clip_count_total_time_and_rate_once(tmp_path, clips, extra, delete):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    _ = place_clip(clips["C30"], source_root, "10-00-00")
    _ = place_clip(clips["C30"], source_root, "10-01-00")
    assert run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"]).returncode == 0
    result = run_confirm_and_delete(source_root, dest_root, extra_args=["--min_age_hours", "0", *extra], delete=delete)
    assert result.returncode == 0, result.stderr
    wanted = re.compile(r"2 clips in \d+:\d\d:\d\d, \d+\.\d clips/min")
    timing = [line for line in result.stdout.splitlines() if wanted.fullmatch(line)]
    assert len(timing) == 1
    assert result.stdout.rindex("==== verification summary ====") < result.stdout.index(timing[0])
    assert "\r" not in result.stdout


def test_confirm_copied_clip_ages_from_the_copy_under_the_default_min_age(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    source = place_clip(clips["C30"], source_root, "10-00-00")
    days_ago = time.time() - 5 * 24 * 3600
    os.utime(source, (days_ago, days_ago))
    assert run_compress_drive(source_root, dest_root, extra_args=["--n_threads", "4"]).returncode == 0

    def inspect() -> dict[str, str]:
        result = run_confirm_and_delete(source_root, dest_root)
        assert result.returncode == 0, result.stderr
        return read_log(latest_run_dir(dest_root, "confirm_"))[fname("10-00-00")]

    row = inspect()  # the copy was just made, however old its source
    assert row["status"] == "too_recent"
    assert not is_true(row["deletable"])

    past_the_gate = time.time() - 25 * 3600
    os.utime(dest_path(dest_root, "10-00-00"), (past_the_gate, past_the_gate))
    row = inspect()
    assert row["status"] == "already_done"
    assert is_true(row["deletable"])


def test_confirm_a_reports_only_nothing_deleted(confirm_a, cd_prepared):
    assert "nothing was deleted" in confirm_a["result"].stdout
    source_root, _ = cd_prepared
    assert source_path(source_root, TIMES["t03"]).exists()


@pytest.fixture(scope="module")
def confirm_b(cd_prepared, confirm_a):
    _ = confirm_a  # requested so that scenario A has run first
    source_root, dest_root = cd_prepared
    result = run_confirm_and_delete(source_root, dest_root, delete=True)
    assert result.returncode == 0, result.stderr
    run_dir = latest_run_dir(dest_root, "confirm_")
    return {"result": result, "run_dir": run_dir, "log": read_log(run_dir)}


def test_confirm_b_default_min_age_makes_fresh_output_too_recent(confirm_b):
    row = confirm_b["log"][fname(TIMES["t03"])]
    assert row["status"] == "too_recent"
    assert is_true(row["action_item"])


def test_confirm_b_refuses_and_skips_decode(confirm_b):
    assert "REFUSING to delete" in confirm_b["result"].stdout
    assert "Decode check skipped" in confirm_b["result"].stdout
    assert "decoding" not in confirm_b["result"].stdout


def test_confirm_b_deletes_nothing(confirm_b, cd_prepared):
    source_root, _ = cd_prepared
    assert not (confirm_b["run_dir"] / "deletion_log.csv").exists()
    assert source_path(source_root, TIMES["t03"]).exists()


def minute_times(n: int) -> list[str]:
    return [f"10-{minute:02d}-00" for minute in range(n)]


def test_confirm_prints_five_flagged_lines_of_one_reason_and_counts_the_rest(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    dest_root.mkdir()
    for clip_time in minute_times(8):
        _ = place_clip(clips["C30"], source_root, clip_time)  # none has a destination copy

    result = run_confirm_and_delete(source_root, dest_root)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    flagged = [line for line in lines if line.startswith("    FLAGGED ")]
    assert len(flagged) == 5
    assert all(line.endswith(": nothing at destination") for line in flagged)
    more = "    3 more file(s): nothing at destination; every one is listed in action_items.csv"
    assert lines.count(more) == 1
    assert lines.index(more) < lines.index("==== verification summary ====")
    assert len(read_rows(latest_run_dir(dest_root, "confirm_") / "action_items.csv")) == 8


def test_confirm_counts_too_recent_clips_of_different_ages_as_one_reason(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    for hours, clip_time in enumerate(minute_times(7), 1):
        _ = place_clip(clips["C30"], source_root, clip_time)
        copy = dest_path(dest_root, clip_time)
        place(clips["C30"], copy)
        written = time.time() - hours * 3600
        os.utime(copy, (written, written))

    result = run_confirm_and_delete(source_root, dest_root)
    assert result.returncode == 0, result.stderr
    flagged = [line for line in result.stdout.splitlines() if line.startswith("    FLAGGED ")]
    assert len(flagged) == 5 and all("h ago; --min_age_hours is 24.0" in line for line in flagged)
    assert (
        "    2 more file(s): destination written less than 24.0 h ago; every one is listed in action_items.csv"
        in result.stdout.splitlines()
    )


def test_confirm_counts_the_decode_failures_after_the_first_five(tmp_path, clips):
    source_root, dest_root = tmp_path / "source", tmp_path / "dest"
    for clip_time in minute_times(7):
        _ = place_clip(clips["C30"], source_root, clip_time)
        place(clips["C30_corrupt"], dest_path(dest_root, clip_time))

    result = run_confirm_and_delete(source_root, dest_root, extra_args=["--min_age_hours", "0", "--decode"])
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len([line for line in lines if line.startswith("    FLAGGED ") and line.endswith(": decode failed")]) == 5
    more = "    2 more file(s): decode failed; every one is listed in action_items.csv"
    assert lines.count(more) == 1
    assert lines.index(more) > next(i for i, line in enumerate(lines) if line.startswith("decoding "))
    assert len(read_rows(latest_run_dir(dest_root, "confirm_") / "action_items.csv")) == 7


def test_confirm_destination_inside_own_source_is_an_error(tmp_path, clips):
    dest2 = tmp_path / "dest2"
    source_c = dest2 / "subj903"
    _ = place_clip(clips["R30"], source_c, "10-00-00", subj_id="903")

    result = run_confirm_and_delete(source_c, dest2, extra_args=["--min_age_hours", "0"])
    assert result.returncode == 0, result.stderr

    run_dir = latest_run_dir(dest2, "confirm_")
    row = read_log(run_dir)[fname("10-00-00", subject="subj903")]
    assert row["status"] == "error"
    assert is_true(row["action_item"])
    assert "inside the source folder" in row["skipped_reason"]


def test_destination_equal_to_source_is_rejected_before_running(tmp_path):
    same_dir = tmp_path / "same"
    same_dir.mkdir()
    result = subprocess.run(
        [sys.executable, "confirm_and_delete.py", str(same_dir), str(same_dir), "--manifest", str(manifest_path(same_dir))],
        cwd=VIDEOPROC_DIR, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "ValueError" in result.stderr


def test_destination_inside_source_is_rejected_before_running(tmp_path):
    source_dir = tmp_path / "source"
    dest_dir = source_dir / "nested_dest"
    dest_dir.mkdir(parents=True)
    result = subprocess.run(
        [sys.executable, "confirm_and_delete.py", str(source_dir), str(dest_dir), "--manifest", str(manifest_path(source_dir))],
        cwd=VIDEOPROC_DIR, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "ValueError" in result.stderr


@pytest.fixture(scope="module")
def confirm_d(cd_prepared, confirm_b):
    _ = confirm_b  # requested so that scenario B has run first
    source_root, dest_root = cd_prepared
    result = run_confirm_and_delete(source_root, dest_root, extra_args=[
        "--min_age_hours", "0", "--delete_partial", "--decode",
    ], delete=True)
    assert result.returncode == 0, result.stderr
    run_dir = latest_run_dir(dest_root, "confirm_")
    return {"result": result, "run_dir": run_dir}


def test_confirm_d_deletes_exactly_the_three_verified_clips_and_the_frame_time_file_with_a_copy(confirm_d, cd_prepared):
    deletion_rows = read_rows(confirm_d["run_dir"] / "deletion_log.csv")
    assert len(deletion_rows) == 4  # three clips, and the frame-time file beside t11, on its own row

    source_root, _ = cd_prepared
    assert not source_path(source_root, TIMES["t03"]).exists()
    assert not source_path(source_root, T11_TIME, date=T11_DATE).exists()
    assert not source_path(source_root, NEAR_MISS_TIME, view="view").exists()
    t11_sidecar = fname(T11_TIME, date=T11_DATE)[:-4] + "_frames.csv"  # its copy sat beside the destination clip
    assert not (source_path(source_root, T11_TIME, date=T11_DATE).parent / t11_sidecar).exists()
    assert any(row["input_path"].endswith(t11_sidecar) for row in deletion_rows)
    t03_sidecar = fname(TIMES["t03"])[:-4] + "_frames.csv"  # no copy at the destination: the only one, left in place
    assert (source_path(source_root, TIMES["t03"]).parent / t03_sidecar).exists()
    assert f"{t03_sidecar} left in place: no copy of its name and size beside the destination clip" in confirm_d["result"].stdout
    for key in ("t01", "t05"):  # their clips were not deleted, so their frame-time files stay
        assert (source_path(source_root, TIMES[key]).parent / (fname(TIMES[key])[:-4] + "_frames.csv")).exists()


def test_confirm_d_removes_the_folders_it_emptied_and_keeps_the_others(confirm_d, cd_prepared):
    source_root, _ = cd_prepared
    assert not session_folder_path(source_root, date=T11_DATE).exists()  # emptied by this run: removed
    assert not session_folder_path(source_root, view="view").exists()
    assert "Removed 2 source folder(s) left empty" in confirm_d["result"].stdout
    assert (session_folder_path(source_root) / "weird_clip.mp4").exists()  # unlisted file keeps its folder
    assert source_path(source_root, TIMES["t01"]).exists()
    assert source_root.exists()

