# Project decisions

Recorded 2026-12-26 with the first version. **Owner** marks what the project's owner
asked for. **Chosen** marks what was decided while building, with full control handed
over but without asking; the owner hasn't confirmed those points, and they can change.
Read the entries that matter for a task, using their headings.

## D01 — Commands follow component, action, and value

Owner.

Commands look like `radio set freq 433920000` and `modem set modulation ASK_OOK`, in
the style of ctmodbus. A parameter that an RfCat method requires is positional, in the
same order. An optional parameter is a named flag, and keeps RfCat's name even where
another would read better (`--maxnum`, `--delaysec`).

The value that a command sets is positional even where RfCat has a default for it, as
in the owner's examples `dongle start 0` and `radio lowball 1`. `OPTIONAL_VALUES` in
`tests/test_syntax.py` lists all of them, and a test refuses others.

Chosen: names that RfCat abbreviates stay abbreviated (`drate`, `deviatn`, `chanspc`,
`flen`), so its documentation and ctrfcat's commands use the same words.

## D02 — The name is ctrfcat

Owner.

Lowercase `ctrfcat` everywhere, for the command, the package, and in prose. It stands
for "ControlThings RFCat", which is the title in documents.

## D03 — Transmitting starts at once

Owner: transmit commands act immediately, without asking.

Chosen: only what never ends by itself asks first. That is `radio xmit` and
`capture replay` with `--repeat 65535`, `radio testtx` without `--count`, and the
continuous carrier of `radio set mode tx` and `radio strobe`. Bootloader mode and
deleting captures or saved settings ask too. Each of these takes `--confirm`, so
scripts work. `radio stop` and F8 end every transmission, including a carrier. A single
packet that is on the air ends by itself first (D07), which takes noticeable time only at
low data rates.

ctrfcat offers RfCat's radio modes as they are, and adds no function whose purpose is
to disturb other radio traffic.

## D04 — Every dongle that RfCat supports, also future ones

Owner: a YARD Stick One is the expected device, and ctrfcat supports whatever RfCat
supports, including dongles that don't exist yet.

Chosen: the installed rflib decides what is a dongle. `discovery.recognized` runs a
copy of rflib's search function in which a dongle in bootloader mode doesn't end
Python (L04). `--usb-id` accepts a dongle that rflib doesn't know. Ranges, rounding,
and power levels follow the chip and crystal that the firmware reports. Power values
for 2.4 GHz come from TI's datasheet, since RfCat's are wrong there (L29).

Dongles are numbered by USB port and recognized by it after a reset. Their USB address
changes with every restart, and dongles with the same firmware build share a serial
number (F22), so a serial number is offered only when it is unique.

## D05 — rflib from PyPI, behind our own USB transport

Chosen.

ctrfcat depends on `rfcat>=2.0.1,<4`. 2.0.1 is the latest release on PyPI, and the test
suite also passes with the unreleased 3.0.1, apart from the tests that show defects
which 3.0.1 has fixed.

`Dongle` in `dongle.py` inherits rflib's classes, so all radio methods are RfCat's own.
It replaces the USB layer: rflib retries forever when no dongle is there, exits, prints,
and can't be closed (L01 to L05). Every other defect that matters is worked around in
an override of the method concerned. [RFCAT_ISSUES.md](RFCAT_ISSUES.md) describes them
one by one, and `tests/test_rfcat_issues.py` shows that each still exists. A test that
fails there after an update means that a workaround may go.

Owner: the issues are documented so that a fork or a report to the RfCat project stays
possible. Nothing has been reported upstream.

## D06 — One worker thread, and jobs in the background

Chosen.

rflib blocks, so `connection.py` runs its calls one after another in a worker thread,
and a second thread waits for packets. RfCat's endless loops, which end with a key
press, became jobs (`jobs.py`). A job returns to the prompt at once and ends by itself,
with `radio stop`, or with F8. On the command line, the next command waits for it.

Discover, scan, and spectrum change the radio for their own purposes, so they run
alone. One listening and one transmitting job can run together, and settings can change
meanwhile, because this is how one tunes in to a signal. Commands that can take long,
such as `radio recv` with a long timeout, count as jobs too, so F8 ends them. Stopping
also drops packets that wait for their turn; nothing is sent after `radio stop`.

## D07 — No command while a packet is on the air

Chosen, for safety. Keep this when changing `dongle.py` or `connection.py`.

The firmware restarts a packet, nested, when a bulk command arrives while it transmits
(F03), and waits forever for some radio states (F04). ctrfcat therefore waits for the
end of each packet before it sends another command, for as long as the packet needs at
its data rate. `Dongle.send` enforces that for every command, also after a timeout, for
`dongle send`, and when the dongle is closed. Transmitting is refused while the
continuous carrier is on.

An earlier version stopped a packet with a control request on endpoint 0. Real firmware
ignores that request (F23), and the command that followed then crashed it. So a packet
of up to 255 bytes, which lasts two seconds at 1200 baud, is never cut short; `radio
stop` says how long it takes. The firmware accepts commands between the pieces of a
longer frame, so those do end early.

Loading an AES key or IV after CFB, OFB, or CTR is refused, because it hangs the
firmware until the dongle is plugged in again (F25).

While a dongle hops and sends, commands can stop it from answering (F20). ctrfcat keeps
them few, and ends hopping when it releases the dongle.

After each long frame, and at the start, ctrfcat corrects one of the firmware's variables
in memory. Otherwise every following packet can have wrong content (F30). It writes only
if exactly one place looks right. During a long frame, it reads each piece back and
corrects it, because the firmware mixes some up (F32). If that comes too late, the frame
ends with an error rather than with wrong content.

## D08 — Exact values, and advice instead of refusal

Chosen.

Values are shown as the radio uses them, after rounding, and a difference is pointed out
only above one percent. Values that the chip can't represent are refused with the
possible range. Combinations that can't work, and frequencies outside TI's
specification, are allowed with a note, since research sometimes needs them. A note
appears when it is new or concerns the changed setting; `radio status` shows all.

## D09 — Suggestions explain themselves and never replace input

Owner: every argument with a finite list of options is suggested with a short
description, and every suggestion means something.

Chosen: open values are suggested too: connected dongles, common frequencies and data
rates, recent payloads, sync words from `radio discover`, saved names. Typing `433.9` shows
how it is read. ctui completes a unique beginning when a command is submitted;
`Suggestions` in `suggestions.py` prevents that for open values, so that a short
payload can't turn into a longer one that starts the same way.

## D10 — Everything received or sent is recorded

Chosen.

Packets go to the project at once, as ctui records grouped in named captures, because a
signal may not come back. Captures keep the bytes from the air, the settings, and what
changed during the capture. Projects can't be changed while a job runs, so a capture
never ends up in the wrong one. A failed write is reported and doesn't stop the radio.

The firmware doesn't deliver signal strength for a packet (F16). `--rssi` therefore
measures the channel just after it, and says so.

## D11 — Saved settings hold the whole configuration

Chosen.

`radio config save` stores every setting by name, the encoder, the amplifier, and the
raw registers, since some of those have no setting of their own. It replaces an
existing name. On a dongle with another crystal, where registers would mean other
values, loading uses the named settings only. Templates for common bands name just a
few settings and leave the others alone. `last` is written when a dongle is stopped or
lost. `capture replay --tune` keeps the output power, so that a replay is never louder
than expected.

## D12 — Popups for reports, one stream for everything else

Chosen, after ctmodbus.

Lists and status reports open as popups. Changed settings, packets, and analysis are
appended to the main output, because they belong to the course of the work. The CLI
prints plain text as it arrives. It ends with status 2 when a dongle gets lost, so
scripts notice.

A short greeting names the first commands, in place of an empty window.

## D13 — The spectrum is drawn in the terminal

Chosen.

RfCat's spectrum analyzer is a Qt window, which can't be installed next to rfcat 2.0.1
on Python 3.11 or later. `radio specan` draws the sweep, the highest levels, and a
short history with text, so it works over SSH and in the web UI. Without
`--centfreq`, it uses the current frequency.

## D14 — A simulated dongle is part of the product

Chosen.

`dongle start sim` imitates the firmware at the USB level, including the defects that
ctrfcat has to avoid, with a gate remote and a sensor on the air. When a real dongle
behaves differently, the simulator is corrected first, so that the tests catch it. It serves tests,
practice, and trying out scripts. rflib's code runs unchanged against it. It doesn't
prove anything about a real radio. `tests/hardware_test.py` runs with two dongles, and
[HARDWARE_CHECKLIST.md](HARDWARE_CHECKLIST.md) holds the rest.

## D15 — The computer repeats packets

Chosen.

The firmware ignores the repeat count (F01). ctrfcat sends repeated fixed-length data
as one long frame, which gives the uninterrupted repetition that RfCat's documentation
promises, and separate packets when `--gap` is given or the length is variable. The
result says how it was sent.

## D16 — Encodings belong to the display

Chosen.

`packet set endec` replaces RfCat's `setEnDeCoder` with a list of named encodings. The
computer applies them, they stay active when the dongle changes, and they work without
one. Captures keep the bytes from the air, so another encoding can be tried later.

The `bits` commands are written fresh instead of calling `rflib.bits`, which prints,
drops bytes, or never returns for some data (L38 to L42). Pulse-width encoding uses
three symbols per bit, as most OOK remotes do. `bits frames` and the frames in
`capture stats` have no counterpart in RfCat.

## D17 — Limits of hopping and AES

Chosen, because of firmware defects.

`hop sync` listens on one channel and joins there. It doesn't use the firmware's own
search, which can hang the dongle, and offers no cell ID, which the firmware ignores
(F12). `hop xmit` needs a fixed packet length (F11).

Hopping in step needs four values that the firmware can't be asked to change: the
length of a round, the position in it, its queue, and the timer (F08, F10, F28). `hopping.py`
writes them into the chip's memory. The address depends on the build, so it is searched
for, and nothing is written unless exactly one place matches. Without that, two dongles
heard each other no more often than by chance.

AES keys never reach the command history, saved settings, or captures. After a stream
mode, only `dongle reset` allows another key or IV (F25).

## D18 — What is left out

Chosen.

`rfcat` names the command for each of RfCat's methods, and gives the reason for the 18
that have none: empty placeholders, commands that the firmware ignores or that are
malformed (`pokeReg`, `ep0Poke`, `ep0Reset`, `setMACdata`, `RFtestLong`), internals of the USB layer, and the
socket redirection. `dongle address` replaces `ep0GetAddr`, which returns flash memory
(F21). `LEFT_OUT` in `rfcat_map.py` is the list, and a test compares it with rflib.

## D19 — Packaging and releases

Chosen, after ctmodbus and ctserial.

Python 3.11 or newer, `ctui==1.0.0`, `uv_build`, and a checked-in lockfile. The license
is GPL-3.0-or-later like that of the other tools; rflib's BSD license allows it. The
first version is 0.1.0. A version tag publishes to
PyPI through the workflow, after the [release checklist](../RELEASE_CHECKLIST.md).

`libusb-package` is a dependency on Windows and macOS, which have no libusb of their
own. A libusb 1.0 that is already installed is used first. pyusb alone would also take
libusb 0.1, which other tools install on Windows and which doesn't find the dongles.

## D20 — Division of the documents

Chosen, after ctmodbus.

README is for users, [RFCAT_ISSUES.md](RFCAT_ISSUES.md) for RfCat's defects,
[STATUS.md](STATUS.md) for current work and open checks, this file for reasons,
CHANGELOG for released changes, and docstrings for how the code works. A test runs
every example in the README and checks links between the documents.
