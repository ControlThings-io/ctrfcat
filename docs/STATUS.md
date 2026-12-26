# Project status

Last reconciled: 2026-12-26, with the first pull request.

## Current state

- ctrfcat 0.1.0 is complete as a first version: every method of RfCat's `d` object has a
  command or a reason for leaving it out, in the terminal UI, web UI, and CLI.
- It isn't published. PyPI and the `pypi` environment on GitHub aren't set up.
- `docs/RFCAT_ISSUES.md` describes 43 defects in RfCat's library and 22 in its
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
| **A real dongle** | **not done** |

## Open

1. **Hardware.** Work through [HARDWARE_CHECKLIST.md](HARDWARE_CHECKLIST.md) with a YARD
   Stick One, and record the firmware build and results here. The item about stopping
   a transmission with F8 matters most.
2. **Firmware findings.** F01 to F22 come from reading the source. The checklist confirms
   some of them on the way.
3. **Decisions to confirm.** Entries marked *Chosen* in [DECISIONS.md](DECISIONS.md) were
   made without asking the owner.
4. **Release.** Follow the [release checklist](../RELEASE_CHECKLIST.md) once hardware
   works.

## Ideas, not planned

- A fork of RfCat, or reports to its project, starting with the fixes that need no new
  firmware. `RFCAT_ISSUES.md` suggests an order.
- Signal strength per packet, which needs new firmware (F16).
- Import of Flipper Zero and rtl_433 recordings, and export to Universal Radio Hacker.
