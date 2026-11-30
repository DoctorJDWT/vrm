import unittest
import uuid
from unittest.mock import Mock, call, patch

import cv2
import numpy as np

from camera_presence import AWAY, PRESENT, UNKNOWN, CameraPresence
from layout_preview import LayoutPreview
from preview import FaceSampler, HeadTracker


class CameraPresenceTests(unittest.TestCase):
    def setUp(self):
        self.camera = CameraPresence()

    def send_frames(self, face_seen, start, end):
        for tick in range(start, end + 1):
            self.camera.update(face_seen, tick / 10)
        return self.camera.at(end / 10)

    def test_hides_only_after_sustained_absence_and_reveals_after_stable_return(self):
        self.assertEqual(self.send_frames(True, 0, 5), PRESENT)
        self.assertEqual(self.send_frames(False, 6, 34), PRESENT)
        self.assertEqual(self.send_frames(True, 35, 36), PRESENT)
        self.assertEqual(self.send_frames(False, 37, 67), AWAY)
        self.assertEqual(self.send_frames(True, 68, 71), AWAY)
        self.assertEqual(self.send_frames(False, 72, 73), AWAY)
        self.assertEqual(self.send_frames(True, 74, 79), PRESENT)

    def test_camera_failure_and_stall_do_not_count_as_absence(self):
        self.assertEqual(self.send_frames(False, 0, 28), UNKNOWN)
        self.camera.update(None, 2.9)
        self.assertEqual(self.send_frames(False, 30, 58), UNKNOWN)
        self.assertEqual(self.camera.at(6.4), UNKNOWN)
        self.assertEqual(self.send_frames(False, 65, 94), UNKNOWN)
        self.assertEqual(self.send_frames(False, 95, 95), AWAY)
        self.assertEqual(self.camera.at(10.1), UNKNOWN)

    def test_presence_can_change_without_overwriting_the_layout_draft(self):
        channel = "Local\\VRMTest-" + uuid.uuid4().hex
        host, tracker = LayoutPreview(channel), LayoutPreview(channel)
        try:
            self.assertEqual(host.presence(), UNKNOWN)
            host.write({"panes": {"Center": {}}})
            tracker.publish_eye((0, 0, .83))
            tracker.publish_presence(AWAY)
            self.assertEqual(host.presence(), AWAY)
            self.assertEqual(tracker.read(), (1, {"panes": {"Center": {}}}))
            self.assertEqual(host.eye(), (0, 0, .83))
        finally:
            tracker.close()
            host.close()


class CameraReconnectTests(unittest.TestCase):
    def test_workspace_starts_at_neutral_and_recovers_from_cold_open_and_malformed_frames(self):
        malformed, healthy = Mock(), Mock()
        malformed.read.return_value = True, np.empty((0, 0, 3), np.uint8)
        frame = np.zeros((480, 640, 3), np.uint8)
        with (patch("preview.CameraCapture", side_effect=[TimeoutError("open"), malformed, healthy]) as devices,
              patch("preview.cv2.FaceDetectorYN.create") as detector, patch("preview.threading.Thread.start")):
            tracker = HeadTracker(3, "unused", False, Mock(), wait_for_camera=True)
            self.assertIn("Connecting", tracker.latest[1])
            devices.assert_not_called()
            tracker.stop.wait = Mock(return_value=False)
            detector.return_value.detect.return_value = None, None

            def valid_frame():
                tracker.stop.set()
                return True, frame

            healthy.read.side_effect = valid_frame
            tracker.track()
            self.assertEqual(devices.call_args_list, [call(3, tracker.stop)] * 3)
            tracker.hands.offer.assert_called_once_with(frame)
            self.assertEqual(tracker.frames, 1)
            malformed.release.assert_called_once()
            healthy.release.assert_called_once()

    def make_tracker(self, devices):
        capture = self.enterContext(patch("preview.CameraCapture", side_effect=devices))
        detector = self.enterContext(patch("preview.cv2.FaceDetectorYN.create"))
        detector.return_value.detect.return_value = None, None
        self.enterContext(patch("preview.threading.Thread.start"))
        return HeadTracker(2, "unused", False, Mock()), capture

    def test_sustained_failure_reopens_configured_camera_and_resumes_hand_frames(self):
        original, unavailable, restored = Mock(), Mock(), Mock()
        original.read.side_effect = [(False, None), cv2.error("disconnected")] + [(False, None)] * 3
        unavailable.opened = False
        tracker, capture = self.make_tracker([original, unavailable, restored])
        tracker.stop.wait = Mock(return_value=False)
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        def warm_up():
            if restored.read.call_count == 1:
                return False, None
            tracker.stop.set()
            return True, frame
        restored.read.side_effect = warm_up
        tracker.track()
        self.assertEqual(capture.call_args_list, [call(2, tracker.stop)] * 3)
        for camera in (original, unavailable, restored):
            camera.release.assert_called_once()
        tracker.hands.clear_frame.assert_called_once()
        tracker.hands.offer.assert_called_once_with(frame)
        self.assertEqual(tracker.frames, 1)
        self.assertEqual(tracker.latest[1], "Looking for a face")

    def test_roll_recovery_preserves_camera_coordinates_and_uses_one_pass_per_frame(self):
        frame = np.zeros((240, 320, 3), np.uint8)
        detector = Mock()
        sampler = FaceSampler(detector)
        eye = np.array([115., 70.])

        def detection(center):
            return (None, np.array([[0, 0, 42, 50, *center, *center]]))

        detector.detect.return_value = detection(eye)
        np.testing.assert_allclose(sampler.sample(frame, 0.), [*eye, 42])
        detector.detect.return_value = (None, None)
        self.assertIsNone(sampler.sample(frame, .08))
        self.assertIsNone(sampler.sample(frame, .16))
        rotated_eye = cv2.getRotationMatrix2D((160, 120), -45, 1) @ [*eye, 1.]
        detector.detect.return_value = detection(rotated_eye)
        np.testing.assert_allclose(sampler.sample(frame, .24), [*eye, 42])
        detector.detect.return_value = detection(eye)
        np.testing.assert_allclose(sampler.sample(frame, 1.), [*eye, 42])
        self.assertIs(detector.detect.call_args.args[0], frame)
        self.assertEqual(detector.detect.call_count, 5)

    def test_interrupted_calibration_starts_again_at_the_returned_face(self):
        tracker, _ = self.make_tracker([Mock()])
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        # The first seven tilted samples would dominate a mixed ten-sample median.
        centers = [100] * 7 + [None] * 6 + [160] * 16
        clock = self.enterContext(patch("preview.time"))
        states = []

        def frames():
            for i, x in enumerate(centers):
                clock.monotonic.return_value = 1 + i / 10
                faces = None if x is None else np.array([[0, 0, 40, 40, x - 8, 90, x + 8, 90]])
                tracker.detector.detect.return_value = (None, faces)
                yield frame
                states.append(tracker.latest)

        clock.monotonic.return_value = 1.
        tracker._frames = frames
        tracker.track()
        returned = states[13:]
        self.assertTrue(all(status.startswith("Calibrating") for _, status in returned[:10]))
        for eye, status in returned[10:]:
            self.assertEqual(status, "Tracking")
            np.testing.assert_allclose(eye, [0, 0, .83])

    def test_disconnected_camera_uses_capped_interruptible_backoff(self):
        original = Mock()
        original.read.return_value = False, None
        unavailable = [Mock() for _ in range(6)]
        for camera in unavailable:
            camera.opened = False
        tracker, capture = self.make_tracker([original, *unavailable])
        delays = []
        def wait(delay):
            delays.append(delay)
            return len(delays) == 11
        tracker.stop.wait = wait
        tracker.track()
        self.assertEqual(delays, [.1] * 4 + [.25, .5, 1., 2., 4., 4., 4.])
        self.assertEqual(capture.call_count, 7)
        for camera in (original, *unavailable):
            camera.release.assert_called_once()
        self.assertEqual(tracker.frames, 0)
        tracker.hands.offer.assert_not_called()
