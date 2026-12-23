from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

import cv2
import numpy as np
import win32api
import win32con
import win32event

from camera_capture import CameraCapture, camera_worker


def stalled_open(connection, index):
    with connection:
        connection.recv()
        time.sleep(120)


def stalled_read(connection, index):
    with connection:
        connection.recv()
        connection.send(True)
        connection.recv()
        time.sleep(120)


def working_camera(connection, index):
    with connection:
        connection.recv()
        connection.send(True)
        connection.recv()
        connection.send(np.full((480, 640, 3), index, np.uint8))


def abandoned_host(marker):
    with patch("camera_capture.camera_worker", stalled_read):
        capture = CameraCapture(3, threading.Event())
        pending = marker.with_suffix(".tmp")
        pending.write_text(str(capture.process.pid))
        pending.replace(marker)
        capture.READ_TIMEOUT = 120
        capture.read()


class CameraProcessTests(unittest.TestCase):
    def test_head_only_transfer_preserves_full_hand_frames(self):
        camera = Mock()
        camera.isOpened.return_value = True
        frame = np.full((480, 640, 3), 31, np.uint8)
        camera.read.return_value = True, frame
        pipe = MagicMock()
        pipe.recv.side_effect = [True, "small", True, False]
        with patch("camera_capture.cv2.VideoCapture", return_value=camera):
            camera_worker(pipe, 3)
        reduced, full = pipe.send.call_args_list[-2:]
        self.assertEqual(reduced.args[0].shape, (240, 320, 3))
        self.assertIs(full.args[0], frame)

    def test_only_changed_format_properties_renegotiate_the_capture_graph(self):
        camera = Mock()
        camera.get.side_effect = [cv2.VideoWriter_fourcc(*"MJPG"), 640, 480, 15]
        camera.isOpened.return_value = True
        pipe = MagicMock()
        pipe.recv.side_effect = [True, False]
        with patch("camera_capture.cv2.VideoCapture", return_value=camera):
            camera_worker(pipe, 3)
        camera.set.assert_called_once_with(cv2.CAP_PROP_FPS, 30)
        camera.release.assert_called_once()
        self.assertIs(pipe.send.call_args.args[0], True)

    def test_open_progress_renews_stall_timeout_with_a_fixed_total_budget(self):
        capture = CameraCapture.__new__(CameraCapture)
        capture._receive = Mock(side_effect=[None, None, True])
        with patch("camera_capture.time.monotonic", side_effect=[0., 0., 7., 14.]):
            self.assertTrue(capture._wait_for_open())
        self.assertEqual([c.args[0] for c in capture._receive.call_args_list], [12., 9., 2.])

    def test_open_timeout_and_shutdown_during_blocked_read(self):
        stop = threading.Event()
        with patch("camera_capture.camera_worker", stalled_open), patch.object(CameraCapture, "OPEN_TIMEOUT", .2):
            with self.assertRaises(TimeoutError):
                CameraCapture(3, stop)
        with patch("camera_capture.camera_worker", stalled_read):
            camera = CameraCapture(3, stop)
        timer = threading.Timer(.1, stop.set)
        timer.start()
        try:
            with self.assertRaises(InterruptedError):
                camera.read()
        finally:
            timer.join()
            camera.release()

    def test_blocked_read_is_reaped_and_another_camera_can_deliver_a_frame(self):
        with patch("camera_capture.camera_worker", stalled_read):
            original = CameraCapture(3, threading.Event())
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, original.process.pid)
        try:
            original.READ_TIMEOUT = .2
            with self.assertRaises(TimeoutError):
                original.read()
        finally:
            original.release()
        try:
            self.assertEqual(win32event.WaitForSingleObject(handle, 2000), win32event.WAIT_OBJECT_0)
        finally:
            handle.Close()
        with patch("camera_capture.camera_worker", working_camera):
            restored = CameraCapture(3, threading.Event())
        try:
            ok, frame = restored.read()
            self.assertTrue(ok)
            self.assertEqual(frame.shape, (480, 640, 3))
            self.assertTrue((frame == 3).all())
        finally:
            restored.release()

    def test_killing_preview_host_reaps_the_blocked_camera_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder, "camera-pid")
            host = subprocess.Popen([sys.executable, "-B", "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); from test_camera_capture import abandoned_host, Path; "
                "abandoned_host(Path(sys.argv[2]))", str(Path(__file__).resolve().parent), str(marker)],
                creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                deadline = time.monotonic() + 15
                while not marker.exists() and time.monotonic() < deadline and host.poll() is None:
                    time.sleep(.05)
                self.assertTrue(marker.is_file(), "Host failed to start the camera process")
                owner = win32api.OpenProcess(win32con.SYNCHRONIZE, False, int(marker.read_text()))
                try:
                    host.kill()
                    host.wait(timeout=5)
                    self.assertEqual(win32event.WaitForSingleObject(owner, 3000), win32event.WAIT_OBJECT_0)
                finally:
                    owner.Close()
            finally:
                if host.poll() is None:
                    host.kill()
                    host.wait(timeout=5)
