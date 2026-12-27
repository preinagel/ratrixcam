"""The progress line of the long videoproc loops, on a clock the test sets."""

import io
import os
import sys
from datetime import datetime
from typing import override

import pytest

from progress import Progress, completion_time, run_timing  # conftest puts the videoproc folder on the path


class Clock:
    def __init__(self):
        self.now: float = datetime(2025, 1, 1, 10, 0, 0).timestamp()

    def __call__(self) -> float:
        return self.now


class Terminal(io.StringIO):
    @override
    def isatty(self) -> bool:
        return True


def terminal_width(monkeypatch: pytest.MonkeyPatch, columns: int) -> None:
    monkeypatch.setattr("progress.shutil.get_terminal_size", lambda: os.terminal_size((columns, 24)))


def steps(progress: Progress, clock: Clock, n: int, seconds_each: float) -> None:
    for _ in range(n):
        clock.now += seconds_each
        progress.step()


def test_the_rate_is_the_whole_run_s_at_first_and_the_last_ten_minutes_later():
    clock = Clock()
    progress = Progress(1000, "compress", terminal=io.StringIO(), clock=clock)
    steps(progress, clock, 30, 10)  # 6 a minute for 5 minutes
    assert progress.rate() == pytest.approx(6)
    steps(progress, clock, 5, 60)  # 1 a minute up to 10 minutes
    assert progress.rate() == pytest.approx(3.5)
    steps(progress, clock, 10, 60)  # the fast start has left the window
    assert progress.rate() == pytest.approx(1)


def test_the_line_estimates_the_time_left_from_the_recent_rate():
    clock = Clock()
    progress = Progress(100, "compress", terminal=io.StringIO(), clock=clock)
    assert progress.line() == "progress: compress 0/100 (0%), time left unknown, 0.0 clips/min, 0:00:00 elapsed"
    steps(progress, clock, 25, 12)  # 5 a minute
    assert progress.line() == (
        "progress: compress 25/100 (25%), 0:15:00 left, ends 10:20, 5.0 clips/min, 0:05:00 elapsed"
    )
    clock.now += 3600  # nothing done for longer than the window
    assert "time left unknown, 0.0 clips/min, 1:05:00 elapsed" in progress.line()


def test_the_completion_time_names_the_date_when_it_is_another_day():
    now = datetime(2025, 1, 1, 23, 0).timestamp()
    assert completion_time(datetime(2025, 1, 1, 23, 59).timestamp(), now) == "23:59"
    later = datetime(2025, 1, 3, 4, 5)
    assert completion_time(later.timestamp(), now) == f"{later:%a %d %b} 04:05"


def test_the_run_timing_line_has_the_total_time_and_the_average_rate():
    assert run_timing(90000, 26 * 3600 + 3 * 60 + 5) == "90000 clips in 26:03:05, 57.6 clips/min"
    assert run_timing(0, 0) == "0 clips in 0:00:00, 0.0 clips/min"


def test_outside_a_terminal_the_line_is_an_ordinary_one_at_most_once_a_minute(capsys):
    clock = Clock()
    log = io.StringIO()
    progress = Progress(100, "check", log=log, terminal=io.StringIO(), clock=clock)
    stdout = sys.stdout
    progress.start()
    assert sys.stdout is stdout
    steps(progress, clock, 5, 10)  # 50 seconds
    assert capsys.readouterr().out == ""
    steps(progress, clock, 14, 10)  # to 190 seconds
    progress.close()
    out = capsys.readouterr().out
    assert [line.split(" (")[0] for line in out.splitlines()] == [
        "progress: check 6/100", "progress: check 12/100", "progress: check 18/100",
    ]
    assert "\r" not in out and log.getvalue() == ""  # print() reaches the log by itself


def test_in_a_terminal_the_line_is_redrawn_in_place_and_the_log_gets_it_once_a_minute(monkeypatch):
    terminal_width(monkeypatch, 200)
    clock = Clock()
    terminal, log = Terminal(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", terminal)
    progress = Progress(10, "decode", log=log, terminal=terminal, clock=clock)
    progress.start()
    steps(progress, clock, 1, 30)
    first = progress.line()
    assert terminal.getvalue().endswith("\r" + first)
    print("    FLAGGED a clip")
    # the printed line takes the progress line's place, which comes back below it
    erased = "\r" + " " * len(first) + "\r"
    assert terminal.getvalue().endswith(erased + "    FLAGGED a clip\n\r" + first)
    assert log.getvalue() == ""
    steps(progress, clock, 2, 30)
    assert log.getvalue().splitlines() == [log.getvalue().rstrip("\n")]
    assert log.getvalue().startswith("progress: decode 2/10 ") and "\r" not in log.getvalue()
    last = progress.line()
    progress.close()
    progress.close()
    assert sys.stdout is terminal
    assert terminal.getvalue().endswith("\r" + " " * len(last) + "\r")


def test_the_line_on_the_screen_is_cut_to_the_terminal_s_width(monkeypatch):
    terminal_width(monkeypatch, 40)
    terminal = Terminal()
    progress = Progress(10, "decode", terminal=terminal, clock=Clock())
    progress.draw()
    assert terminal.getvalue() == "\r" + progress.line()[:39]
