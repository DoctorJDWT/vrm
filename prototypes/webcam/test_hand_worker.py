import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hand_gestures import HandWorker, LOST, POINT, READY, UNAVAILABLE, UNKNOWN_HAND


class HandRetryTests(unittest.TestCase):
    def run_inference(self, during_inference):
        bridge = Mock()
        with patch("hand_gestures.threading.Thread.start"):
            worker = HandWorker(bridge, mirrored=False)
        detector = Mock()
        now = 1.
        ticks = iter([1., 1.1, 1.5])

        def advance(timeout):
            nonlocal now
            now = next(ticks, None)
            if now is None:
                worker.stop.set()
            else:
                worker.offer(object())

        def track(frame, mirrored):
            nonlocal now
            if detector.track.call_count == 1:
                now = during_inference(worker, now)
            return POINT, .1, .2, UNKNOWN_HAND, None

        detector.track.side_effect = track
        worker.wake = SimpleNamespace(wait=advance, clear=lambda: None, set=lambda: None)
        with (patch("hand_gestures.HandLandmarks", return_value=detector),
              patch("hand_gestures.time", SimpleNamespace(monotonic=lambda: now))):
            worker.run()
        return detector, [c.args for c in bridge.publish_hand.call_args_list if c.args[0] == READY]

    def test_clear_and_reoffer_during_inference_discards_old_result_and_resets_tracking(self):
        def reconnect(worker, now):
            worker.clear_frame()
            worker.offer(object())
            return now

        detector, published = self.run_inference(reconnect)
        self.assertEqual([p[4] for p in published], [1.5])
        detector.reset.assert_called_once()

    def test_inference_that_outlives_freshness_budget_is_not_published(self):
        _, published = self.run_inference(lambda worker, now: now + .3)
        self.assertEqual([p[4] for p in published], [1.5])

    def test_new_frame_during_inference_does_not_starve_results(self):
        def offer(worker, now):
            worker.offer(object())
            return now

        _, published = self.run_inference(offer)
        self.assertEqual([p[4] for p in published], [1.1, 1.5])

    def test_inference_and_model_load_failures_recover_while_gestures_stay_enabled(self):
        first = Mock()
        first.track.side_effect = OSError("Inference interrupted")
        recovered = Mock()
        recovered.track.return_value = (LOST, 0., 0., UNKNOWN_HAND, None)
        models = iter([first, OSError("Model unavailable"), recovered])
        attempts = []
        events = []
        now = 0.

        def load_model():
            attempts.append(now)
            result = next(models)
            if isinstance(result, Exception):
                raise result
            return result

        def publish(status, gesture, x, y, stamp, side, aim):
            events.append((now, status, gesture))

        with patch("hand_gestures.threading.Thread.start"):
            worker = HandWorker(SimpleNamespace(publish_hand=publish), mirrored=False)
        ticks = iter([1., 1.1, 1.2, 2.1, 3., 4.1, 4.2])

        def advance(timeout):
            nonlocal now
            now = next(ticks, None)
            if now is None:
                worker.stop.set()
            else:
                worker.frame = now, object()

        worker.wake = SimpleNamespace(wait=advance, clear=lambda: None)
        with (patch("hand_gestures.HandLandmarks", side_effect=load_model),
              patch("hand_gestures.time", SimpleNamespace(monotonic=lambda: now))):
            worker.run()

        self.assertEqual(attempts, [1., 2.1, 4.1])
        self.assertEqual([t for t, status, _ in events if status == UNAVAILABLE], [1.1, 2.1])
        self.assertEqual(events[-1], (4.2, READY, LOST))
