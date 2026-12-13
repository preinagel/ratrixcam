
## 1. Overview
<img align="right" width="350" src="./img/RatcamIcon.png"> The ratrixCam system is an inexpensive, bare-bones open-source hardware and software package designed to record video 24 hours a day 7 days a week for at least 1 week continuously, with the minimum possible frame drops within videos or gaps between videos. It was developed for in-home-cage animal behavior monitoring, and many details are specifically optimized for this application. The code provides a minimal graphical user interface that allows the user to monitor the camera status and session statistics during the run. The code is currently verified to support up to 8 cameras streaming at 30fps, 640x480p. 

**System Operation in Brief**
- Attach an empty SSD drive 
- Launch software  
  Camera images & status are displayed while recording 
- Every week or so:
  - Click "Stop Recording"
  - Swap out full SSD drive for empty one
  - Relaunch cameras
  - On another machine, compress and transfer videos from SSD to permanent location

## 2. Operation Instructions in Detail  
Before proceeding, follow SetUpInstructions to install the repo, mount temp and data drives, and calibrate cameras. (The cameras will launch without the calibration for testing purposes, but it's important to calibrate before collecting real data). The instructions below assume the default paths and file names.

### 2.1. Edit config file (first session)
The first session for a new study, launch the config editor one of three ways (assuming you have installed the repo at ~/Desktop/ratrixcam):
- Open a terminal and type
  ```
  cd ~/Desktop/ratrixcam && python3 gui/config_editor.py
  ```
- Open config_edit.applescript in the script editor (edit the path if necessary) and click "run". 
  *From the script editor, you can export as "Application" to create a clickable launcher*
- Double click the config editor launcher, if already created

>[!TIP]<small> It is highly recommended that you use the config editor rather than hand-editing the json file. The editor has guardrails to protect against typos and to ensure config files are valid. The camera code does not check or enforce those requirements.</small>

Edit the config fields for the new study (typically fixed for all sessions in a study)
* Config file name: default ~/Desktop/camera_config.json; choose a unique name if you will have more than one study
* Machine name: the network name of the machine will appear as a default option; click "Add new" if you wish to use a different nickname for the machine.
* These labels are meant to be fixed for the duration of a study. They appear in video folder and/or file names and on video frame overlays; 2-8 characters recommended.  
  * Study Label: a short string/acronym identifying the overall study
  * Subject prefix: a short string preceding subject IDs (e.g. 'subj','mouse','rat'...)
* Settings that apply to all cameras:
  * Clip length: the continuous video recording is saved in short clips for ease of handling. For data collection 600s clip is recommended; 60s is convenient for testing a rig quickly.
  * Save drive folder: where videos will be saved during the run. For data collection a removable external SSD is recommended. For testing, a folder on the desktop works.
  * Temp folder: this is where videos temporarily stream to before files are saved on the save drive. This must be physically on the internal hard drive; a folder within a virtual volume is recommended (See SetUpInstructions). The specified folder must either be non-existent or empty.
* Camera settings, assigned to the cameras in order of the hardware ID (see SetUpInstructions). Add a camera for each camera on your rig, up to N=8.  
  * Subject: the subject ID; included in folder names, filenames, and frame overlays
  * View: the viewpoint of camera; included in folder names, filenames, and frame overlays
  * Position: where you want the camera's live view to appear on the display (no effect on the recorded data)
  * CRF: compression setting (see VideoProcUserManual for details)
  * FPS: nominal frame rate; 30 FPS has minimal dropped frames
  * Resolution: 640x480 recommended; anything higher drops frames 
  
> [!TIP]
> <small>
> The cameras will not launch unless the number of connected cameras is exactly the number the config file specifies. If your mac has a webcam or built-in camera it counts as one of the cameras; disable it if you do not intend to record from it as one of the camera feeds.
> </small>
 
### 2.2. Launch camera software
At run time, the cameras can be launched three ways:
- Open a terminal and type
  ```
  cd ~/Desktop/ratrixcam && python3 ratrixcam_IO.py -c ~/Desktop/camera_config.json
  ```
- Open cam_start.applescript in the script editor and click "run"
- Double click the launcher exported from the script editor

When a recording session starts it launches Ratrixcam Viewer in a browser window. This window passively displays the camera feeds and session status information. As each camera connects, its current view will start to update in the display; it may take 15-60 seconds for 8 cameras to start. This example shows the display for a two-camera test rig. The "Layout" button near top left toggles between strict layout (preserves empty spaces on the grid) and compact (fills available space to the extent possible).
<br><img src="img/startupviewer.png" alt="example display" width="300" style="margin-right: 20px;"> 
<img src="img/ExampleCameraDisplay_2cams.png" alt="compact display" width="300"> <br>

> [!TIP]
> <small>The first time you test a new config file or camera setup, verify that the labels you have assigned match the actual subjects and views of the cameras. If not, either move the cameras to the correct USB port or change the order of entries on the list to match the cameras. Although these labels are stable, it is best practice to visually verify them every run. If labels are wrong, the wrong information will be embedded in folder and filenames, manifests, metadata, and printed on every video frame.</small>

Move the terminal window to where you will be able to watch the messages that scroll by, and watch for warnings:<br><br><img src="img/startupterminal.png" alt="example terminal" width="400"><br>

The button to stop the cameras appears in a separate window; in the dock it looks like a Python icon:
<br>
<img src="img/controlwidget.png" alt="stop button" width="150" alignment="left" style="margin-right: 20px;"> 
<img src="img/pythonicon.png" alt="python icon" width="30" alignment="right"> 

### 2.3. What happens during a run
Once launched, the system can record continuously indefinitely, until the storage media is full. During the run, the Ratrixcam Viewer will update each camera’s view periodically (by default once per second). Each video stream will be saved as many separate, short video files (“slices”), whose duration is specified by the Clip Length setting in the config file. 

The video files are organized in folders on the Save Drive labeled by study, subject, view, and date, and each file is named by subject, view, date, and time. Each camera writes its own manifest file in the run metadata folder listing all the clips it saved along with basic information about each clip:<br>
<img src="img/manifestsample.png" alt="example manifest" width="350" alignment="left"><br>
 
The rate of data accumulation depends on the number of cameras, resolution, and frame rate, as well as the lighting conditions, amount of texture and clutter in the fields of view, and the amount of animal movement. We designed and tested the system for week-long continuous recordings from 8 cameras at 640x480 resolution, 30fps, recording rats in home cages under strong infrared illumination in infrared mode. Under those conditions we found that a 4TB external SSD drive was sufficient to hold one week of video output. Your mileage may vary.

>[!TIP]<small>Our target 1-week run duration was chosen based on the interval at which cameras must be stopped anyway for animal husbandry purposes. In principle a camera run can continue indefinitely by swapping in new SSDs without ever stopping the cameras. However, metadata are bundled into folders by run, and most are not delivered to the SSD until the run ends. The terminal log and file manifests are already quite long after a week, and the manifests are required for the subsequent compress-and-transfer process that moves videos off the SSD drives. </small>

To end a recording session, click the Stop Recording button. Watch the Terminal Window for messages as a graceful shutdown and cleanup is performed. When the terminal indicates shutdown is complete, eject the save drive SSD before unplugging it, replace it with an empty drive, and start a new run. (If the SSD drive has space you can also just start a new run and continue writing to the same disk).

A removed Save Drive contains videos and metadata in standard folders and file formats with descriptive names. 

<blockquote>

Every run is assigned a unique Run ID: `ratrixcam_<YYYYMMDD>_<HHMMSS>_<8 random hex characters>`. The other fields are derived from the config file or date or time of the recordings:

<small>

| Folder or File | Naming convention |
| :--- | :--- |
| Video folders  | `<save_path>/<study_label>_<subject_prefix><subjID>_<view>_<YYYYMMDD>/` |
| Video files | `<subject_prefix><subjID>_<view>_<YYYYMMDD>_<HH-MM-SS>.mp4` |
| Frame-time files | `<subject_prefix><subjID>_<view>_<YYYYMMDD>_<HH-MM-SS>_frames.csv` |
| Run Metadata folder | `<save_path>/ratrixcam_run_metadata/<run_id>/` |
| Terminal log | `<save_path>/ratrixcam_run_metadata/<run_id>/terminal_<run_id>.log` |
| Manifest folder | `<save_path>/ratrixcam_run_metadata/<run_id>/manifests/` |
| Manifest files  | `<subject_prefix><subjID>_<view>_manifest.csv` (one per camera) |
| Camera config | (its own file name) |
| Camera calibration | (config file name + `_fps_calibration.json`) |
| Stills folder | `stills/` (last still from each camera) |
| Notes | `notes.txt` (provided to hand-enter any annotations after the run) |
| Misc | any other files found in temp folder at shutdown, their own names |

</small>

</blockquote>

### 2.4. After the run (Post-Processing)
The package includes tools for handling the Save Drive in `videoproc`. This code knows what is on a Save Drive, automates compressing the videos before transferring them to a destination server, saves the associated metadata to standardized paths, and safely erases the SSD drive. See the VideoProcUserManual for details.

### 2.5. Failure recovery
#### 2.5.1. Frame Drops
  Under the recommended operating conditions, frame drops are rare (see Technical Details section). Nevertheless, when frames are dropped, we do the best we can. The time of arrival of each frame is recorded in a CLIPNAME_frames.csv sidecar file for each video. If a single frame is dropped nothing is done about it, but it is detectable by the total frame count in the file being short, and the specific frame(s) that was/were lost can likely be inferred from the logged frame arrival times.  If two or more frames in a row are dropped, their place in the video stream is filled with a duplicate of the previous frame (for the first missed frame) or blank frames (thereafter). This keeps the timeline of the video true. These events are logged, and are visible in the video itself (by either duplicated frame numbers or blank frames). Frame numbers printed on each frame reflect the number of frames written since the camera last launched (including filler frames). If frames are not received from a camera for 15s, the clip is closed early and we try to re-launch the camera. The next clip begins whenever the first frame arrives, restarting the frame count at frame 0.
#### 2.5.2. Camera drop outs
  If the cameras and hubs are plugged in securely with high quality cables and nobody physically disturbs the apparatus, cameras should not drop out. If a camera should drop out during a run, however, we do the best we can. The Ratrixcam Viewer will indicate that the camera is offline, save the partial video file, and then continually attempt to restart the camera. There will be a gap in the video record for the camera that went down until it restarts, but others will continue streaming normally. All cameras lose a few frames at the time a dropped camera reconnects. Those lost frames are handled as described above. Camera drop out and re-launch events are logged in the Terminal log. Note that if more than one camera goes down at the same time, the system will wait until all the cameras are detected again before any of them attempt to restart. This prevents one camera from starting up out of order and stealing another camera's ID slot, which would otherwise result in mislabeled videos.
#### 2.5.3. Running out of storage space
  Temporary video files are saved in the temp folder on the hard drive until they are transferred to the external Save Drive. The Ratrixcam Viewer displays the estimated amount of recording time left on the Save Drive at all times. Initially this is based on a conservative estimate; after all the cameras have saved a clip the estimate is based on the average rate of data accumulation during the run, which will fluctuate. An orange banner is displayed when there is estimated to be less than 24h recording time left, at which time the estimate of time remaining becomes more conservative (based on the 90th percentile clip size instead of average clip size). A red warning is shown if there is estimated to be less than 1h left. All this is meant to alert the user in time to swap in a new drive *before* space runs out. Simply eject the existing drive, disconnect it, and connect a new empty drive with the same drive name. Do not stop the cameras. At most a few frames will be dropped. If it takes more than a few minutes to connect a new drive, the video files that couldn't reach the save drive during that time will wait in the temp folder and will be transferred at the end of the run.

 If the Save Drive nevertheless gets full during a run, the untransferred videos will accumulate in the temp path until the end of the run, space permitting. When the cameras are stopped, the software will try to move all the untransferred clips to the save drive, and will request a new save drive if needed to do so. 
 
 **If both the save drive and temp volume fill up during a run, all video data from that time on will be lost**. In this situation it is best to stop the cameras, swap in an empty Save Drive SSD to allow the code to clean up what was left in the Temp folder, and then start a new run when the temp and save drives are empty again.

#### 2.5.4. Other
* You should always `eject` the save drive SSD before unplugging it. Nevertheless if you do unplug media without ejecting, we do the best we can. If the code was in the middle of writing a video or csv file, the partially-written file on the SSD will be broken, but the code will re-attempt to write the entire file when a new drive is detected (for a few minutes), or at the end of the run.
  
* If you don't have an adequate SSD drive when you stop the cameras, you can select **Abort Run** to stop the cameras without one. The terminal log and manifests will be closed properly but the end-of-run cleanup will be skipped, so untransferred videos and metadata files will remain in the temp drive. You will need to manually rescue them later. Note that the cameras will not launch again if there is anything in the temp folder; you must either hand-transfer the contents or rename the folder to allow a new run to begin. Do not delete the temp folder unless you are certain you don't want any of the data; anything left behind in temp is the sole copy.

* If you type `Ctrl-C` in the terminal window, the code will attempt a normal shutdown (as if you clicked Stop Recording), and if this fails it will fall back on the Abort Run sequence.

* If the program hangs such that the Stop Recording button is not responding and `Ctrl-C` in the terminal doesn't work, you can type `Ctrl-C` again to stop the cameras. This is harsher than Abort; manifest rows are not added, log is not closed.

* If you close the terminal window, the cameras will stop but running processes could be orphaned. This is worse than `Ctrl-C`. Not recommended. Nevertheless if you do this by mistake, you should be able to restart the cameras normally after removing or renaming the temp folder. If that doesn't work try rebooting the mac.

## 3. Technical Details
Information below here is in the weeds. It is not necessary to use the system, but may be useful to users who have exacting technical requirements, for debugging system failures, or for developers wanting to modify the code.

### 3.1. How temporary files are transferred to the Save drive
The videos are initially streamed to temporary files in the temporary directory specified in the config file. The internal HD is used because the transfer speed or write speed of an external drive might not be able to keep up with all 8 cameras in real time.  We recommend a virtual volume or disk image to reduce risk of accidentally filling up the boot drive and destabilizing the mac (see SetUpInstructions).

When a time slice ends, this temporary file is closed, and a separate parallel process is launched to transfer it to the output drive (typically an external SSD hard drive, to allow for media swapping). [EDIT HERE: describe the timeout and retry details here?]

The temporary folder is normally emptied by the automatic cleanup process when the session ends. Any unexpected files will travel with the run's metadata folder to the Save Drive. However, if any files failed to transfer for any reason, such as the output drive being full, or a forced close without cleanup, the temporary files will stay in the temp folder. You must manually transfer these to other media and sort them to their proper paths on the long-term data server; currently we do not have an automatic cleanup tool for this.  

### 3.2. Video transfer and processing steps
The cameras have on-board hardware to compress individual video frames to mjpegs as they are captured. This makes it possible to keep up with the bandwidth of 8 cameras in real time. Ratrixcam code overlays text on each frame, and another inter-frame compression occurs as each frame is written to its open video file in the temp folder.  Despite these two compression steps, the video files are large. 

After a video file is closed, we launch a separate process to transfer the file to the output drive. The Ratrixcam code is smart about monitoring these processes and cleaning up after them, so it should not leave behind orphan processes. 

We recommend further compression before archiving. This places high demands on the CPU and RAM, so it needs to be done on a separate computer offline. Tools for this are included in this repository under `videoproc/`; see the [VideoProc User Manual](./VideoProcUserManual.md).

We did try compressing the videos on the fly using ffmpeg but this feature is currently disabled. To avoid interfering with acquisition we used the Mac’s dedicated hardware for video processing, instead of the Mac’s CPU. This is fast and does not interfere with ongoing video acquisition, but it does not compress the files very efficiently, and introduces timing instability we didn’t find worth solving. If you want to try getting it working on your setup, look in the file `ratrixcam_server.py` for the disabled code.

### 3.3. Timing Caveats
The cameras capture frames at a regular interval, but the timestamps on video frames (and arrival times recorded in the frame time file) may appear irregular during startup or other periods of high load, because these reflect the time when the frame was read from the buffer by the code, not the time it was captured by the camera. 

The cameras run at only approximately the nominal frame rate. The breaks between video slices are determined by the system clock, not the number of frames.  Therefore if you specify 30fps and 600s slices but your camera's true frame rate is 29 fps, you will get ~17,400 frames per full video, not 18,000.  

 Calibrating the cameras is important for two reasons: First, RatrixCam saves the measured frame rate in the video files, not the nominal frame rate, such that they play back in true time. If the camera was not calibrated, this will be only a rough, imprecise frame rate measurement.  Second, RatrixCam uses the interframe interval to detect dropped frames and fill in the holes, to keep the video aligned with true time. If this is based on a rough, imprecise frame rate measurement, it could result in either unfilled holes or extra filler frames.

>[!WARNING]The code does not directly control the exposure time or gain of the cameras; auto-exposure control is in effect. If the cameras are configured as recommended (locked in IR mode, with IR-pass filters and IR-illumination lamps), the illumination and noise levels will not fluctuate much, so exposure time and gain will likely remain constant. Without those guardrails, it is possible for auto-exposure to slow down the frame rate in low light. The code every clip and warnings are printed to the terminal if its frame rate differs from expected. But the code will continue to process and save videos assuming the calibrated frame rate, leading to time-warped videos.

### 3.4. Performance Metrics and Limitations
The functional specification for the system was to have close as possible to zero dropped frames within videos and no gaps between videos. Performance was empirically quantified for the recommended camera models and camera settings in an unattended long-term run in a vivarium setting, filming rats in enriched home cages. Post-hoc analysis of the metadata files showed:
EDIT HERE fill in all numbers:
* __ duration, 8 cameras, 640x480 30FPS, 600s clips
* Cameras are stable: no camera dropped or relaunched
* __ clips saved, each clip whole with frame-time file and manifest row
* Every frame's arrival time and every filler documented in frame time file 
* Negligible frames dropped within clips (Total of N=_ , _% unattended; __overall) 
* All dropped frames were filled in (stats)
* No frames lost at clip boundaries (stats)
The frame losses that did occur were attributable to (___ detected events)
 
Version 1.0 cannot support any resolution higher than 640x480. The supported cameras can deliver 800x600 at 30 fps without loss but the code cannot keep up with it, losing about 1.5 to 2 % of frames, and 1280x720 loses about 0.25 to 0.5 %. Higher resolution support is achievable but awaits a future release.

Any activity on the computer whatsoever results in dropped frames. To minimize this, shut down all unnecessary programs on the Mac before starting a recording; disable the screen saver, screen-lock, computer sleep, and any power-save sleep settings on the monitor itself. Avoid moving/resizing windows or using the mouse or keyboard during a run; never access the hard disk or data drive.  Disable all automatic/scheduled background jobs: no automatic updates or backups, no security scans, disable Spotlight indexing. Keep the Mac in airplane mode and disconnected from any network during runs.
