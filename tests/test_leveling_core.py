import copy
import unittest

from plugin.leveling.core import (
    MeshDraft,
    four_points,
    load_profile,
    mesh_points,
    motor_steps,
)


class GeometryTests(unittest.TestCase):

    def setUp(self):
        self.profile = load_profile()

    def test_profile_not_approved(self):
        self.assertFalse(
            self.profile["physical_acceptance"]["approved"]
        )

    def test_firmware_identity(self):
        self.assertEqual(
            self.profile["firmware"]["asset"],
            "MEGA_X_v1.6.0.hex"
        )

    def test_grid_size(self):
        self.assertEqual(len(mesh_points(self.profile)), 25)

    def test_first_point(self):
        point = mesh_points(self.profile)[0]
        self.assertEqual(
            (point.i, point.j, point.x, point.y),
            (0, 0, 10, 10)
        )

    def test_zigzag_second_row(self):
        points = mesh_points(self.profile)
        self.assertEqual(
            [p.i for p in points[5:10]],
            [4, 3, 2, 1, 0]
        )

    def test_middle_point(self):
        point = mesh_points(self.profile)[12]
        self.assertEqual((point.x, point.y), (155, 155))

    def test_last_point(self):
        point = mesh_points(self.profile)[24]
        self.assertEqual((point.x, point.y), (300, 300))

    def test_unique_points(self):
        points = mesh_points(self.profile)
        self.assertEqual(len({(p.i, p.j) for p in points}), 25)

    def test_four_points(self):
        self.assertEqual(
            four_points(self.profile),
            (
                ("A", 15, 15),
                ("B", 295, 15),
                ("C", 295, 295),
                ("D", 15, 295),
            )
        )

    def test_optional_center(self):
        points = four_points(self.profile, True)
        self.assertEqual(points[-1], ("M", 155, 155))

    def test_grid_outside_bounds(self):
        profile = copy.deepcopy(self.profile)
        profile["mesh"]["x"][-1] = 311

        with self.assertRaises(ValueError):
            mesh_points(profile)

    def test_duplicate_grid_coordinate(self):
        profile = copy.deepcopy(self.profile)
        profile["mesh"]["x"][1] = 10

        with self.assertRaises(ValueError):
            mesh_points(profile)

    def test_motor_steps_001(self):
        self.assertEqual(motor_steps(0.01, 800), 8)

    def test_motor_steps_002(self):
        self.assertEqual(motor_steps(0.02, 800), 16)

    def test_motor_steps_010(self):
        self.assertEqual(motor_steps(0.1, 800), 80)

    def test_invalid_motor_steps(self):
        for value in (0, 0.03, -0.01, 1, True, float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    motor_steps(value, 800)


class MeshDraftTests(unittest.TestCase):

    def setUp(self):
        self.profile = load_profile()
        self.draft = MeshDraft(self.profile)

    def test_empty(self):
        self.assertEqual(self.draft.completed, 0)
        self.assertFalse(self.draft.complete)

    def test_partial_mesh_invalid(self):
        self.draft.record(0, 0, 0.1)
        self.assertFalse(
            self.draft.firmware_validity_candidate()
        )

    def test_progress(self):
        self.draft.record(0, 0, 0.1)
        self.assertEqual(self.draft.progress, 1 / 25)

    def test_duplicate_rejected(self):
        self.draft.record(0, 0, 0.1)

        with self.assertRaises(ValueError):
            self.draft.record(0, 0, 0.2)

    def test_invalid_index(self):
        for i, j in ((-1, 0), (5, 0), (0, 5), (True, 0)):
            with self.subTest(i=i, j=j):
                with self.assertRaises(ValueError):
                    self.draft.record(i, j, 0.1)

    def test_invalid_values(self):
        for value in (
            None, True, "0.1",
            float("nan"), float("inf"), -float("inf")
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.draft.record(0, 0, value)

    def test_incomplete_snapshot_rejected(self):
        with self.assertRaises(ValueError):
            self.draft.snapshot()

    def test_complete_mesh(self):
        for point in self.draft.points:
            self.draft.record(point.i, point.j, 0.1)

        self.assertTrue(self.draft.complete)
        self.assertEqual(self.draft.progress, 1.0)
        self.assertEqual(len(self.draft.snapshot()), 25)
        self.assertTrue(
            self.draft.firmware_validity_candidate()
        )

    def test_complete_zero_mesh(self):
        for point in self.draft.points:
            self.draft.record(point.i, point.j, 0)

        self.assertTrue(self.draft.complete)
        self.assertTrue(self.draft.all_zero)
        self.assertFalse(
            self.draft.firmware_validity_candidate()
        )

    def test_signed_measurements_preserved(self):
        self.draft.record(0, 0, -0.02)

        for point in self.draft.points[1:]:
            self.draft.record(point.i, point.j, 0.01)

        self.assertEqual(
            self.draft.snapshot()[0],
            (0, 0, -0.02)
        )

    def test_new_session_empty(self):
        self.draft.record(0, 0, 0.1)
        another = MeshDraft(self.profile)
        self.assertEqual(another.completed, 0)


if __name__ == "__main__":
    unittest.main()
