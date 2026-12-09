import unittest

from plugin.leveling.core import load_profile
from plugin.leveling.motion_steps import (
    MotionPlanner,
    MotionCoordinator,
    verify_position,
)
from plugin.leveling.safety import SafetyError


class MotionTests(unittest.TestCase):

    def setUp(self):
        self.profile = load_profile()
        self.planner = MotionPlanner(self.profile)

        self.position = (15.0, 15.0, 0.2)
        self.allowed = True
        self.sent = []
        self.after_exchange = None

    def approved_profile(self):
        # Test fixture only. Never write approval into
        # the production printer profile.
        profile = load_profile()

        for key in profile["physical_acceptance"]:
            profile["physical_acceptance"][key] = True

        return profile

    def exchange(self, commands, expected):
        self.sent.append(commands)
        self.position = expected

        if self.after_exchange:
            self.after_exchange()

        return self.position

    def coordinator(self, profile=None):
        return MotionCoordinator(
            profile if profile is not None
            else self.approved_profile(),
            lambda: self.allowed,
            lambda: self.position,
            self.exchange,
        )

    def test_real_profile_not_approved(self):
        self.assertFalse(self.planner.approved())

    def test_goto_three_separate_legs(self):
        legs = self.planner.goto(
            self.position, (295, 15, 0)
        )

        self.assertEqual(
            [leg.kind for leg in legs],
            ["LIFT", "XY", "LOWER"]
        )

        self.assertEqual(legs[0].expected, (15, 15, 5))
        self.assertEqual(legs[1].expected, (295, 15, 5))
        self.assertEqual(legs[2].expected, (295, 15, 0))

        for leg in legs:
            self.assertEqual(
                leg.commands[-2:],
                ("M400", "M114")
            )

    def test_existing_clearance_not_reduced(self):
        legs = self.planner.goto(
            (15, 15, 10), (295, 15, 0.2)
        )

        self.assertEqual(legs[0].kind, "XY")
        self.assertEqual(legs[0].expected[2], 10)

    def test_unconfigured_xy_rejected(self):
        with self.assertRaises(SafetyError):
            self.planner.goto(
                self.position, (99, 99, 0)
            )

    def test_negative_z_rejected(self):
        with self.assertRaises((SafetyError, ValueError)):
            self.planner.goto(
                self.position, (15, 15, -0.01)
            )

    def test_nonfinite_position_rejected(self):
        with self.assertRaises(SafetyError):
            self.planner.goto(
                self.position,
                (15, 15, float("nan"))
            )

    def test_z_adjustment(self):
        for step in (0.01, 0.02, 0.1):
            with self.subTest(step=step):
                legs = self.planner.adjust(
                    self.position, step, 1
                )

                self.assertEqual(len(legs), 1)
                self.assertAlmostEqual(
                    legs[0].expected[2], 0.2 + step
                )

    def test_z_adjustment_lower_bound(self):
        with self.assertRaises(ValueError):
            self.planner.adjust(
                (15, 15, 0), 0.01, -1
            )

    def test_exit_lift_only(self):
        legs = self.planner.exit_lift(self.position)

        self.assertEqual(len(legs), 1)
        self.assertEqual(
            legs[0].expected,
            (15, 15, 10)
        )

        self.assertNotIn(" X", legs[0].commands[1])
        self.assertNotIn(" Y", legs[0].commands[1])

    def test_unapproved_execution_blocked(self):
        coordinator = self.coordinator(self.profile)

        with self.assertRaises(SafetyError):
            coordinator.goto((295, 15, 0))

        self.assertEqual(self.sent, [])

    def test_guard_rejection_before_first_leg(self):
        self.allowed = False

        with self.assertRaises(SafetyError):
            self.coordinator().goto((295, 15, 0))

        self.assertEqual(self.sent, [])

    def test_guard_loss_after_lift(self):
        def stop():
            self.allowed = False

        self.after_exchange = stop

        with self.assertRaises(SafetyError):
            self.coordinator().goto((295, 15, 0))

        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.position, (15, 15, 5))

    def test_wrong_report_stops_xy(self):
        def wrong():
            self.position = (15, 15, 4)

        self.after_exchange = wrong

        with self.assertRaises(SafetyError):
            self.coordinator().goto((295, 15, 0))

        self.assertEqual(len(self.sent), 1)

    def test_exchange_error_stops_sequence(self):
        def fail():
            raise OSError("Mock communication failure")

        self.after_exchange = fail

        with self.assertRaises(OSError):
            self.coordinator().goto((295, 15, 0))

        self.assertEqual(len(self.sent), 1)

    def test_full_candidate_sequence(self):
        result = self.coordinator().goto((295, 15, 0))

        self.assertEqual(result, (295, 15, 0))
        self.assertEqual(len(self.sent), 3)

    def test_fine_step_difference_detected(self):
        with self.assertRaises(SafetyError):
            verify_position(
                (15, 15, 0.21),
                (15, 15, 0.20),
            )


if __name__ == "__main__":
    unittest.main()
