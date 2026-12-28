"""The status file the viewer reads: <temp_path>/ratrixcam_status.json, one per run, the
contract between this program and gui/viewer.js. Every statement the viewer makes about the run
("save drive full", "clips waiting", "stopping", "ended") comes from a field written here;
the viewer applies only soft thresholds to the numbers. Written through a temporary name
and a rename, so a reader never sees a half-written file.
"""

import csv
import json
import math
import os
import platform
import shutil
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, NamedTuple

from ratrixcam_manifest import format_time
from ratrixcam_naming import STATUS_FILENAME, VIDEO_EXT, camera_name, frame_times_filename, manifest_filename, temp_manifests_dir, temp_run_metadata_dir
from ratrixcam_utils import Config, not_writable, seconds_until_full, stills_dir, write_rate

SCHEMA = 1
PROBE_INTERVAL = 60  # seconds between write probes of the save drive: a probe creates and removes a file there
CONSERVATIVE_BELOW_S = 24 * 3600  # the projection switches from the average to the conservative rate under this
# the clip-size percentile behind the conservative rate: 90 follows the large
# clips without the single largest (the lab's choice); nearest rank so that
# the figure is the size of a real clip, not an interpolation between two
CONSERVATIVE_PERCENTILE = 90
# seconds after a clip's start plus its length before it is looked for: the
# close and the transfer pause; the server's TRANSFER_PAUSE (3 s) plus an
# unmeasured 10-s allowance for the clock close, the copy and the flush; any
# similar value would do
CLIP_SETTLE_S = 13
# a clip in temp modified this recently counts as open: well over the time
# between a writer's flushes to the file, and well under CLIP_SETTLE_S
OPEN_CLIP_WINDOW_S = 5
# seconds: a camera whose newest found clip ended more than this long ago is
# offline and leaves the write rates until its clips resume; longer with long
# clips (offline_after_s)
OFFLINE_AFTER_S = 3600


def offline_after_s(time_slice: int) -> float:
    """Seconds after the end of a camera's newest found clip before it counts as offline,
    with clips of this length."""
    # a healthy camera's newest found clip can be up to two clip lengths plus
    # the settle time old, since the manifests are read once per clip length
    return max(OFFLINE_AFTER_S, 3 * time_slice)


class WriteRates(NamedTuple):
    """The rig's write rates at one moment, in bytes per second. Until the rig is measured
    both are the assumed rate."""

    measured: bool
    average: float
    conservative: float
    in_use: Literal["assumed", "average", "conservative"]
    # the cameras that count 0 in both rates, sorted; empty until measured
    offline_cameras: tuple[str, ...]

    @property
    def rate(self) -> float:
        """The rate in use."""
        return self.conservative if self.in_use == "conservative" else self.average


class WriteRateEstimate:
    """The rig's write rate in bytes per second, for the time-until-full figures, from the
    clips the cameras' manifests in temp list (ratrixcam_manifest). Once per clip length the
    manifests are read and every listed clip not yet in the inventory, and old enough to have
    settled, is looked for on the save drive under its manifest path, then in the camera's temp
    folder, where it sits complete before its transfer; a clip found nowhere is not in the
    inventory and counts as not recorded. Until every configured camera has a found clip, the
    rig writes at the assumed rate. From then on two rates are kept per camera: the AVERAGE,
    all its bytes so far over the run time so far, which carries every cause of variation
    (bursty, circadian occupancy, dropouts) and projects best over more than a day; and the
    CONSERVATIVE, its CONSERVATIVE_PERCENTILE clip size over the clip length. Every projection
    uses the rig's average rate while the save drive has more than CONSERVATIVE_BELOW_S left at
    it, and the conservative rate below that or when the save drive cannot be queried.
    A camera whose newest found clip ended more than offline_after_s ago is offline: it counts
    0 in both rates while it is away, and once its clips resume the time it was away is left
    out of its run time.
    Everything here runs in the launcher: the cameras are not involved."""

    def __init__(self, config: Config, started: datetime, now: Callable[[], datetime] = datetime.now):
        self.config: Config = config
        self.started: datetime = started
        self.now: Callable[[], datetime] = now
        self.names: list[str] = [camera_name(config.subject_prefix, c.subjID, c.view) for c in config.cameras]
        self.found: dict[str, dict[str, int]] = {name: {} for name in self.names}  # camera name -> clip path -> size
        self.recorded_until: datetime | None = None  # the end of the newest found clip: the time the inventory covers
        # camera name -> the starts of its found clips, sorted
        self.starts: dict[str, list[datetime]] = {name: [] for name in self.names}
        # camera name -> the end of its own newest found clip
        self.camera_recorded_until: dict[str, datetime] = {}
        # camera name -> seconds it was offline before clips resumed; an
        # absence still going on is not in it
        self.offline_s: dict[str, float] = {name: 0.0 for name in self.names}
        self._next_check: datetime | None = None  # the manifests are checked once per clip length
        self._announced: bool = False
        # reentrant: the launcher's signal handler runs the shutdown on the main
        # thread, which may be inside rates() at that moment
        self._lock: threading.RLock = threading.RLock()

    def measured(self) -> bool:
        """Whether every configured camera has at least one found clip."""
        return all(self.found[name] for name in self.names)

    def offline_cameras(self) -> list[str]:
        """The cameras offline now, sorted: the newest found clip ended more than
        offline_after_s ago. A camera with no found clip yet is not among them."""
        ended_before = self.now() - timedelta(seconds=offline_after_s(self.config.time_slice))
        return sorted(name for name, ended in self.camera_recorded_until.items() if ended < ended_before)

    def average_rate(self) -> float:
        """The rig's bytes per second so far: the sum, over the cameras not offline now, of a
        camera's found clips over the time from the run's start to the end of its newest found
        clip, less the time it was offline; so that shorter gaps count against the rate and the
        clips still being written or settling do not."""
        offline = self.offline_cameras()
        total = 0.0
        for name, ended in self.camera_recorded_until.items():
            if name in offline:
                continue
            recorded = (ended - self.started).total_seconds() - self.offline_s[name]
            total += sum(self.found[name].values()) / max(recorded, self.config.time_slice)
        return total

    def conservative_rate(self) -> float:
        """The rig's rate if every camera not offline now wrote its CONSERVATIVE_PERCENTILE clip
        size every clip."""
        offline = self.offline_cameras()
        sizes = [list(found.values()) for name, found in self.found.items() if name not in offline]
        return sum(percentile(s, CONSERVATIVE_PERCENTILE) for s in sizes) / self.config.time_slice

    def rate(self, save_free_bytes: int | None) -> float:
        """The rig's rate for every projection, given the save drive's free space (None when
        it cannot be queried): the assumed rate until the rig is measured; then the average
        rate while the save drive has more than CONSERVATIVE_BELOW_S left at it, else the
        conservative rate."""
        return self.rates(save_free_bytes).rate

    def rates(self, save_free_bytes: int | None) -> WriteRates:
        """Both rates, and which of them rate() uses for this free space."""
        with self._lock:
            self._check_manifests()
            if not self.measured():
                assumed = write_rate(len(self.names))
                return WriteRates(False, assumed, assumed, "assumed", ())
            average, conservative = self.average_rate(), self.conservative_rate()
            offline = tuple(self.offline_cameras())
            if not self._announced:
                self._announced = True
                print(f"Write rate measured from the run's clips: {average / 1e6:.2f} MB/s for the rig")
            # at an average of 0 (every camera offline) the drive never fills
            if save_free_bytes is not None and (average <= 0 or seconds_until_full(save_free_bytes, average) > CONSERVATIVE_BELOW_S):
                return WriteRates(True, average, conservative, "average", offline)
            return WriteRates(True, average, conservative, "conservative", offline)

    def _check_manifests(self) -> None:
        """Once per clip length: look for every listed clip that is not in the inventory yet
        and started more than a clip length plus CLIP_SETTLE_S ago."""
        now = self.now()
        if self._next_check is not None and now < self._next_check:
            return
        self._next_check = now + timedelta(seconds=self.config.time_slice)
        settled_before = now - timedelta(seconds=self.config.time_slice + CLIP_SETTLE_S)
        for name in self.names:
            manifest = temp_manifests_dir(self.config.temp_path) / manifest_filename(name)
            found_before = len(self.starts[name])
            for path, started in self._listed_clips(manifest):
                if path in self.found[name] or started > settled_before:
                    continue
                size = self._size(path, name)
                if size is not None:
                    self.found[name][path] = size
                    self.starts[name].append(started)
                    ended = started + timedelta(seconds=self.config.time_slice)
                    if self.recorded_until is None or ended > self.recorded_until:
                        self.recorded_until = ended
            if len(self.starts[name]) > found_before:
                self._account_time_away(name)

    def _account_time_away(self, name: str) -> None:
        """Recompute, from all of the camera's found clips in order of their start, the end of
        the newest and the time the camera was offline between them, so that a clip found late,
        from inside a gap, takes the gap back."""
        starts = self.starts[name]
        starts.sort()
        self.camera_recorded_until[name] = starts[-1] + timedelta(seconds=self.config.time_slice)
        # from the end of each clip to the start of the next
        gaps = [(after - before).total_seconds() - self.config.time_slice for before, after in zip(starts, starts[1:])]
        self.offline_s[name] = sum((gap for gap in gaps if gap > offline_after_s(self.config.time_slice)), 0.0)

    @staticmethod
    def _listed_clips(manifest: Path) -> list[tuple[str, datetime]]:
        """(path, clip start) of every row of the manifest, in order; [] if it cannot be read.
        A row whose start is not a date and time is left out."""
        clips: list[tuple[str, datetime]] = []
        try:
            with open(manifest, newline="") as f:
                for row in csv.DictReader(f):
                    path, start = row.get("path"), row.get("clip_start")
                    if not path or not start:
                        continue
                    try:
                        clips.append((path, datetime.fromisoformat(start)))
                    except ValueError:
                        continue
        except (OSError, csv.Error):
            return []
        return clips

    def _size(self, path: str, name: str) -> int | None:
        """The clip's size: on the save drive under its manifest path, else in the camera's
        temp folder; None if it is at neither place. The frame-time file beside the clip,
        where there is one, is counted with it: it travels with the clip and takes its share
        of the drive."""
        candidates = (
            Path(self.config.save_path) / path,
            Path(self.config.temp_path) / f"{self.config.study_label}_{name}" / Path(path).name,
        )
        for candidate in candidates:
            try:
                size = candidate.stat().st_size
            except OSError:
                continue
            try:
                size += candidate.with_name(frame_times_filename(candidate.name)).stat().st_size
            except OSError:
                pass
            return size
        return None


def percentile(values: list[int], p: int) -> int:
    """The p-th percentile of values by nearest rank: the smallest value at or above which p
    percent of them lie; 0 for no values."""
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


class StatusWriter:
    """Writes the status file for one run. write() is called from the launcher's poll loop
    while recording, from the shutdown wait loops, and at the milestones (state changes);
    it writes at most once per preview_interval unless forced, since every write counts
    the clips in temp. The save drive's transitions (gone, no longer accepting clips, back)
    are printed once each as they happen. close() ends all writing, so a poll still
    ticking cannot recreate the file after the cleanup has removed it."""

    def __init__(self, config: Config, run_id: str, started: datetime):
        self.config: Config = config
        self.run_id: str = run_id
        self.started: datetime = started
        self.path: Path = Path(config.temp_path) / STATUS_FILENAME
        self.write_rate: WriteRateEstimate = WriteRateEstimate(config, started)
        self.state: str = "running"
        self.message: str = ""
        # the file's `recording` key; the launcher clears it at the hard stop
        # for a nearly full temp drive
        self.recording: bool = True
        self._last_write: float = 0.0
        self._closed: bool = False
        # reentrant, as in WriteRateEstimate: the shutdown started by a signal
        # calls write() on the thread that may be inside it
        self._lock: threading.RLock = threading.RLock()
        self._save_found: bool = True  # launch checked the drive, so a run starts healthy
        self._save_accepting: bool = True
        self._write_failed: bool = False
        self._probe_time: float = float("-inf")
        self._probe_reason: str | None = None

    def write(self, cameras_alive: bool, state: str | None = None, message: str | None = None, force: bool = False) -> None:
        """Write the file if preview_interval has passed since the last write, or at once
        when forced (a milestone). A state or message given here is kept for later writes."""
        with self._lock:
            if self._closed:
                return
            if state is not None:
                self.state = state
            if message is not None:
                self.message = message
            now = time.monotonic()
            if not force and now - self._last_write < self.config.preview_interval:
                return
            self._last_write = now
            status = self.snapshot(cameras_alive)
            try:
                tmp = self.path.with_name(self.path.name + ".tmp")
                with open(tmp, "w") as f:
                    json.dump(status, f, indent=2)
                os.replace(tmp, self.path)
            except OSError as e:
                if not self._write_failed:
                    print(f"WARNING: could not write the status file {self.path}: {e.strerror or e}")
                self._write_failed = True
                return
            if self._write_failed:
                print(f"Status file written again: {self.path}")
            self._write_failed = False

    @property
    def rate(self) -> float | None:
        """The rig's write rate now, for every projection: measured from the run's clips once
        every camera has one, conservative once the save drive has less than a day left
        (WriteRateEstimate). None when that rate is 0, as with every camera offline: the
        launcher divides by the rate, and takes None to mean the assumed one."""
        rate = self.rates.rate
        return rate if rate > 0 else None

    @property
    def rates(self) -> WriteRates:
        """Both write rates now, and which of them the projections use."""
        try:
            save_free = shutil.disk_usage(self.config.save_path).free
        except OSError:
            save_free = None
        return self.write_rate.rates(save_free)

    def snapshot(self, cameras_alive: bool) -> dict[str, object]:
        """The file's content now, every field present."""
        rates = self.rates
        save = self._drive(self.config.save_path, rates)
        temp = self._drive(self.config.temp_path, rates)
        clips, largest, recent = self._clips_in_temp()
        if save["found"]:
            reason = self._probe()
            free = save["free_bytes"]
            # the largest clip in temp may still be growing, so never less than
            # one camera's share of the rig's rate over a clip length
            clip = max(largest, rates.rate / len(self.write_rate.names) * self.config.time_slice)
            accepting = reason is None and isinstance(free, int) and free >= clip * self._space_factor()
        else:
            accepting = False
        save["accepting_clips"] = accepting
        # beyond the open clips: the recently modified ones, one per camera at
        # most, since a clip just closed is recent too
        open_clips = min(recent, len(self.config.cameras)) if cameras_alive else 0
        temp["clips_waiting"] = clips - open_clips
        self._report_transitions(bool(save["found"]), accepting)
        return {
            "schema": SCHEMA,
            "written": format_time(datetime.now()),
            # false only from the hard stop for a nearly full temp drive on;
            # an operator's stop leaves it true and shows in run.state
            "recording": self.recording,
            "run": {
                "run_id": self.run_id,
                "started": format_time(self.started),
                "state": self.state,
                "message": self.message,
                "machine_name": self.config.machine_name or platform.node(),
            },
            "write_rate": {
                "measured": rates.measured,
                "average_bytes_per_s": rates.average,
                "conservative_bytes_per_s": rates.conservative,
                "in_use": rates.in_use,
                "offline_cameras": list(rates.offline_cameras),
            },
            "save_drive": save,
            "temp_drive": temp,
        }

    def _probe(self) -> str | None:
        """The write probe's last result, refreshed at most every PROBE_INTERVAL seconds, or at
        once after the drive was found missing: a probe is a file created and removed on the
        save drive, not something to do every second for a week."""
        now = time.monotonic()
        if now - self._probe_time >= PROBE_INTERVAL or not self._save_found:
            self._probe_reason = not_writable(self.config.save_path)
            self._probe_time = now
        return self._probe_reason

    def _drive(self, path: str, rates: WriteRates) -> dict[str, object]:
        """The drive's facts and its time until full at the rate in use and at each of the
        two rates, all from one reading of its free space. A rate of 0 (every camera offline,
        or for the conservative rate 90 percent of the clips empty files) has no projection:
        None."""

        def projection(free: int, rate: float) -> int | None:
            return round(seconds_until_full(free, rate)) if rate > 0 else None

        try:
            if not os.path.isdir(path):
                raise FileNotFoundError(path)
            usage = shutil.disk_usage(path)
        except OSError:
            return {
                "path": path,
                "found": False,
                "total_bytes": None,
                "used_bytes": None,
                "free_bytes": None,
                "seconds_until_full": None,
                "seconds_until_full_average": None,
                "seconds_until_full_conservative": None,
            }
        return {
            "path": path,
            "found": True,
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "seconds_until_full": projection(usage.free, rates.rate),
            "seconds_until_full_average": projection(usage.free, rates.average),
            "seconds_until_full_conservative": projection(usage.free, rates.conservative),
        }

    def _clips_in_temp(self) -> tuple[int, int, int]:
        """(number of clips in the per-camera folders, size of the largest, number
        modified within the last OPEN_CLIP_WINDOW_S seconds)."""
        count = largest = recent = 0
        modified_after = time.time() - OPEN_CLIP_WINDOW_S
        temp = Path(self.config.temp_path)
        skip = (temp_run_metadata_dir(self.config.temp_path), Path(stills_dir(self.config.temp_path)))
        try:
            for folder in temp.iterdir():
                if not folder.is_dir() or folder in skip:
                    continue
                for clip in folder.glob(f"*{VIDEO_EXT}"):
                    try:
                        info = clip.stat()
                    except OSError:
                        continue
                    count += 1
                    largest = max(largest, info.st_size)
                    recent += info.st_mtime >= modified_after
        except OSError:
            pass
        return count, largest, recent

    @staticmethod
    def _space_factor() -> int:
        from ratrixcam_server import TRANSFER_SPACE_FACTOR  # cv2-heavy module; imported where used

        return TRANSFER_SPACE_FACTOR

    def _report_transitions(self, found: bool, accepting: bool) -> None:
        """One terminal line when the save drive first goes missing, first stops accepting
        clips, and when it is back; nothing while a state persists."""
        if found != self._save_found:
            print(f"WARNING: save drive not found: {self.config.save_path}" if not found else f"Save drive back: {self.config.save_path}")
            if found:
                self._save_accepting = True  # a drive that is back starts as accepting: a read-only one then reports itself
        if found and accepting != self._save_accepting:  # a missing drive's "not accepting" goes without saying
            print("WARNING: save drive no longer accepting clips (not writable or short of space)" if not accepting else "Save drive accepting clips again")
        self._save_found, self._save_accepting = found, accepting

    def close(self) -> None:
        """No further writes, whoever calls."""
        with self._lock:
            self._closed = True

    def remove(self) -> None:
        """Delete the file, after close(), and a temporary name a failed write may have left."""
        for path in (self.path, self.path.with_name(self.path.name + ".tmp")):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                print(f"WARNING: could not remove the status file {path}: {e.strerror or e}")
