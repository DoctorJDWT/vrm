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
        self.assertEqual(self.send_frames(False, 6, 104), PRESENT)
        self.assertEqual(self.send_frames(True, 105, 109), PRESENT)
        self.assertEqual(self.send_frames(False, 110, 209), PRESENT)
        self.assertEqual(self.send_frames(False, 210, 210), AWAY)
        self.assertEqual(self.send_frames(True, 211, 214), AWAY)
        self.assertEqual(self.send_frames(False, 215, 219), AWAY)
        self.assertEqual(self.send_frames(True, 220, 225), PRESENT)

    def test_camera_failure_and_stall_do_not_count_as_absence(self):
        self.assertEqual(self.send_frames(False, 0, 98), UNKNOWN)
        self.camera.update(None, 9.9)
        self.assertEqual(self.send_frames(False, 100, 198), UNKNOWN)
        self.assertEqual(self.camera.at(20), UNKNOWN)
        self.assertEqual(self.send_frames(False, 205, 304), UNKNOWN)
        self.assertEqual(self.send_frames(False, 305, 305), AWAY)
        self.assertEqual(self.camera.at(31.1), UNKNOWN)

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

    def test_idle_releases_camera_then_reopens_on_tracking_demand(self):
        original, reopened = Mock(), Mock()
        tracker, capture = self.make_tracker([original, reopened])
        tracker.set_camera_mode("idle")
        def resume(_):
            original.release.assert_called_once()
            original.read.assert_not_called()
            tracker.set_camera_mode("tracking")
        tracker.mode_changed.wait_for = Mock(side_effect=resume)
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        def read():
            tracker.stop.set()
            return True, frame
        reopened.read.side_effect = read
        tracker.track()
        self.assertEqual(capture.call_count, 2)
        reopened.release.assert_called_once()
        tracker.detector.detect.assert_called_once()

    def test_static_gestures_skip_face_inference_and_presence_samples_sparsely(self):
        tracker, _ = self.make_tracker([Mock()])
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        clock = self.enterContext(patch("preview.time"))
        def frames():
            for i in range(20):
                tracker.set_camera_mode("hands" if i < 10 else "hands_presence")
                clock.monotonic.return_value = 1 + .02 * i
                yield frame
        tracker._frames = frames
        tracker.track()
        self.assertEqual(tracker.hands.offer.call_count, 20)
        self.assertEqual(tracker.detector.detect.call_count, 2)
        self.assertEqual(tracker.tracked_at, 0.)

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

        def detection(center, mouth):
            return (None, np.array([[0, 0, 42, 50, *center, *center, 0, 0, *mouth, *mouth]]))

        mouth = eye + [0, 18]
        detector.detect.return_value = detection(eye, mouth)
        np.testing.assert_allclose(sampler.sample(frame, 0.), [*eye, 18])
        detector.detect.return_value = (None, None)
        self.assertIsNone(sampler.sample(frame, .08))
        self.assertIsNone(sampler.sample(frame, .16))
        rotation = cv2.getRotationMatrix2D((160, 120), -45, 1)
        detector.detect.return_value = detection(rotation @ [*eye, 1.], rotation @ [*mouth, 1.])
        np.testing.assert_allclose(sampler.sample(frame, .24), [*eye, 18])
        detector.detect.return_value = detection(eye, mouth)
        np.testing.assert_allclose(sampler.sample(frame, 1.), [*eye, 18])
        self.assertIs(detector.detect.call_args.args[0], frame)
        self.assertEqual(detector.detect.call_count, 5)

    def test_rotated_detection_reuses_its_buffer_and_preserves_source(self):
        frame = np.full((240, 320, 3), 127, np.uint8)
        detector = Mock()
        detector.detect.return_value = None, None
        sampler = FaceSampler(detector)
        sampler.last_seen = 0.
        sampler.orientation = 1
        sampler.sample(frame, .1)
        first = detector.detect.call_args.args[0]
        sampler.sample(frame, .2)
        self.assertIs(detector.detect.call_args.args[0], first)
        self.assertIs(first, sampler.rotated)
        self.assertTrue((frame == 127).all())

    def test_face_resize_reuses_private_buffer_without_changing_hand_frames(self):
        tracker, _ = self.make_tracker([Mock()])
        frames = [np.full((480, 640, 3), value, np.uint8) for value in (12, 34)]
        tracker._frames = lambda: iter(frames)
        observed = []
        def detect(frame):
            observed.append((frame, int(frame[0, 0, 0])))
            return None, None
        tracker.detector.detect.side_effect = detect
        tracker.track()
        self.assertIs(observed[0][0], observed[1][0])
        self.assertEqual([value for _, value in observed], [12, 34])
        for offered, source in zip(tracker.hands.offer.call_args_list, frames):
            self.assertIs(offered.args[0], source)
        self.assertTrue((frames[0] == 12).all())
        self.assertTrue((frames[1] == 34).all())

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
                faces = None if x is None else np.array(
                    [[0, 0, 40, 40, x - 8, 90, x + 8, 90, x, 95, x - 6, 105, x + 6, 105]])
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

    def test_chair_swivel_does_not_amplify_lateral_tracking_as_face_box_narrows(self):
        frame = np.zeros((240, 320, 3), np.uint8)
        samples = [(160, 44, 18)] * 10
        samples += [(120, 30, 18)] * 40 + [(200, 30, 18)] * 40 + [(160, 58, 24)] * 40
        clock = self.enterContext(patch("preview.time"))
        clock.monotonic.return_value = 1.
        tracker, _ = self.make_tracker([Mock()])
        eyes = []

        def frames():
            for i, (x, width, span) in enumerate(samples):
                clock.monotonic.return_value = 1 + i * .05
                tracker.detector.detect.return_value = (None, np.array(
                    [[0, 0, width, 50, x - 8, 90, x + 8, 90, x, 95, x - 6, 90 + span, x + 6, 90 + span]]))
                yield frame
                eyes.append(tracker.latest[0])

        tracker._frames = frames
        tracker.track()
        for index, sign in ((49, 1), (89, -1)):
            self.assertAlmostEqual(eyes[index][0], sign * (.83 * 40 / 240 - .012), delta=.001)
            self.assertAlmostEqual(eyes[index][2], .83)
        self.assertLess(eyes[-1][2], .65)

    def test_depth_lean_from_off_center_seat_preserves_eye_height(self):
        from preview import eye_translation, NEUTRAL
        neutral = np.array([209., 165., 18.])
        center = np.array([159.5, 119.5])
        for depth in (.60, .83, 1.15):
            for dx, dy in [(0., 0.), (.08, -.04)]:
                scale = NEUTRAL[2] / depth
                pixels = center + (neutral[:2]-center)*scale + np.array([-dx, dy])*240/depth
                sample = np.array([*pixels, neutral[2]*scale])
                np.testing.assert_allclose(eye_translation(sample, neutral, False), [dx, dy, depth], atol=1e-8)
                np.testing.assert_allclose(eye_translation(sample, neutral, True), [-dx, dy, depth], atol=1e-8)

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
