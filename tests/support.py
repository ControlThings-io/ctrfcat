"""Helpers shared by tests that use the simulated dongle."""

from contextlib import contextmanager
from unittest.mock import patch

from ctrfcat.dongle import Dongle
from ctrfcat.simulator import SimulatedDongle


@contextmanager
def simulated(devices=(), **options):
    """Open a Dongle on a simulator, by default with no radio devices nearby."""
    handle = SimulatedDongle(list(devices))
    # Closing waits for the current read, so short reads keep tests fast.
    with patch("ctrfcat.dongle.READ_TIMEOUT", 5):
        dongle = Dongle(handle, **options)
        try:
            yield dongle, handle
        finally:
            dongle.close()
