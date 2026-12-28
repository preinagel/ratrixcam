"""Run-metadata automation (GitHub #34): the ratrixcam side (terminal log, config copy,
shutdown collection) tested without cameras, and the videoproc side (transfer, verification,
deletion of ratrixcam_run_metadata folders) driven through the CLIs."""

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple, cast

import pytest
from pydantic import ValidationError

from helpers import VIDEOPROC_DIR

REPO = VIDEOPROC_DIR.parent
sys.path.insert(0, str(REPO))
from ratrixcam_manifest import write_row  # noqa: E402
from ratrixcam_naming import NOTES_FILENAME, RUN_METADATA_DIRNAME, STILLS_DIRNAME, manifest_warning, manifests_dir, temp_manifests_dir  # noqa: E402
import ratrixcam_run_metadata  # noqa: E402
from ratrixcam_naming import STATUS_FILENAME  # noqa: E402
import ratrixcam_server  # noqa: E402
from ratrixcam_run_metadata import STOP_SPACE_FACTOR, RunMetadata, main, save_drive_problem  # noqa: E402
from ratrixcam_utils import BLANK_IMAGE, CameraConfig, Config, not_writable, place_offline_stills, stills_dir, temp_is_clear  # noqa: E402


class Usage(NamedTuple):
    """What shutil.disk_usage returns, for the tests that stand in for it."""

    total: int
    used: int
    free: int


def make_config(tmp_path: Path) -> tuple[Config, Path]:
    temp, save, stills = tmp_path / "temp", tmp_path / "save", tmp_path / "temp" / "status"
    for d in (temp, save, stills):
        d.mkdir(parents=True, exist_ok=True)
    data = {
        "study_label": "Test", "subject_prefix": "subj", "cameras": [{"subjID": "001", "view": "cam1", "position": "A"}],
        "default_crf": 25, "default_fps": 30, "default_width": 640, "default_height": 480, "default_cam_exposure": -8.0,
        "time_slice": 60, "preview_interval": 1, "save_path": str(save), "temp_path": str(temp),
    }
    config_path = tmp_path / "camera_config_in_use.json"
    _ = config_path.write_text(json.dumps(data, indent=2))
    return Config.model_validate(data), config_path


def test_a_preview_interval_below_one_is_refused_by_the_config_model(tmp_path: Path):
    """The still-write check divides by preview_interval, so the model (which the config
    editor validates through as well) refuses 0 and below."""
    config, _ = make_config(tmp_path)
    data = config.model_dump()
    assert Config.model_validate({**data, "preview_interval": 1}).preview_interval == 1
    for bad in (0, -1):
        with pytest.raises(ValidationError) as caught:
            _ = Config.model_validate({**data, "preview_interval": bad})
        assert "preview_interval" in str(caught.value)


# ----------------------------------------------------------------- ratrixcam side

@pytest.fixture(autouse=True)
def no_end_pause(monkeypatch):
    """The shutdown's pause for the viewer, zero in the tests."""
    monkeypatch.setattr(ratrixcam_run_metadata, "END_PAUSE_INTERVALS", 0)


SYSTEM_LOG_TEXT = "Timestamp Ty Process[PID:TID]\n2026-01-02 03:04:05.000 Df powerd[1:1] woke\n"


@pytest.fixture(scope="module")
def stand_in_log_folder(tmp_path_factory) -> Path:
    """A folder holding an executable named log that prints SYSTEM_LOG_TEXT."""
    folder = tmp_path_factory.mktemp("stand_in_log")
    script = folder / "log"
    _ = script.write_text(f"#!/bin/sh\ncat <<'END'\n{SYSTEM_LOG_TEXT}END\n")
    script.chmod(0o755)
    return folder


def stand_in_for_log(monkeypatch, answer) -> list[list[str]]:
    """Make subprocess.run hand every `log` command to answer(command, **kwargs) and run any
    other command as usual. Returns the list the `log` commands are recorded in."""
    real_run = subprocess.run
    commands: list[list[str]] = []

    def run(command, *args, **kwargs):
        if command[0] != "log":
            return real_run(command, *args, **kwargs)
        commands.append(command)
        return answer(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)  # the module's subprocess is this same one
    return commands


def two_log_lines(command, stdout, **_kwargs) -> subprocess.CompletedProcess[str]:
    _ = stdout.write(SYSTEM_LOG_TEXT)
    return subprocess.CompletedProcess(command, 0, stderr="")


@pytest.fixture(autouse=True)
def system_log_commands(monkeypatch, stand_in_log_folder) -> list[list[str]]:
    """No test runs the real `log`, which reads the machine's whole log store: this process
    gets two_log_lines, and a program a test starts finds the stand-in first on its PATH.
    Returns the `log` commands this process gave."""
    monkeypatch.setenv("PATH", f"{stand_in_log_folder}{os.pathsep}{os.environ['PATH']}")
    return stand_in_for_log(monkeypatch, two_log_lines)


def test_terminal_log_captures_parent_and_spawned_child_output(tmp_path):
    """Run a tiny program in a subprocess so the fd juggling cannot disturb pytest itself."""
    config, config_path = make_config(tmp_path)
    program = textwrap.dedent(f"""
        import multiprocessing, os, sys
        sys.path.insert(0, {str(REPO)!r})
        from ratrixcam_run_metadata import RunMetadata
        from ratrixcam_utils import load_settings

        def child():
            print("CHILD says hello")

        if __name__ == "__main__":
            multiprocessing.set_start_method("spawn")
            config = load_settings({str(config_path)!r})
            run = RunMetadata(config, {str(config_path)!r})
            run.start_terminal_log()
            print("PARENT before child")
            p = multiprocessing.Process(target=child); p.start(); p.join()
            print("PARENT after child")
            tee_detached = os.getsid(run.terminal_log._tee.pid) != os.getsid(0)
            run.terminal_log.stop()
            print("AFTER STOP: terminal only")
            print("TEE DETACHED", tee_detached)
            print(run.log_path)
    """)
    script = tmp_path / "prog.py"
    script.write_text(program)
    result = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    log_path = Path(result.stdout.strip().splitlines()[-1])
    log = log_path.read_text()
    for line in ("code version", "PARENT before child", "CHILD says hello", "PARENT after child"):
        assert line in log, f"missing from log: {line!r}\n{log}"
    assert "AFTER STOP" not in log
    assert "AFTER STOP: terminal only" in result.stdout  # terminal restored after stop
    assert "TEE DETACHED True" in result.stdout  # a terminal Ctrl-C must not reach the log writer
    assert log_path.parent == Path(config.temp_path)


def test_record_start_lays_down_the_run_folder_in_temp_and_a_provisional_copy(tmp_path):
    config, config_path = make_config(tmp_path)
    run = RunMetadata(config, config_path, started=datetime(2026, 1, 2, 3, 4, 5))
    assert re.fullmatch(r"ratrixcam_20260102_030405_[0-9a-f]{8}", run.run_id)
    run.record_start()
    assert run.temp_run_dir == Path(config.temp_path) / RUN_METADATA_DIRNAME
    assert run.run_dir == Path(config.save_path) / RUN_METADATA_DIRNAME / run.run_id
    for folder in (run.temp_run_dir, run.run_dir):
        assert json.loads((folder / Path(config_path).name).read_text())["study_label"] == "Test"
    assert (run.temp_run_dir / NOTES_FILENAME).read_text().startswith("Notes for this recording run")
    assert not (run.run_dir / NOTES_FILENAME).exists()  # one notes file only, in temp


def test_temp_is_clear(tmp_path):
    assert temp_is_clear(str(tmp_path / "absent"))
    (tmp_path / ".DS_Store").write_bytes(b"")
    assert temp_is_clear(str(tmp_path))
    (tmp_path / "leftover.txt").write_text("x")
    assert not temp_is_clear(str(tmp_path))


def test_place_offline_stills_puts_the_placeholder_under_each_camera_name(tmp_path):
    config, _ = make_config(tmp_path)
    place_offline_stills(config)
    stills = Path(stills_dir(config.temp_path))
    assert sorted(p.name for p in stills.iterdir()) == ["cam_subj001_cam1_status.png"]
    assert (stills / "cam_subj001_cam1_status.png").read_bytes() == Path(BLANK_IMAGE).read_bytes()


def test_not_writable_probes_with_a_file_it_removes_again(tmp_path, capsys):
    assert not_writable(str(tmp_path)) is None
    assert list(tmp_path.iterdir()) == []
    assert capsys.readouterr().out == ""


def test_not_writable_names_the_reason(tmp_path, monkeypatch):
    def refuse(*_a, **_k):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr("builtins.open", refuse)
    assert not_writable(str(tmp_path)) == "Read-only file system"


def test_not_writable_tolerates_a_probe_it_cannot_remove(tmp_path, monkeypatch, capsys):
    def no_remove(_p):
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr("os.remove", no_remove)
    assert not_writable(str(tmp_path)) is None
    assert "WARNING: could not remove the write-test file" in capsys.readouterr().out


def test_collect_at_shutdown_moves_the_run_folder_with_stills_and_loose_files(tmp_path):
    config, config_path = make_config(tmp_path)
    run = RunMetadata(config, config_path)
    run.record_start()
    temp = Path(config.temp_path)
    _ = (run.temp_run_dir / NOTES_FILENAME).write_text("notes edited during the run\n")
    _ = (Path(stills_dir(config.temp_path)) / "cam_cam1_status.png").write_bytes(b"png")
    _ = (temp / "Screenshot 2026-01-02.png").write_bytes(b"shot")
    (run.temp_run_dir / "manifests").mkdir()
    _ = (run.temp_run_dir / "manifests" / "subj001_cam1_manifest.csv").write_text("path,subjID,view,clip_start,row_written,crf\n")
    _ = (temp / ".DS_Store").write_bytes(b"")
    _ = run.log_path.write_text("fake terminal log\n")
    empty_cam_dir = temp / "Test_cam1"
    empty_cam_dir.mkdir()
    busy_cam_dir = temp / "Test_cam2"
    busy_cam_dir.mkdir()
    _ = (busy_cam_dir / "cam2_20260102_03-04-05.mp4").write_bytes(b"not a video, and no manifest row")  # a clip cut off by a kill

    run.collect_at_shutdown()
    run.collect_at_shutdown()  # idempotent

    assert (run.run_dir / STILLS_DIRNAME / "cam_cam1_status.png").read_bytes() == b"png"
    assert (run.run_dir / "Screenshot 2026-01-02.png").exists()
    assert (run.run_dir / run.log_path.name).read_text() == "fake terminal log\n"
    assert (run.run_dir / NOTES_FILENAME).read_text() == "notes edited during the run\n"
    assert (run.run_dir / Path(config_path).name).exists()
    assert manifests_dir(config.save_path, run.run_id) == run.run_dir / "manifests"
    assert (run.run_dir / "manifests" / "subj001_cam1_manifest.csv").read_text().startswith("path,")
    assert not run.temp_run_dir.exists()  # moved, not copied
    assert not (temp / "Screenshot 2026-01-02.png").exists()
    assert not Path(stills_dir(config.temp_path)).exists()  # emptied stills folder removed
    assert not run.log_path.exists()
    assert not empty_cam_dir.exists()
    assert not busy_cam_dir.exists()  # its rowless, unopenable clip was deleted, then the emptied folder
    assert not temp.exists()


def test_collect_at_shutdown_adds_rows_the_cameras_could_not_write(tmp_path, capsys):
    config, config_path = make_config(tmp_path)
    run = RunMetadata(config, config_path)
    run.record_start()
    temp = Path(config.temp_path)
    (run.temp_run_dir / "manifests").mkdir()
    _ = (run.temp_run_dir / "manifests" / "subj001_cam1_manifest.csv").write_text(
        "path,subjID,view,clip_start,row_written,crf\nTest_subj001_cam1_20260102/a.mp4,001,cam1,2026-01-02 03:04:05.000,2026-01-02 03:05:05.000,25\n"
    )
    _ = run.log_path.write_text(
        "some output\n"
        + "WARNING: could not add b.mp4 to the manifest after 3 attempts: boom\n"
        + manifest_warning("subj001_cam1_manifest.csv", "Test_subj001_cam1_20260102/b.mp4", "001", "cam1", "2026-01-02 03:05:05.000", 25) + "\n"
        + manifest_warning("subj001_cam1_manifest.csv", "Test_subj001_cam1_20260102/c.mp4", "001", "cam1", "2026-01-02 03:06:05.000", 25) + "\n"
        + manifest_warning("subj002_cam2_manifest.csv", "Test_subj002_cam2_20260102/z.mp4", "002", "cam2", "2026-01-02 03:04:05.000", 30) + "\n"
        + "WARNING: temp folder 'x' still contains files\n"
    )

    run.collect_at_shutdown()

    folder = manifests_dir(config.save_path, run.run_id)
    rows = list(csv.DictReader(open(folder / "subj001_cam1_manifest.csv", newline="")))
    assert [r["path"].rsplit("/", 1)[1] for r in rows] == ["a.mp4", "b.mp4", "c.mp4"]
    assert rows[1]["clip_start"] == "2026-01-02 03:05:05.000" and rows[1]["crf"] == "25"
    assert rows[1]["row_written"] > rows[0]["row_written"]  # written at cleanup, later than the camera's row
    rows2 = list(csv.DictReader(open(folder / "subj002_cam2_manifest.csv", newline="")))  # created at cleanup
    assert len(rows2) == 1 and rows2[0]["view"] == "cam2" and rows2[0]["crf"] == "30"
    assert "Manifest rows added at cleanup: 3" in capsys.readouterr().out
    assert not temp.exists()


SUMMARY = "summary_by_subj_and_view.csv"


def start_run_with_two_cameras(tmp_path: Path) -> RunMetadata:
    """A started run of two cameras: cam1's manifest lists three clips, cam2 has none yet."""
    config, config_path = make_config(tmp_path)
    config.cameras.append(CameraConfig(subjID="002", view="cam2", position="B"))
    run = RunMetadata(config, config_path)
    run.record_start()
    _ = run.log_path.write_text("fake terminal log\n")
    manifest = str(temp_manifests_dir(config.temp_path) / "subj001_cam1_manifest.csv")
    for minute in ("05", "06", "04"):  # a row added late is out of time order
        write_row(manifest, f"Test_subj001_cam1_20260102/{minute}.mp4", "001", "cam1", f"2026-01-02 03:{minute}:05.678", 25)
    return run


def test_the_shutdown_writes_one_summary_row_per_camera(tmp_path, capsys):
    run = start_run_with_two_cameras(tmp_path)
    manifest2 = str(temp_manifests_dir(run.config.temp_path) / "subj002_cam2_manifest.csv")
    write_row(manifest2, "Test_subj002_cam2_20260102/a.mp4", "002", "cam2", "2026-01-02 23:59:59.999", 25)
    write_row(manifest2, "Test_subj002_cam2_20260103/b.mp4", "002", "cam2", "2026-01-03 00:00:59.000", 25)

    run.collect_at_shutdown()

    assert (manifests_dir(run.config.save_path, run.run_id) / SUMMARY).read_text().splitlines() == [
        "subjID,view,start,end,file_count",
        "001,cam1,2026-01-02 03:04:05,2026-01-02 03:06:05,3",
        "002,cam2,2026-01-02 23:59:59,2026-01-03 00:00:59,2",
    ]
    out = capsys.readouterr().out
    assert out.count(f"Run summary written to <temp>/ratrixcam_run_metadata/manifests/{SUMMARY}\n") == 1
    assert "WARNING" not in out


@pytest.mark.parametrize("header_only", [True, False])
def test_a_camera_without_manifest_rows_gets_a_zero_summary_row(tmp_path, header_only):
    """The manifest holds only its header, or was never created because no clip was closed."""
    run = start_run_with_two_cameras(tmp_path)
    if header_only:
        _ = (temp_manifests_dir(run.config.temp_path) / "subj002_cam2_manifest.csv").write_text("path,subjID,view,clip_start,row_written,crf\n")

    run.collect_at_shutdown()

    assert (manifests_dir(run.config.save_path, run.run_id) / SUMMARY).read_text().splitlines() == [
        "subjID,view,start,end,file_count",
        "001,cam1,2026-01-02 03:04:05,2026-01-02 03:06:05,3",
        "002,cam2,,,0",
    ]


def test_a_manifest_that_cannot_be_read_is_left_out_of_the_summary(tmp_path, capsys):
    run = start_run_with_two_cameras(tmp_path)
    _ = (temp_manifests_dir(run.config.temp_path) / "subj002_cam2_manifest.csv").write_text("path,clip_start\na.mp4,not a time\n")

    run.collect_at_shutdown()

    assert (manifests_dir(run.config.save_path, run.run_id) / SUMMARY).read_text().splitlines() == [
        "subjID,view,start,end,file_count",
        "001,cam1,2026-01-02 03:04:05,2026-01-02 03:06:05,3",
    ]
    assert "WARNING: <temp>/ratrixcam_run_metadata/manifests/subj002_cam2_manifest.csv left out of the run summary: " in capsys.readouterr().out
    assert not Path(run.config.temp_path).exists()


def test_a_summary_that_cannot_be_written_does_not_stop_the_collection(tmp_path, monkeypatch, capsys):
    run = start_run_with_two_cameras(tmp_path)
    real_open = open

    def refuse_the_summary(file, *args, **kwargs):
        if str(file).endswith(SUMMARY):
            raise OSError(28, "No space left on device")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", refuse_the_summary)

    run.collect_at_shutdown()

    out = capsys.readouterr().out
    assert f"WARNING: could not write the run summary <temp>/ratrixcam_run_metadata/manifests/{SUMMARY}: No space left on device\n" in out
    assert "Run summary written" not in out
    folder = manifests_dir(run.config.save_path, run.run_id)
    assert [p.name for p in folder.iterdir()] == ["subj001_cam1_manifest.csv"]
    assert (run.run_dir / run.log_path.name).read_text() == "fake terminal log\n"
    assert not Path(run.config.temp_path).exists()


def test_start_terminal_log_fails_after_retries_when_the_log_cannot_be_created(tmp_path, monkeypatch, capsys):
    config, config_path = make_config(tmp_path)
    monkeypatch.setattr(ratrixcam_run_metadata, "LOG_START_RETRY_DELAY", 0)
    run = RunMetadata(config, config_path)
    run.log_path.mkdir()  # a folder where the log file should go: every open fails
    assert run.start_terminal_log() is False
    assert run.terminal_log is None
    assert "ERROR" in capsys.readouterr().out
    run.log_path.rmdir()
    assert run.start_terminal_log() is True
    assert run.terminal_log is not None
    run.terminal_log.stop()


def test_shorten_path_replaces_the_roots():
    from ratrixcam_naming import shorten_path

    roots = [("/t/x/", "<temp>"), ("/v/s", "<save>")]
    assert shorten_path("/t/x/status/a.png", roots) == "<temp>/status/a.png"
    assert shorten_path("/v/s/ratrixcam_run_metadata/r1", roots) == "<save>/ratrixcam_run_metadata/r1"
    assert shorten_path("/v/s", roots) == "<save>"
    assert shorten_path(Path("/t/x"), roots) == "<temp>"
    assert shorten_path("/v/stuff/a", roots) == "/v/stuff/a"  # a sibling, not under the root


def test_collect_at_shutdown_removes_an_emptied_temp_folder(tmp_path):
    config, config_path = make_config(tmp_path)
    run = RunMetadata(config, config_path)
    run.record_start()
    temp = Path(config.temp_path)
    _ = (Path(stills_dir(config.temp_path)) / "cam_cam1_status.png").write_bytes(b"png")
    _ = (temp / ".DS_Store").write_bytes(b"")
    _ = run.log_path.write_text("fake terminal log\n")
    (temp / "Test_cam1").mkdir()

    run.collect_at_shutdown()

    assert (run.run_dir / STILLS_DIRNAME / "cam_cam1_status.png").exists()
    assert (run.run_dir / run.log_path.name).read_text() == "fake terminal log\n"
    assert not temp.exists()


def set_temp_back(temp: Path) -> None:
    """Set the time of every file in temp back an hour, as when the recorder is long gone:
    the by-hand collection refuses files written just now."""
    an_hour_ago = time.time() - 3600
    for path in temp.rglob("*"):
        if path.is_file():
            os.utime(path, (an_hour_ago, an_hour_ago))


def start_run_with_a_still(tmp_path):
    """A started run whose temp holds one still, one loose screenshot and the terminal log,
    all an hour old."""
    config, config_path = make_config(tmp_path)
    run = RunMetadata(config, config_path)
    run.record_start()
    temp = Path(config.temp_path)
    _ = (Path(stills_dir(config.temp_path)) / "cam_cam1_status.png").write_bytes(b"png")
    _ = (temp / "Screenshot.png").write_bytes(b"shot")
    _ = run.log_path.write_text("fake terminal log\n")
    set_temp_back(temp)
    return run, temp


def test_abort_adds_manifest_rows_and_touches_nothing_else(tmp_path, capsys):
    run, temp = start_run_with_a_still(tmp_path)
    _ = run.log_path.write_text(
        manifest_warning("subj001_cam1_manifest.csv", "Test_subj001_cam1_20260102/b.mp4", "001", "cam1", "2026-01-02 03:05:05.000", 25) + "\n"
    )

    run.collect_at_shutdown(abort=True)

    assert (Path(stills_dir(run.config.temp_path)) / "cam_cam1_status.png").read_bytes() == b"png"  # where the camera left it
    assert (temp / "Screenshot.png").exists()
    assert run.log_path.exists()  # stays in temp
    assert sorted(p.name for p in run.temp_run_dir.iterdir()) == sorted(["manifests", NOTES_FILENAME, Path(run.config_path).name])
    assert (temp_manifests_dir(run.config.temp_path) / "subj001_cam1_manifest.csv").read_text().count("\n") == 2  # header + the row
    assert sorted(p.name for p in run.run_dir.iterdir()) == [Path(run.config_path).name]  # provisional copy untouched
    out = capsys.readouterr().out
    assert "Run aborted: the cleanup moves nothing; <temp> is left as the cameras left it" in out
    assert "Partial copies (.part) of clips may remain on the save drive; a later cleanup replaces them" in out
    assert "Manifest rows added at cleanup: 1" in out
    assert "WARNING" not in out and "Gathered" not in out


def test_metadata_folder_stays_when_the_save_folder_is_gone(tmp_path, capsys):
    run, _ = start_run_with_a_still(tmp_path)
    shutil.rmtree(run.config.save_path)  # the drive was pulled

    run.collect_at_shutdown()

    assert (run.temp_run_dir / STILLS_DIRNAME / "cam_cam1_status.png").exists()
    assert run.log_path.exists()
    assert not Path(run.config.save_path).exists()  # nothing rebuilt on the system disk
    out = capsys.readouterr().out
    assert "WARNING: run metadata folder not moved to <save>/ratrixcam_run_metadata/" in out
    assert ": save folder not found; left in <temp>/ratrixcam_run_metadata" in out


def test_metadata_folder_is_not_copied_onto_a_drive_short_of_space(tmp_path, monkeypatch, capsys):
    run, _ = start_run_with_a_still(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(10**9, 10**9 - 10, 10))

    def no_copy(*_a, **_k):
        raise AssertionError("copytree must not be attempted without room")

    monkeypatch.setattr(shutil, "copytree", no_copy)

    run.collect_at_shutdown()

    assert (run.temp_run_dir / "Screenshot.png").exists()
    out = capsys.readouterr().out
    assert "not moved to <save>/ratrixcam_run_metadata/" in out
    assert ": save drive short of space (0 MB needed, 0 MB free); left in <temp>/" in out


def test_a_failed_copy_is_reported_without_the_raw_error_list(tmp_path, monkeypatch, capsys):
    run, _ = start_run_with_a_still(tmp_path)

    def partial(src, dst, **_k):
        raise shutil.Error([
            (f"{src}/a.png", f"{dst}/a.png", f"[Errno 28] No space left on device: '{src}/a.png' -> '{dst}/a.png'"),
            (f"{src}/b.png", f"{dst}/b.png", f"[Errno 28] No space left on device: '{src}/b.png' -> '{dst}/b.png'"),
        ])

    monkeypatch.setattr(shutil, "copytree", partial)

    run.collect_at_shutdown()

    out = capsys.readouterr().out
    assert ": copy failed: No space left on device (2 file(s) could not be copied); left in <temp>/" in out
    assert "a.png" not in out and "Errno" not in out and "[(" not in out
    assert run.log_path.exists()  # the log stays with the folder


def test_a_loose_file_named_like_one_in_the_run_folder_is_renamed_not_written_over(tmp_path, capsys):
    run, temp = start_run_with_a_still(tmp_path)
    _ = (run.temp_run_dir / NOTES_FILENAME).write_text("the run's notes\n")
    _ = (temp / NOTES_FILENAME).write_text("a stray notes file at the top of temp\n")

    run.collect_at_shutdown()

    assert (run.run_dir / NOTES_FILENAME).read_text() == "the run's notes\n"
    assert (run.run_dir / "notes_from_temp.txt").read_text() == "a stray notes file at the top of temp\n"
    assert "notes.txt moved into the run metadata folder as notes_from_temp.txt: a file of that name was already there" in capsys.readouterr().out


def test_free_name_numbers_the_fallback_when_it_is_taken_too(tmp_path):
    free_name = ratrixcam_run_metadata._free_name  # pyright: ignore[reportPrivateUsage]  # the helper under test
    _ = (tmp_path / "notes.txt").write_text("")
    assert free_name(tmp_path, "notes.txt").name == "notes_from_temp.txt"
    _ = (tmp_path / "notes_from_temp.txt").write_text("")
    assert free_name(tmp_path, "notes.txt").name == "notes_from_temp3.txt"
    assert free_name(tmp_path, "cam").name == "cam"  # nothing there: the name itself


def test_a_failed_gathering_skips_the_move(tmp_path, monkeypatch, capsys):
    run, temp = start_run_with_a_still(tmp_path)

    def cannot_move(*_args: object):
        raise OSError(5, "Input/output error")

    def no_copy(*_a, **_k):
        raise AssertionError("copytree must not be attempted after a failed gathering")

    monkeypatch.setattr(shutil, "move", cannot_move)
    monkeypatch.setattr(shutil, "copytree", no_copy)

    run.collect_at_shutdown()

    out = capsys.readouterr().out
    assert "WARNING: gathering stills and loose temp files into the run metadata folder failed after 0 file(s): Input/output error" in out
    assert "WARNING: run metadata folder not moved because the gathering failed; left in <temp>/" in out
    assert (temp / "Screenshot.png").exists()
    assert run.log_path.exists()


# ------------------------------------------------- the system log extract (GitHub #88)

def system_log_name(run: RunMetadata) -> str:
    return f"system_log_{run.run_id}.txt"


def test_the_shutdown_writes_a_system_log_extract_into_the_run_folder(tmp_path, monkeypatch, capsys, system_log_commands):
    monkeypatch.setattr(sys, "platform", "darwin")
    run, temp = start_run_with_a_still(tmp_path)

    run.collect_at_shutdown()

    assert (run.run_dir / system_log_name(run)).read_text() == SYSTEM_LOG_TEXT
    assert f"System log extract: 2 lines written to <temp>/{RUN_METADATA_DIRNAME}/{system_log_name(run)}\n" in capsys.readouterr().out
    assert not temp.exists()
    assert len(system_log_commands) == 1
    command = system_log_commands[0]
    assert command[:4] == ["log", "show", "--start", f"{run.started:%Y-%m-%d %H:%M:%S}"]
    assert command[4:] == ["--style", "compact", "--predicate", ratrixcam_run_metadata.SYSTEM_LOG_PREDICATE]


def test_the_system_log_predicate_is_the_filter_of_the_issue():
    assert ratrixcam_run_metadata.SYSTEM_LOG_PREDICATE == (
        'subsystem == "com.apple.powerd" OR (subsystem CONTAINS "usb" OR eventMessage CONTAINS[c] "usb attach" OR eventMessage CONTAINS[c] "usb detach") OR subsystem CONTAINS "cmio" OR process == "softwareupdated" OR process == "mobileassetd" OR process == "mds_stores" OR process == "backupd" OR process == "timed"'
    )


def times_out(command, stdout, timeout, **_kwargs):
    _ = stdout.write("cut off")
    raise subprocess.TimeoutExpired(command, timeout)


def exits_with_an_error(command, stdout, **_kwargs):
    _ = stdout.write("cut off")
    return subprocess.CompletedProcess(command, 1, stderr="log: Could not open local log store\nsecond line\n")


def exits_with_an_error_and_no_message(command, **_kwargs):
    return subprocess.CompletedProcess(command, 64, stderr="")


def is_not_installed(_command, **_kwargs):
    raise FileNotFoundError(2, "No such file or directory", "log")


@pytest.mark.parametrize(
    ("answer", "warning"),
    [
        (times_out, "WARNING: system log extract gave up after 600 s\n"),
        (exits_with_an_error, "WARNING: system log extract failed: log: Could not open local log store\n"),
        (exits_with_an_error_and_no_message, "WARNING: system log extract failed: exit code 64\n"),
        (is_not_installed, "WARNING: system log extract failed: No such file or directory\n"),
    ],
)
def test_a_system_log_extract_that_fails_leaves_no_file_and_the_shutdown_goes_on(tmp_path, monkeypatch, capsys, answer, warning):
    monkeypatch.setattr(sys, "platform", "darwin")
    commands = stand_in_for_log(monkeypatch, answer)
    run, temp = start_run_with_a_still(tmp_path)

    run.collect_at_shutdown()

    assert len(commands) == 1
    out = capsys.readouterr().out
    assert warning in out
    assert "System log extract:" not in out and "second line" not in out
    assert not (run.run_dir / system_log_name(run)).exists()
    assert (run.run_dir / "Screenshot.png").exists()
    assert not temp.exists()


def test_the_system_log_extract_is_skipped_off_macos(tmp_path, monkeypatch, capsys, system_log_commands):
    monkeypatch.setattr(sys, "platform", "linux")
    run, temp = start_run_with_a_still(tmp_path)

    run.collect_at_shutdown()

    assert capsys.readouterr().out.count("System log extract skipped: not macOS\n") == 1
    assert system_log_commands == []
    assert not (run.run_dir / system_log_name(run)).exists()
    assert not temp.exists()


def test_an_abort_does_not_extract_the_system_log(tmp_path, monkeypatch, capsys, system_log_commands):
    monkeypatch.setattr(sys, "platform", "darwin")
    run, _ = start_run_with_a_still(tmp_path)

    run.collect_at_shutdown(abort=True)

    assert system_log_commands == []
    assert "ystem log extract" not in capsys.readouterr().out
    assert not (run.temp_run_dir / system_log_name(run)).exists()


def test_the_by_hand_collection_extracts_the_system_log_from_the_runs_start(tmp_path, monkeypatch, system_log_commands):
    monkeypatch.setattr(sys, "platform", "darwin")
    run, _ = start_run_with_a_still(tmp_path)

    assert main(["-c", str(run.config_path), "--yes"]) == 0

    assert (run.run_dir / system_log_name(run)).read_text() == SYSTEM_LOG_TEXT
    assert [command[3] for command in system_log_commands] == [f"{run.started:%Y-%m-%d %H:%M:%S}"]


def test_an_extract_left_by_an_earlier_cleanup_is_kept_not_overwritten(tmp_path, monkeypatch, capsys, system_log_commands):
    """A shutdown whose move to the save drive failed leaves its extract in temp; the
    by-hand collection days later would get less from the store, so it keeps the file."""
    monkeypatch.setattr(sys, "platform", "darwin")
    run, _ = start_run_with_a_still(tmp_path)
    _ = (run.temp_run_dir / system_log_name(run)).write_text("earlier extract\n")

    run.collect_at_shutdown()

    assert (run.run_dir / system_log_name(run)).read_text() == "earlier extract\n"
    assert system_log_commands == []
    assert "System log extract already present from an earlier cleanup; kept:" in capsys.readouterr().out


def test_a_partial_extract_left_behind_is_replaced(tmp_path, monkeypatch, capsys, system_log_commands):
    """The launcher was killed while the extract was being written."""
    monkeypatch.setattr(sys, "platform", "darwin")
    run, _ = start_run_with_a_still(tmp_path)
    _ = (run.temp_run_dir / f"{system_log_name(run)}.part").write_text("cut off, and longer than the new extract\n" * 10)

    run.collect_at_shutdown()

    assert (run.run_dir / system_log_name(run)).read_text() == SYSTEM_LOG_TEXT
    assert not (run.run_dir / f"{system_log_name(run)}.part").exists()
    assert len(system_log_commands) == 1
    assert "already present" not in capsys.readouterr().out


# ------------------------------------------------- the save drive check at the stop click

def test_save_drive_check_passes_on_a_good_drive(tmp_path):
    config, _ = make_config(tmp_path)
    assert save_drive_problem(config) is None


def test_save_drive_check_reports_a_missing_drive(tmp_path):
    config, _ = make_config(tmp_path)
    shutil.rmtree(config.save_path)
    assert save_drive_problem(config) == "SSD drive not reachable"


def test_save_drive_check_reports_an_unwritable_drive(tmp_path, monkeypatch):
    config, _ = make_config(tmp_path)
    monkeypatch.setattr(ratrixcam_run_metadata, "not_writable", lambda _f: "Read-only file system")
    assert save_drive_problem(config) == "SSD drive not writable (Read-only file system)"


def test_save_drive_check_demands_room_for_temp_plus_the_margin(tmp_path, monkeypatch):
    """Temp holds 3 MB in clips (largest 2 MB) and 1 MB of other files: the drive must have
    4 MB + 11 x 2 MB = 26 MB free."""
    config, _ = make_config(tmp_path)
    temp = Path(config.temp_path)
    (temp / "cam").mkdir()
    _ = (temp / "cam" / "a.mp4").write_bytes(b"x" * 2_000_000)
    _ = (temp / "cam" / "b.mp4").write_bytes(b"x" * 1_000_000)
    _ = (temp / "notes.txt").write_bytes(b"x" * 1_000_000)
    needed = 4_000_000 + STOP_SPACE_FACTOR * 2_000_000
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(10**12, 10**12 - needed, needed))
    assert save_drive_problem(config) is None
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(10**12, 10**12 - needed + 1, needed - 1))
    assert save_drive_problem(config) == "SSD drive full: 26 MB needed for the backlog now in temp, 26 MB free"


# ------------------------------------------------- clips left in temp at shutdown

DAY = "Test_subj001_cam1_20260102"
CLIP = "subj001_cam1_20260102_03-04-05.mp4"


def write_clip(path: Path) -> None:
    """A real, openable mp4 of a few frames."""
    import cv2
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"mp4v"), 10, (64, 48))
    assert writer.isOpened(), "this OpenCV build cannot write mp4v; the fixture would be an empty file"
    for i in range(5):
        writer.write(np.full((48, 64, 3), i * 40, dtype=np.uint8))
    writer.release()


SIDECAR = "subj001_cam1_20260102_03-04-05_frames.csv"  # the clip's frame-time file
SIDECAR_TEXT = "frame,arrived,waited_s,worked_s,kind\n0,2026-01-02 03:04:05.100000,0.0330,0.0010,frame\n"


def start_run_with_a_stranded_clip(tmp_path, with_row=True, openable=True, with_sidecar=False):
    """A started run whose camera folder in temp holds one clip the camera did not transfer,
    with its manifest row unless with_row=False, and its frame-time file beside it when
    with_sidecar=True."""
    run, temp = start_run_with_a_still(tmp_path)
    clip = temp / "Test_subj001_cam1" / CLIP
    if openable:
        write_clip(clip)
    else:
        clip.parent.mkdir()
        _ = clip.write_bytes(b"cut off by a kill: no index")
    if with_sidecar:
        _ = (clip.parent / SIDECAR).write_text(SIDECAR_TEXT)
    if with_row:
        write_row(str(temp_manifests_dir(run.config.temp_path) / "subj001_cam1_manifest.csv"), f"{DAY}/{CLIP}", "001", "cam1", "2026-01-02 03:04:05.000", 25)
    return run, temp, clip


@pytest.fixture
def no_transfer_waiting(monkeypatch):
    """A re-request that fails gives up at once."""
    monkeypatch.setattr(ratrixcam_server, "TRANSFER_RETRY_DELAY", 0)
    monkeypatch.setattr(ratrixcam_run_metadata, "RE_REQUEST_RETRY_WINDOW", 0)


def test_a_stranded_clip_with_a_manifest_row_is_transferred_at_cleanup(tmp_path, capsys):
    run, temp, _ = start_run_with_a_stranded_clip(tmp_path)

    run.collect_at_shutdown()

    assert (Path(run.config.save_path) / DAY / CLIP).stat().st_size > 0
    assert not temp.exists()  # the clip left, its folder was emptied and removed, so was temp
    out = capsys.readouterr().out
    assert f"Re-requesting the transfer of {CLIP}\n{CLIP} transferred\n" in out
    assert "Clips found in temp: 1; 1 transferred\nClips without a manifest row: 0 deleted, 0 kept\n" in out
    assert "not transferred" not in out  # the line about clips staying in the run metadata folder appears only when some do
    assert "WARNING" not in out


def test_a_rowless_clip_that_opens_is_kept_and_travels_with_its_folder(tmp_path, capsys):
    run, temp, _ = start_run_with_a_stranded_clip(tmp_path, with_row=False)

    run.collect_at_shutdown()

    assert (run.run_dir / "Test_subj001_cam1" / CLIP).exists()  # inside the metadata folder on the drive
    assert not (Path(run.config.save_path) / DAY).exists()
    assert not temp.exists()
    out = capsys.readouterr().out
    assert f"WARNING: {CLIP} has no manifest row but opens as video; kept" in out
    assert "WARNING: folder Test_subj001_cam1 with 1 file(s) moved into the run metadata folder" in out
    assert "without a manifest row: 0 deleted, 1 kept" in out


def test_a_rowless_clip_that_does_not_open_is_deleted(tmp_path, capsys):
    run, temp, clip = start_run_with_a_stranded_clip(tmp_path, with_row=False, openable=False)

    run.collect_at_shutdown()

    assert not clip.exists()
    assert not temp.exists()
    out = capsys.readouterr().out
    assert f"WARNING: {CLIP} has no manifest row and cannot be opened as video; deleted" in out
    assert "without a manifest row: 1 deleted, 0 kept" in out


# ------------------------------------------------- the clip's frame-time file goes where the clip goes

def test_a_stranded_clip_takes_its_frame_time_file_with_it(tmp_path, capsys):
    run, temp, _ = start_run_with_a_stranded_clip(tmp_path, with_sidecar=True)

    run.collect_at_shutdown()

    day = Path(run.config.save_path) / DAY
    assert (day / CLIP).stat().st_size > 0 and (day / SIDECAR).read_text() == SIDECAR_TEXT
    assert not temp.exists()
    out = capsys.readouterr().out
    assert f"Re-requesting the transfer of {SIDECAR}\n{SIDECAR} transferred\n" in out
    assert "Frame-time files found in temp: 1; 1 transferred\nFrame-time files without a listed clip: 0 deleted, 0 kept\n" in out
    assert "WARNING" not in out


def test_a_frame_time_file_left_behind_by_a_transferred_clip_follows_it(tmp_path, capsys):
    run, temp, clip = start_run_with_a_stranded_clip(tmp_path, with_sidecar=True)
    day = Path(run.config.save_path) / DAY
    day.mkdir()
    _ = shutil.move(str(clip), str(day / CLIP))  # the clip's own transfer succeeded; its frame-time file's did not

    run.collect_at_shutdown()

    assert (day / SIDECAR).read_text() == SIDECAR_TEXT
    assert not temp.exists()
    out = capsys.readouterr().out
    assert "Clips found in temp: 0;" in out and "Frame-time files found in temp: 1; 1 transferred" in out
    assert "WARNING" not in out


def test_a_frame_time_file_of_a_deleted_rowless_clip_is_deleted_too(tmp_path, capsys):
    run, temp, clip = start_run_with_a_stranded_clip(tmp_path, with_row=False, openable=False, with_sidecar=True)

    run.collect_at_shutdown()

    assert not clip.exists() and not temp.exists()
    out = capsys.readouterr().out
    assert f"WARNING: {SIDECAR} has no clip with a manifest row; deleted" in out
    assert "Frame-time files found in temp: 1; 0 transferred\nFrame-time files without a listed clip: 1 deleted, 0 kept\n" in out


def test_a_frame_time_file_of_a_kept_rowless_clip_travels_with_it(tmp_path, capsys):
    run, _, _ = start_run_with_a_stranded_clip(tmp_path, with_row=False, with_sidecar=True)

    run.collect_at_shutdown()

    folder = run.run_dir / "Test_subj001_cam1"
    assert (folder / CLIP).exists() and (folder / SIDECAR).exists()
    out = capsys.readouterr().out
    assert "WARNING: folder Test_subj001_cam1 with 2 file(s) moved into the run metadata folder" in out
    assert "Frame-time files found in temp: 1; 0 transferred\nFrame-time files without a listed clip: 0 deleted, 0 kept\n" in out


@pytest.mark.usefixtures("no_transfer_waiting")
def test_a_clip_whose_re_request_fails_travels_with_its_folder(tmp_path, capsys):
    run, temp, _ = start_run_with_a_stranded_clip(tmp_path)
    _ = (Path(run.config.save_path) / DAY).write_bytes(b"")  # a file where the day folder should be

    run.collect_at_shutdown()

    assert (run.run_dir / "Test_subj001_cam1" / CLIP).exists()
    assert not temp.exists()
    out = capsys.readouterr().out
    assert f"Re-requesting the transfer of {CLIP}\nWARNING: {CLIP} left in temp after 1 try: destination unavailable: " in out
    assert "Clips found in temp: 1; 0 transferred\n1 clip(s) not transferred stay in the run metadata folder\n" in out
    assert "WARNING: folder Test_subj001_cam1 with 1 file(s) moved into the run metadata folder" in out


@pytest.mark.usefixtures("no_transfer_waiting")
def test_each_frame_time_file_left_behind_is_named_with_where_it_was_put(tmp_path, capsys):
    run, temp, clip = start_run_with_a_stranded_clip(tmp_path, with_sidecar=True)
    second = "subj001_cam1_20260102_03-05-05"
    _ = (clip.parent / f"{second}_frames.csv").write_text(SIDECAR_TEXT)  # its clip transferred during the run
    write_row(str(temp_manifests_dir(run.config.temp_path) / "subj001_cam1_manifest.csv"), f"{DAY}/{second}.mp4", "001", "cam1", "2026-01-02 03:05:05.000", 25)
    _ = (Path(run.config.save_path) / DAY).write_bytes(b"")  # a file where the day folder should be: every re-request fails

    run.collect_at_shutdown()

    assert not temp.exists()
    out = capsys.readouterr().out
    assert "2 frame-time file(s) not transferred stay in the run metadata folder\n" in out
    for name in (SIDECAR, f"{second}_frames.csv"):
        assert (run.run_dir / "Test_subj001_cam1" / name).read_text() == SIDECAR_TEXT
        assert out.count(f"Frame-time file {name} not transferred; it is in the run metadata folder as Test_subj001_cam1/{name}\n") == 1
    assert out.count("Frame-time file ") == 2  # none for the clip


def test_re_requests_are_skipped_as_a_whole_when_the_save_folder_is_gone(tmp_path, capsys):
    run, _, _ = start_run_with_a_stranded_clip(tmp_path)
    shutil.rmtree(run.config.save_path)

    run.collect_at_shutdown()  # with the full 15-second window: the test is quick only if no re-request runs

    assert (run.temp_run_dir / "Test_subj001_cam1" / CLIP).exists()
    out = capsys.readouterr().out
    assert "WARNING: 1 clip(s) not re-requested: save folder not found" in out
    assert "Re-requesting" not in out


def test_re_requests_stop_when_the_drive_runs_short_of_space_mid_pass(tmp_path, monkeypatch, capsys):
    """Two stranded clips; the drive has room for the first re-request only. Checked before each
    clip, so the second costs no retry window."""
    run, _, clip = start_run_with_a_stranded_clip(tmp_path)
    second = clip.parent / "subj001_cam1_20260102_03-05-05.mp4"
    write_clip(second)
    write_row(str(temp_manifests_dir(run.config.temp_path) / "subj001_cam1_manifest.csv"), f"{DAY}/{second.name}", "001", "cam1", "2026-01-02 03:05:05.000", 25)
    real_usage = shutil.disk_usage
    calls: list[int] = []

    def usage(path):
        calls.append(1)
        return real_usage(path) if len(calls) <= 2 else Usage(10**9, 10**9 - 10, 10)  # the cleanup's check, then the transfer's; then full

    monkeypatch.setattr(shutil, "disk_usage", usage)

    run.collect_at_shutdown()  # with the full 15-second window: quick only if the second clip is never re-requested

    out = capsys.readouterr().out
    assert f"{CLIP} transferred" in out
    assert "WARNING: 1 clip(s) not re-requested: destination short of space" in out
    assert f"Re-requesting the transfer of {second.name}" not in out
    assert "Clips found in temp: 2; 1 transferred\n1 clip(s) not transferred stay in the run metadata folder\n" in out


def test_the_metadata_folder_move_flushes_every_file_and_folder(tmp_path, monkeypatch):
    run, _ = start_run_with_a_still(tmp_path)
    flushed: list[str] = []
    monkeypatch.setattr(ratrixcam_run_metadata, "flush_to_device", lambda p: flushed.append(p))

    run.collect_at_shutdown()

    files = {str(p) for p in run.run_dir.rglob("*") if p.is_file() and p.name not in (run.log_path.name, STATUS_FILENAME)}  # the log and the status file arrive after
    folders = {str(p) for p in run.run_dir.rglob("*") if p.is_dir()} | {str(run.run_dir)}
    assert set(flushed) == files | folders
    assert not run.temp_run_dir.exists()


def test_a_metadata_folder_that_cannot_be_flushed_stays_in_temp(tmp_path, monkeypatch, capsys):
    run, _ = start_run_with_a_still(tmp_path)

    def cannot(_p):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(ratrixcam_run_metadata, "flush_to_device", cannot)

    run.collect_at_shutdown()

    assert (run.temp_run_dir / STILLS_DIRNAME / "cam_cam1_status.png").exists()
    assert run.log_path.exists()
    assert ": copy failed: Input/output error; left in <temp>/" in capsys.readouterr().out


def test_nothing_is_deleted_when_a_manifest_cannot_be_read(tmp_path, capsys):
    run, _, _ = start_run_with_a_stranded_clip(tmp_path, with_row=False, openable=False)
    temp_manifests_dir(run.config.temp_path).mkdir()
    _ = (temp_manifests_dir(run.config.temp_path) / "subj001_cam1_manifest.csv").write_text("not,a,manifest\n1,2,3\n")  # no 'path' column

    run.collect_at_shutdown()

    assert (run.run_dir / "Test_subj001_cam1" / CLIP).exists()  # kept, travelled with its folder
    out = capsys.readouterr().out
    assert "WARNING: could not read <temp>/ratrixcam_run_metadata/manifests/subj001_cam1_manifest.csv" in out
    assert f"WARNING: {CLIP} has no manifest row and cannot be opened as video; kept because a manifest could not be read" in out
    assert "deleted" not in out.replace("0 deleted", "")


def test_a_stale_partial_copy_on_the_drive_is_overwritten_by_the_re_request(tmp_path):
    run, _, _ = start_run_with_a_stranded_clip(tmp_path)
    day = Path(run.config.save_path) / DAY
    day.mkdir()
    _ = (day / (CLIP + ".part")).write_bytes(b"cut short earlier")

    run.collect_at_shutdown()

    assert sorted(p.name for p in day.iterdir()) == [CLIP]
    assert (day / CLIP).stat().st_size > 100


def test_a_complete_partial_copy_with_no_temp_copy_is_renamed(tmp_path, monkeypatch, capsys):
    """The drive was pulled after the data flush and before the rename: the .part is the clip."""
    run, temp, clip = start_run_with_a_stranded_clip(tmp_path)
    day = Path(run.config.save_path) / DAY
    day.mkdir()
    _ = shutil.move(str(clip), str(day / (CLIP + ".part")))  # moves it out of temp as well
    flushed: list[str] = []
    monkeypatch.setattr(ratrixcam_run_metadata, "flush_to_device", lambda p: flushed.append(p))

    run.collect_at_shutdown()

    assert sorted(p.name for p in day.iterdir()) == [CLIP]
    assert flushed[0] == str(day)  # the rename pushed onto the drive, as the transfer does; the metadata move flushes after
    assert not temp.exists()
    assert f"{CLIP} transferred (its complete partial copy on the drive was renamed)" in capsys.readouterr().out


def test_an_unopenable_partial_copy_with_no_temp_copy_is_left_alone(tmp_path, capsys):
    run, _, clip = start_run_with_a_stranded_clip(tmp_path)
    clip.unlink()
    day = Path(run.config.save_path) / DAY
    day.mkdir()
    _ = (day / (CLIP + ".part")).write_bytes(b"truncated")

    run.collect_at_shutdown()

    assert sorted(p.name for p in day.iterdir()) == [CLIP + ".part"]
    assert f"WARNING: <save>/{DAY}/{CLIP}.part is a partial copy that cannot be opened as video; left in place" in capsys.readouterr().out


def test_abort_neither_transfers_nor_deletes_stranded_clips(tmp_path, capsys):
    run, _, clip = start_run_with_a_stranded_clip(tmp_path, with_row=False, openable=False)
    write_clip(clip.parent / "second.mp4")
    write_row(str(temp_manifests_dir(run.config.temp_path) / "subj001_cam1_manifest.csv"), f"{DAY}/second.mp4", "001", "cam1", "2026-01-02 03:05:05.000", 25)

    run.collect_at_shutdown(abort=True)

    assert sorted(p.name for p in clip.parent.iterdir()) == ["second.mp4", CLIP]  # both still where the camera wrote them
    assert not (Path(run.config.save_path) / DAY).exists()
    out = capsys.readouterr().out
    assert "Re-requesting" not in out and "deleted" not in out and "moved into" not in out


# ------------------------------------------------- the status file at the end of the run

def read_status(path: Path) -> dict[str, dict[str, object]]:
    """The status file's sections ("run", "save_drive", "temp_drive"), as the tests read them."""
    return cast(dict[str, dict[str, object]], json.loads(path.read_text()))


def test_a_normal_end_writes_the_final_status_file_into_the_run_folder_and_clears_temp(tmp_path, capsys):
    run, temp = start_run_with_a_still(tmp_path)
    run.status.write(cameras_alive=True, force=True)  # as the poll does during the run

    run.collect_at_shutdown()

    final = read_status(run.run_dir / STATUS_FILENAME)
    assert final["run"]["state"] == "ended"
    assert final["run"]["message"] == f"Run metadata saved to <save>/ratrixcam_run_metadata/{run.run_id}; temp folder removed"
    assert final["temp_drive"]["clips_waiting"] == 0
    assert not temp.exists()
    assert "Gathered into the run metadata folder: 2 file(s)" in capsys.readouterr().out  # the still and the screenshot, not the status file


def test_an_abort_leaves_the_final_status_file_in_temp(tmp_path):
    run, temp = start_run_with_a_still(tmp_path)

    run.collect_at_shutdown(abort=True)

    final = read_status(temp / STATUS_FILENAME)
    assert final["run"]["state"] == "ended"
    assert final["run"]["message"] == "Run aborted; everything left in <temp>"
    assert not (run.run_dir / STATUS_FILENAME).exists()


@pytest.mark.usefixtures("no_transfer_waiting")
def test_the_end_message_counts_the_clips_that_did_not_transfer(tmp_path):
    run, temp, _ = start_run_with_a_stranded_clip(tmp_path)
    _ = (Path(run.config.save_path) / DAY).write_bytes(b"")  # a file where the day folder should be: the re-request fails

    run.collect_at_shutdown()

    final = read_status(run.run_dir / STATUS_FILENAME)
    assert str(final["run"]["message"]).endswith("; temp folder removed; 1 clip(s) not transferred travel inside it")
    assert not temp.exists()


def test_a_superseded_temp_copy_counts_as_not_transferred_and_travels_with_its_folder(tmp_path, capsys):
    from test_move_file import openable_clip

    run, _, clip = start_run_with_a_stranded_clip(tmp_path)
    _ = openable_clip(clip, frames=3)  # the stranded copy, small
    _ = openable_clip(Path(run.config.save_path) / DAY / CLIP, frames=40)  # the drive already holds a larger one

    run.collect_at_shutdown()

    out = capsys.readouterr().out
    assert "Clips found in temp: 1; 0 transferred\n1 clip(s) not transferred stay in the run metadata folder\n" in out
    assert f"{CLIP} transferred" not in out
    assert (run.run_dir / "Test_subj001_cam1" / "subj001_cam1_20260102_03-04-05_superseded.mp4").exists()


# ------------------------------------------------- collecting a run by hand (GitHub #44)

def test_a_crashed_run_is_collected_by_hand_under_its_own_id(tmp_path, capsys):
    run, temp = start_run_with_a_still(tmp_path)

    assert main(["-c", str(run.config_path), "--yes"]) == 0

    assert [p.name for p in run.run_dir.parent.iterdir()] == [run.run_id]
    assert (run.run_dir / STILLS_DIRNAME / "cam_cam1_status.png").read_bytes() == b"png"
    assert (run.run_dir / "Screenshot.png").exists()
    assert (run.run_dir / run.log_path.name).read_text().startswith("fake terminal log\n")
    assert not temp.exists()
    status = read_status(run.run_dir / STATUS_FILENAME)
    assert status["run"]["run_id"] == run.run_id
    assert str(status["run"]["started"]) == f"{run.started:%Y-%m-%d %H:%M:%S}.000"  # read from the id
    out = capsys.readouterr().out
    assert f"Run to collect: {run.run_id}\n" in out
    assert "Manifest rows added at cleanup: 0" in out


def test_the_by_hand_collection_is_appended_to_the_runs_terminal_log(tmp_path):
    """The command itself, in a subprocess: under pytest's capture, print does not go through
    the file descriptors that the terminal log copies."""
    run, temp = start_run_with_a_still(tmp_path)

    result = subprocess.run(
        [sys.executable, str(REPO / "ratrixcam_run_metadata.py"), "-c", str(run.config_path), "--yes"],
        capture_output=True, text=True, timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert not temp.exists()
    log = (run.run_dir / run.log_path.name).read_text()
    assert log.startswith(f"fake terminal log\nratrixcam run {run.run_id} -- code version ")
    assert f"ratrixcam_run_metadata.py -c {run.config_path} --yes  (working folder " in log
    assert f"Collecting the run metadata as {RUN_METADATA_DIRNAME}/{run.run_id}\n" in log
    assert f"Run metadata folder moved to <save>/{RUN_METADATA_DIRNAME}/{run.run_id}\n" in log


def test_by_hand_without_a_terminal_log_there_is_nothing_to_collect(tmp_path, capsys):
    run, temp = start_run_with_a_still(tmp_path)
    run.log_path.unlink()

    assert main(["-c", str(run.config_path), "--yes"]) == 1

    assert f"ERROR: no terminal log in {temp}: nothing to collect" in capsys.readouterr().out
    assert (temp / "Screenshot.png").exists()


def test_by_hand_two_terminal_logs_are_refused_by_name(tmp_path, capsys):
    run, temp = start_run_with_a_still(tmp_path)
    other = temp / "terminal_ratrixcam_20260102_030405_0123abcd.log"
    _ = other.write_text("another run's log\n")

    assert main(["-c", str(run.config_path), "--yes"]) == 1

    out = capsys.readouterr().out
    assert "ERROR: 2 terminal logs in " in out
    assert run.log_path.name in out and other.name in out
    assert "rename all but the one to collect and run again" in out
    assert run.log_path.exists() and other.exists() and (temp / "Screenshot.png").exists()


def make_status_old(temp: Path) -> None:
    """Set the status file's time back an hour, as when the recorder is long gone."""
    an_hour_ago = time.time() - 3600
    os.utime(temp / STATUS_FILENAME, (an_hour_ago, an_hour_ago))


def test_by_hand_a_fresh_status_file_blocks_and_an_old_one_does_not(tmp_path, capsys):
    run, temp = start_run_with_a_still(tmp_path)
    run.status.write(cameras_alive=True, force=True)

    assert main(["-c", str(run.config_path), "--yes"]) == 1

    assert re.search(r"ERROR: the status file was written \d+ s ago: a recorder seems to be running; stop it first", capsys.readouterr().out)
    assert (temp / "Screenshot.png").exists() and run.log_path.read_text() == "fake terminal log\n"

    make_status_old(temp)
    assert main(["-c", str(run.config_path), "--yes"]) == 0
    assert not temp.exists()


def test_by_hand_a_file_written_just_now_blocks_without_a_status_file(tmp_path, capsys):
    """The launcher, which writes the status file, died; a camera server still records."""
    run, temp = start_run_with_a_still(tmp_path)
    clip = temp / "Test_subj001_cam1" / "subj001_cam1_20260102_03-04-05.mp4"
    clip.parent.mkdir()
    _ = clip.write_bytes(b"still growing")

    assert main(["-c", str(run.config_path), "--yes"]) == 1

    out = capsys.readouterr().out
    assert re.search(rf"ERROR: files in {re.escape(str(temp))} were written \d+ s ago: a recorder seems to be running; stop it first\n", out)
    assert clip.exists() and (temp / "Screenshot.png").exists()
    assert run.log_path.read_text() == "fake terminal log\n"

    set_temp_back(temp)
    assert main(["-c", str(run.config_path), "--yes"]) == 0
    assert not temp.exists()


def manifest_paths(run: RunMetadata) -> list[str]:
    """The clips the first camera's manifest lists once the run is on the save drive."""
    with open(manifests_dir(run.config.save_path, run.run_id) / "subj001_cam1_manifest.csv", newline="") as f:
        return [row["path"] for row in csv.DictReader(f)]


def test_by_hand_the_manifest_rows_an_earlier_cleanup_added_are_not_added_again(tmp_path, capsys):
    """An abort's cleanup adds the rows and leaves temp; so does a normal cleanup whose move
    to the save drive failed."""
    run, temp = start_run_with_a_still(tmp_path)
    warning = manifest_warning("subj001_cam1_manifest.csv", f"{DAY}/b.mp4", "001", "cam1", "2026-01-02 03:05:05.000", 25)
    _ = run.log_path.write_text(warning + "\n")
    run.collect_at_shutdown(abort=True)  # adds the row
    assert "Manifest rows added at cleanup: 1\n" in capsys.readouterr().out
    set_temp_back(temp)

    assert main(["-c", str(run.config_path), "--yes"]) == 0

    assert manifest_paths(run) == [f"{DAY}/b.mp4"]
    assert "Manifest rows added at cleanup: 0 (1 already present)\n" in capsys.readouterr().out
    assert not temp.exists()


def test_by_hand_a_row_the_first_cleanup_could_not_add_is_added(tmp_path, monkeypatch, capsys):
    run, temp = start_run_with_a_still(tmp_path)
    warnings = [
        manifest_warning("subj001_cam1_manifest.csv", f"{DAY}/{name}.mp4", "001", "cam1", "2026-01-02 03:05:05.000", 25) for name in ("a", "b")
    ]
    _ = run.log_path.write_text("\n".join(warnings) + "\n")

    def refuse_b(manifest_path: str, path: str, subjID: str, view: str, clip_start: str, crf: int | str) -> None:
        if path.endswith("b.mp4"):
            raise OSError(28, "No space left on device")
        write_row(manifest_path, path, subjID, view, clip_start, crf)

    with monkeypatch.context() as patched:
        patched.setattr(ratrixcam_run_metadata, "write_row", refuse_b)
        run.collect_at_shutdown(abort=True)
    assert "Manifest rows added at cleanup: 1 (1 could not be added)\n" in capsys.readouterr().out
    set_temp_back(temp)

    assert main(["-c", str(run.config_path), "--yes"]) == 0

    assert manifest_paths(run) == [f"{DAY}/a.mp4", f"{DAY}/b.mp4"]
    assert "Manifest rows added at cleanup: 1 (1 already present)\n" in capsys.readouterr().out


def test_by_hand_a_summary_already_on_the_save_drive_is_kept(tmp_path, capsys):
    """The run folder moved, but the terminal log stayed behind in temp."""
    run = start_run_with_two_cameras(tmp_path)
    run.collect_at_shutdown()
    summary = manifests_dir(run.config.save_path, run.run_id) / SUMMARY
    before = summary.read_text()
    assert "001,cam1,2026-01-02 03:04:05,2026-01-02 03:06:05,3" in before
    temp = Path(run.config.temp_path)
    temp.mkdir()
    _ = run.log_path.write_text("fake terminal log\n")
    set_temp_back(temp)
    _ = capsys.readouterr()

    assert main(["-c", str(run.config_path), "--yes"]) == 0

    assert summary.read_text() == before
    out = capsys.readouterr().out
    assert out.count("Run summary kept: the one already on the save drive\n") == 1 and "Run summary written" not in out


def test_by_hand_rows_reported_after_the_run_folder_moved_go_into_the_manifest_on_the_save_drive(tmp_path, capsys):
    """The run folder moved with its complete manifests; the terminal log, with a warning for
    a clip the first cleanup could not add, stayed behind in temp."""
    run = start_run_with_two_cameras(tmp_path)
    run.collect_at_shutdown()
    assert manifest_paths(run) == [f"{DAY}/05.mp4", f"{DAY}/06.mp4", f"{DAY}/04.mp4"]
    temp = Path(run.config.temp_path)
    temp.mkdir()
    listed = manifest_warning("subj001_cam1_manifest.csv", f"{DAY}/06.mp4", "001", "cam1", "2026-01-02 03:06:05.678", 25)
    missing = manifest_warning("subj001_cam1_manifest.csv", f"{DAY}/07.mp4", "001", "cam1", "2026-01-02 03:07:05.678", 25)
    _ = run.log_path.write_text(f"{listed}\n{missing}\n")
    set_temp_back(temp)
    _ = capsys.readouterr()

    assert main(["-c", str(run.config_path), "--yes"]) == 0

    assert manifest_paths(run) == [f"{DAY}/05.mp4", f"{DAY}/06.mp4", f"{DAY}/04.mp4", f"{DAY}/07.mp4"]
    assert not (temp_manifests_dir(run.config.temp_path)).exists()
    assert "Manifest rows added at cleanup: 1 (1 already present)\n" in capsys.readouterr().out


def test_by_hand_a_config_that_does_not_load_ends_it_before_temp_is_looked_at(tmp_path, capsys):
    absent = tmp_path / "absent.json"
    assert main(["-c", str(absent), "--yes"]) == 1
    assert capsys.readouterr().out == f"ERROR: cannot read the config file {absent}: No such file or directory\n"

    run, temp = start_run_with_a_still(tmp_path)
    before = sorted(temp.rglob("*"))
    _ = Path(run.config_path).write_text("{}")
    _ = capsys.readouterr()
    assert main(["-c", str(run.config_path), "--yes"]) == 1
    out = capsys.readouterr().out
    assert out.startswith(f"Error loading settings from {run.config_path}:\n") and "Run to collect" not in out
    assert sorted(temp.rglob("*")) == before


def test_by_hand_without_a_temp_folder_there_is_nothing_to_collect(tmp_path, capsys):
    config, config_path = make_config(tmp_path)
    shutil.rmtree(config.temp_path)
    assert main(["-c", str(config_path), "--yes"]) == 1
    assert f"ERROR: no terminal log in {config.temp_path}: nothing to collect" in capsys.readouterr().out
    assert not Path(config.temp_path).exists()


@pytest.mark.parametrize("name", ["terminal_ratrixcam_renamed.log", "terminal_ratrixcam_20261399_030405_abcdef01.log"])
def test_by_hand_a_log_without_a_start_time_in_its_name_is_refused(tmp_path, capsys, name):
    run, temp = start_run_with_a_still(tmp_path)
    _ = run.log_path.rename(temp / name)

    assert main(["-c", str(run.config_path), "--yes"]) == 1

    assert f"ERROR: {name} is not named like a run's terminal log: " in capsys.readouterr().out
    assert (temp / name).read_text() == "fake terminal log\n" and (temp / "Screenshot.png").exists()


def test_a_run_id_gives_the_start_time_unless_one_is_given(tmp_path):
    config, config_path = make_config(tmp_path)
    run_id = "ratrixcam_20260102_030405_abcdef01"
    run = RunMetadata(config, config_path, run_id=run_id)
    assert run.run_id == run_id and run.started == datetime(2026, 1, 2, 3, 4, 5)
    later = datetime(2026, 1, 2, 3, 4, 6)
    run = RunMetadata(config, config_path, started=later, run_id=run_id)
    assert run.run_id == run_id and run.started == later
    with pytest.raises(ValueError, match="no start time in the run id renamed"):
        _ = RunMetadata(config, config_path, run_id="renamed")


@pytest.mark.parametrize("answer", ["y", "Y", " y "])
def test_by_hand_a_yes_typed_at_the_question_collects(tmp_path, monkeypatch, answer):
    run, temp = start_run_with_a_still(tmp_path)
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)

    assert main(["-c", str(run.config_path)]) == 0

    assert (run.run_dir / "Screenshot.png").exists() and not temp.exists()


def test_by_hand_no_terminal_to_answer_from_does_nothing(tmp_path, monkeypatch, capsys):
    run, temp = start_run_with_a_still(tmp_path)

    def no_terminal(_prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", no_terminal)
    assert main(["-c", str(run.config_path)]) == 0
    assert capsys.readouterr().out.endswith("Nothing done\n")
    assert (temp / "Screenshot.png").exists()


def test_by_hand_a_run_that_stays_in_temp_is_exit_code_one(tmp_path, capsys):
    run, _ = start_run_with_a_still(tmp_path)
    shutil.rmtree(run.config.save_path)  # the drive is not there

    assert main(["-c", str(run.config_path), "--yes"]) == 1

    assert "save folder not found; left in <temp>/" in capsys.readouterr().out
    assert (run.temp_run_dir / "Screenshot.png").exists()


def test_an_empty_extract_left_by_an_earlier_cleanup_is_made_again(tmp_path, monkeypatch, system_log_commands):
    monkeypatch.setattr(sys, "platform", "darwin")
    run, _ = start_run_with_a_still(tmp_path)
    _ = (run.temp_run_dir / system_log_name(run)).write_text("")

    run.collect_at_shutdown()

    assert (run.run_dir / system_log_name(run)).read_text() == SYSTEM_LOG_TEXT
    assert len(system_log_commands) == 1


def test_by_hand_anything_but_yes_does_nothing(tmp_path, monkeypatch, capsys):
    run, temp = start_run_with_a_still(tmp_path)
    before = sorted(temp.rglob("*"))
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")

    assert main(["-c", str(run.config_path)]) == 0

    assert capsys.readouterr().out.endswith("Nothing done\n")
    assert sorted(temp.rglob("*")) == before
    assert run.log_path.read_text() == "fake terminal log\n"
