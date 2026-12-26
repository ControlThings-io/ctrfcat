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

CLOSE_TIMEOUT = 5
# The firmware restarts one second after it acknowledged the request.
RESTART_DELAY = 2
RESTART_TIMEOUT = 12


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

    @property
    def connected(self) -> bool:
        """Return whether commands can reach a dongle."""
        return self.dongle is not None and not self.dongle.lost

    async def open(self, found: Found, safemode: bool = False) -> None:
        """Open a dongle; a failure leaves the connection closed."""
        if self.dongle:
            raise CommandError("A dongle is already started; use dongle stop first")
        loop = asyncio.get_running_loop()
        self._expected = expected = object()

        def report(reason: str) -> None:
            """Tell the application, unless this dongle was let go on purpose."""
            if self._expected is expected:
                self.on_lost(reason)

        def lost(reason: str) -> None:
            """Forward the reader thread's report to the event loop."""
            loop.call_soon_threadsafe(report, reason)

        self._worker = ThreadPoolExecutor(1, thread_name_prefix="rfcat")
        try:
            self.dongle = await self._submit(
                lambda: Dongle(found.open(), safemode=safemode, on_lost=lost)
            )
            if not safemode:
                build = await self._submit(self.dongle.getBuildInfo)
                self.firmware = build.rstrip(b"\0").decode("ascii", "replace")
        except BaseException:
            await self.close()
            raise
        self.found = found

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
        """Release the dongle, even while a command still waits for it."""
        self._expected = object()
        dongle, self.dongle = self.dongle, None
        worker, self._worker = self._worker, None
        self.found, self.firmware = None, ""
        if not worker:
            return
        try:
            if dongle:
                dongle.interrupt()
                loop = asyncio.get_running_loop()
                await asyncio.wait_for(
                    loop.run_in_executor(worker, dongle.close), CLOSE_TIMEOUT
                )
        except TimeoutError as error:
            raise CommandError(
                "The dongle did not stop in time; unplug it before using it again"
            ) from error
        finally:
            worker.shutdown(wait=False)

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

    async def restart(self, request: Callable[[Dongle], Any]) -> None:
        """Restart the firmware with request, then open the same dongle again."""
        found = self.found
        await self.leave(request)
        if found.simulated:
            await self.open(SIMULATOR)
            return
        await asyncio.sleep(RESTART_DELAY)
        deadline = asyncio.get_running_loop().time() + RESTART_TIMEOUT
        reason = "it did not come back"
        while asyncio.get_running_loop().time() < deadline:
            dongles = await asyncio.to_thread(find_dongles, found.usb_id)
            identity = (found.usb_id, found.serial)
            for item in dongles:
                if (item.usb_id, item.serial) != identity:
                    continue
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
