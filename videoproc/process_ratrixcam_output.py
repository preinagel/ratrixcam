#!/usr/bin/env python3 -u
"""Process a folder written by ratrixcam (a save_path drive, or a copy of one) with the videoproc
tools, and carry the run metadata the tools themselves ignore.

    process_ratrixcam_output.py compress <root> <destination> [--studyname S] [--subject_prefix P]
                                         [compress_drive options]
    process_ratrixcam_output.py confirm  <root> <destination> [--studyname S] [--subject_prefix P]
                                         [confirm_and_delete options]

compress: every folder under <root>/ratrixcam_run_metadata/ is a recording run; its manifests/
subfolder holds the per-camera manifests and its camera-config copy gives the study label and
the subject prefix, unless --studyname / --subject_prefix are given, which apply to every run.
compress_drive runs once per recording run with that run's manifests, <root> as the source root
and <destination> as the output root; then, appended to that compression run's own terminal
log, the run's folder is copied whole to <destination>/ratrixcam_run_metadata/<run id>/, never
overwriting a destination file that differs in size. Run folders that could not be processed
are carried the same way afterwards and reported on the terminal only. Under <root> only the
listed clips, the run folders and the root sidecar files are read; nothing under <root> is
deleted.

root sidecar files: files an operator records directly at <root> (--root_sidecars, default
macstate*.txt). compress copies them into every run folder under <root> before the first
transfer, so they travel with the folders. confirm copies them into every run folder and its
destination copy before the runs are checked and, with --delete, removes from <root> those
every run folder's destination copy holds byte for byte, without a typed confirmation of
their own. A file of the same name with other content is never overwritten.

confirm: the same run by run, with confirm_and_delete: each run's listed clips are verified
against the destination and, with --delete, the verified ones are deleted after the tool's
own typed confirmation, once per run. Then, appended to that confirm run's own terminal log,
the run's folder is compared byte for byte with its destination copy; with --delete, a
verified folder whose listed clips are all gone from the source is removed after its own
typed confirmation and logged in that run's deletion_log.csv. A folder that differs, whose
clips remain, or that is empty or unreadable at the source, is kept and the reason printed;
once <root> itself is gone, no run folder is verified or deleted. Between runs the program waits for Enter (unless --no_pause), so each
run's summary can be read. Finally the root is inventoried on the terminal: what would still
be there after a --delete --delete_partial run, i.e. listed clips not verified deletable (a
count; the reasons are in the run summaries), run folders kept for a reason, video and
ratrixcam-looking files no manifest lists, and a count of everything else; one y/N prompt
writes the first three as leftover_*.csv files at the root (rewritten on every pass, never
counted as leftovers).
"""

import argparse
import csv
import filecmp
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from pprint import pprint
from typing import IO, Any, Callable, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the repo root, where ratrixcam_naming lives
from ratrixcam_naming import FRAME_TIMES_SUFFIX, MANIFEST_SUFFIX, MANIFESTS_DIRNAME, NOTES_FILENAME, RUN_METADATA_DIRNAME, STATUS_FILENAME  # noqa: E402

import compress_drive  # noqa: E402
import confirm_and_delete  # noqa: E402
from manifest import REQUIRED_COLUMNS, ManifestError, ManifestRow, read_manifests  # noqa: E402
from util import shorten  # noqa: E402

MAX_LISTED = 10  # paths printed individually before a report falls back to a count
VIDEO_SUFFIX = ".mp4"
LEFTOVER_LISTED_CLIPS = "leftover_listed_clips.csv"
LEFTOVER_RUN_FOLDERS = "leftover_run_folders.csv"
LEFTOVER_UNLISTED_FILES = "leftover_unlisted_files.csv"
LEFTOVER_FILENAMES = {LEFTOVER_LISTED_CLIPS, LEFTOVER_RUN_FOLDERS, LEFTOVER_UNLISTED_FILES}
# files an operator records at the drive root, carried into every run folder
DEFAULT_ROOT_SIDECARS = ["macstate*.txt"]
KEPT_NO_DELETE = "verified; --delete not set"
# reasons a run folder is listed as kept even when no file is found in it
SOURCE_UNVERIFIABLE = "cannot verify: source folder empty or unreadable"
REMOVAL_FAILED = "verified; removal failed"
ROOT_NOT_MOUNTED = "source root not mounted"
# the operating system's own folders at a drive root (its Trash among them)
SYSTEM_DIRNAMES = {".Trashes", ".Spotlight-V100", ".fseventsd", ".TemporaryItems", "$RECYCLE.BIN", ".DocumentRevisions-V100"}


# ----------------------------------------------------------------------------- the runs in the folder

@dataclass
class RatrixcamRun:
    run_id: str
    run_dir: Path  # <root>/ratrixcam_run_metadata/<run id>
    manifests: list[Path]  # the files in its manifests/ subfolder
    studyname: str | None  # from the config copy; None when it could not be read
    subject_prefix: str | None


def find_runs(root: Path) -> list[RatrixcamRun]:
    """One entry per run folder under <root>/ratrixcam_run_metadata/, with the study label and
    subject prefix read from the run's config copy. Problems are printed, not raised."""
    runs: list[RatrixcamRun] = []
    container = root / RUN_METADATA_DIRNAME
    if not container.is_dir():
        return runs
    for run_dir in sorted(p for p in container.iterdir() if p.is_dir()):
        run_id = run_dir.name
        manifests_dir = run_dir / MANIFESTS_DIRNAME
        manifests = sorted(p for p in manifests_dir.glob(f"*{MANIFEST_SUFFIX}") if p.is_file()) if manifests_dir.is_dir() else []
        studyname = prefix = None
        configs = _config_copies(run_dir)
        if len(configs) != 1:
            print(f"WARNING: run {run_id}: expected one camera config copy in {run_dir}, found {len(configs)}")
        elif "subject_prefix" not in configs[0][1]:  # the recorder's config has no default for it
            print(f"WARNING: run {run_id}: the camera config copy {configs[0][0].name} has no subject_prefix")
        else:
            config = configs[0][1]
            studyname = str(config["study_label"])
            prefix = str(config["subject_prefix"])
        runs.append(RatrixcamRun(run_id, run_dir, manifests, studyname, prefix))
    return runs


def _config_copies(run_dir: Path) -> list[tuple[Path, dict[str, object]]]:
    """The camera config copies in a run folder, told by their content: a .json file whose
    top level holds both "study_label" and "cameras". The folder also holds the frame-rate
    calibration file ("cameras" without a study label) and the status file, and a file that
    cannot be read or parsed is simply not a config copy."""
    found: list[tuple[Path, dict[str, object]]] = []
    for path in sorted(run_dir.glob("*.json")):
        try:
            data = cast(object, json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            config = cast(dict[str, object], data)
            if "study_label" in config and "cameras" in config:
                found.append((path, config))
    return found


# ----------------------------------------------------------------------------- carrying folders

def _files(folder: Path) -> dict[str, int]:
    return {p.relative_to(folder).as_posix(): p.stat().st_size for p in folder.rglob("*") if p.is_file()}


def compare_sizes(src_dir: Path, dest_dir: Path) -> tuple[list[str], list[str]]:
    """(files missing at the destination, files present with a different size)."""
    src, dst = _files(src_dir), (_files(dest_dir) if dest_dir.exists() else {})
    missing = sorted(f for f in src if f not in dst)
    differing = sorted(f for f in src if f in dst and dst[f] != src[f])
    return missing, differing


def compare_bytes(src_dir: Path, dest_dir: Path) -> tuple[list[str], list[str]]:
    """(files missing at the destination, files whose destination copy differs byte for byte)."""
    missing: list[str] = []
    differing: list[str] = []
    for rel in sorted(_files(src_dir)):
        target = dest_dir / rel
        if not target.is_file():
            missing.append(rel)
        elif not filecmp.cmp(src_dir / rel, target, shallow=False):
            differing.append(rel)
    return missing, differing


def transfer(src_dir: Path, dest_dir: Path) -> tuple[int, list[str]]:
    """Copy the files the destination lacks; leave files that already exist alone. Returns
    (number copied, files whose destination copy differs in size -- never overwritten)."""
    missing, differing = compare_sizes(src_dir, dest_dir)
    for rel in missing:
        target = dest_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        _ = shutil.copy2(src_dir / rel, target)
    return len(missing), differing


def find_run_metadata_dirs(root: Path) -> list[Path]:
    """Every run folder under <root>/ratrixcam_run_metadata/; no deeper folder is searched."""
    container = root / RUN_METADATA_DIRNAME
    if not container.is_dir():
        return []
    return [p for p in sorted(container.iterdir()) if p.is_dir()]


def metadata_destination(folder: Path, destination: Path) -> Path:
    return destination / RUN_METADATA_DIRNAME / folder.name


def transfer_folders(label: str, folders: list[Path], destination_of: Callable[[Path], Path]) -> str:
    """Carry each folder to destination_of(folder); print one line per folder and return the
    summary line."""
    n_files = 0
    problems: list[str] = []
    for folder in folders:
        dest_dir = destination_of(folder)
        n_copied, differing = transfer(folder, dest_dir)
        n_files += n_copied
        problems += [f"{folder.name}/{rel}" for rel in differing]
        print(f"{label} {folder.name}: {n_copied} file(s) copied to {dest_dir}")
        for rel in differing:
            print(f"    WARNING: {rel} already exists at the destination with a different size; not overwritten")
    line = f"{label} folders transferred: {len(folders)} ({n_files} file(s) copied)"
    if problems:
        line += f"; WARNING: {len(problems)} file(s) differ at the destination and were not overwritten"
    return line


# ----------------------------------------------------------------------------- root sidecar files

def root_sidecar_files(root: Path, patterns: list[str]) -> list[Path]:
    """The files directly at the root whose name matches one of the fnmatch patterns, sorted.
    Never a clip, the status file or this program's own leftover_*.csv, whatever the pattern."""
    return sorted(
        p for p in root.iterdir()
        if any(fnmatch(p.name, pattern) for pattern in patterns)
        and p.name not in LEFTOVER_FILENAMES
        and p.name != STATUS_FILENAME
        and p.suffix.lower() != VIDEO_SUFFIX
        and p.is_file()
    )


def place_sidecars(files: list[Path], folder: Path) -> tuple[int, list[str]]:
    """Copy each file into `folder`, created if need be, unless a file of that name is already
    there; one with other content is reported and never overwritten. Returns (number copied,
    names present with different content)."""
    n_copied = 0
    differing: list[str] = []
    for path in files:
        target = folder / path.name
        try:
            if not target.exists():
                folder.mkdir(parents=True, exist_ok=True)
                # a copy cut short must not carry the file's name: a later pass
                # would take it for a different version and never replace it
                partial = target.with_name(target.name + ".part")
                try:
                    _ = shutil.copy2(path, partial)
                    os.replace(partial, target)
                except OSError:
                    try:
                        partial.unlink(missing_ok=True)
                    except OSError:
                        pass  # best effort; the copy's own error is reported
                    raise
                n_copied += 1
            elif not filecmp.cmp(path, target, shallow=False):
                differing.append(path.name)
                print(f"WARNING: {path.name} already in {folder} with different content; not overwritten")
        except OSError as e:
            # a read-only or full drive: the file is not placed, the run goes on
            differing.append(path.name)
            print(f"WARNING: {path.name} could not be copied into {folder}: {e.strerror or e}")
    return n_copied, differing


def place_root_sidecars(files: list[Path], run_folders: list[Path], destination: Path | None = None) -> None:
    """Place the root sidecar files into every run folder and, when `destination` is given,
    into each run folder's destination copy; print one summary line. A file counts as placed
    when every one of those folders holds it."""
    if not files:
        print("root sidecar files: none")
        return
    not_placed: set[str] = set()
    for folder in run_folders:
        _, differing = place_sidecars(files, folder)
        not_placed.update(differing)
        if destination is not None:
            _, differing = place_sidecars(files, metadata_destination(folder, destination))
            not_placed.update(differing)
    n_placed = len(files) - len(not_placed) if run_folders else 0
    copies = "" if destination is None else " and their destination copies"
    print(f"root sidecar files: {n_placed} file(s) placed into {len(run_folders)} run folder(s){copies}")


def remove_root_sidecars(files: list[Path], run_folders: list[Path], destination: Path, kept_runs: dict[str, str]) -> bool:
    """Remove from the root each sidecar file that every run folder's destination copy holds
    byte for byte, provided every run folder itself was verified at its destination in this
    run (deleted, or kept for a reason that starts with "verified"); say why any other is
    kept. `run_folders` are those found at the start, whether or not they have been deleted
    since; `kept_runs` maps the run ids still on the drive to why. Returns False if a
    removal failed."""
    all_removed = True
    for path in files:
        if not path.is_file():  # gone from the root since the start
            continue
        unverified: list[str] = []
        unarchived: list[str] = []
        for folder in run_folders:
            reason = kept_runs.get(folder.name)
            if reason is not None and not reason.startswith("verified"):
                unarchived.append(folder.name)
            copy = metadata_destination(folder, destination) / path.name
            if not copy.is_file() or not filecmp.cmp(path, copy, shallow=False):
                unverified.append(folder.name)
        if not run_folders:
            print(f"root sidecar {path.name} kept: no run folder on this drive")
        elif unverified:
            where = ", ".join(f"{name}'s destination" for name in unverified)
            print(f"root sidecar {path.name} kept: not verified in {where}")
        elif unarchived:
            # the copy is there, but the run itself is not archived yet
            which = ", ".join(unarchived)
            print(f"root sidecar {path.name} kept: run folder {which} not verified at the destination")
        else:
            try:
                path.unlink()
            except OSError as e:
                print(f"ERROR: root sidecar {path.name} not removed: {e}")
                all_removed = False
            else:
                print(f"root sidecar {path.name} removed from the root: its copy is in every run folder's destination")
    return all_removed


# ----------------------------------------------------------------------------- the two commands

class AppendedSection:
    """Reopen a videoproc run's terminal log so that what is printed inside the block is
    appended to it, as well as shown on the terminal; `title` opens the section."""

    def __init__(self, run_dir: Path, title: str):
        self.run_dir: Path = run_dir
        self.title: str = title
        self._log_file: IO[str] | None = None

    def __enter__(self):
        self._log_file = compress_drive.start_terminal_log(self.run_dir / "terminal.log")
        print(f"\n{self.title}")
        return self

    def __exit__(self, *_exc: object) -> None:
        _ = sys.stdout.flush()
        _ = sys.stderr.flush()
        sys.stdout = sys.__stdout__
        sys.stderr = sys.__stderr__
        if self._log_file is not None:
            self._log_file.close()


def run_header(run_id: str) -> None:
    """Printed before the tool's own output for a run, on the terminal only."""
    print(f"\n==== ratrixcam run {run_id} ========")


def runs_to_process(
    root: Path, studyname: str | None, subject_prefix: str | None, problems: list[str]
) -> tuple[list[tuple[RatrixcamRun, str, str]], dict[str, str]]:
    """The runs under root that can be processed, each with its effective study label and
    subject prefix, and the skipped ones with their reason; the reasons are also appended to
    `problems` as terminal lines."""
    ready: list[tuple[RatrixcamRun, str, str]] = []
    skipped: dict[str, str] = {}
    for run in find_runs(root):
        run_studyname = studyname if studyname is not None else run.studyname
        run_prefix = subject_prefix if subject_prefix is not None else run.subject_prefix
        if run_studyname is None or run_prefix is None:
            skipped[run.run_id] = "study label and subject prefix unknown"
            problems.append(
                f"ERROR: run {run.run_id} skipped: study label and subject prefix unknown "
                + "(see WARNING above; --studyname and --subject_prefix override the config copy)"
            )
        elif not run.manifests:
            skipped[run.run_id] = f"no manifest in its {MANIFESTS_DIRNAME}/ folder"
            problems.append(f"WARNING: run {run.run_id} skipped: no manifest in its {MANIFESTS_DIRNAME}/ folder")
        else:
            ready.append((run, run_studyname, run_prefix))
    return ready, skipped


def compress(
    root: Path, destination: Path, studyname: str | None = None, subject_prefix: str | None = None,
    root_sidecars: list[str] | None = None,
    **options: Any,  # pyright: ignore[reportExplicitAny, reportAny]  # the tool's options as argparse parsed them, passed through
) -> int:
    """compress_drive once per run found under root, each followed by its run folder; then
    the run folders that could not be processed, reported on the terminal only. `studyname`
    and `subject_prefix`, when given, apply to every run in place of its config copy.
    `root_sidecars` are the name patterns of the root files placed into every run folder
    beforehand (None: DEFAULT_ROOT_SIDECARS).
    `options` are compress_drive's processing options as parsed by add_processing_arguments.
    Returns the exit code."""
    if not (root / RUN_METADATA_DIRNAME).is_dir():
        print(f"ERROR: no {RUN_METADATA_DIRNAME} folder under {root}; nothing to process")
        return 1
    problems: list[str] = []
    ready, _ = runs_to_process(root, studyname, subject_prefix, problems)
    sidecars = root_sidecar_files(root, DEFAULT_ROOT_SIDECARS if root_sidecars is None else root_sidecars)
    place_root_sidecars(sidecars, find_run_metadata_dirs(root))
    processed: set[str] = set()
    for run, run_studyname, run_prefix in ready:
        run_header(run.run_id)
        run_dir = compress_drive.main(
            input=root, output=destination, manifest=run.manifests,
            studyname=run_studyname, subject_prefix=run_prefix,
            call_note=f"Call: python3 {' '.join(sys.argv)}\nprocessing the manifests of ratrixcam run {run.run_id} (via process_ratrixcam_output.py compress)",
            **options,  # pyright: ignore[reportAny]  # argparse hands back Any
        )
        if run_dir is None:
            problems.append(f"ERROR: compress_drive stopped before processing run {run.run_id}")
            continue
        processed.add(run.run_id)
        with AppendedSection(run_dir, "run metadata folder:"):
            print(transfer_folders("ratrixcam run-metadata", [run.run_dir], lambda d: metadata_destination(d, destination)))

    # terminal only: what could not be processed, and the run folders carried regardless
    print(f"\n==== ratrixcam folder <source> = {root}: runs not processed ====")
    for line in problems:
        print(line)
    others = [d for d in find_run_metadata_dirs(root) if d.name not in processed]
    if others:
        print(transfer_folders("ratrixcam run-metadata (not processed)", others, lambda d: metadata_destination(d, destination)))
    if not problems:
        print("none")
    print(f"runs processed: {len(processed)} of {len(ready) + len(problems)}")
    return 1 if problems or not processed else 0


def settle_run_folder(
    run: RatrixcamRun, outcome: confirm_and_delete.Outcome, source: Path, destination: Path, delete: bool
) -> str | None:
    """Compare the run folder with its destination copy byte for byte; with `delete`, remove a
    verified folder whose listed clips are all gone from the source, after a typed DELETE,
    and log it in the run's deletion_log.csv. Returns why the folder was kept, None if deleted."""
    def short(path: Path) -> str:
        return shorten(path, source, destination)

    try:
        # rglob passes over a folder it cannot list; iterdir raises for it
        _ = list(run.run_dir.iterdir())
        source_files = _files(run.run_dir)
    except OSError:
        source_files = {}
    if not source_files:  # nothing to compare would otherwise pass as verified
        print(f"run folder {short(run.run_dir)} {SOURCE_UNVERIFIABLE}; kept")
        return SOURCE_UNVERIFIABLE
    dest_dir = metadata_destination(run.run_dir, destination)
    missing, differing = compare_bytes(run.run_dir, dest_dir)
    if missing or differing:
        print(f"run folder NOT verified at {short(dest_dir)}: {len(missing)} file(s) missing, {len(differing)} differing; kept")
        for rel in missing:
            print(f"    missing: {rel}")
        for rel in differing:
            print(f"    differs: {rel}")
        return f"not verified at the destination: {len(missing)} file(s) missing, {len(differing)} differing"
    print(f"run folder verified byte for byte at {short(dest_dir)}")
    if not delete:
        print("run folder kept: --delete not set")
        return KEPT_NO_DELETE
    if outcome.n_remaining:
        print(f"run folder kept: {outcome.n_remaining} of its {outcome.n_listed} listed clip(s) remain at the source")
        return f"verified; {outcome.n_remaining} of its {outcome.n_listed} listed clip(s) remain at the source"
    print(f"\nAbout to permanently delete the run folder {short(run.run_dir)} ({outcome.n_listed} listed clip(s), all gone from the source)")
    try:
        answer = input("Type DELETE to proceed, anything else to keep it: ")
    except EOFError:
        answer = ""
    if answer.strip() != "DELETE":
        print("Run folder kept.")
        return "verified; deletion declined"
    try:
        size = sum(_files(run.run_dir).values())
        shutil.rmtree(run.run_dir)
    except OSError as e:
        print(f"ERROR: run folder {short(run.run_dir)} not removed: {e}")
        return f"{REMOVAL_FAILED}: {e}"
    log = confirm_and_delete.append_deletion_rows(
        outcome.run_dir, [[run.run_dir, dest_dir, size, datetime.now().strftime("%Y-%m-%d %H:%M:%S")]]
    )
    print(f"Run folder deleted; record in {short(log)}")
    return None


# ----------------------------------------------------------------------------- what remains at the root

def looks_ratrixcam(name: str) -> bool:
    """A file name of one of the kinds ratrixcam writes besides clips, the frame-time file
    beside each clip among them."""
    lower = name.lower()
    return (
        fnmatch(name, "terminal_*.log")
        or fnmatch(lower, "*config*.json")
        or name.endswith(MANIFEST_SUFFIX)
        or name.endswith(FRAME_TIMES_SUFFIX)
        or fnmatch(name, "cam_*_status.png")
        or name == NOTES_FILENAME
        or lower.startswith("readme")
    )


@dataclass
class Leftovers:
    listed_clips: list[dict[str, object]] = field(default_factory=list)  # manifest fields + run_id, status, reason
    run_folders: list[dict[str, object]] = field(default_factory=list)  # path, n_files, bytes, reason
    videos: list[Path] = field(default_factory=list)  # .mp4 files no manifest lists
    ratrixcam_like: list[Path] = field(default_factory=list)  # other ratrixcam-looking files outside run folders
    other_files: int = 0
    other_bytes: int = 0
    other_folders: set[Path] = field(default_factory=set)
    empty_folders: int = 0
    deletable_run_folders: int = 0  # verified, nothing blocking: --delete would remove them

    def has_csv_content(self) -> bool:
        return bool(self.listed_clips or self.run_folders or self.videos or self.ratrixcam_like)


def inventory_leftovers(
    root: Path,
    listed: dict[Path, tuple[ManifestRow, str]],
    statuses: dict[Path, tuple[str, str, bool]],
    kept_runs: dict[str, str],
    sidecars: list[Path] | None = None,
) -> Leftovers:
    """Everything under root after the runs were processed, classified; the system folders at
    the root are not looked into. `listed` maps each manifest-listed clip (resolved) to its
    row and run id; `statuses` holds the confirm status and reason of the clips a run
    checked; `kept_runs` the remaining run folders and why they remain; `sidecars` the root
    sidecar files, listed by name with the ratrixcam-looking files."""
    leftovers = Leftovers()
    folders_with_files: set[Path] = set()
    all_folders: set[Path] = set()
    run_folder_stats: dict[str, list[int]] = {}
    blocking_by_run: dict[str, int] = {}  # listed clips per run that --delete_partial would leave
    for path in sorted(root.rglob("*")):
        if path.relative_to(root).parts[0] in SYSTEM_DIRNAMES:
            continue
        if path.is_dir():
            all_folders.add(path)
            continue
        if not path.is_file() or path.name == ".DS_Store":
            continue
        rel = path.relative_to(root)
        if len(rel.parts) == 1 and path.name in LEFTOVER_FILENAMES:
            continue  # this program's own report from an earlier pass
        folders_with_files.update(path.parents)
        if rel.parts[0] == RUN_METADATA_DIRNAME and len(rel.parts) >= 3 and rel.parts[1] in kept_runs:
            stats = run_folder_stats.setdefault(rel.parts[1], [0, 0])
            stats[0] += 1
            stats[1] += path.stat().st_size
            continue
        resolved = path.resolve()
        if resolved in listed:
            row, run_id = listed[resolved]
            status, reason, deletable = statuses.get(resolved, ("not checked", f"run skipped: {kept_runs.get(run_id, '')}", False))
            if deletable:
                continue  # would go with --delete or --delete_partial: not a leftover
            blocking_by_run[run_id] = blocking_by_run.get(run_id, 0) + 1
            leftovers.listed_clips.append(
                {"path": row.path, "subjID": row.subjID, "view": row.view, "clip_start": row.clip_start,
                 "crf": "" if row.crf is None else row.crf, "run_id": run_id, "status": status, "reason": reason}
            )
        elif path.suffix.lower() == VIDEO_SUFFIX:
            leftovers.videos.append(rel)
        elif looks_ratrixcam(path.name) or path in (sidecars or []):
            leftovers.ratrixcam_like.append(rel)
        else:
            leftovers.other_files += 1
            leftovers.other_bytes += path.stat().st_size
            leftovers.other_folders.add(path.parent)
    for run_id, reason in kept_runs.items():
        if run_id not in run_folder_stats and not reason.startswith((SOURCE_UNVERIFIABLE, REMOVAL_FAILED)):
            continue
        n_blocking = blocking_by_run.get(run_id, 0)
        if reason == KEPT_NO_DELETE:
            if not n_blocking:
                leftovers.deletable_run_folders += 1  # would go with --delete: not a leftover
                continue
            reason = f"{n_blocking} listed clip(s) not deletable"
        n_files, n_bytes = run_folder_stats.get(run_id, (0, 0))
        leftovers.run_folders.append(
            {"path": Path(RUN_METADATA_DIRNAME) / run_id, "n_files": n_files, "bytes": n_bytes, "reason": reason}
        )
    leftovers.empty_folders = len(all_folders - folders_with_files - {root})
    return leftovers


def report_leftovers(root: Path, leftovers: Leftovers) -> None:
    """What would still be at the root after a --delete --delete_partial run."""
    print(f"\n==== ratrixcam folder <source> = {root}: what would remain after --delete --delete_partial ====")
    print(f"listed clips not deletable: {len(leftovers.listed_clips)} (reasons in the run summaries above and in {LEFTOVER_LISTED_CLIPS})")
    print(f"run folders that would remain: {len(leftovers.run_folders)}" + (f" (plus {leftovers.deletable_run_folders} that --delete would remove)" if leftovers.deletable_run_folders else ""))
    for row in leftovers.run_folders:
        print(f"    {row['path']}  {row['n_files']} file(s), {row['bytes']} bytes: {row['reason']}")
    n = len(leftovers.videos)
    print(f"video files not listed in any manifest: {n}")
    for rel in leftovers.videos[:MAX_LISTED]:
        print(f"    {rel}")
    if n > MAX_LISTED:
        print(f"    ... {n - MAX_LISTED} more")
    print(f"other ratrixcam-looking files outside the run folders: {len(leftovers.ratrixcam_like)}")
    if leftovers.other_files or leftovers.empty_folders:
        print(
            f"The source folder is not empty. It contains {leftovers.other_files} other file(s) in "
            + f"{len(leftovers.other_folders)} folder(s), {leftovers.other_bytes / 1e9:.2f} GB, not recognized as "
            + f"ratrixcam-related, and {leftovers.empty_folders} empty folder(s)."
        )
    else:
        print("no other files; empty folders: 0")


def write_leftovers(root: Path, leftovers: Leftovers) -> None:
    """The leftover_*.csv files at the root, one per non-empty category; stale ones removed."""
    for name in LEFTOVER_FILENAMES:
        (root / name).unlink(missing_ok=True)
    if leftovers.listed_clips:
        with open(root / LEFTOVER_LISTED_CLIPS, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=REQUIRED_COLUMNS + ["crf", "run_id", "status", "reason"])
            writer.writeheader()
            writer.writerows(leftovers.listed_clips)
        print(f"written: <source>/{LEFTOVER_LISTED_CLIPS}")
    if leftovers.run_folders:
        with open(root / LEFTOVER_RUN_FOLDERS, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["path", "n_files", "bytes", "reason"])
            writer.writeheader()
            writer.writerows(leftovers.run_folders)
        print(f"written: <source>/{LEFTOVER_RUN_FOLDERS}")
    if leftovers.videos or leftovers.ratrixcam_like:
        with open(root / LEFTOVER_UNLISTED_FILES, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["path"])
            writer.writerows([[rel.as_posix()] for rel in leftovers.videos + leftovers.ratrixcam_like])
        print(f"written: <source>/{LEFTOVER_UNLISTED_FILES}")


def read_statuses(run_dir: Path) -> dict[Path, tuple[str, str, bool]]:
    """Each clip's confirm status, reason and deletable flag from a confirm run's inspection log."""
    statuses: dict[Path, tuple[str, str, bool]] = {}
    with open(run_dir / "inspection_log.csv", newline="") as f:
        for r in csv.DictReader(f):
            statuses[Path(r["input_path"]).resolve()] = (r["status"], r["skipped_reason"] or r["error"], r["deletable"] == "True")
    return statuses


def confirm(
    root: Path,
    destination: Path,
    studyname: str | None = None,
    subject_prefix: str | None = None,
    no_pause: bool = False,
    root_sidecars: list[str] | None = None,
    **options: Any,  # pyright: ignore[reportExplicitAny, reportAny]  # the tool's options as argparse parsed them, passed through
) -> int:
    """confirm_and_delete once per run found under root, on that run's listed clips only,
    pausing for Enter between runs unless `no_pause`; then the runs that could not be
    processed and what would remain, reported on the terminal only. The root files matching
    the `root_sidecars` name patterns (None: DEFAULT_ROOT_SIDECARS) are placed into every
    run folder and its destination copy beforehand and, with the delete option, removed from
    the root afterwards. `options` are confirm_and_delete's options as parsed by its
    add_processing_arguments. Returns the exit code."""
    if not (root / RUN_METADATA_DIRNAME).is_dir():
        print(f"ERROR: no {RUN_METADATA_DIRNAME} folder under {root}; nothing to process")
        return 1
    problems: list[str] = []
    ready, kept_runs = runs_to_process(root, studyname, subject_prefix, problems)
    listed: dict[Path, tuple[ManifestRow, str]] = {}
    for run in find_runs(root):
        try:
            listed.update({(root / row.path).resolve(): (row, run.run_id) for row in read_manifests(run.manifests)})
        except ManifestError:
            pass  # confirm_and_delete reports it for the runs it processes
    run_folders = find_run_metadata_dirs(root)
    sidecars = root_sidecar_files(root, DEFAULT_ROOT_SIDECARS if root_sidecars is None else root_sidecars)
    place_root_sidecars(sidecars, run_folders, destination)
    statuses: dict[Path, tuple[str, str, bool]] = {}
    processed = 0
    root_lost = removal_failed = False
    for n, (run,run_studyname, run_prefix) in enumerate(ready, 1):
        if n > 1 and not no_pause:
            try:
                _ = input("\nPress Enter to continue to the next run: ")
            except EOFError:
                pass
            print("\n\n")
        run_header(run.run_id)
        outcome = confirm_and_delete.main(
            source=root, destination=destination, manifest=run.manifests,
            studyname=run_studyname, subject_prefix=run_prefix,
            call_note=f"Call: python3 {' '.join(sys.argv)}\nprocessing the manifests of ratrixcam run {run.run_id} (via process_ratrixcam_output.py confirm)",
            **options,  # pyright: ignore[reportAny]  # argparse hands back Any
        )
        if outcome is None:
            problems.append(f"ERROR: confirm_and_delete stopped before checking run {run.run_id}")
            kept_runs[run.run_id] = "confirm_and_delete stopped before checking it"
            continue
        processed += 1
        statuses.update(read_statuses(outcome.run_dir))
        with AppendedSection(outcome.run_dir, "run metadata folder:"):
            if root.is_dir():
                kept = settle_run_folder(run, outcome, root, destination, delete=bool(options.get("delete")))
            else:
                if not root_lost:
                    print(f"ERROR: {ROOT_NOT_MOUNTED}: {root}; no run folder is verified or deleted")
                root_lost = True
                kept = ROOT_NOT_MOUNTED
        if kept is not None:
            kept_runs[run.run_id] = kept
            removal_failed = removal_failed or kept.startswith(REMOVAL_FAILED)

    print(f"\n==== ratrixcam folder <source> = {root}: runs not processed ====")
    for line in problems:
        print(line)
    if not problems:
        print("none")
    print(f"runs processed: {processed} of {len(ready) + len(problems)}")

    if not root.is_dir():  # an inventory of a missing root would read as empty
        print(f"\nratrixcam folder <source> = {root} is gone: not inventoried")
        return 1
    if options.get("delete"):
        removal_failed = not remove_root_sidecars(sidecars, run_folders, destination, kept_runs) or removal_failed
    leftovers = inventory_leftovers(root, listed, statuses, kept_runs, sidecars)
    report_leftovers(root, leftovers)
    if leftovers.has_csv_content():
        try:
            answer = input(f"Write the leftover_*.csv file(s) to {root}? [y/N]: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() == "y":
            write_leftovers(root, leftovers)
        else:
            print("leftover files not written")
    return 1 if problems or root_lost or removal_failed or not processed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="process a folder written by ratrixcam with the videoproc tools")
    commands = parser.add_subparsers(dest="command", required=True)
    compress_parser = commands.add_parser(
        "compress",
        help="compress_drive once per run in the folder, each followed by its run metadata folder",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    confirm_parser = commands.add_parser(
        "confirm",
        help="confirm_and_delete once per run in the folder, on the clips its manifests list",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    for sub in (compress_parser, confirm_parser):
        _ = sub.add_argument("root", type=Path, help="folder written by ratrixcam: a save_path drive, or a copy of one")
        _ = sub.add_argument("destination", type=Path, help="destination root, as for compress_drive")
        _ = sub.add_argument(
            "--studyname", type=str, default=None,
            help="study-name prefix of the destination day folders of every run, in place of each run's config copy",
        )
        _ = sub.add_argument(
            "--subject_prefix", type=str, default=None,
            help="subject prefix of the destination paths of every run, in place of each run's config copy; '' for none",
        )
        _ = sub.add_argument(
            "--root_sidecars", type=str, action="append", default=None, metavar="PATTERN",
            help=f"name pattern of files directly at the root to carry in every run folder, in place of {' '.join(DEFAULT_ROOT_SIDECARS)}; "
            + "repeat for several patterns; '' for none",
        )
    compress_drive.add_processing_arguments(compress_parser)
    confirm_and_delete.add_processing_arguments(confirm_parser)
    _ = confirm_parser.add_argument("--no_pause", action="store_true", help="do not wait for Enter between runs (unattended use)")
    kwargs = vars(parser.parse_args())
    command = cast(str, kwargs.pop("command"))
    root_folder, destination_root = cast(Path, kwargs["root"]), cast(Path, kwargs["destination"])

    if not root_folder.is_dir():
        raise NotADirectoryError(f"{root_folder} is not a valid directory")
    if not destination_root.is_dir():
        raise NotADirectoryError(f"{destination_root} is not a valid directory")
    if root_folder.resolve() == destination_root.resolve():
        raise ValueError("root and destination cannot be the same")
    if command == "confirm":
        if confirm_and_delete.destination_inside_source(root_folder, destination_root):
            raise ValueError("destination must not be the root folder or lie inside it")
        if confirm_and_delete.destination_inside_source(root_folder, destination_root / "videoproc_run_metadata"):
            raise ValueError("the run-metadata folder under destination would lie inside the root folder")

    DEFAULT_NOTES = {  # what a None among the parsed arguments means; resolved by the tools
        "studyname": "default: each run's config copy",
        "subject_prefix": "default: each run's config copy",
        "decode": "default: on with --delete, off otherwise",
        "root_sidecars": f"default: {' '.join(DEFAULT_ROOT_SIDECARS)}",
    }
    print(f"\nconfiguration ({command}):")
    pprint({k: (DEFAULT_NOTES.get(k, "default") if v is None else v) for k, v in kwargs.items()}, sort_dicts=False)  # pyright: ignore[reportAny]  # argparse hands back Any
    _ = input("\n[enter] to continue: ")
    print(f"Call: python3 {' '.join(sys.argv)}")

    sys.exit({"compress": compress, "confirm": confirm}[command](**kwargs))  # pyright: ignore[reportAny]  # argparse hands back Any
