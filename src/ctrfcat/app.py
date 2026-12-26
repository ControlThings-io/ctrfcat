"""Assemble the command groups into one application."""

from importlib.metadata import version

from ctrfcat.aes_commands import AesCommands
from ctrfcat.bits_commands import BitsCommands
from ctrfcat.capture_commands import CaptureCommands
from ctrfcat.component_help import ComponentHelp
from ctrfcat.config_commands import ConfigCommands
from ctrfcat.dongle_commands import DongleCommands
from ctrfcat.explore_commands import ExploreCommands
from ctrfcat.hop_commands import HopCommands
from ctrfcat.jobs import STOP_KEY
from ctrfcat.memory_commands import MemoryCommands
from ctrfcat.modem_commands import ModemCommands
from ctrfcat.packet_commands import PacketCommands
from ctrfcat.radio_commands import RadioCommands
from ctrfcat.rfcat_map import RfcatMapCommands
from ctrfcat.traffic_commands import TrafficCommands


class RfcatApp(  # pylint: disable=too-many-ancestors
    DongleCommands,
    RadioCommands,
    TrafficCommands,
    ExploreCommands,
    ConfigCommands,
    ModemCommands,
    PacketCommands,
    AesCommands,
    HopCommands,
    MemoryCommands,
    CaptureCommands,
    BitsCommands,
    RfcatMapCommands,
    ComponentHelp,
):
    """ControlThings RFCat, a ctui application for sub-GHz research with RfCat."""

    name = "ctrfcat"
    version = version("ctrfcat")
    description = "ControlThings RFCat: explore proprietary radio protocols with RfCat"
    prompt = "ctrfcat> "
    app_id = "io.controlthings.ctrfcat"

    def __init__(self, **kwargs):
        """Create the application, and make stopping possible with one key."""
        super().__init__(**kwargs)
        self.add_shortcut(
            STOP_KEY,
            handler=self.stop_by_key,
            description="Stop the running job or transmission",
        )

    async def stop_by_key(self) -> None:
        """Run radio stop without touching the input line."""
        await self.radio_stop()
        self.pane.flush()
