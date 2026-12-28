#!/usr/bin/env python3
"""Serve the camera config editor on localhost and do its file work.

    python3 config_editor.py [--port N]

The page (config_editor.html) is a form whose fields are drop-down menus fed from a list of
legal values kept on this machine in local_options.json (next to this script, not in git).
The server reads and writes that file, reads a config file for editing and writes the one
the form produces, after checking it with the camera code's own Config class when that can
be imported. It never touches a temp folder. Python standard library only.
"""

import argparse
import json
import os
import socket
import sys
import uuid
import webbrowser
from datetime import datetime
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast, final, override
from urllib.parse import parse_qs, unquote, urlsplit

GUI_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(GUI_DIR)
OPTIONS_FILE = os.path.join(GUI_DIR, "local_options.json")  # replaced by --options
POSITIONS = ["A", "B", "C", "D", "E", "F", "G", "H"]
# the camera code's own validation, when available (it needs pydantic); the fallback below
# checks the same things more loosely
sys.path.insert(0, REPO_DIR)
try:
    from ratrixcam_utils import Config as CameraConfigClass
except Exception:  # noqa: BLE001  (any import problem: pydantic missing, repo moved)
    CameraConfigClass = None

# legal values shipped with a fresh options file; the user extends them with "Add new...".
# The per-camera override lists (camera_*) start empty: a camera uses the run's defaults
# unless the user deliberately adds a value to choose from. Resolutions are one value
# ("640x480"), written to the file as width and height.
SHIPPED_OPTIONS: dict[str, list[object]] = {
    "machine_name": [socket.gethostname().split(".")[0]],
    "study_label": ["Test"],
    "subject_prefix": ["subj"],
    "subjID": ["000"],
    "view": [f"cam{n}" for n in range(1, 9)],  # the fresh form's eight views
    # 600 s = the manual's recommended clip length, balancing trade-offs between
    # the total number of files, the speed of opening and ease of manipulating
    # individual clips, the meaningful duration of behavior captured in a clip,
    # and sufficient granularity of compression decisions. 60 s = the
    # recommended clip length for rig tests.
    "time_slice": [60, 600],
    "save_path": ["/Volumes/data/"],
    "temp_path": ["/Volumes/temp/ratrixcam/"], #"temp_path": [os.path.expanduser("~/Desktop/temp/")],
    "default_crf": [25],
    "default_fps": [30],
    "default_resolution": ["640x480"],
    "preview_interval": [1],
    "camera_crf": [],
    "camera_fps": [],
    "camera_resolution": [],
}
# what the advanced fields are set to on a fresh form
PRESETS: dict[str, object] = {
    "default_crf": 25,
    "default_fps": 30,
    "default_resolution": "640x480",
    "default_cam_exposure": 0, # unsupported feature, kept for future development
    "preview_interval": 1,
}
# what a fresh form (no file loaded) starts with, the starting point for a new rig's setup:
# the first shipped value of each run-level field (the machine name left unset: absent means
# the hostname) and eight cameras, subject "000", views cam1 to cam8 at positions A to H, no
# per-camera overrides; the advanced fields take PRESETS. Served with the options, not stored.
FRESH_FORM: dict[str, object] = {
    "study_label": SHIPPED_OPTIONS["study_label"][0],
    "subject_prefix": SHIPPED_OPTIONS["subject_prefix"][0],
    "time_slice": SHIPPED_OPTIONS["time_slice"][0],
    "save_path": SHIPPED_OPTIONS["save_path"][0],
    "temp_path": SHIPPED_OPTIONS["temp_path"][0],
    "cameras": [{"subjID": "000", "view": f"cam{n}", "position": position} for n, position in enumerate("ABCDEFGH", 1)],
}
# the file's key order: run-level fields, the cameras, then the advanced defaults at the end
FILE_KEY_ORDER = ["machine_name", "save_path", "temp_path", "study_label", "subject_prefix", "time_slice", "cameras",
                  "default_crf", "default_fps", "default_width", "default_height", "default_cam_exposure", "preview_interval"]
CAMERA_KEY_ORDER = ["subjID", "view", "position", "crf", "fps", "width", "height", "exposure"]


def machine_id() -> str:
    """The first network interface's hardware address, or the host name when the platform
    gives none (uuid.getnode then returns a random number with its multicast bit set)."""
    node = uuid.getnode()
    if node & (1 << 40):
        return "host:" + socket.gethostname()
    return ":".join(f"{(node >> shift) & 0xFF:02x}" for shift in range(40, -1, -8))


def load_options(options_file: str) -> dict[str, object]:
    """The options file, created with the shipped values on first use; a list or preset this
    version knows and the file lacks is added, so an older file keeps working."""
    try:
        with open(options_file) as f:
            held = cast(object, json.load(f))
    except (OSError, ValueError):
        held = None
    data: dict[str, object] = (
        cast(dict[str, object], held)
        if isinstance(held, dict)
        else {"machine_id": machine_id(), "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    )
    loaded = cast(object, json.loads(json.dumps(data)))  # what the file held, to tell a migration from a plain read
    options = cast(dict[str, list[object]], data.setdefault("options", {}))
    for key, values in SHIPPED_OPTIONS.items():
        _ = options.setdefault(key, list(values))
    old_name = data.pop("machine_name", None)  # an earlier version kept the name here
    if isinstance(old_name, str) and old_name and old_name not in options["machine_name"]:
        options["machine_name"].append(old_name)
    for key in [k for k in options if k not in SHIPPED_OPTIONS]:
        del options[key]  # a list an earlier version of the editor kept
    # the fresh form's values join the lists an older file lacks them in, so that the form
    # opens without a "(not in list)" entry on any installation; a one-time migration
    for key in ("study_label", "subject_prefix", "time_slice", "save_path", "temp_path"):
        if FRESH_FORM[key] not in options[key]:
            options[key].append(FRESH_FORM[key])
    for camera in cast(list[dict[str, object]], FRESH_FORM["cameras"]):
        for key in ("subjID", "view"):
            if camera[key] not in options[key]:
                options[key].append(camera[key])
    for key in ("save_path", "temp_path"):
        options[key] = [os.path.expanduser(p) if isinstance(p, str) else p for p in options[key]]
    presets = cast(dict[str, object], data.setdefault("presets", {}))
    for key, value in PRESETS.items():
        _ = presets.setdefault(key, value)
    # written back only when something was filled in or migrated: this runs on every read of
    # the options, and a needless rewrite could overwrite a value being saved at the same time
    if data != loaded:
        write_json(options_file, data)
    return data


def set_last_config(options_file: str, path: str | None) -> None:
    """Keep path in the options file as the config the editor opens on; None removes
    the key. A file that cannot be written is left as it was: the load or save that
    led here has succeeded."""
    try:
        data = load_options(options_file)
        if data.get("last_config") == path:
            return
        if path is None:
            del data["last_config"]
        else:
            data["last_config"] = path
        write_json(options_file, data)
    except OSError:
        pass


def last_config(options_file: str) -> str:
    """The recorded config's path, or "" when none is recorded or the file is gone."""
    path = load_options(options_file).get("last_config")
    return path if isinstance(path, str) and os.path.isfile(path) else ""


def config_text(data: dict[str, object]) -> str:
    """The config as written: keys in FILE_KEY_ORDER, one camera per line, like the
    hand-written configs."""
    lines = ["{"]
    keys = [k for k in FILE_KEY_ORDER if k in data] + [k for k in data if k not in FILE_KEY_ORDER]
    for i, key in enumerate(keys):
        comma = "," if i < len(keys) - 1 else ""
        if key == "cameras":
            cams: list[str] = []
            for cam in cast(list[dict[str, object]], data["cameras"]):
                ordered = {k: cam[k] for k in CAMERA_KEY_ORDER if k in cam}
                ordered.update({k: v for k, v in cam.items() if k not in ordered})
                cams.append("    " + json.dumps(ordered, separators=(", ", ": ")))
            lines.append('  "cameras": [')
            lines.append(",\n".join(cams))
            lines.append("  ]" + comma)
        else:
            lines.append(f"  {json.dumps(key)}: {json.dumps(data[key])}{comma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def write_json(path: str, data: object) -> None:
    """Write pretty JSON through a temporary file in the same folder, then rename, so a
    reader never sees a half-written file."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        _ = f.write("\n")
    os.replace(tmp, path)


def expand(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def same_path(a: str, b: str) -> bool:
    """Whether two paths name one file, through links and, when both exist, through
    a difference in letter case on a file system that ignores it."""
    if os.path.realpath(a) == os.path.realpath(b):
        return True
    return os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b)


def keep_previous(target: str) -> str:
    """Copy the file at target to a dated file beside it and return the copy's path.
    An existing file is never written over: a taken name gets a number."""
    with open(target, "rb") as f:
        contents = f.read()
    stem, suffix = os.path.splitext(target)
    base = f"{stem}.previous_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    copy = base + suffix
    number = 1
    while os.path.lexists(copy):
        number += 1
        copy = f"{base}_{number}{suffix}"
    with open(copy, "xb") as f:
        _ = f.write(contents)
    return copy


def check_config(data: object) -> list[str]:
    """Problems that would stop the camera program from loading this config, as messages;
    empty when it is fine."""
    if CameraConfigClass is not None:
        try:
            _ = CameraConfigClass.model_validate(data)
        except Exception as e:  # noqa: BLE001  (pydantic's ValidationError, or a TypeError)
            return [line.strip() for line in str(e).splitlines() if line.strip()]
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["the config must be a JSON object"]
    fields = cast(dict[str, object], data)
    for key in ("cameras", "study_label", "subject_prefix", "default_fps", "default_width", "default_height",
                "default_cam_exposure", "time_slice", "preview_interval", "save_path", "temp_path"):
        if key not in fields:
            problems.append(f"missing field: {key}")
    cameras_field = fields.get("cameras")
    cameras: list[object]
    if isinstance(cameras_field, list):
        cameras = cast(list[object], cameras_field)
    else:
        problems.append("cameras must be a list")
        cameras = []
    seen_names: set[tuple[str, str]] = set()
    seen_positions: set[str] = set()
    for idx, cam_item in enumerate(cameras, start=1):
        if not isinstance(cam_item, dict):
            problems.append(f"camera {idx} is not an object")
            continue
        cam = cast(dict[str, object], cam_item)
        key = (str(cam.get("subjID")), str(cam.get("view")))
        if key in seen_names:
            problems.append(f"camera {idx} repeats subjID {key[0]!r} and view {key[1]!r}")
        seen_names.add(key)
        pos = cam.get("position")
        if pos not in POSITIONS:
            problems.append(f"camera {idx} position must be one of {''.join(POSITIONS)}")
        elif pos in seen_positions:
            problems.append(f"camera {idx} repeats position {pos}")
        if isinstance(pos, str):
            seen_positions.add(pos)
    if not cameras:
        problems.append("at least one camera is needed")
    return problems


@final
class EditorHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, options_file: str, **kwargs: Any):  # pyright: ignore[reportExplicitAny, reportAny]  # the base class's own untyped arguments
        self.options_file: str = options_file
        super().__init__(*args, directory=GUI_DIR, **kwargs)  # pyright: ignore[reportAny]

    # ----- helpers -----

    def send_json(self, data: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        _ = self.wfile.write(body)

    def read_body(self) -> object:
        length = int(self.headers.get("Content-Length") or 0)
        return cast(object, json.loads(self.rfile.read(length) or b"null"))

    def query(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}

    @override
    def end_headers(self) -> None:
        # the page files change between sessions: never let the browser cache them
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass

    # ----- routes -----

    @override
    def do_GET(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path == "/":
            self.path = "/config_editor.html"
        if path == "/api/options":
            data = load_options(self.options_file)
            data["machine_id_now"] = machine_id()
            data["machine_mismatch"] = data.get("machine_id") != data["machine_id_now"]
            data["options_file"] = self.options_file
            data["fresh"] = json.loads(json.dumps(FRESH_FORM))  # a copy: the form may edit what it gets
            self.send_json(data)
            return
        if path == "/api/last-config":
            self.send_json({"path": last_config(self.options_file)})
            return
        if path == "/api/config":
            target = expand(self.query().get("path", ""))
            if not os.path.isfile(target):
                self.send_json({"path": target, "exists": False})
                return
            try:
                with open(target) as f:
                    text = f.read()
                data = cast(object, json.loads(text))
            except (OSError, ValueError) as e:
                self.send_json({"path": target, "exists": True, "error": str(e)})
                return
            answer: dict[str, object] = {"path": target, "exists": True, "config": data, "problems": check_config(data)}
            # probe=1 only asks what is there (before a save): not a load
            if self.query().get("probe") != "1" and isinstance(data, dict):
                set_last_config(self.options_file, target)
            self.send_json(answer)
            return
        super().do_GET()

    def do_PUT(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path == "/api/options":
            if self.query().get("reset") == "1":
                fresh: dict[str, object] = {
                    "machine_id": machine_id(),
                    "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "options": {k: list(v) for k, v in SHIPPED_OPTIONS.items()},
                    "presets": dict(PRESETS),
                }
                held = load_options(self.options_file)
                if "last_config" in held:  # not a legal value: a reset keeps it
                    fresh["last_config"] = held["last_config"]
                write_json(self.options_file, fresh)
                self.send_json({"ok": True})
                return
            body = self.read_body()
            if not isinstance(body, dict):
                self.send_json({"error": "options must be an object"}, HTTPStatus.BAD_REQUEST)
                return
            data = cast(dict[str, object], body)
            if not isinstance(data.get("options"), dict):
                self.send_json({"error": "options must be an object"}, HTTPStatus.BAD_REQUEST)
                return
            data["machine_id"] = machine_id()  # saving from this machine binds the file to it
            for key in ("machine_id_now", "machine_mismatch", "options_file", "fresh", "machine_name"):  # added by GET, not stored
                _ = data.pop(key, None)
            # only loads, saves and New change last_config: the page's copy may be old
            _ = data.pop("last_config", None)
            held = load_options(self.options_file)
            if "last_config" in held:
                data["last_config"] = held["last_config"]
            write_json(self.options_file, data)
            self.send_json({"ok": True})
            return
        if path == "/api/config":
            target = expand(self.query().get("path", ""))
            body = self.read_body()
            problems = check_config(body)
            config = cast(dict[str, object], body) if isinstance(body, dict) else None
            if config is not None:
                # the camera code does not expand ~: paths go into the file absolute
                for key in ("temp_path", "save_path"):
                    value = config.get(key)
                    if isinstance(value, str) and value.startswith("~"):
                        config[key] = os.path.expanduser(value)
            if not target.lower().endswith(".json"):
                problems.append("the file name must end in .json")
            if same_path(target, self.options_file):
                problems.append("the config must not be saved over the editor's options file")
            if config is not None:
                folders = {os.path.abspath(expand(str(config[k]))) for k in ("temp_path", "save_path") if config.get(k)}
                if any(os.path.commonpath([os.path.abspath(target), f]) == f for f in folders):  # at any depth
                    problems.append("the config must not be saved inside the temp or save folder")
            if not os.path.isdir(os.path.dirname(target)):
                # a missing folder is more likely a typo in the path box than a wish
                problems.append(f"the folder {os.path.dirname(target)} does not exist")
            if problems or config is None:
                self.send_json({"ok": False, "problems": problems}, HTTPStatus.BAD_REQUEST)
                return
            reply: dict[str, object] = {"ok": True, "path": target}
            try:
                tmp = target + ".tmp"
                with open(tmp, "w") as f:
                    _ = f.write(config_text(config))
                if os.path.isfile(target):
                    # a copy that cannot be made is reported; the save still happens
                    try:
                        reply["previous"] = keep_previous(target)
                    except OSError as e:
                        reply["previous_error"] = f"could not keep a copy of the previous file: {e.strerror or e}"
                os.replace(tmp, target)
            except OSError as e:
                self.send_json({"ok": False, "problems": [f"could not write {target}: {e.strerror or e}"]}, HTTPStatus.BAD_REQUEST)
                return
            set_last_config(self.options_file, target)
            self.send_json(reply)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_DELETE(self) -> None:
        if unquote(urlsplit(self.path).path) == "/api/last-config":
            set_last_config(self.options_file, None)
            self.send_json({"ok": True})
            return
        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve the ratrixcam camera config editor.")
    _ = parser.add_argument("--port", type=int, default=8080, help="away from 8000-8009, where the camera program's viewer lives")
    _ = parser.add_argument("--options", default=OPTIONS_FILE, help="the legal-values file (default: local_options.json next to this script)")
    _ = parser.add_argument("--no-browser", action="store_true", help="only serve; do not open the page in the browser")
    args = parser.parse_args()
    port = int(cast(int, args.port))
    options_file = os.path.abspath(os.path.expanduser(cast(str, args.options)))
    _ = load_options(options_file)
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(EditorHandler, options_file=options_file))
    address = f"http://127.0.0.1:{port}/"
    print(f"ratrixcam config editor: {address}   (options in {options_file}; Ctrl-C to stop)")
    if CameraConfigClass is None:
        print("note: the camera code's Config class could not be imported; configs are checked loosely")
    if not cast(bool, args.no_browser):
        _ = webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
