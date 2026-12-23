"""Bound the lifetime of blocking DirectShow calls to a disposable Windows process."""
import multiprocessing
import time
import uuid

import cv2
import win32job


def camera_worker(connection, index):
    # Only touch the device after the parent has assigned us to its job.
    with connection:
        try:
            connection.recv()
            connection.send(None)  # Process startup and the driver call have independent stall deadlines.
            camera = cv2.VideoCapture(index, cv2.CAP_DSHOW)
            try:
                opened = camera.isOpened()
                if opened:
                    connection.send(None)  # DirectShow opened. Format negotiation can restart its graph.
                    for prop, value in ((cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG")),
                                        (cv2.CAP_PROP_FRAME_WIDTH, 640), (cv2.CAP_PROP_FRAME_HEIGHT, 480),
                                        (cv2.CAP_PROP_FPS, 30)):
                        if camera.get(prop) != value:
                            camera.set(prop, value)
                        connection.send(None)
                connection.send(opened)
                while opened and (request := connection.recv()):
                    try:
                        ok, frame = camera.read()
                        if ok and request == "small" and frame is not None:
                            frame = cv2.resize(frame, (320, 240), interpolation=cv2.INTER_AREA)
                    except (OSError, cv2.error):
                        ok, frame = False, None
                    connection.send(frame if ok else None)
            finally:
                camera.release()
        except (EOFError, BrokenPipeError):
            pass


class CameraCapture:
    small = False
    """One outstanding frame per request. The owner can die even if DirectShow never returns."""
    OPEN_TIMEOUT = 12.
    TOTAL_OPEN_TIMEOUT = 16.
    READ_TIMEOUT = 2.

    def __init__(self, index, stop):
        ctx = multiprocessing.get_context("spawn")
        self.stop = stop
        self.job = win32job.CreateJobObject(None, "Local\\VRMCamera-" + uuid.uuid4().hex)
        limits = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, limits)
        self.connection, child = ctx.Pipe()
        self.process = ctx.Process(target=camera_worker, args=(child, index), daemon=True)
        try:
            self.process.start()
            child.close()
            win32job.AssignProcessToJobObject(self.job, self.process.sentinel)
            self.connection.send(True)
            self.opened = self._wait_for_open()
        except BaseException:
            self.release()
            raise
        finally:
            child.close()

    def _wait_for_open(self):
        deadline = time.monotonic() + self.TOTAL_OPEN_TIMEOUT
        while True:
            opened = self._receive(min(self.OPEN_TIMEOUT, deadline - time.monotonic()))
            if opened is not None:
                return opened

    def _receive(self, timeout):
        deadline = time.monotonic() + timeout
        while not self.stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Camera driver stopped responding")
            if self.connection.poll(min(.05, remaining)):
                try:
                    return self.connection.recv()
                except EOFError:
                    raise OSError("Camera process exited") from None
        raise InterruptedError("Camera closing")

    def read(self):
        self.connection.send("small" if self.small else True)
        frame = self._receive(self.READ_TIMEOUT)
        return frame is not None, frame

    def release(self):
        self.connection.close()
        if self.process.pid is not None:
            self.process.join(.2)
        self.job.Close()
        if self.process.pid is not None and self.process.is_alive():
            # Also covers an error assigning a new process to the job.
            self.process.kill()
            self.process.join(1.)
        if not self.process.is_alive():
            self.process.close()
