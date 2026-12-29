#!/usr/bin/env python3
"""The newest zone boundaries for the installed service, if they work with it.

Run by smol-tzinfo-boundaries.service, as smol-tzinfo and never as root: the
packages are PyPI's, and nobody here has read them.

Each release goes into a folder of its own in the state directory, with
nothing else there touched, and is checked there (check_boundaries.py). Only
then does the link `current`, which the web service has as its PYTHONPATH,
move to it. If anything fails the link stays, this exits 1, and the next run
tries again.

    $STATE_DIRECTORY/current -> py3.12+timezonefinder-9.3.0+timezonefinder-data-4.2026.6
    $RUNTIME_DIRECTORY/changed    made if the link moved: the unit restarts the service
"""

from __future__ import annotations

import json
import os
import re
import shutil
import site
import subprocess
import sys
from importlib.metadata import distributions
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
REQUIREMENTS = APP / "requirements-boundaries.txt"
# Wheels only: nothing of a package runs while it is installed.
PIP = [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir",
       "--disable-pip-version-check", "--only-binary", ":all:"]


class UpdateError(Exception):
    pass


def run(command: list[str], **kwargs) -> str:
    """The command's stdout. What it says on stderr goes to ours, the journal."""
    result = subprocess.run(command, stdout=subprocess.PIPE, text=True, **kwargs)
    if result.returncode != 0:
        raise UpdateError(f"exit status {result.returncode} from: {' '.join(command[1:4])}")
    return result.stdout


def in_the_venv() -> list[str]:
    """The boundaries' packages that the venv itself has: none, where all is well.

    pip would count one as installed and leave it out of the folder, and the
    service would go on with that copy, never updated, without a word.
    """
    names = {re.sub(r"[-_.]+", "-", item.metadata["Name"] or "").lower()
             for item in distributions(path=site.getsitepackages())}
    return sorted(names & {"timezonefinder", "timezonefinder-data"})


def newest(environment: dict[str, str]) -> dict[str, str]:
    """What pip would add to the venv: name to version.

    The boundaries' two packages, and any library they need that the lock does
    not satisfy. Asks PyPI each time, so a host cut off from it fails here.
    """
    report = json.loads(run([*PIP, "--dry-run", "--report", "-", "-r", str(REQUIREMENTS)], env=environment))
    found = {item["metadata"]["name"].lower(): item["metadata"]["version"] for item in report["install"]}
    if "timezonefinder" not in found:
        raise UpdateError("pip did not offer timezonefinder")
    return found


def check(folder: Path, environment: dict[str, str]) -> None:
    print(run([sys.executable, "-m", "smol_tzinfo.check_boundaries"], cwd=APP,
              env={**environment, "PYTHONPATH": str(folder)}).strip())


def update(state: Path) -> bool:
    """True if `current` moved."""
    left = in_the_venv()
    if left:
        raise UpdateError(f"{' and '.join(left)} in the venv itself: make it again (INSTALL.md, Updating)")
    # The packages to be judged must not judge themselves, nor help pip.
    environment = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    packages = newest(environment)
    # Python's version too: compiled parts are for one, and the venv's can change.
    name = "+".join([f"py{sys.version_info.major}.{sys.version_info.minor}",
                     *(f"{package}-{version}" for package, version in sorted(packages.items()))])
    link = state / "current"
    before = link.resolve() if link.exists() else None
    if before is not None and before.name == name:
        check(before, environment)  # the application or the venv may be new
        print(f"nothing newer than {name}")
        return False

    folder = state / name
    shutil.rmtree(folder, ignore_errors=True)  # from a run that failed
    try:
        run([*PIP, "--no-deps", "--target", str(folder),
             *(f"{package}=={version}" for package, version in packages.items())], env=environment)
        check(folder, environment)
    except UpdateError:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    new_link = state / "current.new"
    new_link.unlink(missing_ok=True)
    new_link.symlink_to(name)
    os.replace(new_link, link)
    print(f"now {name}, before {before.name if before else 'none'}")
    # The one before stays, to go back to by hand.
    for old in state.iterdir():
        if old.is_dir() and not old.is_symlink() and old not in (folder, before):
            shutil.rmtree(old, ignore_errors=True)
    return True


def main() -> int:
    state = os.environ.get("STATE_DIRECTORY")
    if not state:
        print("STATE_DIRECTORY is not set: run smol-tzinfo-boundaries.service", file=sys.stderr)
        return 1
    if os.geteuid() == 0:
        print("not as root: run smol-tzinfo-boundaries.service", file=sys.stderr)
        return 1
    try:
        changed = update(Path(state).resolve())
    except (UpdateError, OSError, ValueError, KeyError) as exc:
        print(f"no change: {exc}", file=sys.stderr)
        return 1
    if changed and os.environ.get("RUNTIME_DIRECTORY"):
        (Path(os.environ["RUNTIME_DIRECTORY"]) / "changed").touch()
    return 0


if __name__ == "__main__":
    sys.exit(main())
