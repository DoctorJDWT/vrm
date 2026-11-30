import math
import unittest

import numpy as np

from hand_gestures import AIM_TARGETS, AimFitError, calibration_point, fit_aim, map_aim, pointing_ray


class HandAimTests(unittest.TestCase):
    def test_different_hand_positions_can_aim_at_the_same_target(self):
        rng = np.random.default_rng(7)
        width, height = 640, 480
        focal = width / (2 * math.tan(math.radians(35)))
        target = np.array((-.13, .24, 0.))
        for translation in (np.array((.11, .05, .73)), np.array((-.18, .07, .49))):
            hand = rng.uniform(-.05, .05, (21, 3))
            direction = target - translation
            direction /= np.linalg.norm(direction)
            hand[5:9] = np.linspace(0, .08, 4)[:, None] * direction
            camera = hand + translation
            pixels = camera[:, :2] * focal / camera[:, 2, None] + (width / 2, height / 2)
            np.testing.assert_allclose(pointing_ray(hand, pixels, width, height), target[:2], atol=1e-7)

    def test_calibration_corrects_camera_offset_and_axis_coupling(self):
        samples = [(.62 * u + .15 * v - .31, -.11 * u + .40 * v + .09) for u, v in AIM_TARGETS]
        fitted = fit_aim(samples)
        for sample, target in zip(samples, AIM_TARGETS):
            np.testing.assert_allclose(map_aim(*sample, fitted, .7, 16/9), target, atol=1e-7)

    def test_calibration_rejects_sampling_the_same_direction(self):
        with self.assertRaises(ValueError):
            fit_aim([(0., 0.)] * len(AIM_TARGETS))

    def test_target_ignores_isolated_ray_jumps(self):
        points = [(.10, .20), (.11, .22), (1.2, .6), (.12, .19), (-.8, .8), (.09, .21), (.7, -.6)]
        np.testing.assert_allclose(calibration_point(points), (.105, .205))

    def test_fit_identifies_a_single_target_to_retake(self):
        samples = list(AIM_TARGETS)
        samples[4] = (.05, .05)
        with self.assertRaises(AimFitError) as error:
            fit_aim(samples)
        self.assertEqual(error.exception.target, 4)
