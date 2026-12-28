"""The readers the capture loop takes its frames from: FrameReader, a thread that reads the
capture into a bounded queue and counts what does not fit, and DirectReader, the same
interface without the thread."""

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, cast, override

import numpy as np
import numpy.typing as npt
import pytest

if TYPE_CHECKING:  # the real module for the checker; at run time the suite skips without OpenCV
    import cv2

    import ratrixcam_server as server
else:
    server = pytest.importorskip("ratrixcam_server")
    cv2 = pytest.importorskip("cv2")


class GatedCapture:
    """A camera whose n-th read blocks until the test releases frame n, whose pixels all
    have the value n. A read with no frame released comes back empty after a short wait, as
    the backend's does after its own."""

    WAIT: float = 0.02  # seconds

    def __init__(self, frames: int):
        self.gates: list[threading.Event] = [threading.Event() for _ in range(frames)]
        self.n: int = 0  # frames read so far
        self.reads: int = 0  # reads begun, empty ones included

    def read(self) -> tuple[bool, npt.NDArray[np.uint8] | None]:
        self.reads += 1
        if self.n >= len(self.gates):
            time.sleep(self.WAIT)
            return False, None
        if not self.gates[self.n].wait(self.WAIT):
            return False, None
        frame = np.full((2, 2, 3), self.n, dtype=np.uint8)
        self.n += 1
        return True, frame

    def release_all(self) -> None:
        for gate in self.gates:
            gate.set()


def as_capture(fake: GatedCapture) -> cv2.VideoCapture:
    """The stand-in handed to a reader, which only calls read()."""
    return cast(cv2.VideoCapture, cast(object, fake))


def wait_until(condition: Callable[[], bool]) -> None:
    """Wait for the reader's thread to get somewhere; fail when it does not."""
    deadline = time.monotonic() + 0.9
    while not condition():
        assert time.monotonic() < deadline, "the reader did not get there"
        time.sleep(0.001)


def value(grabbed: server.Grabbed | None) -> int:
    """The number of the frame, from its pixels."""
    assert grabbed is not None
    return int(cast(npt.NDArray[np.uint8], grabbed.frame).item(0, 0, 0))


def test_the_frames_come_out_in_order_each_with_its_own_arrival():
    fake = GatedCapture(3)
    reader = server.FrameReader(as_capture(fake), "cam")
    reader.start()
    released: list[float] = []
    read: list[float] = []
    # nothing is taken until all three were read: the stamps must be the
    # reads' and not the takes'
    for n, gate in enumerate(fake.gates):
        released.append(time.time())
        gate.set()
        wait_until(lambda n=n: fake.n > n)
        time.sleep(0.03)
        read.append(time.time())
    taken = [reader.get(timeout=0.5) for _ in range(3)]
    reader.stop()
    assert [value(g) for g in taken] == [0, 1, 2]
    for grabbed, before, after in zip(taken, released, read):
        assert grabbed is not None
        assert before <= grabbed.arrived <= after
        assert grabbed.waited >= 0
    assert reader.take_dropped() == 0


def test_a_take_with_nothing_arriving_gives_none_after_the_timeout():
    fake = GatedCapture(1)
    reader = server.FrameReader(as_capture(fake), "cam")
    reader.start()
    asked = time.monotonic()
    assert reader.get(timeout=0.3) is None
    assert time.monotonic() - asked >= 0.29
    # the empty reads were followed by others, each after EMPTY_READ_PAUSE
    # since the fake answers at once
    assert fake.reads > 1
    fake.release_all()
    assert value(reader.get(timeout=0.5)) == 0  # and the next frame comes through
    reader.stop()


def test_a_full_queue_drops_the_new_frames_and_counts_them_once():
    fake = GatedCapture(5)
    reader = server.FrameReader(as_capture(fake), "cam", queue_frames=2)
    fake.release_all()
    reader.start()
    # the sixth read begins only once the fifth frame was queued or dropped
    wait_until(lambda: fake.reads > 5)
    assert reader.take_dropped() == 3
    assert reader.take_dropped() == 0
    assert [value(reader.get(timeout=0.5)) for _ in range(2)] == [0, 1]  # the oldest were kept
    assert reader.get(timeout=0.01) is None
    reader.stop()


def test_stop_ends_the_thread():
    fake = GatedCapture(1)
    reader = server.FrameReader(as_capture(fake), "cam")
    assert not reader.alive
    reader.start()
    assert reader.alive
    reader.stop()
    assert not reader.alive
    reads = fake.reads
    time.sleep(3 * GatedCapture.WAIT)
    assert fake.reads == reads  # the capture is left alone


class RaisingCapture(GatedCapture):
    """A camera whose read raises once its frames are used up."""

    @override
    def read(self) -> tuple[bool, npt.NDArray[np.uint8] | None]:
        if self.n >= len(self.gates):
            raise RuntimeError("the device is gone")
        return super().read()


def test_a_read_that_raises_ends_the_thread_with_the_reason_and_keeps_the_frames():
    fake = RaisingCapture(2)
    fake.release_all()
    reader = server.FrameReader(as_capture(fake), "cam")
    assert reader.failure is None
    reader.start()
    wait_until(lambda: not reader.alive)
    assert reader.failure == "RuntimeError: the device is gone"
    # what was read before it is still handed out
    assert [value(reader.get(timeout=0.01)) for _ in range(2)] == [0, 1]
    assert reader.get(timeout=0.01) is None
    reader.stop()  # nothing left to end


def test_a_reader_never_started_can_be_stopped():
    fake = GatedCapture(1)
    reader = server.FrameReader(as_capture(fake), "cam")
    reader.stop()
    assert not reader.alive and reader.failure is None and fake.reads == 0


def test_the_direct_reader_is_alive_between_start_and_stop_and_lets_an_error_through():
    reader = server.DirectReader(as_capture(RaisingCapture(0)), "cam")
    assert not reader.alive
    reader.start()
    assert reader.alive
    with pytest.raises(RuntimeError, match="the device is gone"):
        _ = reader.get(timeout=1.0)
    assert reader.failure is None
    reader.stop()
    assert not reader.alive


def test_the_direct_reader_gives_what_grab_frame_gives(monkeypatch: pytest.MonkeyPatch):
    fake = GatedCapture(1)
    fake.release_all()
    results: list[server.Grabbed | None] = []
    grab_frame = server.grab_frame

    def recorded(capture: cv2.VideoCapture, name: str) -> server.Grabbed | None:
        results.append(grab_frame(capture, name))
        return results[-1]

    monkeypatch.setattr(server, "grab_frame", recorded)
    reader = server.DirectReader(as_capture(fake), "cam")
    reader.start()
    first = reader.get(timeout=1.0)
    assert value(first) == 0 and first is results[0]
    assert reader.get(timeout=1.0) is None  # an empty read
    assert len(results) == 2 and fake.reads == 2  # one read a take
    assert reader.take_dropped() == 0
    reader.stop()
