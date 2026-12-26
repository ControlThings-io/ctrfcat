# Project status

Last reconciled: 2026-12-26, with the first pull request.

## Current state

- ctrfcat 0.1.0 is complete as a first version: every method of RfCat's `d` object has a
  command or a reason for leaving it out, in the terminal UI, web UI, and CLI.
- It isn't published. PyPI and the `pypi` environment on GitHub aren't set up.
- `docs/RFCAT_ISSUES.md` describes 43 defects in RfCat's library and 29 in its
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
| A libusb of the operating system on Windows and macOS | not tried; CI has no USB devices |
| Two YARD Stick Ones with firmware `r0606` on Linux, see below | pass, except for hopping |

## Hardware

`tests/hardware_test.py` ran many times on 433.92 MHz with both dongles in one process.
It covers packets of 1 to 512 bytes, modulations and formats, repeats, stopping, carrier
and power, clear-channel checks, frequency offset, OOK without a sync word, spectrum,
scan, discover, AES in CBC mode, hopping, and resets. More was checked by hand: frames of
2000 bytes, captures and replay, saved settings, registers and memory, AES against
OpenSSL, and rflib on its own before and after ctrfcat.

Three things are not settled:

- **Hopping can lock up a dongle (F20).** It happened three times in about a thousand
  packets, once so that the dongle had to be plugged in again. `hop xmit` now waits until
  the packet was sent. Only the simulator has shown that change so far.
- **Hopping sometimes loses more packets than expected.** Usually 18 to 20 of 20 arrive,
  now and then only 12 or 13. The test wants 15.
- **One run received corrupted packets** in several tests in a row, until large-block
  mode was used. The cause is unknown, and it did not happen again.

## Open

1. **Hopping.** Repeat the hardware test until it passes several times in a row, and send
   a thousand packets while hopping.
2. **What only a person can check.** [HARDWARE_CHECKLIST.md](HARDWARE_CHECKLIST.md) lists
   it: other devices, Windows, macOS, unplugging, and an SDR.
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
