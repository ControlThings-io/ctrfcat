"""Own the open dongle and run its blocking calls away from the event loop.

rflib is not thread-safe, so one worker thread runs every command in order.
Waiting for received packets needs no command and uses another thread, which keeps
settings adjustable while a capture runs.
"""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

import rflib
import usb
from ctui import CommandError

from ctrfcat.discovery import SIMULATOR, Found, choose, find_dongles
from ctrfcat.dongle import Dongle, DongleLost, DongleTimeout
from ctrfcat.formatting import printable

CLOSE_TIMEOUT = 5
# The firmware restarts one second after it acknowledged the request.
RESTART_DELAY = 2
# Some computers need several attempts to recognize the dongle again.
RESTART_TIMEOUT = 30


def guarded(func: Callable[[], Any]) -> Any:
    """Call func and turn expected dongle failures into CommandError.

    rflib raises plain Exception for rejected input. Any other exception type is a
    defect and stays visible as one.
    """
    try:
        return func()
    except CommandError:
        raise
    except rflib.ChipconUsbTimeoutException as error:
        raise DongleTimeout() from error
    except usb.USBError as error:
        raise CommandError(f"USB transfer failed: {error}") from error
    except Exception as error:
        if type(error) is Exception:  # pylint: disable=unidiomatic-typecheck
            raise CommandError(f"rflib refused: {error}") from error
        raise


class Connection:
    """At most one open dongle and the worker thread that talks to it.

    on_lost runs in the event loop after the dongle disappeared. The connection is
    still open then and must be closed to release its thread.
    """

    def __init__(self, on_lost: Callable[[str], None]):
        """Start without a dongle."""
        self.on_lost = on_lost
        self.found: Found | None = None
        self.dongle: Dongle | None = None
        self.firmware = ""
        self._expected = object()
        self._worker: ThreadPoolExecutor | None = None
        self._held: list[Dongle] = []

    @property
    def connected(self) -> bool:
        """Return whether commands can reach a dongle."""
        return self.dongle is not None and not self.dongle.lost

    async def open(self, found: Found, safemode: bool = False) -> None:
        """Open a dongle; a failure leaves the connection closed."""
        self.require_closed()
        loop = asyncio.get_running_loop()
        self._expected = expected = object()

        def report(reason: str) -> None:
            """Tell the application, unless this dongle was let go on purpose."""
            if self._expected is expected:
                self.on_lost(reason)

        def lost(reason: str) -> None:
            """Forward the reader thread's report to the event loop."""
            loop.call_soon_threadsafe(report, reason)

        self._worker = worker = ThreadPoolExecutor(1, thread_name_prefix="rfcat")
        self._held = held = []

        def proceed() -> None:
            """Raise if close was called since the start began."""
            if self._worker is not worker:
                raise DongleLost("The dongle is being stopped")

        def start() -> bytes:
            """Claim the dongle and return what its firmware says about itself."""
            held.append(Dongle(found.open(), safemode=safemode, on_lost=lost))
            # An earlier close did not see this dongle, so it cannot end a wait for it.
            proceed()
            return b"" if safemode else held[0].getBuildInfo()

        try:
            build = await self._submit(start)
            proceed()
        except BaseException:
            if self._worker is worker:
                await self.close()
            raise
        self.dongle, self.found = held[0], found
        self.firmware = printable(build.decode("ascii", "replace"))

    def require_closed(self) -> None:
        """Refuse to start a second dongle, also while the first is starting."""
        if self._worker:
            state = "started; use dongle stop first" if self.dongle else "starting"
            raise CommandError(f"A dongle is already {state}")

    async def _submit(self, func: Callable[[], Any]) -> Any:
        """Run func on the worker thread and return its result."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._worker, guarded, func)

    async def run(self, func: Callable, *args, **kwargs) -> Any:
        """Call func(dongle, ...) on the worker thread and return its result."""
        dongle = self.require()
        return await self._submit(partial(func, dongle, *args, **kwargs))

    def require(self) -> Dongle:
        """Return the open dongle, or explain how to start one."""
        if not self.dongle:
            raise CommandError(
                "No dongle is started. Use dongle start, or dongle start sim to "
                "practice without hardware"
            )
        if self.dongle.lost:
            raise CommandError(f"{self.dongle.lost}. Use dongle start to reconnect")
        return self.dongle

    async def message(self, app: int, cmd: int, timeout: float) -> tuple | None:
        """Wait up to timeout seconds for a (payload, timestamp) from the dongle."""
        dongle = self.require()
        try:
            return await asyncio.to_thread(dongle.recv, app, cmd, timeout * 1000)
        except DongleTimeout:
            return None

    async def close(self) -> None:
        """Release the dongle, even while a command waits for it or it is starting."""
        self._expected = object()
        worker, self._worker = self._worker, None
        held, self._held = self._held, []
        self.dongle, self.found, self.firmware = None, None, ""
        if not worker:
            return
        for dongle in held:
            dongle.interrupt()

        def release() -> None:
            """Close what the worker opened; it does this after everything else."""
            for dongle in held:
                dongle.close()

        patience = max((dongle.patience for dongle in held), default=0)
        closing = asyncio.get_running_loop().run_in_executor(worker, release)
        worker.shutdown(wait=False)
        try:
            await asyncio.wait_for(asyncio.shield(closing), CLOSE_TIMEOUT + patience)
        except TimeoutError as error:
            raise CommandError(
                "The dongle did not stop in time; unplug it before using it again"
            ) from error

    async def leave(self, request: Callable[[Dongle], Any]) -> None:
        """Send a request that makes the dongle disappear, then close it."""
        self._expected = object()
        try:
            await self.run(request)
        except DongleLost:
            # Some requests end the connection before they are answered.
            pass
        finally:
            await self.close()

    async def restart(self, usb_only: bool = False) -> None:
        """Restart the firmware, then open the same dongle again.

        usb_only resets the USB port instead. That makes firmware listen again which
        is stuck on a command, and needs no answer from it.
        """
        found = self.found
        if usb_only:
            await self.close()
            await asyncio.to_thread(found.reset)
        else:
            await self.leave(Dongle.RESET)
        if found.simulated:
            await self.open(SIMULATOR)
            return
        await asyncio.sleep(RESTART_DELAY)
        deadline = asyncio.get_running_loop().time() + RESTART_TIMEOUT
        reason = "it did not come back"
        while asyncio.get_running_loop().time() < deadline:
            dongles = await asyncio.to_thread(find_dongles, found.usb_id)
            for item in filter(found.same, dongles):
                try:
                    await self.open(choose(item.target, dongles))
                    return
                except CommandError as error:
                    # The operating system may still be setting it up.
                    reason = str(error)
            await asyncio.sleep(0.5)
        raise CommandError(
            f"The dongle restarted, but: {reason}. Plug it in again, then use dongle "
            "start"
        )
