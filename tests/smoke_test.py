"""Run against an installed wheel or sdist, without an editable source tree."""

import asyncio
import os
import subprocess
import tempfile
from importlib.metadata import version
from pathlib import Path

import ctrfcat
from ctrfcat.app import RfcatApp


def main():
    """Verify metadata, help, and a session with the simulated dongle.

    Run with an installed artifact, not an editable checkout. Failures raise.
    """
    assert "site-packages" in Path(ctrfcat.__file__).parts, ctrfcat.__file__
    assert version("ctrfcat")
    assert version("ctui").startswith("1.")
    overview = subprocess.run(
        ["ctrfcat", "--help"], check=True, capture_output=True, text=True
    ).stdout
    for component in ("dongle", "radio", "modem", "packet", "capture", "bits"):
        assert component in overview, component
    with tempfile.TemporaryDirectory() as directory:
        result = subprocess.run(
            ["ctrfcat", "-c", "help radio", "-c", "help dongle start"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "XDG_DATA_HOME": directory, "PYTHONUTF8": "1"},
        ).stdout
        for text in ("Usage: radio", "specan", "xmit", "Usage: dongle start"):
            assert text in result, text
        app = RfcatApp(data_dir=directory)
        commands = (
            "dongle start sim",
            "radio set freq 433.92M",
            "modem set modulation ASK_OOK",
            "radio xmit 48414c4c4f",
            "capture list",
            "dongle stop",
        )
        arguments = [part for text in commands for part in ("-c", text)]
        assert asyncio.run(app.run_cli(arguments)) == 0
    print("Installed distribution smoke test passed")


if __name__ == "__main__":
    main()
