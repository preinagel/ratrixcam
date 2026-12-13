# Setting up a RatrixCam System
Instructions for setting up an 8-camera instance for deployment in an animal housing environment. 

## Parts List for 8 Camera System
### Electronics
- [ ]  Mac Mini (M2 or higher), with power cord
- [ ]  Audio cable (for grounding)
- [ ]  Bluetooth Keyboard/Mouse
- [ ]  Portable LCD display, 10.5”-15", HDMI cable, USB-C to USB-A power cable
- [ ]  2 powered Rosonway USB hubs with 4+ USB-A ports → Thunderbolt 3 USB-C connector
- [ ]  2 4TB SSD external drives with fast USB-C or thunderbolt connectors
- [ ]  1 fast USB-C or thunderbolt cable for SSD (or USB-C to USB-A for older macs)
- [ ]  Cameras: 8 Arducam B0506 2MP 1080p day/night 
- [ ]  4-8 IR illuminators; mounting hardware if needed 
- [ ]  1 grounded plug strip with >=12 outlets, some widely spaced

### Camera Accessories
- [ ]  Optional: wide-angle lenses if needed (M12 mount) 
- [ ]  Optional: close-up lenses if needed (M12 mount) 
- [ ]  8 IR-pass filters (Plexiglas IR Grade 3143, cut into ~2” squares)
- [ ]  Adhesive polarizing film sufficient to cover the 8 IR-pass filters
- [ ]  8 camera cases with GoPro mount (3-D printed) [front](./ratrixCamCameraCaseFront.stl) and [back](./ratrixCamCameraCaseBack.stl)
- [ ]  small self-tapping screws for camera cases
- [ ]  8 light-blocking camera hoods (make from plastic or 3-D print)
- [ ]  Some mechanism to lightly mount hoods to camera cases (e.g. weak magnets)
- [ ]  Some mechanism to mount IR filters on hoods (e.g. slots in hoods)
- [ ]  8 3-inch metal GoPro arms; additional arms as needed for configuration
- [ ]  8 flat-mount adhesive GoPro quick-release helmet mounts
- [ ]  Extra GoPro screws and acorn nuts
- [ ]  GoPro wrench and pliers  
- [ ]  Assorted zip ties for cable routing

## Step 1. Pre-assemble 8 cameras
1. Disable the IR-cut filters (for model B0506 Arducam)  
   - [ ]  Plug camera into any computer and view image in any software
   - [ ]  Turn off lights/cover the light sensor until you hear IR cut filter retract
   - [ ]  Verify that image is good in dark under IR illumination through an IR pass filter
   - [ ]  Unplug camera before turning on lights (to keep filter retracted)
   - [ ]  Remove photo sensor and/or unplug the IR-filter-motor cable on camera 
2. Use pliers to gently loosen the focus lock ring (so lenses can be focused later)
3. Cut off (or tape over) the illuminating LEDs if reflected glare is an issue
4. Put cameras in 3D-printed camera cases, close with tiny self-tapping screws 
5. Swap in alternative lenses if applicable
6. Mount the camera case to a go-pro extender arm.
   - Tip: large thumb-screw GoPro screws are easier to work with in the dark, but think about which side you want them to protrude
   - Tip: zip-tie the camera's cable to the GoPro arm such that tension on the cable will not unplug or stress the connector at the camera board
7. Connect the other end of the GoPro arm to a quick-disconnect connector with flat adhesive-mount base.
8.  Put polarizing film on IR-pass filters, mount filters on hoods, put hoods on cameras 

## Step 2. Prepare the Mac 
1. Set up a Mac Mini with desired user name and password
2. Connect to a network, download these programs, and install:
   - [ ]  Python 3.12 or later (from https://www.python.org/downloads/) 
   - [ ]  GitHub desktop  (from https://desktop.github.com/download/)
3. Launch GitHub Desktop app and log in  
4. Use the `Clone Repository` menu option to clone `preinagel/ratrixcam` main branch to the desktop. (If you install it somewhere else, replace the path `~/Desktop/ratrixcam/` with your path in the terminal commands below) 
5. Give the terminal Full Disk Access permission:
    - [ ]  In `System Settings - Privacy & Security - Full Disk Access`, click add (+)
    - [ ]  Provide password when prompted, select Terminal from the applications list and ‘open’
6. Python setup
   Open a Terminal window and type the following commands (expect some text to scroll by indicating successful installation of each item. If you get error messages read them.)
   ```
   pip3 install --upgrade pip
   pip3 install pydantic
   pip3 install opencv-python
   python3
   ```
   (that should launch python within the terminal; then type:)
   ```
   import cv2
   cv2.__version__
   ```
   (if a version number is displayed, you’re good)
   
   Type `exit()` in the terminal window to stop Python

7. Set up virtual **Temp Drive**
   - [ ] Open Disk Utility (`Applications/Utilities/Disk Utility`)
   - [ ] Select `File, New Image, Blank Image`
   - [ ] Name the volume `temp`, any location is fine
   - [ ] Set size, 50 GB recommended (leave at least 10%-15% of drive free)
   - [ ] In the terminal type `df -h /Volumes/temp` to verify
   - [ ] Turn off spotlight indexing for the temp volume: `System Settings, Siri & Spotlight, Spotlight Privacy`, click `+` to add the **Temp Drive**
   - [ ] In the terminal type `mdutil -s /Volumes/temp` to verify
8. Turn off everything known to cause cameras to drop frames:
    - [ ] Turn wireless off and/or put in Airplane Mode
    - [ ] Disconnect Ethernet cable (Tip: keep cable connected to Mac; unplug cable at router/wall end, leave there and label it)
    - [ ] If security software must be installed, set it to suspend scans
    - [ ] Turn off all automatic updates: `System Settings, General, Software Update, Automatic Updates`, including "Install Security Responses and system files". Also turn off the App Store's automatic updates.
    - [ ] Set Mac, display and hard disks to never sleep in `Settings, Energy` or `Settings, Energy Saver` and `Settings, Lock Screen`. To check, open a terminal and type `pmset -g`. It should show `disksleep 0`, `sleep 0`, `displaysleep 0`, and `lowpowermode 0`.
    - [ ] If the monitor has its own sleep mode, disable it
    - [ ] Make sure spotlight indexing is off on both the temp and the data drive. To check, open a terminal and type
      ```
      mdutil -s /Volumes/temp
      mdutil -s /Volumes/data
      ```
      Note that each physical SSD drive may need to have Spotlight turned off separately

9.  Label computer box with its machine name and MAC address 
10. Connect the powered USB hubs into thunderbolt ports, connect the hubs to power sources, power on the ports you plan to use.
11. Connect a USB camera to each of 4 ports on each hub. Disconnect or disable any other webcam or built-in camera. <br>
    *We have not tested more than 4 cameras on a single hub*

## Step 3. Configure and test cameras 
1. Launch the config editor one of three ways (assuming you have installed the repo at ~/Desktop/ratrixcam):
   - Open a terminal and type
     ```
     cd ~/Desktop/ratrixcam && python3 gui/config_editor.py
     ```
   - Open config_edit.applescript in the script editor (edit the path if necessary) and click "run". <br>
     *Note: from the script editor, you can export as "Application" to create a clickable launcher*
     
   - Double click the config editor launcher, if already created
   
   For testing purposes use the default values. Add 8 cameras (or as many as you have), all subj000, name the views cam1, cam2... cam8.
   
2. Launch the cameras one of three ways:
   - Open a terminal and type
     ```
     cd ~/Desktop/ratrixcam && python3 ratrixcam_IO.py -c ~/Desktop/camera_config.json
     ```
   - Open cam_start.applescript in the script editor and click "run". <br>
      *Note: fom the script editor, you can export as "Application" to create a clickable launcher*
     
   - Double click the camera launcher, if already created  

When a recording session starts it launches **ratrixCam Viewer** in a browser window. This window passively displays the camera feeds and session status information. As each camera connects, its current view will start to update in the display; it may take 15-60 seconds for 8 cameras to start. This example shows the display for a two-camera test rig. The "Layout" button near top left toggles between strict layout (preserves empty spaces on the grid) and compact (fills available space to the extent possible).
<br><img src="img/startupviewer.png" alt="example display" width="300" style="margin-right: 20px;"> 
<img src="img/ExampleCameraDisplay_2cams.png" alt="compact display" width="300"> <br>

> [!TIP]
> The cameras will not launch unless the number of connected cameras is exactly the number the config file specifies. If your Mac has a webcam or built-in camera it counts as one of the cameras; disable it if you do not intend to record from it as one of the camera feeds.

3. Identify which Camera IDs is assigned to each USB port in this configuration:
   - [ ] Use display to determine which camera is "cam1"; label its USB port 1
   - [ ] Repeat for all 8 views 
   - [ ] Determine which thunderbolt port on the Mac serves 1-4 vs. 5-8; label the ports, the USB hubs, and the Mac-end of the USB hubs' cables with this information.
 
   *This information is configuration-specific. Camera entries in the config file are assigned to the cameras in order of these IDs. If you use the same number of cameras plugged into the same ports on the USB hubs, and do not move USB hubs to different ports on the Mac, the mapping of ID to USB port is stable. If you change anything, the mapping may change.*

4.  While cameras run, you should see videos appearing `/Volumes/temp/ratrixcam/`
5.  After one clip duration has passed, you should see completed videos and their frame time files arriving on `/Volumes/data/` and disappearing from the **Temp Drive**.
6.  Stop cameras. When the GUI or terminal indicates the run has ended, the **Temp Drive** should be gone and all the data should be on the Save Drive.

## Step 4. Connecting in deployment location
Once cameras are prepared and Mac is set up, bring to the location you want to deploy for final setup. You will need needle nose pliers, go-pro pliers/wrench, cable ties, and a silver or white sharpie.
1. Plug in the Mac, attach the mini monitor and mount where it will be convenient
2. Plug Audio cable into Mac, connect other end to any grounded device with an audio jack. <br>
  *If you do not do this, the Mac will be ungrounded, as well as the cameras!*
3. Connect the external data drive
   - [ ]  Plug one end of a high speed data cable *directly into the Mac*. Use a thunderbolt port if available, otherwise USB-C, otherwise a USB-A. <br>
         *Do not use an adapter or extension cable*. Get a cable with the length you need and a connector matching the port you will use.
   - [ ]  Mount the other end somewhere easily accessible for drive swaps
   - [ ]  Plug one 4TB SSD drive into the cable, name the drive 'data'
   - [ ]  Label both ends of the cable 'data'
4. Mount IR lamps so that they illuminate what you want to capture in the videos. The better the IR illumination, the sharper your videos will be.
5. Mount the USB hubs as close as you can to where cameras will be deployed
   - [ ]  route hub power cables to plug strip & secure with zip ties
   - [ ]  plug hub data cables into the thunderbolt ports of the Mac as labeled during pre-setup
   - [ ]  if extender cables needed for hubs, use high speed/thunderbolt cables, label both ends
   - [ ]  Turn on the USB ports you will use for cameras, turn off the others 
6. Plug cameras into the hub ports in the positions previously labeled
7. Turn on the Mac and launch the camera code with the testing config file, as before
8. Adjust the cameras
    - [ ]  Position each camera so its field of view is as desired and its GoPro mount base sits on a flush surface
    - [ ]  Mark the position of the GoPro mount base with a sharpie, then stick the adhesive base on
    - [ ]  Mount the camera on the GoPro base
    - [ ]  Fine-adjust the GoPro arm angles to get desired FOV, tighten screws with wrenches to lock the camera in position
    - [ ]  Manually focus on an object at the distance you want optimally focused; hand-tighten the focus lock ring
    - [ ]  Look at the **ratrixCam Viewer** and note which subject and view is associated with each camera ID 
    - [ ]  Stop the cameras and use the config editor to set subject IDs and views for each camera. Relaunch and confirm all views are correctly labeled
    - [ ]  Put light-blocking hoods with IR-pass filters on the cameras, confirm images are good in the dark
    - [ ]  Use white or silver sharpie to label camera cases and hoods with their camera IDs once known
9.  Secure all cables with zip ties to minimize loose wires and prevent accidental disconnections

## Step 5. Calibrate camera frame rate
The frame rates of the cameras must be calibrated for ratrixCam to save video files that run true to time, and also to detect and fill in frame drops. Autoexposure control can change the frame rate, so it's important to calibrate at the recording location, in the exact lighting conditions under which you will record. 

*Wait at least one minute after the last time the cameras were stopped.* Then, in a terminal, type
   ```
   cd ~/Desktop/ratrixcam && python3 ratrixcam_calibrate.py -c ~/Desktop/camera_config.json 
   ```

(Edit the first path if ratrixcam is not installed at ~/Desktop/ratrixcam, or the second one if the camera config file is saved to a different path or  filename from ~/Desktop/camera_config.json)

- For a rig with 8 cameras this calibration takes about 45 minutes.
- Progress messages will appear in the terminal
- It will save a file in the same folder as the config file with the same name appended with 'fps_calibration'. 
- This file is required for the cameras to run in calibrated mode, and will be saved with metadata of every camera run.
- Once you have calibrated, if you are not seeing any WARNINGs in the terminal log at run time stating that a clip's frame count departed from the calibrated rate, your calibration file is still good. (If you do see WARNINGS, stale calibration is not necessarily the culprit).
- You must recalibrate whenever you:
  - replace/change a camera
  - move a camera to a different USB port
  - change the name of the config file
  - change number of cameras
  - change any camera's resolution or frame rate
  - see a warning at launch time that the rig or camera is uncalibrated 


You are now ready to record!

## For operating instructions see the Camera User Manual

 
 

 


