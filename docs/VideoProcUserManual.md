<h1> videoProc </h1>

**videoProc** is a set of tools to process a **Save Drive** after a ratrixCam recording session. It entails two separate procedures:

- Compression: the program `compress_drive` compresses every video listed in the session manifests and saves the compressed versions, along with all the run's metadata, in standard paths at the archive destination. This program does not delete anything.

- Confirm and Delete: the program `confirm_and_delete` re-checks that a valid compressed copy of each video exists at the archive, along with all the run's metadata files, before deleting the originals to clear the SSD for re-use.

Both are called through the wrapper program `process_ratrixcam_output`, and save their own log files to the destination archive for data provenance.

> [!IMPORTANT]
> Compression of a week's videos can take days; confirmation before deletion can take hours. Therefore if you plan to record continuously on the camera machine, you will need to use another computer for compression. Any computer that runs Python will do, but these instructions assume you use another Mac and the SSD drives are APFS formatted. 

- [1. Basic Instructions](#1-basic-instructions)
  - [1.1. Preparing](#11-preparing)
  - [1.2. Compression](#12-compression)
  - [1.3. Confirm and Delete](#13-confirm-and-delete)
- [2. About Motion Detection](#2-about-motion-detection)
- [3. Optional Settings](#3-optional-settings)
  - [3.1. Compression optional settings](#31-compression-optional-settings)
  - [3.2. Confirm and Delete optional settings](#32-confirm-and-delete-optional-settings)
- [4. videoProc metadata](#4-videoproc-metadata)
  - [4.1. Metadata folders](#41-metadata-folders)
  - [4.2. Files in compression run metadata folders](#42-files-in-compression-run-metadata-folders)
  - [4.3. Files in confirm run metadata folders](#43-files-in-confirm-run-metadata-folders)

## 1. Basic Instructions  
The recommended workflow is to plug a **Save Drive** SSD directly into the compression computer after removal from a rig. This minimizes the number of transfers and avoids ever transferring large raw video files.  If necessary, one can transfer the entire SSD contents to a folder on some other media, and then use the folder's path as the `<drive>` path.

### 1.1. Preparing
Both tools are run from a terminal, from the `videoproc/` folder of your clone of this repository. They need `ffmpeg` on PATH and Python 3 with `opencv-python` and `numpy`. The source folder and the destination (archive) folder must both exist. 

<details>
<summary>Installing ffmpeg</summary>

- To check if ffmpeg is already installed and on PATH, type `which ffmpeg`. 
If it prints a path, it's on PATH. To verify it has the required encoder, type: 
    ```
    ffmpeg -hide_banner -encoders | grep libx264
    ``` 
    One line mentioning libx264 means it's there.  

- If ffmpeg is not installed, here's how to install it with Homebrew:
  - Check if Homebrew is installed with `brew --version`. If it prints a version number, it's installed. If not, install it with 
      ```
      /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
      ```
      The installer asks for the administrator password and installs Apple's Command Line Tools if they are missing. At the end it prints two lines headed "Next steps" that add Homebrew to the PATH; **they must be run as printed**.  
  - Install ffmpeg with `brew install ffmpeg`.
    Homebrew's ffmpeg is built with the x264 library, so the libx264 encoder videoProc uses is included without any option.

</details>

### 1.2. Compression 

*This description assumes the source folder contained only one ratrixCam run.*

Attach a **Save Drive** to the computer, open a terminal, and type:

```
cd <ratrixcam>/videoproc
python3 process_ratrixcam_output.py compress <drive>  <destination>
```

- `<ratrixcam>` is the full path of your clone of the repository
- If your **Save Drive** is named `data`, `<drive>` is `/Volumes/data/`.  If the contents of a drive have already been transferred to some other media, `<drive>` is the top folder of the SSD, the one containing ratrixcam_run_metadata. 
- `<destination>` is the root of your archive path.

It prints its settings, and then waits for you to press `ENTER` before starting.

It then compresses every video clip listed in the manifests and saves the compressed version to the path:

```
<destination>/<subject>/<study>_<subject>_<view>_<YYYYMMDD>/<subject>_<view>_<YYYYMMDD>_<HH-MM-SS>.mp4
```

The frame-time file of each video travels alongside it. 

The camera's run metadata folder is also transferred to `<destination>/ratrixcam_run_metadata/<run id>/`. Recall that any stray files or folders found in the **Temp Folder** at the end of the camera run were saved in that run metadata folder.

A full 4TB drive can take days to process. While processing, the terminal reports its progress per clip, and it saves its outputs to a new folder within `<destination>/videoproc_run_metadata/`.

When complete, it prints a summary of the run, including the number of files transferred and any files flagged for human review, with the path of the file listing them. 

> [!IMPORTANT]
> Review at least the flagged cases before deleting the original files.

> [!TIP]  
> If a good compressed version of a clip is found already at its destination in the archive, it is skipped and reported as `already_done`. Thus, re-running `compress_drive` on an already-processed drive is fast and safe.

<details>

<summary><strong>Multiple camera runs in one source folder</strong></summary>

If `<drive>` holds more than one camera run, it attempts to process all of them. Each camera run is handled independently as its own compression run, as described above. If a run cannot be processed it is skipped, but its run metadata folder is still copied to the archive. At the end, it reports the number of runs not processed, lists skipped runs if any, and states the number of runs that were processed.

</details>

<br>

<details>

<summary><strong>How exception cases are handled and logged</strong></summary>
<br>

| Source | Destination | Result | Status | Flagged |
| ----------- | ----------- | ----------- | ----------- | ----------- |
| not found on drive | not checked | nothing written | `missing_source` | **yes** |
| cannot be opened | nothing there | nothing written | `invalid_source` | no |
| cannot be opened | cannot be opened | nothing written | `invalid_source` | no |
| cannot be opened | valid, compressed | nothing written | `invalid_source` | no |
| cannot be opened | valid, **raw** | nothing written | `invalid_source` | **yes** |
| valid, raw | nothing there | compress or copy | — | — |
| valid, raw | cannot be opened | compress or copy; the broken file is replaced | — | — |
| valid, raw | valid, frame count **differs** | nothing written | `collision` | **yes** |
| valid, raw | valid, compressed, frame count matches | skip unless `--overwrite_compressed` | `already_done` | no |
| valid, raw | valid, raw, frame count matches | skip unless `--overwrite_raw` |`raw_at_destination` | **yes** |
 
* In any case where it tried to write a compressed file to the destination but the file it just wrote is found to be invalid (missing, empty, cannot be opened, wrong frame count) the bad file is left at the destination, and it is flagged as `output_invalid`.
* A valid source file that is itself already compressed is copied byte-for-byte under any condition where a raw file would have been compressed, unless `--recompress` option is used. If `--recompress` is passed, a compressed source file is handled exactly as a raw source file. A second compression pass of an already-compressed file is generally a bad idea. This option exists for two emergency situations: (a) the raw file has been lost, but the compressed one is too large to keep and of high enough quality that a re-compressed one is worth having; or (b) the source file format doesn't match the codec of a ratrixCam raw video file but it actually is a raw video (from another recording source). 
* See [Optional Settings](#options) for ways to alter some of these behaviors.  

</details>

### 1.3. Confirm and Delete
*This description assumes the source folder contained only one ratrixCam run.*

When a folder has been compressed and the archive has been backed up, open a terminal and type:
```
cd <ratrixcam>/videoproc
python3 process_ratrixcam_output.py confirm --delete <drive> <destination>
```

The tool proceeds in steps:
1. First it runs the checks that are fast on every video file in the manifests: verify a copy exists at the destination, it opens, it is compressed (not raw), its frame count equals the original's, and it is at least `--min_age_hours` old (default 24 hours, so that a nightly backup has had time to run). If anything fails these checks, the run stops with `REFUSING to delete` and states why. 
2. If all the fast checks clear, then each video on the archive is fully decoded to check for corruption in the compressed version. (For a folder with a week's worth of video from 8 cameras this could take 2-7 hours).
3. A summary is printed, and you are asked to type `DELETE` to delete the originals.  If you type anything else, the run aborts with nothing deleted. Deletion removes the original raw video files from the source drive. Their associated frame-time files are also removed as long as the copy at the destination matches; otherwise they are kept and this fact is logged. A clip already missing from the source doesn't block deletion of the others.
4. If you typed `DELETE` for the videos - or if there were no videos to delete - it will then check if the  ratrixCam run metadata folder copied to the destination matches the source byte-for-byte, and verify that all the run's clips are gone from the drive. If so, you are asked to type `DELETE` again to delete the original metadata folder. Otherwise the folder is kept and the reason is printed.
5. Finally it reports if any other files were left behind. If there are any that look like ratrixCam files, it asks if you want a list of the leftover files saved on `<drive>`, requiring a y/n response. Files that don't look like ratrixCam files are only counted on the terminal.
6. A complete record of the run is saved in a new folder within `<destination>/videoproc_run_metadata/`.

> [!CAUTION]
> `DELETE` is permanent: the files don't go to the Trash, so they can't be recovered from the drive. After that, the archive copy is the only copy.

> [!TIP] 
> To see what the tool would decide without deleting anything, run without `--delete` (add `--decode` to include the decode pass).

**Partial Delete Option**<br>
If the source drive or folder fails the pre-check because of problems with a subset of videos, but you want to delete the videos that passed the check, you can run the command with `--delete_partial` option. This will process the videos that passed as described above, leave the failing videos behind along with the metadata folder. See [Optional Settings](#options) for ways to override specific checks.  

<details>

<summary><strong>Multiple camera runs in one source folder</strong></summary>

If `<drive>` holds more than one camera run, it attempts to process all of them. Each camera run is handled independently as its own confirm run, as described above, with two separate `DELETE` prompts, except that the leftover file check waits until all camera runs have been processed.

By default the program waits for `Enter` between the camera runs, so that users don't miss the terminal reports of each run. To override this use the `--no_pause` option. If a run cannot be processed it is skipped. 

At the end, it reports the number of runs not processed, lists skipped runs if any, and states the number of runs that were processed. Finally, the leftover file check is run. If there are any ratrixCam-like leftover files, it asks if you want a list of the leftover files saved on `<drive>`, requiring a y/n response.

</details>

<br>

**How exception cases are handled and logged**<br>
The log saved by a confirm run uses the same table as the compression run in report-only form, and adds the additional statuses:`not_at_destination`, `destination_invalid`, `too_recent` and `decode_failed`. A file is deemed deletable only if its status is `already_done` after the age gate and the decode check.

## 2. About Motion Detection
Under home cage filming conditions, the subject(s) may be asleep or not moving much of the time. In some setups, some cameras sometimes have no subject(s) in their field of view. If only the video clips containing moving animals are of interest to the study, **videoProc** can run a motion-detection check on each clip, reserving the high-quality compression settings for videos with above-threshold motion. This can dramatically reduce the archive size. Rather than deleting videos with below-threshold motion, a highly-compressed version is saved for the record.  

**How it works** <br>
With motion detection on (see optional settings below), the compression tool samples every tenth frame of a clip at reduced resolution, subtracts a running background, and records the fraction of pixels that changed. The clip's motion score is a high percentile of those frame values; if this reaches a threshold value, the clip is classified as containing motion and encoded at the CRF setting specified in the manifest (as set in the camera config file). Otherwise, the clip is classified as no-motion and aggressively compressed (CRF 40). Any clip that is too short for the motion detection algorithm is compressed as if it has motion.  With motion detection on, per-clip motion statistics are saved in the compression log file for all clips regardless of other settings.

**Calibrating settings** <br>
The threshold and percentile that distinguish moving animals from background noise are specific to the cameras, lighting, environment, and animals. In our test environment, 99.9th percentile and 0.001 threshold worked well, but *every setup will need its own calibration*. To do this, turn motion detection on but leave the default motion threshold at 0.  This will compress everything at the CRF specified in the config file, but also perform the motion analysis and record the motion values per frame (`motion_timeseries.csv`) in its metadata output folder. Use those data to choose candidate motion detection settings.  

To test candidate settings, turn motion detection on, and leave motion review on (the default). In this mode every clip classified no-motion leaves a still of its highest-scoring sampled frame in the run's `no_motion_stills/` folder, named for the clip and the frame number; per-frame time series are not saved but overall statistics of the clip are saved in the compression log. A clip in which even one sampled frame reaches the threshold is listed in `motion_review.csv` with its peak score and still, keeps its full motion time series, and is reported in the run summary. These are the clips most likely to hide a brief visit by the animal that would be missed by these criteria; look at the stills, time series, or raw clips to check. If classifications are wrong, re-run with different settings, either saving to a different destination, or using the `--overwrite_compressed` setting.

Once you have chosen motion detection threshold and percentile settings for your setup, you can optionally turn off motion review to stop saving `no_motion_stills/` and `motion_review.csv` files; in this mode it will keep the full motion timeseries of all clips, regardless of classification.

<details>

<summary><strong>Note about clip duration</strong></summary>

Note that motion detection selects compression settings at the clip level. Thus the archive footprint is sensitive to clip duration. A brief episode of motion triggers high fidelity compression of its entire video clip, even if most of the clip is devoid of activity. On the other hand, motion detection is not statistically robust in short clips, such that threshold and percentile settings chosen to avoid false negatives will have many false positives, also leading to wasted archive space. The goldilocks clip length will be unique to each study depending on the environment, camera angles, species, and behaviors.

</details>

<br>

> [!CAUTION]
> A clip encoded at the no-motion setting (CRF 40) cannot be re-analysed for motion afterwards: compression artifacts dominate the detector's signal, and fine detail is gone for visual inspection too. In our hands, videos encoded at CRF 30 preserve motion traces only roughly; those encoded at CRF 25 preserve them well.  

<a id="options"></a>
## 3. Optional Settings
For deviations from defaults, there are several command line settings.

### 3.1. Compression optional settings
These are the optional flags for `process_ratrixcam_output.py compress`
 
|    Argument    | Default | Description |
|   -----------  | ----------- | ----------- |
| `--studyname S` | taken from camera config file | prefix for archive folders (overrides prefix used in source folders, for all camera runs in source)|
| `--subject_prefix P` | taken from camera config file | prefix before subjectID in folder and file names (overrides prefix used in source, for all camera runs in source) |
| `--n_threads` | `4` | threads given to ffmpeg (suggested: core count minus one) |
| `--compress_spd` | `veryfast` | ffmpeg preset; slower presets give smaller files for the same quality |
| `--overwrite_raw` | off | if a raw (uncompressed) video found at the destination, replace with the compressed copy |
| `--overwrite_compressed` | off | if a compressed video found at the destination, replace with freshly compressed copy|
| `--motion_detection` | off | analyse each raw clip for motion and compress motionless clips much more strongly; also saves per-frame motion values. Off: every clip is encoded according to the camera policy in force |
| `--motion_percentile` | `99.9` | with motion detection: percentile of the per-frame motion values used as a clip's motion score |
| `--motion_threshold` | `0` | with motion detection: a clip whose score is at or above this counts as having motion. 0 treats every clip as motion while still recording the motion values |
| `--motion_review` | on | with motion detection: save the highest-scoring frame of every no-motion clip as a JPEG in the run's `no_motion_stills/` folder, flag no-motion clips in which even one sampled frame reaches the threshold (`motion_review.csv`), and keep the per-frame motion values only for motion clips and flagged clips. `--no-motion_review` turns it off: no stills, no flags, motion values kept for every clip |
| `--recompress` | off | re-compress files that are already compressed at the source (so they are twice-compressed), instead of copying already-compressed files to destination as-is. Generally not recommended |
 
### 3.2. Confirm and Delete optional settings
These are the optional flags for `process_ratrixcam_output.py confirm`

|    Argument    | Default | Description |
|   -----------  | ----------- | ----------- |
| `--studyname S` | taken from camera config file | must match what was used for compression |
| `--subject_prefix P` | taken from camera config file | must match what was used for compression  |
| `--delete` | off | after the checks, delete originals from source (asks you to type `DELETE`) |
| `--delete_partial` | off | with `--delete`: proceed even if some files could not be verified (they are left in place). Without it, any unverified file blocks all deletion |
| `--decode` / `--no-decode` | on with `--delete`, else off | fully decode every archived copy with ffmpeg |
| `--min_age_hours` | `24` | if destination file modified more recently than this, original is not yet deletable — a weak condition intended to allow time for archive to be backed up. Fragile.|
| `--no_pause` | off | Doesn't wait for Enter between runs; default off waits. | 


## 4. videoProc metadata
### 4.1. Metadata folders
Every compress or confirm run creates its own folder under the archive root:

```
<archive root>/videoproc_run_metadata/<run_id>/
```

`run_id` is `compression_<date>_<time>_<random>` for `process_ratrixcam_output.py compress` runs and `confirm_<date>_<time>_<random>` for `process_ratrixcam_output.py confirm` runs. The folder is created at the start, so even an interrupted run leaves a record.

In addition `<archive root>/videoproc_run_metadata/index.csv` gains one line per run (run id, subjects, date range, stream and file counts). Appends to it are locked so runs from several computers can share one archive. 

<details>

<summary><strong>Caveats on index.csv locking</strong></summary>

At issue is how multiple users on different computers can append to the same index file without interference.

Before appending its line to `index.csv`, a run creates a lock file next to it. That creation fails if the lock file already exists, so another run waits and retries for up to 5 minutes. After re-trying for 5 minutes the run gives up (fails to append its entry to the index), prints a WARNING saying so, and carries on normally. A lock older than 10 minutes is treated as left behind by a crashed run and removed.

Will it work? Typically a run only locks the file for a few msec, so the risk of collision is small; and this lock will typically suffice as a fallback. However, whether this is strictly safe on a network share depends on the file server honouring that exclusive creation, which we cannot guarantee.

If this mechanism ever fails, only index.csv is affected. Each run's own folder is the full record, and the following terminal command rebuilds the index from those folders:

```
cd <ratrixcam>/videoproc
python3 rebuild_index.py <destination>
```

</details>

### 4.2. Files in compression run metadata folders

| File | Contents |
| ----------- |  ----------- |
| `terminal.log` | a copy of the terminal output including the end-of-run summary  |
| `summary_by_subj_and_view.csv` | Summary per camera stream: earliest and latest date, # clips in manifest |
| `compression_log.csv` | one row per file considered: `input_path`, `output_path`,`subjID`,`view`, `start_time`, `status`, `action_item`, `skipped_reason`, `error`, `motion_perc`, `found_motion`, `motion_detection_time`, `fract_frames_exceeding`, `motion_max`, `n_frames_over_threshold`, `motion_review_flag`, `crf`, `compression_ratio`, `compression_success`, `compression_time`, `valid_output`|
| `action_items.csv` | the subset of rows of `compression_log.csv` flagged for human review |
| `motion_timeseries.csv` | with `--motion_detection`: one row per motion clip and per flagged no-motion clip (every compressed clip with `--no-motion_review`): `clip_filename`, `motion_values` (space-separated, one value per sampled frame, 4 significant digits) |
| `no_motion_stills/` | with motion detection and review: one JPEG per clip classified no-motion: the sampled frame with the highest motion score, `<clip>_frame<N>.jpg` (0-based within-file frame number, not the overlaid frame number) |
| `motion_review.csv`  | with motion detection and review, only if any clip qualified: one row per no-motion clip with at least one sampled frame at the threshold: `clip_filename`, `output_path`, `motion_max`, `n_frames_over_threshold`, `motion_perc`, `peak_frame_number`, `still_path` |
| &nbsp; | &nbsp; |
 
### 4.3. Files in confirm run metadata folders 
| File | Contents |
| ----------- |  ----------- |
| `terminal.log` | a copy of the terminal output including the end-of-run summary  |
| `summary_by_subj_and_view.csv` | Summary per camera stream: earliest and latest date, # clips in manifest |
| `inspection_log.csv` | one row per file considered: `input_path`, `output_path`,`subjID`,`view`, `start_time`, `status`, `action_item`, `skipped_reason`, `error`, `motion_perc`, `found_motion`, `motion_detection_time`, `fract_frames_exceeding`, `motion_max`, `n_frames_over_threshold`, `motion_review_flag`, `crf`, `compression_ratio`, `compression_success`, `compression_time`, `valid_output`, `source_codec`, `destination_codec`, `destination_mtime`, `age_hours`, `size_ratio`, `decode_ok`, `deletable`|
| `action_items.csv` | the subset of rows of `inspection_log.csv` flagged for human review |
| `deletion_log.csv` | if anything was deleted: one row for each item deleted (clip, frame-time file, or metadata folder), with columns `input_path`, `output_path`, `input_size_bytes`, `deleted_at`|
| &nbsp; | &nbsp; |

> [!NOTE] 
> The inspection log contains all the columns of the compression log, plus extras. Twelve of the shared columns are only filled in compression logs, and are always empty in inspection logs:  
> - the motion columns: `motion_perc` through `motion_review_flag`;
> - `crf`, `compression_ratio`, `compression_success`, `compression_time`, `valid_output`.