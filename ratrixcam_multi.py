import argparse
import multiprocessing
import os
import shutil
import signal
import time
from collections.abc import Callable
from datetime import datetime
from multiprocessing import Process
from multiprocessing.synchronize import Event
from threading import Thread
from types import FrameType

import cv2

import ratrixcam_server
from ratrixcam_naming import camera_name, code_version, still_path
from ratrixcam_server import Measured, measure_camera
from ratrixcam_utils import (
    BLANK_IMAGE,
    CAMERA_LAUNCH_PAUSE,
    Calibration,
    CameraCalibration,
    Config,
    count_video_devices,
    ensure_dir_exists,
    inventory_lines,
    load_settings,
    place_offline_stills,
    read_camera_inventory,
    stills_dir,
)

# NOT IMPLEMENTED, KEPT FOR A FUTURE VERSION: audio recording and TTL input (GitHub #13). The
# code for them is commented out, not deleted, so that it can be revived with the config options
# that would switch them on.
# RECORDING_AUDIO = False
# RECORDING_TTL = False


SUPERVISOR_PASS = 1  # seconds between passes of the loop that counts the cameras and watches their processes
# Seconds after a camera's process ended before it is launched again, counted by the clock and not
# in passes, so that SUPERVISOR_PASS can change without changing it. A new process reopens a camera
# without trouble from a second after a clean release, so the delay is only a brake on a camera
# that dies again and again, each launch costing the running cameras frames (GitHub #52, #63): a
# few seconds, so that a camera that dies at start-up is back after the give-up, this, and the
# warm-up.
CAMERA_RELAUNCH_DELAY = 5

# The measurement of each camera by itself before the launch, made when no
# calibration file is in use: measured while the others stream, a camera
# throttled by a shared USB link reports the throttled rate as its own
# (GitHub #64).
# Seconds the camera streams before its measurement, as the server's warm-up.
SOLO_DISCARD_S = 3.0
# Seconds it is then measured for: a rate good to a sixth of a frame per second.
SOLO_MEASURE_S = 6.0
# Seconds per camera in all, with the open and the release; for the terminal.
SOLO_TOTAL_S = 10
# A measured rate below this fraction of the requested one is not used: a
# camera reopened within a minute of a stop can deliver almost nothing for a
# while, and its clips would be labelled with that rate for the whole run.
SOLO_MIN_RATE_FRACTION = 0.5


def measure_cameras_alone(
    config: Config,
    open_capture: Callable[[int], cv2.VideoCapture] = cv2.VideoCapture,
    measure: Callable[[cv2.VideoCapture, float], Measured | None] = measure_camera,
) -> Calibration | None:
    """The rate each configured camera delivers while no other streams: each is opened in
    index order in its requested mode, streams for SOLO_DISCARD_S, is measured for
    SOLO_MEASURE_S and released before the next is opened. A camera that fails, raises, or
    delivers less than SOLO_MIN_RATE_FRACTION of the requested rate is left out after a
    WARNING, and its server measures it at launch; None, after a WARNING, when every
    camera failed. No camera may be streaming, and camera k must be index k: the caller
    checks. open_capture and measure can be replaced so that no device is needed."""
    entries: list[CameraCalibration] = []
    for index, camera in enumerate(config.cameras):
        name = camera_name(config.subject_prefix, camera.subjID, camera.view)
        width, height, fps = camera.width or config.default_width, camera.height or config.default_height, camera.fps or config.default_fps
        try:
            capture = open_capture(index)
            try:
                _ = capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                _ = capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                _ = capture.set(cv2.CAP_PROP_FPS, fps)
                if not capture.isOpened():
                    print(f"WARNING: camera {name} not measured alone: did not open at index {index}")
                    continue
                if measure(capture, SOLO_DISCARD_S) is None:
                    print(f"WARNING: camera {name} not measured alone: delivered no frames")
                    continue
                started = time.monotonic()
                measured = measure(capture, SOLO_MEASURE_S)
                seconds = time.monotonic() - started
            finally:
                capture.release()
        except Exception as e:  # one camera's fault must not end the supervisor
            print(f"WARNING: camera {name} not measured alone: {type(e).__name__}: {e}")
            continue
        if measured is None or measured.frames < 2:  # one frame gives no rate
            frames = measured.frames if measured is not None else 0
            print(f"WARNING: camera {name} not measured alone: delivered {frames} frame(s) in its measurement")
            continue
        if measured.rate < SOLO_MIN_RATE_FRACTION * fps:
            print(
                f"WARNING: camera {name} measured alone at {measured.rate:.2f} fps, under half the {fps} requested: left out; "
                + "its rate is measured at launch instead"
            )
            continue
        print(
            f"Solo measurement: camera {name} {measured.rate:.2f} fps (uncertainty {measured.uncertainty:.2f}) "
            + f"at {measured.width}x{measured.height}"
        )
        entries.append(
            CameraCalibration(
                index=index,
                name=name,
                position=camera.position,
                requested_width=width,
                requested_height=height,
                requested_fps=fps,
                width=measured.width,
                height=measured.height,
                rate=measured.rate,
                uncertainty=measured.uncertainty,
                frames=measured.frames,
                seconds=seconds,
                gaps=measured.gaps,
            )
        )
    if not entries:
        print("WARNING: no camera could be measured alone; each camera's rate is measured as it starts")
        return None
    return Calibration(
        calibrated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        code_version=code_version(),
        config_file="",  # a Config does not hold its file's name
        cameras=entries,
    )


def run_without_handlers(
    config: Config, camera_idx: int, stop_event: Event, abort_event: Event | None = None, calibration: Calibration | None = None
):
    _ = signal.signal(signal.SIGINT, signal.SIG_IGN)
    _ = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ratrixcam_server.run(config, camera_idx, stop_event, abort_event, calibration)


# Main loop: every SUPERVISOR_PASS seconds, count the cameras and restart any camera process that
# is not running, once its CAMERA_RELAUNCH_DELAY has passed
def run(
    config: Config,
    stop_event: Event,
    abort_event: Event | None = None,
    calibration: Calibration | None = None,
    solo_measure: bool = True,
):
    """abort_event, when given and set by the launcher, tells each camera server at its own
    shutdown to leave its last clip and its pending transfers in temp instead of waiting
    for the drive; it is passed straight through to the servers, as is calibration, the
    cameras' measured frame rates. Without a calibration each camera is first measured by
    itself (measure_cameras_alone) and the result serves as one, unless solo_measure is
    False."""
    print("Settings successfully loaded")

    stills_folder = stills_dir(config.temp_path)
    if not ensure_dir_exists(stills_folder):
        print("ERROR: Stills folder does not exist and could not be created")
        return

    if not ensure_dir_exists(config.temp_path):
        print("ERROR: Temp streaming folder does not exist and could not be created")
        return

    if not os.path.isdir(config.save_path):  # never created here; see ratrixcam_IO
        print(f"ERROR: Save drive folder not found: {config.save_path}")
        return

    place_offline_stills(config)

    inventory = read_camera_inventory()  # what the system reports about the cameras, once, before any is opened
    if inventory is None:
        print("WARNING: the camera inventory could not be read; the cameras are counted and launched as usual")
    else:
        for line in inventory_lines(inventory):
            print(line)

    num_cameras = len(config.cameras)
    if calibration is None and solo_measure:
        # index k is camera k only while the system lists exactly the configured
        # cameras (GitHub #66): with another count a rate could be taken from
        # one camera and used for another
        if inventory is not None and len(inventory) == num_cameras:
            print(
                f"Measuring each camera alone before the launch (about {num_cameras * SOLO_TOTAL_S} s); "
                + "launch with --no_solo_measure to skip"
            )
            calibration = measure_cameras_alone(config)
        else:
            print(
                f"WARNING: the cameras are not measured alone: the inventory does not list exactly the {num_cameras} configured; "
                + "each camera's rate is measured as it starts"
            )

    print("Multicam: Starting cameras...")

    print('Expecting ',num_cameras,'cameras based on config file...')

    camera_processes: list[Process | None] = [None for _ in range(num_cameras)]
    camera_state: list[bool] = [False for _ in range(num_cameras)]
    offline_since: list[float | None] = [None for _ in range(num_cameras)]  # when each dead process was found so
    # p_TTL: Process | None = None  # TTL input, not implemented (see the top of the file)

    devices = 0  # the last count that succeeded
    non_usb: set[str] = set()  # the cameras that are not USB cameras, as warned about on the last pass
    while not stop_event.is_set():
        counted = count_video_devices(non_usb)
        if counted is None:
            have_all_cameras = False  # unknown this pass: nothing is launched; the cameras are still watched below
        else:
            # exactly the configured number, for launch and relaunch alike: process i opens
            # device i, which is right only while the device list holds the configured cameras
            # and nothing else; with one more counted, a dropped camera's relaunch would open
            # the camera above it, already recorded by its own process (GitHub #66)
            have_all_cameras = counted == num_cameras
            if counted < num_cameras and counted != devices:
                print(
                    f"Only detected {counted}/{num_cameras} camera(s), waiting for all to be connected"
                )
            elif counted > num_cameras and counted != devices:
                print(
                    f"Detected {counted} camera(s), {num_cameras} configured: nothing is launched until the count matches "
                    + "(configure the extra camera, or disconnect or disable it)"
                )
            devices = counted

        launched_this_pass = False
        for idx, (process, was_alive, camera_config) in enumerate(
            zip(camera_processes, camera_state, config.cameras)
        ):
            name = camera_name(config.subject_prefix, camera_config.subjID, camera_config.view)
            camera_state[idx] = process is not None and process.is_alive()
            if camera_state[idx]: #still running
                continue
            if process is not None and offline_since[idx] is None:  # its process ended since the last pass
                offline_since[idx] = time.monotonic()
            if was_alive:  # not running, but was on the previous pass: indicate offline in GUI and terminal
                try:
                    _ = shutil.copyfile(BLANK_IMAGE, still_path(stills_folder, name))
                except OSError as e:  # the still is cosmetic; the supervisor must outlive it
                    print(f"WARNING: could not place the offline image for camera {name}: {e.strerror or e}")
                print(
                    f"Camera {name} went offline at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}; "
                    + f"relaunched after {CAMERA_RELAUNCH_DELAY} s once all cameras are counted."
                )
            if not have_all_cameras:
                continue
            since = offline_since[idx]
            if since is not None and time.monotonic() - since < CAMERA_RELAUNCH_DELAY:
                continue  # a camera that went offline waits its delay; a camera never launched does not
            # only when all devices are detected, try to re-launch the ones that went offline
            try:
                if launched_this_pass:  # another camera was launched within this pass of the loop:
                    time.sleep(CAMERA_LAUNCH_PAUSE)  # wait a bit before launching another one
                cam_proc = Process(
                    target=run_without_handlers,
                    args=(config, idx, stop_event, abort_event, calibration),
                )
                cam_proc.start()
                camera_processes[idx] = cam_proc
                offline_since[idx] = None
                launched_this_pass = True
                print(f"Multicam: Started camera {name}")

            except Exception as e:
                print(f"Multicam: error starting camera {name}:", e)

        # TTL input, not implemented (see the top of the file): check its process and restart it
        # if RECORDING_TTL:
        #     if p_TTL is not None and p_TTL.is_alive():
        #         continue
        #     try:
        #         p_TTL = Process(target=ttl.run, args=(...))
        #         print("TTL logging restarted")
        #     except Exception as e:
        #         print(type(e), e)
        #         print("Cannot restart TTL logging")
        _ = stop_event.wait(SUPERVISOR_PASS)

    print("Multicam attempting to shut down nicely")

    timeout = 600  # seconds for the cameras to finish or give up their transfers (a transfer retries for
                   # TRANSFER_RETRY_WINDOW on a failing drive) before they are killed. If on-the-fly
                   # transcoding is revived, allow about half the slice duration on top.
    running = sum(1 for process in camera_processes if process is not None and process.is_alive())
    print(f"Waiting for {running} camera process(es) to terminate...")
    print("*" * 60)
    print("SUMMARY: each camera's clips against its rate, as the cameras finish")
    for _ in range(int(timeout / 0.1)):
        all_cameras_terminated = all(
            process is None or not process.is_alive() for process in camera_processes
        )
        # TTL_terminated = p_TTL is None or not p_TTL.is_alive()  # TTL input, not implemented
        if all_cameras_terminated:
            break
        time.sleep(0.1)  # wait a bit before trying again
    else:
        print("Multicam: Timed out waiting for child processes to terminate, killing")
        # in case termination fails, kill
        for process, camera_config in zip(camera_processes, config.cameras):
            if process is None or not process.is_alive():
                continue
            name = camera_name(config.subject_prefix, camera_config.subjID, camera_config.view)
            print(f"Camera {name} failed to terminate, killing process")
            process.kill()
        # TTL input, not implemented (see the top of the file)
        # if p_TTL is not None:
        #     print("TTL logging failed to terminate, killing process")
        #     p_TTL.kill()

    print("ratrixcam multi: shutdown complete")


def main():
    stop_event = multiprocessing.Event()

    def stop():
        # Thread is needed to prevent dead lock with stop_event.wait
        Thread(target=stop_event.set).start()

    def int_handler(_sig: int, _frame: FrameType | None):
        print(
            "Received signal to terminate, shutting down gracefully.\nTo force exit, press Ctrl+C again."
        )
        stop()
        _ = signal.signal(signal.SIGINT, signal.SIG_DFL)

    _ = signal.signal(signal.SIGINT, int_handler)
    _ = signal.signal(signal.SIGTERM, lambda sig, frame: stop())

    parser = argparse.ArgumentParser(
        description="ratrixcam multi-camera supervisor", add_help=False
    )
    _ = parser.add_argument("-c", "--config", type=str, required=True)
    args = vars(parser.parse_args())

    print("Accessing settings file...")  # get settings from the json file
    config = load_settings(args["config"])  # pyright: ignore[reportAny]  # argparse hands back Any
    if config is None:
        return

    run(config, stop_event)


if __name__ == "__main__":
    main()
