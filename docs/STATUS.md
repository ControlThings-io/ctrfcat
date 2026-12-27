# Project status

Last reconciled: 2026-12-26, with the first pull request.

## Current state

- ctrfcat 0.1.0 is complete as a first version: every method of RfCat's `d` object has a
  command or a reason for leaving it out, in the terminal UI, web UI, and CLI.
- It isn't published. PyPI and the `pypi` environment on GitHub aren't set up.
- `docs/RFCAT_ISSUES.md` describes 43 defects in RfCat's library and 32 in its
  firmware. Nothing has been reported upstream; that decision is the owner's.

## Validation

| What | Result |
| --- | --- |
| Unit and interface tests in CI at `bd88c3b`: Linux x86-64 and ARM64, Windows, and macOS, each with Python 3.11 to 3.14 and rfcat 2.0.1 | pass |
| The same on Linux x86-64 with RfCat's unreleased 3.0.1 (`0618051`) | pass, except the tests for the defects that it has fixed |
| pyusb itself on a simulated USB bus: search, start, transfers, reset, unplugging | pass |
| black, isort, pylint | pass |
| Wheel and sdist, each installed alone and smoke-tested | pass |
| Terminal UI in tmux, web UI in Chromium, with the simulated dongle | used by hand |
| A libusb 1.0 of the operating system on Windows and macOS | not tried; the one that ctrfcat installs works on both |
| Two YARD Stick Ones with firmware `r0606` on Linux, macOS, and Windows, see below | pass |

## Hardware

`tests/hardware_test.py` passed 28 times in a row on 433.92 MHz, three of them with
`--reset`. Both dongles ran in one process. It covers packets of 1 to 512 bytes,
modulations and formats, repeats, stopping, carrier and power, clear-channel checks,
frequency offset, OOK without a sync word, spectrum, scan, discover, AES in CBC mode,
hopping, and resets. More was checked by hand: frames of 2000 bytes, captures and replay,
saved settings, registers and memory, AES against OpenSSL, and rflib on its own before
and after ctrfcat.

Dongles were pulled out while they listened, while they transmitted without end, and
during `ctrfcat -c 'radio listen'`. Each time ctrfcat said so at once, kept the capture,
and ended the job, or the run with exit code 2. The other dongle went on, and the pulled
one worked again after plugging it in, `dongle start`, and `radio config load last`. For
an instant, `dongle discover` can still list a dongle that was just pulled out.

A later run on Linux passed 7 of 8 times; once, an OOK packet got lost, and none of 4300
that followed. While repeating single tests, a frame of 512 bytes arrived with wrong
content: the firmware mixes up pieces of long frames (F32). Since ctrfcat corrects them,
744 of 744 such frames arrived intact, and the suite passed 7 of 7 times, three with
`--reset`. That correction was not tried on macOS and Windows.

A Mac Studio with macOS 15.8 needed neither a driver nor a libusb. The unit tests passed
there, and `tests/hardware_test.py` passed 8 of 9 times at 868 and 915 MHz, four of them
with `--reset`; once, a packet got lost. After that, 2000 of 2000 packets with the same
settings arrived. Around 433 MHz the Mac's surroundings were noisy, at about −90 dBm
without a transmitter. There the tests for a free channel and for an OOK remote failed
most of the time. Pulling out dongles worked as on Linux.

A laptop with Windows 11 needed no driver either, because the firmware asks for WinUSB.
The suite passed 6 of 8 times at 868 and 915 MHz, where other signals disturbed it, and
3 of 3 times at 433.92 MHz after `capture stats` learned to find a remote's frames among
noise. The Mac has not run it since. Resets and pulling out dongles worked as on Linux.

ctrfcat was killed 54 times on the three systems while packets arrived, and the dongle
answered each time afterwards. Before it read what was left first, the dongle hung (F31).

While two dongles hopped with 300 ms per channel, 14431 of 14440 packets arrived in three
runs of up to nine minutes, and none of them locked up a dongle.

What remains to know:

- **Firmware can still hang while it hops (F20).** It did when scripts asked a master for
  its state thousands of times. Single commands such as `hop status` did no harm so far.
- **Dongles that hop may drift apart.** Nine minutes were no problem; longer was not tried.
  `hop sync` on one and `hop set state SYNCINGMASTER` on the other join them again.
- **Fast data rates need more than `modem set drate`.** At 200000 and 250000 baud nearly
  nothing arrived until the registers for the intermediate frequency, the gain control,
  and the synthesizer had the values that TI recommends. Which of them matter is open.
- **Noise can start a packet** every few minutes with `modem set syncmode 30_of_32`, and a
  real packet that arrives then is lost. `packet set pqt 2` prevents most of it.

## Open

1. **Hopping for longer.** Measure when two dongles fall out of step.
2. **What only a person can check.** [HARDWARE_CHECKLIST.md](HARDWARE_CHECKLIST.md) lists
   it: other devices and an SDR.
3. **Firmware findings.** The overview in [RFCAT_ISSUES.md](RFCAT_ISSUES.md) says which
   ones the dongles have shown. The others come from reading the source.
4. **Decisions to confirm.** Entries marked *Chosen* in [DECISIONS.md](DECISIONS.md) were
   made without asking the owner.
5. **Release.** Follow the [release checklist](../RELEASE_CHECKLIST.md).

## Ideas, not planned

- A fork of RfCat, or reports to its project, starting with the fixes that need no new
  firmware. `RFCAT_ISSUES.md` suggests an order.
- Signal strength per packet, which needs new firmware (F16).
- Import of Flipper Zero and rtl_433 recordings, and export to Universal Radio Hacker.
