import unittest
from decimal import Decimal

from plugin.leveling.firmware_reports import (
    ReportError,
    parse_mesh_report,
    parse_leveling_status,
    verify_mesh_readback,
)


def sample(active=False):
    lines = [
        "echo:Mesh Bed Leveling " + ("ON" if active else "OFF"),
        "5x5 mesh. Z offset: -0.02000",
        "Measured points:",
        "        0        1        2        3        4",
    ]

    for j in range(5):
        row = [
            f"{(j * 5 + i - 12) / 100:+.5f}"
            for i in range(5)
        ]

        lines.append(
            f" {j} " + " ".join(row)
        )

    lines.extend([
        "",
        "X:15.00 Y:15.00 Z:5.00 E:0.00",
        "ok"
    ])

    return lines


class FirmwareReportTests(unittest.TestCase):

    def test_mesh_complete(self):
        report = parse_mesh_report(sample())

        self.assertTrue(report.present)
        self.assertFalse(report.active)
        self.assertEqual(len(report.values), 25)
        self.assertEqual(
            report.offset, Decimal("-0.02000")
        )

    def test_mesh_orientation(self):
        report = parse_mesh_report(sample())

        self.assertEqual(
            report.at(4, 0), Decimal("-0.08000")
        )

        self.assertEqual(
            report.at(0, 4), Decimal("0.08000")
        )

    def test_mesh_active(self):
        self.assertTrue(
            parse_mesh_report(sample(True)).active
        )

    def test_no_mesh_not_zero_filled(self):
        report = parse_mesh_report([
            "Mesh Bed Leveling has no data.",
            "X:0 Y:0 Z:0 E:0",
            "ok"
        ])

        self.assertFalse(report.present)
        self.assertIsNone(report.offset)
        self.assertEqual(report.values, ())

        with self.assertRaises(ReportError):
            report.snapshot()

    def test_truncated_mesh(self):
        with self.assertRaises(ReportError):
            parse_mesh_report(sample()[:7])

    def test_wrong_grid_dimensions(self):
        lines = sample()
        lines[1] = "3x3 mesh. Z offset: +0.00000"

        with self.assertRaises(ReportError):
            parse_mesh_report(lines)

    def test_wrong_column_indices(self):
        lines = sample()
        lines[3] = "0 1 3 2 4"

        with self.assertRaises(ReportError):
            parse_mesh_report(lines)

    def test_duplicate_row(self):
        lines = sample()
        lines[5] = lines[4]

        with self.assertRaises(ReportError):
            parse_mesh_report(lines)

    def test_missing_value(self):
        lines = sample()
        lines[4] = "0 +0.01000 +0.02000"

        with self.assertRaises(ReportError):
            parse_mesh_report(lines)

    def test_invalid_firmware_value(self):
        lines = sample()
        lines[4] = lines[4].replace(
            "-0.12000", "======="
        )

        with self.assertRaises(ReportError):
            parse_mesh_report(lines)

    def test_duplicate_report(self):
        with self.assertRaises(ReportError):
            parse_mesh_report(sample() + sample())

    def test_all_zero_table_rejected(self):
        lines = sample()

        for j in range(5):
            lines[j + 4] = (
                str(j) + " +0.00000" * 5
            )

        with self.assertRaises(ReportError):
            parse_mesh_report(lines)

    def test_firmware_error(self):
        with self.assertRaises(ReportError):
            parse_mesh_report(
                sample() + ["Error:Printer halted"]
            )

    def test_leveling_off(self):
        self.assertFalse(
            parse_leveling_status([
                "echo:Bed Leveling OFF",
                "ok"
            ])
        )

    def test_leveling_on(self):
        self.assertTrue(
            parse_leveling_status([
                "echo:Bed Leveling ON",
                "ok"
            ])
        )

    def test_ambiguous_leveling(self):
        with self.assertRaises(ReportError):
            parse_leveling_status([
                "Bed Leveling ON",
                "Bed Leveling OFF"
            ])

    def test_readback_success(self):
        report = parse_mesh_report(sample())

        self.assertTrue(
            verify_mesh_readback(
                report, report.snapshot()
            )
        )

    def test_readback_mismatch(self):
        report = parse_mesh_report(sample())
        expected = report.snapshot()

        expected["values"][19] += 0.01

        with self.assertRaises(ReportError):
            verify_mesh_readback(report, expected)

    def test_offset_mismatch(self):
        report = parse_mesh_report(sample())
        expected = report.snapshot()

        expected["offset"] = 0

        with self.assertRaises(ReportError):
            verify_mesh_readback(report, expected)

    def test_active_readback_rejected(self):
        report = parse_mesh_report(sample(True))

        with self.assertRaises(ReportError):
            verify_mesh_readback(
                report, report.snapshot()
            )

    def test_nonfinite_expected(self):
        report = parse_mesh_report(sample())
        expected = report.snapshot()
        expected["values"][0] = float("nan")

        with self.assertRaises(ReportError):
            verify_mesh_readback(report, expected)

    def test_excessive_tolerance_rejected(self):
        report = parse_mesh_report(sample())

        with self.assertRaises(ReportError):
            verify_mesh_readback(
                report, report.snapshot(),
                tolerance="0.1"
            )


if __name__ == "__main__":
    unittest.main()
