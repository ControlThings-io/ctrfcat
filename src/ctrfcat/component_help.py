"""Overview pages for command groups, as ctmodbus has them for its components."""

from ctui import command
from ctui.commands import _HelpResult

from ctrfcat.core import RadioApp

OVERVIEWS = {
    "dongle": """Dongle — find, start, inspect, and stop the hardware.

dongle discover
dongle start
dongle start sim
dongle status
dongle ping --count 100
dongle reset
dongle stop

Start uses the first dongle unless you name another by index or serial number.
sim is a simulated dongle with a gate remote on 433.92 MHz and a sensor on
915 MHz, for practice without hardware.
Use help dongle for the full generated command reference.""",
    "radio": """Radio — tune, listen, transmit, and explore.

radio set freq 433.92M
radio set power 0xc0
radio listen
radio capture garage-door --duration 30
radio stop
radio xmit de:ad:be:ef --repeat 5
radio discover --syncwords
radio scan --basefreq 902M --inc 200k --count 130
radio specan --centfreq 433.92M
radio lowball 1
radio lowball restore
radio config save garage-door

Settings can change while radio listen or radio capture runs. radio stop also
ends a transmission that is in progress.
Use help radio for the full generated command reference.""",
    "modem": """Modem — match the way a signal carries bits.

modem set modulation ASK_OOK
modem set drate 4.8k
modem set deviatn 20k
modem calculate chanbw
modem set syncword 2DD4
modem set syncmode 15_of_16
modem status

Status and changes point out combinations that cannot work together.
Use help modem for the full generated command reference.""",
    "packet": """Packet — decide where a packet ends and what the radio checks.

packet set flen 60
packet set vlen 255
packet set crc on
packet set datawhitening off
packet set endec manchester
packet status

A fixed length suits unknown signals; variable length trusts the packet's first
byte. endec converts payloads on this computer, not in the radio.
Use help packet for the full generated command reference.""",
    "aes": """AES — let the radio encrypt and decrypt packets.

aes set key 000102030405060708090a0b0c0d0e0f
aes set iv 00000000000000000000000000000000
aes set mode CBC
aes status
aes off

Keys stay out of the command history, saved settings, and captures.
Use help aes for the full generated command reference.""",
    "hop": """Hop — change channels on a fixed schedule.

hop set channels 1,5,9,13
hop set period 100
hop start
hop status
hop set state SYNCHED
hop xmit 0401020304
hop stop

Channels are steps of modem set chanspc above radio set freq. Sending needs a
state that takes part in the network, such as SYNCHED or SYNC_MASTER.
Use help hop for the full generated command reference.""",
    "memory": """Memory — read and write the chip's address space.

memory peek 0xdf00 --bytecount 62
memory poke 0xdf02 40
memory interrupts

Writing to a wrong address can stop the firmware; dongle reset or plugging the
dongle in again recovers it.
Use help memory for the full generated command reference.""",
    "register": """Register — see and set radio registers by name.

register list
register get MDMCFG2
register set PKTLEN 0x3c
register setbits PKTCTRL0 2 1 1

Get explains every bit field. Named settings such as modem set drate are safer,
because they change all registers that belong together.
Use help register for the full generated command reference.""",
    "capture": """Capture — review, compare, and reuse recorded traffic.

capture list
capture show listen-1 --view bits
capture stats listen-1
capture export listen-1 garage.json
capture replay listen-1 --packets 3

radio listen, capture, discover, and scan record what they receive. Packets
from radio xmit and radio recv collect in captures named traffic.
Use help capture for the full generated command reference.""",
    "bits": """Bits — work out an encoding without the radio.

bits show aaaa2dd4
bits decode 66999969 manchester
bits syncwords aaaaaaaa2dd40102
bits checksum 21071000010866a7,21071000020868aa
bits frames e8880000e8880000e888
bits picture 5a5a5a5a --width 16
bits whiten ffffffff

Payloads are hex, text:HELLO, or bits:10110. Tab offers recent packets.
Use help bits for the full generated command reference.""",
}
GROUPS = {
    "radio set": "Change a radio setting.",
    "radio config": "Save, compare, and load complete radio settings.",
    "modem set": "Change a modem setting.",
    "packet set": "Change a packet setting.",
    "aes set": "Set the AES mode, key, or IV.",
    "hop set": "Change the hop list, timing, or state.",
    "radio adjust": "Correct a setting by what the radio measured.",
    "modem calculate": "Let RfCat choose a setting that fits the others.",
}


def _group(name: str, description: str):
    """Return a command that shows a group's overview or generated reference."""
    target = f"@overview:{name}" if name in OVERVIEWS else name

    def show(self):
        """Return a help page for the group."""
        return _HelpResult(output=self.format_ui_help(target), target=target)

    return command(name=name, description=description, record_history=False)(show)


class ComponentHelp(RadioApp):
    """Overview commands for the command groups.

    RfcatApp lists this class last. ctui then registers its commands first, and menus
    show their descriptions instead of the first command's.

    ctui offers popup help through its internal _HelpResult only. That adapter stays
    here, and both the terminal and the browser use format_ui_help.
    """

    dongle_overview = _group("dongle", "Find, start, and inspect the hardware.")
    radio_overview = _group("radio", "Tune, listen, transmit, and explore.")
    modem_overview = _group("modem", "Set modulation, data rate, and sync word.")
    packet_overview = _group("packet", "Set packet length, checks, and encoding.")
    aes_overview = _group("aes", "Encrypt and decrypt packets in the radio.")
    hop_overview = _group("hop", "Change channels on a fixed schedule.")
    memory_overview = _group("memory", "Read and write chip memory.")
    register_overview = _group("register", "Read and write radio registers.")
    capture_overview = _group("capture", "Review and reuse recorded traffic.")
    bits_overview = _group("bits", "Decode payloads without the radio.")
    radio_set_group = _group("radio set", GROUPS["radio set"])
    radio_config_group = _group("radio config", GROUPS["radio config"])
    modem_set_group = _group("modem set", GROUPS["modem set"])
    packet_set_group = _group("packet set", GROUPS["packet set"])
    aes_set_group = _group("aes set", GROUPS["aes set"])
    hop_set_group = _group("hop set", GROUPS["hop set"])
    radio_adjust_group = _group("radio adjust", GROUPS["radio adjust"])
    modem_calculate_group = _group("modem calculate", GROUPS["modem calculate"])

    def format_ui_help(self, target=None):
        """Return an overview for its marker, or ctui's generated help."""
        if target and target.startswith("@overview:"):
            return OVERVIEWS[target.removeprefix("@overview:")]
        return super().format_ui_help(target)
