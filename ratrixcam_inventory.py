"""Print what the system reports about the cameras on this computer, as the camera program
prints it at launch: each camera's expected OpenCV index, USB location, vendor and product
ids, serial number and name, with a mark on the models tested with ratrixcam. It opens no
camera, so it can run while the camera program records.

    python3 ratrixcam_inventory.py
"""

import sys

from ratrixcam_utils import inventory_lines, read_camera_inventory


def main() -> int:
    entries = read_camera_inventory()
    if entries is None:
        return 1
    for line in inventory_lines(entries):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
