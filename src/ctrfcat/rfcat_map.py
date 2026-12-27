"""Where each method of RfCat's interactive d object went.

The rfcat command answers this for users who know RfCat, and a test compares the
table with rflib, so a method that a new version adds cannot go unnoticed.
"""

from difflib import get_close_matches

from ctui import Argument, CommandError, CompletionItem, command
from tabulate import tabulate

from ctrfcat.core import RadioApp
from ctrfcat.suggestions import Suggestions

COMMANDS = {
    # Radio
    "setFreq": "radio set freq",
    "getFreq": "radio get freq",
    "getFreqEst": "radio get freqest",
    "adjustFreqOffset": "radio adjust fsoffset",
    "setFsIF": "radio set fsif",
    "getFsIF": "radio get fsif",
    "setFsOffset": "radio set fsoffset",
    "getFsOffset": "radio get fsoffset",
    "setChannel": "radio set channel",
    "getChannel": "radio get channel",
    "setPower": "radio set power",
    "setMaxPower": "radio set maxpower",
    "setAmpMode": "radio set ampmode",
    "getAmpMode": "radio get ampmode",
    "setEnableCCA": "radio set cca",
    "setRfMode": "radio set mode",
    "setModeRX": "radio set mode rx",
    "setModeTX": "radio set mode tx",
    "setModeIDLE": "radio set mode idle",
    "strobeModeRX": "radio strobe rx",
    "strobeModeTX": "radio strobe tx",
    "strobeModeIDLE": "radio strobe idle",
    "strobeModeFSTXON": "radio strobe fstxon",
    "strobeModeCAL": "radio strobe cal",
    "strobeModeReturn": "radio strobe return",
    "getMARCSTATE": "radio get state",
    "getRSSI": "radio get rssi",
    "getLQI": "radio get lqi",
    "getRadioConfig": "radio config raw",
    "setRadioConfig": "radio config raw",
    "lowball": "radio lowball",
    "lowballRestore": "radio lowball restore",
    "setup900MHz": "radio preset 900mhz",
    "setup900MHzHopTrans": "radio preset 900mhz-hoptrans",
    "setup900MHzContTrans": "radio preset 900mhz-conttrans",
    "setup_rfstudio_902PktTx": "radio preset rfstudio-902pkttx",
    "setup24330MHz": "radio preset 24330mhz",
    # Modem
    "setMdmModulation": "modem set modulation",
    "getMdmModulation": "modem get modulation",
    "setMdmDRate": "modem set drate",
    "getMdmDRate": "modem get drate",
    "setMdmDeviatn": "modem set deviatn",
    "getMdmDeviatn": "modem get deviatn",
    "setMdmChanBW": "modem set chanbw",
    "getMdmChanBW": "modem get chanbw",
    "setMdmChanSpc": "modem set chanspc",
    "getMdmChanSpc": "modem get chanspc",
    "setMdmSyncWord": "modem set syncword",
    "getMdmSyncWord": "modem get syncword",
    "setMdmSyncMode": "modem set syncmode",
    "getMdmSyncMode": "modem get syncmode",
    "setMdmNumPreamble": "modem set numpreamble",
    "getMdmNumPreamble": "modem get numpreamble",
    "setEnableMdmManchester": "modem set manchester",
    "getEnableMdmManchester": "modem get manchester",
    "setEnableMdmFEC": "modem set fec",
    "getEnableMdmFEC": "modem get fec",
    "setEnableMdmDCFilter": "modem set dcfilter",
    "getEnableMdmDCFilter": "modem get dcfilter",
    "setBSLimit": "modem set bslimit",
    "getBSLimit": "modem get bslimit",
    "calculateMdmDeviatn": "modem calculate deviatn",
    "calculatePktChanBW": "modem calculate chanbw",
    # Packet
    "makePktFLEN": "packet set flen",
    "makePktVLEN": "packet set vlen",
    "getPktLEN": "packet get len",
    "setPktPQT": "packet set pqt",
    "getPktPQT": "packet get pqt",
    "setPktAddr": "packet set addr",
    "getPktAddr": "packet get addr",
    "setEnablePktCRC": "packet set crc",
    "getEnablePktCRC": "packet get crc",
    "setEnablePktDataWhitening": "packet set datawhitening",
    "getEnablePktDataWhitening": "packet get datawhitening",
    "setEnablePktAppendStatus": "packet set appendstatus",
    "getEnablePktAppendStatus": "packet get appendstatus",
    "setEnDeCoder": "packet set endec",
    # Traffic
    "RFxmit": "radio xmit",
    "RFxmitLong": "radio xmit",
    "RFrecv": "radio recv",
    "RFdump": "radio dump",
    "RFlisten": "radio listen",
    "RFcapture": "radio capture",
    "testTX": "radio testtx",
    "discover": "radio discover",
    "scan": "radio scan",
    "specan": "radio specan",
    # AES
    "setAESmode": "aes set mode",
    "getAESmode": "aes status",
    "setAESkey": "aes set key",
    "setAESiv": "aes set iv",
    # Hopping
    "FHSSxmit": "hop xmit",
    "changeChannel": "hop change",
    "getChannels": "hop get channels",
    "setChannels": "hop set channels",
    "nextChannel": "hop next",
    "startHopping": "hop start",
    "stopHopping": "hop stop",
    "setMACperiod": "hop set period",
    "getMACdata": "hop status",
    "setMACthreshold": "hop set threshold",
    "getMACthreshold": "hop get threshold",
    "setFHSSstate": "hop set state",
    "getFHSSstate": "hop get state",
    "mac_SyncCell": "hop sync",
    # Dongle
    "ping": "dongle ping",
    "ep0Ping": "dongle ping --ep0",
    "RESET": "dongle reset",
    "bootloader": "dongle bootloader",
    "setLedMode": "dongle led",
    "getDebugCodes": "dongle codes",
    "clearDebugCodes": "dongle codes clear",
    "getBuildInfo": "dongle status",
    "getCompilerInfo": "dongle status",
    "getDeviceSerialNumber": "dongle status",
    "getPartNum": "dongle status",
    "debug": "dongle log",
    "send": "dongle send",
    "recv": "dongle recv",
    "recvAll": "dongle recv --all",
    # Memory
    "peek": "memory peek",
    "poke": "memory poke",
    "poke8": "memory poke8",
    "poke16": "memory poke16",
    "ep0Peek": "memory peek --ep0",
    "ep0GetAddr": "dongle address",
    "getInterruptRegisters": "memory interrupts",
    "setRFRegister": "register set",
    "setRFbits": "register setbits",
    # Reports
    "printRadioConfig": "radio status",
    "reprRadioConfig": "radio status",
    "reprFreqConfig": "radio status",
    "printRadioState": "radio get state",
    "reprRadioState": "radio get state",
    "reprModemConfig": "modem status",
    "reprMdmModulation": "modem get modulation",
    "reprPacketConfig": "packet status",
    "reprAESMode": "aes status",
    "reprMACdata": "hop status",
    "reprHardwareConfig": "dongle status",
    "reprSoftwareConfig": "dongle status",
    "reprClientState": "dongle status",
    "printClientState": "dongle status",
    "reprDebugCodes": "dongle codes",
    "reprRadioTestSignalConfig": "register list",
}
LEFT_OUT = {
    "calculateFsIF": "does nothing in rflib",
    "calculateFsOffset": "does nothing in rflib",
    "pokeReg": "current firmware ignores it; use register set or memory poke",
    "ep0Poke": "no firmware carries it out; use memory poke",
    "ep0Reset": "no firmware carries it out; use dongle reset, with --usb if stuck",
    "setMACdata": "broken in the firmware; the other hop set commands work",
    "RFtestLong": "sends a malformed command; radio xmit sends long frames",
    "rf_configure": "only calls setRFparameters, which rflib does not define fully",
    "setRFparameters": "an empty placeholder in rflib",
    "rf_redirection": "connects sockets and files, which has no use in this interface",
    "checkRepr": "a helper for comparing two values in Python",
    "setup": "internal: dongle start opens the dongle",
    "resetup": "internal: dongle start opens the dongle",
    "finish_setup": "internal: dongle start opens the dongle",
    "cleanup": "internal: dongle stop releases the dongle",
    "run_ctrl": "internal: rflib's reconnection thread",
    "runEP5_recv": "internal: rflib's receive thread",
    "runEP5_send": "internal: rflib's send thread",
}


def _suggest_methods(_context) -> list[CompletionItem]:
    """Suggest every RfCat method with the command that replaces it."""
    return [
        CompletionItem(name, text)
        for name, text in sorted((COMMANDS | LEFT_OUT).items())
    ]


class RfcatMapCommands(RadioApp):
    """The rfcat command."""

    @command(
        name="rfcat",
        result_title="RfCat methods",
        record_history=False,
        arguments={
            "method": Argument(
                "RfCat method such as setMdmDRate; lists all if omitted",
                completer=Suggestions(_suggest_methods),
            )
        },
    )
    def rfcat(self, method: str = ""):
        """Find the command for a method of RfCat's d object."""
        if not method:
            rows = sorted(COMMANDS.items(), key=lambda item: item[0].lower())
            left_out = sorted(LEFT_OUT.items(), key=lambda item: item[0].lower())
            return "\n\n".join(
                [
                    tabulate(rows, headers=("RfCat", "ctrfcat"), disable_numparse=True),
                    tabulate(
                        left_out,
                        headers=("Not available", "Reason"),
                        disable_numparse=True,
                    ),
                ]
            )
        name = method.removeprefix("d.").partition("(")[0]
        known = {item.lower(): item for item in COMMANDS | LEFT_OUT}
        found = known.get(name.lower())
        if not found:
            close = get_close_matches(name.lower(), known, 3)
            hint = ", ".join(known[item] for item in close)
            raise CommandError(
                f"RfCat has no method {name}"
                + (f"; did you mean {hint}?" if hint else "")
            )
        if found in LEFT_OUT:
            return f"d.{found} is not available: {LEFT_OUT[found]}."
        text = COMMANDS[found]
        return f"d.{found}: {text}\n\n{self.format_help(self.command_name(text))}"

    def command_name(self, text: str) -> str:
        """Return the registered command that text begins with."""
        words = text.split()
        while " ".join(words) not in self.commands.commands:
            words.pop()
        return " ".join(words)
