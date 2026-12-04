"""The camera inventory: the system's reports parsed and joined, the expected index, the
tested-model mark, the lines printed, and the entry point that prints them."""

import subprocess

import pytest

import ratrixcam_inventory
from ratrixcam_utils import (
    DEVICE_COUNT_TIMEOUT,
    INVENTORY_NOTE,
    CameraInventoryEntry,
    camera_inventory,
    inventory_lines,
    read_camera_inventory,
    report_blocks,
)

# Reports in the format system_profiler prints: one camera of each tested kind (two share
# every id but the USB name), a webcam, a hub, and a built-in camera that is not on USB.
USB = """USB:

    USB 3.1 Bus:

      Host Controller Driver: AppleT8132USBXHCI

        USB2 Hub:

          Product ID: 0x2822
          Vendor ID: 0x2109  (VIA Labs, Inc.)
          Location ID: 0x01100000 / 2

            USB 2.0 Camera:

              Product ID: 0x6369
              Vendor ID: 0x0c45  (Sonix Technology Co., Ltd.)
              Location ID: 0x01141000 / 5

            USB 2.0 Camera:

              Product ID: 0x6366
              Vendor ID: 0x0c45  (Sonix Technology Co., Ltd.)
              Serial Number: SN0001
              Location ID: 0x01142000 / 6

            USB Camera:

              Product ID: 0x6366
              Vendor ID: 0x0c45  (Sonix Technology Co., Ltd.)
              Serial Number: SN0001
              Location ID: 0x00141000 / 7

            C920 Pro Webcam:

              Product ID: 0x08e5
              Vendor ID: 0x046d  (Logitech Inc.)
              Location ID: 0x00143000 / 8
"""
CAMERAS = """Camera:

    FaceTime HD Camera:

      Model ID: FaceTime HD Camera
      Unique ID: 47B4B64B70674B9CAD2BAE273A71F4B5

    USB 2.0 Camera:

      Model ID: UVC Camera VendorID_3141 ProductID_25449
      Unique ID: 0x11410000c456369

    USB Camera:

      Model ID: UVC Camera VendorID_3141 ProductID_25446
      Unique ID: 0x1410000c456366

    USB 2.0 Camera:

      Model ID: UVC Camera VendorID_3141 ProductID_25446
      Unique ID: 0x11420000c456366

    C920 Pro Webcam:

      Model ID: UVC Camera VendorID_1133 ProductID_2277
      Unique ID: 0x143000046d08e5
"""


def by_location(entries: list[CameraInventoryEntry]) -> dict[int | None, CameraInventoryEntry]:
    return {e.location: e for e in entries}


def test_the_report_text_parses_into_blocks_of_their_indented_values():
    blocks = report_blocks(USB)
    values = dict(blocks)
    assert values["USB2 Hub"]["Product ID"] == "0x2822" and values["C920 Pro Webcam"]["Vendor ID"].startswith("0x046d")
    cameras = [v for heading, v in blocks if heading == "USB 2.0 Camera"]  # two blocks of that name: both kept, in order
    assert len(cameras) == 2 and "Serial Number" not in cameras[0] and cameras[1]["Serial Number"] == "SN0001"
    assert report_blocks("") == []


def test_every_camera_the_system_reports_is_listed_in_unique_id_order_with_its_usb_entry():
    entries = camera_inventory(USB, CAMERAS)
    assert len(entries) == 5
    ids = [e.unique_id for e in entries]
    assert ids == sorted(ids) and [e.expected_index for e in entries] == [0, 1, 2, 3, 4]
    at = by_location(entries)
    assert at[0x01141000].product == 0x6369 and at[0x01141000].vendor == 0x0C45 and at[0x01141000].serial == ""
    assert at[0x00143000].vendor == 0x046D and at[0x00143000].usb_name == "C920 Pro Webcam"
    assert at[0x01142000].serial == "SN0001"
    assert at[None].name == "FaceTime HD Camera" and at[None].usb_name == "" and at[None].vendor is None  # not on USB


def test_tested_models_are_marked_by_ids_and_usb_name_and_others_are_listed_unmarked():
    at = by_location(camera_inventory(USB, CAMERAS))
    assert "0x6369" in at[0x01141000].tested
    assert "'USB 2.0 Camera'" in at[0x01142000].tested and "'USB Camera'" in at[0x00141000].tested  # told apart by the USB name
    assert at[0x00143000].tested == "" and at[None].tested == ""  # the webcam and the built-in camera: listed, not marked
    assert camera_inventory("", CAMERAS)[1].tested == ""  # without the USB report there are no ids to match
    assert camera_inventory("", "") == []


def test_the_lines_carry_a_header_and_one_row_per_camera_with_the_tested_mark_and_nothing_else():
    lines = inventory_lines(camera_inventory(USB, CAMERAS))
    assert lines[0] == "Cameras the system reports: 5"
    assert lines[1].split() == ["index", "USB", "location", "vendor:product", "serial", "name"]
    rows = lines[2:]
    assert len(rows) == 5  # no note after the rows: the launch log stays short
    assert any("0x01141000" in r and "0x0c45:0x6369" in r and r.endswith("USB 2.0 Camera  tested") for r in rows)
    assert any("not USB" in r and "FaceTime HD Camera" in r and "tested" not in r for r in rows)
    assert any("C920 Pro Webcam" in r and "tested" not in r for r in rows)
    assert all(len(r) <= 100 for r in lines)
    assert "none; if cameras are plugged in" in inventory_lines([])[1]
    assert "expected, not guaranteed" in INVENTORY_NOTE and "once per rig" in INVENTORY_NOTE


def test_the_inventory_is_read_from_both_reports_and_is_none_only_without_the_camera_report(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    failing: set[str] = set()

    def answer(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert kwargs["timeout"] == DEVICE_COUNT_TIMEOUT
        if cmd[1] in failing:
            raise subprocess.TimeoutExpired(cmd, DEVICE_COUNT_TIMEOUT)
        return subprocess.CompletedProcess(cmd, 0, stdout=USB if cmd[1] == "SPUSBDataType" else CAMERAS, stderr="")

    monkeypatch.setattr(subprocess, "run", answer)
    entries = read_camera_inventory()
    assert entries is not None and len(entries) == 5 and by_location(entries)[0x01141000].product == 0x6369
    failing.add("SPUSBDataType")
    entries = read_camera_inventory()
    assert entries is not None and len(entries) == 5 and all(e.vendor is None for e in entries)  # listed without USB columns
    assert "WARNING: the system report SPUSBDataType did not answer" in capsys.readouterr().out
    failing.add("SPCameraDataType")
    assert read_camera_inventory() is None


def test_the_entry_point_prints_the_inventory_and_opens_no_camera(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(ratrixcam_inventory, "read_camera_inventory", lambda: camera_inventory(USB, CAMERAS))
    assert ratrixcam_inventory.main() == 0
    out = capsys.readouterr().out
    assert out.startswith("Cameras the system reports: 5") and out.rstrip().endswith(INVENTORY_NOTE)  # the note only here
    monkeypatch.setattr(ratrixcam_inventory, "read_camera_inventory", lambda: None)
    assert ratrixcam_inventory.main() == 1
