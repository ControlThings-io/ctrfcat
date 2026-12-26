# Changelog

## [0.1.0] - unreleased

First version of ctrfcat, ControlThings RFCat.

### Added

- Terminal UI, web UI, and scriptable CLI for RfCat dongles, with shared commands,
  completion, and generated help.
- Commands for the functions of RfCat's `d` object: radio, modem, and packet settings,
  receiving, transmitting, lowball, discover, scan, spectrum, frequency hopping, AES,
  registers, and memory. `rfcat` finds the command for a method.
- Dongle suggestions with manufacturer, model, and serial number, and hints when a
  dongle can't be used. `--usb-id` starts hardware that RfCat doesn't know yet.
- Descriptions for every choice in completion, and notes about settings that don't
  work together.
- Background jobs for listening, capturing, searching, and repeated transmission,
  which end with `radio stop`, F8, a count, or a duration.
- A live spectrum in the terminal and the web UI.
- Captures of all traffic in the project, with statistics, checksum search, repeated
  frames of OOK remotes, export to JSON, CSV, and hex, import, and replay.
- Offline bit tools: line codes, whitening, sync words, repetitions, frames, checksums,
  pictures, and pulse widths.
- Saved radio settings with comparison, templates for common bands, and the settings of
  the last session.
- A simulated dongle with a gate remote and a sensor, for practice and tests.
- Workarounds for the defects in RfCat's library and firmware that are described in
  `docs/RFCAT_ISSUES.md`.

### Known limitations

- Nothing has been confirmed on a real dongle yet; see
  `docs/HARDWARE_CHECKLIST.md`.
- RfCat's firmware doesn't deliver signal strength for each packet. `--rssi` shows the
  channel level just after it.
