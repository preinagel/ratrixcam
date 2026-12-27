"""gui/config_editor.py: the config editor's server. It keeps the legal values in the file
named by --options, reads a config for editing, and writes the one the form produces only
after the camera code's own checks pass, through a temporary file and a rename, into a
folder that exists, never inside the temp or save folder."""

import http.client
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

GUI_DIR = Path(__file__).resolve().parents[1]
EDITOR = GUI_DIR / "config_editor.py"
Server = tuple[str, Path]  # base url, options file


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = cast(object, s.getsockname()[1])
        assert isinstance(port, int)
        return port


def open_url(request: str | urllib.request.Request) -> http.client.HTTPResponse:
    return cast(http.client.HTTPResponse, urllib.request.urlopen(request))


def decode(body: bytes) -> dict[str, object]:
    return cast(dict[str, object], json.loads(body or b"null"))


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    options_file = tmp_path_factory.mktemp("options") / "local_options.json"
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(EDITOR), "--port", str(port), "--options", str(options_file), "--no-browser"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            open_url(base + "/").close()
            break
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.1)
    else:
        proc.terminate()
        raise RuntimeError("config_editor.py did not start")
    yield base, options_file
    proc.terminate()
    _ = proc.wait(timeout=5)


def call(base: str, method: str, path: str, body: object = None) -> tuple[int, dict[str, object]]:
    """(status code, decoded JSON body) for a request to the editor's API."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, method=method, data=data, headers={"Content-Type": "application/json"})
    try:
        with open_url(req) as r:
            return r.status, decode(r.read())
    except urllib.error.HTTPError as e:
        return e.code, decode(e.read())


def good_config(tmp_path: Path) -> dict[str, object]:
    return {
        "machine_name": "Test Mac",
        "save_path": str(tmp_path / "save") + "/",
        "temp_path": str(tmp_path / "temp") + "/",
        "study_label": "Test",
        "subject_prefix": "subj",
        "time_slice": 60,
        "cameras": [
            {"subjID": "000", "view": "view1", "position": "A"},
            {"subjID": "999", "view": "view1", "position": "B", "width": 640, "height": 480},
        ],
        "default_crf": 25,
        "default_fps": 30,
        "default_width": 640,
        "default_height": 480,
        "default_cam_exposure": 0,
        "preview_interval": 1,
    }


def problems(reply: dict[str, object]) -> str:
    found = reply.get("problems")
    assert isinstance(found, list)
    return "\n".join(str(p) for p in cast(list[object], found))


# ---------- writing ----------

def test_good_config_is_written_through_a_temporary_file(server: Server, tmp_path: Path):
    base, _ = server
    target = tmp_path / "camera_config.json"
    code, reply = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
    assert code == 200, reply
    assert reply == {"ok": True, "path": str(target)}
    assert target.is_file()
    assert not (tmp_path / "camera_config.json.tmp").exists(), "the temporary file must be renamed away"
    text = target.read_text()
    assert json.loads(text) == good_config(tmp_path)
    lines = text.splitlines()
    assert lines[1].startswith('  "machine_name"'), "run-level fields first"
    assert lines[-2].startswith('  "preview_interval"'), "advanced defaults last"
    camera_lines = [l for l in lines if l.startswith('    {"subjID"')]
    assert len(camera_lines) == 2, "one camera per line"


def test_tilde_in_paths_is_expanded_in_the_file(server: Server, tmp_path: Path):
    base, _ = server
    config = good_config(tmp_path)
    config["temp_path"] = "~/Desktop/temp/"
    target = tmp_path / "cfg.json"
    code, _ = call(base, "PUT", f"/api/config?path={target}", config)
    assert code == 200
    written = decode(target.read_bytes())
    assert written["temp_path"] == str(Path.home() / "Desktop" / "temp") + "/"


def test_a_saved_file_holds_every_run_level_key_even_an_empty_prefix(server: Server, tmp_path: Path):
    """The recorder's config has no defaults for the run-level fields, so the file the editor
    writes must state them all; an empty subject prefix is written as "", not dropped."""
    base, _ = server
    config = good_config(tmp_path)
    config["subject_prefix"] = ""
    target = tmp_path / "every_key.json"
    code, reply = call(base, "PUT", f"/api/config?path={target}", config)
    assert code == 200, reply
    written = decode(target.read_bytes())
    for key in ("machine_name", "save_path", "temp_path", "study_label", "subject_prefix", "time_slice", "cameras",
                "default_crf", "default_fps", "default_width", "default_height", "default_cam_exposure", "preview_interval"):
        assert key in written, key
    assert written["subject_prefix"] == ""
    code, reply = call(base, "GET", f"/api/config?path={target}")  # loads back as the same choice, with no problem
    assert code == 200 and reply["exists"] is True and reply["problems"] == []
    assert cast(dict[str, object], reply["config"])["subject_prefix"] == ""
    missing = good_config(tmp_path)
    del missing["default_crf"]
    code, reply = call(base, "PUT", f"/api/config?path={tmp_path / 'no_crf.json'}", missing)
    assert code == 400 and "default_crf" in problems(reply)  # the recorder refuses it, so the editor does not write it


def test_overwriting_a_config_keeps_a_dated_copy_of_the_previous_one(server: Server, tmp_path: Path):
    base, _ = server
    target = tmp_path / "camera_config.json"
    old = '{"old": "contents"}\n'
    _ = target.write_text(old)
    code, reply = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
    assert code == 200, reply
    copy = Path(str(reply["previous"]))
    assert copy.parent == tmp_path
    head, date, clock = copy.name.removesuffix(".json").split("_")[-3:]
    assert copy.name.startswith("camera_config.previous_") and copy.suffix == ".json"
    assert head == "config.previous" and len(date) == 8 and len(clock) == 6 and (date + clock).isdigit()
    assert copy.read_text() == old
    assert decode(target.read_bytes()) == good_config(tmp_path)
    # a second overwrite, even within the same second, leaves the first copy alone
    second = target.read_text()
    code, again = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
    assert code == 200, again
    assert again["previous"] != reply["previous"]
    assert copy.read_text() == old
    assert Path(str(again["previous"])).read_text() == second


def test_saving_to_a_new_path_makes_no_copy(server: Server, tmp_path: Path):
    base, _ = server
    target = tmp_path / "new.json"
    code, reply = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
    assert code == 200
    assert reply == {"ok": True, "path": str(target)}
    assert list(tmp_path.iterdir()) == [target]


def test_a_copy_that_cannot_be_made_is_reported_and_the_config_is_still_saved(server: Server, tmp_path: Path):
    base, _ = server
    # the file and its temporary name fit in 255 bytes, the dated copy's name does not
    target = tmp_path / ("c" * 240 + ".json")
    _ = target.write_text("{}")
    code, reply = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
    assert code == 200, reply
    assert "could not keep a copy of the previous file" in str(reply["previous_error"])
    assert "previous" not in reply
    assert decode(target.read_bytes()) == good_config(tmp_path)


def test_saving_over_the_options_file_is_refused(server: Server, tmp_path: Path):
    base, options_file = server
    _ = call(base, "GET", "/api/options")  # makes sure the file is there
    before = options_file.read_bytes()
    link = tmp_path / "link.json"
    link.symlink_to(options_file)
    for target in (options_file, link):
        code, reply = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
        assert code == 400
        assert "options file" in problems(reply)
    assert options_file.read_bytes() == before
    assert link.is_symlink()
    assert not list(options_file.parent.glob("*.previous_*"))


def test_name_not_ending_in_json_is_refused(server: Server, tmp_path: Path):
    base, _ = server
    target = tmp_path / "camera_config.txt"
    code, reply = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
    assert code == 400
    assert "must end in .json" in problems(reply)
    assert not target.exists()


@pytest.mark.parametrize("folder", ["temp", "save"])
def test_location_inside_the_temp_or_save_folder_is_refused(server: Server, tmp_path: Path, folder: str):
    base, _ = server
    (tmp_path / folder).mkdir()
    target = tmp_path / folder / "camera_config.json"
    code, reply = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
    assert code == 400
    assert "inside the temp or save folder" in problems(reply)
    assert not target.exists()


def test_missing_folder_is_refused_not_created(server: Server, tmp_path: Path):
    base, _ = server
    target = tmp_path / "typo" / "camera_config.json"
    code, reply = call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))
    assert code == 400
    assert "does not exist" in problems(reply)
    assert not (tmp_path / "typo").exists()


def test_duplicate_camera_is_refused_with_both_reasons(server: Server, tmp_path: Path):
    base, _ = server
    config = good_config(tmp_path)
    cameras = cast(list[dict[str, object]], config["cameras"])
    cameras.append(dict(cameras[0]))
    target = tmp_path / "dup.json"
    code, reply = call(base, "PUT", f"/api/config?path={target}", config)
    assert code == 400
    text = problems(reply)
    assert "repeats subjID '000' and view 'view1'" in text
    assert "repeats position A" in text
    assert not target.exists()


def test_missing_field_is_refused(server: Server, tmp_path: Path):
    base, _ = server
    config = good_config(tmp_path)
    del config["time_slice"]
    code, reply = call(base, "PUT", f"/api/config?path={tmp_path / 'x.json'}", config)
    assert code == 400
    assert "time_slice" in problems(reply)


def test_non_object_is_refused(server: Server, tmp_path: Path):
    base, _ = server
    code, reply = call(base, "PUT", f"/api/config?path={tmp_path / 'x.json'}", [1, 2])
    assert code == 400
    assert problems(reply)


# ---------- reading ----------

def test_existing_config_is_read_back_with_its_problems(server: Server, tmp_path: Path):
    base, _ = server
    config = good_config(tmp_path)
    cameras = cast(list[dict[str, object]], config["cameras"])
    cameras.append(dict(cameras[1]))
    target = tmp_path / "read.json"
    _ = target.write_text(json.dumps(config))
    code, reply = call(base, "GET", f"/api/config?path={target}")
    assert code == 200
    assert reply["exists"] is True
    assert reply["config"] == config
    assert "repeats position B" in problems(reply)


def test_missing_config_reports_absence(server: Server, tmp_path: Path):
    base, _ = server
    code, reply = call(base, "GET", f"/api/config?path={tmp_path / 'none.json'}")
    assert code == 200
    assert reply["exists"] is False


# ---------- legal values ----------

def test_options_file_is_created_with_placeholders(server: Server):
    base, options_file = server
    code, reply = call(base, "GET", "/api/options")
    assert code == 200
    assert options_file.is_file()
    options = cast(dict[str, list[object]], reply["options"])
    assert options["time_slice"] == [60, 600]
    assert options["camera_crf"] == []
    assert len(options["machine_name"]) == 1
    assert reply["machine_mismatch"] is False
    assert "machine_name" not in reply or reply.get("machine_name") is None


def test_the_fresh_form_saved_as_is_holds_eight_cameras_cam1_to_cam8_and_validates(server: Server, tmp_path: Path):
    """The form composes a fresh config from the served `fresh` values (run-level fields and
    cameras) and `presets` (the advanced fields, the resolution split into width and height),
    as config_editor.js's emptyConfig and fileObject do; saved untouched, it must pass the
    recorder's checks and hold exactly the eight cameras in order."""
    base, _ = server
    _, reply = call(base, "GET", "/api/options")
    fresh = cast(dict[str, object], reply["fresh"])
    presets = cast(dict[str, object], reply["presets"])
    cameras = cast(list[dict[str, object]], fresh["cameras"])
    assert cameras == [{"subjID": "000", "view": f"cam{n}", "position": p} for n, p in enumerate("ABCDEFGH", 1)]
    views = cast(dict[str, list[object]], reply["options"])["view"]
    assert all(cam["view"] in views for cam in cameras)  # on the menus, so the form shows them as legal
    width, height = (int(v) for v in str(presets["default_resolution"]).split("x"))
    config: dict[str, object] = {
        **{k: v for k, v in fresh.items()},
        "default_crf": presets["default_crf"], "default_fps": presets["default_fps"],
        "default_width": width, "default_height": height,
        "default_cam_exposure": presets["default_cam_exposure"], "preview_interval": presets["preview_interval"],
    }
    target = tmp_path / "fresh.json"
    code, saved = call(base, "PUT", f"/api/config?path={target}", config)
    assert code == 200, saved
    written = decode(target.read_bytes())
    assert written["cameras"] == cameras and written["study_label"] == "Test" and written["subject_prefix"] == "subj"
    code, back = call(base, "GET", f"/api/config?path={target}")
    assert code == 200 and back["problems"] == []
    _, after = call(base, "PUT", "/api/options", reply)  # saving the options never stores the fresh form
    assert after == {"ok": True} and "fresh" not in json.loads(server[1].read_text())


def test_options_round_trip_and_reset(server: Server):
    base, _ = server
    _, reply = call(base, "GET", "/api/options")
    options = cast(dict[str, list[object]], reply["options"])
    options["view"].append("tail")
    code, _ = call(base, "PUT", "/api/options", reply)
    assert code == 200

    def views() -> list[object]:
        return cast(dict[str, list[object]], call(base, "GET", "/api/options")[1]["options"])["view"]

    assert "tail" in views()
    code, _ = call(base, "PUT", "/api/options?reset=1", {})
    assert code == 200
    assert "tail" not in views()


def test_an_older_options_file_gains_the_fresh_form_s_values_so_the_form_opens_clean(server: Server):
    """A legal-values file from before the fresh form keeps its own lists; on reading it, the
    values the fresh form uses are appended to the lists that lack them and written back."""
    base, options_file = server
    _, reply = call(base, "GET", "/api/options")
    older = cast(dict[str, list[object]], reply["options"])
    older["view"] = ["view1"]
    older["study_label"] = ["OldStudy"]
    older["subjID"] = ["123"]
    code, _ = call(base, "PUT", "/api/options", reply)
    assert code == 200
    _, migrated = call(base, "GET", "/api/options")
    options = cast(dict[str, list[object]], migrated["options"])
    assert options["view"] == ["view1"] + [f"cam{n}" for n in range(1, 9)]  # appended, the old entry kept
    assert options["study_label"] == ["OldStudy", "Test"] and options["subjID"] == ["123", "000"]
    fresh = cast(dict[str, object], migrated["fresh"])
    for key in ("study_label", "subject_prefix", "time_slice", "save_path", "temp_path"):
        assert fresh[key] in options[key], key  # every fresh value is on its menu: the form reports no problem
    for camera in cast(list[dict[str, object]], fresh["cameras"]):
        assert camera["subjID"] in options["subjID"] and camera["view"] in options["view"]
    assert json.loads(options_file.read_text())["options"]["view"][-1] == "cam8"  # written back with the file
    code, _ = call(base, "PUT", "/api/options?reset=1", {})  # leave the shared server as it was
    assert code == 200


# ---------- the last config ----------

def recorded(options_file: Path) -> object:
    return decode(options_file.read_bytes()).get("last_config")


def test_a_successful_save_or_load_records_the_path(server: Server, tmp_path: Path):
    base, options_file = server
    saved = tmp_path / "saved.json"
    assert call(base, "PUT", f"/api/config?path={saved}", good_config(tmp_path))[0] == 200
    assert recorded(options_file) == str(saved)
    loaded = tmp_path / "loaded.json"
    _ = loaded.write_text(json.dumps(good_config(tmp_path)))
    assert call(base, "GET", f"/api/config?path={loaded}")[0] == 200
    assert recorded(options_file) == str(loaded)


def test_the_last_config_route_gives_the_path_only_while_the_file_exists(server: Server, tmp_path: Path):
    base, _ = server
    _ = call(base, "DELETE", "/api/last-config")
    assert call(base, "GET", "/api/last-config") == (200, {"path": ""})
    target = tmp_path / "last.json"
    assert call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))[0] == 200
    assert call(base, "GET", "/api/last-config") == (200, {"path": str(target)})
    target.unlink()
    assert call(base, "GET", "/api/last-config") == (200, {"path": ""})


def test_clearing_removes_the_key_and_leaves_the_rest(server: Server, tmp_path: Path):
    base, options_file = server
    assert call(base, "PUT", f"/api/config?path={tmp_path / 'c.json'}", good_config(tmp_path))[0] == 200
    before = decode(options_file.read_bytes())
    assert call(base, "DELETE", "/api/last-config") == (200, {"ok": True})
    del before["last_config"]
    assert decode(options_file.read_bytes()) == before
    assert call(base, "DELETE", "/api/last-config") == (200, {"ok": True})  # nothing to remove
    assert decode(options_file.read_bytes()) == before


def test_a_failed_save_or_load_or_a_probe_keeps_the_recorded_path(server: Server, tmp_path: Path):
    base, options_file = server
    good = tmp_path / "good.json"
    assert call(base, "PUT", f"/api/config?path={good}", good_config(tmp_path))[0] == 200
    assert call(base, "PUT", f"/api/config?path={tmp_path / 'bad.json'}", [1, 2])[0] == 400
    broken = tmp_path / "broken.json"
    _ = broken.write_text("{not json")
    assert "error" in call(base, "GET", f"/api/config?path={broken}")[1]
    listed = tmp_path / "list.json"
    _ = listed.write_text("[1, 2]")
    _ = call(base, "GET", f"/api/config?path={listed}")
    _ = call(base, "GET", f"/api/config?path={tmp_path / 'none.json'}")
    other = tmp_path / "other.json"
    _ = other.write_text(json.dumps(good_config(tmp_path)))
    assert call(base, "GET", f"/api/config?path={other}&probe=1")[1]["exists"] is True
    assert recorded(options_file) == str(good)


def test_saving_or_resetting_the_legal_values_keeps_the_recorded_path(server: Server, tmp_path: Path):
    base, options_file = server
    _, stale = call(base, "GET", "/api/options")  # what an open page holds
    stale["last_config"] = str(tmp_path / "stale.json")
    target = tmp_path / "kept.json"
    assert call(base, "PUT", f"/api/config?path={target}", good_config(tmp_path))[0] == 200
    assert call(base, "PUT", "/api/options", stale)[0] == 200
    assert recorded(options_file) == str(target)
    assert call(base, "PUT", "/api/options?reset=1", {})[0] == 200
    assert recorded(options_file) == str(target)
    _ = call(base, "DELETE", "/api/last-config")
    assert call(base, "PUT", "/api/options", stale)[0] == 200  # nor does it bring a cleared one back
    assert recorded(options_file) is None
    assert call(base, "PUT", "/api/options?reset=1", {})[0] == 200  # leave the shared server as it was


def test_malformed_options_are_refused(server: Server):
    base, _ = server
    assert call(base, "PUT", "/api/options", {"options": 3})[0] == 400
    assert call(base, "PUT", "/api/options", [])[0] == 400
