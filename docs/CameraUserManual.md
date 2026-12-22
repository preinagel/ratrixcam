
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
Before proceeding, follow [Set Up Instructions](SetUpInstructions.md) to install the repo, create a volume for the **Temp Folder**, attach a physical SSD drive for the **Save Drive Folder**, and calibrate the frame rates of the cameras. The instructions below assume the default paths and file names.

### 2.1. Edit config file (first session)
The first session for a new study, launch the config editor one of three ways (assuming you have installed the repo at ~/Desktop/ratrixcam):
- Open a terminal and type
  ```
  cd ~/Desktop/ratrixcam && python3 gui/config_editor.py
  ```
- Open config_edit.applescript in the script editor (edit the path if necessary) and click "run". 
  *From the script editor, you can export as "Application" to create a clickable launcher*
- Double click the config editor launcher, if already created

Edit the config fields for the new study (typically fixed for all sessions in a study)
* Config file name: default ~/Desktop/camera_config.json; if you will have more than one study, choose a unique name and substitute that name in the terminal commands, applescript file or exported launcher.
* Machine name: the network name of the machine will appear as a default option; click "Add new" if you wish to use a different nickname for the machine.
* These labels are meant to be fixed for the duration of a study. They appear in video folder and/or file names and on video frame overlays; 2-8 characters recommended.  
  * Study Label: a short string/acronym identifying the overall study
  * Subject prefix: a short string preceding subject IDs (e.g. 'subj','mouse','rat'...)
* Settings that apply to all cameras:
  * Clip length: the continuous video recording is saved in short clips for ease of handling. For data collection 600s clip is recommended; 60s is convenient for testing a rig quickly.
  * **Save Drive Folder**: where videos will be saved during the run. For data collection, a removable external SSD is recommended. 
  * **Temp Folder**: this is where videos temporarily stream to before files are saved to the **Save Drive Folder**. This must be physically on the internal hard drive; it is strongly recommended to put it in its own bounded volume (see [Set Up Instructions](SetUpInstructions.md)). By default the volume is `/Volumes/temp` and the **Temp Folder** is `/Volumes/temp/ratrixcam/`. **Temp Folder** must be a folder inside the volume, not the volume itself, and the folder must either be non-existent or empty for cameras to launch.
  
    <details>
    <summary> More about temp folder recommendations </summary>

    * The **Temp Folder** should be in its own volume because otherwise it could completely fill your startup drive, destabilizing your Mac.
    * The temp volume's size should leave at least 15% of the startup drive free for the OS to allow stable OS operations. 
    * The size of the temp volume determines how long the cameras can continue to save data if the **Save Drive** is unreachable or full. The suggested volume size of 50GB allows for about 3h of recording time in our recording conditions; your mileage may vary.
    * The **Temp Folder** cannot be the volume itself, because macOS keeps its own items at a volume's root, which the launcher's empty-folder check refuses; and a non-empty temp folder could not be renamed to get around that block if it is a volume root.
  
    </details>

* Camera settings, assigned to the cameras in order of the hardware ID (see SetUpInstructions). Add a camera for each camera on your rig, up to N=8.  
  * Subject: the subject ID; included in folder names, filenames, and frame overlays
  * View: the viewpoint of camera; included in folder names, filenames, and frame overlays
  * Position: where you want the camera's live view to appear on the display (no effect on the recorded data)
  * CRF: compression setting (see VideoProcUserManual for details)
  * FPS: nominal frame rate; 30 FPS has minimal dropped frames
  * Resolution: 640x480 recommended; anything higher drops frames 

> [!TIP]
> It is highly recommended that you use the config editor rather than hand-editing the json file. The editor has guardrails to protect against typos and to ensure config files are valid. The camera code does not check or enforce all those requirements.
 
### 2.2. Launch camera software
At run time, the cameras can be launched three ways:
- Open a terminal and type
  ```
  cd ~/Desktop/ratrixcam && python3 ratrixcam_IO.py -c ~/Desktop/camera_config.json
  ```
- Open cam_start.applescript in the script editor and click "run"
- Double click the launcher exported from the script editor

When a recording session starts it launches **ratrixCam Viewer** in a browser window. This window passively displays the camera feeds and session status information. As each camera connects, its current view will start to update in the display; it may take 15-60 seconds for 8 cameras to start. This example shows what a display might look like for a rig with 8 cameras in a hypothetical session:
<br><img src="img/hypothetical_view.png" alt="example display" width="500" style="margin-right: 20px;"> 
 
> [!TIP]
> The cameras will not launch unless the number of connected cameras is exactly the number the config file specifies. If your mac has a webcam or built-in camera it counts as one of the cameras; disable it if you do not intend to record from it as one of the camera feeds.
 
Although camera IDs are stable once configured, it is best practice to visually verify that the labels on the images match the fields of view at the beginning of every run. If these labels are wrong, the data are badly compromised: false information will be embedded in folder and filenames, manifests, metadata, and printed on every video frame.

Move the terminal window to where you will be able to see any warnings that may appear:<br><br><img src="img/startupterminal.png" alt="example terminal" width="400"><br>

The button to stop the cameras appears in a separate window; if you don't see it, look for a Python icon in the Dock to bring it to the foreground:
<br>
<img src="img/controlwidget.png" alt="stop button" width="150" alignment="left" style="margin-right: 20px;"> 
<img src="img/pythonicon.png" alt="python icon" width="30" alignment="right"> 

### 2.3. What happens during a run
Once launched, the system can record continuously indefinitely, until the storage media is full. During the run, the **ratrixCam Viewer** will update each camera’s view periodically (by default once per second). Each video stream will be saved as many separate, short video files (“slices”), whose duration is specified by the Clip Length setting in the config file. 

The video files are organized in folders in the **Save Drive Folder** labeled by study, subject, view, and date, and each file is named by subject, view, date, and time. Each camera writes its own manifest file in the run metadata folder listing all the clips it saved along with basic information about each clip:<br>
<img src="img/manifestsample.png" alt="example manifest" width="350" alignment="left"><br>

> [!TIP]
> Any activity on the computer whatsoever results in dropped frames. See [Set Up Instructions](./SetUpInstructions.md) for how to disable disruptive background processes. Avoid using the mouse or keyboard during a run; do not access the hard disk or data drive; do not lock the screen, put screen to sleep, or wake a sleeping screen. If you do these things, frames **will** be dropped. If two or more consecutive frames are dropped they are filled in, so video time stays close to true.
 
The rate of data accumulation depends on the number of cameras, resolution, and frame rate, as well as the lighting conditions, amount of texture and clutter in the fields of view, and the amount of animal movement. We designed and tested the system for week-long continuous recordings from 8 cameras at 640x480 resolution, 30fps, recording rats in home cages under strong infrared illumination in infrared mode. Under those conditions we found that a 4TB external SSD drive was sufficient to hold one week of video output. Your mileage may vary.

The **ratrixCam Viewer** displays the estimated amount of recording time left in the **Save Drive Folder** at all times. Initially this is based on a conservative estimate; after all the cameras have saved a clip the estimate is based on the average rate of data accumulation during the run so far. An orange banner is displayed when there is less than 24h recording time left, at which time the estimate of time remaining becomes more conservative. A red warning is shown if there is estimated to be less than 1h left. All this is to alert the user in time to swap in a new drive *before* space runs out. To do this, simply eject the existing drive, disconnect it, and connect a new empty drive with the same drive name. If you do not stop the cameras, only a few frames will be dropped.

To end a recording session, click the Stop Recording button. Watch the Terminal Window for messages as a graceful shutdown and cleanup is performed. When the terminal indicates shutdown is complete, *eject the Save Drive SSD*, unplug it, replace it with an empty drive, and start a new run.   See below for abnormal termination conditions.

### 2.4. The Save Drive (Post-Processing)
A removed Save Drive SSD contains videos and metadata in standard folders and file formats with descriptive names. 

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
| Misc | any other files found in **Temp Folder** at shutdown, their own names |

</small>

</blockquote>

Tools for handling the **Save Drive Folder** are found in `ratrixcam/videoproc/`. This code automates compressing the videos, transferring them to a destination server, saving the associated metadata to standardized paths, and safely erasing the SSD drive. See the [videoProc User Manual](./VideoProcUserManual.md) for details.

### 2.5 Abnormal termination conditions
What happens if things go wrong:
* If the volume or drive containing the **Save Drive Folder** does get full during a run, un-transferred videos will accumulate in the **Temp Folder** until the end of the run, space permitting. When the cameras are stopped, the software will try to move all the un-transferred clips to the **Save Drive Folder**, and will request a new Save Drive (SSD) if needed to do so.
  


* If you don't have an adequate SSD drive when you stop the cameras, you can select **Abort Run** to stop the cameras without one. The terminal log and manifests will be closed properly but the end-of-run cleanup will be skipped, so untransferred videos and metadata files will remain in the **Temp Folder**. You will need to manually rescue them later. Note that the cameras will not launch again if there is anything in the **Temp Folder**; you must either hand-transfer the contents or rename the **Temp Folder** of the old run to allow a new run to begin. 

* If both the **Save Drive Folder** and the volume or drive containing the **Temp Folder** fill up during a run, all video data from that time on will be lost, although the live camera views may continue to update in the viewer. If this happens, stop the cameras and swap in an empty Save Drive SSD when prompted to allow the code to clean up whatever it was able to save in the **Temp Folder**.

* If you type `Ctrl-C` in the terminal window, the code will attempt a normal shutdown (as if you clicked Stop Recording), and if this fails it will fall back on the Abort Run sequence.

* If the program hangs such that the Stop Recording button is not responding and `Ctrl-C` in the terminal doesn't work, you can type `Ctrl-C` again to stop the cameras. This is harsher than Abort; manifest rows are not added, log is not closed. Data stranded in the **Temp Folder** will need to be rescued by hand.

* If you close the terminal window, the cameras will stop running immediately without waiting for processes to complete. This is worse than `Ctrl-C`. Not recommended. Nevertheless if you do this by mistake, you can restart the cameras normally after moving or renaming the **Temp Folder**.

* If the Mac refuses to eject the Save Drive after a run ("in use"), open a terminal and type `diskutil unmount /Volumes/data`; if it refuses, it names the process holding the drive. If that process is `mds_stores`, Spotlight is indexing the files just written: turn indexing off for the drive (`sudo mdutil -i off /Volumes/data`), wait a minute, and try again. If nothing else is writing to the drive, `diskutil unmount force /Volumes/data` is safe as a last resort. Spotlight should have been turned off for every Save Drive during set-up; each physical drive carries its own setting.
