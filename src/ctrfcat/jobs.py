"""Radio activities that run in the background until they are done or stopped.

RfCat's own loops read the keyboard to find out when to stop. A job works in every
interface instead: it returns to the prompt at once, radio stop ends it, and on the
command line the next command waits for it.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager

from ctui import CommandError, CommandResult

from ctrfcat.formatting import Packet
from ctrfcat.units import format_seconds

# Seconds until something that waits for the dongle notices that it should end.
POLL = 0.2
STOP_TIMEOUT = 10
# Seconds of waiting for a packet that are worth a message.
NOTICEABLE = 1
STOP_KEY = "f8"


class Job:
    """One activity on the radio.

    Subclasses implement work, which returns when it is finished or when stopping
    is set. prepare and finish run before and after it; finish also runs when
    prepare or work failed, so it must check what there is to undo.

    An exclusive job changes the radio for its own purposes, so other commands may
    not use the radio meanwhile. The other jobs leave it as the user sets it, and run
    beside each other when their roles differ: one receives while another transmits.
    """

    title = "Job"
    role = "receive"
    exclusive = True

    def __init__(self, app, count: int | None = None, duration: float | None = None):
        """Keep the limits; count is in units of done, duration in seconds."""
        self.app = app
        self.count = count
        self.duration = duration
        self.done = 0
        self.reason = ""
        self.error: Exception | None = None
        self.stopping = asyncio.Event()
        self.task: asyncio.Future | None = None
        self.started = 0.0

    @property
    def elapsed(self) -> float:
        """Return the seconds since the job started."""
        return asyncio.get_running_loop().time() - self.started

    @property
    def waited(self) -> float:
        """Return the time that passed, but not more than what was asked for."""
        return (
            self.elapsed if self.duration is None else min(self.elapsed, self.duration)
        )

    @property
    def progress(self) -> str:
        """Return a short text for the status bar."""
        if self.count is None:
            return self.title
        return f"{self.title}: {self.done} of {self.count}"

    @property
    def ending(self) -> str:
        """Return how the user can end the job, for the line that announces it."""
        keys = "Ctrl-C" if self.app.pane.stream else f"radio stop or {STOP_KEY.upper()}"
        return f"{keys} ends it."

    def summary(self) -> str:
        """Return what the job achieved, for the line that reports its end."""
        return format_seconds(self.elapsed)

    async def prepare(self) -> None:
        """Set up the radio and announce the job; an error refuses the start."""

    async def work(self) -> None:
        """Do the job."""
        raise NotImplementedError

    async def finish(self) -> None:
        """Put the radio back into its previous state."""

    def sent(self, packet: Packet) -> bool:
        """Show a packet that this session transmitted, and return whether it did."""
        # pylint: disable=unused-argument
        return False

    def expired(self) -> bool:
        """Return whether the job should end, and remember which limit it met."""
        if not self.stopping.is_set():
            if self.count is not None and self.done >= self.count:
                self.stop("count reached")
            elif self.duration is not None and self.elapsed >= self.duration:
                self.stop("time is up")
        return self.stopping.is_set()

    def stop(self, reason: str = "stopped") -> None:
        """Ask the job to end soon; only the first reason counts."""
        self.reason = self.reason or reason
        self.stopping.set()

    async def pause(self, seconds: float) -> None:
        """Wait, but not beyond the end of the job."""
        if self.duration is not None:
            seconds = min(seconds, max(self.duration - self.elapsed, 0))
        try:
            await asyncio.wait_for(self.stopping.wait(), seconds)
        except TimeoutError:
            pass

    async def run(self) -> None:
        """Work until the end, clean up, and report the outcome once."""
        try:
            await self.work()
        except asyncio.CancelledError:
            self.reason = "canceled"
            raise
        except CommandError as error:
            # Stopping a transmission makes it fail, which is not worth reporting.
            if not self.stopping.is_set():
                self._fail(error, str(error))
        except Exception as error:  # pylint: disable=broad-exception-caught
            self._fail(error, f"{type(error).__name__}: {error}")
        finally:
            await self._wind_up()

    def _fail(self, error: Exception, reason: str) -> None:
        """Remember why the job could not continue."""
        self.error = error
        if self.app.connection.connected:
            self.reason = reason
        else:
            # The application reports the details of a lost dongle.
            self.reason = "the dongle was lost"

    async def _wind_up(self) -> None:
        """Undo the job's changes, even while it is being canceled."""
        if not self.error and not self.app.connection.connected:
            # The loss may have stopped the job before the job itself noticed.
            self._fail(CommandError("The dongle was lost"), "")
        try:
            await asyncio.shield(self.finish())
        except CommandError as error:
            if self.app.connection.connected and not self.error:
                self.error = error
                self.reason = f"{self.reason}, but cleaning up failed: {error}"
        finally:
            self.app.jobs.running.remove(self)
            self.app.pane.append(f"{self.title} ended: {self.outcome()}")
            self.app.pane.refresh()

    def outcome(self) -> str:
        """Return the reason for the end together with the summary."""
        return f"{self.reason or 'done'} ({self.summary()})"


class JobRunner:
    """Run jobs that can share the radio, and end them all."""

    def __init__(self, app):
        """Start without a job; stops counts how often stop was called."""
        self.app = app
        self.running: list[Job] = []
        self.stops = 0

    @property
    def progress(self) -> list[str]:
        """Return a short text for each running job."""
        return [job.progress for job in self.running]

    def find(self, kind: type[Job]) -> Job | None:
        """Return the running job of a kind."""
        return next((job for job in self.running if isinstance(job, kind)), None)

    def check(self, alone: bool = False) -> None:
        """Raise when a running job does not allow another use of the radio.

        alone also refuses beside jobs that share the radio.
        """
        for job in self.running:
            if job.exclusive or alone:
                raise CommandError(f"{job.title} is running; use radio stop first")

    def show_sent(self, packet: Packet) -> bool:
        """Offer a transmitted packet to the jobs; return whether one showed it."""
        return any(job.sent(packet) for job in self.running)

    def admit(self, job: Job) -> None:
        """Raise when a running job does not allow this one beside it."""
        twin = any(other.role == job.role for other in self.running)
        self.check(alone=job.exclusive or twin)

    @contextmanager
    def attend(self, title: str, role: str, **limits) -> Iterator[Job]:
        """List work that the calling command does by itself as a job.

        The status bar then shows it, other jobs respect it, and stop ends it. The
        command must check expired often, because stop waits for it to leave.
        """
        job = Job(self.app, **limits)
        job.title, job.role, job.exclusive = title, role, False
        self.admit(job)
        loop = asyncio.get_running_loop()
        job.started, job.task = loop.time(), loop.create_future()
        self.running.append(job)
        self.app.pane.refresh()
        try:
            yield job
        finally:
            self.running.remove(job)
            if not job.task.done():
                job.task.set_result(None)
            self.app.pane.refresh()

    async def start(self, job: Job) -> CommandResult:
        """Start a job; on the command line, also wait until it ends."""
        self.admit(job)
        self.app.connection.require()
        loop = asyncio.get_running_loop()
        self.running.append(job)
        job.started = loop.time()
        try:
            await job.prepare()
        except BaseException:
            try:
                await job.finish()
            finally:
                self.running.remove(job)
            raise
        job.started = loop.time()
        job.task = asyncio.create_task(job.run(), name=job.title)
        self.app.pane.refresh()
        if self.app.pane.stream is not None:
            try:
                await asyncio.shield(job.task)
            except asyncio.CancelledError:
                await self.stop("interrupted")
                raise
            if job.error:
                raise job.error
        return CommandResult.success()

    async def stop(self, reason: str = "stopped") -> list[Job]:
        """End every running job and transmission, and return the jobs."""
        self.stops += 1
        jobs = list(self.running)
        for job in jobs:
            job.stop(reason)
        dongle = self.app.connection.dongle
        patience = 0.0
        if dongle and not dongle.lost:
            left, patience = dongle.abort(), dongle.patience
            if left >= NOTICEABLE:
                self.app.pane.append(
                    f"The packet on the air ends in {format_seconds(left)}. RfCat's "
                    "firmware cannot cut it short"
                )
        if tasks := {job.task for job in jobs if job.task}:
            _, late = await asyncio.wait(tasks, timeout=STOP_TIMEOUT + patience)
            for task in late:
                task.cancel()
            if late:
                await asyncio.wait(late, timeout=STOP_TIMEOUT)
        return jobs
