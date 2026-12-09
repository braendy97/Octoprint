"""Pi integration tests: no actual printer or production DB."""

import importlib.util
import json
import os
import pathlib
import tempfile
import unittest

from types import SimpleNamespace


def load(name, path):
    spec = importlib.util.spec_from_file_location(
        name, path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeFileManager:
    def __init__(self, directory):
        self.directory = pathlib.Path(directory)
        self.directory.mkdir()
        self.uploads = 0

    def file_exists(self, origin, name):
        return (self.directory / name).exists()

    def add_file(
        self, origin, name, wrapper,
        allow_overwrite=False, user=None
    ):
        assert origin == "local"
        assert not allow_overwrite
        assert not self.file_exists(origin, name)

        with wrapper.stream() as source:
            (self.directory / name).write_bytes(
                source.read()
            )

        self.uploads += 1
        return name

    def path_on_disk(self, origin, name):
        return str(self.directory / name)

    def create_job(self, origin, name, owner=None):
        return SimpleNamespace(
            storage=origin,
            path=name,
            owner=owner
        )


class FakePrinter:
    def __init__(self):
        self.requests = []

    def set_job(
        self, job, print_after_select=False,
        user=None
    ):
        assert print_after_select is True
        self.requests.append(job.path)


class TowerPrintTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)

        cls.root = pathlib.Path(cls.temp.name)

        cls.mobile = load(
            "tower_mobile_test",
            pathlib.Path.home()
            / ".config/octoprint-materialverwaltung"
            / "tower_mobile.py"
        )

        cls.module = load(
            "tower_print_test",
            pathlib.Path(os.environ["MV_TEST_PRINT_MODULE"])
        )

        cls.row = {
            "databaseId": 123456,
            "code": "F9999",
            "material": "PLA",
            "density": 1.24,
            "diameter": 1.75,
            "remainingWeight": 1000,
            "isActive": True,
            "isTemplate": False,
            "noteText": (
                cls.mobile.planner().NOTE_PREFIX
                + json.dumps({
                    "nozzle_min_c": 190,
                    "nozzle_max_c": 230,
                    "bed_min_c": 50,
                    "bed_max_c": 60,
                })
            )
        }

        cls.prepared = {}

        for variant in ("quick", "full"):
            storage = cls.root / variant

            cls.mobile.prepare(
                cls.row,
                variant,
                storage=storage
            )

            token, plan = cls.module.preparation(
                cls.mobile, cls.row, storage
            )

            gcode = cls.module.release(
                cls.mobile, cls.row, token, storage
            )

            cls.prepared[variant] = (
                storage, token, plan, gcode
            )

            print(
                "REAL_CURA_" + variant.upper() +
                "_PREPARATION=PASS",
                flush=True
            )

    def setUp(self):
        self.sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(self.sandbox.cleanup)

        root = pathlib.Path(self.sandbox.name)

        self.manager = FakeFileManager(
            root / "uploads"
        )

        self.printer = FakePrinter()
        self.directory = root / "requests"

    def test_quick_tower(self):
        self.check_tower("quick", 5)

    def test_full_tower(self):
        self.check_tower("full", 9)

    def check_tower(self, variant, count):
        _, _, plan, gcode = self.prepared[variant]

        lines = gcode.decode().splitlines()

        executable = [
            line.split(";", 1)[0].strip()
            for line in lines
        ]

        commands = [
            line for line in executable if line
        ]

        self.assertEqual(
            len(plan["temperatures"]), count
        )

        self.assertEqual(
            [line for line in commands
             if line.startswith("M420")],
            ["M420 S0", "M420 S0"]
        )

        index = commands.index("G28")

        self.assertEqual(
            commands[index - 1:index + 2],
            ["M420 S0", "G28", "M420 S0"]
        )

        self.assertEqual(
            [line for line in commands
             if line.startswith("M109 R")],
            [
                f"M109 R{t}"
                for t in plan["temperatures"][1:]
            ]
        )

        self.assertIn("M104 S0", commands)
        self.assertIn("M140 S0", commands)
        self.assertEqual(commands[-1], "M84")

        for cmd in commands:
            self.assertFalse(
                cmd.startswith((
                    "G29", "M500",
                    "M501", "M502"
                ))
            )

    def test_wrong_preparation_token(self):
        storage, _, _, _ = self.prepared["quick"]

        with self.assertRaises(ValueError):
            self.module.release(
                self.mobile, self.row,
                "0" * 64, storage
            )

    def test_changed_roll(self):
        storage, token, _, _ = self.prepared["quick"]

        changed = dict(self.row, density=1.5)

        with self.assertRaises(ValueError):
            self.module.release(
                self.mobile, changed,
                token, storage
            )

    def test_insufficient_filament(self):
        storage, token, _, _ = self.prepared["quick"]

        changed = dict(self.row, remainingWeight=0.01)

        with self.assertRaises(ValueError):
            self.module.release(
                self.mobile, changed,
                token, storage
            )

    def submit(self, guard=lambda: None, observe=lambda _: True):
        _, token, _, gcode = self.prepared["quick"]

        return self.module.submit(
            self.row,
            token,
            gcode,
            "quick",
            self.manager,
            self.printer,
            "offline-test",
            guard,
            observe,
            self.directory
        )

    def test_native_job_submission(self):
        filename, confirmed = self.submit()

        self.assertTrue(confirmed)
        self.assertEqual(self.manager.uploads, 1)
        self.assertEqual(
            self.printer.requests, [filename]
        )

    def test_duplicate_start_rejected(self):
        self.submit()

        with self.assertRaises(ValueError):
            self.submit()

        self.assertEqual(
            len(self.printer.requests), 1
        )

    def test_guard_rejection(self):
        def blocked():
            raise ValueError("Printer unavailable")

        with self.assertRaises(ValueError):
            self.submit(guard=blocked)

        self.assertEqual(self.manager.uploads, 0)
        self.assertEqual(self.printer.requests, [])

    def test_guard_rechecked_after_upload(self):
        def guard():
            if self.manager.uploads:
                raise ValueError("Printer changed")

        with self.assertRaises(ValueError):
            self.submit(guard=guard)

        self.assertEqual(self.printer.requests, [])

    def test_pending_request_blocked(self):
        self.directory.mkdir()

        (self.directory / "pending.json").write_text(
            "{}"
        )

        with self.assertRaises(ValueError):
            self.submit()

        self.assertEqual(self.printer.requests, [])

    def test_uncertain_native_start_not_retried(self):
        def failed_observation(filename):
            raise OSError("Mock observation failure")

        with self.assertRaises(OSError):
            self.submit(
                observe=failed_observation
            )

        self.assertTrue(
            (self.directory / "pending.json").exists()
        )

        with self.assertRaises(ValueError):
            self.submit()

        self.assertEqual(
            len(self.printer.requests), 1
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
