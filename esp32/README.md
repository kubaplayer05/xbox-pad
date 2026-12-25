# ESP32-S3 adapter

- No pad: the board is a serial device (303a:1001) and can be reprogrammed. With a pad: a gamepad (045e:028e).
  It changes back 10 s after the pad is gone.
- The pad is switched off after 15 minutes without use.
- Short press on BOOT: pairing for 60 s (hold the pad's pairing button). Not tested with a real pad; the chip does
  not acknowledge pairing requests. `../laptop/xbox-pad pair` pairs through the laptop, with the same address.
- It uses Wi-Fi channel 1. Do not run `xbox-pad play` on the laptop at the same time: same address.

Build and load, with the pad off (`../pio` downloads its tools on first use):

    cp src/addresses.example.h src/addresses.h      # once, then edit it
    ../pio run -t upload

If the pad's light is steady but the computer sees no gamepad, the USB cable probably carries only power. Check with
`lsusb`. If the board does not show up as a serial device: hold BOOT, press RESET, release BOOT.

The Wi-Fi library only lets programs send a few frame types. `ieee80211_raw_frame_sanity_check` in `src/main.c` replaces
that check, which is why `platformio.ini` allows duplicate definitions.

| File | |
|---|---|
| `src/main.c` | beacon, connection, the pad's protocol |
| `src/gamepad.c` | the USB side |
| `espad.py` | uses the board through the serial connection instead |
| `usbstats.py` | link statistics while it is a gamepad (root) |

## Tests

In the tests a laptop's Wi-Fi card plays the pad. They need the board, root, the router on channel 1, and a Wi-Fi card
that can do this (tried with an Intel BE201; `IFACE=...` if it is not `wlo1`). Switch the real pad off first.

    sudo tests/lab.sh tests/controls.sh        # every button, stick and trigger; back to serial; automatic switch-off
    sudo tests/lab.sh tests/gamepad.sh         # gamepad mode: button presses and vibration
    sudo tests/lab.sh tests/serial.sh          # the same through espad.py
    sudo tests/lab.sh python3 tests/airtest.py # which frames the board really sends (needs pyserial)
    sudo tests/lab.sh python3 tests/acktest.py # which frames the board acknowledges (needs pyserial)
