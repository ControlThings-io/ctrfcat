"""Commands that search for signals: discover, scan, and spectrum."""

from ctui import Argument, command

from ctrfcat.core import RadioApp, complete_payloads
from ctrfcat.options import DATA_RATES, FREQUENCIES, SPACINGS, LowballLevel
from ctrfcat.payloads import Payload
from ctrfcat.receiving import Criteria, DiscoverJob, RegExp, ScanJob
from ctrfcat.spectrum import SpectrumJob
from ctrfcat.suggestions import measured
from ctrfcat.traffic_commands import DURATION
from ctrfcat.units import (
    Baud,
    BlockLength,
    Count,
    Frequency,
    Hertz,
    Integer,
    Seconds,
    SyncWord,
    format_baud,
    format_frequency,
    format_hertz,
    format_seconds,
)

LOWBALL = LowballLevel.argument("How little a signal must fulfill", ("--lowball",))
DWELLS = (
    ("0", "Measure each level once, without waiting for packets"),
    ("0.1", "Quick pass over transmitters that never pause"),
    ("2", "RfCat's default"),
    ("10", "For devices that transmit every few seconds"),
)


class Steps(Integer):
    """The number of frequencies in one pass of a scan."""

    label = "count"
    minimum, maximum = 1, 10_000


class Channels(Integer):
    """The number of frequencies in one spectrum sweep."""

    label = "count"
    minimum, maximum = 2, 255


class Sensitivity(Integer):
    """How far before the end of a preamble a sync word may start."""

    label = "sensitivity"
    minimum, maximum = 1, 8


def _frequency(help: str, flag: str) -> Argument:
    """Return an optional frequency argument."""
    # pylint: disable=redefined-builtin
    completer = measured(Frequency, format_frequency, FREQUENCIES)
    return Argument(help, completer=completer, flags=(flag,))


class ExploreCommands(RadioApp):
    """Searching for signals in the radio command group."""

    @command(
        name="radio discover",
        arguments={
            "lowball": LOWBALL,
            "length": Argument("Bytes per received block", flags=("--length",)),
            "syncwords": Argument(
                "Find possible sync words after preambles", flags=("--syncwords",)
            ),
            "sensitivity": Argument(
                "Candidates per preamble, in steps of two; goes with --syncwords",
                flags=("--sensitivity",),
            ),
            "minpreamble": Argument(
                "Preamble bytes required; goes with --syncwords",
                flags=("--minpreamble",),
            ),
            "match": Argument(
                "Known sync words to look for, such as D391,2DD4", flags=("--match",)
            ),
            "search": Argument(
                "Bytes to look for at any bit position",
                completer=complete_payloads,
                flags=("--search",),
            ),
            "regexp": Argument(
                "Expression to look for, quoted, such as '\\x7e.{4}\\x7e'",
                flags=("--regexp",),
            ),
            "count": Argument("Stop after this many shown packets", flags=("--count",)),
            "duration": DURATION,
        },
    )
    async def radio_discover(
        self,
        lowball: LowballLevel = LowballLevel("1"),
        length: BlockLength = BlockLength(30),
        syncwords: bool = False,
        sensitivity: Sensitivity = Sensitivity(4),
        minpreamble: Count = Count(2),
        match: list[SyncWord] | None = None,
        search: Payload | None = None,
        regexp: RegExp | None = None,
        count: Count | None = None,
        duration: Seconds | None = None,
    ):
        """Receive without filters, and look for structure in unknown signals.

        Set frequency, modulation, and data rate first. With any of --syncwords,
        --match, --search, or --regexp, only packets with a hit are shown. The radio
        settings return at the end.
        """
        criteria = Criteria(
            syncwords,
            sensitivity,
            minpreamble,
            tuple(match or ()),
            search or b"",
            regexp,
        )
        job = DiscoverJob(
            self,
            level=lowball,
            length=length,
            criteria=criteria,
            count=count,
            duration=duration,
        )
        return await self.jobs.start(job)

    @command(
        name="radio scan",
        arguments={
            "basefreq": _frequency("First frequency", "--basefreq"),
            "inc": Argument(
                "Distance between frequencies",
                completer=measured(Hertz, format_hertz, SPACINGS),
                flags=("--inc",),
            ),
            "count": Argument("Number of frequencies", flags=("--count",)),
            "delaysec": Argument(
                "Seconds on each frequency",
                completer=measured(Seconds, format_seconds, DWELLS),
                flags=("--delaysec",),
            ),
            "drate": Argument(
                "Data rate to assume",
                completer=measured(Baud, format_baud, DATA_RATES),
                flags=("--drate",),
            ),
            "lowball": LOWBALL,
            "passes": Argument(
                "Stop after going through all frequencies this often",
                flags=("--passes",),
            ),
        },
    )
    async def radio_scan(
        self,
        basefreq: Frequency = Frequency(902e6),
        inc: Hertz = Hertz(250e3),
        count: Steps = Steps(104),
        delaysec: Seconds = Seconds(2),
        drate: Baud = Baud(38400),
        lowball: LowballLevel = LowballLevel("1"),
        passes: Count | None = None,
    ):
        """Listen on one frequency after the other, and rank them by activity.

        This finds slow transmitters that a spectrum sweep misses, because it stays
        on each frequency. The radio settings return at the end.
        """
        job = ScanJob(
            self,
            freqs=[basefreq + index * inc for index in range(count)],
            dwell=delaysec,
            drate=drate,
            level=lowball,
            count=passes,
        )
        return await self.jobs.start(job)

    @command(
        name="radio specan",
        arguments={
            "centfreq": _frequency(
                "Frequency in the middle; the current one if omitted", "--centfreq"
            ),
            "inc": Argument(
                "Distance between measurements",
                completer=measured(Hertz, format_hertz, SPACINGS),
                flags=("--inc",),
            ),
            "count": Argument(
                "Number of frequencies, 2 to 255; more take longer", flags=("--count",)
            ),
            "duration": DURATION,
        },
    )
    async def radio_specan(
        self,
        centfreq: Frequency | None = None,
        inc: Hertz = Hertz(250e3),
        count: Channels = Channels(104),
        duration: Seconds | None = None,
    ):
        """Draw a live spectrum around a frequency.

        A sweep looks at each frequency for about two milliseconds, so short
        transmissions only appear after a while. The highest levels stay visible.
        The radio settings return at the end.
        """
        radio = self.connection.require().settings
        job = SpectrumJob(
            self,
            center=centfreq or (radio.carrier if radio else 915e6),
            step=inc,
            channels=count,
            duration=duration,
        )
        return await self.jobs.start(job)
