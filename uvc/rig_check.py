#!/usr/bin/env python3
"""Rig check (draft): which cameras are on this Mac, and what each one's picture looks like
in its own automatic mode. Read-only: it never changes a camera setting. Nothing in the
measurements assumes a particular camera model.

RUN THIS (the recorder must not be running):

    cd ~/Desktop/ratrixcam-uvc && python3 uvc/rig_check.py

Uses only the Python standard library, OpenCV and numpy (no USB library).

1. Inventory, from macOS's own reports (`system_profiler`, which opens no camera): every
   camera macOS can open, with its name, USB vendor and product id, serial number and USB
   location, and the OpenCV index it is expected to have. Cameras that match a model
   tested with ratrixcam are annotated with what is known about it (TESTED_MODELS); the
   annotation is information only and is not used by any measurement.

   Expected index: OpenCV's AVFoundation backend numbered cameras in the sort order of
   their "Unique ID" strings (SPCameraDataType) on 16 cameras on two rigs, confirmed by a
   brightness marker (2026-11-19 and 2026-11-25). Neither macOS nor OpenCV guarantees it,
   and it was not tested with other cameras (a webcam, a built-in camera) present, so the
   table calls it "expected"; check it once per rig (for example by covering one lens and
   seeing which index goes dark) before relying on it.

2. Image check, per OpenCV index: opens the camera as the recorder does (default backend,
   then width, height, fps), discards a warm-up, then measures over a few seconds:
     fps, failed reads, frame size;
     Y mean, Y percentiles 1/50/99 and maximum, where Y = 0.299 R + 0.587 G + 0.114 B;
     noise: frame-to-frame std of Y / sqrt(2), median over frame pairs (motion and scene
       detail raise it, not only the sensor);
     histograms: the share of pixels at each level 0-255, of Y and of each colour channel,
       averaged over the measured frames (all of them in the JSON output; --hist prints a
       coarse one);
     pile-ups found in those histograms (see pile_up): at the top, where a camera's
       brightest output piles up when the picture clips, and at the bottom (a black
       floor). A pile-up is reported as a level and a share, from the histogram alone.
   Statistics are on every second pixel in each direction, as the recorder receives the
   frames (after the camera's compression). Measurements only: the script does not judge
   whether a picture is good enough.

Options: --seconds, --warmup, --width/--height/--fps, --skip-images (inventory only),
--hist (print a coarse histogram per camera), --json FILE (write all results as JSON).
"""

import argparse
import json
import re
import subprocess
import sys
import time

# Models tested with ratrixcam (information only; no measurement depends on it). Matched by
# USB vendor id, product id and name string: two of them share every id but the name.
TESTED_MODELS = {
    (0x0C45, 0x6369, "USB 2.0 Camera"): "Arducam OV2710 (Sonix), product 0x6369: tested and validated with ratrixcam",
    (0x0C45, 0x6366, "USB Camera"): "Arducam OV2710 (Sonix), product 0x6366 'USB Camera': tested and validated with ratrixcam",
    (0x0C45, 0x6366, "USB 2.0 Camera"): "Arducam OV2710 (Sonix), product 0x6366 'USB 2.0 Camera': tested; not "
                                        "recommended for deployment",
}

# pile_up parameters (fractions of the picture's pixels, and histogram levels)
STRAY = 1e-4      # a level holding less than this share counts as stray pixels
REGION = 16       # the pile-up is looked for within this many levels of the outermost non-stray level
PEAK_HALF = 1     # the pile-up is its peak level +- this many levels (compression smears it)
GAP = 3           # levels between the pile-up and the comparison window
WINDOW = 9        # levels in the comparison window
RATIO = 3.0       # the pile-up's share per level must be at least this many times the window's
MIN_SHARE = 1e-3  # and its total share at least this
EDGE = 32         # a pile-up must lie within this many levels of its end (0 or 255); a camera's
                  # output range ends there, also with a reduced range (e.g. 16-235)


# ---------------------------------------------------------------- 1. inventory

def system_report(data_type):
    """Text of `system_profiler <data_type>`; empty string if it cannot run."""
    try:
        r = subprocess.run(["system_profiler", data_type], capture_output=True, text=True, timeout=60)
        return r.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def blocks(text):
    """system_profiler text -> [(name, {key: value})]: each "Name:" line followed by its
    more deeply indented "Key: value" lines."""
    out, cur, cur_indent = [], None, -1
    for line in text.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        if s.endswith(":"):
            cur = (s[:-1], {})
            cur_indent = indent
            out.append(cur)
        elif cur is not None and indent > cur_indent and ": " in s:
            k, v = s.split(": ", 1)
            cur[1].setdefault(k, v)
    return out


def hexval(s):
    m = re.match(r"\s*0x([0-9a-fA-F]+)", s or "")
    return int(m.group(1), 16) if m else None


def usb_devices(text):
    """USB devices with a product id, keyed by location id."""
    found = {}
    for name, kv in blocks(text):
        loc, vid, pid = hexval(kv.get("Location ID")), hexval(kv.get("Vendor ID")), hexval(kv.get("Product ID"))
        if loc is None or pid is None:
            continue
        found[loc] = {"usb_name": name, "vendor": vid, "product": pid, "serial": kv.get("Serial Number", "")}
    return found


def macos_cameras(text):
    """Cameras macOS can open (SPCameraDataType), in the expected OpenCV index order (sorted
    by the Unique ID string). For a USB (UVC) camera the Unique ID is its USB location id in
    hex followed by its vendor and product ids (4 hex digits each), e.g. 0x1440000c456366 =
    location 0x00144000, vendor 0c45, product 6366."""
    cams = []
    for name, kv in blocks(text):
        uid = kv.get("Unique ID")
        if not uid:
            continue
        loc = None
        m = re.fullmatch(r"0x([0-9a-fA-F]+)([0-9a-fA-F]{4})([0-9a-fA-F]{4})", uid.strip())
        if m and kv.get("Model ID", "").startswith("UVC Camera"):
            loc = int(m.group(1), 16)
        cams.append({"name": name, "model": kv.get("Model ID", ""), "unique_id": uid.strip(), "location": loc})
    cams.sort(key=lambda c: c["unique_id"])
    for i, c in enumerate(cams):
        c["expected_index"] = i
    return cams


def inventory(usb_text, cam_text):
    """Every camera macOS can open, joined with its USB entry by location."""
    usb = usb_devices(usb_text)
    cams = macos_cameras(cam_text)
    for c in cams:
        d = usb.get(c["location"]) if c["location"] is not None else None
        c.update(d or {"usb_name": "", "vendor": None, "product": None, "serial": ""})
        c["tested_model"] = TESTED_MODELS.get((c["vendor"], c["product"], c["usb_name"]), "") if d else ""
    return cams


def print_inventory(cams):
    print(f"\n1. INVENTORY ({len(cams)} camera(s) macOS can open)")
    if not cams:
        print("   macOS lists no camera. If cameras are plugged in, check cables, hub power and the"
              " Terminal's camera permission.")
        return
    print(f"   {'expected index':>14}  {'USB location':<13} {'vendor:product':<15} {'serial':<10} name")
    for c in cams:
        loc = f"0x{c['location']:08x}" if c["location"] is not None else "not USB"
        ids = f"0x{c['vendor']:04x}:0x{c['product']:04x}" if c["vendor"] is not None else "-"
        print(f"   {c['expected_index']:>14}  {loc:<13} {ids:<15} {(c['serial'] or '-')[:10]:<10} "
              f"{c['usb_name'] or c['name']}")
    known = [c for c in cams if c["tested_model"]]
    if known:
        print("   Models tested with ratrixcam:")
        for c in known:
            print(f"     index {c['expected_index']}: {c['tested_model']}")
    print("   The expected index order is the sort order of the cameras' Unique IDs; confirm it once per rig.")


# ---------------------------------------------------------------- 2. image check

def pile_up(hist, side="top"):
    """Look for a pile-up at one end of a histogram (shares per level 0-255, summing to 1),
    from the histogram alone:
    - skip levels holding less than STRAY from that end inward (stray pixels);
    - within REGION levels of the outermost remaining level, take the level with the most
      pixels as the peak;
    - the pile-up is the peak +- PEAK_HALF levels; compare its share per level with the mean
      share per level of a WINDOW of levels further in, GAP levels away;
    - report a pile-up if that ratio is at least RATIO and the peak band holds at least
      MIN_SHARE; the peak must lie within EDGE levels of that end (224-255 for the top,
      0-31 for the bottom), so a uniform dark or bright patch mid-range is not taken for one.
    Returns {"found", "level" (the peak), "edge" (the band's inner edge), "share" (all
    pixels at or beyond the edge), "ratio"}. "found": False means no pile-up of this
    shape, not that the camera cannot clip: a picture that never reaches the camera's
    ceiling shows none. A uniform surface just inside the ceiling can also make one."""
    h = list(hist) if side == "top" else list(reversed(hist))
    lvl = lambda i: i if side == "top" else 255 - i  # noqa: E731
    hi = 255
    while hi > 0 and h[hi] < STRAY:
        hi -= 1
    if h[hi] < STRAY:
        return {"found": False, "level": None, "share": 0.0, "ratio": None}
    lo_region = max(0, hi - REGION + 1)
    peak = max(range(lo_region, hi + 1), key=lambda i: h[i])
    if peak < 256 - EDGE:  # a pile-up lies near its end of the levels, where a camera's range ends
        return {"found": False, "level": None, "share": 0.0, "ratio": None}
    band = range(max(0, peak - PEAK_HALF), min(255, peak + PEAK_HALF) + 1)
    in_band = sum(h[i] for i in band)
    share = sum(h[band.start:])  # everything at and beyond the pile-up's inner edge
    w_hi = band.start - GAP
    w = [h[i] for i in range(max(0, w_hi - WINDOW + 1), w_hi + 1)] if w_hi >= 0 else []
    base = sum(w) / len(w) if w else 0.0
    per_level = in_band / len(band)
    ratio = per_level / base if base > 0 else float("inf")
    found = ratio >= RATIO and in_band >= MIN_SHARE
    return {"found": bool(found), "level": lvl(peak), "edge": lvl(band.start), "share": share,
            "ratio": None if ratio == float("inf") else ratio}  # None: nothing at all in the window


def import_cv2():
    try:
        import cv2
    except ImportError:
        sys.exit("OpenCV (cv2) is not importable by this python3; run with the recorder's Python.")
    import numpy  # noqa: F401  (cv2's own dependency)
    return cv2


def measure(cv2, index, width, height, fps, warmup, seconds):
    """Open index as the recorder does, discard `warmup` s, measure `seconds` s. Read-only."""
    import numpy as np
    t0 = time.perf_counter()
    cap = cv2.VideoCapture(index)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, fps)
    res = {"index": index, "opened": bool(cap.isOpened()), "open_ms": round((time.perf_counter() - t0) * 1000)}
    if not res["opened"]:
        cap.release()
        return res
    hist_y = np.zeros(256)
    hist_c = np.zeros((3, 256))
    try:
        end = time.monotonic() + warmup
        while time.monotonic() < end:
            cap.read()
        times, failed, prev, noises, rows, shape = [], 0, None, [], [], None
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            ok, frame = cap.read()
            if not ok or frame is None:
                failed += 1
                prev = None
                continue
            times.append(time.monotonic())
            shape = frame.shape[:2]
            sub8 = frame[::2, ::2]
            sub = sub8.astype(np.float32)
            y = 0.114 * sub[..., 0] + 0.587 * sub[..., 1] + 0.299 * sub[..., 2]  # BGR
            if prev is not None:
                noises.append(float((y - prev).std()) / 1.41421356)
            prev = y
            n = y.size
            hist_y += np.bincount(np.clip(np.rint(y), 0, 255).astype(np.int64).ravel(), minlength=256) / n
            for k in range(3):
                hist_c[k] += np.bincount(sub8[..., k].ravel(), minlength=256)[:256] / n
            p1, p50, p99 = np.percentile(y, (1, 50, 99))
            rows.append((float(y.mean()), p1, p50, p99, float(y.max())))
    finally:
        cap.release()
    res.update({"frames": len(times), "failed_reads": failed,
                "size": f"{shape[1]}x{shape[0]}" if shape else "-",
                "fps": (len(times) - 1) / (times[-1] - times[0]) if len(times) > 1 and times[-1] > times[0] else 0.0})
    if rows:
        cols = list(zip(*rows))
        mean = lambda v: sum(v) / len(v)  # noqa: E731
        hy = (hist_y / len(rows)).tolist()
        hc = {name: (hist_c[k] / len(rows)).tolist() for k, name in ((2, "red"), (1, "green"), (0, "blue"))}
        res.update({"y_mean": mean(cols[0]), "y_p1": mean(cols[1]), "y_p50": mean(cols[2]), "y_p99": mean(cols[3]),
                    "y_max": mean(cols[4]),
                    "noise": sorted(noises)[len(noises) // 2] if noises else None,
                    "hist_y": hy, "hist_channels": hc,
                    "top_y": pile_up(hy, "top"), "bottom_y": pile_up(hy, "bottom"),
                    "top_channels": {name: pile_up(h, "top") for name, h in hc.items()}})
    return res


def fmt_pile(p):
    return f"{p['level']}: {p['share'] * 100:.2f}%" if p["found"] else "none"  # share at/beyond the edge


def print_hist(h, label):
    """A coarse text histogram: 32 bins of 8 levels, bar length by share."""
    print(f"     {label} histogram (8 levels per row; share of pixels):")
    for b in range(32):
        s = sum(h[b * 8:(b + 1) * 8])
        if s >= 1e-4:
            print(f"       {b * 8:>3}-{b * 8 + 7:<3} {s * 100:6.2f}% {'#' * max(1, round(s * 200)) if s >= 0.0025 else '.'}")


def print_images(results, cams, fps_requested, show_hist=False):
    print("\n2. IMAGE CHECK (each camera in its own automatic mode; measurements only)")
    print(f"   {'index':>5} {'USB location':<13} {'size':<8} {'fps':>5} {'fail':>4} {'Y mean':>7} "
          f"{'p1/p50/p99/max':>16} {'noise':>6}  {'top pile-up (level: share)':<27} {'bottom pile-up':<16}")
    info = {c["expected_index"]: c for c in cams}
    for r in results:
        c = info.get(r["index"], {})
        loc = f"0x{c['location']:08x}" if c.get("location") is not None else "-"
        if not r["opened"]:
            print(f"   {r['index']:>5} {loc:<13} did not open")
            continue
        if "y_mean" not in r:
            print(f"   {r['index']:>5} {loc:<13} {r['size']:<8} {r['fps']:>5.1f} {r['failed_reads']:>4} no frames")
            continue
        noise = f"{r['noise']:.2f}" if r["noise"] is not None else "-"
        pct = f"{r['y_p1']:.0f}/{r['y_p50']:.0f}/{r['y_p99']:.0f}/{r['y_max']:.0f}"
        print(f"   {r['index']:>5} {loc:<13} {r['size']:<8} {r['fps']:>5.1f} {r['failed_reads']:>4} "
              f"{r['y_mean']:>7.1f} {pct:>16} {noise:>6}  {fmt_pile(r['top_y']):<27} {fmt_pile(r['bottom_y']):<16}")
        chans = [f"{n} at {p['level']}" for n, p in r["top_channels"].items() if p["found"]]
        if chans and not r["top_y"]["found"]:
            print(f"         colour channel pile-up without one in Y: {', '.join(chans)}")
        if show_hist:
            print_hist(r["hist_y"], f"index {r['index']} Y")
    slow = [r["index"] for r in results if r.get("frames") and r["fps"] < fps_requested - 1]
    if slow:
        print(f"   NOTE: fps below the requested {fps_requested} on index(es) {', '.join(map(str, slow))}")
    print("   A top pile-up is where the brightest pixels pile up at one level, as when the picture clips;")
    print("   its level is the camera's ceiling in this picture; the share counts every pixel at or above")
    print("   one level below it. 'none' means no pile-up in this picture,")
    print(f"   not that the camera cannot clip. Rule: peak +-{PEAK_HALF} levels holds >= {RATIO:g}x the share per")
    print(f"   level of the {WINDOW} levels {GAP} below it, and >= {MIN_SHARE * 100:g}% of pixels; levels under "
          f"{STRAY * 100:g}% are stray.")


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=3.0, help="seconds measured per camera (default 3)")
    ap.add_argument("--warmup", type=float, default=2.0, help="seconds discarded after opening (default 2)")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--skip-images", action="store_true", help="inventory only; open no camera")
    ap.add_argument("--hist", action="store_true", help="print a coarse Y histogram per camera")
    ap.add_argument("--json", help="also write all results, with full histograms, to this JSON file")
    args = ap.parse_args(argv)

    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] rig_check (read-only; changes no camera setting)")
    cams = inventory(system_report("SPUSBDataType"), system_report("SPCameraDataType"))
    print_inventory(cams)

    results = []
    if not args.skip_images and cams:
        print("\n   Reminder: the recorder (and any other program using a camera) must not be running.")
        cv2 = import_cv2()
        for c in cams:
            print(f"   measuring index {c['expected_index']} ...", flush=True)
            results.append(measure(cv2, c["expected_index"], args.width, args.height, args.fps,
                                   args.warmup, args.seconds))
        print_images(results, cams, args.fps, args.hist)

    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "cameras": cams, "images": results}, fh)
        print(f"\nresults written to {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
