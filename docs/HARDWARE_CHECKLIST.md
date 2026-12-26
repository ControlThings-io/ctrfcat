# Hardware checklist

ctrfcat 0.1.0 was built without access to a dongle. The simulated dongle proves that
ctrfcat, RfCat's library, and the USB protocol fit together. It can't prove how the
radio, the firmware's timing, or a real USB port behave. This list covers that.

Work from the top, since later parts need the earlier ones. Write down the firmware
build from `dongle status`, the operating system, and what failed in
[STATUS.md](STATUS.md). IDs such as F03 refer to [RfCat issues](RFCAT_ISSUES.md).

For the transmit parts, use an attenuator or a dummy load, and a second dongle or an
SDR as the receiver.

## First contact

Takes about ten minutes and doesn't transmit.

- [ ] `dongle discover` lists the dongle with manufacturer, model, and serial number.
  On Linux, try it once before adding the udev rule: the list should name the missing
  permission.
- [ ] After `dongle start ` and Tab, the dongle is suggested with its description.
- [ ] `dongle start` names the firmware build, the chip (CC1111 for a YARD Stick One),
  and the crystal (24 MHz).
- [ ] `dongle ping --count 100` gets every answer.
- [ ] `radio status` agrees with `print(d.reprRadioConfig())` in `rfcat -r`, except for
  the DC filter and the packet format, which RfCat misreports (L17, L23).
- [ ] `dongle stop` and `dongle start` work five times in a row, and `rfcat -r` can use
  the dongle afterwards.
- [ ] Pull the dongle out during `radio listen`. A message says so, and `dongle start`
  works after plugging it in again.
- [ ] `dongle reset` restores the firmware's defaults, and the dongle still answers.

## Receiving

- [ ] `radio specan` around a known transmitter shows a peak at its frequency, with
  about the level that `radio get rssi` shows while it transmits (L32).
- [ ] `radio listen` with the settings of a known device shows its packets.
- [ ] For an OOK remote with `modem set syncmode CARRIER`, `capture stats` finds the
  frame that repeats.
- [ ] `radio discover --syncwords` suggests the sync word of a device you know, and
  `radio status` is the same before and after.
- [ ] `radio lowball 1` and `radio lowball restore` leave `radio status` as it was.
- [ ] `radio recv --blocksize 512` returns 512 bytes, and `radio listen` works after it
  (L11, F15).
- [ ] `radio scan` over a few frequencies ranks the right one first.
- [ ] `radio adjust fsoffset` after an FSK packet makes the measured offset smaller
  (L18, L19).
- [ ] `radio listen` runs for an hour on a busy frequency without slowing down.

## Transmitting

- [ ] **F8 during `radio xmit text:HALLO --repeat 65535` ends the transmission within a
  second, and `dongle ping` and `radio listen` work afterwards.** This is the most
  important item, because it depends on a USB control request while the firmware is
  busy sending (F03).
- [ ] `radio xmit text:HALLO` arrives with the right content, frequency, and data rate.
- [ ] With a fixed length, `--repeat 20` is one transmission without pauses, and
  `--gap 50` sends a packet every 50 ms (F01).
- [ ] 600 bytes in one `radio xmit` arrive complete, and `radio status` is unchanged
  (F05).
- [ ] At 1200 baud, 250 bytes are sent without a timeout message (L28).
- [ ] `radio set mode tx --confirm` turns a carrier on, and `radio stop` turns it off.
- [ ] `radio listen` goes on receiving after `radio xmit` in the same session.
- [ ] `radio set power` and `radio set maxpower` change the level at the receiver.
- [ ] On a YARD Stick One, `radio set ampmode on` changes the level too.
- [ ] `capture replay` with a recorded remote operates its receiver.

## Hopping and AES

Both need two dongles with the same settings.

- [ ] After `hop set channels 1,5,9,13`, `hop set period 100`, and `hop start`, the SDR
  or `hop status` shows the channels changing (L34, F08).
- [ ] `hop set state SYNC_MASTER` on one dongle and `hop sync` on the other bring them
  together. ctrfcat replaces RfCat's own synchronization, so this is new ground (F12).
- [ ] `hop xmit` arrives on the other dongle, and both still answer `dongle ping` after
  100 packets. The firmware may have a race here that ctrfcat can't avoid (F20).
- [ ] With the same `aes set key`, `aes set iv`, and `aes set mode`, one dongle reads
  what the other sends.

## Other systems and dongles

- [ ] macOS works right after the installation, without installing libusb.
- [ ] Windows works with the WinUSB driver, which Zadig installs.
- [ ] Any other dongle you have, such as a CC1111EMK, SRF-Stick, or a CC2511 for
  2.4 GHz, passes the first two parts.
- [ ] With two dongles that show the same serial number, `dongle start 1`,
  `dongle reset`, and `dongle start 1` after `dongle stop` stay with the same one.
  `dongle discover` shows it in use on the same port each time (F22).
- [ ] `dongle bootloader`, only when you want to flash firmware: `dongle discover`
  then lists the dongle as in bootloader mode.

## When something fails

`dongle log` shows what the firmware wrote, and `dongle codes` its last status and
error. If the dongle doesn't answer, start it with `dongle start --safe` and try
`dongle codes` or `dongle reset --ep0`. Comparing with the same step in `rfcat -r`
tells whether the cause is ctrfcat or RfCat.
