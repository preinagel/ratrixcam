#!/usr/bin/env python3
"""Rig check (draft): which cameras are on this Mac, and what each one's picture looks like
in its own automatic mode. Read-only: it never changes a camera setting.

RUN THIS (the recorder must not be running):

    cd ~/Desktop/ratrixcam-uvc && python3 uvc/rig_check.py

Uses only the Python standard library, OpenCV and numpy (no USB library).

1. Inventory, from macOS's own reports (`system_profiler`, which opens no camera):
   every camera, with its USB location and, for the Arducam/Sonix cameras (vendor 0x0c45),
   its kind:
     A  product 0x6369, name "USB 2.0 Camera"
     B  product 0x6366, name "USB 2.0 Camera"
     C  product 0x6366, name "USB Camera"
   and the OpenCV index each camera is expected to have.

   Expected index: OpenCV's AVFoundation backend numbers cameras in the sort order of
   their "Unique ID" strings (SPCameraDataType). That order was confirmed, by a brightness
   marker, on 16 cameras on two rigs (2026-11-19 and 2026-11-25). It is not guaranteed by
   macOS or OpenCV, so the table calls it "expected"; check it once per rig (for example
   by covering one lens and seeing which index goes dark) before relying on it.

2. Image check, per OpenCV index: opens the camera as the recorder does (default backend,
   then width, height, fps), discards a warm-up, then measures over a few seconds:
     fps, failed reads;
     Y mean, Y percentiles 1/50/99 and maximum, where Y = 0.299 R + 0.587 G + 0.114 B;
     noise: frame-to-frame std of Y / sqrt(2), median over frame pairs (motion and scene
       detail raise it, not only the sensor);
     ge240, ge250: % of pixels with Y >= 240 and >= 250; black: % with Y <= 5.
   Clipping shows differently by kind: decoded frames pile up at about 244-245 on kinds A
   and B (look at ge240) and at 255 on kind C (ge240 and ge250 alike).
   Statistics are on every second pixel in each direction, as the recorder receives the
   frames (after the camera's MJPEG compression).
   Measurements only: the script does not judge whether a picture is good enough.

Options: --seconds, --warmup, --width/--height/--fps, --skip-images (inventory only),
--json FILE (write all results as JSON).
"""

import argparse
import json
import re
import subprocess
import sys
import time

SONIX = 0x0C45
KINDS = {(0x6369, "USB 2.0 Camera"): "A", (0x6366, "USB 2.0 Camera"): "B", (0x6366, "USB Camera"): "C"}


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


def usb_cameras(text):
    """USB devices that have a product id, keyed by location id: name, vendor, product,
    serial, kind (A/B/C for the Sonix targets, '' otherwise)."""
    found = {}
    for name, kv in blocks(text):
        loc, vid, pid = hexval(kv.get("Location ID")), hexval(kv.get("Vendor ID")), hexval(kv.get("Product ID"))
        if loc is None or pid is None:
            continue
        kind = KINDS.get((pid, name), "") if vid == SONIX else ""
        found[loc] = {"name": name, "vendor": vid, "product": pid, "serial": kv.get("Serial Number", ""),
                      "kind": kind}
    return found


def macos_cameras(text):
    """Cameras macOS can open (SPCameraDataType): [{name, model, unique_id, location}],
    in the expected OpenCV index order (sorted by the Unique ID string). For USB cameras the
    Unique ID is the location id in hex followed by vendor and product (4 hex digits each),
    e.g. 0x1440000c456366 = location 0x00144000, vendor 0c45, product 6366."""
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
    usb = usb_cameras(usb_text)
    cams = macos_cameras(cam_text)
    for c in cams:
        d = usb.get(c["location"]) if c["location"] is not None else None
        c["kind"] = d["kind"] if d else ""
        c["usb_name"] = d["name"] if d else ""
        c["product"] = d["product"] if d else None
    targets = sorted((loc, d) for loc, d in usb.items() if d["kind"])
    return cams, targets


def print_inventory(cams, targets):
    print(f"\n1. INVENTORY ({len(cams)} camera(s) macOS can open; {len(targets)} of kind A, B or C on USB)")
    if not cams:
        print("   macOS lists no camera. If cameras are plugged in, check cables, hub power and the"
              " Terminal's camera permission.")
    print(f"   {'expected index':>14}  {'kind':<5} {'USB location':<13} {'name':<24} model")
    for c in cams:
        loc = f"0x{c['location']:08x}" if c["location"] is not None else "-"
        kind = c["kind"] or "-"
        print(f"   {c['expected_index']:>14}  {kind:<5} {loc:<13} {c['name'][:24]:<24} {c['model']}")
    by_kind = {}
    for _, d in targets:
        by_kind[d["kind"]] = by_kind.get(d["kind"], 0) + 1
    if by_kind:
        print("   kinds on USB: " + ", ".join(f"{k} x{n}" for k, n in sorted(by_kind.items())))
    unmatched = [loc for loc, _ in targets if loc not in {c["location"] for c in cams}]
    for loc in unmatched:
        print(f"   NOTE: the kind {dict(targets)[loc]['kind']} camera at 0x{loc:08x} is on USB but not in macOS's camera list")
    print("   The expected index order is the sort order of the cameras' Unique IDs; confirm it once per rig.")


# ---------------------------------------------------------------- 2. image check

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
            sub = frame[::2, ::2].astype(np.float32)
            y = 0.114 * sub[..., 0] + 0.587 * sub[..., 1] + 0.299 * sub[..., 2]  # BGR
            if prev is not None:
                noises.append(float((y - prev).std()) / 1.41421356)
            prev = y
            p1, p50, p99 = np.percentile(y, (1, 50, 99))
            rows.append((float(y.mean()), p1, p50, p99, float(y.max()),
                         float((y >= 240).mean()), float((y >= 250).mean()), float((y <= 5).mean())))
    finally:
        cap.release()
    res.update({"frames": len(times), "failed_reads": failed,
                "size": f"{shape[1]}x{shape[0]}" if shape else "-",
                "fps": (len(times) - 1) / (times[-1] - times[0]) if len(times) > 1 and times[-1] > times[0] else 0.0})
    if rows:
        cols = list(zip(*rows))
        mean = lambda v: sum(v) / len(v)  # noqa: E731
        res.update({"y_mean": mean(cols[0]), "y_p1": mean(cols[1]), "y_p50": mean(cols[2]), "y_p99": mean(cols[3]),
                    "y_max": mean(cols[4]), "ge240": 100 * mean(cols[5]), "ge250": 100 * mean(cols[6]),
                    "black": 100 * mean(cols[7]),
                    "noise": sorted(noises)[len(noises) // 2] if noises else None})
    return res


def print_images(results, cams, fps_requested):
    print(f"\n2. IMAGE CHECK (each camera in its own automatic mode; measurements only)")
    print(f"   {'index':>5} {'kind':<5} {'location':<11} {'size':<8} {'fps':>5} {'fail':>4} {'Y mean':>7} "
          f"{'p1/p50/p99/max':>16} {'noise':>6} {'ge240%':>7} {'ge250%':>7} {'black%':>7}")
    info = {c["expected_index"]: c for c in cams}
    for r in results:
        c = info.get(r["index"], {})
        kind = c.get("kind") or "-"
        loc = f"0x{c['location']:08x}" if c.get("location") is not None else "-"
        if not r["opened"]:
            print(f"   {r['index']:>5} {kind:<5} {loc:<11} did not open")
            continue
        if "y_mean" not in r:
            print(f"   {r['index']:>5} {kind:<5} {loc:<11} {r['size']:<8} {r['fps']:>5.1f} {r['failed_reads']:>4} no frames")
            continue
        noise = f"{r['noise']:.2f}" if r["noise"] is not None else "-"
        pct = f"{r['y_p1']:.0f}/{r['y_p50']:.0f}/{r['y_p99']:.0f}/{r['y_max']:.0f}"
        print(f"   {r['index']:>5} {kind:<5} {loc:<11} {r['size']:<8} {r['fps']:>5.1f} {r['failed_reads']:>4} "
              f"{r['y_mean']:>7.1f} {pct:>16} {noise:>6} {r['ge240']:>7.2f} {r['ge250']:>7.2f} {r['black']:>7.2f}")
    slow = [r["index"] for r in results if r.get("frames") and r["fps"] < fps_requested - 1]
    if slow:
        print(f"   NOTE: fps below the requested {fps_requested} on index(es) {', '.join(map(str, slow))}")
    print("   Clipping: kinds A and B pile up at about 244-245 (see ge240); kind C at 255 (ge240 and ge250).")


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=3.0, help="seconds measured per camera (default 3)")
    ap.add_argument("--warmup", type=float, default=2.0, help="seconds discarded after opening (default 2)")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--skip-images", action="store_true", help="inventory only; open no camera")
    ap.add_argument("--json", help="also write all results to this JSON file")
    args = ap.parse_args(argv)

    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] rig_check (read-only; changes no camera setting)")
    cams, targets = inventory(system_report("SPUSBDataType"), system_report("SPCameraDataType"))
    print_inventory(cams, targets)

    results = []
    if not args.skip_images and cams:
        print("\n   Reminder: the recorder (and any other program using a camera) must not be running.")
        cv2 = import_cv2()
        for c in cams:
            print(f"   measuring index {c['expected_index']} ...", flush=True)
            results.append(measure(cv2, c["expected_index"], args.width, args.height, args.fps,
                                   args.warmup, args.seconds))
        print_images(results, cams, args.fps)

    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "cameras": cams,
                       "usb_targets": [{"location": loc, **d} for loc, d in targets],
                       "images": results}, fh, indent=1)
        print(f"\nresults written to {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
