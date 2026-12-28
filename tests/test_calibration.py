"""The frame-rate calibration: the file the calibration program writes, what the launcher
accepts from it, and the measurement of one camera on its own."""

import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from test_camera_measure import FakeCapture
from test_run_metadata import make_config

from ratrixcam_utils import (
    Calibration,
    CameraCalibration,
    CameraInventoryEntry,
    PileUp,
    calibration_mismatches,
    calibration_path,
    load_calibration,
    usb_ids_unread,
)

if TYPE_CHECKING:  # the real module for the checker; at run time the suite skips without OpenCV
    import ratrixcam_calibrate as calibrate
else:
    calibrate = pytest.importorskip("ratrixcam_calibrate")


@pytest.fixture(autouse=True)
def no_system_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    """The calibration program's main() reads the camera inventory: never the real one here."""
    monkeypatch.setattr("ratrixcam_calibrate.read_camera_inventory", lambda: None)


def an_entry(**changes: object) -> CameraCalibration:
    fields: dict[str, object] = dict(
        index=0, name="subj001_cam1", position="A", requested_width=640, requested_height=480, requested_fps=30,
        width=640, height=480, rate=29.603, uncertainty=0.004, frames=8882, seconds=300.1, gaps=0,
    )
    fields.update(changes)
    return CameraCalibration.model_validate(fields)

def test_the_calibration_file_round_trips_and_is_matched_by_index_and_mode(tmp_path: Path):
    calibration = Calibration(calibrated="2026-11-19 10:00:00", code_version="abc1234", config_file="cfg.json", cameras=[an_entry()])
    path = tmp_path / "cfg_fps_calibration.json"
    _ = path.write_text(calibration.model_dump_json(indent=2))
    loaded = load_calibration(str(path))
    assert loaded == calibration
    assert loaded is not None
    assert loaded.for_camera(0, "subj001_cam1", 640, 480, 30) == an_entry()
    assert loaded.for_camera(1, "subj001_cam1", 640, 480, 30) is None  # another index
    assert loaded.for_camera(0, "subj002_cam1", 640, 480, 30) == an_entry()  # another name: still the same camera
    assert loaded.for_camera(0, "subj001_cam1", 1920, 1080, 30) is None  # another mode needs its own calibration


def test_a_calibration_file_that_fails_its_checks_is_refused_with_the_reason(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = tmp_path / "bad.json"
    _ = path.write_text(json.dumps({"calibrated": "x", "code_version": "y", "config_file": "z", "cameras": [{"index": 0}]}))
    assert load_calibration(str(path)) is None
    out = capsys.readouterr().out
    assert "ERROR: the calibration file" in out and "cameras.0.name" in out
    assert load_calibration(str(tmp_path / "missing.json")) is None
    assert "ERROR: cannot read the calibration file" in capsys.readouterr().out


def test_the_calibration_sits_beside_the_config_named_after_it():
    assert calibration_path("/some/where/camera_config.json") == "/some/where/camera_config_fps_calibration.json"


class OpenableFakeCapture(FakeCapture):
    """The fake with what the calibration program also calls: set(), isOpened(), release()."""

    def __init__(self, opened: bool = True, **kwargs: object):
        super().__init__(**kwargs)  # pyright: ignore[reportArgumentType]
        self.opened: bool = opened
        self.released: bool = False

    def set(self, _prop: int, _value: float) -> bool:
        return True

    def isOpened(self) -> bool:
        return self.opened

    def release(self) -> None:
        self.released = True


def test_a_camera_is_measured_on_its_own_and_its_entry_names_the_mode_requested(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config, _ = make_config(tmp_path)
    opened: list[int] = []

    def fake_capture(index: int) -> OpenableFakeCapture:
        opened.append(index)
        return OpenableFakeCapture(fps=50, width=64, height=48, reported=(50.0, 64, 48))

    monkeypatch.setattr("ratrixcam_calibrate.cv2.VideoCapture", fake_capture)
    entry = calibrate.calibrate_camera(config, 0, discard=0.2, measure=0.6)
    assert opened == [0] and entry is not None
    assert (entry.index, entry.name, entry.position) == (0, "subj001_cam1", "A")
    assert (entry.requested_width, entry.requested_height, entry.requested_fps) == (640, 480, 30)
    assert (entry.width, entry.height) == (64, 48) and 48 < entry.rate < 52
    assert 1.2 < entry.uncertainty < 2.2  # one frame over a span of about 0.6 s
    assert entry.frames >= 20 and 0.5 < entry.seconds < 2 and entry.gaps == 0
    out = capsys.readouterr().out
    assert "settling for 0 s" in out and "measuring for 1 s" in out
    assert "WARNING: camera subj001_cam1 delivers 64x48, not the 640x480 requested" in out


def test_a_camera_that_does_not_open_is_left_out_and_the_file_still_written(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config, config_path = make_config(tmp_path)
    monkeypatch.setattr("ratrixcam_calibrate.cv2.VideoCapture", lambda index: OpenableFakeCapture(opened=False, fps=50, width=64, height=48))
    calibration = calibrate.calibrate(config, str(config_path), discard=0.1, measure=0.1, retry_pause=0)
    assert calibration.cameras == [] and calibration.config_file == "camera_config_in_use.json"
    out = capsys.readouterr().out
    assert "WARNING: camera subj001_cam1 did not open at index 0 (attempt 3 of 3)" in out
    assert "WARNING: camera subj001_cam1 left out of the calibration after 3 attempt(s)" in out
    assert Calibration.model_validate_json(calibration.model_dump_json()) == calibration  # what main() writes loads back


def test_a_camera_that_delivers_nothing_in_one_session_is_tried_again_and_measured_in_the_next(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config, _ = make_config(tmp_path)
    captures: list[OpenableFakeCapture] = []

    def fake_capture(_index: int) -> OpenableFakeCapture:
        # the first session opens and delivers nothing (the start-up fault of GitHub #47); the next delivers
        captures.append(OpenableFakeCapture(fps=50, width=64, height=48, frames=0 if not captures else None))
        return captures[-1]

    monkeypatch.setattr("ratrixcam_calibrate.cv2.VideoCapture", fake_capture)
    entry = calibrate.calibrate_camera(config, 0, discard=0.1, measure=0.3, retry_pause=0, first_frame_wait=0.2, give_up_after=0.3)
    assert entry is not None and entry.frames >= 10 and len(captures) == 2 and all(c.released for c in captures)
    out = capsys.readouterr().out
    assert "WARNING: camera subj001_cam1 delivered no frame while settling (no first frame in 0 s, or none for 0 s after that) (attempt 1 of 3)" in out
    assert "trying again in 0 s" in out and "left out" not in out
    # the measurement's frames fed the picture statistics (one sample a second: a single frame here) and they went into the entry
    assert entry.picture is not None and entry.picture.frames >= 1 and entry.picture.noise is not None  # the sample and its neighbour
    assert "  picture: Y mean" in out and "frame(s) sampled" in out
    calibration = Calibration(calibrated="2026-12-02 10:00:00", code_version="abc1234", config_file="cfg.json", cameras=[entry])
    text = calibrate.calibration_json(calibration)
    assert Calibration.model_validate_json(text) == calibration  # the file round-trips with the picture in it
    hist_lines = [line for line in text.splitlines() if '"hist_' in line]
    assert len(hist_lines) == 4 and all(line.rstrip(",").endswith("]") and line.count(",") >= 255 for line in hist_lines)  # one line each
    assert text.count("\n") < 80  # the rest stays indented, a field per line
    # (an older file without a picture still loads: the round-trip test at the top uses an entry without one)


def shares(levels_shares: list[tuple[int, float]]) -> list[float]:
    """A histogram from (level, weight) pairs, normalised to shares."""
    h = [0.0] * 256
    for level, share in levels_shares:
        h[level] += share
    total = sum(h)
    return [v / total for v in h]


SMOOTH = [(level, 1.0) for level in range(40, 200)]


def test_the_pile_up_rule_on_synthetic_histograms():
    """A pile-up is a spike of pixels at one end of a picture's histogram (clipping at the
    camera's ceiling or floor); the calibration records it because clipped pictures lose
    detail. The rule, its parameters and how they were checked are explained in the comment
    block above pile_up in ratrixcam_calibrate.py."""
    pile_244 = SMOOTH + [(243, 1.0), (244, 25.0), (245, 12.0)] + [(level, 0.01) for level in range(247, 256)]
    top = calibrate.pile_up(shares(pile_244), "top")
    assert top.found and top.level == 244 and top.edge == 243 and top.ratio is None  # found despite stray pixels above it; nothing in the window
    pile_255 = SMOOTH + [(254, 8.0), (255, 30.0)]
    top = calibrate.pile_up(shares(pile_255), "top")
    assert top.found and top.level == 255
    against_a_baseline = [(level, 1.0) for level in range(40, 251)] + [(255, 30.0)]  # the window just below the band holds pixels
    top = calibrate.pile_up(shares(against_a_baseline), "top")
    assert top.found and top.level == 255 and top.ratio is not None and 16 < top.ratio < 18  # 30 over two levels against 8 pixels in a 9-level window
    assert not calibrate.pile_up(shares(SMOOTH), "top").found and not calibrate.pile_up(shares(SMOOTH), "bottom").found
    floor = [(0, 50.0), (1, 10.0)] + [(level, 1.0) for level in range(10, 120)]
    bottom = calibrate.pile_up(shares(floor), "bottom")
    assert bottom.found and bottom.level == 0 and bottom.share > 0.3
    almost_all_clipped = [(255, 95.0), (254, 4.0)] + [(level, 0.02) for level in range(150, 254)]  # a bright tail, no dark pixels
    assert not calibrate.pile_up(shares(almost_all_clipped), "bottom").found
    mid_range_patch = SMOOTH + [(150, 60.0)]  # a uniform patch mid-range is not a pile-up: too far from either end
    assert not calibrate.pile_up(shares(mid_range_patch), "top").found and not calibrate.pile_up(shares(mid_range_patch), "bottom").found
    alone = calibrate.pile_up(shares([(255, 1.0)]), "top")
    assert alone.found and alone.ratio is None  # nothing at all in the comparison window
    assert calibrate.pile_up([0.0] * 256, "top") == PileUp(found=False)


def test_the_picture_statistics_on_synthetic_frames():
    import numpy as np
    import numpy.typing as npt

    rng = np.random.default_rng(0)
    stats = calibrate.PictureStats(every=0)  # sample at every call: frames 1, 3 and 5 are samples, 2, 4 and 6 their neighbours
    for _ in range(6):
        frame: npt.NDArray[np.uint8] = np.full((480, 640, 3), 100, dtype=np.uint8)
        frame[:, :64] = 255  # a tenth of the picture clipped
        frame[:, 64:128] = 0  # a tenth black
        frame[:, 128:] = 100 + rng.integers(0, 3, (480, 512, 3), dtype=np.uint8)  # the rest grey with a little noise
        stats.add(frame)
    stats.add(np.zeros((480, 640), dtype=np.uint8))  # a frame without three channels is skipped
    picture = stats.result()
    assert picture is not None and picture.frames == 3 and len(stats.noises) == 3
    assert picture.pixels == 240 * 320  # every second pixel in each direction
    for hist in (picture.hist_y, picture.hist_red, picture.hist_green, picture.hist_blue):  # counts per level in a sampled frame
        assert len(hist) == 256 and abs(sum(hist) - picture.pixels) <= 128 and all(isinstance(v, int) for v in hist)
    assert 0.09 < picture.hist_y[255] / picture.pixels < 0.11 and 0.09 < picture.hist_y[0] / picture.pixels < 0.11
    assert picture.top.found and picture.top.level == 255 and 9 < picture.top.share * 100 < 11
    assert picture.bottom.found and picture.bottom.level == 0 and 9 < picture.bottom.share * 100 < 11
    assert picture.top_red.found and picture.top_green.found and picture.top_blue.found
    assert picture.noise is not None and picture.noise < 2
    assert picture.y_p1 == 0 and 98 < picture.y_p50 < 104 and picture.y_max == 255 and 100 < picture.y_mean < 130  # a tenth black: p1 is 0
    assert calibrate.PictureStats().result() is None
    # at the default cadence, frames in quick succession give one sample and one neighbour
    paced = calibrate.PictureStats()
    for _ in range(4):
        paced.add(np.full((48, 64, 3), 100, dtype=np.uint8))
    picture = paced.result()
    assert picture is not None and picture.frames == 1 and picture.noise == 0.0
    # a sample whose neighbour never came (the measurement ended) leaves the noise unknown
    lone = calibrate.PictureStats()
    lone.add(np.full((48, 64, 3), 100, dtype=np.uint8))
    picture = lone.result()
    assert picture is not None and picture.frames == 1 and picture.noise is None


def test_a_camera_that_stops_delivering_is_abandoned_without_waiting_out_the_measurement(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config, _ = make_config(tmp_path)
    # a dozen frames, then silence: the 5-s measurement must not run to its end
    monkeypatch.setattr("ratrixcam_calibrate.cv2.VideoCapture", lambda index: OpenableFakeCapture(fps=50, width=64, height=48, frames=12))
    started = time.monotonic()
    entry = calibrate.calibrate_camera(config, 0, discard=0.1, measure=5.0, attempts=1, retry_pause=0, first_frame_wait=0.2, give_up_after=0.3)
    assert entry is None and time.monotonic() - started < 2.5
    out = capsys.readouterr().out
    assert "WARNING: camera subj001_cam1 stopped delivering during the measurement (no first frame in 0 s, or none for 0 s after that) (attempt 1 of 1)" in out
    assert "left out of the calibration after 1 attempt(s)" in out


def test_the_program_stops_before_opening_any_camera_unless_the_count_matches_the_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    _, config_path = make_config(tmp_path)  # one camera configured
    opened: list[int] = []
    monkeypatch.setattr("ratrixcam_calibrate.cv2.VideoCapture", lambda index: opened.append(index) or OpenableFakeCapture(opened=False, fps=50, width=64, height=48))
    monkeypatch.setattr("sys.argv", ["ratrixcam_calibrate.py", "-c", str(config_path), "--discard", "0.1", "--measure", "0.1"])
    monkeypatch.setattr("ratrixcam_calibrate.RETRY_PAUSE", 0)
    monkeypatch.setattr("ratrixcam_calibrate.count_video_devices", lambda _non_usb: 2)
    assert calibrate.main() == 1
    assert "ERROR: 2 camera(s) counted, 1 configured" in capsys.readouterr().out
    monkeypatch.setattr("ratrixcam_calibrate.count_video_devices", lambda _non_usb: None)
    assert calibrate.main() == 1
    assert "ERROR: the cameras could not be counted" in capsys.readouterr().out
    assert opened == [] and not calibration_path(str(config_path)) in os.listdir(tmp_path)
    monkeypatch.setattr("ratrixcam_calibrate.count_video_devices", lambda _non_usb: 1)
    assert calibrate.main() == 0
    out = capsys.readouterr().out
    assert opened == [0, 0, 0] and "A minute should have passed since the camera program was stopped" in out  # three attempts at the camera that does not open
    assert Path(calibration_path(str(config_path))).exists()


def on_port(index: int, usb_name: str = "USB 2.0 Camera", product: int = 0x6366) -> CameraInventoryEntry:
    """The inventory's entry for a camera at this index."""
    location = 0x01141000 + index * 0x1000
    return CameraInventoryEntry(
        expected_index=index, name=usb_name, model="UVC Camera", unique_id=f"0x{location:x}0c45{product:04x}",
        location=location, usb_name=usb_name, vendor=0x0C45, product=product, serial="", tested="",
    )


def calibrated_with(*cameras: CameraInventoryEntry) -> Calibration:
    """A calibration made with these cameras on their ports."""
    entries = [
        an_entry(index=c.expected_index, unique_id=c.unique_id, vendor=c.vendor, product=c.product, usb_name=c.usb_name)
        for c in cameras
    ]
    return Calibration(calibrated="2026-12-27 10:00:00", code_version="abc1234", config_file="cfg.json", cameras=entries)


def test_the_camera_on_the_port_round_trips_and_a_file_without_it_still_loads(tmp_path: Path):
    calibration = calibrated_with(on_port(0))
    path = tmp_path / "cfg_fps_calibration.json"
    _ = path.write_text(calibrate.calibration_json(calibration))
    assert load_calibration(str(path)) == calibration
    old = an_entry().model_dump(exclude={"unique_id", "vendor", "product", "usb_name"})
    _ = path.write_text(json.dumps({"calibrated": "x", "code_version": "y", "config_file": "z", "cameras": [old]}))
    loaded = load_calibration(str(path))
    assert loaded is not None
    entry = loaded.cameras[0]
    assert (entry.unique_id, entry.vendor, entry.product, entry.usb_name) == (None, None, None, None)
    assert not entry.records_identity() and calibration.cameras[0].records_identity()


def test_each_entry_records_the_camera_the_inventory_has_at_its_index(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config, config_path = make_config(tmp_path)
    config.cameras.append(config.cameras[0].model_copy(update={"view": "cam2", "position": "B"}))
    monkeypatch.setattr("ratrixcam_calibrate.cv2.VideoCapture", lambda index: OpenableFakeCapture(fps=50, width=64, height=48))

    def identities(inventory: list[CameraInventoryEntry] | None) -> list[tuple[str | None, int | None, int | None, str | None]]:
        calibration = calibrate.calibrate(config, str(config_path), discard=0.1, measure=0.2, retry_pause=0, inventory=inventory)
        assert [e.index for e in calibration.cameras] == [0, 1]
        return [(e.unique_id, e.vendor, e.product, e.usb_name) for e in calibration.cameras]

    first, second = on_port(0), on_port(1, usb_name="USB Camera", product=0x6369)
    nothing = (None, None, None, None)
    recorded = [(c.unique_id, c.vendor, c.product, c.usb_name) for c in (first, second)]
    assert identities([second, first]) == recorded  # by expected index, not by place in the list
    assert "camera inventory" not in capsys.readouterr().out
    assert identities([first]) == [recorded[0], nothing]
    assert capsys.readouterr().out.count("WARNING: the camera inventory has no entry for index 1: ") == 1
    # a camera the USB report did not list counts as no entry: no identity is recorded
    assert identities([first, second.model_copy(update={"vendor": None, "product": None, "usb_name": ""})]) == [recorded[0], nothing]
    assert capsys.readouterr().out.count("WARNING: the camera inventory has no entry for index 1: ") == 1
    assert identities(None) == [nothing, nothing]
    assert capsys.readouterr().out.count("WARNING: the camera inventory could not be read: ") == 1  # once, for two cameras


def test_a_camera_that_is_not_the_one_calibrated_on_its_port_is_named():
    calibration = calibrated_with(on_port(0), on_port(1))
    assert calibration_mismatches(calibration, [on_port(0), on_port(1)]) == []
    # the two kinds that share vendor and product ids: only the USB name differs
    assert calibration_mismatches(calibration, [on_port(0), on_port(1, usb_name="USB Camera")]) == [
        "camera 2 (index 1): calibrated with 'USB 2.0 Camera' (0x0c45:0x6366), now 'USB Camera' (0x0c45:0x6366)"
    ]
    assert calibration_mismatches(calibration, [on_port(0, product=0x6369), on_port(1)]) == [
        "camera 1 (index 0): calibrated with 'USB 2.0 Camera' (0x0c45:0x6366), now 'USB 2.0 Camera' (0x0c45:0x6369)"
    ]
    assert calibration_mismatches(calibration, [on_port(0)]) == [
        "camera 2 (index 1): calibrated with 'USB 2.0 Camera' (0x0c45:0x6366), now no camera"
    ]
    without_identity = Calibration(calibrated="x", code_version="y", config_file="z", cameras=[an_entry(), an_entry(index=1)])
    assert calibration_mismatches(without_identity, [on_port(0)]) == []
    # the USB report failed now: a USB camera without ids is not a mismatch (the launcher warns)
    usb_unread = on_port(1).model_copy(update={"vendor": None, "product": None, "usb_name": ""})
    assert calibration_mismatches(calibration, [on_port(0), usb_unread]) == []
    # and one calibrated while the USB report failed records no identity
    assert not an_entry(usb_name="", unique_id="0x011420000c456366").records_identity()


def built_in(index: int) -> CameraInventoryEntry:
    """The inventory's entry for a built-in camera at this index: no USB location, no ids."""
    return on_port(index).model_copy(
        update={"location": None, "vendor": None, "product": None, "usb_name": "", "name": "FaceTime HD Camera", "unique_id": "F00D"}
    )


@pytest.mark.parametrize(
    ("changes", "unread"),
    [
        ({}, False),
        ({"vendor": None}, True),
        ({"product": None}, True),
        ({"usb_name": ""}, False),  # both ids are there: the name does not count
        ({"vendor": None, "product": None, "location": None}, False),  # not a USB camera
    ],
)
def test_ids_are_unread_only_for_a_usb_camera_that_lacks_one(changes: dict[str, object], unread: bool):
    assert usb_ids_unread(on_port(0).model_copy(update=changes)) is unread


def test_one_id_alone_is_no_identity():
    assert not an_entry(vendor=0x0C45).records_identity()
    assert not an_entry(product=0x6366).records_identity()
    assert an_entry(vendor=0, product=0).records_identity()  # an id of 0 is an id


def test_a_built_in_camera_at_a_calibrated_index_is_a_mismatch():
    """It has no ids because it is no USB camera, not because the USB report failed."""
    assert calibration_mismatches(calibrated_with(on_port(0)), [built_in(0), on_port(1)]) == [
        "camera 1 (index 0): calibrated with 'USB 2.0 Camera' (0x0c45:0x6366), now no USB name (-:-)"
    ]


def test_two_cameras_of_one_kind_that_changed_places_are_not_noticed():
    """Undetectable by design: the check compares kinds (ids and USB name), and a Unique ID is
    the port's location and the kind's ids, so it stays with the port. Only the serial
    numbers move with the cameras, and a calibration does not record them."""
    first, second = on_port(0).model_copy(update={"serial": "A"}), on_port(1).model_copy(update={"serial": "B"})
    swapped = [first.model_copy(update={"serial": "B"}), second.model_copy(update={"serial": "A"})]
    assert calibration_mismatches(calibrated_with(first, second), swapped) == []


def test_two_cameras_of_different_kinds_that_changed_places_are_both_named():
    calibration = calibrated_with(on_port(0), on_port(1, product=0x6369))
    messages = calibration_mismatches(calibration, [on_port(0, product=0x6369), on_port(1)])
    assert [m.split(":")[0] for m in messages] == ["camera 1 (index 0)", "camera 2 (index 1)"]


def test_only_the_indices_of_the_calibration_are_compared():
    calibration = calibrated_with(on_port(1))
    assert calibration_mismatches(calibration, [on_port(0, product=0x6369), on_port(1), on_port(2, product=0x6369)]) == []
    assert calibration_mismatches(calibration, []) == [
        "camera 2 (index 1): calibrated with 'USB 2.0 Camera' (0x0c45:0x6366), now no camera"
    ]


@pytest.mark.parametrize(
    ("calibrated", "inventory", "goes_on", "said"),
    [
        ([on_port(0)], [on_port(0)], True, ""),
        ([on_port(0)], [on_port(0, product=0x6369)], False, "ERROR: camera 1 (index 0): calibrated with"),
        # an empty inventory is a camera report that failed, not a rig without cameras
        ([on_port(0)], [], True, "WARNING: the camera inventory could not be read"),
        ([on_port(0)], None, True, "WARNING: the camera inventory could not be read"),
        # one camera without ids: the USB report cannot be trusted for the
        # others either, so the mismatch at index 0 is not reported
        (
            [on_port(0)], [on_port(0, product=0x6369), on_port(1).model_copy(update={"vendor": None})], True,
            "WARNING: the USB report could not be read",
        ),
        ([built_in(0)], [on_port(0)], True, "WARNING: the calibration file records no camera identities"),
    ],
)
def test_the_launcher_refuses_only_a_camera_known_to_be_another(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    calibrated: list[CameraInventoryEntry], inventory: list[CameraInventoryEntry] | None, goes_on: bool, said: str,
):
    pytest.importorskip("ratrixcam_IO")  # needs Tk
    import ratrixcam_IO

    monkeypatch.setattr(ratrixcam_IO, "read_camera_inventory", lambda: inventory)
    assert ratrixcam_IO.calibration_cameras_present(calibrated_with(*calibrated)) is goes_on
    out = capsys.readouterr().out
    assert said in out if said else out == ""
    assert ("recalibrate (ratrixcam_calibrate.py) or restore the camera, then launch again" in out) is not goes_on


def test_an_entry_beyond_the_config_s_cameras_is_not_checked(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """The config lost its second camera since the calibration."""
    pytest.importorskip("ratrixcam_IO")  # needs Tk
    import ratrixcam_IO

    calibration = calibrated_with(on_port(0), on_port(1))
    assert calibration_mismatches(calibration, [on_port(0)], n_cameras=1) == []
    assert len(calibration_mismatches(calibration, [on_port(0)], n_cameras=2)) == 1
    monkeypatch.setattr(ratrixcam_IO, "read_camera_inventory", lambda: [on_port(0)])
    assert ratrixcam_IO.calibration_cameras_present(calibration, 1) is True
    assert capsys.readouterr().out == ""


def test_an_empty_inventory_is_a_warning_and_no_refusal(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    pytest.importorskip("ratrixcam_IO")  # needs Tk
    import ratrixcam_IO

    monkeypatch.setattr(ratrixcam_IO, "read_camera_inventory", lambda: [])
    assert ratrixcam_IO.calibration_cameras_present(calibrated_with(on_port(0)), 1) is True
    out = capsys.readouterr().out
    assert "WARNING: the camera inventory could not be read" in out and "ERROR" not in out


def test_the_launcher_keeps_the_calibration_with_the_config_copy(tmp_path: Path):
    from ratrixcam_run_metadata import RunMetadata

    config, config_path = make_config(tmp_path)
    calibration_file = tmp_path / "camera_config_in_use_fps_calibration.json"
    _ = calibration_file.write_text("{}")
    run = RunMetadata(config, config_path, calibration_path=calibration_file)
    run.record_start()
    for folder in (run.temp_run_dir, run.run_dir):
        assert (folder / calibration_file.name).read_text() == "{}"
        assert (folder / os.path.basename(config_path)).exists()
