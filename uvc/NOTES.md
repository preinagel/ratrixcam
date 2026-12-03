# Session handoff notes (written 2026-11-19, before a context compaction)

Read this first after a compaction. The brief is `CLAUDE.md` at the clone root (authoritative;
last changed at c4942b0). The results are in `uvc/REPORT.md`, the frame-drop findings for the
camera developer in `uvc/FRAME_DROPS.md`, and the tooling in `uvc/probe.py` and
`uvc/frames_analysis.py`. The memory folder (`~/.claude/projects/.../memory`) is not writable
in this session's permissions, so these notes are the persistent record.

## CURRENT STATE (2026-12-02)
- **Commit identity check (user, 2026-12-02): before EVERY commit,** run
  `git config user.name` and `git config user.email` from the clone root and confirm the
  email is `80356291+preinagel@users.noreply.github.com`. If it is anything else, stop and
  tell the user instead of committing. Reason: a commit carrying a private address becomes
  public history once pushed, and this clone committed with one until 2026-12-02; the
  global git identity has been corrected, and this check guards against it reverting.
- **Git scope rule (user, 2026-11-25): never commit pictures, test results (deployment logs,
  zips) or the user's comments.** Those belong in the lab's own documentation. Git reports
  cover general findings: whether the code can do what is wanted, and what constraints,
  conditions or calibrations that needs; anything specific to one rig only as a brief
  example. Committed data files and notes are written as documentation of testing (what was
  tested, how, what it showed about the code), not as facts about a particular deployment
  environment (user, 2026-11-25). Data already committed stays; no history rewrite.
  The ignore rules in `uvc/.gitignore` keep `uvc/results/`, `uvc/logs/dim-2*/`,
  `uvc/logs/dimtestresults/`, `uvc/logs/*.zip` and `uvc/logs/lab-docs/` out of git.
- General findings report: `uvc/DIM_LIGHT_FINDINGS.md`. The detailed per-camera report on
  the deployment runs is kept untracked at
  `uvc/logs/lab-docs/DIM_LIGHT_RESULTS_deployment_2026-11-25.md` for the user's lab docs.
- **The lab rig is taken back by the user** (2026-12-02, after usbload-run1). Run no camera
  script in any mode until the user hands it back explicitly. (Before: on loan to the camera
  developer from 2026-11-24; lent to me 2026-12-02 for the dev reviewer's two requests.)
- **Dev reviewer's requests (2026-12-02):** (1) committed USB payload per mode: DONE,
  `probe.py usbload`, log `uvc/logs/usbload-run1.log` (untracked). A, C and B at 640x480:
  800 B/microframe (alt 3) at both 640x480 and 800x600; B asked for 800x600 gets 1280x720,
  1600 B (alt 4); 3200 B per hub = 53 % of the 6000 B periodic limit, so reservation is not
  the limit. Lead: 800 B/uframe caps a frame at ~213 KB at 30 fps. Relayed by the user.
  (2) joint load with the camera developer's USB-clock probe: NOT RUN (developer
  unavailable; `probe.py load --leave 01141000` is ready). Offered instead: all eight
  cameras in the four-day layout, bare readers, 30-60 min (needs `load` to allow no
  --leave); offer ACCEPTED by the reviewer (2026-12-02) with requirements: loss by COUNT
  (received vs wire rate x elapsed; wire rates A 29.60, B 30.55, C 29.35; a 50 ms gap
  threshold miscounts host pacing skips as losses), shortfall per 10-min window, gap
  histogram in hand-over units labelled gaps, run record (time window, room lights, map),
  60 min, IN DAYLIGHT (the recorder's loss rose with daylight; a dark run is no evidence).
  Built and tested offline (2fe3e39). Command for when the user hands the rig back in
  daylight: `uvc/.venv/bin/python uvc/probe.py load 2>&1 | tee uvc/logs/load-run2.log`.
  Report afterwards: one page, count table first, windows second, gap histogram last;
  log and JSON stay in uvc/logs, uncommitted (gitignored).
  The user asked (2026-12-02) that the report include my caveats to the reviewer: the
  shortfall is only as accurate as the wire rates (0.25 fps off = ~0.8 points; the two kind
  C units read 29.3 and 29.6 fps in 3 s usbload reads, too short to settle), so compare the
  received-rate column; bare readers decode only (no encoding or writing, unlike the
  recorder); one hour cannot show a loss that builds over days; a count shortfall cannot
  say where below the process a frame was lost (camera, bus or macOS); the 213 KB/frame
  payload ceiling at 800 B/microframe is untested (frame sizes not visible via OpenCV).
- Lesson: when a request needs another person or tool, say so before preparing commands;
  explain third parties ("the developer", "the owner") in the user's terms.
- Operator instructions: `uvc/DIM_LIGHT_TEST.md` (unfrozen; mine to update; repo
  https://github.com/preinagel/ratrixcam.git, branch `uvc-prototype`). Deployment rigs are
  offline (wifi only for git pull); files come back on a thumb drive; do not tell operators
  how to transfer files.
- The user pushes; I never push. Everything up to 2ffa4dd pushed (2026-12-02).
- **Release 1.0 leaves exposure control out** (auto mode). Current deliverable: the
  read-only rig check, `uvc/rig_check.py` + `uvc/RIG_CHECK.md`; the user copies those two
  files to `dev`, and the dev coder adapts them (no changes needed on this branch for that).
  Rule: generic camera facts for ANY camera; clipping from each camera's observed histogram
  (pile-up rule), never a lookup table of tested models (also stated in
  DIM_LIGHT_FINDINGS.md). My one-off check scripts are not to be committed; describing the
  checks is enough.
- Rig test commands for operators: `uvc/test_commands_for_rigs.txt` (inventory, rig check
  empty / with animal / new camera model, optional dimsweep). Waiting for results:
  rig_check on a deployment rig (empty and with animal), inventory of the other deployment
  rigs (only one rig seen, all kind C), live A/B pile-up at 244-245 (needs the lab rig).
- CI (`.github/workflows/tests.yml`) runs only on dev/main pushes and PRs, not on this
  branch; the user said never mind about the offline_tests being collected by pytest.
- `/Volumes/data` access was granted for one test only (2026-12-02) and is over.

## Frozen reports (user, 2026-11-20)
- Branch `uvc-prototype` was pushed by the user (2026-11-20). The test results were exported
  to a documentation folder outside my scope.
- **From now on these are read-only: `uvc/REPORT.md`, `uvc/FRAME_DROPS.md`,
  `uvc/DIM_LIGHT_TEST.md`, and the existing logs in `uvc/logs/`.** Any further output that
  needs documenting goes into a NEW report file under `uvc/`, never an edit to these.
- This notes file is not a report; it stays mine to update.
- Exception, 2026-11-24: the user authorised overwriting `uvc/DIM_LIGHT_TEST.md` with a
  complete revised version (N/M camera counts, `--count M` command, third-line check, git
  pull for an existing clone). The separate corrections file was removed. The file is
  frozen again after that revision unless the user authorises another one.
  A second authorised edit, the same day: the clone command now names the repository,
  https://github.com/preinagel/ratrixcam.git. The user also checked step 2b
  (system_profiler SPCameraDataType) on the lab Mac: it works as described.
- **2026-11-25: `uvc/DIM_LIGHT_TEST.md` is permanently UNFROZEN** (user). It is mine to
  update; operators get updates with `git pull` on the branch. Changes that day: an
  "instructions have been updated → git pull" section at the top; step 4 says how long the
  run takes and how it ends; step 4 no longer implies the operator can see a picture (there
  is no display, and the probe serves none).
- Open item: step 2a's grep (`Camera:|Product ID|Location ID`) prints lines for every USB
  device, not just cameras (operator feedback, 2026-11-25). Fix the filter once the
  deployment's `dim-usb-cameras.log` is available; do not guess the format.
- 2026-11-25, second update: step 1 now installs Apple command-line tools (git), Homebrew
  and libusb itself (steps renumbered 1a-1f; the venv is 1f). "Rig owner" replaced by "the
  requester" (operators are the rig owners). Camera permission denial: fix in System Settings.

## Rig on loan = no camera scripts at all (user, 2026-11-20)
- Incident, 2026-11-20 15:53-15:57: while the rig was on loan to the developer, I ran an
  offline test of `uvc/reopen_delay.py` with stand-in cameras (`REOPEN_FAKE=1`). No camera was
  opened, but the developer saw processes named `reopen_delay.py hold --index 0` at 15:55:51.
  The user had approved the command trusting my rule, without being told it was offline.
- **While the rig belongs to someone else, run no camera script in any mode**, not even with
  stand-ins or test switches.
- Offline tests use a separate harness that replaces the cv2 module, so the script under
  test has no route to a real camera. Do not rely on a flag inside the script.
- Before any offline test, say plainly in the message that it is offline and why it cannot
  reach a camera.
- Wait for the user's explicit hand-back before any camera work.

## How the user wants to work
- **"Write to memory" / "update your memory" means: update this file, `uvc/NOTES.md`**, and
  commit it. It does not mean the Claude memory folder (that one is not writable here anyway).
- **I never run anything that opens or talks to a camera.** I write the command as a
  "RUN THIS:" fenced block (from `~/Desktop/ratrixcam-uvc`), with `2>&1 | tee
  uvc/logs/<sub-command>-<kind>-runN.log`. The user runs it and tells me; I read the log
  myself. Use a new log name per run: reruns must not overwrite.
- No viewer runs during probes: all visual evidence is printed as numbers (brightness, fps).
- Do not read files outside the clone (e.g. Desktop configs) without naming them and asking.
  Files under `uvc/` are mine to change without asking. Ask when unsure of the user's
  *intent* or of scope.
- Keep the shell's working directory at the clone root. Claude Code creates stray
  `.claude/.cc-writes` folders in whatever directory is current (it happened in
  `uvc/logs/` and `for_uvc_developer/`). Use absolute paths, not `cd` into subfolders.
- The user is not a USB specialist: give a plain-language bottom line first, details after.
- Report per kind, never pooled. Every streaming run must identify which kind is behind its
  index ("index N is kind K at port P"). Restore every control written, read it back, and
  record it in REPORT.md's Restored section.
- Commit after each change, one subject line plus the attribution line; never push. Do not
  commit the user's untracked files at the root: `camera_config_5.json`,
  `for_uvc_developer/`, `uvc_developer_frame_drop_investigation.md`.

## Rig (8 cameras, two hubs; all Arducam OV2710, Sonix vendor 0x0c45)
Port N = cv2 index N-1 = config entry N-1 (the recorder indexes in config list order; port
order confirmed by the user and by marker tests for ports 1, 2 and 4).

| Port | Location | Kind | Product | Name string |
|---|---|---|---|---|
| 1 | 0x01141000 | A | 0x6369 | USB 2.0 Camera (no serial) |
| 2 | 0x01142000 | B | 0x6366 | USB 2.0 Camera (SN0001) |
| 3 | 0x01143000 | A | 0x6369 | USB 2.0 Camera |
| 4 | 0x01144000 | C | 0x6366 | USB Camera (SN0001) |
| 5 | 0x00141000 | A | 0x6369 | USB 2.0 Camera |
| 6 | 0x00142000 | B | 0x6366 | USB 2.0 Camera |
| 7 | 0x00143000 | C | 0x6366 | USB Camera |
| 8 | 0x00144000 | B | 0x6366 | USB 2.0 Camera |

B and C differ only by name string. B has an extra H.264 stream and no 800x600. C's YUY2
640x480 is 15 fps, but it is always streamed as MJPEG.

## Technical facts established
- pyusb's `ctrl_transfer` silently claims the interface; Apple's driver refuses ("exclusive
  access"). The probe sends via `dev._ctx.backend.ctrl_transfer` on the device handle: works
  without root, with or without an AVFoundation stream.
- Exposure SET_CUR stalls in auto mode: write AE mode manual (1) first. Restore = manual,
  exposure and gain to GET_DEF, then AE mode to GET_DEF (8), and read back. Defaults:
  exposure 157 (A, C) or 156 (B); gain 0; AE mode 8; AE priority 0 (never changed).
- In auto mode, exposure GET_CUR returns the stored value, not the live AE exposure, so
  goal 1 (read exposure) fails that way.
- Settings survive stream start and stop; a replug resets them to defaults (all kinds).
- A process that streamed a camera before its replug gets 0 frames from that index after;
  a fresh process works from 3 s. The recorder relaunches in new processes, so it is fine.
- The wire format is always MJPEG (camera-side VS_COMMIT GET_CUR, 9+ reads); 800 B payload
  (alt 0x0320) at 640x480.
- Gain at 4 ms nearest auto, per camera's own scene: A 50, B 40, C none (4 ms is already
  brighter than auto for C at 352x288). Dim light is untested.
- Hook recommendation (REPORT.md): a supervisor pass by USB id and name string before each
  (re)launch, plus a read-back after the capture opens, reapplying on mismatch.

## Frame drops (FRAME_DROPS.md)
- Drop classes = kinds: A (views/ports 1, 3, 5) about 1 in 43 (spacing 42/41); C (4, 7) about
  1 in 32 (31/30); B (2, 6, 8) no periodic drop. Also seen one camera at a time, and in the
  probe (single-camera fps A 29.62, B 30.16, C 29.53).
- Gaps are exactly 2 grid slots (66 ms) on a 33.05 ms grid. Leading hypothesis (unmeasured):
  inside the camera, a sensor slower (~29.6 / 29.3 fps) than the USB-side frame grid
  (30.27), so an empty slot and no lost image. A Mac-side discard is not excluded.
- Definitive test: per-frame FID/PTS from the USB stream. It needs root plus a ctypes
  libusb isochronous reader on macOS (outside the brief; user's decision), or a Linux host.
  A cheap test (stopwatch in view; timestamp jump of 1 vs 2 periods across a gap) was
  suggested; the user has noted it elsewhere.
- **Resolved (developer's `avfoundation_probe_report_20261119.md`, root of the clone):**
  - No frame is lost on the Mac: the AVFoundation USB-clock stamps are uniform with no hole.
  - Each kind runs at its own wire rate (A 29.60, B 30.55, C 29.35). The beat is in the
    host's delivery pacing.
  - My "empty slot on the camera" hypothesis was withdrawn (FRAME_DROPS.md section 7).
  - The FID/PTS root/Linux test is dropped.

## Dim-light test on a deployment rig (prepared 2026-11-19)
- It must run on a deployment rig: the lighting cannot be reproduced in the lab. Each camera
  has its own lamps, IR-pass filter and light-scatter hood. The kinds there are unknown,
  probably A and C.
- **Report measurements only (luminance, noise, clipping, fps). Never judge whether an
  image is "usable"**: the downstream analysis team makes that assessment.
- Tooling:
  - `probe.py dimsweep` runs over indices 0..N-1 with every target kind as a candidate, at
    640x480 @ 30.
  - `gainsweep` now sweeps only the identified camera, with `--exposure` and `--kind any`.
  - Reader adds luminance Y statistics: mean, p1/p50/p99, temporal noise, snr, saturated %,
    black %.
  - Identification is relative only. The dark marker passes when brightness falls below
    0.45 x the baseline, and needs a baseline of 18 or more. Below 18 it uses a bright
    marker instead: 100 ms at maximum gain, passing at 1.5 x the baseline and +6 or more.
    `--marker dark|bright` forces one. The marker's restore is in a finally block (critic,
    2026-11-19), so a Ctrl-C mid-marker cannot leave a camera black.
  - Sweep exposures 2, 3, 4 and 10 ms (user, 2026-11-19); 10 ms warns as not under 5 ms,
    which is intended. About 2 min per camera.
  - Output labels the lab port numbers "lab-rig port"; the USB location is the reliable
    identifier on any Mac.
  - Lab hardware tests DONE 2026-11-19:
    - gainsweep-brightmarker-lab-run1: the bright marker works, and 100 ms is accepted
      (10 fps while set).
    - dimsweep-lab-run1: index k = port k+1 for all 8; all restored; MJPEG; 0 failed reads.
    - Found: the `at_max` clipping column missed the A/B pile-up at 244-245. It was
      replaced by ge240/ge250, confirmed on hardware 2026-11-20 (gainsweep-clipcheck-lab-run1,
      kind B port 2: ge240 0.14% -> 85%). All 8 cameras were restored, read back OK.
    - Found: kind C port 7 needs gain where port 4 needs none. The "kind C: no compensation"
      finding was port 4's scene; corrected in REPORT.md.
    - Found: for B and C port 7, 10 ms at gain 0 equals auto within 1%, so auto likely runs
      at about 10 ms in this light (inference).
  - Waiting for the user's review, then the user pushes `uvc-prototype`.
  - libusb is found at /opt/homebrew, then /usr/local, or via UVC_LIBUSB.
- Operator instructions: `uvc/DIM_LIGHT_TEST.md`. REPOSITORY-ADDRESS is a placeholder for
  the user.
- The user: ~/Desktop/temp is NOT a real recorder check, because users choose any temp path.
  Operators are simply told the recorder must not be running. The probe's guard stays as an
  extra (brief rule).
- The user plans to push the branch to GitHub so that the deployment Mac can clone it. I
  never push.

## Reopen-delay experiment (COMPLETE 2026-11-24; results and conclusion in uvc/REOPEN_DELAY.md)
- Findings:
  - No delay-dependent stall from 1 s on: 105/105 reopens alone, A/B 70/70 under load,
    15/15 after SIGKILL.
  - Kind C under load: about 6% of sessions give ~0.8 s of frames, then none; a new session
    clears it.
  - One 34-min dead stream (kind B) after an in-process release with a reopen ~1 s later;
    not reproduced (arm not run).
- Arms 3 and 5 and the in-process-release arm were skipped by the user's decision.
- The soak-test log analysis belongs to the camera-dev session, not to me (user, 2026-11-24).
- Plan, rulings and RUN THIS commands: `uvc/REOPEN_DELAY.md` (the results go there too).
  Tool: `uvc/reopen_delay.py`. Offline test: `uvc/offline_tests/test_reopen_logic.py`
  (fake cv2, no processes, no USB).
- Order: short alone, short load, long alone, kill alone. Long with load only if long alone
  differs from short alone.
- Stalled = under 230 frames in the first 10 s after the open returns; then watch to 60 s.

## Rig state and pending work
- Rig state: every camera written to was restored to its own defaults and read back OK
  (last: persist-C run 2, 12:33:47). The rig was on loan to the camera developer after that.
- Pending runs, when the user returns the rig (commands are in the conversation and in the
  probe header). If the developer moved cameras, ask for the new port layout first.
  - DONE 16:14-16:18: kind C at 640x480 (q1-C-run2, gainsweep-C-run2, persist-C-run3).
    The answers are the same as at 352x288: MJPEG, 29.3 fps, no compensation needed at
    4 ms, reverts on replug, no stall. Restored and read back OK. REPORT.md is updated.
  - Give run commands one at a time, each with `cd ~/Desktop/ratrixcam-uvc && ...` (the
    user's request);
  - Leave about 1 min between runs on the same camera. A quick reopen after another
    session closes can give almost no frames (developer's open question 3). That is the
    probable cause of the persist-C run 1 stall, 8 s after gainsweep-C.
  - `soak --minutes 20` is deferred, not needed unless a stall recurs after a pause.
- Open questions in REPORT.md:
  - dim-light compensation (no kind; needs the rig in recording light; the user's call).
    The deployment rigs are in another building, with kinds unknown: probably A and C,
    likely no B. The user will do the dim-light test after the known issues are settled;
    it should identify each kind there first;
  - replug run 1's lost marker (kind A, covered by the read-back-and-reapply hook);
  - (the C 640x480 reruns are done; no per-kind gap remains for Q1-Q3).
  - Still untested: settings rewritten after a replug surviving the relaunch's first stream
    start, on kinds B and C (tested on kind A only).
- `uvc/camera_config_5.json` is the probe's own config copy: all 8 entries at 640x480 @ 30
  (C entries moved from 352x288 to 640x480 at the critic's recommendation).

## Dim-light test v2 (2026-11-25)
- `probe.py dimsweep` writes everything into `uvc/results/dim-YYYY-MM-DD-HHMMSS/` and zips
  it at the end, also on Ctrl-C or an error: dim-sweep.log, notes.txt (4 questions at the
  start; `--no-notes` skips), usb-devices.txt, cameras.txt, and per camera
  `index<N>-0x<loc>/` with PNG stills (auto before/after, each exposure at gain 0/50/100),
  two consecutive frames (`_auto_pair1/2.png`) and a 3 s clip (re-encoded MJPEG q90).
  Picture errors are logged as PICTURE NOT SAVED and never stop the sweep or restore.
- Ran cleanly on a deployment rig (8 kind C) on 2026-11-25; the real VideoWriter worked.
  Offline test: `uvc/offline_tests/test_dim_outputs.py` (18 checks).
- Analysis tools: `uvc/dim_results.py` (log -> tables), `uvc/pair_analysis.py` (frame pairs,
  PNG decoded without OpenCV).
- General findings in `uvc/DIM_LIGHT_FINDINGS.md`. Next useful run: with an animal in view,
  and exposures under 2 ms for bright views (`--exposures 5 10 20 50`).

## Rig check draft for the dev branch (2026-12-02)
- User decision: exposure control is left out of release 1.0 (auto mode until good settings
  can be chosen). The dev branch asked for draft code for a read-only rig check, items
  1 (inventory) and 2 (image check in auto) only, using nothing beyond the standard
  library, OpenCV and numpy.
- User's design rule (2026-12-02): a generic tool reports facts about ANY camera; no
  thresholds or logic hardwired to the three models we happen to have. Knowledge of tested
  models is annotation only (A and C tested and validated; B tested, not recommended).
- `uvc/rig_check.py`: inventory from `system_profiler` text (name, vendor:product, serial,
  USB location; expected OpenCV index = sort order of SPCameraDataType Unique IDs, which
  matched the marker identification on 16 cameras on two rigs; untested with webcams or
  built-in cameras present). Image check in auto: fps, Y stats, noise, 256-level histograms
  of Y and of each colour channel (full in --json; coarse with --hist), and top/bottom
  pile-ups found from the histogram alone (`pile_up`; parameters at the top of the file).
  No control writes, no USB library, no ~/Desktop/temp refusal (prints a reminder).
- Pile-up rule checked on the deployment PNG stills (files only, kind C): finds 253-255 where
  pixels clip, none on unclipped pictures, black floors at 0-10. Fixed: share counts all
  pixels at/beyond the pile-up's inner edge; a pile-up must lie in its own half of the
  levels. The A/B pile-up at 244 is covered only synthetically (no A/B pictures exist).
- Offline test: `uvc/offline_tests/test_rig_check.py` (synthetic reports and histograms,
  fake cv2; 27 checks). Not yet run on hardware (lab rig on loan).
- 2026-12-02: the user gave read-only access to /Volumes/data FOR THIS TEST ONLY (lab rig
  soak recording, 2026-11-24 18:03 to 2026-11-25 18:03; per-minute MP4s, view1-8 = ports
  1-8; the run's fps calibration fingerprints the kinds: A 29.586, B 30.536, C 29.353 fps).
  Do not read that drive again without new permission. Sampled one frame/hour/view
  (overlay rows excluded): recorded ceilings A ~242, B ~237-239, C ~252-253; small clipped
  areas borderline in compressed video; two false mid-range floors -> pile-ups now limited
  to within 32 levels of the range end (EDGE). General write-up: `uvc/RIG_CHECK.md`.
