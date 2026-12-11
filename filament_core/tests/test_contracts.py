"""Offline tests for foundational filament domain contracts."""

import unittest
from dataclasses import FrozenInstanceError
from decimal import Decimal, localcontext

from filament_core import (
    CalibrationScope,
    CalibrationStatus,
    RollNumber,
    ValueOrigin,
    grams_to_micrograms,
    micrograms_to_grams,
)
from filament_core.contracts import SQLITE_INT_MAX


class WeightTests(unittest.TestCase):

    def test_exact_fractional_weights(self):
        self.assertEqual(
            grams_to_micrograms("123.4567"),
            123_456_700,
        )
        self.assertEqual(
            grams_to_micrograms(Decimal("0.000001")),
            1,
        )
        self.assertEqual(
            grams_to_micrograms(1000),
            1_000_000_000,
        )

    def test_exact_inventory_arithmetic(self):
        initial = grams_to_micrograms("1000")
        consumed = grams_to_micrograms("123.4567")
        remaining = initial - consumed

        self.assertEqual(
            micrograms_to_grams(remaining),
            Decimal("876.5433"),
        )

    def test_zero_weight(self):
        self.assertEqual(grams_to_micrograms("0"), 0)
        self.assertEqual(micrograms_to_grams(0), Decimal("0"))

    def test_exact_roundtrip(self):
        for value in (0, 1, 123_456_789, SQLITE_INT_MAX):
            with self.subTest(value=value):
                self.assertEqual(
                    grams_to_micrograms(micrograms_to_grams(value)),
                    value,
                )

    def test_independent_of_decimal_context(self):
        with localcontext() as context:
            context.prec = 3

            self.assertEqual(
                grams_to_micrograms("123.456789"),
                123_456_789,
            )
            self.assertEqual(
                micrograms_to_grams(123_456_789),
                Decimal("123.456789"),
            )

    def test_invalid_weights(self):
        for value in (
            "-1",
            "NaN",
            "Infinity",
            "-Infinity",
            "",
            "unknown",
            "0.0000001",
            "1.0000001",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    grams_to_micrograms(value)

    def test_invalid_weight_types(self):
        for value in (None, True, False, 0.1, [], {}):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    grams_to_micrograms(value)

    def test_sqlite_integer_overflow(self):
        with self.assertRaises(OverflowError):
            grams_to_micrograms("9223372036854.775808")

        with self.assertRaises(ValueError):
            micrograms_to_grams(SQLITE_INT_MAX + 1)

    def test_invalid_microgram_values(self):
        with self.assertRaises(ValueError):
            micrograms_to_grams(-1)

        for value in (None, True, 1.0, "1"):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    micrograms_to_grams(value)


class RollNumberTests(unittest.TestCase):

    def test_canonical_numbering(self):
        for serial, expected in (
            (1, "F0001"),
            (42, "F0042"),
            (9999, "F9999"),
            (10000, "F10000"),
            (SQLITE_INT_MAX, f"F{SQLITE_INT_MAX}"),
        ):
            with self.subTest(serial=serial):
                roll = RollNumber(serial)
                self.assertEqual(str(roll), expected)
                self.assertEqual(RollNumber.parse(expected), roll)

    def test_invalid_numbers(self):
        for value in (
            "F0000",
            "F1",
            "F00001",
            "f0001",
            "F-001",
            "F0001 ",
            " F0001",
            "X0001",
            "",
            "F99999999999999999999",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    RollNumber.parse(value)

    def test_invalid_serials(self):
        for value in (0, -1, SQLITE_INT_MAX + 1):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    RollNumber(value)

        for value in (None, True, 1.0, "1"):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    RollNumber(value)

    def test_number_is_immutable(self):
        roll = RollNumber(1)

        with self.assertRaises(FrozenInstanceError):
            roll.serial = 2


class CalibrationTests(unittest.TestCase):

    def test_separate_printer_scopes(self):
        self.assertNotEqual(
            CalibrationScope(1, 1, 1),
            CalibrationScope(1, 2, 1),
        )

    def test_separate_nozzle_scopes(self):
        self.assertNotEqual(
            CalibrationScope(1, 1, 1),
            CalibrationScope(1, 1, 2),
        )

    def test_separate_roll_scopes(self):
        self.assertNotEqual(
            CalibrationScope(1, 1, 1),
            CalibrationScope(2, 1, 1),
        )

    def test_invalid_scope(self):
        for values in (
            (0, 1, 1),
            (1, -1, 1),
            (1, 1, 0),
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    CalibrationScope(*values)

        with self.assertRaises(TypeError):
            CalibrationScope(True, 1, 1)

    def test_scope_is_immutable(self):
        scope = CalibrationScope(1, 1, 1)

        with self.assertRaises(FrozenInstanceError):
            scope.printer_id = 2

    def test_origin_and_status_are_distinct(self):
        self.assertEqual(
            ValueOrigin.MANUFACTURER.value,
            "manufacturer",
        )
        self.assertEqual(
            CalibrationStatus.CONFIRMED.value,
            "confirmed",
        )

        self.assertNotIn(
            "confirmed",
            [origin.value for origin in ValueOrigin],
        )

        self.assertNotIn(
            "manufacturer",
            [status.value for status in CalibrationStatus],
        )


if __name__ == "__main__":
    unittest.main()
