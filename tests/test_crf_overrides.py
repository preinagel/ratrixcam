"""compress_drive's command-line values, without running it: --crf and --crf_for as
parse_crf_overrides reads them, and --motion_review with its older form."""

import argparse
import re
from typing import cast

import pytest

import compress_drive  # conftest puts the videoproc folder on the path


def test_without_crf_for_there_is_no_override_by_camera():
    assert compress_drive.parse_crf_overrides(None, None) == {}
    assert compress_drive.parse_crf_overrides(None, []) == {}
    assert compress_drive.parse_crf_overrides(28, None) == {}  # --crf is only checked here


@pytest.mark.parametrize(
    "crf_for, by_camera",
    [
        (["901_view1=0", "902_view2=51"], {"901_view1": 0, "902_view2": 51}),
        # of two for one camera the last counts
        (["901_view1=23", "902_view2=30", "901_view1=18"], {"901_view1": 18, "902_view2": 30}),
        # the last "=" separates, so a name may hold one
        (["901_a=b=23"], {"901_a=b": 23}),
        (["901_a==23"], {"901_a=": 23}),
        # whitespace around the number is ignored
        (["901_view1= 23 "], {"901_view1": 23}),
        # but the camera's name is taken as given: this one matches no camera,
        # which the run says in a warning
        (["901_view1 =23"], {"901_view1 ": 23}),
    ],
)
def test_the_crf_of_each_camera(crf_for: list[str], by_camera: dict[str, int]):
    assert compress_drive.parse_crf_overrides(None, crf_for) == by_camera


@pytest.mark.parametrize(
    "crf, crf_for, message",
    [
        (None, ["901_view1=-1"], "--crf_for 901_view1=-1: crf must be from 0 to 51"),
        (None, ["=23"], "--crf_for =23: give it as SUBJID_VIEW=N"),
        (None, [""], "--crf_for : give it as SUBJID_VIEW=N"),
        (None, ["901_view1="], "--crf_for 901_view1=: crf '' is not an integer"),
        (None, ["901_view1=23.5"], "--crf_for 901_view1=23.5: crf '23.5' is not an integer"),
        # a value that a later one for the same camera replaces is still checked
        (None, ["901_view1=52", "901_view1=23"], "--crf_for 901_view1=52: crf must be from 0 to 51"),
        # --crf is checked first
        (-1, ["901_view1=52"], "--crf -1: crf must be from 0 to 51"),
    ],
)
def test_a_value_that_cannot_be_used_is_named_with_its_option(crf: int | None, crf_for: list[str], message: str):
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        _ = compress_drive.parse_crf_overrides(crf, crf_for)


def processing_options(*args: str) -> dict[str, object]:
    parser = argparse.ArgumentParser()
    compress_drive.add_processing_arguments(parser)
    return cast("dict[str, object]", vars(parser.parse_args(args)))


def test_the_crf_options_reach_the_parser_as_given():
    options = processing_options()
    assert options["crf"] is None and options["crf_for"] is None
    options = processing_options("--crf", "28", "--crf_for", "a_b=1", "--crf_for", "a_b=2")
    assert options["crf"] == 28 and options["crf_for"] == ["a_b=1", "a_b=2"]


@pytest.mark.parametrize("text", ["ON", "Off", "true", "1", "", " on"])
def test_only_the_words_on_and_off_are_accepted(text: str):
    with pytest.raises(argparse.ArgumentTypeError, match="give on or off"):
        _ = compress_drive.on_or_off(text)


@pytest.mark.parametrize(
    "args, review",
    [
        ([], True),
        (["--motion_review", "off", "--motion_review", "on"], True),
        # the older form and the newer one set the same option: the last counts
        (["--motion_review", "on", "--no-motion_review"], False),
        (["--no-motion_review", "--motion_review", "on"], True),
    ],
)
def test_the_last_motion_review_given_counts(args: list[str], review: bool, capsys: pytest.CaptureFixture[str]):
    assert processing_options(*args)["motion_review"] is review
    assert capsys.readouterr().out.count("WARNING: --no-motion_review is replaced") == args.count("--no-motion_review")
