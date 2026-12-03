# Rig check (draft): read-only camera facts

`rig_check.py` reports facts about every camera on a recording Mac, for any camera model,
without changing any camera setting. It uses only the Python standard library, OpenCV and
numpy. Run it with the recorder stopped:

    cd ~/Desktop/ratrixcam-uvc && python3 uvc/rig_check.py --hist --json rig-check.json

## What it reports

1. **Inventory** (from `system_profiler`, which opens no camera): each camera's name, USB
   vendor and product id, serial number, USB location, and expected OpenCV index. Cameras of
   a model tested with ratrixcam get a note on what is known about that model; the note is
   not used by any measurement.
2. **Image check** (each OpenCV index opened in turn, camera left in its automatic mode):
   frame size, fps, failed reads, luminance mean and percentiles, frame-to-frame noise, the
   full 256-level histograms of luminance and of each colour channel, and any **pile-up** at
   the top (clipping) or bottom (black floor) of those histograms.

## The pile-up rule

A camera's brightest output piles up at one level when the picture clips; that level is
the camera's ceiling, and it differs between models and between live and re-encoded video.
The rule finds it from the histogram alone, with no knowledge of the model: from the end of
the range inward, skip levels holding stray pixels, take the highest peak within 16 levels,
and call it a pile-up if the peak (with its neighbours) holds at least 3 times as many pixels
per level as the levels a little further in, at least 0.1% of the picture, and lies within
32 levels of its end of the range. The reported share is every pixel at or beyond the
pile-up's inner edge. The parameters are at the top of `rig_check.py`.

## How the rule was checked (2026-12-02)

- **Synthetic histograms** (offline test, `offline_tests/test_rig_check.py`): a pile-up at
  244 with stray pixels above it, one at 255, smooth pictures with none, a black floor, and an
  almost fully clipped picture (no false floor).
- **Live frames, one camera model** (lossless stills saved by `probe.py dimsweep` on a
  deployment rig, 8 cameras): ceilings found at 253-255 wherever pixels reached the top,
  none on unclipped pictures, black floors at 0-10 on dark settings.
- **Re-encoded recordings, three camera models** (one frame per hour per camera for 24 h
  from the lab rig's soak recording, room lighting changing, overlay rows excluded): each
  model showed its own consistent ceiling across the day, found without being told the
  model: about 242, about 237-239 and about 252-253 in the recorded video (live frames of
  the same models clip at about 244-245, 244-245 and 255; the recorder's compression shifts
  and smears the levels). Mid-range "floors" found in two frames led to the 32-level limit.

## Limits

- "No pile-up" means none in this picture, not that the camera cannot clip: a picture that
  never reaches the camera's ceiling shows none.
- Small clipped areas (under about 0.5% of the picture) can fall just below the thresholds,
  especially in compressed video; the JSON output keeps the candidate peak, its share and
  ratio for every picture, so a user can apply a looser rule.
- A uniform bright surface just inside the ceiling can look like a pile-up.
- Colour cameras can clip in one channel before luminance does; the channel pile-ups are
  reported for that reason.
- The expected OpenCV index (sort order of the cameras' Unique IDs) matched a brightness
  marker on 16 cameras on two rigs, but is not guaranteed by macOS or OpenCV and was not
  tested with a webcam or built-in camera present: confirm it once per rig.
- Not yet run on live cameras as a whole tool (the image-check code path was tested offline
  with a stand-in for OpenCV).
