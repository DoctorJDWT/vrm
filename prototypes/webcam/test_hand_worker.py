import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hand_gestures import HandWorker, LOST, READY, UNAVAILABLE, UNKNOWN_HAND


class HandRetryTests(unittest.TestCase):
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
