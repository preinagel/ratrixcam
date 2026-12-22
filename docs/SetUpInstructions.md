# 1. Setting up a RatrixCam System
Instructions for setting up an 8-camera instance for deployment in an animal housing environment. 

## 1.1. Parts List for 8 Camera System
### 1.1.1. Electronics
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

<details>
<summary>More about hardware specs</summary>

* SSD power: The SSD draws 896 mA, a Mac port supplies 900 mA. A port on the hub delivers only 500mA. This is one reason the SSD must be plugged directly into the port on the Mac.
* SSD bandwidth: The cable for the SSD must carry both the current and the data rate. It needs to be USB 3.x (5 Gb/s or faster), not a USB 2.0 charging cable, which links at 480 Mb/s.
  * From a USB-C port: a USB-C to USB-C cable rated USB 3.2 Gen 1 or Gen 2 and at least 3 A.
  * From a USB-A port: a USB 3.x USB-A to USB-C cable.
* Each camera draws the full 500 mA of a USB 2 port, so the hubs must have their own power, with the power brick connected.
* A Bluetooth keyboard and mouse are recommended because USB bandwidth of cameras is heavy. We found a wireless USB receiver to be laggy either on a hub or on a port on the Mac, and ports on the Mac are limiting.
* We have received at least three distinct cameras listed as "Arducam B0506 2MP 1080p day/night" by the vendor. Two of these work, one does not. When you purchase cameras check them with the terminal command:
   ```
   system_profiler SPUSBDataType | grep -E "Camera:|Product ID|Location ID"
   ```
   The cameras we know to work are labeled <br>
   `USB 2.0 Camera: Product ID: 0x6369`  <br>
   `USB Camera: Product ID: 0x6366`  <br>
   The one that fails (drops frames) is  <br>
   `USB 2.0 Camera: Product ID: 0x6366` <br>

   Other models haven't been tested. The determining factor is the true rate of delivering frames when 30 fps is requested. The first two deliver frames slower than the Mac grabs them, which is fine. The last one delivers them faster, so we miss frames. 

</details>

### 1.1.2. Camera Accessories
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

## 1.2. Step 1. Pre-assemble 8 cameras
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

## 1.3. Step 2. Prepare the Mac (requires an Administrator account)
1. Set up the Mac with desired machine name, user name and password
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

7. Create a volume for your **Temp Folder**<br>
   This step protects you from accidentally filling up 100% of your startup disk, which would destabilize your Mac. A volume size of 50 GB is recommended, but leave at least 15% of drive capacity free for the operating system. There are two methods: the terminal method is preferable, but if that doesn't work, the menu method will suffice.

   **a. Terminal method** (this volume and its settings will survive a reboot)
      - [ ] Find the startup disk's container by typing:
         ```
         diskutil info / | grep "APFS Container"
         ```
         It prints, for example: `APFS Container: disk3` 
      - [ ] Create a 50GB volume by typing 
         (replace `disk3` with your own container)
         ```
         diskutil apfs addVolume disk3 APFS temp -quota 50g
         ```
      - [ ] Turn off Spotlight indexing, then check it:
         ```
         sudo mdutil -i off /Volumes/temp
         mdutil -s /Volumes/temp
         ```
      - [ ] Verify the volume can be written to  
         ```
         touch /Volumes/temp/check && rm /Volumes/temp/check
         ```
         If this fails, volume may have mounted as read-only or under a different name.
      - [ ] Verify the volume is bounded
         ```
         df -h /Volumes/temp
         ```
         If the quota is not what you set, the OS will not honor it and you could accidentally overfill your hard disk.

    **b. Menu method** (Note: this volume and its settings will **not** survive a reboot; every time the Mac restarts you will need to re-mount the volume by double-clicking the .dmg file. Cameras will not launch if the volume is not found)
      - [ ] Open Disk Utility (`Applications/Utilities/Disk Utility`)
      - [ ] Select `File, New Image, Blank Image`
      - [ ] Name the volume `temp`, choose location for .dmg file
      - [ ] Set size to 50 GB 
      - [ ] Turn off spotlight indexing for the temp volume: `System Settings, Siri & Spotlight, Spotlight Privacy`, click `+` to add the temp volume
      - [ ] In the terminal type `mdutil -s /Volumes/temp` to verify
8. Connect an external SSD drive for your **Save Drive Folder** 
   - [ ] default paths assume this drive is named `data`
      If you don't have an SSD, a USB thumb drive will suffice for [Step 3](#14-step-3-configure-and-test-cameras). If you use a folder on the hard disk for [Step 3](#14-step-3-configure-and-test-cameras), create a volume for it as described for the **Temp Folder**.
   - [ ] Turn off spotlight indexing for the **Save Drive Folder**
9.  Turn off everything known to cause cameras to drop frames:
    - [ ] Turn wireless off and/or put in Airplane Mode
    - [ ] Disconnect Ethernet cable (Tip: keep cable connected to Mac; unplug cable at router/wall end, leave there and label it)
    - [ ] If security software must be installed, set it to suspend scans
    - [ ] Turn off all automatic updates: `System Settings, General, Software Update, Automatic Updates`, including "Install Security Responses and system files". Also turn off the App Store's automatic updates.
    - [ ] Set Mac, display and hard disks to never sleep in `Settings, Energy` or `Settings, Energy Saver` and `Settings, Lock Screen`. To check, open a terminal and type `pmset -g`. It should show `disksleep 0`, `sleep 0`, `displaysleep 0`, and `lowpowermode 0`.
    - [ ] If the monitor has its own sleep mode, disable it
    - [ ] Turn off spotlight indexing on the Mac's own drive one of two ways:
      -  In a terminal
         ```
         sudo mdutil -i off /System/Volumes/Data
         sudo mdutil -i off /
         ```  
      - Using menus: `System Settings, Siri & Spotlight, Spotlight Privacy`, `+`, then add the startup disk
    - [ ] Verify spotlight indexing is off on the Mac, the temp volume, and the data drive: open a terminal and type
      ```
      mdutil -s /Volumes/temp
      mdutil -s /Volumes/data
      mdutil -s /System/Volumes/Data
      mdutil -s /
      ```
      Note that each physical SSD drive may need to have Spotlight turned off separately. 

10. Label computer box with its machine name and MAC address 
11. Connect the powered USB hubs into thunderbolt ports, connect the hubs to power sources, power on the ports you plan to use.
12. Connect a USB camera to each of 4 ports on each hub. Disconnect or disable any other webcam or built-in camera. <br>
    *We have not tested more than 4 cameras on a single hub*
 
> [!TIP]
> Your life will be easier if you name all your SSD drives `data` so that they are interchangeable without altering paths. 

## 1.4. Step 3. Configure and test cameras 
1. Launch the config editor one of three ways (assuming you have installed the repo at ~/Desktop/ratrixcam):
   - Open a terminal and type
     ```
     cd ~/Desktop/ratrixcam && python3 gui/config_editor.py
     ```
   - Open config_edit.applescript in the script editor (edit the path if necessary) and click "run". <br>
     *Note: from the script editor, you can export as "Application" to create a clickable launcher*
   - Double click the config editor launcher, if already created
2. For testing purposes, use the pre-loaded default values and click `Save`. (Naming your machine is optional)<br><br> 
      <img src="img/config-editor-testsetup.png" alt="config for testing" width="400"> 
3. Launch the cameras one of three ways:
   - Open a terminal and type
     ```
     cd ~/Desktop/ratrixcam && python3 ratrixcam_IO.py -c ~/Desktop/camera_config.json
     ```
   - Open cam_start.applescript in the script editor and click "run". <br>
      *Note: from the script editor, you can export as "Application" to create a clickable launcher*
   - Double click the camera launcher, if already created  
4. When a recording session starts it launches **ratrixCam Viewer** in a browser window. This window passively displays the camera feeds and session status information. As each camera connects, its current view will start to update in the display; it may take 15-60 seconds for 8 cameras to start. It might look something like this after 7 of 8 cameras have started:<br><br> 
   <img src="img/startupview-onenotloaded.png" alt="example display" width="500" > <br><br>
   The terminal might look something like this:<br>
      <br><img src="img/startupterminal.png" alt="example terminal" width="500" > 
   
   > [!TIP]
   > The cameras will not launch unless the number of connected cameras is exactly the number the config file specifies. If your Mac has a webcam or built-in camera it counts as one of the cameras; disable it if you do not intend to record from it as one of the camera feeds.

5. Identify which Camera ID is assigned to each USB port in this configuration:
   - [ ] Use display to determine which camera is "cam1"; label its USB port 1
   - [ ] Repeat for all 8 views 
   - [ ] Determine which thunderbolt port on the Mac serves 1-4 vs. 5-8; label the ports, the USB hubs, and the Mac-end of the USB hubs' cables with this information.
 
   *This information is configuration-specific. Camera entries in the config file are assigned to the cameras in order of these IDs. If you use the same number of cameras plugged into the same ports on the USB hubs, and do not move USB hubs to different ports on the Mac, the mapping of ID to USB port is stable. If you change anything, the mapping may change.*
6.  While cameras run, you should see videos appearing in your **Temp Folder** (default `/Volumes/temp/ratrixcam/`).
7.  After one clip duration has passed, you should see completed videos and their frame time files arriving in your **Save Drive Folder** (default `/Volumes/data/`) and disappearing from your **Temp Folder**.
8.  Stop cameras. The stop button is in a separate window that looks like this: 
   <br> <img src="img/controlwidget.png" alt="stop button" width="200"> 
   <br> If you can't find it click on the Python icon in the Dock:
    <br> <img src="img/pythonicon.png" alt="python icon" width="50"> 

9.  When the GUI or terminal indicates the run has ended, the **Temp Folder** should be gone, and all the data should be on the Save Drive.

## 1.5. Step 4. Connecting in deployment location
Once cameras are prepared and Mac is set up, bring to the location you want to deploy for final setup. You will need needle nose pliers, go-pro pliers/wrench, cable ties, and a silver or white sharpie.
1. Plug in the Mac, attach the mini monitor and mount where it will be convenient
2. Plug Audio cable into Mac, connect other end to any grounded device with an audio jack. <br>
  *If you do not do this, the Mac will be ungrounded, as well as the cameras!*
3. Connect the external data drive (4 TB SSD recommended)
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

<details>
<summary>More about setup requirements</summary>

* SSD power: The SSD draws 896 mA, a Mac port supplies 900 mA. A port on the hub delivers only 500mA. This is one reason the SSD must be plugged directly into the port on the Mac.
* SSD bandwidth: The cable for the SSD must carry both the current and the data rate. It needs to be USB 3.x (5 Gb/s or faster), not a USB 2.0 charging cable, which links at 480 Mb/s.
* SSD stability: the SSD must plug straight into the Mac with no extension cable or port type adapter or converter. Some adapters deliver USB 2.0 speed which is insufficient. Adapters also suffer from drive dropout, and every remount event costs frame drops.
* Make sure each camera is fully and securely plugged into its USB port; if there is an extension cable between the hub and the Mac it must be a high-speed, high quality cable securely connected. Make sure the hub or extension cable is securely plugged into the Mac and protected from jostling. These steps address most causes of camera drop-out.
* The most common cause of mislabeled videos is a user accidentally switching the cables of the hubs between their physical ports on the Mac. This re-orders their camera IDs. To avoid this, label the cable ends and ports well, and verify camera views are as labeled at each startup.
</details>


## 1.6. Step 5. Calibrate camera frame rate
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
  - change number of cameras
  - change any camera's resolution or frame rate
  - see a warning at launch time that the rig or camera is uncalibrated 
- If you change the name of a config file, you must change the name of its calibration file to match or ratrixCam will not find it.

You are now ready to record!

**For operating instructions see the [Camera User Manual](CameraUserManual.md)** 
 

 


