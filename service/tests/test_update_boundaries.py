#!/usr/bin/env python3
"""The boundary updater, with pip and the check played: what moves the link the
web service follows, and what must not. No network."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from smol_tzinfo import update_boundaries
from smol_tzinfo.update_boundaries import UpdateError


PYTHON = f"py{sys.version_info.major}.{sys.version_info.minor}+"


IN_THE_VENV = update_boundaries.in_the_venv


class UpdateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name).resolve()
        self.offered = {"timezonefinder": "9.3.0", "timezonefinder-data": "4.2026.6"}
        self.fails = None      # "report", "install" or "check"
        self.commands = []
        patcher = patch.object(update_boundaries, "run", self.run_command)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.venv = []         # where the tests run, they may well be in it
        patcher = patch.object(update_boundaries, "in_the_venv", lambda: self.venv)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_command(self, command, **kwargs):
        step = "report" if "--report" in command else "install" if "--target" in command else "check"
        self.commands.append((step, command, kwargs))
        if step == "install":
            folder = Path(command[command.index("--target") + 1])
            folder.mkdir()
            (folder / "package.py").write_text("")
        if step == self.fails:
            raise UpdateError(step)
        if step == "report":
            return json.dumps({"install": [{"metadata": {"name": name, "version": version}}
                                           for name, version in self.offered.items()]})
        return "OK\n"

    def update(self):
        with redirect_stdout(StringIO()):
            return update_boundaries.update(self.state)

    def current(self):
        return os.readlink(self.state / "current")

    def folders(self):
        return sorted(path.name for path in self.state.iterdir() if path.name != "current")

    def test_first_and_again(self):
        self.assertTrue(self.update())
        name = PYTHON + "timezonefinder-9.3.0+timezonefinder-data-4.2026.6"
        self.assertEqual((self.current(), self.folders()), (name, [name]))
        self.commands.clear()
        self.assertFalse(self.update())
        self.assertEqual([step for step, _, _ in self.commands], ["report", "check"])

    def test_the_new_one_is_checked_before_the_link_moves(self):
        self.update()
        old = self.current()
        self.offered["timezonefinder-data"] = "4.2027.1"
        real = self.run_command

        def look(command, **kwargs):
            if "smol_tzinfo.check_boundaries" in command:
                self.assertEqual(self.current(), old)
                self.assertEqual(Path(kwargs["env"]["PYTHONPATH"]),
                                 self.state / (PYTHON + "timezonefinder-9.3.0+timezonefinder-data-4.2027.1"))
            return real(command, **kwargs)
        with patch.object(update_boundaries, "run", look):
            self.assertTrue(self.update())
        self.assertNotEqual(self.current(), old)

    def test_a_failure_changes_nothing(self):
        self.update()
        old, before = self.current(), self.folders()
        self.offered["timezonefinder-data"] = "5.2027.1"
        for self.fails in ("report", "install", "check"):
            with self.subTest(fails=self.fails):
                with self.assertRaises(UpdateError):
                    self.update()
                self.assertEqual((self.current(), self.folders()), (old, before))
        self.fails = None
        self.assertTrue(self.update())

    def test_the_one_in_use_no_longer_works(self):
        # With a new application or venv: said, and left alone.
        self.update()
        old, self.fails = self.current(), "check"
        with self.assertRaises(UpdateError):
            self.update()
        self.assertEqual((self.current(), self.folders()), (old, [old]))

    def test_another_python(self):
        self.update()
        with patch.object(update_boundaries.sys, "version_info", type("V", (), {"major": 3, "minor": 99})):
            self.assertTrue(self.update())
        self.assertTrue(self.current().startswith("py3.99+"))

    def test_one_before_is_kept(self):
        for data in ("4.2026.6", "4.2027.1", "4.2027.2"):
            self.offered["timezonefinder-data"] = data
            self.update()
        self.assertEqual([name.rsplit("-", 1)[1] for name in self.folders()], ["4.2027.1", "4.2027.2"])

    def test_left_in_the_venv(self):
        for self.venv in (["timezonefinder"], ["timezonefinder-data"], ["timezonefinder", "timezonefinder-data"]):
            with self.assertRaisesRegex(UpdateError, "timezonefinder.* in the venv"):
                self.update()
        self.assertEqual((self.commands, self.folders()), ([], []))

    def test_what_is_in_the_venv(self):
        packages = self.state / "site-packages"
        for name in ("Flask-3.1.3", "timezonefinder_data-4.2026.6"):
            folder = packages / f"{name}.dist-info"
            folder.mkdir(parents=True)
            (folder / "METADATA").write_text("Metadata-Version: 2.1\nName: {}\nVersion: {}\n".format(*name.split("-")))
        with patch.object(update_boundaries.site, "getsitepackages", lambda: [str(packages)]):
            self.assertEqual(IN_THE_VENV(), ["timezonefinder-data"])

    def test_the_boundaries_in_use_do_not_judge(self):
        with patch.dict(os.environ, {"PYTHONPATH": "/in/use"}):
            self.update()
        for step, _, kwargs in self.commands:
            self.assertNotIn("/in/use", kwargs["env"].get("PYTHONPATH", ""), step)

    def test_main(self):
        runtime = self.state / "run"
        state = self.state / "state"
        runtime.mkdir()
        state.mkdir()

        def main(user=1000, **environment):
            with (patch.object(update_boundaries.os, "geteuid", lambda: user),
                  patch.dict(os.environ, environment), redirect_stdout(StringIO()), redirect_stderr(StringIO())):
                return update_boundaries.main()
        folders = {"STATE_DIRECTORY": str(state), "RUNTIME_DIRECTORY": str(runtime)}
        self.assertEqual(main(user=0, **folders), 1)
        self.assertEqual(self.commands, [])
        self.assertEqual(main(**folders), 0)
        self.assertTrue((runtime / "changed").exists())
        (runtime / "changed").unlink()
        self.assertEqual(main(**folders), 0)
        self.assertFalse((runtime / "changed").exists())  # no restart for nothing
        self.fails = "report"
        self.assertEqual(main(**folders), 1)


if __name__ == "__main__":
    unittest.main()
