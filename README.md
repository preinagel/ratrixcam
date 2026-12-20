## ratrixCam
 
<img align="left" width="128" src="./docs/img/ApertureIcon128.png" hspace="20" vspace="20">
 ratrixCam is a multi-camera recording system designed for long-term continuous in-home-cage animal behavior monitoring. The overall goal is to support recording video from 8 cameras 24/7 in a home cage environment for spans of months to years. The main technical specifications were to be able to record unattended for at least 1 week continuously with almost no frame drops within videos or gaps between videos; to automate post-processing in a way that keeps the resulting data footprint manageable; and to maintain strong metadata and data provenance. The system is currently verified to support up to 8 cameras streaming at 30fps, 640x480p for at least 7 days unattended. 

 The hardware is based on a MacMini computer and Arducam USB cameras. The software is primarily Python; the GUI also uses JavaScript and HTML.

See [Setup Instructions](./docs/SetUpInstructions.md), [Camera User Manual](./docs/CameraUserManual.md), and [videoProc User Manual](./docs/VideoProcUserManual.md) for more information.

## Credits
The recording side of the software was designed and implemented by Blake Bruell `@xyven1` through initial stable deployment. The post-processing side was designed and implemented by Gabriel Riegner `@griegner` through initial stable deployment. Subsequent development and this release were by Pamela Reinagel `@preinagel` and Claude Fable 5.1 `@claude`. This is a project of the [Reinagel Lab](https://www.ratrix.org) at UCSD.

Developed with support from the [NIH BRAIN Initiative](https://braininitiative.nih.gov/) and [NINDS](https://www.ninds.nih.gov/) 1R34NS132037-01
