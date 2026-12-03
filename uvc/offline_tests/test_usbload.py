#!/usr/bin/env python3
"""Offline test of probe.py usbload and load. It cannot reach a camera: a fake rig stands
in for the cameras. A fake `cv2` opens an index, and the camera behind that index then
answers commit reads with the requested mode and shows a non-zero alternate setting in the
fake IORegistry until it is released. The load's reader processes are faked too.

    uvc/.venv/bin/python -I uvc/offline_tests/test_usbload.py
"""

import io
import json
import os
import sys
import tempfile
import types
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import probe  # noqa: E402

# The lab rig: (location, kind); the expected index is the sort order of the locations here.
RIG = [(0x00141000, "A"), (0x00142000, "B"), (0x00143000, "C"), (0x00144000, "B"),
       (0x01141000, "A"), (0x01142000, "B"), (0x01143000, "A"), (0x01144000, "C")]
SIZES = {"A": [(1920, 1080), (640, 480), (1280, 720), (320, 240), (800, 600)],
         "B": [(1920, 1080), (1280, 720), (640, 480), (320, 240)],
         "C": [(1920, 1080), (800, 600), (640, 480), (320, 240)]}
ALTS = {1: (0x0080, 128), 2: (0x0100, 256), 3: (0x0320, 800), 4: (0x0B20, 1600), 5: (0x1320, 2400), 6: (0x1400, 3072)}


class Dev:
    def __init__(self, loc, kind):
        self.loc, self.kind = loc, kind
        self.bus = loc >> 24
        self.port_numbers = (1, 4, (loc >> 12) & 0xF)
        frame = SIZES[kind].index((640, 480)) + 1
        self.commit = {"format": 1, "format_type": "MJPEG", "frame": frame, "width": 640, "height": 480,
                       "interval": 333333, "fps": 30.0, "max_frame": 614989, "max_payload": 800, "raw": ""}
        self.alt = 0


DEVS = [Dev(l, k) for l, k in RIG]
BY_LOC = {d.loc: d for d in DEVS}
INDEX = {i: d for i, d in enumerate(sorted(DEVS, key=lambda d: d.loc))}
REQUESTS = []   # (location, what) of every request a camera received


def negotiate(dev, w, h):
    sizes = SIZES[dev.kind]
    if (w, h) not in sizes:          # kind B has no 800x600: pretend AVFoundation picks 1280x720
        w, h = (1280, 720)
    dev.commit = dict(dev.commit, frame=sizes.index((w, h)) + 1, width=w, height=h,
                      max_frame=w * h * 2 + 589, max_payload=800 if w * h <= 800 * 600 else 3072)
    dev.alt = 3 if dev.commit["max_payload"] == 800 else 6


class Cap:
    def __init__(self, index):
        self.dev, self.w, self.h, self.open = INDEX.get(index), 640, 480, index in INDEX
        self.n = 0

    def isOpened(self):
        return self.open

    def set(self, prop, v):
        if prop == 3:
            self.w = int(v)
        elif prop == 4:
            self.h = int(v)
            negotiate(self.dev, self.w, self.h)
        return True

    def get(self, prop):
        return {3: self.dev.commit["width"], 4: self.dev.commit["height"]}.get(prop, 0)

    def read(self):
        self.n += 1
        t[0] += 1 / 30
        return True, types.SimpleNamespace(shape=(self.dev.commit["height"], self.dev.commit["width"], 3))

    def release(self):
        self.dev.alt = 0
        self.open = False


t = [1000.0]
cv2 = types.SimpleNamespace(VideoCapture=Cap, CAP_PROP_FRAME_WIDTH=3, CAP_PROP_FRAME_HEIGHT=4, CAP_PROP_FPS=5)
probe.import_cv2 = lambda: cv2
probe.guard = lambda: None
probe.usb_backend = lambda: None
probe.location_id = lambda d: d.loc
probe.time.monotonic = lambda: t[0]
probe.time.sleep = lambda s: t.__setitem__(0, t[0] + s)


def find_kind(_be, kind, port=None):
    out = [d for d in DEVS if d.kind == kind]
    for d in out:
        REQUESTS.append((d.loc, "name string"))
        probe.KIND_OF[d.loc] = kind
    return out


def commit_fields(d):
    REQUESTS.append((d.loc, "commit"))
    return dict(d.commit)


probe.find_kind = find_kind
probe.commit_fields = commit_fields
probe.vs_alt_table = lambda d: dict(ALTS)
probe.vs_formats = lambda d: (1, {})
probe.ioreg_alt_settings = lambda: {(d.loc, 1): d.alt for d in DEVS}
probe.expected_indices = lambda locs: ({d.loc: i for i, d in INDEX.items() if d.loc in set(locs)},
                                       [{"name": "USB Camera", "unique_id": f"{d.loc:#x}0c456366", "location": d.loc,
                                         "expected_index": i} for i, d in INDEX.items()])

fails = []


def check(name, cond):
    print(("ok   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = tempfile.mkdtemp()
out_json = os.path.join(tmp, "usbload.json")
buf = io.StringIO()
with redirect_stdout(buf):
    probe.cmd_usbload(types.SimpleNamespace(seconds=1.0, gap=0.5, layout_800=["A", "C"], json=out_json))
text = buf.getvalue()
res = json.load(open(out_json))
check("usbload: all 8 indices identified", len(res["mapping"]) == 8)
check("usbload: map matches the rig", all(BY_LOC[v["location"]].kind == v["kind"] and INDEX[int(k)].loc == v["location"]
                                          for k, v in res["mapping"].items()))
check("usbload: 16 rows (8 cameras x 2 modes)", len(res["rows"]) == 16)
r = next(r for r in res["rows"] if r["kind"] == "A" and r["mode"] == "800x600")
check("usbload: kind A 800x600 alt 3 = 800 B/microframe", r["alt"] == 3 and r["bytes_per_microframe"] == 800)
rb = next(r for r in res["rows"] if r["kind"] == "B" and r["mode"] == "800x600")
check("usbload: kind B asked for 800x600 reports what it got (1280x720 here)", rb["commit"]["width"] == 1280)
check("usbload: hub sums printed for both hubs", text.count("reserved by macOS's alt settings") == 2)
check("usbload: hub sum 4 x 800 = 3200", "3200 B/microframe" in text)
check("usbload: no write request", all(w in ("commit", "name string") for _l, w in REQUESTS))

# A pre-existing stream must stop usbload before anything is opened.
DEVS[0].alt = 3
try:
    with redirect_stdout(io.StringIO()):
        probe.cmd_usbload(types.SimpleNamespace(seconds=1.0, gap=0.5, layout_800=["A", "C"], json=out_json))
    check("usbload: refuses while another camera streams", False)
except SystemExit as e:
    check("usbload: refuses while another camera streams", "already streaming" in str(e))
DEVS[0].alt = 0

# ---- load: fake the child processes. Each "child" opens its index through the fake cv2.
LEAVE = 0x01141000
started = []


class Proc:
    wrong_size, never_ready = {}, set()

    def __init__(self, cmd, **_kw):
        a = dict(zip(cmd[3::2], cmd[4::2]))
        self.index, w, h = int(a["--index"]), int(a["--width"]), int(a["--height"])
        started.append((self.index, w, h))
        c = Cap(self.index)
        c.set(3, w), c.set(4, h)
        c.dev.alt = probe.ioreg_alt_settings()[(c.dev.loc, 1)] or 3
        self.cap = c
        rate = float(a["--wire-rate"])
        summ = {"label": a["--label"], "opened": True, "seconds": 600.0, "elapsed_from_first_frame": 600.0,
                "frames": 18000, "wire_rate": rate, "expected": rate * 600, "shortfall_pct": 100 * (1 - 18000 / (rate * 600)),
                "received_rate": 30.0, "windows": [{"window": 0, "from_s": 0, "seconds": 600.0, "frames": 18000,
                                                    "expected": rate * 600, "shortfall_pct": 1.0}],
                "handover_ms": 33.1, "gap_histogram": dict(probe.handover_bins([0.0331] * 5, 0.0331)),
                "longest_gap": 0.07, "expected_at_30fps": 18000, "failed_reads": 0, "stalls": [],
                "stall_seconds": 0, "stop": "time"}
        size = Proc.wrong_size.get(self.index, [w, h])
        ready_line = "" if self.index in Proc.never_ready else \
            f"SOAK_READY {json.dumps({'label': a['--label'], 'size': size, 'after_s': 1.5})}\n"
        self.stdout = io.StringIO(f"  FORMAT x\n{ready_line}SOAK_SUMMARY {json.dumps(summ)}\n")

    def wait(self):
        self.cap.release()

    def poll(self):
        return None

    def send_signal(self, _s):
        pass


probe.subprocess.Popen = Proc
usb_core = types.ModuleType("usb.core")
usb_core.find = lambda **kw: list(DEVS)
sys.modules["usb"] = types.ModuleType("usb")
sys.modules["usb.core"] = usb_core
sys.modules["usb"].core = usb_core
INDEX[4].alt = 3   # the developer's probe streams its camera (index 4 = 0x01141000)
REQUESTS.clear()
largs = dict(map=out_json, leave=f"{LEAVE:08x}", minutes=10.0, report=10.0, stall=1.0, verify=5.0,
             layout_800=["A", "C"], no_cue=True, json=os.path.join(tmp, "load-leave.json"), window=600.0,
             wire_rates=None, lights="on", daylight="yes", ready_timeout=60.0)
buf = io.StringIO()
with redirect_stdout(buf):
    probe.cmd_load(types.SimpleNamespace(**largs))
text = buf.getvalue()
check("load: 7 readers started", len(started) == 7)
check("load: the developer's index never opened", 4 not in [s[0] for s in started])
check("load: no request to the developer's camera", all(l != LEAVE for l, _w in REQUESTS))
check("load: modes A/C 800x600, B 640x480",
      all((w, h) == ((800, 600) if INDEX[i].kind in "AC" else (640, 480)) for i, w, h in started))
check("load: check OK reported", "check OK" in text)
check("load: count table row per camera", text.count(" 18000 ") == 7)
check("load: run record (lights, daylight, map)", "room lights on; daylight yes; index map index 0 = " in text)

# All eight (no --leave): starts at once, no cue, all cameras streamed.
for d in DEVS:
    d.alt = 0
started.clear()
buf = io.StringIO()
with redirect_stdout(buf):
    probe.cmd_load(types.SimpleNamespace(**dict(largs, leave=None, no_cue=False, json=os.path.join(tmp, "load.json"))))
text = buf.getvalue()
check("load all: 8 readers started without a cue", len(started) == 8 and "READY" not in text)
check("load all: check OK", "check OK" in text)
res_all = json.load(open(os.path.join(tmp, "load.json")))
check("load all: summaries JSON written", len(res_all["cameras"]) == 8)
check("load all: JSON records lights, daylight, map, time window",
      res_all["room_lights"] == "on" and len(res_all["map"]) == 8 and res_all["started"] and res_all["ended"])
check("load all: wire rate per kind passed (B 30.55)",
      all(v["wire_rate"] == {"A": 29.60, "B": 30.55, "C": 29.35}[v["kind"]] for v in res_all["cameras"].values()))
check("load all: three tables printed", "1. Frame counts" in text and "2. Shortfall per 10 min window" in text
      and "3. GAPS between delivered frames (not losses)" in text)

check("load all: first-frame wait reported", "all 8 readers have their first frame" in text)

# A reader whose frames are not at its mode, or that never delivers, fails the check.
for d in DEVS:
    d.alt = 0
Proc.wrong_size = {2: [1920, 1080]}
buf = io.StringIO()
with redirect_stdout(buf):
    probe.cmd_load(types.SimpleNamespace(**dict(largs, leave=None, ready_timeout=1.0, json=os.path.join(tmp, "l2.json"))))
check("load: frames at the wrong size fail the check", "CHECK FAILED" in buf.getvalue() and "frames are 1920x1080" in buf.getvalue())
for d in DEVS:
    d.alt = 0
Proc.wrong_size, Proc.never_ready = {}, {5}
buf = io.StringIO()
with redirect_stdout(buf):
    probe.cmd_load(types.SimpleNamespace(**dict(largs, leave=None, ready_timeout=1.0, json=os.path.join(tmp, "l3.json"))))
check("load: a reader without a first frame fails the check", "CHECK FAILED" in buf.getvalue() and "no frame" in buf.getvalue())
Proc.never_ready = set()

# soakone on a simulated pacing: the camera makes frames at `rate`; the host hands over the
# newest frame every 33.1 ms if there is a new one; `drop_every` camera frames lose one.
class PacedCap(Cap):
    rate, drop_every = 29.60, 0

    def __init__(self, index):
        super().__init__(index)
        self.open, self.tick, self.made = True, 0, 0

    def read(self):
        while True:
            self.tick += 1
            tt = self.tick * 0.0331
            newest = int(tt * self.rate)
            fresh = [k for k in range(self.made + 1, newest + 1) if not (self.drop_every and k % self.drop_every == 0)]
            self.made = max(self.made, newest)
            if fresh:
                t[0] = 5000.0 + tt
                return True, types.SimpleNamespace(shape=(600, 800, 3), mean=lambda: 100.0)


def soak_sim(rate, drop_every):
    PacedCap.rate, PacedCap.drop_every = rate, drop_every
    probe.open_capture = lambda cv2_, ns: PacedCap(ns.index)
    t[0] = 5000.0
    buf = io.StringIO()
    with redirect_stdout(buf):
        probe.cmd_soakone(types.SimpleNamespace(index=0, config="", width=800, height=600, fps=30, minutes=30.0,
                                                report=60.0, stall=1.0, label="sim", brightness=False,
                                                window=600.0, wire_rate=rate))
    return json.loads(next(l for l in buf.getvalue().splitlines() if l.startswith("SOAK_SUMMARY "))[13:])


clean = soak_sim(29.60, 0)
check(f"soakone: no loss -> shortfall {clean['shortfall_pct']} % ~ 0", abs(clean["shortfall_pct"]) < 0.05)
check(f"soakone: hand-over interval {clean['handover_ms']} ms = 33.1", abs(clean["handover_ms"] - 33.1) < 0.01)
twos = clean["gap_histogram"]["2"]
n_int = sum(clean["gap_histogram"].values())
want2 = n_int * (1 / (29.60 * 0.0331) - 1)   # skipped hand-overs per delivered frame
check(f"soakone: pacing gaps of 2 h present without loss ({twos}, expected {want2:.0f})", abs(twos - want2) < 30)
check("soakone: three 10-min windows, each ~0 %", len(clean["windows"]) == 3
      and all(abs(w["shortfall_pct"]) < 0.1 for w in clean["windows"]))
lossy = soak_sim(29.60, 50)
check(f"soakone: 2 % dropped -> shortfall {lossy['shortfall_pct']} % ~ 2", abs(lossy["shortfall_pct"] - 2.0) < 0.05)
check("soakone: windows ~2 % each", all(abs(w["shortfall_pct"] - 2.0) < 0.1 for w in lossy["windows"]))
b_cam = soak_sim(30.55, 0)
check(f"soakone: camera faster than the host's hand-over: frames never handed over count "
      f"({b_cam['shortfall_pct']} % ~ {100 * (1 - 1 / (30.55 * 0.0331)):.2f} %)",
      abs(b_cam["shortfall_pct"] - 100 * (1 - 1 / (30.55 * 0.0331))) < 0.05)
probe.open_capture = None

# A kind B camera may not be left (the developer's probe runs at 800x600, kind A or C).
try:
    with redirect_stdout(io.StringIO()):
        probe.cmd_load(types.SimpleNamespace(**dict(largs, leave="00142000")))
    check("load: refuses a kind B --leave", False)
except SystemExit as e:
    check("load: refuses a kind B --leave", "kind B" in str(e))

# A wrong map (index of the developer's camera listed under another location) fails the check.
INDEX[4].alt = 0
bad = json.load(open(out_json))
bad["mapping"]["3"]["location"], bad["mapping"]["4"]["location"] = bad["mapping"]["4"]["location"], bad["mapping"]["3"]["location"]
json.dump(bad, open(out_json, "w"))
try:
    with redirect_stdout(io.StringIO()):
        probe.cmd_load(types.SimpleNamespace(**dict(largs, leave="01143000")))
    check("load: a map that disagrees with macOS's order stops before opening", False)
except SystemExit as e:
    check("load: a map that disagrees with macOS's order stops before opening", "now expected at index" in str(e))

# IORegistry parser on text in ioreg's format.
IOREG = """+-o USB Camera@1  <class IOUSBHostInterface, id 0x1, registered, matched, active, busy 0, retain 9>
  |   "USB Device Info" = {"bInterfaceClass"=14,"bInterfaceSubClass"=2}
  |   "bAlternateSetting" = 3
  |   "locationID" = 18092032
  |   "bInterfaceClass" = 14
  |   "bInterfaceSubClass" = 2
  |   "bInterfaceNumber" = 1
  +-o UVCAssistant@01141000  <class AppleUSBHostFrameworkInterfaceClient, id 0x2>
+-o USB Camera@0  <class IOUSBHostInterface, id 0x3>
  |   "bAlternateSetting" = 0
  |   "locationID" = 18092032
  |   "bInterfaceClass" = 14
  |   "bInterfaceSubClass" = 1
  |   "bInterfaceNumber" = 0
"""
import importlib  # noqa: E402
real = importlib.reload(probe)
check("ioreg parser: streaming interface only", real.ioreg_alt_settings(IOREG) == {(0x01141000, 1): 3})
check("packet_bytes: 0x1400 = 3 x 1024", real.packet_bytes(0x1400) == 3072 and real.packet_bytes(0x0B20) == 1600)
check("hub_of: port cleared", real.hub_of(types.SimpleNamespace(port_numbers=(1, 4, 3), bus=1, address=1))
      == 0x01140000)

print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(1 if fails else 0)
