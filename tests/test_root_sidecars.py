"""The wrapper's handling of the root sidecar files, function by function and without clips:
which files count, how they are placed into the run folders, and when they leave the root."""

from pathlib import Path

import pytest

import process_ratrixcam_output as wrapper  # conftest puts the videoproc folder on the path
from ratrixcam_naming import RUN_METADATA_DIRNAME  # the import above puts the repo root there

SIDECAR = "macstate_a.txt"


def make_runs(tmp_path: Path, *run_ids: str) -> tuple[Path, list[Path], Path]:
    """A drive root holding one sidecar file and these run folders, and a destination where
    each run folder's copy holds the sidecar: (root, run folders, destination)."""
    root, destination = tmp_path / "drive", tmp_path / "dest"
    root.mkdir()
    destination.mkdir()
    _ = (root / SIDECAR).write_text("clock offset\n")
    folders = [root / RUN_METADATA_DIRNAME / run_id for run_id in run_ids]
    for folder in folders:
        folder.mkdir(parents=True)
        copy = wrapper.metadata_destination(folder, destination)
        copy.mkdir(parents=True)
        _ = (copy / SIDECAR).write_text("clock offset\n")
    return root, folders, destination


# ------------------------------------------------- which files count

@pytest.mark.parametrize("pattern", ["ratrixcam_status.json", "*.json", "*.mp4", "*.MP4", "leftover_*", "*_files.csv"])
def test_a_pattern_aimed_at_a_file_that_never_counts_finds_nothing(tmp_path: Path, pattern: str):
    names = ("ratrixcam_status.json", "clip.mp4", "CLIP_2.MP4", *wrapper.LEFTOVER_FILENAMES)
    for name in names:
        _ = (tmp_path / name).write_text(name)
    assert wrapper.root_sidecar_files(tmp_path, [pattern]) == []


def test_a_file_two_patterns_match_is_listed_once(tmp_path: Path):
    for name in (SIDECAR, "oslog.txt"):
        _ = (tmp_path / name).write_text(name)
    found = wrapper.root_sidecar_files(tmp_path, ["oslog*", "*.txt", "macstate*.txt"])
    assert [p.name for p in found] == [SIDECAR, "oslog.txt"]


# ------------------------------------------------- placing them

def test_a_file_already_there_with_the_same_content_is_neither_copied_nor_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root, folders, _ = make_runs(tmp_path, "run1")
    assert wrapper.place_sidecars([root / SIDECAR], folders[0]) == (1, [])
    assert wrapper.place_sidecars([root / SIDECAR], folders[0]) == (0, [])
    assert capsys.readouterr().out == ""


def test_a_file_where_the_folder_should_be_is_a_warning_and_is_left_alone(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root, _, _ = make_runs(tmp_path)
    in_the_way = tmp_path / "not_a_folder"
    _ = in_the_way.write_text("a file\n")
    assert wrapper.place_sidecars([root / SIDECAR], in_the_way) == (0, [SIDECAR])
    assert f"WARNING: {SIDECAR} could not be copied into {in_the_way}: " in capsys.readouterr().out
    assert in_the_way.read_text() == "a file\n"


def test_a_copy_cut_short_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    root, folders, _ = make_runs(tmp_path, "run1")

    def half_a_copy(source: Path, target: Path) -> None:
        _ = target.write_bytes(source.read_bytes()[:5])
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr("shutil.copy2", half_a_copy)
        assert wrapper.place_sidecars([root / SIDECAR], folders[0]) == (0, [SIDECAR])
    assert f"WARNING: {SIDECAR} could not be copied into {folders[0]}: No space left on device\n" in capsys.readouterr().out
    assert list(folders[0].iterdir()) == []
    # the next pass places it whole
    assert wrapper.place_sidecars([root / SIDECAR], folders[0]) == (1, [])
    assert (folders[0] / SIDECAR).read_text() == "clock offset\n"


def test_a_folder_of_the_sidecar_s_name_counts_as_different_content(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root, folders, _ = make_runs(tmp_path, "run1")
    (folders[0] / SIDECAR).mkdir()
    assert wrapper.place_sidecars([root / SIDECAR], folders[0]) == (0, [SIDECAR])
    assert "with different content; not overwritten" in capsys.readouterr().out
    assert list((folders[0] / SIDECAR).iterdir()) == []


def test_the_summary_counts_only_the_files_every_folder_holds(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root, folders, destination = make_runs(tmp_path, "run1", "run2")
    second = root / "macstate_b.txt"
    _ = second.write_text("second\n")
    # the run folders take both files; one destination holds another version
    _ = (wrapper.metadata_destination(folders[1], destination) / second.name).write_text("other\n")
    wrapper.place_root_sidecars([root / SIDECAR, second], folders, destination)
    out = capsys.readouterr().out
    assert out.endswith("root sidecar files: 1 file(s) placed into 2 run folder(s) and their destination copies\n")
    assert all((folder / name).is_file() for folder in folders for name in (SIDECAR, second.name))


def test_without_a_run_folder_no_file_counts_as_placed(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root, _, _ = make_runs(tmp_path)
    wrapper.place_root_sidecars([root / SIDECAR], [])
    assert capsys.readouterr().out == "root sidecar files: 0 file(s) placed into 0 run folder(s)\n"


# ------------------------------------------------- removing them from the root

@pytest.mark.parametrize("reason", [None, wrapper.KEPT_NO_DELETE, wrapper.REMOVAL_FAILED])
def test_a_sidecar_goes_when_every_run_was_deleted_or_kept_verified(tmp_path: Path, capsys: pytest.CaptureFixture[str], reason: str | None):
    root, folders, destination = make_runs(tmp_path, "run1", "run2")
    kept_runs: dict[str, str] = {}
    folders[0].rmdir()  # deleted by this run, so not among the kept
    if reason is None:
        folders[1].rmdir()
    else:
        kept_runs["run2"] = reason
    assert wrapper.remove_root_sidecars([root / SIDECAR], folders, destination, kept_runs) is True
    assert not (root / SIDECAR).exists()
    assert f"root sidecar {SIDECAR} removed from the root" in capsys.readouterr().out
    for folder in folders:
        assert (wrapper.metadata_destination(folder, destination) / SIDECAR).exists()


def test_a_sidecar_stays_while_a_run_is_kept_for_another_reason(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """The copies are all in place, but one run itself is not archived yet."""
    root, folders, destination = make_runs(tmp_path, "run1", "run2")
    folders[0].rmdir()
    kept_runs = {"run2": wrapper.SOURCE_UNVERIFIABLE}
    assert wrapper.remove_root_sidecars([root / SIDECAR], folders, destination, kept_runs) is True  # nothing failed
    assert (root / SIDECAR).exists()
    assert f"root sidecar {SIDECAR} kept: run folder run2 not verified at the destination\n" in capsys.readouterr().out


def test_a_deleted_run_whose_destination_lacks_the_sidecar_keeps_it_at_the_root(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root, folders, destination = make_runs(tmp_path, "run1")
    folders[0].rmdir()
    (wrapper.metadata_destination(folders[0], destination) / SIDECAR).unlink()
    assert wrapper.remove_root_sidecars([root / SIDECAR], folders, destination, {}) is True
    assert (root / SIDECAR).exists()
    assert f"root sidecar {SIDECAR} kept: not verified in run1's destination\n" in capsys.readouterr().out


def test_each_sidecar_is_judged_on_its_own_and_one_gone_already_is_passed_over(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root, folders, destination = make_runs(tmp_path, "run1")
    unplaced, gone = root / "macstate_b.txt", root / "macstate_c.txt"
    _ = unplaced.write_text("not at the destination\n")
    assert wrapper.remove_root_sidecars([root / SIDECAR, unplaced, gone], folders, destination, {}) is True
    assert not (root / SIDECAR).exists() and unplaced.exists()
    assert gone.name not in capsys.readouterr().out


def test_a_sidecar_that_cannot_be_removed_is_an_error_and_the_rest_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    root, folders, destination = make_runs(tmp_path, "run1")
    second = root / "macstate_b.txt"
    _ = second.write_text("second\n")
    _ = (wrapper.metadata_destination(folders[0], destination) / second.name).write_text("second\n")
    really_unlink = Path.unlink

    def refuse_the_first(path: Path, missing_ok: bool = False) -> None:
        if path == root / SIDECAR:
            raise OSError(1, "Operation not permitted")
        really_unlink(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse_the_first)
    assert wrapper.remove_root_sidecars([root / SIDECAR, second], folders, destination, {}) is False
    assert (root / SIDECAR).exists() and not second.exists()
    assert f"ERROR: root sidecar {SIDECAR} not removed: " in capsys.readouterr().out
