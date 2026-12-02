#!/usr/bin/env python3
"""Offline test of uvc/rig_check.py. It cannot reach a camera: the system reports are
synthetic text in the format system_profiler prints, and a fake `cv2` module (installed in
sys.modules before rig_check imports cv2) returns synthetic frames.

    uvc/.venv/bin/python -I uvc/offline_tests/test_rig_check.py
"""

import io
import os
import sys
import types
from contextlib import redirect_stdout

try:
    import numpy as np
except ImportError:  # numpy lives in the base interpreter's site-packages
    sys.path.append(os.path.join(sys.base_prefix, "lib", f"python{sys.version_info.major}.{sys.version_info.minor}",
                                 "site-packages"))
    import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# Synthetic reports: one camera of each kind (B and C share every id but the name), a
# Logitech webcam, a hub, and a built-in camera that is not on USB.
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
CAMS = """Camera:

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


class FakeCapture:
    opened, released = [], []

    def __init__(self, index):
        self.index = index
        FakeCapture.opened.append(index)
        self.rng = np.random.default_rng(index)

    def isOpened(self):
        return self.index != 4  # index 4 "fails to open"

    def set(self, *_):
        return True

    def read(self):
        import time
        time.sleep(1 / 30.0)
        frame = np.full((480, 640, 3), 100, dtype=np.uint8)
        frame[:, :64] = 255  # 10% of the picture clipped
        frame[:, 64:128] = 0  # 10% black
        frame += (self.rng.integers(0, 3, frame.shape, dtype=np.uint8) * (frame == 100))
        return True, frame

    def release(self):
        FakeCapture.released.append(self.index)


cv2 = types.ModuleType("cv2")
cv2.VideoCapture = FakeCapture
cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT, cv2.CAP_PROP_FPS = 3, 4, 5
sys.modules["cv2"] = cv2
import rig_check as rc  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not cond:
        failures.append(name)


# 1. inventory
cams = rc.inventory(USB, CAMS)
by_loc = {c["location"]: c for c in cams}
check("every macOS camera listed", len(cams) == 5, len(cams))
check("USB ids joined by location", by_loc[0x01141000]["product"] == 0x6369 and by_loc[0x00143000]["vendor"] == 0x046D)
check("tested model annotated (A-type)", "validated" in by_loc[0x01141000]["tested_model"])
check("tested models told apart by name string",
      "not recommended" in by_loc[0x01142000]["tested_model"] and "validated" in by_loc[0x00141000]["tested_model"])
check("untested webcam: no annotation", by_loc[0x00143000]["tested_model"] == "")
order = [c["unique_id"] for c in cams]
check("expected index = Unique ID sort order", order == sorted(order) and cams[0]["expected_index"] == 0, order)
check("built-in camera has no USB location", any(c["location"] is None and c["name"].startswith("FaceTime") for c in cams))
out = io.StringIO()
with redirect_stdout(out):
    rc.print_inventory(cams)
check("inventory prints tested-model notes", "Models tested with ratrixcam" in out.getvalue())
check("empty reports do not crash", rc.inventory("", "") == [])


# 2. pile-up rule, on synthetic histograms (shares per level)
def hist_from(levels_shares):
    h = [0.0] * 256
    for lv, sh in levels_shares:
        h[lv] += sh
    t = sum(h)
    return [v / t for v in h]


smooth = [(lv, 1.0) for lv in range(40, 200)]
pile_244 = smooth + [(243, 1.0), (244, 25.0), (245, 12.0)] + [(lv, 0.01) for lv in range(247, 256)]  # A/B-like
pile_255 = smooth + [(254, 8.0), (255, 30.0)]                                                          # C-like
t = rc.pile_up(hist_from(pile_244), "top")
check("pile-up at 244 found despite stray pixels above it", t["found"] and t["level"] == 244, t)
t = rc.pile_up(hist_from(pile_255), "top")
check("pile-up at 255 found", t["found"] and t["level"] == 255, t)
check("smooth picture: no top pile-up", not rc.pile_up(hist_from(smooth), "top")["found"])
check("smooth picture: no bottom pile-up", not rc.pile_up(hist_from(smooth), "bottom")["found"])
floor = [(0, 50.0), (1, 10.0)] + [(lv, 1.0) for lv in range(10, 120)]
b = rc.pile_up(hist_from(floor), "bottom")
check("black floor found at 0", b["found"] and b["level"] == 0, b)
allclip = [(255, 95.0), (254, 4.0)] + [(lv, 0.02) for lv in range(150, 254)]  # bright tail, no dark pixels
check("almost all clipped: no false bottom pile-up", not rc.pile_up(hist_from(allclip), "bottom")["found"])
check("empty-window ratio is JSON-safe", rc.pile_up(hist_from([(255, 1.0)]), "top")["ratio"] is None)

# 3. image check on the fake camera
r = rc.measure(cv2, 0, 640, 480, 30, warmup=0.2, seconds=1.0)
check("frames counted, fps near 30", r["frames"] > 20 and 20 < r["fps"] < 35, (r["frames"], r["fps"]))
check("histogram sums to 1", abs(sum(r["hist_y"]) - 1) < 1e-6 and len(r["hist_y"]) == 256)
check("clipped band found at 255, ~10%", r["top_y"]["found"] and r["top_y"]["level"] == 255
      and 9 < r["top_y"]["share"] * 100 < 11, r["top_y"])
check("black floor found at 0, ~10%", r["bottom_y"]["found"] and r["bottom_y"]["level"] == 0
      and 9 < r["bottom_y"]["share"] * 100 < 11, r["bottom_y"])
check("channel histograms present", set(r["hist_channels"]) == {"red", "green", "blue"})
check("noise measured and small", r["noise"] is not None and r["noise"] < 2, r["noise"])
check("capture released", 0 in FakeCapture.released)
r4 = rc.measure(cv2, 4, 640, 480, 30, warmup=0.1, seconds=0.2)
check("a camera that does not open is reported, not fatal", r4["opened"] is False and 4 in FakeCapture.released)
out = io.StringIO()
with redirect_stdout(out):
    rc.print_images([r, r4], cams, 30, show_hist=True)
check("image table prints both rows and a histogram", "did not open" in out.getvalue() and "histogram" in out.getvalue())
import json  # noqa: E402
json.dumps(r, allow_nan=False)
check("results are strict JSON", True)
check("only fake captures were opened", set(FakeCapture.opened) <= {0, 4}, FakeCapture.opened)

print("\n" + ("ALL PASSED" if not failures else f"FAILED: {failures}"))
sys.exit(1 if failures else 0)
