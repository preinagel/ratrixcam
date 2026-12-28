import math
import os
import re
import shutil
import subprocess
from typing import Annotated, ClassVar, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ratrixcam_naming import camera_name, still_path

Position = Literal["A", "B", "C", "D", "E", "F", "G", "H"]


class CameraConfig(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    subjID: str  # subject identifier without the prefix, e.g. "556"
    view: str  # camera view, e.g. "buddy"
    position: Position  # cell on the 2 x 4 display: A B | E F over C D | G H
    crf: int | None = None  # ffmpeg quality for this camera's clips; default_crf if omitted
    fps: int | None = None
    width: int | None = None
    height: int | None = None
    exposure: float | None = None  # read but unused on macOS (GitHub #51)


class Config(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    # Every run-level field but machine_name is required: the config editor writes them all, so
    # the copy in a run's metadata folder states everything the run did and videoproc reads it
    # without guessing. The per-camera overrides (CameraConfig) stay optional: absent means the
    # run's default.
    cameras: list[CameraConfig]
    machine_name: str | None = None  # a name for this camera computer, shown by the viewer; the hostname when absent
    study_label: str
    subject_prefix: str  # prefixed to every subjID to form the subject name, e.g. "rat"; "" for none
    default_crf: int  # ffmpeg quality for cameras that do not set their own crf
    default_fps: int
    default_width: int
    default_height: int
    default_cam_exposure: float  # read but unused on macOS (GitHub #51); still required in every config
    time_slice: int
    preview_interval: Annotated[int, Field(ge=1)]  # seconds between a camera's stills; the still-write check divides by it
    save_path: str  # final destination folder for video files
    temp_path: str  # temporary folder for video files while streaming


class PileUp(BaseModel):
    """A pile-up of pixels at one end of a 256-level histogram, found from the histogram
    alone by the calibration program's rule: at the top, where a camera's brightest output
    piles up when the picture clips (the level is the camera's ceiling in that picture); at
    the bottom, a black floor. found False means no pile-up of that shape in this picture,
    not that the camera cannot clip."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    found: bool
    level: int | None = None  # the peak level
    edge: int | None = None  # the band's inner edge; share counts every pixel at or beyond it
    share: float = 0.0
    ratio: float | None = None  # the band's share per level over the comparison window's; None when nothing lies in the window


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


class PictureStatistics(BaseModel):
    """What a camera's picture looked like during its calibration measurement, in the
    camera's own automatic mode, from frames sampled once a second, each with the frame that
    followed it (every second pixel in each direction, as the recorder receives them);
    Y = 0.299 R + 0.587 G + 0.114 B. Measurements only: nothing here judges the picture."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    frames: int  # frames sampled
    y_mean: float  # means over the sampled frames of each frame's Y mean, percentiles and maximum
    y_p1: float
    y_p50: float
    y_p99: float
    y_max: float
    noise: float | None  # std of the difference in Y between a sampled frame and the frame that followed it, over
    # root 2, median over the samples: adjacent frames, so mostly the sensor's noise (motion and scene detail still
    # add to it); None when no sample had a frame after it
    pixels: int  # pixels in a sampled frame (every second one in each direction)
    hist_y: list[int]  # pixels at each level 0-255 in a sampled frame, averaged over the samples and rounded; the share
    # of the picture at a level is the count over pixels
    hist_red: list[int]
    hist_green: list[int]
    hist_blue: list[int]
    top: PileUp  # in hist_y
    bottom: PileUp
    top_red: PileUp  # a colour channel can clip before Y does
    top_green: PileUp
    top_blue: PileUp


class CameraCalibration(BaseModel):
    """The frame rate one camera delivers when it streams alone, measured by the calibration
    program, with what identifies the camera and the mode the measurement holds for."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    index: int  # the camera's place in the config's list, counted from 0: the index the server opens
    name: str  # the camera name the config gave at calibration time, a check against the config in use
    position: Position
    # The camera on the port at calibration time, from the system's reports (the
    # entry of the camera inventory at this index). All None when the inventory
    # could not be read, had no such entry, or in files from before these were
    # recorded.
    unique_id: str | None = None  # the system's id of the camera on that port
    vendor: int | None = None  # USB vendor id
    product: int | None = None  # USB product id
    # The USB report's name: the only difference between some kinds of camera.
    usb_name: str | None = None
    requested_width: int  # the mode the calibration was made in; another mode needs its own
    requested_height: int
    requested_fps: int
    width: int  # the frame size the camera delivered
    height: int
    rate: float  # frames per second the camera delivers on its own: frames that arrived, less one, over the span
    uncertainty: float  # of rate: one frame over the span of the measurement
    frames: int  # frames the measurement counted
    seconds: float  # over this long
    gaps: int  # intervals of more than 2.5 typical ones during the measurement: holes of two or more frames
    picture: PictureStatistics | None = None  # the picture during the measurement; absent in files from before it was recorded

    def records_identity(self) -> bool:
        """Whether the entry says which camera was on the port when it was made: both
        USB ids are needed; a name alone (the USB report failed) is no identity."""
        return self.vendor is not None and self.product is not None


class Calibration(BaseModel):
    """A calibration file: the rate of each camera of a config, measured one camera at a time."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    version: int = 1
    calibrated: str  # when the measurements were made
    code_version: str
    config_file: str  # the config file's name at calibration time
    cameras: list[CameraCalibration]

    def for_camera(self, index: int, name: str, width: int, height: int, fps: int) -> CameraCalibration | None:
        """The entry for the camera at this index, if it was calibrated in this
        requested mode; otherwise None, and the camera counts as uncalibrated. `name`
        is accepted for the callers and not used: the entry is the port's, whatever
        the camera is called."""
        _ = name
        for entry in self.cameras:
            if (entry.index, entry.requested_width, entry.requested_height, entry.requested_fps) == (index, width, height, fps):
                return entry
        return None


CALIBRATION_SUFFIX = "_fps_calibration.json"  # the calibration file sits beside the config, named after it


def calibration_path(config_path: str) -> str:
    """Where the calibration of a config file is kept unless another path is given."""
    stem, _ = os.path.splitext(config_path)
    return stem + CALIBRATION_SUFFIX


def load_calibration(json_path: str) -> Calibration | None:
    """The calibration file as a Calibration, or None after ERROR lines when it cannot be read
    or fails the checks. Whether a run may go on without one is the caller's decision."""
    try:
        with open(json_path, "r") as f:
            json = f.read()
    except OSError as e:
        print(f"ERROR: cannot read the calibration file {json_path}: {e.strerror or e}")
        return None
    try:
        return Calibration.model_validate_json(json)
    except ValidationError as e:
        print(f"ERROR: the calibration file {json_path} fails its checks:")
        for error in e.errors():
            print(f"  {'.'.join(map(str, error.get('loc', ())))} : {error['msg']}")
        return None


def ensure_dir_exists(path: str) -> bool:
    # create the folder if it does not exist; True if it exists afterwards
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except PermissionError:
        print(
            "Error: Permission denied. Unable to create directory ",
            path,
        )
    except OSError as e:
        print(f"OS Error: {e}")
    except Exception as e:
        print(f"An unexpected error occurred: {e}")
    return False


# image shown for a camera that has no still yet or has gone offline
BLANK_IMAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blanks", "offline_status.png")


def temp_is_clear(temp_path: str) -> bool:
    """True if the temp folder does not exist or holds nothing but .DS_Store files. A run must
    start on a clear temp folder: leftovers of an earlier run would be mixed into this one."""
    if not os.path.isdir(temp_path):
        return True
    return all(name == ".DS_Store" for name in os.listdir(temp_path))


def not_writable(folder: str) -> str | None:
    """Create and remove a small uniquely named file in folder: None if that works, else the
    reason it did not. A folder can exist and still refuse writes (a drive mounted read-only,
    wrong ownership), which no presence check sees. A test file that cannot be removed
    afterwards is reported but does not count as a failure."""
    probe = os.path.join(folder, f"ratrixcam_write_test_{os.getpid()}.tmp")
    try:
        with open(probe, "w") as f:
            _ = f.write("ratrixcam write test\n")
    except OSError as e:
        return e.strerror or str(e)
    try:
        os.remove(probe)
    except OSError as e:
        print(f"WARNING: could not remove the write-test file {probe}: {e.strerror or e}")
    return None


def opens_as_video(path: str) -> bool:
    """Whether OpenCV can open the file and read a frame from it. A clip whose writer was
    never released (a camera killed mid-clip) has no index and fails here. Used by the
    shutdown cleanup and by the clip transfer."""
    import cv2  # heavy; imported where used

    capture = cv2.VideoCapture(path)
    try:
        return capture.isOpened() and capture.read()[0]
    finally:
        capture.release()


def flush_to_device(path: str) -> None:
    """Push a file's data, or a folder's entries, out of the OS write cache onto the drive, so
    that a drive pulled right afterwards still holds it. F_FULLFSYNC (macOS) also empties the
    drive's own cache; where it is unavailable or rejected, a plain fsync is used. Used by the
    clip transfer and by the shutdown cleanup."""
    import fcntl  # not on Windows; imported where used so that videoproc loads there

    fd = os.open(path, os.O_RDONLY)
    try:
        full_sync: int | None = getattr(fcntl, "F_FULLFSYNC", None)
        if full_sync is not None:
            try:
                _ = fcntl.fcntl(fd, full_sync)
                return
            except OSError:
                pass
        os.fsync(fd)
    finally:
        os.close(fd)


# Seconds the supervisor waits between launching one camera and the next. The camera servers
# use it to work out when the whole rig has started.
CAMERA_LAUNCH_PAUSE = 5

DEVICE_COUNT_TIMEOUT = 30  # seconds for system_profiler to answer; it has been seen to hang for days
USB_MODEL_PREFIX = "UVC Camera"  # how the Model ID of every USB video class camera begins; a built-in
                                 # or iPhone camera reports something else


def count_video_devices(non_usb: set[str]) -> int | None:
    """The number of cameras the system reports, of any make (every entry carries one
    "Unique ID" line), or None when it could not be counted because the query failed or
    timed out; either is said on the terminal. A query that times out is killed, so a hung
    one cannot stall the caller. OpenCV opens camera k as index k only while the system
    lists exactly the configured cameras, so the supervisor launches, and the calibration
    program measures, only when this count equals the config's. A camera that is not a USB
    camera (a built-in or an iPhone camera, by its Model ID) counts like any other and is
    opened as one of the streams, which is rarely intended, so a WARNING names it when it
    appears; `non_usb` holds the ones named on the previous call and is kept current here,
    so that the warning is printed once per change rather than on every pass, like the
    supervisor's count messages."""
    try:
        result = subprocess.run(
            ["system_profiler", "SPCameraDataType"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=DEVICE_COUNT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        print(f"WARNING: the camera count timed out after {DEVICE_COUNT_TIMEOUT} s; no camera is launched until it answers")
        return None
    except Exception as e:
        print(f"Error detecting video devices: {e}")
        return None
    count = 0
    name = "camera"  # the entry's heading, the line that precedes its Model ID
    present: set[str] = set()
    for line in result.stdout.splitlines():
        text = line.strip()
        if "Unique ID:" in text:
            count += 1
        elif text.startswith("Model ID:"):
            model = text.removeprefix("Model ID:").strip()
            if not model.startswith(USB_MODEL_PREFIX):
                present.add(f"{name} (Model ID: {model})")
        elif text.endswith(":") and line.startswith(" "):
            name = text[:-1]
    for camera in sorted(present - non_usb):
        print(f"WARNING: {camera} is not a USB camera; it counts as one of the camera streams and is opened as one unless disabled")
    non_usb.clear()
    non_usb.update(present)
    return count


# The camera inventory: what the system's own reports say about each camera, opening none.

# Camera models tested with ratrixcam, by USB vendor id, product id and USB name string (two
# share every id but the name). Information only: the inventory marks a matching camera as
# tested and nothing else depends on it; what is known about each model, and whether it suits
# a deployment, is in the documentation and GitHub #47.
TESTED_MODELS: dict[tuple[int, int, str], str] = {
    (0x0C45, 0x6369, "USB 2.0 Camera"): "Arducam OV2710 (Sonix), product 0x6369 'USB 2.0 Camera'",
    (0x0C45, 0x6366, "USB Camera"): "Arducam OV2710 (Sonix), product 0x6366 'USB Camera'",
    (0x0C45, 0x6366, "USB 2.0 Camera"): "Arducam OV2710 (Sonix), product 0x6366 'USB 2.0 Camera'",
}

UNIQUE_ID_PATTERN = re.compile(r"0x([0-9a-fA-F]+)([0-9a-fA-F]{4})([0-9a-fA-F]{4})")  # a USB camera's: location, vendor and product ids


class UsbDevice(NamedTuple):
    name: str
    vendor: int | None
    product: int
    serial: str


class CameraInventoryEntry(BaseModel):
    """One camera the system reports, with its USB entry when it has one."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    expected_index: int  # OpenCV's index for it, by the sort order of the Unique IDs (see inventory_lines)
    name: str  # the camera report's name for it
    model: str  # its Model ID there
    unique_id: str
    location: int | None  # its USB location id, carried by a USB camera's Unique ID; None for another kind of camera
    usb_name: str  # the USB report's name for it; "" without a USB entry
    vendor: int | None
    product: int | None
    serial: str
    tested: str  # the TESTED_MODELS description when its ids and USB name match one, else ""


def system_report(data_type: str) -> str | None:
    """The text of `system_profiler <data_type>`, which opens no camera; None after a line
    when it fails or does not answer within DEVICE_COUNT_TIMEOUT (it is killed then)."""
    try:
        result = subprocess.run(
            ["system_profiler", data_type], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=DEVICE_COUNT_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        print(f"WARNING: the system report {data_type} did not answer within {DEVICE_COUNT_TIMEOUT} s")
        return None
    except Exception as e:
        print(f"WARNING: the system report {data_type} could not be read: {e}")
        return None
    return result.stdout


def report_blocks(text: str) -> list[tuple[str, dict[str, str]]]:
    """A system report's text as (heading, {key: value}) blocks: each line ending in a colon
    opens a block, which holds the more deeply indented "key: value" lines that follow it
    (the first value when a key repeats)."""
    blocks: list[tuple[str, dict[str, str]]] = []
    current: dict[str, str] | None = None
    current_indent = -1
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        indent = len(line) - len(line.lstrip())
        if stripped.endswith(":"):
            current = {}
            current_indent = indent
            blocks.append((stripped[:-1], current))
        elif current is not None and indent > current_indent and ": " in stripped:
            key, value = stripped.split(": ", 1)
            _ = current.setdefault(key, value)
    return blocks


def _hex_value(text: str | None) -> int | None:
    match = re.match(r"\s*0x([0-9a-fA-F]+)", text or "")
    return int(match.group(1), 16) if match else None


def usb_devices(text: str) -> dict[int, UsbDevice]:
    """The USB report's devices that carry a product id, by location id."""
    devices: dict[int, UsbDevice] = {}
    for name, values in report_blocks(text):
        location, product = _hex_value(values.get("Location ID")), _hex_value(values.get("Product ID"))
        if location is None or product is None:
            continue
        devices[location] = UsbDevice(name, _hex_value(values.get("Vendor ID")), product, values.get("Serial Number", ""))
    return devices


def camera_inventory(usb_text: str, camera_text: str) -> list[CameraInventoryEntry]:
    """Every camera of the camera report (one block per "Unique ID" line, the entries
    count_video_devices counts), in the sort order of the Unique ID strings, which is the
    order OpenCV's backend was seen to number them in. A USB camera's Unique ID is its USB
    location id in hex followed by its vendor and product ids, four hex digits each, which
    joins it to its entry in the USB report (name, ids, serial number)."""
    usb = usb_devices(usb_text)
    found: list[tuple[str, str, str, int | None]] = []
    for name, values in report_blocks(camera_text):
        unique_id = values.get("Unique ID", "").strip()
        if not unique_id:
            continue
        model = values.get("Model ID", "")
        match = UNIQUE_ID_PATTERN.fullmatch(unique_id)
        location = int(match.group(1), 16) if match and model.startswith(USB_MODEL_PREFIX) else None
        found.append((unique_id, name, model, location))
    found.sort(key=lambda f: f[0])
    entries: list[CameraInventoryEntry] = []
    for index, (unique_id, name, model, location) in enumerate(found):
        device = usb.get(location) if location is not None else None
        tested = TESTED_MODELS.get((device.vendor, device.product, device.name), "") if device is not None and device.vendor is not None else ""
        entries.append(
            CameraInventoryEntry(
                expected_index=index,
                name=name,
                model=model,
                unique_id=unique_id,
                location=location,
                usb_name=device.name if device is not None else "",
                vendor=device.vendor if device is not None else None,
                product=device.product if device is not None else None,
                serial=device.serial if device is not None else "",
                tested=tested,
            )
        )
    return entries


def read_camera_inventory() -> list[CameraInventoryEntry] | None:
    """The inventory from the system's own reports, opening no camera; None when the camera
    report could not be read (a missing USB report only leaves the USB columns empty)."""
    camera_text = system_report("SPCameraDataType")
    if camera_text is None:
        return None
    return camera_inventory(system_report("SPUSBDataType") or "", camera_text)


def usb_ids_unread(camera: CameraInventoryEntry) -> bool:
    """A USB camera (one with a location id) whose vendor or product id is missing: the USB
    report could not be read or did not list it."""
    return camera.location is not None and (camera.vendor is None or camera.product is None)


def _camera_identity(usb_name: str | None, vendor: int | None, product: int | None) -> str:
    """A camera's USB name and ids for a message: 'USB Camera' (0x0c45:0x6366)."""
    ids = ":".join(f"0x{value:04x}" if value is not None else "-" for value in (vendor, product))
    return f"{usb_name!r} ({ids})" if usb_name else f"no USB name ({ids})"


def calibration_mismatches(
    calibration: Calibration, inventory: list[CameraInventoryEntry], n_cameras: int | None = None
) -> list[str]:
    """One message for each calibration entry whose recorded camera is not the one the
    inventory has at its index now, or whose index has no camera there; [] when all
    match. An entry that records no identity is not checked, nor is a port whose USB
    camera has no ids in the inventory (the USB report failed): the caller warns. With
    n_cameras, the number of cameras in the config, neither is an entry beyond them: the
    config no longer has that camera."""
    present = {camera.expected_index: camera for camera in inventory}
    messages: list[str] = []
    for entry in calibration.cameras:
        if not entry.records_identity():
            continue
        if n_cameras is not None and entry.index >= n_cameras:
            continue
        camera = present.get(entry.index)
        if camera is not None and usb_ids_unread(camera):
            continue
        if camera is not None and (camera.vendor, camera.product, camera.usb_name) == (entry.vendor, entry.product, entry.usb_name):
            continue
        now = _camera_identity(camera.usb_name, camera.vendor, camera.product) if camera is not None else "no camera"
        calibrated = _camera_identity(entry.usb_name, entry.vendor, entry.product)
        # both numberings: people count cameras from 1, the inventory's table
        # from 0
        messages.append(f"camera {entry.index + 1} (index {entry.index}): calibrated with {calibrated}, now {now}")
    return messages


INVENTORY_NOTE = (
    "The index is the sort order of the cameras' Unique IDs, which is how OpenCV numbered them on the rigs tested; "
    + "it is expected, not guaranteed: confirm it once per rig (cover one lens and see which index goes dark)."
)  # printed by the inventory program, not at launch


def inventory_lines(entries: list[CameraInventoryEntry]) -> list[str]:
    """The inventory as lines for the terminal: a header and one row per camera, each row
    the expected index, USB location, vendor and product ids, serial number, name and
    "tested" for a model in TESTED_MODELS. A camera of an unknown model is listed like any
    other. The note on the index (INVENTORY_NOTE) is left to the inventory program. A row
    stays within 100 characters so that it fits a terminal line of the usual width (the
    lab's choice)."""
    lines = [f"Cameras the system reports: {len(entries)}"]
    if not entries:
        return lines + ["  none; if cameras are plugged in, check the cables, the hub's power and the camera permission"]
    lines.append(f"  {'index':>5}  {'USB location':<12}  {'vendor:product':<15}  {'serial':<12}  name")
    for e in entries:
        location = f"0x{e.location:08x}" if e.location is not None else "not USB"
        ids = f"0x{e.vendor:04x}:0x{e.product:04x}" if e.vendor is not None and e.product is not None else "-"
        tested = "  tested" if e.tested else ""
        lines.append(f"  {e.expected_index:>5}  {location:<12}  {ids:<15}  {(e.serial or '-')[:12]:<12}  {e.usb_name or e.name}{tested}")
    return lines


# Assumed write rate of one camera, used to estimate how long a drive will last. A ballpark
# constant based on sample 640x480 30fps recordings. It could be replaced by a rate measured
# from the run's own clips.
ASSUMED_WRITE_RATE_PER_CAMERA = 1e9 / 60 / 8  # bytes per second


def write_rate(n_cameras: int) -> float:
    """The assumed write rate of a rig with this many cameras."""
    return ASSUMED_WRITE_RATE_PER_CAMERA * n_cameras


def seconds_until_full(free_bytes: int, rate: float) -> float:
    """Expected time until a drive with this much free space is full, at this write rate."""
    return free_bytes / rate


def stills_dir(temp_path: str) -> str:
    """Folder holding the most recent still from each camera, always inside the temp folder."""
    return os.path.join(temp_path, "status")


def place_offline_stills(config: Config):
    """Put the offline placeholder image in the stills folder under each camera's still name,
    so that a camera shows as offline until its first real still replaces it. The folder is
    empty at this point: launch refuses to start on a non-empty temp folder."""
    folder = stills_dir(config.temp_path)
    for camera in config.cameras:
        name = camera_name(config.subject_prefix, camera.subjID, camera.view)
        _ = shutil.copy(BLANK_IMAGE, still_path(folder, name))


def load_settings(json_path: str) -> Config | None:
    """The config file as a Config, or None after one ERROR line: the file cannot be read, or
    its content fails the checks."""
    try:
        with open(json_path, "r") as myfile:
            json = myfile.read()
    except OSError as e:
        print(f"ERROR: cannot read the config file {json_path}: {e.strerror or e}")
        return None
    try:
        config = Config.model_validate_json(json)
    except ValidationError as e:
        print(f"Error loading settings from {json_path}:")
        for error in e.errors():
            if "loc" in error:
                print(f"  {'.'.join(map(str, error['loc']))} : {error['msg']}")
            else:
                print(f"  {error['msg']}")
        return None
    return config
