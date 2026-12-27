# Hardware checklist

`tests/hardware_test.py` checks most of ctrfcat with two dongles that can hear each
other. This list covers what needs a person, another device, or another system.
[STATUS.md](STATUS.md) says what was tested so far.

Run the script first. The dongles need antennas or a cable with an attenuator between
them, and it transmits short, weak packets on 433.92 MHz:

```bash
uv run python tests/hardware_test.py
CTRFCAT_FREQ=915M uv run python tests/hardware_test.py --reset
```

Then work through what is still open below. Write down the firmware build from `dongle
status`, the operating system, and what failed in STATUS.md. IDs such as F03 refer to
[RfCat issues](RFCAT_ISSUES.md). Checked items passed with two YARD Stick Ones and
firmware `r0606` on Linux, and those that depend on the system also on macOS and
Windows.

## First contact

- [ ] On Linux without the udev rule, `dongle discover` names the missing permission.
- [x] `dongle discover` lists the dongles with manufacturer, model, serial number, and
  port, and `dongle start ` with Tab suggests them.
- [x] `dongle start` names the firmware build, the chip (CC1111 for a YARD Stick One),
  and the crystal (24 MHz).
- [x] `dongle stop` and `dongle start` work five times in a row and keep the settings.
- [x] `radio status` agrees with `print(d.reprRadioConfig())` in `rfcat -r`, except for
  the DC filter and the packet format, which RfCat misreports (L17, L23).
- [x] rflib 2.0.1 on its own can use the dongle after ctrfcat, and the other way round.
- [x] Pull the dongle out during `radio listen`. A message says so, and `dongle start`
  works after plugging it in again.
- [x] `dongle reset` restores the firmware's defaults, and the dongle still answers. In
  about 1 of 50 cases it had to be plugged in again (F24).
- [x] `dongle reset --usb` revives a dongle that answers only on endpoint 0 (F20).
- [x] After ctrfcat was killed during `radio listen` while the other dongle sends,
  `dongle start` works (F31).

## Receiving

- [x] `radio specan` shows a transmitter at its frequency, with about the level of
  `radio get rssi` (L32).
- [ ] `radio listen` with the settings of a device that isn't a dongle shows its packets.
- [ ] For a real OOK remote, `capture stats` finds the frame that repeats. The signal of
  one, sent by the other dongle, was decoded.
- [ ] `radio discover --syncwords` suggests the sync word of a device you know.
- [ ] `radio listen` runs for an hour on a busy frequency without slowing down.

## Transmitting

- [ ] An SDR shows the right frequency, data rate, and deviation.
- [x] F8 or `radio stop` ends a repeated transmission within a second and a frame of more
  than 255 bytes between two pieces. A shorter packet ends by itself (F03).
- [ ] `capture replay` with a recorded remote operates its receiver.

## Hopping and AES

- [x] Two dongles hop together after `hop sync` and `hop set state SYNCINGMASTER`, and
  `hop xmit` works in both directions (F28).
- [x] CBC and CBC-MAC match OpenSSL. The other modes don't (F26).
- [ ] Both dongles hop together for an hour. Nine minutes worked, with two packets lost
  of 3620 in each direction.

## Other systems and dongles

- [x] macOS works right after the installation, without installing libusb.
- [x] Windows works with a YARD Stick One right after the installation, also when
  libusb 0.1 from another program is there.
- [ ] Any other dongle you have, such as a CC1111EMK, SRF-Stick, or a CC2511 for
  2.4 GHz, passes the first two parts.
- [x] With two dongles that show the same serial number, `dongle reset` and `dongle
  start` after `dongle stop` stay with the same one (F22).
- [ ] `dongle bootloader`, only when you want to flash firmware: `dongle discover`
  then lists the dongle as in bootloader mode.

## When something fails

`dongle log` shows what the firmware wrote, and `dongle codes` its last status and
error. If the dongle doesn't answer, start it with `dongle start --safe` and try
`dongle codes` and `dongle reset --usb`. If that doesn't help, plug it in again. Comparing
with the same step in `rfcat -r` tells whether the cause is ctrfcat or RfCat.
