"""Regression checks for camera noise, sample cadence and pinned monitor geometry."""
import unittest

import numpy as np

import monitor_settings as settings
from preview import (BoundedWorkspace, CURVE_SEGMENTS, NEUTRAL, OrbitSmoother, best_pane_scale, pane_world,
                     pose_vertices, project, projected_overlap, surface_columns, surface_midpoint,
                     surface_overlap, workspace_world, VIEW_WIDTH, VIEW_HEIGHT)


class BestSizeTests(unittest.TestCase):
    def test_screen_edge_limits_scale_at_the_existing_pivot(self):
        panes = settings.defaults()
        panes["Center"].update(x=10, scale=200)
        scale = best_pane_scale(panes, "Center", ("Center",), .70, NEUTRAL)
        pane = dict(panes["Center"], scale=scale)
        right = lambda p: project(pane_world("Center", p, .70, NEUTRAL), .70)[:, 0].max()
        self.assertLessEqual(right(pane), VIEW_WIDTH - 1)
        self.assertGreater(right(dict(pane, scale=scale + .01)), VIEW_WIDTH - 1)
        self.assertEqual(panes["Center"]["scale"], 200)

    def test_projected_neighbor_limits_scale_at_the_editing_pose(self):
        panes = settings.defaults()
        panes["Left"].update(orientation=1, scale=175, x=-2.5, y=-1.5)
        panes["Right"].update(orientation=1, scale=175, x=2.5, y=-1.5)
        eye = NEUTRAL + [.19, -.1, -.12]
        scale = best_pane_scale(panes, "Center", settings.ROLES, .70, eye)

        def overlaps(size, pose):
            candidate = dict(panes, Center=dict(panes["Center"], scale=size))
            quads = {r: project(q, .70) for r, q in workspace_world(candidate, .70, pose).items()}
            return any(projected_overlap(quads["Center"], quads[r]) for r in ("Left", "Right"))

        self.assertFalse(overlaps(scale, eye))
        self.assertFalse(overlaps(scale, NEUTRAL))
        self.assertTrue(overlaps(scale + .01, eye))

    def test_hinged_center_keeps_side_panes_on_screen(self):
        panes = settings.defaults()
        panes["Center"]["hinged_sides"] = True
        for role in ("Left", "Right"):
            panes[role].update(orientation=1, scale=175)
        scale = best_pane_scale(panes, "Center", settings.ROLES, .70, NEUTRAL)
        panes["Center"]["scale"] = scale
        self.assertEqual(BoundedWorkspace(panes, .70).retreat, [0])
        panes["Center"]["scale"] += .01
        self.assertGreater(BoundedWorkspace(panes, .70).retreat[0], 0)

    def test_no_size_fits_when_a_neighbor_covers_the_pivot(self):
        panes = settings.defaults()
        panes["Left"]["x"] = 33.65
        self.assertIsNone(best_pane_scale(panes, "Left", settings.ROLES, .70, NEUTRAL))


class CurvatureTests(unittest.TestCase):
    def test_bending_preserves_surface_width_and_height(self):
        panes = settings.defaults()
        panes["Left"]["orientation"] = 1
        for hinged in (False, True):
            panes["Center"]["hinged_sides"] = hinged
            flat = workspace_world(panes, 2.0, NEUTRAL)
            for degrees in (1, 50, 90):
                curved = {role: dict(pane, curvature=degrees) for role, pane in panes.items()}
                for role, outline in workspace_world(curved, 2.0, NEUTRAL).items():
                    with self.subTest(role=role, hinged=hinged, degrees=degrees):
                        width = np.linalg.norm(flat[role][1] - flat[role][0])
                        height = np.linalg.norm(flat[role][-1] - flat[role][0])
                        columns = surface_columns(outline)
                        # Each mesh segment is a chord of an equal part of the circular arc.
                        segment_angle = np.radians(degrees) / CURVE_SEGMENTS
                        segment_width = 2 * (width / np.radians(degrees)) * np.sin(segment_angle / 2)
                        np.testing.assert_allclose(np.linalg.norm(np.diff(columns, axis=0), axis=2),
                                                   segment_width)
                        np.testing.assert_allclose(np.linalg.norm(columns[:, 1] - columns[:, 0], axis=1),
                                                   height)

    def test_curvature_is_independent_for_each_role_and_keeps_its_pivot(self):
        panes = settings.defaults(settings.ALL_ROLES)
        eye = NEUTRAL + [.18, -.08, .1]
        flat = workspace_world(panes, 2.0, eye)
        for role in settings.ALL_ROLES:
            with self.subTest(role=role):
                candidate = dict(panes, **{role: dict(panes[role], curvature=60)})
                world = workspace_world(candidate, 2.0, eye)
                self.assertEqual(len(world[role]), 2 * (CURVE_SEGMENTS + 1))
                np.testing.assert_allclose(surface_midpoint(world[role]), surface_midpoint(flat[role]))
                for other in panes.keys() - {role}:
                    np.testing.assert_array_equal(world[other], flat[other])

    def test_curved_hinges_stay_attached_and_in_frame(self):
        panes = settings.defaults()
        panes["Center"].update(hinged_sides=True, curvature=90, scale=230)
        panes["Left"].update(curvature=65, orientation=1, scale=160)
        panes["Right"].update(curvature=40, scale=190)
        workspace = BoundedWorkspace(panes, .70)
        for eye in (NEUTRAL, NEUTRAL + [.25, .15, -.24], NEUTRAL + [-.25, -.18, .21]):
            world = workspace.at(eye)
            columns = {role: surface_columns(outline) for role, outline in world.items()}
            for role, inner, outer in (("Left", -1, 0), ("Right", 0, -1)):
                np.testing.assert_allclose(columns[role][inner].mean(axis=0),
                                           columns["Center"][outer].mean(axis=0), atol=1e-12)
            for outline in world.values():
                projected = project(outline, .70)
                self.assertTrue(np.all(projected >= 0))
                self.assertTrue(np.all(projected <= (VIEW_WIDTH, VIEW_HEIGHT)))

    def test_fixed_pose_packet_contains_uvs_and_positive_clip_depth(self):
        panes = settings.defaults(("Center", "Left"))
        del panes["Center"]["curvature"]  # Profiles saved before the setting was introduced.
        panes["Left"]["curvature"] = 45
        world = workspace_world(panes, 1.4, NEUTRAL)
        for role, outline in world.items():
            vertices = pose_vertices(outline, 1.4, 1.25)
            self.assertEqual(vertices.shape, (66, 5))
            self.assertEqual(vertices.dtype, np.dtype("<f4"))
            self.assertTrue(np.all(vertices[:len(outline), 3] > 0))
            self.assertTrue(np.all(vertices[:len(outline), 2] == 1.25))
            world = surface_columns(outline)[:, ::-1].reshape(-1, 3)
            ndc = vertices[:len(world), :2] / vertices[:len(world), 3:4]
            pixels = (ndc + (1, -1)) * (VIEW_WIDTH / 2, -VIEW_HEIGHT / 2)
            np.testing.assert_allclose(pixels, project(world, 1.4), atol=.0002)
            np.testing.assert_allclose(vertices[:len(outline), 4],
                                       np.repeat(np.linspace(0, 1, len(outline) // 2), 2))
            self.assertEqual(vertices[2, 4] == 1, role == "Center")
            self.assertAlmostEqual(vertices[len(outline) - 1, 4], 1)

    def test_overlap_uses_the_curved_surface_boundary(self):
        panes = settings.defaults(("Center",))
        panes["Center"]["curvature"] = 90
        outline = project(workspace_world(panes, 1.4, NEUTRAL)["Center"], 1.4)
        top = outline[:CURVE_SEGMENTS + 1]
        x, y = top[CURVE_SEGMENTS // 2]
        box = np.array([[x-1, y-3], [x+1, y-3], [x+1, y-1], [x-1, y-1]])
        self.assertFalse(surface_overlap(outline, box))
        self.assertTrue(surface_overlap(outline, box + [0, 4]))

    def test_curvature_validation(self):
        for invalid in (-1, 91, float("nan"), float("inf"), "45", True):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "Curvature"):
                settings.validate(dict(settings.defaults()["Center"], curvature=invalid))


class OrbitSmoothingTests(unittest.TestCase):
    def test_each_monitor_can_follow_either_axis_or_neither(self):
        for horizontal, vertical in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(horizontal=horizontal, vertical=vertical):
                panes = settings.defaults()
                panes["Left"].update(orbit_horizontal=horizontal, orbit_vertical=vertical,
                                     yaw=12, pitch=-7, roll=5)
                workspace = BoundedWorkspace(panes, 1.4)
                resting = workspace.at(NEUTRAL)
                for delta, enabled in (([.15, 0, 0], horizontal), ([0, .12, 0], vertical)):
                    moved = workspace.at(NEUTRAL + delta)
                    self.assertEqual(not np.allclose(moved["Left"], resting["Left"]), enabled)
                    self.assertFalse(np.allclose(moved["Right"], resting["Right"]))
                if not horizontal and not vertical:
                    np.testing.assert_allclose(workspace.at(NEUTRAL + [.15, .12, -.2])["Left"],
                                               resting["Left"])

    def test_hinged_sides_use_their_own_orbit_settings(self):
        panes = settings.defaults()
        panes["Center"].update(hinged_sides=True, orbit_horizontal=False, orbit_vertical=False)
        panes["Left"]["orbit_horizontal"] = False
        workspace = BoundedWorkspace(panes, 1.4)
        resting = workspace.at(NEUTRAL)
        moved = workspace.at(NEUTRAL + [.15, 0, 0])
        np.testing.assert_allclose(moved["Center"], resting["Center"])
        np.testing.assert_allclose(moved["Left"], resting["Left"])
        self.assertFalse(np.allclose(moved["Right"], resting["Right"]))

    def test_edges_stay_inside_through_full_tracking_range(self):
        panes = settings.defaults()
        for role in ("Left", "Right"):
            panes[role].update(scale=175, orientation=1)
        for hinged in (False, True):
            for scale in (100, 300):
                panes["Center"].update(hinged_sides=hinged, scale=scale)
                workspace = BoundedWorkspace(panes, .70)
                resting = workspace.at(NEUTRAL)
                for x in np.linspace(-.26,.26,7):
                    for y in (-.18,0,.18):
                        for z in (.5,.83,1.2):
                            geometry = workspace.at(np.array([x,y,z]))
                            for role, quad in geometry.items():
                                projected = project(quad,.70)
                                self.assertTrue(np.all(projected >= 0))
                                self.assertTrue(np.all(projected <= (VIEW_WIDTH,VIEW_HEIGHT)))
                                lengths = lambda q: np.linalg.norm(q-np.roll(q,1,axis=0),axis=1)
                                np.testing.assert_allclose(lengths(quad),lengths(resting[role]))
                            if hinged:
                                for side,inner,edge in (("Left",[1,2],[0,3]),("Right",[0,3],[1,2])):
                                    np.testing.assert_allclose(geometry[side][inner].mean(axis=0),
                                        geometry["Center"][edge].mean(axis=0),atol=1e-12)

    def test_hinges_follow_center_without_stretching(self):
        panes = settings.defaults()
        panes["Center"].update(x=12, y=-8, yaw=17, pitch=-8, roll=13, scale=115)
        panes["Left"].update(scale=180, orientation=1, x=-10)
        panes["Right"].update(ratio="21:9", scale=125, yaw=20)
        for eye in (NEUTRAL, NEUTRAL+[.22,-.1,-.12], NEUTRAL+[-.24,.15,.3]):
            panes["Center"]["hinged_sides"] = False
            free = workspace_world(panes, 1.4, eye)
            panes["Center"]["hinged_sides"] = True
            world = workspace_world(panes, 1.4, eye)
            np.testing.assert_allclose(world["Center"], free["Center"])
            for role, edge, inner in (("Left", [0,3], [1,2]), ("Right", [1,2], [0,3])):
                side = world[role]
                np.testing.assert_allclose(side[inner].mean(axis=0), world["Center"][edge].mean(axis=0))
                down = side[3]-side[0]
                right = side[1]-side[0]
                np.testing.assert_allclose(np.cross(down, world["Center"][3]-world["Center"][0]), 0, atol=1e-12)
                self.assertAlmostEqual(np.linalg.norm(right), np.linalg.norm(free[role][1]-free[role][0]))
                self.assertAlmostEqual(np.linalg.norm(down), np.linalg.norm(free[role][3]-free[role][0]))
                self.assertAlmostEqual(np.dot(right, down), 0)
                self.assertAlmostEqual(np.dot(eye-side.mean(axis=0), right), 0)

    def test_small_movements_do_not_wake_the_compositor(self):
        smoother = OrbitSmoother()
        initial = smoother.published
        for t in np.arange(0, 4, 1 / 30):
            motion = .006 * np.array([np.sin(4*t), np.cos(t), np.cos(2*t)])
            self.assertIs(smoother.update(NEUTRAL + motion, 1/30), initial)

    def test_lean_response_is_monotonic_across_camera_rates(self):
        for hz in (15, 30, 60):
            with self.subTest(hz=hz):
                smoother = OrbitSmoother()
                history = [smoother.update(NEUTRAL + [.12, 0, 0], 1/hz) for _ in range(3*hz)]
                x = np.array(history)[:, 0]
                self.assertTrue(np.all(np.diff(x) >= 0))
                self.assertAlmostEqual(x[-1], .108, delta=.0005)
                time_to_90_percent = (np.argmax(x >= x[-1]*.9) + 1) / hz
                self.assertTrue(.6 < time_to_90_percent < .8)
                for role, pane in settings.defaults().items():
                    before = pane_world(role, pane, .70, NEUTRAL)
                    after = pane_world(role, pane, .70, history[-1])
                    np.testing.assert_allclose(before.mean(axis=0), after.mean(axis=0), atol=1e-12)
                    self.assertFalse(np.allclose(before, after))

    def test_reacquiring_a_face_after_a_stall_avoids_a_jump(self):
        smoother = OrbitSmoother()
        eye = smoother.update(NEUTRAL + [.12, 0, 0], 4)
        self.assertLess(eye[0], .02)
