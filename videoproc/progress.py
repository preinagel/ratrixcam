"""What the long loops of compress_drive and confirm_and_delete put on the
terminal: RepeatedLines limits the per-file lines of one reason, and Progress is
a progress line: clips done, time left, expected completion, recent rate and
elapsed time.

In an interactive terminal the line stays at the bottom of the screen and is
rewritten in place; whatever else is printed appears above it. The run's log,
and an output that is not a terminal, get it as an ordinary line at most once a
minute."""

import shutil
import sys
import time
from collections import deque
from datetime import datetime
from typing import Callable, TextIO

RATE_WINDOW_SECONDS = 600
LINE_INTERVAL_SECONDS = 60
# files whose lines are printed for one reason before the rest are only counted
REPEATS_SHOWN = 5


class RepeatedLines:
    """Prints the per-file lines of the first files of each reason and counts the
    other files; summary() gives one line per reason that has others."""

    def __init__(self, csv_name: str, shown: int = REPEATS_SHOWN):
        self.csv_name: str = csv_name
        self.shown: int = shown
        # per reason, each of its files and whether that file's lines are printed
        self._files: dict[str, dict[object, bool]] = {}

    def say(self, reason: str, line: str, file: object = None) -> None:
        """Print `line`, unless enough other files have had this reason. `file`
        is for a file that may have several lines: it is counted once. Without
        it, every call is a file of its own."""
        files = self._files.setdefault(reason, {})
        key = object() if file is None else file
        if key not in files:
            files[key] = len(files) < self.shown
        if files[key]:
            print(line)

    def summary(self) -> list[str]:
        return [
            f"{len(files) - self.shown} more file(s): {reason}; every one is listed in {self.csv_name}"
            for reason, files in self._files.items()
            if len(files) > self.shown
        ]


def terminal_columns() -> int:
    """The width the progress line is cut to (its own name, so a test can stub it
    without touching shutil, which pytest's reporter uses too)."""
    return shutil.get_terminal_size().columns


def duration(seconds: float) -> str:
    """H:MM:SS, the hours not wrapping into days."""
    minutes, secs = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"


def completion_time(end: float, now: float) -> str:
    """The clock time of `end`, with the date where it is not the day of `now`."""
    when = datetime.fromtimestamp(end)
    same_day = when.date() == datetime.fromtimestamp(now).date()
    return f"{when:%H:%M}" if same_day else f"{when:%a %d %b %H:%M}"


def run_timing(n_clips: int, seconds: float) -> str:
    """The summary line with a run's total time and average rate."""
    rate = n_clips / seconds * 60 if seconds > 0 else 0.0
    return f"{n_clips} clips in {duration(seconds)}, {rate:.1f} clips/min"


class _AboveProgressLine:
    """Stands in for sys.stdout or sys.stderr while the progress line is on the
    screen: the line is taken off before a write and put back once the written
    text has ended its own line."""

    def __init__(self, progress: "Progress", stream: TextIO):
        self.progress: Progress = progress
        self.stream: TextIO = stream

    def write(self, data: str) -> int:
        self.progress.erase()
        _ = self.stream.write(data)
        if data.endswith("\n"):
            self.stream.flush()
            self.progress.draw()
        return len(data)

    def flush(self) -> None:
        self.stream.flush()


class Progress:
    """Counts the clips of one loop. Call start() before the loop, step() after
    each clip and close() after the loop; close() may be called again."""

    def __init__(
        self,
        total: int,
        label: str,
        log: TextIO | None = None,
        terminal: TextIO | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.total: int = total
        self.label: str = label
        self.done: int = 0
        self._log: TextIO | None = log
        self._terminal: TextIO | None = terminal or sys.__stdout__
        self.interactive: bool = self._terminal is not None and self._terminal.isatty()
        self._clock: Callable[[], float] = clock
        self._started: float = clock()
        self._last_line: float = self._started
        self._recent: deque[float] = deque()  # when each recent clip was done
        self._shown: int = 0  # characters of the line now on the screen
        self._replaced: tuple[TextIO, TextIO] | None = None

    def start(self) -> None:
        if not self.interactive:
            return
        self._replaced = (sys.stdout, sys.stderr)
        sys.stdout = _AboveProgressLine(self, sys.stdout)
        sys.stderr = _AboveProgressLine(self, sys.stderr)
        self.draw()

    def step(self) -> None:
        """One more clip is done."""
        now = self._clock()
        self.done += 1
        self._recent.append(now)
        if self.interactive:
            self.erase()
            self.draw()
        if now - self._last_line < LINE_INTERVAL_SECONDS:
            return
        self._last_line = now
        if not self.interactive:
            print(self.line())
        elif self._log is not None:
            _ = self._log.write(self.line() + "\n")

    def close(self) -> None:
        if self._replaced is None:
            return
        self.erase()
        sys.stdout, sys.stderr = self._replaced
        self._replaced = None

    def elapsed(self) -> float:
        return self._clock() - self._started

    def rate(self) -> float:
        """Clips per minute over the last ten minutes, and over the whole loop
        until it has run that long."""
        now = self._clock()
        while self._recent and self._recent[0] <= now - RATE_WINDOW_SECONDS:
            _ = self._recent.popleft()
        elapsed = now - self._started
        if elapsed < RATE_WINDOW_SECONDS:
            return self.done / elapsed * 60 if elapsed > 0 else 0.0
        return len(self._recent) / RATE_WINDOW_SECONDS * 60

    def line(self) -> str:
        now = self._clock()
        rate = self.rate()
        percent = 100 * self.done // self.total if self.total else 100
        if rate > 0:
            left = (self.total - self.done) / rate * 60
            estimate = f"{duration(left)} left, ends {completion_time(now + left, now)}"
        else:
            estimate = "time left unknown"
        # the estimate comes early: a narrow terminal cuts the end of the line
        return (
            f"progress: {self.label} {self.done}/{self.total} ({percent}%), "
            + f"{estimate}, {rate:.1f} clips/min, {duration(now - self._started)} elapsed"
        )

    def draw(self) -> None:
        """Put the line on the screen, cut to the width of the terminal so that
        it can be rewritten in place."""
        if self._terminal is None:
            return
        text = self.line()[: terminal_columns() - 1]
        _ = self._terminal.write("\r" + text)
        self._terminal.flush()
        self._shown = len(text)

    def erase(self) -> None:
        if self._terminal is None or not self._shown:
            return
        _ = self._terminal.write("\r" + " " * self._shown + "\r")
        self._terminal.flush()
        self._shown = 0
